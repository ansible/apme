"""GraphRule L038: Detect unresolved role references."""

from dataclasses import dataclass

from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleScope, Severity, YAMLDict, YAMLValue
from apme_engine.graph.types import RuleTag as Tag

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

ROLE_MODULES = frozenset(
    {
        "include_role",
        "import_role",
        "ansible.builtin.include_role",
        "ansible.builtin.import_role",
        "ansible.legacy.include_role",
        "ansible.legacy.import_role",
    }
)


@dataclass
class UnresolvedRoleGraphRule(GraphRule):
    """Flag role references that resolved to no role node.

    Covers ``include_role``/``import_role`` tasks and play-level ``roles``
    entries.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
        scope: Structural scope at which the rule operates.
    """

    rule_id: str = "L038"
    description: str = "Unresolved role is found"
    enabled: bool = True
    name: str = "UnresolvedRole"
    version: str = "v0.0.1"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.DEPENDENCY,)
    scope: str = RuleScope.ROLE

    def noqa_applies_to_node(self, node: ContentNode) -> bool:
        """Keep evaluating plays so each ``roles`` entry is suppressed separately.

        A play can carry several unresolved role references, each with its
        own source line and ``# noqa`` comment.  Suppressing the whole rule
        from the shared PLAY node would hide findings for the other entries;
        ``graph_report_to_violations`` applies noqa per expanded entry.

        Args:
            node: Node about to be evaluated.

        Returns:
            ``False`` for PLAY nodes, ``True`` for task-level findings.
        """
        return node.node_type != NodeType.PLAY

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match nodes that can carry an unresolved role reference.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True for plays with unresolved ``roles`` entries, or for tasks and
            handlers whose module is a known include or import role action.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        if node.node_type == NodeType.PLAY:
            return bool(node.unresolved_role_refs)
        if node.node_type not in _TASK_TYPES:
            return False
        return node.module in ROLE_MODULES

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Report unresolved role references on the node.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            Graph rule result with ``verdict`` True when a role reference is
            unresolved, ``verdict`` False when everything resolves, or None if
            the node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        if node.node_type == NodeType.PLAY:
            return self._process_play(node)
        mo = node.module_options
        if not isinstance(mo, dict):
            mo = {}
        role_name = mo.get("name", "")
        role_str = role_name if isinstance(role_name, str) else str(role_name)
        has_edge = bool(graph.edges_from(node_id, EdgeType.INCLUDE)) or bool(graph.edges_from(node_id, EdgeType.IMPORT))
        if has_edge:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )
        detail: YAMLDict = {"role": role_str}
        return GraphRuleResult(
            verdict=True,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )

    def _process_play(self, node: ContentNode) -> GraphRuleResult:
        """Report each unresolved play-level role on its source line.

        Args:
            node: PLAY node carrying ``unresolved_role_refs``.

        Returns:
            Graph rule result with nested ``violations`` entries when any role
            reference is unresolved, else a clean result.
        """
        violations: list[YAMLValue] = []
        for ref in node.unresolved_role_refs:
            if not isinstance(ref, dict):
                continue
            name = ref.get("name", "")
            role_str = name if isinstance(name, str) else str(name)
            violation: YAMLDict = {
                "file": node.file_path,
                "role": role_str,
                "message": f"Role '{role_str}' could not be resolved",
            }
            line = ref.get("line")
            if isinstance(line, int) and line > 0:
                violation["line"] = line
            role_index = ref.get("role_index")
            if isinstance(role_index, int):
                violation["role_index"] = role_index
            entry_yaml = ref.get("yaml")
            if isinstance(entry_yaml, str) and entry_yaml:
                violation["original_yaml"] = entry_yaml
            violations.append(violation)
        if not violations:
            return GraphRuleResult(
                verdict=False,
                node_id=node.node_id,
                file=(node.file_path, node.line_start),
            )
        detail: YAMLDict = {
            "message": f"Found {len(violations)} unresolved role reference(s) in play",
            "violations": violations,
        }
        return GraphRuleResult(
            verdict=True,
            detail=detail,
            node_id=node.node_id,
            file=(node.file_path, node.line_start),
        )
