"""Variable provenance tracking for ContentGraph (ADR-044).

Determines *where* each variable in a node's scope originates by walking
the graph ancestry.  This replaces the flat accumulation done by
``Context.add()`` with a provenance-preserving model.

Public API
----------
- ``VariableProvenance``   — where a single variable was defined
- ``PropertyOrigin``       — where an inherited property (become, etc.) was defined
- ``VariableProvenanceResolver`` — resolves all variables for a node
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from enum import Enum

import networkx as nx  # type: ignore[import-untyped]

from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeType
from apme_engine.graph.types import YAMLValue

# ---------------------------------------------------------------------------
# Provenance classification
# ---------------------------------------------------------------------------


class ProvenanceSource(str, Enum):
    """Where a variable binding originated.

    Attributes:
        LOCAL: Defined on the task or handler itself.
        BLOCK: Defined on a containing block.
        ROLE_DEFAULT: Role defaults/main.
        ROLE_VAR: Role vars.
        PLAY: Play-level vars.
        PLAYBOOK: Playbook-level vars.
        RUNTIME: From register or set_fact (data_flow).
        INVENTORY_FILE: From inventory (placeholder classification).
        VARS_FILE: From a linked vars_file node.
        EXTERNAL: Unknown or out-of-graph origin.
    """

    LOCAL = "local"
    BLOCK = "block"
    ROLE_DEFAULT = "role_default"
    ROLE_VAR = "role_var"
    PLAY = "play"
    PLAYBOOK = "playbook"
    RUNTIME = "runtime"
    INVENTORY_FILE = "inventory_file"
    VARS_FILE = "vars_file"
    EXTERNAL = "external"


@dataclass(frozen=True, slots=True)
class VariableProvenance:
    """Record of a single variable's origin.

    Attributes:
        name: Variable name (e.g. ``nginx_port``).
        value: Resolved value at the defining scope.
        source: Provenance classification.
        defining_node_id: Node ID where the variable is defined.
        file_path: File containing the definition.
        line: Approximate line number (0 if unknown).
    """

    name: str
    value: YAMLValue | None = None
    source: ProvenanceSource = ProvenanceSource.EXTERNAL
    defining_node_id: str = ""
    file_path: str = ""
    line: int = 0


@dataclass(frozen=True, slots=True)
class PropertyOrigin:
    """Record of an inherited property's defining scope.

    Used for ``become``, ``environment``, ``no_log``, ``tags``, etc.
    so that violations can be attributed to the scope where the
    property was actually set rather than every inheriting child.

    Attributes:
        property_name: Name of the inherited property.
        value: The property value at the defining scope.
        defining_node_id: Node ID of the scope that set this property.
        file_path: File where the property was defined.
        line: Line number of the defining node.
    """

    property_name: str
    value: YAMLValue | None = None
    defining_node_id: str = ""
    file_path: str = ""
    line: int = 0


# ---------------------------------------------------------------------------
# Execution-order index
# ---------------------------------------------------------------------------

# Upper bound on expanded include occurrences per play scope. Beyond it the
# index answers ordering questions with compressed counts instead of
# materializing every occurrence, which would cost unbounded time and memory.
_MAX_OCCURRENCE_VISITS = 100_000


@dataclass
class _Expansion:
    """Counts describing the full inlined expansion of one play scope.

    Attributes:
        topological: Positional nodes in topological order.
        roots: Nodes with no positional parent.
        counts: Number of times each node is expanded in the whole scope.
    """

    topological: list[str]
    roots: list[str]
    counts: dict[str, int]


@dataclass(frozen=True)
class _HandlerOrdering:
    """Graph facts used to place notified handlers at their flush points.

    Attributes:
        handler_ids: Handler node IDs in the graph.
        play_ids: Play node IDs in the graph.
        play_sections: Play child edges mapped to their play section
            (``pre_tasks``, ``roles``, ``tasks``, ``post_tasks``, ``handlers``).
        notify_sources: Handler ID to the node IDs that notify it.
        flush_task_ids: Task IDs whose command is ``meta: flush_handlers``.
    """

    handler_ids: frozenset[str]
    play_ids: frozenset[str]
    play_sections: dict[tuple[str, str], str]
    notify_sources: dict[str, list[str]]
    flush_task_ids: frozenset[str]


class _ScopeReachability:
    """Execution-order facts for one play scope.

    Everything is derived from the scope's own universe: the execution graph
    (condensed into strongly connected components), the positional tree used
    for first-occurrence order, and the include edges used to decide which
    nodes run more than once. Facts from another play therefore cannot leak
    into this play's ordering.
    """

    def __init__(
        self,
        successors: dict[str, set[str]],
        universe: set[str],
        positional_children: dict[str, list[tuple[int, str]]],
        include_edges: list[tuple[str, str]],
        static_role_edges: list[tuple[str, str, dict[str, object] | None, bool]],
        handler_ordering: _HandlerOrdering | None = None,
    ) -> None:
        """Build the scope facts.

        Args:
            successors: Execution-order successor map from ``ContentGraph``.
            universe: Node IDs that belong to this scope.
            positional_children: Positional parent-to-child edges with positions.
            include_edges: Include/import and static role parent-to-target edges.
            static_role_edges: Static role invocation edges as
                ``(source, target, options, allows_duplicates)``.
            handler_ordering: Optional graph facts used to order handlers at
                the flush that runs them instead of their builder position.
        """
        self._universe = universe
        self._children = {
            parent_id: [child_id for _position, child_id in sorted(entries) if child_id in universe]
            for parent_id, entries in positional_children.items()
            if parent_id in universe
        }
        # Ansible runs a static role once per play even when several parents
        # depend on it, unless duplicates are allowed. Keep the first
        # invocation Ansible reaches and drop the later identical ones so the
        # role has one position in this play's expansion and cannot form a
        # cycle with the roles that depend on it. Invocations are ordered by
        # the point their edge is reached in the inlined traversal, not by the
        # invoking parent's preorder rank: a role's dependency is considered
        # inside that role's expansion, before the play continues with the
        # next entry, so web -> common is kept ahead of a later play -> common.
        invocation_rank = self._edge_ranks(self._children)
        seen_invocations: dict[str, list[dict[str, object] | None]] = {}
        kept_static: set[tuple[str, str]] = set()
        dropped_static: set[tuple[str, str]] = set()
        for source_id, target_id, options, allows_duplicates in sorted(
            static_role_edges,
            key=lambda edge: (
                invocation_rank.get((edge[0], edge[1]), len(invocation_rank)),
                edge[0],
                edge[1],
            ),
        ):
            if source_id not in universe or target_id not in universe:
                continue
            if allows_duplicates:
                kept_static.add((source_id, target_id))
                continue
            seen = seen_invocations.setdefault(target_id, [])
            if any(options == previous for previous in seen):
                dropped_static.add((source_id, target_id))
                continue
            seen.append(options)
            kept_static.add((source_id, target_id))
        # A pair that also has a kept invocation must stay in both indexes.
        dropped_edges = dropped_static - kept_static
        if dropped_edges:
            self._children = {
                parent_id: [child_id for child_id in child_ids if (parent_id, child_id) not in dropped_edges]
                for parent_id, child_ids in self._children.items()
            }
        order_graph = nx.DiGraph()
        order_graph.add_nodes_from(sorted(universe))
        for source_id in universe:
            for target_id in successors.get(source_id, ()):
                if target_id in universe and (source_id, target_id) not in dropped_edges:
                    order_graph.add_edge(source_id, target_id)
        condensation = nx.condensation(order_graph)
        self._component_of: dict[str, int] = dict(condensation.graph["mapping"])
        self._component_sizes = {
            component: len(condensation.nodes[component]["members"]) for component in condensation.nodes
        }
        self._self_loops = {node_id for node_id in universe if order_graph.has_edge(node_id, node_id)}
        closure: dict[int, int] = {}
        rank_by_component = {component: rank for rank, component in enumerate(nx.topological_sort(condensation))}
        for component in reversed(list(nx.topological_sort(condensation))):
            reachable = 0
            for successor in condensation.successors(component):
                reachable |= (1 << successor) | closure[successor]
            closure[component] = reachable
        self._closure = closure
        self._rank = {node_id: rank_by_component[component] for node_id, component in self._component_of.items()}

        parents: dict[str, set[str]] = {}
        for parent_id, child_ids in self._children.items():
            for child_id in child_ids:
                parents.setdefault(child_id, set()).add(parent_id)
        self._parents = parents
        include_uses: dict[str, int] = {}
        for source_id, target_id in include_edges:
            if source_id in universe and target_id in universe and (source_id, target_id) not in dropped_edges:
                include_uses[target_id] = include_uses.get(target_id, 0) + 1
        repeated = {node_id for node_id, uses in include_uses.items() if uses > 1}
        pending = list(repeated)
        while pending:
            node_id = pending.pop()
            for child_id in self._children.get(node_id, ()):
                if child_id not in repeated:
                    repeated.add(child_id)
                    pending.append(child_id)
        self._repeated = repeated
        self._first_parent: dict[str, str] = {}
        self._position_rank = self._first_occurrence_ranks()
        self._handler_keys = self._handler_flush_keys(handler_ordering) if handler_ordering is not None else None
        # Repeated includes run a node several times. Tracking every
        # occurrence lets ordering use the last run before a consumer instead
        # of the first run in the play. When the expansion is too large to
        # materialize, keep its counts so the same ordering question is
        # answered with compressed arithmetic.
        self._occurrences: dict[str, list[int]] | None = None
        self._expansion: _Expansion | None = None
        if repeated:
            expansion = self._expansion_counts()
            if expansion is not None:
                occurrences = self._occurrence_positions(expansion)
                if occurrences is not None:
                    self._occurrences = occurrences
                else:
                    self._expansion = expansion
        self._lengths: dict[str, int] | None = None
        self._ancestors: dict[str, set[str]] = {}
        self._last_in_expansion: dict[tuple[str, str], int] = {}
        self._prefix_cache: tuple[str, list[tuple[bool, str]]] | None = None

    def _preorder(self, children: dict[str, list[str]]) -> list[str]:
        """Return first-visit preorder over a positional forest.

        Args:
            children: Positional parent-to-ordered-children map.

        Returns:
            Node IDs in the order the inlined traversal visits them first.
        """
        has_parent = {child_id for child_ids in children.values() for child_id in child_ids}
        visited: set[str] = set()
        order: list[str] = []
        for root_id in sorted(self._universe - has_parent):
            stack = [root_id]
            while stack:
                node_id = stack.pop()
                if node_id in visited:
                    continue
                visited.add(node_id)
                order.append(node_id)
                for child_id in reversed(children.get(node_id, ())):
                    if child_id not in visited:
                        stack.append(child_id)
        for node_id in sorted(self._universe - visited):
            order.append(node_id)
        return order

    def _edge_ranks(self, children: dict[str, list[str]]) -> dict[tuple[str, str], int]:
        """Return the inlined-traversal rank of each positional edge.

        The rank is the order in which the traversal reaches the edge, which
        matches the order Ansible considers invocations: a role's dependencies
        are considered inside that role's expansion, before the play continues
        with its next entry.

        Args:
            children: Positional parent-to-ordered-children map.

        Returns:
            Map from ``(parent, child)`` edge to its first traversal rank.
        """
        has_parent = {child_id for child_ids in children.values() for child_id in child_ids}
        ranks: dict[tuple[str, str], int] = {}
        visited: set[str] = set()
        for root_id in sorted(self._universe - has_parent):
            stack: list[tuple[str, str | None]] = [(root_id, None)]
            while stack:
                node_id, parent_id = stack.pop()
                if parent_id is not None:
                    ranks.setdefault((parent_id, node_id), len(ranks))
                if node_id in visited:
                    continue
                visited.add(node_id)
                for child_id in reversed(children.get(node_id, ())):
                    stack.append((child_id, node_id))
        return ranks

    def _first_occurrence_ranks(self) -> dict[str, int]:
        """Return first-occurrence preorder ranks inside this scope.

        Also records the parent each node was first reached from, which is
        the unique first-visit path used to describe a consumer's prefix.

        Returns:
            Map from node ID to its first occurrence in the inlined traversal.
        """
        has_parent = {child_id for children in self._children.values() for child_id in children}
        ranks: dict[str, int] = {}
        visited: set[str] = set()
        for root_id in sorted(self._universe):
            if root_id in has_parent:
                continue
            stack: list[tuple[str, str | None]] = [(root_id, None)]
            while stack:
                node_id, parent_id = stack.pop()
                if node_id in visited:
                    continue
                visited.add(node_id)
                if parent_id is not None:
                    self._first_parent[node_id] = parent_id
                ranks[node_id] = len(ranks)
                for child_id in reversed(self._children.get(node_id, ())):
                    if child_id not in visited:
                        stack.append((child_id, node_id))
        for node_id in sorted(self._universe - visited):
            ranks[node_id] = len(ranks)
        return ranks

    def _handler_flush_keys(self, ordering: _HandlerOrdering) -> dict[str, tuple[float, int]] | None:
        """Return flush-point keys for notified handlers in this scope.

        Ansible runs handlers at section boundaries rather than where the
        builder declares them: after pre_tasks, after roles and tasks, and
        after post_tasks, or at an earlier explicit ``meta: flush_handlers``.
        The key gives each handler its position at the first such flush, so a
        handler notified in pre_tasks precedes the tasks section and a role
        handler notified in tasks follows it.

        Args:
            ordering: Graph facts describing sections, handlers, and
                notification edges.

        Returns:
            Map from handler ID to its flush key, or ``None`` when this scope
            has no single enclosing play or no handler.
        """
        handler_ids = ordering.handler_ids & self._universe
        play_ids = ordering.play_ids & self._universe
        if not handler_ids or len(play_ids) != 1:
            return None
        play_id = next(iter(play_ids))
        ranks = self._position_rank
        parent_of: dict[str, list[str]] = {}
        for parent_id, child_ids in self._children.items():
            for child_id in child_ids:
                parent_of.setdefault(child_id, []).append(parent_id)

        def top_level_child(node_id: str) -> str | None:
            frontier = [node_id]
            seen: set[str] = set()
            while frontier:
                current_id = frontier.pop()
                if current_id in seen or current_id == play_id:
                    continue
                seen.add(current_id)
                if play_id in parent_of.get(current_id, ()):
                    return current_id
                frontier.extend(parent_of.get(current_id, ()))
            return None

        def section_of(node_id: str) -> str | None:
            child_id = top_level_child(node_id)
            if child_id is None:
                return None
            return ordering.play_sections.get((play_id, child_id))

        ordered_sections = [
            (ordering.play_sections[(play_id, child_id)], child_id)
            for child_id in self._children.get(play_id, [])
            if (play_id, child_id) in ordering.play_sections
        ]

        def boundary(after_sections: frozenset[str]) -> float:
            for section, child_id in ordered_sections:
                if section not in after_sections:
                    return float(ranks.get(child_id, len(ranks)))
            return float(len(ranks)) + 1.0

        pre_boundary = boundary(frozenset({"pre_tasks"}))
        main_boundary = boundary(frozenset({"pre_tasks", "roles", "tasks"}))
        post_boundary = boundary(frozenset({"pre_tasks", "roles", "tasks", "post_tasks"}))

        def flush_for_source(source_id: str) -> float | None:
            section = section_of(source_id)
            if section == "pre_tasks":
                implicit = pre_boundary - 0.25
            elif section in {"roles", "tasks"}:
                implicit = main_boundary - 0.25
            elif section == "post_tasks":
                implicit = post_boundary - 0.25
            else:
                return None
            source_rank = ranks.get(source_id, len(ranks))
            explicit: float | None = None
            for flush_id in ordering.flush_task_ids & self._universe:
                if section_of(flush_id) != section:
                    continue
                flush_rank = ranks.get(flush_id, len(ranks))
                if flush_rank <= source_rank:
                    continue
                candidate = float(flush_rank) + 0.25
                if explicit is None or candidate < explicit:
                    explicit = candidate
            return explicit if explicit is not None and explicit < implicit else implicit

        anchors: dict[str, float] = {}
        for _ in range(len(handler_ids) + 1):
            changed = False
            for handler_id in sorted(handler_ids, key=lambda item: (ranks.get(item, len(ranks)), item)):
                if handler_id in anchors:
                    continue
                best: float | None = None
                for source_id in ordering.notify_sources.get(handler_id, []):
                    if source_id not in self._universe:
                        continue
                    candidate = anchors.get(source_id) if source_id in handler_ids else flush_for_source(source_id)
                    if candidate is not None and (best is None or candidate < best):
                        best = candidate
                if best is not None:
                    anchors[handler_id] = best
                    changed = True
            if not changed:
                break

        groups: dict[float, list[str]] = {}
        for handler_id, anchor in anchors.items():
            groups.setdefault(anchor, []).append(handler_id)
        keys: dict[str, tuple[float, int]] = {}
        for anchor, members in groups.items():
            for index, handler_id in enumerate(self._order_handler_group(members, ordering)):
                keys[handler_id] = (anchor, index)
        return keys

    def _order_handler_group(self, members: list[str], ordering: _HandlerOrdering) -> list[str]:
        """Order handlers that run at one flush, keeping notifier order.

        Args:
            members: Handler IDs flushed together.
            ordering: Graph facts describing notification edges.

        Returns:
            Handler IDs with notifiers before the handlers they notify.
        """
        member_set = set(members)
        remaining = sorted(members, key=lambda item: (self._position_rank.get(item, len(self._position_rank)), item))
        ordered: list[str] = []
        placed: set[str] = set()
        while remaining:
            ready = [
                handler_id
                for handler_id in remaining
                if all(
                    source_id in placed or source_id not in member_set
                    for source_id in ordering.notify_sources.get(handler_id, ())
                )
            ]
            next_id = ready[0] if ready else remaining[0]
            ordered.append(next_id)
            placed.add(next_id)
            remaining.remove(next_id)
        return ordered

    def _expansion_counts(self) -> _Expansion | None:
        """Count how often each node runs in the full inlined expansion.

        Returns:
            Expansion counts, or ``None`` when the positional graph is cyclic
            and the expansion does not terminate.
        """
        order_graph = nx.DiGraph()
        order_graph.add_nodes_from(self._universe)
        for parent_id, children in self._children.items():
            for child_id in children:
                order_graph.add_edge(parent_id, child_id)
        try:
            topological = list(nx.topological_sort(order_graph))
        except nx.NetworkXUnfeasible:
            return None
        roots = [node_id for node_id in topological if order_graph.in_degree(node_id) == 0]
        root_set = set(roots)
        counts: dict[str, int] = dict.fromkeys(self._universe, 0)
        for node_id in topological:
            if node_id in root_set:
                counts[node_id] += 1
            count = counts[node_id]
            for child_id in self._children.get(node_id, ()):
                counts[child_id] += count
        return _Expansion(topological=topological, roots=roots, counts=counts)

    def _occurrence_positions(self, expansion: _Expansion) -> dict[str, list[int]] | None:
        """Return every execution position of each node in this scope.

        Repeated includes make a node execute several times. Positions follow
        the positional tree with each include target expanded once per
        invocation, so the last position before a consumer is the definition
        that actually ran last.

        Args:
            expansion: Precomputed expansion counts.

        Returns:
            Map from node ID to its occurrence positions in execution order,
            or ``None`` when the expansion exceeds ``_MAX_OCCURRENCE_VISITS``.
        """
        if sum(expansion.counts.values()) > _MAX_OCCURRENCE_VISITS:
            return None
        remaining = dict(expansion.counts)
        positions: dict[str, list[int]] = {node_id: [] for node_id in self._universe}
        position = 0
        for root_id in expansion.roots:
            stack = [root_id]
            while stack:
                node_id = stack.pop()
                if remaining[node_id] <= 0:
                    continue
                remaining[node_id] -= 1
                positions[node_id].append(position)
                position += 1
                for child_id in reversed(self._children.get(node_id, ())):
                    if remaining[child_id] > 0:
                        stack.append(child_id)
        return positions

    def _subtree_lengths(self) -> dict[str, int]:
        """Return the number of emissions in one expansion of each node.

        Returns:
            Map from node ID to its expanded length, as exact integers even
            when the expansion is too large to materialize.
        """
        if self._lengths is not None:
            return self._lengths
        assert self._expansion is not None
        lengths: dict[str, int] = {}
        for node_id in reversed(self._expansion.topological):
            lengths[node_id] = 1 + sum(lengths[child_id] for child_id in self._children.get(node_id, ()))
        self._lengths = lengths
        return lengths

    def _ancestor_ids(self, node_id: str) -> set[str]:
        """Return the node and every positional ancestor above it.

        Args:
            node_id: Node whose lineage is needed.

        Returns:
            Set containing ``node_id`` and all nodes that can reach it.
        """
        cached = self._ancestors.get(node_id)
        if cached is not None:
            return cached
        ancestors = {node_id}
        stack = [node_id]
        while stack:
            current_id = stack.pop()
            for parent_id in self._parents.get(current_id, ()):
                if parent_id not in ancestors:
                    ancestors.add(parent_id)
                    stack.append(parent_id)
        self._ancestors[node_id] = ancestors
        return ancestors

    def _last_position_in_expansion(self, node_id: str, root_id: str) -> int:
        """Return the last position of a node in one expansion of a subtree.

        Walks the unique last-reaching child at each level, using expanded
        lengths so no occurrence list is materialized.

        Args:
            node_id: Node whose last occurrence is wanted.
            root_id: Subtree root; must reach ``node_id``.

        Returns:
            Zero-based position within one expansion of ``root_id``.
        """
        cache_key = (node_id, root_id)
        cached = self._last_in_expansion.get(cache_key)
        if cached is not None:
            return cached
        lengths = self._subtree_lengths()
        ancestors = self._ancestor_ids(node_id)
        position = 0
        current_id = root_id
        while current_id != node_id:
            children = self._children.get(current_id, [])
            selected = -1
            for index in range(len(children) - 1, -1, -1):
                if children[index] in ancestors:
                    selected = index
                    break
            if selected < 0:
                position = -1
                break
            position += 1 + sum(lengths[child_id] for child_id in children[:selected])
            current_id = children[selected]
        self._last_in_expansion[cache_key] = position
        return position

    def _prefix_segments(self, before_id: str) -> list[tuple[bool, str]]:
        """Describe the emissions before a consumer's first occurrence.

        Args:
            before_id: Consumer node.

        Returns:
            Ordered segments as ``(single, node_id)``. ``single`` segments
            emit only the node itself; other segments expand the node once.
        """
        if self._prefix_cache is not None and self._prefix_cache[0] == before_id:
            return self._prefix_cache[1]
        path: list[str] = []
        current_id: str | None = before_id
        while current_id is not None:
            path.append(current_id)
            current_id = self._first_parent.get(current_id)
        path.reverse()
        segments: list[tuple[bool, str]] = []
        for index, node_id in enumerate(path):
            segments.append((True, node_id))
            if index + 1 == len(path):
                break
            next_id = path[index + 1]
            children = self._children.get(node_id, [])
            try:
                next_index = children.index(next_id)
            except ValueError:
                next_index = 0
            segments.extend((False, child_id) for child_id in children[:next_index])
        self._prefix_cache = (before_id, segments)
        return segments

    def _compressed_position(self, node_id: str, before_id: str) -> int:
        """Order a node's last occurrence before a consumer without expansion.

        Args:
            node_id: Node to place.
            before_id: Consumer whose first occurrence bounds the sequence.

        Returns:
            A comparable position; larger values run later. ``-1`` when the
            node has no occurrence before the consumer.
        """
        assert self._expansion is not None
        segments = self._prefix_segments(before_id)
        lengths = self._subtree_lengths()
        stride = sum(lengths[root_id] for root_id in self._expansion.roots) + 1
        for index in range(len(segments) - 1, -1, -1):
            single, segment_id = segments[index]
            if single:
                if segment_id == node_id:
                    return index * stride
                continue
            if segment_id == node_id or segment_id in self._ancestor_ids(node_id):
                local = self._last_position_in_expansion(node_id, segment_id)
                if local >= 0:
                    return index * stride + local
        return -1

    def reaches(self, source_id: str, target_id: str) -> bool:
        """Return whether a non-empty execution path connects two nodes.

        Args:
            source_id: Start node.
            target_id: Destination node.

        Returns:
            True when a directed path of at least one edge connects them.
        """
        if source_id == target_id:
            return False
        source_component = self._component_of[source_id]
        target_component = self._component_of[target_id]
        if source_component == target_component:
            return True
        return bool(self._closure[source_component] & (1 << target_component))

    def in_cycle(self, node_id: str) -> bool:
        """Return whether a node lies on an execution cycle.

        Args:
            node_id: Node to check.

        Returns:
            True when the node can be reached from itself, for example a node
            on the cycle formed by a task file included twice in sequence.
        """
        component = self._component_of[node_id]
        return node_id in self._self_loops or self._component_sizes[component] > 1

    def is_repeated(self, node_id: str) -> bool:
        """Return whether a node executes more than once in this scope.

        Args:
            node_id: Node to check.

        Returns:
            True for include targets used several times in this scope and
            their contents.
        """
        return node_id in self._repeated

    def executes_before_itself(self, node_id: str) -> bool:
        """Return whether a node executes more than once on a cycle here.

        Args:
            node_id: Node to check.

        Returns:
            True when the node is repeated and lies on an execution cycle in
            this scope, so one execution can precede another.
        """
        return self.is_repeated(node_id) and self.in_cycle(node_id)

    def sort_key(self, node_id: str, before_id: str | None = None) -> tuple[int, int, str]:
        """Return a deterministic key ordered by execution precedence.

        Args:
            node_id: Node to key.
            before_id: Optional consumer. When given, a node that runs more
                than once is ranked by its last occurrence before the
                consumer's first occurrence.

        Returns:
            Component rank, execution position, and node ID, all scoped to
            this play. The node ID is the final tie-breaker when rank and
            position are equal.
        """
        position = self._position_rank.get(node_id, len(self._position_rank))
        if before_id is not None:
            if self._occurrences is not None:
                occurrences = self._occurrences.get(node_id)
                limit = self._occurrences.get(before_id)
                if occurrences and limit:
                    index = bisect_left(occurrences, limit[0]) - 1
                    if index >= 0:
                        position = occurrences[index]
            elif self._expansion is not None:
                position = self._compressed_position(node_id, before_id)
        return (self._rank.get(node_id, len(self._rank)), position, node_id)

    def orders_before(self, source_id: str, target_id: str) -> bool:
        """Return whether source appears earlier in this scope's traversal.

        Args:
            source_id: Candidate earlier node.
            target_id: Candidate later node.

        Returns:
            True when the first occurrence of source precedes the first
            occurrence of target.
        """
        return self._position_rank.get(source_id, len(self._position_rank)) < self._position_rank.get(
            target_id, len(self._position_rank)
        )

    def execution_key(self, node_id: str) -> tuple[float, int]:
        """Return a comparable execution position for a node.

        Args:
            node_id: Node to place.

        Returns:
            Flush key for a notified handler, otherwise the node's
            first-occurrence rank. Larger values run later.
        """
        if self._handler_keys is not None:
            handler_key = self._handler_keys.get(node_id)
            if handler_key is not None:
                return handler_key
        return (float(self._position_rank.get(node_id, len(self._position_rank))), 0)

    def handler_precedes(self, source_id: str, target_id: str) -> bool | None:
        """Order two nodes when a handler's flush point decides it.

        Args:
            source_id: Candidate earlier node.
            target_id: Candidate later node.

        Returns:
            ``True`` or ``False`` when either node is a notified handler, or
            ``None`` when normal execution-graph ordering applies.
        """
        if self._handler_keys is None:
            return None
        if source_id not in self._handler_keys and target_id not in self._handler_keys:
            return None
        return self.execution_key(source_id) < self.execution_key(target_id)


class _ExecutionOrderIndex:
    """Shared execution-order ranks and per-scope reachability for one graph.

    The index is built once per resolver so repeated L032 evaluations in the
    same play reuse one closure instead of repeating graph traversals.
    """

    def __init__(self, graph: ContentGraph) -> None:
        """Create the index for a graph.

        Args:
            graph: Graph whose execution order is indexed.
        """
        self._successors = {
            source_id: set(target_ids) for source_id, target_ids in graph.execution_successors().items()
        }
        self._universe = set(graph.g.nodes)
        self._reachability: dict[frozenset[str] | None, _ScopeReachability] = {}
        self._scope_key_memo: tuple[set[str], frozenset[str]] | None = None
        positional_children: dict[str, list[tuple[int, str]]] = {}
        include_edges: list[tuple[str, str]] = []
        static_role_edges: list[tuple[str, str, dict[str, object] | None, bool]] = []
        static_role_options: dict[tuple[str, str], list[object]] = {}
        play_sections: dict[tuple[str, str], str] = {}
        notify_sources: dict[str, list[str]] = {}
        for source_id, target_id, data in graph.g.edges(data=True):
            edge_type = data.get("edge_type", "")
            if edge_type in (EdgeType.NOTIFY.value, EdgeType.LISTEN.value):
                notify_sources.setdefault(target_id, []).append(source_id)
            if not graph.is_positional_edge(source_id, target_id, edge_type):
                continue
            section = data.get("play_section")
            if isinstance(section, str):
                play_sections[(source_id, target_id)] = section
            elif edge_type == EdgeType.DEPENDENCY.value:
                play_sections.setdefault((source_id, target_id), "roles")
            position = int(data.get("position") or 0)
            if edge_type == EdgeType.DEPENDENCY.value:
                # A positional DEPENDENCY edge is a static role invocation
                # (play/role -> role), which runs the role like an include.
                raw_options = data.get("role_invocation_options")
                options = raw_options if isinstance(raw_options, dict) else None
                target_node = graph.get_node(target_id)
                metadata = getattr(target_node, "role_metadata", None)
                metadata = metadata if isinstance(metadata, dict) else {}
                allows_duplicates = bool(metadata.get("allow_duplicates")) or bool(
                    options is not None and options.get("allow_duplicates")
                )
                seen = static_role_options.setdefault((source_id, target_id), [])
                if not allows_duplicates and any(options == previous for previous in seen):
                    # Ansible runs identical static role entries once, so a
                    # duplicate entry is not a second execution.
                    continue
                seen.append(options)
                include_edges.append((source_id, target_id))
                static_role_edges.append((source_id, target_id, options, allows_duplicates))
            elif edge_type in (EdgeType.INCLUDE.value, EdgeType.IMPORT.value):
                include_edges.append((source_id, target_id))
            positional_children.setdefault(source_id, []).append((position, target_id))
        self._positional_children = positional_children
        self._include_edges = include_edges
        self._static_role_edges = static_role_edges
        self._handler_ordering = _HandlerOrdering(
            handler_ids=frozenset(node.node_id for node in graph.nodes() if node.node_type == NodeType.HANDLER),
            play_ids=frozenset(node.node_id for node in graph.nodes() if node.node_type == NodeType.PLAY),
            play_sections=play_sections,
            notify_sources=notify_sources,
            flush_task_ids=frozenset(
                node.node_id
                for node in graph.nodes()
                if node.node_type in {NodeType.TASK, NodeType.HANDLER} and self._is_flush_handlers(node)
            ),
        )

    @staticmethod
    def _is_flush_handlers(node: ContentNode) -> bool:
        """Return whether a node runs ``meta: flush_handlers``.

        Args:
            node: Candidate task or handler node.

        Returns:
            True when the node's module command flushes handlers.
        """
        module = (node.module or "").rsplit(".", maxsplit=1)[-1]
        if module != "meta":
            return False
        options = node.module_options or {}
        command = options.get("free_form") or options.get("_raw_params") or options.get("_raw") or options.get("cmd")
        return isinstance(command, str) and command.strip() == "flush_handlers"

    def _scope_key(self, scope: set[str] | None) -> frozenset[str] | None:
        """Return the cache key for a play scope.

        One scope object is passed to many ordered lookups during a single
        query, so the conversion is memoized for the most recently used scope
        instead of being rebuilt for every reachability, ordering, or
        repetition check. Callers must not mutate a scope while it is in use.

        Args:
            scope: Optional play scope; ``None`` means the whole graph.

        Returns:
            ``None`` for the whole graph, otherwise the scope as a frozenset.
        """
        if scope is None:
            return None
        memo = self._scope_key_memo
        if memo is not None and memo[0] is scope:
            return memo[1]
        key = frozenset(scope)
        self._scope_key_memo = (scope, key)
        return key

    def scoped(self, scope: set[str] | None) -> _ScopeReachability:
        """Return the cached execution facts for a play scope.

        Args:
            scope: Optional play scope; ``None`` means the whole graph.

        Returns:
            Cached reachability, ordering, and repetition facts for the scope.
        """
        key = self._scope_key(scope)
        cached = self._reachability.get(key)
        if cached is None:
            universe = self._universe if key is None else set(key) & self._universe
            cached = _ScopeReachability(
                self._successors,
                universe,
                self._positional_children,
                self._include_edges,
                self._static_role_edges,
                self._handler_ordering,
            )
            self._reachability[key] = cached
        return cached


# ---------------------------------------------------------------------------
# Resolver
# ---------------------------------------------------------------------------

_INHERITED_PROPERTIES = frozenset(
    {
        "become",
        "environment",
        "no_log",
        "ignore_errors",
        "tags",
    }
)

_PROVENANCE_BY_NODE_TYPE: dict[NodeType, ProvenanceSource] = {
    NodeType.TASK: ProvenanceSource.LOCAL,
    NodeType.HANDLER: ProvenanceSource.LOCAL,
    NodeType.BLOCK: ProvenanceSource.BLOCK,
    NodeType.PLAY: ProvenanceSource.PLAY,
    NodeType.PLAYBOOK: ProvenanceSource.PLAYBOOK,
    NodeType.ROLE: ProvenanceSource.ROLE_VAR,
    NodeType.TASKFILE: ProvenanceSource.LOCAL,
    NodeType.VARS_FILE: ProvenanceSource.VARS_FILE,
}


class VariableProvenanceResolver:
    """Resolves variable bindings and property origins for ContentGraph nodes.

    Walk order follows Ansible's precedence rules (simplified):
    local task vars > block vars > role vars > play vars > role defaults
    > playbook vars > vars_files > inventory vars > external.
    """

    def __init__(self, graph: ContentGraph) -> None:
        """Create a resolver bound to a content graph.

        Args:
            graph: ``ContentGraph`` to walk for scope and data-flow edges.
        """
        self._graph = graph
        self._execution_index: _ExecutionOrderIndex | None = None
        self._runtime_sources_cache: dict[tuple[str, frozenset[str] | None], dict[str, set[str]]] = {}

    def _execution_order_index(self) -> _ExecutionOrderIndex:
        """Return the lazily built execution-order index for this graph.

        Returns:
            Shared index reused across evaluations by this resolver.
        """
        if self._execution_index is None:
            self._execution_index = _ExecutionOrderIndex(self._graph)
        return self._execution_index

    def resolve_variables(
        self,
        node_id: str,
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
        positional_scope: set[str] | None = None,
        positional_path: tuple[str, ...] | None = None,
    ) -> dict[str, VariableProvenance]:
        """Resolve all variables in scope for a node.

        Returns a dict mapping variable names to their provenance.
        Variables from higher-precedence scopes shadow lower ones.

        Args:
            node_id: Graph node id whose effective variable scope is resolved.
            play_context_id: Optional play node id scoping shared included
                tasks (mirrors ``positional_ancestors`` play disambiguation).
            play_scope: Optional precomputed play scope for ``play_context_id``.
            positional_scope: Optional subset of positional nodes used to
                resolve one include path while ``play_scope`` continues to
                bound runtime data-flow definitions to the enclosing play.
            positional_path: Ordered node IDs on the selected include path.

        Returns:
            Map from variable name to ``VariableProvenance`` (shadowing applied).
        """
        result: dict[str, VariableProvenance] = {}
        node = self._graph.get_node(node_id)
        if node is None:
            return result

        scope_chain = self._build_scope_chain(node_id, play_context_id, play_scope, positional_scope)
        runtime_scope = play_scope
        if play_context_id is not None and runtime_scope is None:
            runtime_scope = self._graph.play_scoped_node_ids(play_context_id)

        for scope_node in scope_chain:
            source = _PROVENANCE_BY_NODE_TYPE.get(scope_node.node_type, ProvenanceSource.EXTERNAL)

            if scope_node.node_type == NodeType.ROLE:
                for name, value in scope_node.default_variables.items():
                    if name not in result:
                        result[name] = VariableProvenance(
                            name=name,
                            value=value,
                            source=ProvenanceSource.ROLE_DEFAULT,
                            defining_node_id=scope_node.node_id,
                            file_path=scope_node.file_path,
                            line=scope_node.line_start,
                        )
                for name, value in scope_node.role_variables.items():
                    result[name] = VariableProvenance(
                        name=name,
                        value=value,
                        source=ProvenanceSource.ROLE_VAR,
                        defining_node_id=scope_node.node_id,
                        file_path=scope_node.file_path,
                        line=scope_node.line_start,
                    )
            else:
                for name, value in scope_node.variables.items():
                    if scope_node == node or name not in result:
                        result[name] = VariableProvenance(
                            name=name,
                            value=value,
                            source=source,
                            defining_node_id=scope_node.node_id,
                            file_path=scope_node.file_path,
                            line=scope_node.line_start,
                        )

            self._collect_vars_file_vars(scope_node, result)

        self._collect_runtime_vars(
            node_id,
            result,
            play_scope=runtime_scope,
            play_context_id=play_context_id,
            positional_scope=positional_scope,
            positional_path=positional_path,
        )
        self._collect_loop_vars(node, result)

        return result

    def resolve_all_definitions(
        self,
        node_id: str,
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> dict[str, list[VariableProvenance]]:
        """Return every variable definition visible to a node, without shadowing.

        Unlike ``resolve_variables()`` which returns only the winning
        definition, this returns *all* definitions at every scope level,
        ordered from innermost scope (self) to outermost (root).  Useful
        for detecting ineffective overrides (L034) where a lower-precedence
        definition is shadowed by a higher one.

        Args:
            node_id: Graph node id whose full variable scope is resolved.
            play_context_id: Optional play node id scoping shared included tasks.
            play_scope: Optional precomputed play scope for ``play_context_id``.

        Returns:
            Map from variable name to list of ``VariableProvenance`` entries
            (innermost scope first).
        """
        result: dict[str, list[VariableProvenance]] = {}
        node = self._graph.get_node(node_id)
        if node is None:
            return result

        scope_chain = self._build_scope_chain(node_id, play_context_id, play_scope)
        runtime_scope = play_scope
        if play_context_id is not None and runtime_scope is None:
            runtime_scope = self._graph.play_scoped_node_ids(play_context_id)

        for scope_node in scope_chain:
            source = _PROVENANCE_BY_NODE_TYPE.get(scope_node.node_type, ProvenanceSource.EXTERNAL)

            if scope_node.node_type == NodeType.ROLE:
                for name, value in scope_node.default_variables.items():
                    result.setdefault(name, []).append(
                        VariableProvenance(
                            name=name,
                            value=value,
                            source=ProvenanceSource.ROLE_DEFAULT,
                            defining_node_id=scope_node.node_id,
                            file_path=scope_node.file_path,
                            line=scope_node.line_start,
                        )
                    )
                for name, value in scope_node.role_variables.items():
                    result.setdefault(name, []).append(
                        VariableProvenance(
                            name=name,
                            value=value,
                            source=ProvenanceSource.ROLE_VAR,
                            defining_node_id=scope_node.node_id,
                            file_path=scope_node.file_path,
                            line=scope_node.line_start,
                        )
                    )
            else:
                for name, value in scope_node.variables.items():
                    result.setdefault(name, []).append(
                        VariableProvenance(
                            name=name,
                            value=value,
                            source=source,
                            defining_node_id=scope_node.node_id,
                            file_path=scope_node.file_path,
                            line=scope_node.line_start,
                        )
                    )

            self._collect_vars_file_all(scope_node, result)

        self._collect_runtime_vars_all(
            node_id,
            result,
            play_context_id=play_context_id,
            play_scope=runtime_scope,
        )
        self._collect_loop_vars_all(node, result)

        return result

    def preceding_runtime_definitions(
        self,
        node_id: str,
        variable_names: Iterable[str],
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> dict[str, list[VariableProvenance]]:
        """Return earlier runtime definitions of the given variable names.

        ``resolve_variables()`` only surfaces register/set_fact producers
        that the node *references* through ``DATA_FLOW`` edges.  Redefinition
        analysis needs the opposite: a node that assigns a name again without
        reading it.  This collects register/set_fact producers of the names
        that execute before ``node_id`` on a reachable path.

        Args:
            node_id: Task or handler node that defines the names.
            variable_names: Variable names the node defines locally.
            play_context_id: Optional enclosing play node id used to
                disambiguate shared included tasks.
            play_scope: Optional precomputed scope for ``play_context_id``.

        Returns:
            Map from variable name to preceding definitions in execution order.
        """
        result: dict[str, list[VariableProvenance]] = {}
        node = self._graph.get_node(node_id)
        names = set(variable_names)
        if node is None or not names:
            return result

        scope = play_scope
        if scope is None and play_context_id is not None:
            scope = self._graph.play_scoped_node_ids(play_context_id)
        candidate_ids = scope if scope is not None else {candidate.node_id for candidate in self._graph.nodes()}

        sources_by_name: dict[str, set[str]] = {}
        for candidate_id in candidate_ids:
            if candidate_id == node_id:
                continue
            candidate = self._graph.get_node(candidate_id)
            if candidate is None:
                continue
            if candidate.node_type == NodeType.HANDLER and not self._handler_can_run(candidate_id, scope):
                continue
            defined_names = set(candidate.set_facts)
            if candidate.register:
                defined_names.add(candidate.register)
            for name in defined_names & names:
                sources_by_name.setdefault(name, set()).add(candidate_id)

        if self._execution_order_index().scoped(scope).executes_before_itself(node_id):
            # A shared task file included twice executes the same node again,
            # so its own earlier execution is a preceding definition.
            own_names = set(node.set_facts)
            if node.register:
                own_names.add(node.register)
            for name in own_names & names:
                sources_by_name.setdefault(name, set()).add(node_id)

        for name, source_ids in sources_by_name.items():
            applicable = {
                source_id
                for source_id in source_ids
                if self._runtime_source_precedes(
                    source_id,
                    node_id,
                    play_context_id=play_context_id,
                    play_scope=scope,
                )
            }
            for source_id in self._order_runtime_sources(applicable, scope, node_id):
                source_node = self._graph.get_node(source_id)
                if source_node is None:
                    continue
                result.setdefault(name, []).append(
                    VariableProvenance(
                        name=name,
                        value=source_node.set_facts.get(name),
                        source=ProvenanceSource.RUNTIME,
                        defining_node_id=source_node.node_id,
                        file_path=source_node.file_path,
                        line=source_node.line_start,
                    )
                )
        return result

    def _node_defines_variable(self, current_id: str, variable_name: str, *, include_runtime: bool) -> bool:
        """Return whether a node directly defines a variable (vars, role vars, includes).

        Args:
            current_id: Node ID to inspect.
            variable_name: Variable to look for.
            include_runtime: Also accept loop-registered runtime values.

        Returns:
            True if the node directly defines the variable.
        """
        node = self._graph.get_node(current_id)
        if node is None:
            return False
        if variable_name in node.variables:
            return True
        if node.node_type == NodeType.ROLE and (
            variable_name in node.default_variables or variable_name in node.role_variables
        ):
            return True
        for target_id, _attrs in self._graph.edges_from(current_id, EdgeType.VARS_INCLUDE):
            vars_file = self._graph.get_node(target_id)
            if vars_file is not None and variable_name in vars_file.variables:
                return True
        if include_runtime and node.loop is not None:
            loop_control = node.loop_control or {}
            loop_var = loop_control.get("loop_var", "item")
            index_var = loop_control.get("index_var")
            if variable_name in (loop_var, index_var):
                return True
        return False

    def variables_defined_on_all_paths(
        self,
        node_id: str,
        *,
        play_context_id: str,
        play_scope: set[str] | None = None,
    ) -> set[str]:
        """Return variables available on every positional path to a task.

        Shared include nodes may have several parents within one play. A
        normal play-scoped resolution merges those parents, which is useful
        for collecting possible definitions but too permissive for L039:
        a variable defined on only one include path is not safe to assume on
        every execution. This method retains only names defined along every
        parent path while still honoring task variables, vars-file edges,
        runtime data-flow inputs, loop variables, and playbook-level scope.

        Args:
            node_id: Task or handler whose variable names are checked.
            play_context_id: Enclosing PLAY node that scopes the paths.
            play_scope: Optional precomputed scope for ``play_context_id``.

        Returns:
            Variable names defined on all paths from the task to its play.
        """
        scope = play_scope if play_scope is not None else self._graph.play_scoped_node_ids(play_context_id)
        candidates = set(
            self.resolve_variables(
                node_id,
                play_context_id=play_context_id,
                play_scope=scope,
            )
        )
        playbook_ancestors = self._graph.ancestors(play_context_id)
        resolved: set[str] = set()

        runtime_sources = self._runtime_source_ids_by_name(node_id, scope)
        consumer_ancestors = self._positional_ancestor_ids(node_id, scope)
        consumer_include_boundaries = {
            ancestor_id
            for ancestor_id in consumer_ancestors
            if self._is_include_task(self._graph.get_node(ancestor_id))
        }
        nearest_boundaries, has_direct_path = self._nearest_include_boundaries(
            node_id,
            play_context_id=play_context_id,
            play_scope=scope,
        )

        for variable_name in candidates:
            runtime_coverage: set[str] = set()
            direct_runtime = False
            for source_id in runtime_sources.get(variable_name, set()):
                source_context = self._runtime_source_context_ids(
                    source_id,
                    play_context_id=play_context_id,
                    play_scope=scope,
                )
                source_boundaries = {
                    context_id
                    for context_id in source_context
                    if self._is_include_task(self._graph.get_node(context_id))
                }

                shared_boundaries = source_boundaries & consumer_include_boundaries
                for boundary_id in shared_boundaries:
                    branch_scope = self._positional_descendant_ids(boundary_id, scope)
                    branch_scope.discard(boundary_id)
                    if self._execution_reaches(source_id, node_id, branch_scope):
                        runtime_coverage.add(boundary_id)

                for boundary_id in nearest_boundaries:
                    target_ancestors = self._positional_ancestor_ids(boundary_id, scope)
                    target_boundaries = {
                        ancestor_id
                        for ancestor_id in target_ancestors
                        if self._is_include_task(self._graph.get_node(ancestor_id))
                    }
                    shared_target_boundaries = source_boundaries & target_boundaries
                    if shared_target_boundaries:
                        for shared_id in shared_target_boundaries:
                            branch_scope = self._positional_descendant_ids(shared_id, scope)
                            branch_scope.discard(shared_id)
                            if self._execution_reaches(source_id, node_id, branch_scope):
                                runtime_coverage.add(shared_id)
                    elif self._execution_reaches(source_id, boundary_id, scope):
                        runtime_coverage.add(boundary_id)

                if has_direct_path and self._execution_reaches(source_id, node_id, scope):
                    direct_runtime = True

            path_cache: dict[tuple[str, bool], bool] = {}
            in_progress: set[tuple[str, bool]] = set()

            def defined_on_all_paths(
                current_id: str,
                saw_include: bool = False,
                *,
                variable_name: str = variable_name,
                runtime_coverage: set[str] = runtime_coverage,
                direct_runtime: bool = direct_runtime,
                path_cache: dict[tuple[str, bool], bool] = path_cache,
                in_progress: set[tuple[str, bool]] = in_progress,
            ) -> bool:
                state = (current_id, saw_include)
                if state in path_cache:
                    return path_cache[state]
                if state in in_progress:
                    return False
                if self._node_defines_variable(current_id, variable_name, include_runtime=current_id == node_id):
                    path_cache[state] = True
                    return True
                if current_id in runtime_coverage:
                    path_cache[state] = True
                    return True

                current_node = self._graph.get_node(current_id)
                saw_include = saw_include or self._is_include_task(current_node)
                if current_id == play_context_id:
                    value = (
                        direct_runtime
                        and not saw_include
                        or any(
                            self._node_defines_variable(ancestor.node_id, variable_name, include_runtime=False)
                            for ancestor in playbook_ancestors
                        )
                    )
                    path_cache[state] = value
                    return value

                parents = self._positional_parent_ids(current_id, scope)
                if not parents:
                    path_cache[state] = False
                    return False
                in_progress.add(state)
                try:
                    value = all(defined_on_all_paths(parent_id, saw_include) for parent_id in parents)
                finally:
                    in_progress.discard(state)
                path_cache[state] = value
                return value

            if defined_on_all_paths(node_id):
                resolved.add(variable_name)

        return resolved

    def _runtime_source_ids_by_name(
        self,
        node_id: str,
        play_scope: set[str] | None,
    ) -> dict[str, set[str]]:
        """Return runtime producers for referenced names, restored per play.

        Graph construction currently wires DATA_FLOW edges from a graph-wide
        name map. A shared task can therefore point to a producer in another
        play even when this play has its own producer for the same name. The
        edge identifies referenced runtime names; when a play scope is known,
        recover matching producers from that scope before resolving values.

        Args:
            node_id: Consumer task node ID.
            play_scope: Optional enclosing-play node IDs.

        Returns:
            Runtime variable names mapped to producer node IDs.
        """
        cache_key = (node_id, None if play_scope is None else frozenset(play_scope))
        cached = self._runtime_sources_cache.get(cache_key)
        if cached is not None:
            return cached

        referenced_names: set[str] = set()
        direct_sources: set[str] = set()
        for source_id, _attrs in self._graph.edges_to(node_id, EdgeType.DATA_FLOW):
            source = self._graph.get_node(source_id)
            if source is None:
                continue
            direct_sources.add(source_id)
            if source.register:
                referenced_names.add(source.register)
            referenced_names.update(source.set_facts)

        result: dict[str, set[str]] = {}
        if play_scope is None:
            source_ids = direct_sources
        else:
            source_ids = set()
            for candidate_id in play_scope:
                candidate = self._graph.get_node(candidate_id)
                if candidate is None:
                    continue
                if candidate.register in referenced_names or referenced_names & candidate.set_facts.keys():
                    source_ids.add(candidate_id)

        for source_id in source_ids:
            source = self._graph.get_node(source_id)
            if source is None:
                continue
            if source.register and source.register in referenced_names:
                result.setdefault(source.register, set()).add(source_id)
            for variable_name in source.set_facts:
                if variable_name in referenced_names:
                    result.setdefault(variable_name, set()).add(source_id)
        self._runtime_sources_cache[cache_key] = result
        return result

    def _order_runtime_sources(
        self,
        source_ids: set[str],
        scope: set[str] | None,
        before_id: str | None = None,
    ) -> list[str]:
        """Order runtime producers by execution precedence, not node ID.

        Uses the shared execution-order index instead of pairwise reachability
        searches, so cost stays near-linear in the number of producers.

        Args:
            source_ids: Applicable runtime producer node IDs.
            scope: Optional node IDs limiting execution-order comparisons.
            before_id: Optional consumer the producers are ordered relative
                to, so a repeated producer uses its last run before it.

        Returns:
            Producer IDs in execution order, with deterministic ordering for
            incomparable producers.
        """
        scoped = self._execution_order_index().scoped(scope)
        return sorted(source_ids, key=lambda source_id: scoped.sort_key(source_id, before_id))

    def _runtime_source_context_ids(
        self,
        source_id: str,
        *,
        play_context_id: str | None,
        play_scope: set[str] | None,
    ) -> set[str]:
        """Return producer path nodes up to each include boundary.

        Ordinary play/block tasks are shared execution context for later
        tasks in that play. For producers nested in include/import task files,
        include the producer lineage through its include task but stop there;
        ancestors above that boundary are shared context, not path identity.

        Args:
            source_id: Runtime producer node ID.
            play_context_id: Enclosing play ID, if available.
            play_scope: Optional node IDs limiting traversal to that play.

        Returns:
            Producer and ancestor node IDs below each include/import edge.
            An empty set means the producer is ordinary play/block context.
        """
        stack: list[tuple[str, frozenset[str]]] = [(source_id, frozenset({source_id}))]
        seen: set[tuple[str, frozenset[str]]] = set()
        context_ids: set[str] = set()
        while stack:
            current_id, lineage = stack.pop()
            state = (current_id, lineage)
            if state in seen:
                continue
            seen.add(state)
            for parent_id, attrs in self._graph.edges_to(current_id):
                edge_type = attrs.get("edge_type")
                if edge_type not in {EdgeType.CONTAINS.value, EdgeType.INCLUDE.value, EdgeType.IMPORT.value}:
                    continue
                if play_scope is not None and parent_id not in play_scope:
                    continue
                if edge_type in {EdgeType.INCLUDE.value, EdgeType.IMPORT.value}:
                    context_ids.update(lineage)
                    context_ids.add(parent_id)
                    continue
                parent = self._graph.get_node(parent_id)
                parent_module = (parent.module or "").rsplit(".", maxsplit=1)[-1] if parent is not None else ""
                if parent_module in {
                    "include_role",
                    "include_tasks",
                    "import_role",
                    "import_tasks",
                }:
                    context_ids.update(lineage)
                    context_ids.add(parent_id)
                    continue
                if parent_id != play_context_id:
                    stack.append((parent_id, lineage | {parent_id}))
        return context_ids

    def _positional_parent_ids(self, node_id: str, scope: set[str]) -> list[str]:
        """Return in-scope positional parents, including static role edges.

        Args:
            node_id: Node whose parent nodes are selected.
            scope: Node IDs permitted in the current play context.

        Returns:
            Sorted parent IDs that form the node's execution context.
        """
        parents = {
            parent_id
            for edge_type in (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT)
            for parent_id, _attrs in self._graph.edges_to(node_id, edge_type)
            if parent_id in scope
        }
        node = self._graph.get_node(node_id)
        if node is not None and node.node_type == NodeType.ROLE:
            for parent_id, _attrs in self._graph.edges_to(node_id, EdgeType.DEPENDENCY):
                parent = self._graph.get_node(parent_id)
                if parent_id in scope and parent is not None and parent.node_type in {NodeType.PLAY, NodeType.ROLE}:
                    parents.add(parent_id)
        return sorted(parents)

    def _positional_ancestor_ids(self, node_id: str, scope: set[str]) -> set[str]:
        """Return all positional ancestors inside a play scope.

        Args:
            node_id: Node whose ancestors are collected.
            scope: Node IDs permitted in the current play context.

        Returns:
            In-scope positional ancestors, including role dependency parents.
        """
        ancestors: set[str] = set()
        pending = [node_id]
        while pending:
            current_id = pending.pop()
            for parent_id in self._positional_parent_ids(current_id, scope):
                if parent_id not in ancestors:
                    ancestors.add(parent_id)
                    pending.append(parent_id)
        return ancestors

    def _nearest_include_boundaries(
        self,
        node_id: str,
        *,
        play_context_id: str | None,
        play_scope: set[str],
    ) -> tuple[set[str], bool]:
        """Find nearest include parents on each path without enumerating paths.

        Args:
            node_id: Consumer task whose paths are examined.
            play_context_id: Play node where positional traversal stops.
            play_scope: Node IDs reachable from the selected play.

        Returns:
            Include-task IDs that are nearest on at least one path and whether
            at least one path reaches the play without crossing an include.
        """
        cache: dict[str, tuple[set[str], bool]] = {}
        in_progress: set[str] = set()

        def walk(current_id: str) -> tuple[set[str], bool]:
            if current_id in cache:
                cached_boundaries, direct = cache[current_id]
                return set(cached_boundaries), direct
            if current_id in in_progress:
                return set(), False
            if current_id == play_context_id:
                return set(), True

            parents = self._positional_parent_ids(current_id, play_scope)
            if not parents:
                return set(), play_context_id is None

            boundaries: set[str] = set()
            has_direct_path = False
            in_progress.add(current_id)
            try:
                for parent_id in parents:
                    if self._is_include_task(self._graph.get_node(parent_id)):
                        boundaries.add(parent_id)
                    else:
                        parent_boundaries, parent_has_direct = walk(parent_id)
                        boundaries.update(parent_boundaries)
                        has_direct_path = has_direct_path or parent_has_direct
            finally:
                in_progress.discard(current_id)

            cache[current_id] = (set(boundaries), has_direct_path)
            return boundaries, has_direct_path

        return walk(node_id)

    def _execution_reaches(self, source_id: str, target_id: str, scope: set[str] | None) -> bool:
        """Return whether a source precedes a target in the execution graph.

        Args:
            source_id: Candidate runtime producer.
            target_id: Consumer or include task that begins its path.
            scope: Optional play scope restricting traversal.

        Returns:
            True when an execution-order path exists from source to target.
        """
        if source_id == target_id or (scope is not None and (source_id not in scope or target_id not in scope)):
            return False
        return self._execution_order_index().scoped(scope).reaches(source_id, target_id)

    def _positional_descendant_ids(self, root_id: str, scope: set[str]) -> set[str]:
        """Return descendants reachable from a node through positional edges.

        Args:
            root_id: Node whose positional subtree is selected.
            scope: Node IDs allowed in the subtree.

        Returns:
            The root and all in-scope positional descendants.
        """
        descendants = {root_id}
        pending = [root_id]
        while pending:
            current_id = pending.pop()
            for edge_type in (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT):
                for child_id, _attrs in self._graph.edges_from(current_id, edge_type):
                    if child_id in scope and child_id not in descendants:
                        descendants.add(child_id)
                        pending.append(child_id)
        return descendants

    @staticmethod
    def _is_include_task(node: ContentNode | None) -> bool:
        """Return whether a node invokes a task/role include or import.

        Args:
            node: Candidate graph node.

        Returns:
            True when the node invokes an include/import module.
        """
        module = (node.module or "").rsplit(".", maxsplit=1)[-1] if node is not None else ""
        return module in {"include_role", "include_tasks", "import_role", "import_tasks"}

    def resolve_property_origins(
        self,
        node_id: str,
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> dict[str, PropertyOrigin]:
        """Find the defining scope for each inherited property.

        For ``become``, ``environment``, ``no_log``, etc., walks up the
        ancestry to find the nearest scope where the property is defined.

        Args:
            node_id: Graph node id whose inherited properties are attributed.
            play_context_id: Optional play node id scoping shared included tasks.
            play_scope: Optional precomputed play scope for ``play_context_id``.

        Returns:
            Map from property name to ``PropertyOrigin`` for defined properties only.
        """
        result: dict[str, PropertyOrigin] = {}
        node = self._graph.get_node(node_id)
        if node is None:
            return result

        scope_chain = self._build_scope_chain(node_id, play_context_id, play_scope)

        for prop_name in _INHERITED_PROPERTIES:
            for scope_node in scope_chain:
                value = getattr(scope_node, prop_name, None)
                if value is not None:
                    result[prop_name] = PropertyOrigin(
                        property_name=prop_name,
                        value=value,
                        defining_node_id=scope_node.node_id,
                        file_path=scope_node.file_path,
                        line=scope_node.line_start,
                    )
                    break

        return result

    def _build_scope_chain(
        self,
        node_id: str,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
        positional_scope: set[str] | None = None,
    ) -> list[ContentNode]:
        """Build the variable scope chain (self first, root last).

        With ``play_context_id`` set, positional ancestors (CONTAINS,
        INCLUDE, IMPORT) within that play's subtree disambiguate shared
        included tasks; the play's own unscoped ancestors (playbook, root)
        are appended so playbook-level variables keep resolving.

        Args:
            node_id: Node to resolve scope for.
            play_context_id: Optional play node id for shared includes.
            play_scope: Optional precomputed play scope for ``play_context_id``.
            positional_scope: Optional subset of positional nodes for one
                include path; defaults to the full play scope when omitted.

        Returns:
            The node (if present) followed by ancestors toward the root.
        """
        chain: list[ContentNode] = []
        node = self._graph.get_node(node_id)
        if node is not None:
            chain.append(node)
        if play_context_id is not None or positional_scope is not None:
            scope = positional_scope
            if scope is None and play_context_id is not None:
                scope = play_scope if play_scope is not None else self._graph.play_scoped_node_ids(play_context_id)
            if scope is None:
                scope = self._graph.positional_ancestor_ids(node_id) | {node_id}
            chain.extend(self._graph.play_scoped_positional_ancestors(node_id, scope))
            seen = {n.node_id for n in chain}
            if play_context_id is not None:
                for ancestor in self._graph.ancestors(play_context_id):
                    if ancestor.node_id not in seen:
                        seen.add(ancestor.node_id)
                        chain.append(ancestor)
        else:
            chain.extend(self._graph.ancestors(node_id))
        return chain

    def _collect_vars_file_vars(
        self,
        scope_node: ContentNode,
        result: dict[str, VariableProvenance],
    ) -> None:
        """Collect variables from vars_files linked to a scope node.

        Args:
            scope_node: Play, role, or other node with ``VARS_INCLUDE`` outgoing edges.
            result: Mutable provenance map updated in place.
        """
        for target_id, _attrs in self._graph.edges_from(scope_node.node_id, EdgeType.VARS_INCLUDE):
            vf_node = self._graph.get_node(target_id)
            if vf_node is None:
                continue
            for name, value in vf_node.variables.items():
                if name not in result:
                    result[name] = VariableProvenance(
                        name=name,
                        value=value,
                        source=ProvenanceSource.VARS_FILE,
                        defining_node_id=vf_node.node_id,
                        file_path=vf_node.file_path,
                        line=vf_node.line_start,
                    )

    def _collect_vars_file_all(
        self,
        scope_node: ContentNode,
        result: dict[str, list[VariableProvenance]],
    ) -> None:
        """Collect vars_file definitions into a multi-definition map.

        Args:
            scope_node: Scope node with potential ``VARS_INCLUDE`` edges.
            result: Multi-definition map updated in place.
        """
        for target_id, _attrs in self._graph.edges_from(scope_node.node_id, EdgeType.VARS_INCLUDE):
            vf_node = self._graph.get_node(target_id)
            if vf_node is None:
                continue
            for name, value in vf_node.variables.items():
                result.setdefault(name, []).append(
                    VariableProvenance(
                        name=name,
                        value=value,
                        source=ProvenanceSource.VARS_FILE,
                        defining_node_id=vf_node.node_id,
                        file_path=vf_node.file_path,
                        line=vf_node.line_start,
                    )
                )

    def _positional_path_from_scope(
        self,
        node_id: str,
        play_context_id: str | None,
        positional_scope: set[str],
    ) -> tuple[str, ...]:
        """Recover the ordered selected path from its node-ID scope.

        Args:
            node_id: Consumer node at the start of the path.
            play_context_id: Optional enclosing play where the path ends.
            positional_scope: Node IDs from one selected path.

        Returns:
            Ordered node IDs from the consumer toward the play or root.
        """
        path = [node_id]
        seen = {node_id}
        current_id = node_id
        while current_id != play_context_id:
            parents = self._positional_parent_ids(current_id, positional_scope)
            if not parents:
                break
            parent_id = parents[0]
            if parent_id in seen:
                break
            path.append(parent_id)
            seen.add(parent_id)
            current_id = parent_id
        return tuple(path)

    def _collect_runtime_vars(
        self,
        node_id: str,
        result: dict[str, VariableProvenance],
        *,
        play_scope: set[str] | None = None,
        play_context_id: str | None = None,
        positional_scope: set[str] | None = None,
        positional_path: tuple[str, ...] | None = None,
    ) -> None:
        """Collect variables from data_flow edges (register/set_fact).

        Args:
            node_id: Consumer task node id.
            result: Mutable provenance map updated in place.
            play_scope: Optional enclosing-play scope used to exclude runtime
                definitions from other plays sharing an included task.
            play_context_id: Optional enclosing play used to check whether a
                runtime producer belongs to the selected include path.
            positional_scope: Optional positional path for the consumer task.
            positional_path: Ordered node IDs on the selected consumer path.
        """
        sources_by_name = self._runtime_source_ids_by_name(node_id, play_scope)
        source_ids = {source_id for ids in sources_by_name.values() for source_id in ids}
        applicable_sources: set[str] = set()
        selected_path = positional_path
        if positional_scope is not None and selected_path is None:
            selected_path = self._positional_path_from_scope(node_id, play_context_id, positional_scope)
        for source_id in source_ids:
            if positional_scope is not None:
                if not self._runtime_source_applies_to_path(
                    source_id,
                    node_id=node_id,
                    play_context_id=play_context_id,
                    play_scope=play_scope,
                    positional_path=selected_path or (),
                ):
                    continue
            elif (
                play_context_id is not None
                and play_scope is not None
                and not self._runtime_source_applies_to_any_path(
                    source_id,
                    node_id=node_id,
                    play_context_id=play_context_id,
                    play_scope=play_scope,
                )
            ):
                continue
            applicable_sources.add(source_id)

        # Apply sources in execution order so the most recent preceding
        # register/set_fact wins if multiple tasks define the same name.
        for source_id in self._order_runtime_sources(applicable_sources, play_scope, node_id):
            source_node = self._graph.get_node(source_id)
            if source_node is None:
                continue
            if source_node.register:
                result[source_node.register] = VariableProvenance(
                    name=source_node.register,
                    value=None,
                    source=ProvenanceSource.RUNTIME,
                    defining_node_id=source_node.node_id,
                    file_path=source_node.file_path,
                    line=source_node.line_start,
                )
            for fact_name in source_node.set_facts:
                result[fact_name] = VariableProvenance(
                    name=fact_name,
                    value=source_node.set_facts.get(fact_name),
                    source=ProvenanceSource.RUNTIME,
                    defining_node_id=source_node.node_id,
                    file_path=source_node.file_path,
                    line=source_node.line_start,
                )

    def _runtime_source_applies_to_path(
        self,
        source_id: str,
        *,
        node_id: str,
        play_context_id: str | None,
        play_scope: set[str] | None,
        positional_path: tuple[str, ...],
    ) -> bool:
        """Return whether a runtime source can reach one selected include path.

        Args:
            source_id: Register/set_fact producer node ID.
            node_id: Runtime consumer node ID.
            play_context_id: Enclosing play ID, if available.
            play_scope: Optional full play scope for filtering unrelated plays.
            positional_path: Ordered node IDs on one consumer execution path.

        Returns:
            True when the producer is on this include path and executes before
            the consumer, or before its nearest include task.
        """
        if play_scope is not None and source_id not in play_scope:
            return False
        if not positional_path or positional_path[0] != node_id:
            return False
        path = positional_path
        source_context = self._runtime_source_context_ids(
            source_id,
            play_context_id=play_context_id,
            play_scope=play_scope,
        )
        if source_context:
            path_boundaries = [
                ancestor_id
                for ancestor_id in path[1:]
                if ancestor_id != play_context_id and self._is_include_task(self._graph.get_node(ancestor_id))
            ]
            source_boundaries = {
                context_id for context_id in source_context if self._is_include_task(self._graph.get_node(context_id))
            }
            shared_boundaries = [boundary for boundary in path_boundaries if boundary in source_boundaries]
            if shared_boundaries:
                # Use the shared invocation boundary (rather than the
                # consumer's nearest nested include) so producers in an
                # enclosing task file can flow into its nested includes.
                include_boundary = shared_boundaries[0]
                branch_scope = self._positional_descendant_ids(
                    include_boundary,
                    play_scope if play_scope is not None else set(path),
                )
                branch_scope.discard(include_boundary)
                return self._execution_reaches(source_id, node_id, branch_scope)

            # A producer from an earlier include may remain available after
            # returning to the play or from a sibling include. Restrict it to
            # execution before the consumer's include boundary, if any.
            target_id = path_boundaries[0] if path_boundaries else node_id
            return self._execution_reaches(source_id, target_id, play_scope)
        else:
            target_id = next(
                (
                    ancestor_id
                    for ancestor_id in path[1:]
                    if ancestor_id != play_context_id and self._is_include_task(self._graph.get_node(ancestor_id))
                ),
                node_id,
            )
        return self._execution_reaches(source_id, target_id, play_scope)

    def _runtime_source_applies_to_any_path(
        self,
        source_id: str,
        *,
        node_id: str,
        play_context_id: str,
        play_scope: set[str],
    ) -> bool:
        """Return whether a runtime producer is available on any play path.

        Args:
            source_id: Register/set_fact producer node ID.
            node_id: Runtime consumer node ID.
            play_context_id: Enclosing play ID.
            play_scope: Positional node IDs in that play.

        Returns:
            True when at least one execution path can reach the producer first.
        """
        if source_id not in play_scope:
            return False

        source_context = self._runtime_source_context_ids(
            source_id,
            play_context_id=play_context_id,
            play_scope=play_scope,
        )
        source_boundaries = {
            context_id for context_id in source_context if self._is_include_task(self._graph.get_node(context_id))
        }
        consumer_ancestors = self._positional_ancestor_ids(node_id, play_scope)
        consumer_boundaries = {
            ancestor_id
            for ancestor_id in consumer_ancestors
            if self._is_include_task(self._graph.get_node(ancestor_id))
        }

        for boundary_id in source_boundaries & consumer_boundaries:
            branch_scope = self._positional_descendant_ids(boundary_id, play_scope)
            branch_scope.discard(boundary_id)
            if self._execution_reaches(source_id, node_id, branch_scope):
                return True

        target_boundaries, has_direct_path = self._nearest_include_boundaries(
            node_id,
            play_context_id=play_context_id,
            play_scope=play_scope,
        )
        if has_direct_path and self._execution_reaches(source_id, node_id, play_scope):
            return True
        return any(self._execution_reaches(source_id, boundary_id, play_scope) for boundary_id in target_boundaries)

    def _runtime_source_precedes(
        self,
        source_id: str,
        node_id: str,
        *,
        play_context_id: str | None,
        play_scope: set[str] | None,
    ) -> bool:
        """Return whether a runtime producer executes before a node.

        Uses include-path applicability when a play context is known so a
        producer in a shared task file is only counted for paths where it can
        actually run before the consumer.

        Args:
            source_id: Register/set_fact producer node ID.
            node_id: Consumer node ID.
            play_context_id: Enclosing play ID, if available.
            play_scope: Optional play scope for the producer and consumer.

        Returns:
            True when the producer can reach the consumer in execution order.
        """
        scoped = self._execution_order_index().scoped(play_scope)
        if source_id == node_id:
            # Only a node that executes more than once (a repeated include)
            # can precede itself.
            return scoped.executes_before_itself(node_id)
        handler_order = scoped.handler_precedes(source_id, node_id)
        if handler_order is not None:
            # A handler runs at its flush, not where the builder placed it.
            return handler_order
        if (
            not scoped.is_repeated(source_id)
            and not scoped.is_repeated(node_id)
            and scoped.reaches(source_id, node_id)
            and scoped.reaches(node_id, source_id)
        ):
            # Both nodes run once. A repeated include puts them in one
            # execution cycle where reachability is symmetric and cannot
            # order them; keep their single-pass order instead so a later
            # sibling is never treated as an earlier definition.
            return scoped.orders_before(source_id, node_id)
        if play_context_id is not None and play_scope is not None:
            return self._runtime_source_applies_to_any_path(
                source_id,
                node_id=node_id,
                play_context_id=play_context_id,
                play_scope=play_scope,
            )
        return self._execution_reaches(source_id, node_id, play_scope)

    def _handler_can_run(self, handler_id: str, scope: set[str] | None, visited: set[str] | None = None) -> bool:
        """Return whether a handler has a notification path that can run it.

        Handlers only execute when notified by a task or by another runnable
        handler, so an unnotified handler cannot define a variable first.

        Args:
            handler_id: Handler node to check.
            scope: Optional play scope limiting notifying nodes.
            visited: Handler IDs already inspected while following notify chains.

        Returns:
            True when a task or a runnable handler notifies this handler.
        """
        if visited is None:
            visited = set()
        if handler_id in visited:
            return False
        visited.add(handler_id)
        for edge_type in (EdgeType.NOTIFY, EdgeType.LISTEN):
            for source_id, _attrs in self._graph.edges_to(handler_id, edge_type):
                if scope is not None and source_id not in scope:
                    continue
                source = self._graph.get_node(source_id)
                if source is None:
                    continue
                if source.node_type != NodeType.HANDLER:
                    return True
                if self._handler_can_run(source_id, scope, visited):
                    return True
        return False

    def _collect_runtime_vars_all(
        self,
        node_id: str,
        result: dict[str, list[VariableProvenance]],
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> None:
        """Collect runtime definitions into a multi-definition map.

        Args:
            node_id: Consumer task node id.
            result: Multi-definition map updated in place.
            play_context_id: Optional enclosing play used for execution order.
            play_scope: Optional enclosing-play scope used to exclude runtime
                definitions from other plays sharing an included task.
        """
        sources_by_name = self._runtime_source_ids_by_name(node_id, play_scope)
        source_ids = {source_id for ids in sources_by_name.values() for source_id in ids}
        applicable_sources: set[str] = set()
        for source_id in source_ids:
            if (
                play_context_id is not None
                and play_scope is not None
                and not self._runtime_source_applies_to_any_path(
                    source_id,
                    node_id=node_id,
                    play_context_id=play_context_id,
                    play_scope=play_scope,
                )
            ):
                continue
            applicable_sources.add(source_id)

        for source_id in self._order_runtime_sources(applicable_sources, play_scope, node_id):
            source_node = self._graph.get_node(source_id)
            if source_node is None:
                continue
            if source_node.register:
                result.setdefault(source_node.register, []).append(
                    VariableProvenance(
                        name=source_node.register,
                        value=None,
                        source=ProvenanceSource.RUNTIME,
                        defining_node_id=source_node.node_id,
                        file_path=source_node.file_path,
                        line=source_node.line_start,
                    )
                )
            for fact_name in source_node.set_facts:
                result.setdefault(fact_name, []).append(
                    VariableProvenance(
                        name=fact_name,
                        value=source_node.set_facts.get(fact_name),
                        source=ProvenanceSource.RUNTIME,
                        defining_node_id=source_node.node_id,
                        file_path=source_node.file_path,
                        line=source_node.line_start,
                    )
                )

    def _collect_loop_vars(
        self,
        node: ContentNode,
        result: dict[str, VariableProvenance],
    ) -> None:
        """Collect loop variables from loop_control on a task node.

        When a task has a loop, Ansible defines a loop variable (default
        ``item``) and optionally an index variable. Custom names are set
        via ``loop_control.loop_var`` and ``loop_control.index_var``.

        Args:
            node: Task or handler node that may have a loop.
            result: Mutable provenance map updated in place.
        """
        if node.loop is None:
            return

        loop_ctrl = node.loop_control or {}
        loop_var = loop_ctrl.get("loop_var", "item")
        if isinstance(loop_var, str):
            result[loop_var] = VariableProvenance(
                name=loop_var,
                value=None,
                source=ProvenanceSource.LOCAL,
                defining_node_id=node.node_id,
                file_path=node.file_path,
                line=node.line_start,
            )

        index_var = loop_ctrl.get("index_var")
        if isinstance(index_var, str):
            result[index_var] = VariableProvenance(
                name=index_var,
                value=None,
                source=ProvenanceSource.LOCAL,
                defining_node_id=node.node_id,
                file_path=node.file_path,
                line=node.line_start,
            )

    def _collect_loop_vars_all(
        self,
        node: ContentNode,
        result: dict[str, list[VariableProvenance]],
    ) -> None:
        """Collect loop variables into a multi-definition map.

        Args:
            node: Task or handler node that may have a loop.
            result: Multi-definition map updated in place.
        """
        if node.loop is None:
            return

        loop_ctrl = node.loop_control or {}
        loop_var = loop_ctrl.get("loop_var", "item")
        if isinstance(loop_var, str):
            result.setdefault(loop_var, []).insert(
                0,
                VariableProvenance(
                    name=loop_var,
                    value=None,
                    source=ProvenanceSource.LOCAL,
                    defining_node_id=node.node_id,
                    file_path=node.file_path,
                    line=node.line_start,
                ),
            )

        index_var = loop_ctrl.get("index_var")
        if isinstance(index_var, str):
            result.setdefault(index_var, []).insert(
                0,
                VariableProvenance(
                    name=index_var,
                    value=None,
                    source=ProvenanceSource.LOCAL,
                    defining_node_id=node.node_id,
                    file_path=node.file_path,
                    line=node.line_start,
                ),
            )
