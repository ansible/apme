"""GraphRule M015: play_hosts magic variable is deprecated (removed in 2.23).

Graph-aware port of ``M015_play_hosts_magic_variable.py``.
"""

from dataclasses import dataclass
from typing import cast

from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict
from apme_engine.graph.variable_helpers import (
    collect_timed_strings,
    extract_bare_refs,
    extract_jinja_refs,
)

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

_DEPRECATED_VAR = "play_hosts"

_BARE_EXPRESSION_KEYS = frozenset({"when", "changed_when", "failed_when", "until"})

# ``assert`` evaluates ``that`` as Jinja without requiring ``{{ }}``.
_ASSERT_MODULES = frozenset({"assert", "ansible.builtin.assert", "ansible.legacy.assert"})

# ``debug`` resolves ``var`` as a variable name without requiring ``{{ }}``.
_DEBUG_MODULES = frozenset({"debug", "ansible.builtin.debug", "ansible.legacy.debug"})


def _string_values(value: object) -> list[str]:
    """Flatten string leaves from a nested option value.

    Args:
        value: String, list, or mapping option value.

    Returns:
        Every string found in ``value``.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _string_values(item)]
    if isinstance(value, list):
        return [text for item in value for text in _string_values(item)]
    return []


def _references_play_hosts(node: ContentNode) -> bool:
    """Return True when the node reads ``play_hosts`` from an expression.

    Template fields are searched inside ``{{ ... }}`` expressions and
    ``{% ... %}`` statement expressions, and implicitly-Jinja fields
    (``when``, ``changed_when``, ``failed_when``, ``until``,
    ``assert: that``, ``debug: var``) plus bare scalar ``with_*`` loop
    values are parsed as expressions. Literal text that merely spells
    ``play_hosts`` is not a variable read, and neither are literal items
    nested in a ``with_*`` list or mapping.

    Args:
        node: Task or handler node to inspect.

    Returns:
        True when ``play_hosts`` is referenced as a variable.
    """
    template_texts, pre_bare, post_bare = collect_timed_strings(node)
    bare_texts = [*pre_bare, *post_bare]
    module_options = node.effective_module_options
    if node.module in _ASSERT_MODULES:
        bare_texts.extend(_string_values(module_options.get("that")))
    if node.module in _DEBUG_MODULES:
        bare_texts.extend(_string_values(module_options.get("var")))
    for key, value in (node.options or {}).items():
        if key.startswith("with_"):
            # Only a scalar loop source keeps the legacy bare-variable
            # behavior; nested list/mapping entries are literal data.
            if isinstance(value, str):
                bare_texts.append(value)
            else:
                template_texts.extend(_string_values(value))
        elif key in _BARE_EXPRESSION_KEYS:
            bare_texts.extend(_string_values(value))
        else:
            template_texts.extend(_string_values(value))
    refs = extract_jinja_refs(template_texts) | extract_bare_refs(bare_texts)
    return _DEPRECATED_VAR in refs


@dataclass
class PlayHostsMagicVariableGraphRule(GraphRule):
    """Detect deprecated play_hosts variable usage.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "M015"
    description: str = "Use ansible_play_batch instead of deprecated play_hosts variable (removed in 2.23)"
    enabled: bool = True
    name: str = "PlayHostsMagicVariable"
    version: str = "v0.0.2"
    severity: Severity = Severity.MEDIUM
    tags: tuple[str, ...] = (Tag.CODING,)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match task or handler nodes.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True when the node is a task or handler.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        return node.node_type in _TASK_TYPES

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Scan Jinja2 expressions for deprecated play_hosts variable.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult with ``message`` / ``replacement`` when violated; else pass.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        found = _references_play_hosts(node)
        detail: YAMLDict | None = None
        if found:
            detail = cast(
                YAMLDict,
                {
                    "message": "play_hosts is deprecated in 2.23; use ansible_play_batch",
                    "replacement": "ansible_play_batch",
                },
            )
        return GraphRuleResult(
            verdict=found,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
