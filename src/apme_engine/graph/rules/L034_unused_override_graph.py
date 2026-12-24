"""GraphRule L034: variable override ineffective due to low precedence.

Graph-aware port of ``L034_unused_override.py``.  For tasks, uses
``VariableProvenanceResolver.resolve_all_definitions()`` to collect every
variable definition across all scopes, then compares the local
definition's precedence against all others to find ineffective overrides.
For playbooks, statically resolves ``group_vars``/``host_vars`` precedence
relative to the inventory (see ``inventory_variables``), because inventory
sources are not represented in the ContentGraph.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeType
from apme_engine.graph.inventory_variables import (
    InventoryData,
    discover_inventory,
    resolve_host_pattern,
    unused_inventory_overrides,
)
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict, YAMLValue
from apme_engine.graph.variable_helpers import enclosing_play_ids
from apme_engine.graph.variable_provenance import (
    ProvenanceSource,
    VariableProvenanceResolver,
)

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

_PRECEDENCE_ORDER: dict[ProvenanceSource, int] = {
    ProvenanceSource.ROLE_DEFAULT: 1,
    ProvenanceSource.INVENTORY_FILE: 2,
    ProvenanceSource.VARS_FILE: 3,
    ProvenanceSource.PLAYBOOK: 4,
    ProvenanceSource.PLAY: 5,
    ProvenanceSource.BLOCK: 6,
    ProvenanceSource.ROLE_VAR: 7,
    ProvenanceSource.LOCAL: 8,
    ProvenanceSource.RUNTIME: 9,
    ProvenanceSource.EXTERNAL: 0,
}

_SET_FACT_FQCNS = frozenset(
    {
        "set_fact",
        "ansible.builtin.set_fact",
        "ansible.legacy.set_fact",
    }
)


def _locally_defined_vars(graph: ContentGraph, node_id: str) -> list[tuple[str, ProvenanceSource]]:
    """Collect variable names this node defines, with their provenance source.

    ``register`` and ``set_fact`` produce ``RUNTIME`` bindings;
    ``node.variables`` (task-level ``vars:``) produce ``LOCAL`` bindings.

    Args:
        graph: ContentGraph to query.
        node_id: Node to inspect.

    Returns:
        List of ``(variable_name, source)`` pairs.
    """
    node = graph.get_node(node_id)
    if node is None:
        return []
    result: list[tuple[str, ProvenanceSource]] = []
    for name in node.variables:
        result.append((name, ProvenanceSource.LOCAL))
    if node.register:
        result.append((node.register, ProvenanceSource.RUNTIME))
    for k in node.set_facts:
        if k != "cacheable":
            result.append((k, ProvenanceSource.RUNTIME))
    return result


def _defines_variables(graph: ContentGraph, node_id: str) -> bool:
    """Return True if the node defines variables.

    Checks ``node.variables``, ``register``, and ``set_fact``.

    Args:
        graph: ContentGraph to query.
        node_id: Node to inspect.

    Returns:
        True if the node defines any variables.
    """
    node = graph.get_node(node_id)
    if node is None:
        return False
    if node.variables:
        return True
    if node.register:
        return True
    if node.module in _SET_FACT_FQCNS:
        return True
    return bool(node.set_facts)


def _playbook_targeted_hosts(
    graph: ContentGraph,
    playbook_id: str,
    inventory: InventoryData,
    visited: set[str],
) -> set[str] | None:
    """Resolve hosts targeted by a playbook and its imported playbooks.

    Follows static ``import_playbook`` (``IMPORT``) edges recursively, so a
    value used by an imported play is not reported as unused for the root
    playbook.  Returns None when any direct or imported play cannot be
    resolved, or when an imported playbook node has no parsed plays/imports
    (for example a stub for a missing file), so callers stay conservative.

    Args:
        graph: The full ContentGraph.
        playbook_id: PLAYBOOK node to inspect.
        inventory: Parsed inventory used to resolve ``hosts`` patterns.
        visited: Playbook node IDs already visited on this traversal.

    Returns:
        Union of targeted host names, or None when it cannot be resolved.
    """
    if playbook_id in visited:
        return set()
    playbook = graph.get_node(playbook_id)
    if playbook is None or playbook.node_type != NodeType.PLAYBOOK:
        return None
    visited.add(playbook_id)

    targeted: set[str] = set()
    saw_content = False
    for play in graph.children(playbook_id):
        if play.node_type != NodeType.PLAY:
            continue
        saw_content = True
        hosts = resolve_host_pattern(inventory, play.options.get("hosts"))
        if hosts is None:
            return None
        targeted |= hosts

    for imported_id, _attrs in graph.edges_from(playbook_id, EdgeType.IMPORT):
        saw_content = True
        imported_hosts = _playbook_targeted_hosts(graph, imported_id, inventory, visited)
        if imported_hosts is None:
            return None
        targeted |= imported_hosts

    if not saw_content:
        return None
    return targeted


def _check_inventory(
    graph: ContentGraph,
    playbook: ContentNode,
    source_files: Mapping[str, bytes] | None,
) -> GraphRuleResult:
    """Flag inventory overrides unused by every host targeted by the playbook.

    Inventory files are discovered relative to the playbook's scan base,
    then every play's ``hosts`` pattern is resolved, including plays in
    playbooks reached through ``import_playbook``.  A ``group_vars`` or
    ``host_vars`` definition is reported only when a strictly
    higher-precedence definition wins with a different value for every
    targeted host that loads it.  If any play's hosts cannot be resolved,
    including an imported playbook that is missing or unparsed, no finding is
    reported: a variable used by that play must not be flagged as unused.

    Args:
        graph: The full ContentGraph.
        playbook: PLAYBOOK node whose plays and inventory are inspected.
        source_files: Uploaded file snapshot from the scan, or None to read
            inventory files from the scan tree on disk.

    Returns:
        GraphRuleResult carrying one nested violation per unused override.
    """
    clean = GraphRuleResult(
        verdict=False,
        node_id=playbook.node_id,
        file=(playbook.file_path, playbook.line_start),
    )
    inventory = discover_inventory(playbook.file_path, base_dir=graph.scan_base, files=source_files)
    if inventory is None:
        return clean

    targeted = _playbook_targeted_hosts(graph, playbook.node_id, inventory, set())
    if not targeted:
        return clean

    violations: list[YAMLValue] = [
        finding.to_violation() for finding in unused_inventory_overrides(inventory, targeted)
    ]
    if not violations:
        return clean

    detail: YAMLDict = {
        "scope": "inventory",
        "message": f"Found {len(violations)} unused inventory variable override(s)",
        "violations": violations,
    }
    return GraphRuleResult(
        verdict=True,
        detail=detail,
        node_id=playbook.node_id,
        file=(playbook.file_path, playbook.line_start),
    )


@dataclass
class UnusedOverrideGraphRule(GraphRule):
    """Detect variable overrides that are ineffective due to precedence.

    Uses ``VariableProvenanceResolver.resolve_all_definitions()`` to get
    every definition of each variable, then compares the local definition's
    precedence against all others.  If any other definition has higher
    precedence, the local override is flagged as ineffective.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "L034"
    description: str = "A variable is not successfully re-defined because of low precedence"
    enabled: bool = True
    name: str = "UnusedOverride"
    version: str = "v0.0.2"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.VARIABLE,)

    # Uploaded file snapshot transported with the current scan; None means
    # no file transport, so inventory discovery reads the scan tree on disk.
    _source_files: dict[str, bytes] | None = field(default=None, repr=False)

    def set_source_files(self, source_files: Mapping[str, bytes] | None) -> None:
        """Keep the scan's source files for inventory discovery.

        Args:
            source_files: Project-relative path to raw content, or None when
                the scan carries no file transport.
        """
        object.__setattr__(self, "_source_files", None if source_files is None else dict(source_files))

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match playbooks and tasks that define variables.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True if the node is a PLAYBOOK, or a task/handler that defines
            variables.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        if node.node_type == NodeType.PLAYBOOK:
            return True
        if node.node_type not in _TASK_TYPES:
            return False
        return _defines_variables(graph, node_id)

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Check for ineffective overrides via precedence comparison.

        Uses ``resolve_all_definitions()`` to collect every definition of
        each locally defined variable, then checks whether any definition
        from a *different* node has higher precedence than the local one.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult with variables detail if overrides are ineffective.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        if node.node_type == NodeType.PLAYBOOK:
            source_files = self._source_files if self._source_files is not None else graph.scan_files
            return _check_inventory(graph, node, source_files)

        local_vars = _locally_defined_vars(graph, node_id)
        if not local_vars:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        resolver = VariableProvenanceResolver(graph)
        play_ids = enclosing_play_ids(graph, node_id)
        if play_ids:
            definitions_by_scope = [
                resolver.resolve_all_definitions(
                    node_id,
                    play_context_id=play_id,
                    play_scope=graph.play_scoped_node_ids(play_id),
                )
                for play_id in play_ids
            ]
        else:
            definitions_by_scope = [resolver.resolve_all_definitions(node_id)]

        ineffective: list[YAMLValue] = []
        seen: set[tuple[str, str, str, str]] = set()

        for var_name, local_source in local_vars:
            local_prec = _PRECEDENCE_ORDER.get(local_source, 0)
            for all_defs in definitions_by_scope:
                for prov in all_defs.get(var_name, []):
                    if prov.defining_node_id == node_id:
                        continue
                    existing_prec = _PRECEDENCE_ORDER.get(prov.source, 0)
                    if existing_prec > local_prec:
                        key = (var_name, local_source.value, prov.source.value, prov.defining_node_id)
                        if key not in seen:
                            seen.add(key)
                            ineffective.append(
                                {
                                    "name": var_name,
                                    "local_precedence": local_source.value,
                                    "shadowed_by": prov.source.value,
                                    "shadowed_by_node": prov.defining_node_id,
                                }
                            )
                        break

        verdict = len(ineffective) > 0
        detail: YAMLDict = {"variables": ineffective}

        return GraphRuleResult(
            verdict=verdict,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
