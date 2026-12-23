"""GraphRule L033: detect variables re-defined without conditions via ContentGraph.

Graph-aware port of ``L033_unconditional_override.py``.  Uses effective ``when``
and ``tags`` from the node and its ``CONTAINS`` ancestors so inherited
conditionals and tags protect against false positives.
"""

from dataclasses import dataclass, field
from typing import cast

from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict, YAMLValue
from apme_engine.graph.variable_helpers import when_strings

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})


def _effective_when_tags(
    graph: ContentGraph,
    node: ContentNode,
) -> tuple[bool, bool, str | None]:
    """Determine whether effective ``when`` or ``tags`` apply from node and ancestors.

    Args:
        graph: Full content graph.
        node: Task or handler node.

    Returns:
        Tuple of (has_when, has_tags, inherited_when_from) where
        ``inherited_when_from`` is the nearest ancestor node id that supplies
        ``when`` when the node itself has none, else None.
    """
    own_when = bool(when_strings(node.when_expr))
    has_when = own_when
    has_tags = bool(node.tags)
    inherited_when_from: str | None = None

    for anc in graph.ancestors(node.node_id):
        if when_strings(anc.when_expr):
            if not own_when and inherited_when_from is None:
                inherited_when_from = anc.node_id
            has_when = True
        if anc.tags:
            has_tags = True

    return has_when, has_tags, (inherited_when_from if not own_when else None)


def _defined_var_names(node: ContentNode) -> list[str]:
    """Return variable names defined by set_fact keys and ``register`` on a node.

    Args:
        node: Task or handler node.

    Returns:
        Distinct names in stable order (set_facts keys then register if set).
    """
    names: list[str] = []
    seen: set[str] = set()
    for k in node.set_facts:
        if k not in seen:
            seen.add(k)
            names.append(k)
    if node.register and node.register not in seen:
        names.append(node.register)
    return names


def _source_order_key(graph: ContentGraph, node_id: str) -> tuple[str, int, int, str]:
    """Return a stable source-order sort key for a node id.

    Args:
        graph: Full content graph.
        node_id: Node id to locate.

    Returns:
        ``(file_path, unlocated, line_start, node_id)``.  Definitions in the
        same file sort by line, and a definition whose line could not be
        determined (``line_start`` unset) sorts after located definitions
        instead of ahead of them.  Missing nodes sort first with an empty path.
    """
    node = graph.get_node(node_id)
    if node is None:
        return ("", 0, 0, node_id)
    return (node.file_path, 0 if node.line_start >= 1 else 1, node.line_start, node_id)


def _build_definer_index(graph: ContentGraph) -> dict[str, list[str]]:
    """Map variable names to the node ids that define them.

    Checks task/handler ``set_facts`` and ``register``, plus play-level
    ``variables`` so that ``vars:`` blocks count as a definition site.  The
    index is built once per scan so each definition site does not rescan the
    graph for every variable it defines.

    Args:
        graph: Full content graph.

    Returns:
        Mapping of variable name to defining node ids in graph order.
    """
    index: dict[str, list[str]] = {}
    for n in graph.nodes(node_type=None):
        if n.node_type in _TASK_TYPES:
            for name in _defined_var_names(n):
                index.setdefault(name, []).append(n.node_id)
        elif n.node_type == NodeType.PLAY and isinstance(n.variables, dict):
            for name in n.variables:
                index.setdefault(name, []).append(n.node_id)
    return index


_POSITIONAL_EDGE_TYPES = (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT, EdgeType.DEPENDENCY)


def _positional_children(graph: ContentGraph) -> dict[str, list[str]]:
    """Map each node to its positional children in execution order.

    Args:
        graph: Full content graph.

    Returns:
        Mapping of parent node id to child node ids ordered by edge position,
        then role-dependency priority, then source location.  Edges that are
        not positional (see ``ContentGraph.is_positional_edge``) are skipped.
    """
    ordered: dict[str, list[tuple[int, int, str]]] = {}
    for parent in graph.nodes(node_type=None):
        parent_id = parent.node_id
        for edge_type in _POSITIONAL_EDGE_TYPES:
            for child_id, attrs in graph.edges_from(parent_id, edge_type):
                if not graph.is_positional_edge(parent_id, child_id, edge_type):
                    continue
                raw_position = attrs.get("position", 0)
                position = raw_position if isinstance(raw_position, int) else 0
                priority = 0 if edge_type is EdgeType.DEPENDENCY else 1
                ordered.setdefault(parent_id, []).append((position, priority, child_id))

    children: dict[str, list[str]] = {}
    for parent_id, entries in ordered.items():
        entries.sort(key=lambda item: (item[0], item[1], _source_order_key(graph, item[2])))
        deduped: list[str] = []
        seen: set[str] = set()
        for _, _, child_id in entries:
            if child_id not in seen:
                seen.add(child_id)
                deduped.append(child_id)
        children[parent_id] = deduped
    return children


def _build_execution_rank(graph: ContentGraph) -> dict[str, int]:
    """Rank nodes by first visit in a depth-first walk of positional children.

    Handlers run after the enclosing play's task sections, so they are ranked
    at the end of their play instead of inline where a role's positional chain
    would place them.  Shared nodes (a role invoked by several plays) are
    visited once, so a cycle through a shared role cannot make a later
    definition look earlier.  Nodes in unrelated roots are ordered by source
    location because the roots themselves are.

    Args:
        graph: Full content graph.

    Returns:
        Mapping of node id to execution rank (lower runs earlier).
    """
    children = _positional_children(graph)
    rank: dict[str, int] = {}
    deferred_handlers: dict[str, list[str]] = {}

    roots = [
        node.node_id
        for node in graph.nodes(node_type=None)
        if not any(
            graph.is_positional_edge(source, node.node_id, attrs.get("edge_type", ""))
            for source, attrs in graph.edges_to(node.node_id)
        )
    ]
    roots.sort(key=lambda node_id: _source_order_key(graph, node_id))

    def visit(node_id: str, play_id: str | None) -> None:
        if node_id in rank:
            return
        node = graph.get_node(node_id)
        node_type = node.node_type if node is not None else None
        if node_type == NodeType.HANDLER and play_id is not None:
            deferred_handlers.setdefault(play_id, []).append(node_id)
            return
        rank[node_id] = len(rank)
        current_play = node_id if node_type == NodeType.PLAY else play_id
        for child_id in children.get(node_id, []):
            visit(child_id, current_play)
        if node_type == NodeType.PLAY:
            for handler_id in deferred_handlers.pop(node_id, []):
                visit(handler_id, None)

    for root_id in roots:
        visit(root_id, None)

    for node in sorted(graph.nodes(node_type=None), key=lambda n: _source_order_key(graph, n.node_id)):
        if node.node_id not in rank:
            rank[node.node_id] = len(rank)
    return rank


def _order_key(
    graph: ContentGraph,
    rank: dict[str, int],
    node_id: str,
) -> tuple[int, str, int, int, str]:
    """Return a total-order key combining execution rank and source location.

    Args:
        graph: Full content graph.
        rank: Execution rank per node id.
        node_id: Node to locate.

    Returns:
        ``(rank, file_path, unlocated, line_start, node_id)``.  Ranked nodes
        order by execution rank; unranked ones sort after them by source
        location.
    """
    return (rank.get(node_id, len(rank)), *_source_order_key(graph, node_id))


@dataclass
class UnconditionalOverrideGraphRule(GraphRule):
    """Flag variables re-defined without effective conditions or tags.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
        precedence: Evaluation order (lower = earlier).
    """

    rule_id: str = "L033"
    description: str = "A variable is re-defined without any conditions"
    enabled: bool = True
    name: str = "UnconditionalOverride"
    version: str = "v0.0.2"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.VARIABLE,)
    precedence: int = 10

    # Per-scan indexes (cleared by ``reset_scan_state`` before each scan pass).
    _scan_graph: ContentGraph | None = field(default=None, repr=False, compare=False)
    _definer_index: dict[str, list[str]] = field(default_factory=dict, repr=False, compare=False)
    _execution_rank: dict[str, int] = field(default_factory=dict, repr=False, compare=False)

    def reset_scan_state(self) -> None:
        """Drop per-scan definer and execution-rank indexes."""
        self._scan_graph = None
        self._definer_index = {}
        self._execution_rank = {}

    def _ensure_scan_index(self, graph: ContentGraph) -> None:
        """Build the definer and execution-rank indexes once per scan.

        Args:
            graph: Full content graph for the current scan pass.
        """
        if self._scan_graph is graph:
            return
        self._scan_graph = graph
        self._definer_index = _build_definer_index(graph)
        self._execution_rank = _build_execution_rank(graph)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match tasks/handlers that define facts or a register variable.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True if the node is a task/handler with ``set_facts`` or ``register``.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type not in _TASK_TYPES:
            return False
        return bool(node.set_facts) or bool(node.register)

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Detect unconditional re-definition of a variable defined earlier.

        The first definition of a name is never a redefinition, even when
        later tasks define the same name.  A node is reported only when an
        earlier definer exists and it has no effective ``when`` or ``tags``.
        Definers are ordered by first-visit execution rank over positional
        children (handlers rank after their play's tasks); source location
        (with unlocated definitions last) breaks ties and orders nodes in
        unrelated roots.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            Graph rule result with ``variables`` detail, or None if the node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        has_when, has_tags, inherited_when_from = _effective_when_tags(graph, node)
        detail: YAMLDict = {"variables": []}

        if has_when or has_tags:
            if inherited_when_from is not None:
                detail["inherited_when_from"] = inherited_when_from
            return GraphRuleResult(
                verdict=False,
                detail=detail,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        defined = _defined_var_names(node)
        if not defined:
            return GraphRuleResult(
                verdict=False,
                detail=detail,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        self._ensure_scan_index(graph)
        multi_definers = {name: definers for name in defined if len(definers := self._definer_index.get(name, ())) > 1}

        node_key = _order_key(graph, self._execution_rank, node_id)
        variables_list: list[YAMLDict] = []
        verdict = False
        for name, definers in multi_definers.items():
            # A definer that executes earlier is a prior definition; one that
            # executes later is never one, even if its file sorts first.
            if any(_order_key(graph, self._execution_rank, d) < node_key for d in definers if d != node_id):
                variables_list.append(
                    {
                        "name": name,
                        "defined_by": cast(
                            "list[YAMLValue]",
                            sorted(
                                definers,
                                key=lambda definer: _order_key(graph, self._execution_rank, definer),
                            ),
                        ),
                    }
                )
                verdict = True

        detail["variables"] = cast("YAMLValue", variables_list)
        return GraphRuleResult(
            verdict=verdict,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
