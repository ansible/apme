"""GraphRule R113: detect parameterized package install target."""

from dataclasses import dataclass

from apme_engine.graph.content_graph import ContentGraph, NodeType
from apme_engine.graph.rule_base import (
    GraphRule,
    GraphRuleResult,
    is_templated,
)
from apme_engine.graph.rules._module_risk_mapping import (
    get_risk_profile,
    resolve_field,
)
from apme_engine.graph.sensitivity import redact_urls_in_text
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

# Package-module states that remove packages instead of installing them.
_REMOVAL_STATES = frozenset({"absent", "removed"})


def _is_removal_state(value: object) -> bool:
    """Return True when ``value`` is a package-removal state.

    Args:
        value: Raw ``state`` option from ``module_options``.

    Returns:
        ``True`` for ``absent`` or ``removed`` (case-insensitive).
    """
    return isinstance(value, str) and value.strip().lower() in _REMOVAL_STATES


@dataclass
class PkgInstallGraphRule(GraphRule):
    """Flag package-install tasks whose package name contains Jinja.

    A templated package name means the installed software depends on
    variable values, introducing supply-chain risk when variables are
    externally controlled.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "R113"
    description: str = "A parameterized package install target found"
    enabled: bool = True
    name: str = "PkgInstall"
    version: str = "v0.0.1"
    severity: Severity = Severity.MEDIUM
    tags: tuple[str, ...] = (Tag.PACKAGE,)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match task/handler nodes that use a package-install module.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True when the node's module has a ``package_install`` risk profile.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type not in _TASK_TYPES:
            return False
        profile = get_risk_profile(node.module)
        return profile is not None and profile.risk_type == "package_install"

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Flag installs whose package name contains Jinja2 template syntax.

        Package-removal tasks (``state: absent`` or ``state: removed``) are
        outside the installation advisory and are never flagged.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult, or None if node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        profile = get_risk_profile(node.module)
        if profile is None:
            return None

        mo = node.module_options
        if not isinstance(mo, dict):
            mo = {}

        if _is_removal_state(mo.get("state")):
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        pkg = resolve_field(mo, profile, "pkg")

        if not pkg or not is_templated(pkg):
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        detail: YAMLDict = {"pkg": redact_urls_in_text(pkg)}
        return GraphRuleResult(
            verdict=True,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
