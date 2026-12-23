"""Core storage, serialization, and traversal mixin for ContentGraph."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import TYPE_CHECKING, cast

import networkx as nx  # type: ignore[import-untyped]

from apme_engine.graph.content_model import _POSITIONAL_EDGE_VALUES as _POSITIONAL_EDGE_VALUES
from apme_engine.graph.content_model import ContentNode as ContentNode
from apme_engine.graph.content_model import EdgeType as EdgeType
from apme_engine.graph.content_model import GraphState as GraphState
from apme_engine.graph.content_model import NodeType as NodeType
from apme_engine.graph.content_model import TransformGroup as TransformGroup
from apme_engine.graph.node_codec import _node_from_dict as _node_from_dict
from apme_engine.graph.node_codec import _node_to_dict as _node_to_dict


class GraphCoreMixin(GraphState):
    """Core graph storage, serialization, and traversal methods."""

    def __init__(self) -> None:
        """Initialize an empty content graph."""
        self.g: nx.MultiDiGraph = nx.MultiDiGraph()
        self.scan_base: str = ""
        self.scan_files: Mapping[str, bytes] | None = None
        self._dirty_nodes: set[str] = set()
        self._execution_successors_cache: dict[str, set[str]] | None = None
        self._transform_groups: list[TransformGroup] = []
        self._transform_groups_by_member: dict[str, list[TransformGroup]] = {}
        self._transform_groups_by_owner: dict[str, list[TransformGroup]] = {}
        self._next_transform_group_id = 0
        self._content_revision = 0

    @property
    def content_revision(self) -> int:
        """Return a monotonic counter bumped on graph content mutations.

        Returns:
            Current graph content revision.
        """
        return self._content_revision

    def _mark_content_changed(self) -> None:
        """Advance the revision used by caches keyed to graph content."""
        self._content_revision += 1

    def to_dict(self, *, slim: bool = False) -> dict[str, object]:
        """Serialize the graph to a JSON-compatible dict.

        Produces a deterministic representation suitable for transmission
        over gRPC as JSON bytes.  Nodes carry all serializable
        ``ContentNode`` fields (``annotations`` is excluded because its
        elements are not guaranteed to be JSON-safe).  Edges carry typed
        attributes and are sorted by ``(source, target)`` for stability.

        Args:
            slim: When ``True``, strip ``state`` and ``progression``
                from serialized nodes.  Use for validator fan-out where
                only current node fields are needed — avoids transmitting
                per-pass snapshots that validators never read.

        Returns:
            Dict with ``nodes`` and ``edges`` lists plus metadata.
        """
        nodes: list[dict[str, object]] = []
        for nid in sorted(self.g.nodes):
            node = self.get_node(nid)
            if node is not None:
                nodes.append({"id": nid, "data": _node_to_dict(node, slim=slim)})

        edges: list[dict[str, object]] = []
        for src, tgt, data in self.g.edges(data=True):
            edge: dict[str, object] = {
                "source": src,
                "target": tgt,
            }
            edge.update(data)
            edges.append(edge)
        edges.sort(key=lambda e: (str(e["source"]), str(e["target"])))

        return {
            "version": 1,
            "nodes": nodes,
            "edges": edges,
            "execution_edges": self.execution_edges(),
            "scan_base": self.scan_base,
            "transform_groups": []
            if slim
            else [
                {
                    "group_id": group.group_id,
                    "owner_id": group.owner_id,
                    "node_ids": sorted(group.edits),
                    "source": group.source,
                    "depends_on_ai": group.depends_on_ai,
                    "depends_on_groups": list(group.depends_on_groups),
                }
                for group in self._transform_groups
            ],
        }

    @classmethod
    def from_dict(cls, d: dict[str, object]) -> ContentGraph:
        """Reconstruct a ContentGraph from a serialized dict.

        Args:
            d: Dict produced by ``to_dict()``.

        Returns:
            A new ``ContentGraph`` with identical topology and node data.

        Raises:
            ValueError: If the dict version is unsupported or the payload
                is malformed (missing keys, unexpected types).
        """
        try:
            version = d.get("version", 0)
            if version != 1:
                msg = f"Unsupported ContentGraph serialization version: {version}"
                raise ValueError(msg)

            graph = cls()
            graph.scan_base = str(d.get("scan_base", ""))
            for raw_node in cast(list[dict[str, object]], d["nodes"]):
                nid = str(raw_node["id"])
                node = _node_from_dict(cast(dict[str, object], raw_node["data"]))
                graph.g.add_node(nid, node=node)

            for raw_edge in cast(list[dict[str, object]], d["edges"]):
                src = str(raw_edge["source"])
                tgt = str(raw_edge["target"])
                attrs = {k: v for k, v in raw_edge.items() if k not in ("source", "target")}
                graph.g.add_edge(src, tgt, **attrs)

            for raw_group in cast(list[object], d.get("transform_groups", [])):
                if isinstance(raw_group, dict):
                    raw_dict = cast(dict[str, object], raw_group)
                    raw_nodes = [str(node_id) for node_id in cast(list[object], raw_dict.get("node_ids", []))]
                    owner_id = str(raw_dict.get("owner_id", ""))
                    raw_group_id = raw_dict.get("group_id", 0)
                    group_id = raw_group_id if isinstance(raw_group_id, int) else 0
                    graph._next_transform_group_id = max(graph._next_transform_group_id, group_id + 1)
                    graph._restore_transform_group(
                        group_id=group_id,
                        owner_id=owner_id,
                        node_ids=raw_nodes,
                        source=str(raw_dict.get("source", "deterministic") or "deterministic"),
                        depends_on_ai=bool(raw_dict.get("depends_on_ai", False)),
                        depends_on_groups=tuple(
                            raw_dependency
                            for raw_dependency in cast(list[object], raw_dict.get("depends_on_groups", []))
                            if isinstance(raw_dependency, int)
                        ),
                    )
                elif isinstance(raw_group, list):
                    raw_nodes = [str(node_id) for node_id in cast(list[object], raw_group)]
                    if raw_nodes:
                        graph.register_transform_group(raw_nodes)

        except ValueError:
            raise
        except (KeyError, TypeError, AttributeError) as exc:
            msg = f"Malformed ContentGraph payload: {exc}"
            raise ValueError(msg) from exc

        return cast("ContentGraph", graph)

    def add_node(self, node: ContentNode) -> None:
        """Add a node to the graph.

        Args:
            node: The content node to register (indexed by ``node_id``).
        """
        nid = node.node_id
        self.g.add_node(nid, node=node)
        self._execution_successors_cache = None
        self._mark_content_changed()

    def get_node(self, node_id: str) -> ContentNode | None:
        """Return the ContentNode for a given node_id, or None.

        Args:
            node_id: Stable graph identifier (same as ``ContentNode.node_id``).

        Returns:
            The attached ``ContentNode``, or ``None`` if missing.
        """
        data = self.g.nodes.get(node_id)
        if data is None:
            return None
        return cast(ContentNode, data.get("node"))

    def nodes(self, node_type: NodeType | None = None) -> Iterator[ContentNode]:
        """Iterate over all nodes, optionally filtered by type.

        Args:
            node_type: If set, yield only nodes of this type; otherwise yield all.

        Yields:
            ContentNode: Payload for each graph vertex, optionally filtered by ``node_type``.
        """
        for _, data in self.g.nodes(data=True):
            node = cast(ContentNode, data.get("node"))
            if node is None:
                continue
            if node_type is not None and node.node_type != node_type:
                continue
            yield node

    def node_count(self) -> int:
        """Return the number of nodes in the graph.

        Returns:
            Vertex count of the backing ``MultiDiGraph``.
        """
        return int(self.g.number_of_nodes())

    @property
    def dirty_nodes(self) -> frozenset[str]:
        """Return the set of node IDs modified since the last clear.

        Returns:
            Frozen set of node-ID strings.
        """
        return frozenset(self._dirty_nodes)

    def clear_dirty(self) -> None:
        """Reset the dirty-node set (called after a convergence pass)."""
        self._dirty_nodes.clear()

    def add_edge(
        self,
        source_id: str,
        target_id: str,
        edge_type: EdgeType,
        *,
        conditional: bool = False,
        dynamic: bool = False,
        position: int = 0,
        when_expr: str | None = None,
        tags: list[str] | None = None,
    ) -> int:
        """Add a typed, directed edge between two nodes.

        Args:
            source_id: Tail node id.
            target_id: Head node id.
            edge_type: Relationship kind (import, contains, etc.).
            conditional: Whether the edge is conditional (e.g. ``when``).
            dynamic: Whether the target was resolved from a templated path.
            position: Ordering among sibling edges from the same source.
            when_expr: Serialized ``when`` expression when relevant.
            tags: Tags copied onto the edge for diagnostics.

        Returns:
            The parallel-edge key, for callers that annotate this edge only.
        """
        key: int = self.g.add_edge(
            source_id,
            target_id,
            edge_type=edge_type.value,
            conditional=conditional,
            dynamic=dynamic,
            position=position,
            when_expr=when_expr or "",
            tags=tags or [],
        )
        self._execution_successors_cache = None
        return key

    def edges_from(self, node_id: str, edge_type: EdgeType | None = None) -> list[tuple[str, dict[str, object]]]:
        """Return outgoing edges from a node as (target_id, attrs) pairs.

        Args:
            node_id: Source vertex id.
            edge_type: If set, filter to this edge type only.

        Returns:
            List of ``(target_id, attribute_dict)`` for outgoing edges.
        """
        result: list[tuple[str, dict[str, object]]] = []
        if node_id not in self.g:
            return result
        for _, target, data in self.g.out_edges(node_id, data=True):
            if edge_type is not None and data.get("edge_type") != edge_type.value:
                continue
            result.append((target, dict(data)))
        return result

    def has_edge_from(self, node_id: str, edge_type: EdgeType) -> bool:
        """Check if a node has any outgoing edge of the given type.

        More efficient than ``edges_from`` when only existence is needed,
        as it short-circuits on the first match without building a list
        or copying edge attribute dicts.

        Args:
            node_id: Source vertex id.
            edge_type: Edge type to check for.

        Returns:
            True if at least one matching outgoing edge exists.
        """
        if node_id not in self.g:
            return False
        ev = edge_type.value
        return any(data.get("edge_type") == ev for _, _, data in self.g.out_edges(node_id, data=True))

    def edges_to(self, node_id: str, edge_type: EdgeType | None = None) -> list[tuple[str, dict[str, object]]]:
        """Return incoming edges to a node as (source_id, attrs) pairs.

        Args:
            node_id: Target vertex id.
            edge_type: If set, filter to this edge type only.

        Returns:
            List of ``(source_id, attribute_dict)`` for incoming edges.
        """
        result: list[tuple[str, dict[str, object]]] = []
        if node_id not in self.g:
            return result
        for source, _, data in self.g.in_edges(node_id, data=True):
            if edge_type is not None and data.get("edge_type") != edge_type.value:
                continue
            result.append((source, dict(data)))
        return result

    def is_positional_edge(self, source_id: str, target_id: str, edge_type: object) -> bool:
        """Return whether an edge carries structural ancestry.

        CONTAINS, INCLUDE, and IMPORT edges are positional. A DEPENDENCY edge
        is positional only when it connects a PLAY or ROLE to a ROLE, which
        models statically declared roles without treating other dependencies
        as execution context.

        Args:
            source_id: Parent/source node ID.
            target_id: Child/target node ID.
            edge_type: Edge type value stored on the graph edge.

        Returns:
            True when the edge should participate in positional traversal.
        """
        if isinstance(edge_type, EdgeType):
            edge_value = edge_type.value
        elif isinstance(edge_type, str):
            edge_value = edge_type
        else:
            return False
        if edge_value in _POSITIONAL_EDGE_VALUES:
            return True
        if edge_value != EdgeType.DEPENDENCY.value:
            return False
        source_node = self.get_node(source_id)
        target_node = self.get_node(target_id)
        return (
            source_node is not None
            and source_node.node_type in {NodeType.PLAY, NodeType.ROLE}
            and target_node is not None
            and target_node.node_type == NodeType.ROLE
        )

    def edge_count(self) -> int:
        """Return the number of edges in the graph.

        Returns:
            Edge count of the backing ``MultiDiGraph``.
        """
        return int(self.g.number_of_edges())

    def ancestors(self, node_id: str) -> list[ContentNode]:
        """Return ancestor nodes (parent-first, root-last).

        Args:
            node_id: Node whose ``CONTAINS`` chain is walked upward.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        visited: set[str] = set()
        current = node_id
        while True:
            parents = [
                src
                for src, _, data in self.g.in_edges(current, data=True)
                if data.get("edge_type") == EdgeType.CONTAINS.value
            ]
            if not parents:
                break
            parent_id = parents[0]
            if parent_id in visited:
                break
            visited.add(parent_id)
            parent_node = self.get_node(parent_id)
            if parent_node is not None:
                result.append(parent_node)
            current = parent_id
        return result

    def play_scoped_node_ids(self, play_id: str) -> set[str]:
        """Return node IDs reachable through a play's tasks and static roles.

        Traverses ``CONTAINS``, ``INCLUDE``, and ``IMPORT`` edges starting
        from ``play_id`` and follows ``DEPENDENCY`` edges from plays or roles
        only when their targets are roles. Used to disambiguate shared task
        files and scope runtime producers from statically declared roles.

        Args:
            play_id: Play node whose scoped subtree is collected.

        Returns:
            ``play_id`` and all descendant node IDs in the play scope.
        """
        result: set[str] = set()
        seen: set[str] = set()
        stack = [play_id]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            result.add(current)
            for edge_type in (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT):
                for target, _attrs in self.edges_from(current, edge_type):
                    stack.append(target)
            current_node = self.get_node(current)
            if current_node is not None and current_node.node_type in {NodeType.PLAY, NodeType.ROLE}:
                for target, _attrs in self.edges_from(current, EdgeType.DEPENDENCY):
                    target_node = self.get_node(target)
                    if target_node is not None and target_node.node_type == NodeType.ROLE:
                        stack.append(target)
        return result

    def positional_ancestors(
        self,
        node_id: str,
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> list[ContentNode]:
        """Return positional ancestor nodes from the closest parent outward.

        Like :meth:`ancestors`, walks parent-first toward the root, but also
        follows include/import links and static role dependencies so nested
        role tasks inherit play-level settings such as ``no_log``.

        When ``play_context_id`` is set, disambiguates shared included tasks
        by following only parents within that play's scoped subtree.

        Args:
            node_id: Node whose positional ancestor chain is walked upward.
            play_context_id: Optional play node id used to select the include
                path for shared task files.
            play_scope: Optional precomputed scope for ``play_context_id``.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        visited: set[str] = set()
        current = node_id
        if play_scope is None and play_context_id is not None:
            play_scope = self.play_scoped_node_ids(play_context_id)
        while True:
            parents = sorted(
                src
                for src, _, data in self.g.in_edges(current, data=True)
                if self.is_positional_edge(src, current, data.get("edge_type"))
            )
            if play_scope is not None:
                scoped_parents = [parent for parent in parents if parent in play_scope]
                if not scoped_parents:
                    break
                parents = scoped_parents
            if not parents:
                break
            parent_id = parents[0]
            if parent_id in visited:
                break
            visited.add(parent_id)
            parent_node = self.get_node(parent_id)
            if parent_node is not None:
                result.append(parent_node)
            current = parent_id
        return result

    def play_scoped_positional_ancestors(self, node_id: str, play_scope: set[str]) -> list[ContentNode]:
        """Return merged positional ancestors from all in-scope paths.

        Unlike :meth:`positional_ancestors`, follows every in-scope parent
        edge, including static role dependencies, instead of choosing the
        lexicographically first parent. Ancestors are ordered closest-first;
        same-depth parents are sorted by node id for deterministic conflict
        resolution.

        Args:
            node_id: Node whose in-scope ancestor chain is walked upward.
            play_scope: Precomputed play-scoped node IDs.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        seen: set[str] = set()
        current_level = sorted(
            src
            for src, _, data in self.g.in_edges(node_id, data=True)
            if self.is_positional_edge(src, node_id, data.get("edge_type")) and src in play_scope
        )
        while current_level:
            next_level: list[str] = []
            for parent_id in current_level:
                if parent_id in seen:
                    continue
                seen.add(parent_id)
                parent_node = self.get_node(parent_id)
                if parent_node is not None:
                    result.append(parent_node)
                for src, _, data in self.g.in_edges(parent_id, data=True):
                    if (
                        self.is_positional_edge(src, parent_id, data.get("edge_type"))
                        and src in play_scope
                        and src not in seen
                    ):
                        next_level.append(src)
            current_level = sorted(set(next_level))
        return result

    def positional_ancestor_ids(self, node_id: str) -> set[str]:
        """Return positional ancestor node IDs, including static role parents.

        Unlike :meth:`ancestors`, this walks all positional parent edges
        (not only ``CONTAINS``), so included/imported task files and tasks in
        statically declared roles link back to the enclosing play.

        Args:
            node_id: Node whose positional ancestors are collected.

        Returns:
            Ancestor node IDs reachable through positional edges.
        """
        result: set[str] = set()
        seen: set[str] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            for src, _, data in self.g.in_edges(current, data=True):
                if not self.is_positional_edge(src, current, data.get("edge_type")):
                    continue
                if src in seen:
                    continue
                seen.add(src)
                result.add(src)
                stack.append(src)
        return result

    def children(self, node_id: str) -> list[ContentNode]:
        """Return direct children (nodes with CONTAINS edge from this node).

        Args:
            node_id: Parent node id.

        Returns:
            Child nodes sorted by ``line_start``.
        """
        result: list[ContentNode] = []
        for target, _attrs in self.edges_from(node_id, EdgeType.CONTAINS):
            child = self.get_node(target)
            if child is not None:
                result.append(child)
        result.sort(key=lambda n: n.line_start)
        return result

    def descendants(self, node_id: str) -> set[str]:
        """Return all descendant node IDs (transitive children via any edge).

        Args:
            node_id: Root of the descendant subgraph.

        Returns:
            All reachable node ids, or an empty set if ``node_id`` is absent.
        """
        if node_id not in self.g:
            return set()
        return cast(set[str], nx.descendants(self.g, node_id))

    def structural_descendants(self, node_id: str) -> set[str]:
        """Return descendant node IDs reachable via CONTAINS edges only.

        Unlike :meth:`descendants`, this traverses only structural
        (CONTAINS) edges, excluding DATA_FLOW, NOTIFY, INCLUDE, etc.

        Args:
            node_id: Root of the structural subtree.

        Returns:
            All structurally reachable node ids (excluding *node_id*
            itself), or an empty set if ``node_id`` is absent.
        """
        if node_id not in self.g:
            return set()
        result: set[str] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            for target, _attrs in self.edges_from(current, EdgeType.CONTAINS):
                if target not in result:
                    result.add(target)
                    stack.append(target)
        return result

    def subgraph(self, root_id: str) -> ContentGraph:
        """Return a new ContentGraph containing root_id and all descendants.

        Args:
            root_id: Subgraph root; includes this node and its descendants.

        Returns:
            A new ``ContentGraph`` whose backing graph is an induced subgraph copy.
        """
        from apme_engine.graph.content_graph import ContentGraph

        sub = ContentGraph()
        ids = self.descendants(root_id) | {root_id}
        sub.g = self.g.subgraph(ids).copy()
        return sub

    def topological_order(self) -> list[str]:
        """Return node IDs in topological order (parents before children).

        Returns:
            Topologically sorted ids, or arbitrary node order if the graph has cycles.
        """
        try:
            return list(nx.topological_sort(self.g))
        except nx.NetworkXUnfeasible:
            return list(self.g.nodes)

    def is_acyclic(self) -> bool:
        """Return whether the graph is a directed acyclic graph.

        Returns:
            ``True`` if no directed cycles exist.
        """
        return bool(nx.is_directed_acyclic_graph(self.g))

    def execution_edges(self) -> list[dict[str, str]]:
        """Compute the execution-order edge list for the graph.

        Positional edges (CONTAINS, INCLUDE, IMPORT) and static role
        dependency edges are treated as parent-to-child relationships for
        execution flow.
        This ensures ``import_playbook`` entries are threaded inline at
        their declared position alongside regular plays, and
        ``include_tasks``/``import_tasks`` targets appear as children of
        the including task node.

        Returns:
            List of ``{"source": src_id, "target": tgt_id}`` dicts
            representing execution flow transitions.  The list order
            is deterministic (parents sorted lexicographically) but is
            not itself a global topological ordering — each edge
            encodes a local flow dependency.
        """
        children_by_parent: dict[str, list[tuple[str, int, int]]] = {}

        # Rescue/always children are wired with both a CONTAINS edge and
        # a RESCUE/ALWAYS edge.  Collect those pairs so we can exclude
        # the CONTAINS edge from the mainline execution chain.
        rescue_always_pairs: set[tuple[str, str]] = set()
        for src, tgt, data in self.g.edges(data=True):
            if data.get("edge_type") in (EdgeType.RESCUE.value, EdgeType.ALWAYS.value):
                rescue_always_pairs.add((src, tgt))

        for src, tgt, data in self.g.edges(data=True):
            etype = data.get("edge_type", "")
            is_positional = self.is_positional_edge(src, tgt, etype)
            is_role_dependency = etype == EdgeType.DEPENDENCY.value and is_positional
            if is_positional or is_role_dependency:
                if etype == EdgeType.CONTAINS.value and (src, tgt) in rescue_always_pairs:
                    continue
                pos = data.get("position", 0)
                dependency_priority = 0 if is_role_dependency else 1
                children_by_parent.setdefault(src, []).append((tgt, pos, dependency_priority))

        for children in children_by_parent.values():
            children.sort(key=lambda t: (t[1], t[2]))

        def last_exit(node_id: str, visited: set[str] | None = None) -> str:
            if visited is None:
                visited = set()
            if node_id in visited:
                return node_id
            visited.add(node_id)
            ch = children_by_parent.get(node_id)
            if not ch:
                return node_id
            return last_exit(ch[-1][0], visited)

        edges: list[dict[str, str]] = []

        for parent_id in sorted(children_by_parent):
            children = children_by_parent[parent_id]
            if not children:
                continue
            edges.append({"source": parent_id, "target": children[0][0]})
            for i in range(len(children) - 1):
                exit_node = last_exit(children[i][0])
                edges.append({"source": exit_node, "target": children[i + 1][0]})

        return edges

    def execution_successors(self) -> dict[str, set[str]]:
        """Return cached execution-order successors, including block branches.

        The graph's positional execution edges describe mainline ordering.
        This method adds transitions into rescue/always sections and from
        their final tasks to tasks following the enclosing block. Static role
        dependency edges are already included in :meth:`execution_edges`.

        Returns:
            A mapping from each node ID to its possible next execution nodes.
        """
        if self._execution_successors_cache is not None:
            return self._execution_successors_cache

        successors: dict[str, set[str]] = {}
        for edge in self.execution_edges():
            successors.setdefault(edge["source"], set()).add(edge["target"])

        positional_edges = (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT)

        def positional_descendants(roots: list[str]) -> set[str]:
            descendants: set[str] = set()
            pending = list(roots)
            while pending:
                current_id = pending.pop()
                if current_id in descendants:
                    continue
                descendants.add(current_id)
                for edge_type in positional_edges:
                    pending.extend(child_id for child_id, _attrs in self.edges_from(current_id, edge_type))
            return descendants

        def positional_leaves(node_ids: set[str]) -> set[str]:
            return {
                node_id
                for node_id in node_ids
                if not any(
                    child_id in node_ids
                    for edge_type in positional_edges
                    for child_id, _attrs in self.edges_from(node_id, edge_type)
                )
            }

        for parent in self.nodes():
            parent_id = parent.node_id
            rescue_children = sorted(
                self.edges_from(parent_id, EdgeType.RESCUE),
                key=lambda item: (item[1].get("position", 0), item[0]),
            )
            always_children = sorted(
                self.edges_from(parent_id, EdgeType.ALWAYS),
                key=lambda item: (item[1].get("position", 0), item[0]),
            )
            if not rescue_children and not always_children:
                continue

            branch_child_ids = {
                child_id
                for branch_type in (EdgeType.RESCUE, EdgeType.ALWAYS)
                for child_id, _attrs in self.edges_from(parent_id, branch_type)
            }
            mainline_children = [
                child_id
                for child_id, _attrs in self.edges_from(parent_id, EdgeType.CONTAINS)
                if child_id not in branch_child_ids
            ]
            mainline_nodes = positional_descendants(mainline_children)
            rescue_nodes = positional_descendants([child_id for child_id, _attrs in rescue_children])

            if rescue_children:
                rescue_first = rescue_children[0][0]
                for source_id in mainline_nodes or {parent_id}:
                    if source_id != rescue_first:
                        successors.setdefault(source_id, set()).add(rescue_first)
                for (previous_id, _), (next_id, _) in zip(rescue_children, rescue_children[1:], strict=False):
                    for source_id in positional_leaves(positional_descendants([previous_id])):
                        successors.setdefault(source_id, set()).add(next_id)

            if always_children:
                always_first = always_children[0][0]
                for source_id in mainline_nodes | rescue_nodes or {parent_id}:
                    if source_id != always_first:
                        successors.setdefault(source_id, set()).add(always_first)
                for (previous_id, _), (next_id, _) in zip(always_children, always_children[1:], strict=False):
                    for source_id in positional_leaves(positional_descendants([previous_id])):
                        successors.setdefault(source_id, set()).add(next_id)

            block_scope = positional_descendants([parent_id])
            following_nodes = {
                target_id
                for source_id in block_scope
                for target_id in successors.get(source_id, set())
                if target_id not in block_scope
            }
            final_children = always_children or rescue_children
            if following_nodes and final_children:
                final_scope = positional_descendants([final_children[-1][0]])
                for exit_id in positional_leaves(final_scope):
                    successors.setdefault(exit_id, set()).update(following_nodes)

        self._execution_successors_cache = successors
        return successors


if TYPE_CHECKING:
    from apme_engine.graph.content_graph import ContentGraph
