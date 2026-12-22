"""Transform mixin: graph_transform_journal.py."""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    pass

from apme_engine.graph.content_model import CoupledNodeChange as CoupledNodeChange
from apme_engine.graph.content_model import EdgeType as EdgeType
from apme_engine.graph.content_model import GraphState as GraphState
from apme_engine.graph.content_model import NodeState as NodeState
from apme_engine.graph.content_model import NodeType as NodeType
from apme_engine.graph.content_model import SpliceConflictError as SpliceConflictError
from apme_engine.graph.content_model import TransformGroup as TransformGroup
from apme_engine.graph.content_model import TransformNodeEdit as TransformNodeEdit
from apme_engine.graph.content_model import _collect_defaults_paths as _collect_defaults_paths
from apme_engine.graph.content_model import _content_hash as _content_hash
from apme_engine.graph.content_model import _defaults_supply_mode as _defaults_supply_mode
from apme_engine.graph.content_model import _defaults_supply_update_only as _defaults_supply_update_only
from apme_engine.graph.content_model import _detect_indent as _detect_indent
from apme_engine.graph.content_model import _reindent as _reindent
from apme_engine.graph.node_codec import TransformEditContext as TransformEditContext
from apme_engine.graph.node_codec import _accepts_transform_context as _accepts_transform_context
from apme_engine.graph.node_codec import _load_fragment as _load_fragment
from apme_engine.graph.yaml_codec import _anchored_top_level_keys as _anchored_top_level_keys
from apme_engine.graph.yaml_codec import _apply_top_level_scalar_changes as _apply_top_level_scalar_changes
from apme_engine.graph.yaml_codec import _patch_top_level_scalars as _patch_top_level_scalars
from apme_engine.graph.yaml_codec import _preserve_named_anchors as _preserve_named_anchors
from apme_engine.graph.yaml_codec import _restore_node_state as _restore_node_state
from apme_engine.graph.yaml_codec import _sanitize_external_aliases as _sanitize_external_aliases
from apme_engine.graph.yaml_codec import _top_level_scalar_changes as _top_level_scalar_changes


class TransformJournalMixin(GraphState):
    """Transform group journal and replay methods."""

    def _index_transform_group(self, group: TransformGroup) -> None:
        """Add a transform group to owner and member indexes.

        Args:
            group: Group already appended to the ordered group list.
        """
        self._transform_groups_by_owner.setdefault(group.owner_id, []).append(group)
        for member in group.edits:
            self._transform_groups_by_member.setdefault(member, []).append(group)

    def _reindex_transform_groups(self) -> None:
        """Rebuild owner and member indexes from the ordered group list."""
        self._transform_groups_by_member = {}
        self._transform_groups_by_owner = {}
        for group in self._transform_groups:
            self._index_transform_group(group)

    def register_transform_edits(
        self,
        owner_id: str,
        edits: Mapping[str, TransformNodeEdit],
        *,
        source: str = "deterministic",
        depends_on_ai: bool | None = None,
        extra_dependencies: Iterable[int] = (),
    ) -> TransformGroup:
        """Record node edits produced by one transform invocation.

        Args:
            owner_id: Node the transform was invoked for.
            edits: Mapping of node ID to edit snapshots and replay callbacks.
            source: Transform source (``"deterministic"`` or ``"ai"``).
            depends_on_ai: Whether the edit builds on an unapproved AI
                snapshot. Computed from member progression when omitted.
            extra_dependencies: Additional earlier group IDs this transform
                depends on.

        Returns:
            The registered group.
        """
        filtered = {node_id: edit for node_id, edit in edits.items() if node_id and edit.before_yaml != edit.after_yaml}
        if depends_on_ai is None:
            depends_on_ai = any(
                node is not None and any(not entry.approved and entry.source == "ai" for entry in node.progression)
                for node_id in filtered
                for node in (self.get_node(node_id),)
            )
        depends_on_groups = tuple(
            sorted(
                {
                    existing.group_id
                    for node_id, edit in filtered.items()
                    if not edit.mutators
                    for existing in self._transform_groups_by_member.get(node_id, ())
                }
                | set(extra_dependencies)
            )
        )
        group = TransformGroup(
            group_id=self._next_transform_group_id,
            owner_id=owner_id,
            edits=filtered,
            source=source,
            depends_on_ai=depends_on_ai,
            depends_on_groups=depends_on_groups,
        )
        self._next_transform_group_id += 1
        if filtered:
            self._transform_groups.append(group)
            self._index_transform_group(group)
        return group

    def _restore_transform_group(
        self,
        *,
        group_id: int,
        owner_id: str,
        node_ids: list[str],
        source: str,
        depends_on_ai: bool,
        depends_on_groups: tuple[int, ...] = (),
    ) -> None:
        """Restore a serialized coupling marker without replay snapshots.

        Args:
            group_id: Serialized group identifier.
            owner_id: Serialized owner node identifier.
            node_ids: Nodes belonging to the group.
            source: Transform source label.
            depends_on_ai: Whether the group depended on a pending AI edit.
            depends_on_groups: Serialized group dependency identifiers.
        """
        edits = {node_id: TransformNodeEdit("", "") for node_id in node_ids if node_id}
        if not edits:
            return
        if not owner_id:
            owner_id = next(iter(edits))
        group = TransformGroup(
            group_id=group_id,
            owner_id=owner_id,
            edits=edits,
            source=source,
            depends_on_ai=depends_on_ai,
            depends_on_groups=depends_on_groups,
        )
        self._transform_groups.append(group)
        self._index_transform_group(group)

    def register_transform_group(self, node_ids: Iterable[str]) -> None:
        """Record a legacy node-only transform coupling group.

        Args:
            node_ids: Node identifiers modified by the same transform; the
                first is treated as the owner.
        """
        ids = [node_id for node_id in node_ids if node_id]
        if len(ids) <= 1:
            return
        self._restore_transform_group(
            group_id=self._next_transform_group_id,
            owner_id=ids[0],
            node_ids=ids,
            source="deterministic",
            depends_on_ai=False,
        )
        self._next_transform_group_id += 1

    def clear_transform_groups(self, node_ids: Iterable[str] | None = None) -> None:
        """Clear transform groups globally or for given nodes.

        Args:
            node_ids: When set, remove every group intersecting these node IDs.
                When ``None``, clear all groups.
        """
        if node_ids is None:
            self._transform_groups.clear()
            self._transform_groups_by_member.clear()
            self._transform_groups_by_owner.clear()
            return
        targets = set(node_ids)
        self._transform_groups = [group for group in self._transform_groups if not group.edits.keys() & targets]
        self._reindex_transform_groups()

    def prune_transform_groups(self) -> None:
        """Drop groups whose changes are already settled.

        Independent deterministic groups are removed once deterministic
        auto-approval has settled them. Groups that depend on AI (or are AI
        edits), that depend on another pending group, or that remain blocked
        because a member's progression cannot settle survive while any member
        still has unapproved progression or the dependency remains pending, so
        rejecting the AI edit reverts the coupled changes with it.
        """
        blocked_ids = self._blocked_approval_groups("deterministic")
        pending_ids = {group.group_id for group in self._transform_groups}
        kept: list[TransformGroup] = []
        for group in self._transform_groups:
            depends_on_pending = any(dependency in pending_ids for dependency in group.depends_on_groups)
            if group.source == "ai" or group.depends_on_ai or depends_on_pending or group.group_id in blocked_ids:
                has_pending = any(
                    node is not None and any(not entry.approved for entry in node.progression)
                    for node_id in group.edits
                    for node in (self.get_node(node_id),)
                )
                if has_pending or depends_on_pending:
                    kept.append(group)
            # Independent settled deterministic groups are dropped.
        self._transform_groups = kept
        self._reindex_transform_groups()

    def coupled_node_ids(self, node_id: str) -> set[str]:
        """Return nodes directly coupled with ``node_id`` by transform groups.

        Coupling is not transitive across groups sharing a side-effect node,
        so independent transforms remain independently reviewable.

        Args:
            node_id: Node whose coupled group is requested.

        Returns:
            Set containing ``node_id`` and every directly coupled node ID.
        """
        coupled = {node_id}
        for group in self.transform_groups_containing(node_id):
            coupled.update(group.edits)
        return coupled

    def transform_groups_for_owner(self, owner_id: str) -> list[TransformGroup]:
        """Return transform groups owned by ``owner_id``.

        Args:
            owner_id: Owner node identifier.

        Returns:
            Groups whose owner is ``owner_id`` in creation order.
        """
        return list(self._transform_groups_by_owner.get(owner_id, ()))

    def transform_groups_containing(self, node_id: str) -> list[TransformGroup]:
        """Return transform groups whose edits include ``node_id``.

        Args:
            node_id: Member node identifier.

        Returns:
            Groups containing the node in creation order.
        """
        return list(self._transform_groups_by_member.get(node_id, ()))

    def coupled_changes_for_owner(self, owner_id: str) -> list[CoupledNodeChange]:
        """Return side-effect node changes for an owner's transform groups.

        Args:
            owner_id: Owner node identifier.

        Returns:
            Aggregated side-effect changes excluding the owner node itself.
        """
        changes: dict[str, CoupledNodeChange] = {}
        order: list[str] = []
        for group in self.transform_groups_for_owner(owner_id):
            for node_id, edit in group.edits.items():
                if node_id == owner_id:
                    continue
                node = self.get_node(node_id)
                file_path = node.file_path if node is not None else ""
                existing = changes.get(node_id)
                if existing is None:
                    order.append(node_id)
                    changes[node_id] = CoupledNodeChange(
                        node_id=node_id,
                        file_path=file_path,
                        before_yaml=edit.before_yaml,
                        after_yaml=edit.after_yaml,
                    )
                else:
                    changes[node_id] = CoupledNodeChange(
                        node_id=node_id,
                        file_path=file_path or existing.file_path,
                        before_yaml=existing.before_yaml,
                        after_yaml=edit.after_yaml,
                    )
        return [changes[node_id] for node_id in order]

    def replay_transform_groups(self, node_id: str, group_ids: Iterable[int]) -> str | None:
        """Replay selected transform groups for one node in creation order.

        Args:
            node_id: Node whose YAML is reconstructed.
            group_ids: Transform group identifiers to apply.

        Returns:
            Resulting YAML, or ``None`` when no selected group edits the node.
        """
        selected = set(group_ids)
        chosen = [
            group
            for group in self._transform_groups_by_member.get(node_id, ())
            if group.group_id in selected and node_id in group.edits
        ]
        if not chosen:
            return None
        node = self.get_node(node_id)
        indent_depth = node.indent_depth if node is not None else 0
        base_yaml = chosen[0].edits[node_id].before_yaml
        return cast(str, self._replay_group_subset(chosen, node_id, selected, base_yaml, indent_depth))

    def apply_yaml(self, node_id: str, yaml_content: str) -> bool:
        """Replace a node's YAML content and mark it dirty.

        This is the public API for callers that already hold
        fully-formed YAML (e.g. AI-generated fixes).  It normalizes
        indentation to match the node's ``indent_depth`` (including
        depth 0, unlike ``apply_transform`` which skips depth 0
        because ruamel already serializes at the correct base indent).

        Returns False (no-op) when the node does not exist or the
        resulting content is identical to the current ``yaml_lines``.

        Args:
            node_id: Graph node identifier.
            yaml_content: New YAML text for the node.

        Returns:
            True if the node content actually changed, False otherwise.
        """
        node = self.get_node(node_id)
        if node is None:
            return False

        text = yaml_content
        if _detect_indent(text) != node.indent_depth:
            text = _reindent(text, node.indent_depth)

        if text == node.yaml_lines:
            return False

        if not node.update_from_yaml(text):
            return False
        self._dirty_nodes.add(node_id)
        self._mark_content_changed()
        return True

    def collect_step_diffs(self) -> list[dict[str, object]]:
        """Collect per-step content diffs from every node's progression.

        Walks each node's progression and produces a diff record for
        each consecutive pair where ``content_hash`` changed.

        Violation tracking lives in the ``violation_ledger``, not in
        progression snapshots.  The ``violations_removed`` and
        ``violations_added`` fields are omitted — use
        ``query_violations()`` for authoritative violation accounting.

        Returns:
            List of step-diff records, each with ``node_id``,
            ``pass_number``, ``phase``, ``diff``, and ``source``.
        """
        steps: list[dict[str, object]] = []
        for node in self.nodes():
            prog = node.progression
            for i in range(1, len(prog)):
                prev, curr = prog[i - 1], prog[i]
                if prev.content_hash == curr.content_hash:
                    continue
                diff = "".join(
                    difflib.unified_diff(
                        prev.yaml_lines.splitlines(keepends=True),
                        curr.yaml_lines.splitlines(keepends=True),
                        fromfile=f"pass{prev.pass_number}/{node.node_id}",
                        tofile=f"pass{curr.pass_number}/{node.node_id}",
                    )
                )
                steps.append(
                    {
                        "node_id": node.node_id,
                        "pass_number": curr.pass_number,
                        "phase": curr.phase,
                        "source": curr.source,
                        "diff": diff,
                    }
                )
        return steps
