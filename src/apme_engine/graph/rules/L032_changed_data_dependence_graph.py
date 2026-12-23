"""GraphRule L032: variable re-definition detection.

Graph-aware port of ``L032_changed_data_dependence.py``.  Uses
``VariableProvenanceResolver`` to detect variables defined in multiple
scopes, replacing the flat ``variable_set`` with provenance-aware
multi-definition detection.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from apme_engine.graph.content_graph import ContentGraph, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict, YAMLValue
from apme_engine.graph.variable_helpers import enclosing_play_ids
from apme_engine.graph.variable_provenance import VariableProvenanceResolver

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

_SET_FACT_FQCNS = frozenset(
    {
        "set_fact",
        "ansible.builtin.set_fact",
        "ansible.legacy.set_fact",
    }
)


def _defines_variables(graph: ContentGraph, node_id: str) -> bool:
    """Return True if the node defines variables via set_fact or register.

    Args:
        graph: ContentGraph to query.
        node_id: Node to inspect.

    Returns:
        True if the node registers output or uses set_fact.
    """
    node = graph.get_node(node_id)
    if node is None:
        return False
    if node.register:
        return True
    if node.module in _SET_FACT_FQCNS:
        return True
    return bool(node.set_facts)


def _locally_defined_var_names(graph: ContentGraph, node_id: str) -> list[str]:
    """Collect variable names this node defines.

    Args:
        graph: ContentGraph to query.
        node_id: Node to inspect.

    Returns:
        List of variable names defined by this node.
    """
    node = graph.get_node(node_id)
    if node is None:
        return []
    names: list[str] = []
    if node.register:
        names.append(node.register)
    names.extend(k for k in node.set_facts if k != "cacheable")
    return names


@dataclass
class ChangedDataDependenceGraphRule(GraphRule):
    """Detect variable re-definitions across scopes.

    Uses ``VariableProvenanceResolver`` to check whether variables this
    task defines already exist at a different scope (play vars, role
    defaults, etc.).  This replaces the old ``variable_set`` multi-def
    approach with provenance-aware detection.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "L032"
    description: str = "A variable is re-defined"
    enabled: bool = True
    name: str = "ChangedDataDependence"
    version: str = "v0.0.2"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.VARIABLE,)
    _resolver: VariableProvenanceResolver | None = field(default=None, init=False, repr=False, compare=False)
    _resolver_graph: ContentGraph | None = field(default=None, init=False, repr=False, compare=False)

    def reset_scan_state(self) -> None:
        """Clear the cached resolver before a new scan or dirty rescan."""
        self._resolver = None
        self._resolver_graph = None

    def _resolver_for(self, graph: ContentGraph) -> VariableProvenanceResolver:
        """Return a resolver whose execution-order index is reused per graph.

        Args:
            graph: Graph under evaluation.

        Returns:
            Resolver bound to ``graph``, cached across node evaluations.
        """
        if self._resolver is None or self._resolver_graph is not graph:
            self._resolver = VariableProvenanceResolver(graph)
            self._resolver_graph = graph
        return self._resolver

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match tasks that define variables.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True if the node is a task/handler that defines variables.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        if node.node_type not in _TASK_TYPES:
            return False
        return _defines_variables(graph, node_id)

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Check for re-defined variables via provenance.

        Resolves all variables in scope, checks whether any locally defined
        names also appear from a different scope, and adds earlier runtime
        definitions of the same names (re-assignment without a read).

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult with variables list if re-definitions found.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        local_names = _locally_defined_var_names(graph, node_id)
        if not local_names:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        resolver = self._resolver_for(graph)
        play_ids = enclosing_play_ids(graph, node_id)
        play_scopes = [(play_id, graph.play_scoped_node_ids(play_id)) for play_id in play_ids]
        if play_scopes:
            scopes = [
                resolver.resolve_variables(node_id, play_context_id=play_id, play_scope=play_scope)
                for play_id, play_scope in play_scopes
            ]
            preceding_definitions = [
                resolver.preceding_runtime_definitions(
                    node_id,
                    local_names,
                    play_context_id=play_id,
                    play_scope=play_scope,
                )
                for play_id, play_scope in play_scopes
            ]
        else:
            scopes = [resolver.resolve_variables(node_id)]
            preceding_definitions = [resolver.preceding_runtime_definitions(node_id, local_names)]

        redefined: list[YAMLValue] = []
        seen: set[tuple[str, str, str]] = set()

        def add_redefinition(var_name: str, defining_node_id: str, source: str) -> None:
            key = (var_name, defining_node_id, source)
            if key in seen:
                return
            seen.add(key)
            redefined.append(
                {
                    "name": var_name,
                    "also_defined_at": defining_node_id,
                    "source": source,
                }
            )

        for var_name in local_names:
            for all_vars in scopes:
                prov = all_vars.get(var_name)
                if prov is None or prov.defining_node_id == node_id:
                    continue
                add_redefinition(var_name, prov.defining_node_id, prov.source.value)
            for prior_definitions in preceding_definitions:
                for prov in prior_definitions.get(var_name, []):
                    add_redefinition(var_name, prov.defining_node_id, prov.source.value)

        verdict = len(redefined) > 0
        detail: YAMLDict = {"variables": redefined}

        return GraphRuleResult(
            verdict=verdict,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
