"""GraphRule M027: mixing inline k=v arguments with args: mapping is deprecated (2.23)."""

from dataclasses import dataclass

import yaml

from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeType
from apme_engine.graph.module_options import local_action_options
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

_RAW_PARAM_KEYS = frozenset({"_raw", "_raw_params"})


def _module_short_name(module: str) -> str:
    """Return the unqualified module name.

    Args:
        module: Authored or resolved module name.

    Returns:
        The final dotted component of ``module``.
    """
    return module.rsplit(".", 1)[-1]


def _inline_option_keys(module: str, value: str) -> set[str]:
    """Return module option keys parsed from a free-form argument string.

    Mirrors ``ansible.parsing.mod_args.ModuleArgsParser``: free-form actions
    use ``check_raw`` so command operands are not mistaken for inline ``k=v``
    module options. Membership is exact, against ansible-core's own
    ``MODULE_REQUIRE_ARGS`` set, because a collection module that merely shares
    the short name ``command`` is parsed like any other module.

    Args:
        module: Authored module name the arguments belong to.
        value: Free-form argument string authored after the module key.

    Returns:
        Parsed option keys other than ``_raw_params``.
    """
    from ansible.constants import MODULE_REQUIRE_ARGS  # noqa: PLC0415
    from ansible.errors import AnsibleError  # noqa: PLC0415
    from ansible.parsing.splitter import parse_kv  # noqa: PLC0415

    check_raw = module in MODULE_REQUIRE_ARGS
    try:
        parsed = parse_kv(value, check_raw=check_raw)
    except (AnsibleError, UnicodeError):
        return set()
    return {str(key) for key in parsed if key != "_raw_params"}


def _inline_kv_from_yaml(node: ContentNode) -> bool | None:
    """Classify the authored module value as inline ``k=v`` or a mapping.

    Args:
        node: Task or handler node with optional raw ``yaml_lines``.

    Returns:
        True for an inline ``k=v`` string carrying module options, False for a
        structured mapping, or None when the raw task YAML is unavailable or
        does not identify the module key.
    """
    text = node.yaml_lines or ""
    if not text:
        return None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if isinstance(data, list):
        if len(data) != 1:
            return None
        data = data[0]
    if not isinstance(data, dict):
        return None

    short_name = _module_short_name(node.module)
    for key, value in data.items():
        if not isinstance(key, str):
            continue
        if key == "local_action":
            # ``local_action`` embeds the module name in its value, so the
            # authored key never matches ``node.module``. Classify the embedded
            # action exactly as a direct module key would be classified.
            action = local_action_options(value)
            if action is None:
                continue
            module, args = action
            if not isinstance(args, str) or _module_short_name(module) != short_name:
                continue
            return bool(_inline_option_keys(module, args))
        if _module_short_name(key) != short_name:
            continue
        if isinstance(value, str):
            # Classify with the authored key: that is the action name Ansible
            # checks against its free-form set.
            return bool(_inline_option_keys(key, value))
        return False
    return None


def _inline_kv_from_module_options(module: str, module_options: YAMLDict) -> bool:
    """Detect inline ``k=v`` in already-normalized module options.

    Args:
        module: Module the options belong to.
        module_options: Normalized module argument mapping.

    Returns:
        True when a raw-parameter value parses into module option keys.
    """
    for key in _RAW_PARAM_KEYS:
        raw = module_options.get(key)
        if isinstance(raw, str) and raw.strip() and _inline_option_keys(module, raw):
            return True
    return False


@dataclass
class LegacyKvMergedWithArgsGraphRule(GraphRule):
    """Detect tasks that mix inline k=v args with an args: mapping.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "M027"
    description: str = "Mixing inline k=v arguments with args: mapping is deprecated (2.23)"
    enabled: bool = True
    name: str = "LegacyKvMergedWithArgs"
    version: str = "v0.0.1"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.CODING,)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match task or handler nodes for inline k=v plus args: checks.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True when the node is a task or handler.
        """
        node = graph.get_node(node_id)
        return node is not None and node.node_type in _TASK_TYPES

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Report when inline k=v parameters coexist with a non-empty args: map.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            Graph rule result with ``verdict`` True when both patterns appear, or
            None if the node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        opts = node.options
        if not isinstance(opts, dict):
            opts = {}
        args_val = opts.get("args")
        has_args_key = "args" in opts and isinstance(args_val, dict) and bool(args_val)

        mo = node.module_options
        if not isinstance(mo, dict):
            mo = {}

        has_inline_kv = _inline_kv_from_yaml(node)
        if has_inline_kv is None:
            has_inline_kv = _inline_kv_from_module_options(node.module, mo)

        verdict = has_args_key and has_inline_kv

        if not verdict:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        detail: YAMLDict = {
            "message": (
                "Inline k=v args merged with args: mapping is deprecated"
                " in 2.23; move all params into args: or module key"
            )
        }
        return GraphRuleResult(
            verdict=True,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
