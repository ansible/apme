"""Transform mixin: graph_transform_apply.py."""

from __future__ import annotations

import copy
import difflib
import inspect
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

from apme_engine.graph.types import ViolationDict

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap as _CommentedMap

from apme_engine.graph.content_defaults import _collect_defaults_paths as _collect_defaults_paths
from apme_engine.graph.content_defaults import _defaults_supply_mode as _defaults_supply_mode
from apme_engine.graph.content_defaults import _defaults_supply_update_only as _defaults_supply_update_only
from apme_engine.graph.content_model import CoupledNodeChange as CoupledNodeChange
from apme_engine.graph.content_model import EdgeType as EdgeType
from apme_engine.graph.content_model import GraphState as GraphState
from apme_engine.graph.content_model import NodeState as NodeState
from apme_engine.graph.content_model import NodeType as NodeType
from apme_engine.graph.content_model import SpliceConflictError as SpliceConflictError
from apme_engine.graph.content_model import TransformGroup as TransformGroup
from apme_engine.graph.content_model import TransformNodeEdit as TransformNodeEdit
from apme_engine.graph.content_model import _content_hash as _content_hash
from apme_engine.graph.content_model import _detect_indent as _detect_indent
from apme_engine.graph.content_model import _reindent as _reindent
from apme_engine.graph.node_codec import TransformEditContext as TransformEditContext
from apme_engine.graph.node_codec import _accepts_transform_context as _accepts_transform_context
from apme_engine.graph.node_codec import _load_fragment as _load_fragment
from apme_engine.graph.yaml_fields import _restore_node_state as _restore_node_state
from apme_engine.graph.yaml_sanitize import _anchored_top_level_keys as _anchored_top_level_keys
from apme_engine.graph.yaml_sanitize import _apply_top_level_scalar_changes as _apply_top_level_scalar_changes
from apme_engine.graph.yaml_sanitize import _patch_top_level_scalars as _patch_top_level_scalars
from apme_engine.graph.yaml_sanitize import _preserve_named_anchors as _preserve_named_anchors
from apme_engine.graph.yaml_sanitize import _sanitize_external_aliases as _sanitize_external_aliases
from apme_engine.graph.yaml_sanitize import _top_level_scalar_changes as _top_level_scalar_changes


class TransformApplyMixin(GraphState):
    """Approval replay and transform application methods."""

    def apply_approval_decisions(
        self,
        decisions: Mapping[str, bool],
    ) -> tuple[set[str], set[str]]:
        """Apply acceptance/rejection decisions to nodes and coupled edits.

        Transform groups remain independent even when they share a
        side-effect node. Each node's working YAML is reconstructed from the
        earliest remaining edit snapshot by replaying accepted (and
        undecided) groups and skipping rejected ones. Remaining groups are
        rebased against the committed accepted state so later decisions
        cannot restore rejected edits, while the approved snapshot recorded
        for splicing excludes undecided changes.

        Args:
            decisions: Mapping of node ID to whether its proposal was
                accepted.

        Returns:
            Tuple of ``(rejected_node_ids, approved_node_ids)``.

        Raises:
            SpliceConflictError: When a pending or accepted edit cannot be
                replayed against the resulting YAML state.
        """
        normalized = {str(node_id): bool(accepted) for node_id, accepted in decisions.items()}
        if not normalized:
            return set(), set()

        groups = list(self._transform_groups)
        group_by_id = {group.group_id: group for group in groups}
        groups_by_member = self._transform_groups_by_member
        groups_by_owner = self._transform_groups_by_owner

        independent_cache: dict[str, bool] = {}

        def has_independent_work(node_id: str) -> bool:
            """Return whether a node has review work outside a shared group.

            Args:
                node_id: Node identifier checked for independent work.

            Returns:
                True when the node owns a group, has pending deterministic
                review, or has pending work outside any transform group.
            """
            cached = independent_cache.get(node_id)
            if cached is not None:
                return cached
            if node_id in groups_by_owner:
                result = True
            else:
                node = self.get_node(node_id)
                if node is None or any(
                    record.status == "pending_review" and record.fixed_by == "deterministic"
                    for record in node.violation_ledger.values()
                ):
                    result = True
                else:
                    is_member = node_id in groups_by_member
                    result = not is_member and any(
                        not entry.approved and entry.source in ("deterministic", "ai") for entry in node.progression
                    )
            independent_cache[node_id] = result
            return result

        group_decisions: dict[int, bool] = {}
        for group in groups:
            choices: list[bool] = []
            if group.owner_id in normalized:
                choices.append(normalized[group.owner_id])
            for member in group.edits:
                if member == group.owner_id or member not in normalized:
                    continue
                if not has_independent_work(member):
                    choices.append(normalized[member])
            if choices:
                group_decisions[group.group_id] = all(choices)

        rejected_groups = {group_id for group_id, accepted in group_decisions.items() if accepted is False}
        rejected_order: dict[str, int] = {}
        for index, group in enumerate(groups):
            if group.group_id in rejected_groups:
                rejected_order.setdefault(group.owner_id, index)
        group_ids = set(group_by_id)
        group_index = {group.group_id: index for index, group in enumerate(groups)}
        for index, group in enumerate(groups):
            if group.group_id in rejected_groups:
                continue
            dependencies = [dependency for dependency in group.depends_on_groups if dependency in group_ids]
            if any(dependency in rejected_groups for dependency in dependencies):
                group_decisions[group.group_id] = False
                rejected_groups.add(group.group_id)
                rejected_order.setdefault(group.owner_id, index)
                continue
            if group.group_id in group_decisions:
                continue
            rejected_at = rejected_order.get(group.owner_id)
            if rejected_at is not None and index > rejected_at and (group.depends_on_ai or group.source == "ai"):
                group_decisions[group.group_id] = False
                rejected_groups.add(group.group_id)
                rejected_order.setdefault(group.owner_id, index)

        changed = True
        while changed:
            changed = False
            for node_id, accepted in normalized.items():
                if not accepted:
                    continue
                owned_groups = groups_by_owner.get(node_id, ())
                if not any(group_decisions.get(group.group_id) is False for group in owned_groups):
                    continue
                for owned in owned_groups:
                    if group_decisions.get(owned.group_id) is False:
                        continue
                    group_decisions[owned.group_id] = False
                    rejected_groups.add(owned.group_id)
                    rejected_order.setdefault(owned.owner_id, group_index[owned.group_id])
                    changed = True
            for index, group in enumerate(groups):
                if group.group_id in rejected_groups:
                    continue
                dependencies = [dependency for dependency in group.depends_on_groups if dependency in group_ids]
                if any(dependency in rejected_groups for dependency in dependencies):
                    group_decisions[group.group_id] = False
                    rejected_groups.add(group.group_id)
                    rejected_order.setdefault(group.owner_id, index)
                    changed = True
                    continue
                if (
                    group.group_id not in group_decisions
                    and dependencies
                    and all(group_decisions.get(dependency) is True for dependency in dependencies)
                ):
                    group_decisions[group.group_id] = True
                    changed = True

        changed = True
        while changed:
            changed = False
            for node_id, accepted in normalized.items():
                if not accepted:
                    continue
                owned_groups = groups_by_owner.get(node_id, ())
                if not any(group_decisions.get(group.group_id) is False for group in owned_groups):
                    continue
                for owned in owned_groups:
                    if group_decisions.get(owned.group_id) is False:
                        continue
                    group_decisions[owned.group_id] = False
                    rejected_groups.add(owned.group_id)
                    rejected_order.setdefault(owned.owner_id, group_index[owned.group_id])
                    changed = True
            for index, group in enumerate(groups):
                if group.group_id in rejected_groups:
                    continue
                dependencies = [dependency for dependency in group.depends_on_groups if dependency in group_ids]
                if any(dependency in rejected_groups for dependency in dependencies) or (
                    group_decisions.get(group.group_id) is True
                    and any(group_decisions.get(dependency) is not True for dependency in dependencies)
                ):
                    group_decisions[group.group_id] = False
                    rejected_groups.add(group.group_id)
                    rejected_order.setdefault(group.owner_id, index)
                    changed = True

        affected: set[str] = set()
        for group in groups:
            if group.group_id in group_decisions:
                affected.update(group.edits)

        node_plans: list[tuple[str, str, str, str, dict[int, TransformNodeEdit]]] = []
        node_group_outcomes: dict[str, tuple[bool, bool]] = {}
        for node_id in sorted(affected):
            touching = groups_by_member.get(node_id, [])
            if not touching:
                continue
            base_text = touching[0].edits[node_id].before_yaml
            node = self.get_node(node_id)
            indent = node.indent_depth if node is not None else 0
            accepted_any = False
            rejected_any = False
            accepted_group_ids = {group.group_id for group in touching if group_decisions.get(group.group_id) is True}
            for group in touching:
                decision = group_decisions.get(group.group_id)
                if decision is True:
                    accepted_any = True
                elif decision is False:
                    rejected_any = True

            approved_state = self._replay_group_subset(
                touching,
                node_id,
                accepted_group_ids,
                base_text,
                indent,
            )
            non_rejected_ids = {
                group.group_id for group in touching if group_decisions.get(group.group_id) is not False
            }
            working_state = self._replay_group_subset(
                touching,
                node_id,
                non_rejected_ids,
                base_text,
                indent,
            )
            rebase_edits: dict[int, TransformNodeEdit] = {}
            for index, group in enumerate(touching):
                if group_decisions.get(group.group_id) is not None:
                    continue
                edit = group.edits[node_id]
                new_after = self._replay_group_subset(
                    touching,
                    node_id,
                    accepted_group_ids | {group.group_id},
                    base_text,
                    indent,
                )
                if edit.mutators:
                    folded = list(edit.folded_group_ids)
                    folded_set = set(folded)
                    new_mutators = list(edit.mutators)
                    for following in touching[index + 1 :]:
                        following_id = following.group_id
                        if following_id not in accepted_group_ids or following_id in folded_set:
                            continue
                        following_edit = following.edits[node_id]
                        with_following = new_after
                        without_following = self._replay_group_subset(
                            touching,
                            node_id,
                            (accepted_group_ids - {following_id}) | {group.group_id},
                            base_text,
                            indent,
                        )
                        if with_following == without_following and not following_edit.mutators:
                            continue
                        if not following_edit.mutators:
                            raise SpliceConflictError(
                                "An accepted full-snapshot edit cannot be preserved across a pending transform edit"
                            )
                        new_mutators.extend(following_edit.mutators)
                        folded.append(following_id)
                        folded_set.add(following_id)
                    new_edit = TransformNodeEdit(
                        approved_state,
                        new_after,
                        tuple(new_mutators),
                        tuple(folded),
                    )
                else:
                    new_edit = TransformNodeEdit(approved_state, new_after)
                rebase_edits[group.group_id] = new_edit
            node_group_outcomes[node_id] = (accepted_any, rejected_any)
            node_plans.append((node_id, base_text, working_state, approved_state, rebase_edits))

        for node_id, base_text, working_state, approved_state, rebase_edits in node_plans:
            self._sync_node_after_group_replay(node_id, base_text, working_state, approved_state)
            for group_id, rebase_edit in rebase_edits.items():
                group = group_by_id[group_id]
                group.edits[node_id] = rebase_edit

        decided_ids = set(group_decisions)
        remaining_groups = [group for group in groups if group.group_id not in decided_ids and group.edits]
        remaining_ids = {group.group_id for group in remaining_groups}
        for group in remaining_groups:
            group.depends_on_groups = tuple(
                dependency
                for dependency in group.depends_on_groups
                if dependency in remaining_ids or dependency not in group_ids
            )
        self._transform_groups = remaining_groups
        self._reindex_transform_groups()

        effective = dict(normalized)
        for node_id in normalized:
            owned_groups = groups_by_owner.get(node_id, ())
            owned_decisions = [
                group_decisions[group.group_id] for group in owned_groups if group.group_id in group_decisions
            ]
            if owned_decisions:
                effective[node_id] = normalized[node_id] and all(owned_decisions)

        rejected_nodes: set[str] = set()
        approved_nodes: set[str] = set()

        for node_id, accepted in sorted(effective.items()):
            node = self.get_node(node_id)
            if node is None:
                continue
            if node_id in affected:
                if accepted:
                    changed = self.approve_pending_review(node_id) > 0
                    if changed or node_id in node_group_outcomes:
                        approved_nodes.add(node_id)
                else:
                    changed = self.decline_pending_review(node_id) > 0
                    if changed or node_id in node_group_outcomes:
                        rejected_nodes.add(node_id)
            elif accepted:
                changed = self.approve_pending(node_id) > 0
                changed = self.approve_pending_review(node_id) > 0 or changed
                if changed:
                    approved_nodes.add(node_id)
            else:
                if self._reject_single_node(node_id):
                    rejected_nodes.add(node_id)

        for node_id, (accepted_any, rejected_any) in node_group_outcomes.items():
            if node_id in normalized:
                continue
            if accepted_any and not rejected_any:
                approved_nodes.add(node_id)
            elif rejected_any:
                # Shared non-owner node touched by both an accepted and a
                # rejected group: the ledger cannot attribute each ``proposed``
                # record to the patch that resolved it.  A co-fix counts only
                # when its resolving group is approved, so keep any skipped
                # triage finding out of ``fixed`` and decline the node's
                # proposed records instead.
                rejected_nodes.add(node_id)

        for node_id in normalized:
            if node_id in approved_nodes or node_id in rejected_nodes or self.get_node(node_id) is None:
                continue
            owned_groups = groups_by_owner.get(node_id, ())
            owned_decisions = [
                group_decisions[group.group_id] for group in owned_groups if group.group_id in group_decisions
            ]
            if not owned_decisions:
                continue
            if effective[node_id]:
                approved_nodes.add(node_id)
            else:
                rejected_nodes.add(node_id)
        return rejected_nodes, approved_nodes

    def _rebase_full_snapshot(self, current_yaml: str, edit: TransformNodeEdit) -> str:
        """Apply a full-snapshot edit's delta to a rebased predecessor.

        Args:
            current_yaml: YAML state the edit will follow in the new replay order.
            edit: Full-snapshot edit with recorded before/after YAML.

        Returns:
            YAML after applying the edit's delta to ``current_yaml``.

        Raises:
            SpliceConflictError: When the delta cannot be located uniquely.
        """
        if current_yaml == edit.before_yaml:
            return edit.after_yaml
        before = edit.before_yaml.splitlines(keepends=True)
        after = edit.after_yaml.splitlines(keepends=True)
        current = current_yaml.splitlines(keepends=True)
        opcodes = difflib.SequenceMatcher(None, before, after, autojunk=False).get_opcodes()
        hunks: list[tuple[int, list[str], list[str]]] = []
        for index, (tag, i1, i2, j1, j2) in enumerate(opcodes):
            if tag == "equal":
                continue
            old_block = before[i1:i2]
            new_block = after[j1:j2]
            equal_before: list[str] = []
            if index > 0 and opcodes[index - 1][0] == "equal":
                prev_i1, prev_i2 = opcodes[index - 1][1], opcodes[index - 1][2]
                equal_before = before[max(prev_i1, prev_i2 - 2) : prev_i2]
            equal_after: list[str] = []
            if index + 1 < len(opcodes) and opcodes[index + 1][0] == "equal":
                next_i1, next_i2 = opcodes[index + 1][1], opcodes[index + 1][2]
                equal_after = before[next_i1 : min(next_i2, next_i1 + 2)]
            position: int | None = None
            for context_size in (2, 1, 0):
                if context_size == 0 and not old_block:
                    continue
                prefix = equal_before[-context_size:] if context_size else []
                suffix = equal_after[:context_size] if context_size else []
                pattern = [*prefix, *old_block, *suffix]
                matches = [
                    start
                    for start in range(len(current) - len(pattern) + 1)
                    if current[start : start + len(pattern)] == pattern
                ]
                if len(matches) == 1:
                    position = matches[0] + len(prefix)
                    break
            if position is None:
                raise SpliceConflictError("A full-snapshot transform edit cannot be rebased onto changed YAML")
            hunks.append((position, old_block, new_block))
        for position, old_block, new_block in sorted(hunks, key=lambda hunk: hunk[0], reverse=True):
            if current[position : position + len(old_block)] != old_block:
                raise SpliceConflictError("A full-snapshot transform edit cannot be rebased onto changed YAML")
            current[position : position + len(old_block)] = new_block
        return "".join(current)

    def _apply_replay_edit(
        self,
        current_yaml: str,
        edit: TransformNodeEdit,
        indent_depth: int,
    ) -> str:
        """Replay one transform node edit against the current YAML.

        The stored snapshot is returned only when the current YAML exactly
        matches the recorded base. Mutator-based edits are replayed onto
        the current YAML state; parse errors and mutator exceptions raise
        ``SpliceConflictError`` rather than falling back to the snapshot.

        Args:
            current_yaml: YAML state before this edit.
            edit: Recorded edit snapshots and replay callbacks.
            indent_depth: Indentation depth expected by the node.

        Returns:
            YAML state after applying the edit.

        Raises:
            SpliceConflictError: When the edit cannot be replayed against
                the current YAML state.
        """
        if current_yaml == edit.before_yaml:
            return edit.after_yaml
        if edit.mutators:
            fragment = _load_fragment(current_yaml, indent_depth)
            if fragment is not None:
                try:
                    for mutate in edit.mutators:
                        mutate(fragment.task)
                except Exception as exc:  # noqa: BLE001
                    raise SpliceConflictError(
                        "A transform edit cannot be replayed against the current YAML state"
                    ) from exc
                return fragment.dump()
            raise SpliceConflictError("A transform edit base YAML could not be parsed")
        raise SpliceConflictError("A full-snapshot transform edit cannot be replayed against a changed YAML base")

    def _replay_group_subset(
        self,
        touching: list[TransformGroup],
        node_id: str,
        group_ids: set[int],
        base_text: str,
        indent_depth: int,
    ) -> str:
        """Replay selected transform groups for one node in creation order.

        Args:
            touching: Ordered transform groups that edit ``node_id``.
            node_id: Node identifier being replayed.
            group_ids: Transform group identifiers to apply.
            base_text: YAML state before the first group.
            indent_depth: Indentation depth expected by the node.

        Returns:
            YAML state after applying the selected groups.
        """
        state = base_text
        for group in touching:
            if group.group_id in group_ids:
                state = self._replay_approval_edit(state, group.edits[node_id], indent_depth)
        return state

    def _replay_approval_edit(
        self,
        current_yaml: str,
        edit: TransformNodeEdit,
        indent_depth: int,
    ) -> str:
        """Replay a node edit during approval, rebasing full snapshots.

        Args:
            current_yaml: YAML state before this edit.
            edit: Recorded edit snapshots and replay callbacks.
            indent_depth: Indentation depth expected by the node.

        Returns:
            YAML state after applying the edit.
        """
        if edit.mutators:
            return self._apply_replay_edit(current_yaml, edit, indent_depth)
        return self._rebase_full_snapshot(current_yaml, edit)

    def _sync_node_after_group_replay(
        self,
        node_id: str,
        base_yaml: str,
        working_yaml: str,
        approved_yaml: str,
    ) -> bool:
        """Update progression and fields after replaying group decisions.

        The approved YAML used for source splicing excludes undecided
        groups; the working YAML keeps accepted and undecided changes for
        subsequent replay.

        Args:
            node_id: Graph node identifier.
            base_yaml: State immediately before the earliest remaining group.
            working_yaml: Resulting YAML after applying non-rejected groups.
            approved_yaml: Resulting YAML after applying accepted groups only.

        Returns:
            True when the node's content changed.
        """
        node = self.get_node(node_id)
        if node is None:
            return False
        before_yaml = node.yaml_lines
        before_progression = list(node.progression)
        progression = node.progression
        anchor_index = next(
            (index for index in range(len(progression) - 1, -1, -1) if progression[index].yaml_lines == base_yaml),
            None,
        )
        if anchor_index is not None:
            prefix = list(progression[: anchor_index + 1])
        else:
            pass_number = progression[0].pass_number if progression else 0
            base_state = NodeState(
                id=f"{node.node_id}@0",
                pass_number=pass_number,
                phase="scanned",
                yaml_lines=base_yaml,
                content_hash=_content_hash(base_yaml),
                timestamp=datetime.now(UTC).isoformat(),
                approved=False,
                source="",
            )
            prefix = [base_state]
        pass_number = progression[-1].pass_number if progression else 0
        new_states: list[NodeState] = []
        if approved_yaml != base_yaml:
            new_states.append(
                NodeState(
                    id=f"{node.node_id}@{len(prefix)}",
                    pass_number=pass_number,
                    phase="transformed",
                    yaml_lines=approved_yaml,
                    content_hash=_content_hash(approved_yaml),
                    timestamp=datetime.now(UTC).isoformat(),
                    approved=True,
                    source="deterministic",
                )
            )
        if working_yaml != approved_yaml:
            new_states.append(
                NodeState(
                    id=f"{node.node_id}@{len(prefix) + len(new_states)}",
                    pass_number=pass_number,
                    phase="transformed",
                    yaml_lines=working_yaml,
                    content_hash=_content_hash(working_yaml),
                    timestamp=datetime.now(UTC).isoformat(),
                    approved=False,
                    source="deterministic",
                )
            )
        node.progression[:] = [*prefix, *new_states]
        node.state = node.progression[-1]
        matching_state = next(
            (state for state in reversed(node.progression) if state.yaml_lines == working_yaml),
            None,
        )
        if matching_state is not None:
            _restore_node_state(node, matching_state)
        else:
            node.update_from_yaml(working_yaml)
        if node.yaml_lines != before_yaml or node.progression != before_progression:
            self._dirty_nodes.add(node_id)
            self._mark_content_changed()
            return True
        return False

    def _reject_single_node(self, node_id: str) -> bool:
        """Reject unapproved progression entries on a single node.

        Args:
            node_id: Graph node identifier.

        Returns:
            True if any entries were removed or violations declined.
        """
        node = self.get_node(node_id)
        if node is None:
            return False

        first_unapproved = next(
            (i for i, s in enumerate(node.progression) if not s.approved),
            None,
        )
        if first_unapproved is None:
            return bool(self.decline_pending_review(node_id))

        if first_unapproved == 0:
            restored = node.progression[0]
            restored_entries = [restored]
        else:
            restored_entries = node.progression[:first_unapproved]
            restored = restored_entries[-1]

        if not _restore_node_state(node, restored):
            return False

        self.decline_pending_review(node_id)
        node.progression[:] = restored_entries
        node.state = restored
        self._mark_content_changed()
        return True

    async def apply_transform(
        self,
        node_id: str,
        transform_fn: (
            Callable[[_CommentedMap, ViolationDict], bool | Awaitable[bool]]
            | Callable[[_CommentedMap, ViolationDict, TransformEditContext], bool | Awaitable[bool]]
        ),
        violation: ViolationDict,
        *,
        accepts_context: bool | None = None,
    ) -> bool:
        """Apply a graph-aware node transform via an ephemeral CommentedMap.

        Parses ``node.yaml_lines`` into a ruamel ``CommentedMap``,
        invokes the transform, serializes the result back into
        ``node.yaml_lines``, and calls ``node.update_from_yaml()``
        to rebuild typed fields.  The node is marked dirty on success.

        Supports both sync and async transform functions.  Sync
        functions (deterministic transforms) are called directly;
        async functions (e.g. AI transforms) are awaited.  Transforms that
        declare a third positional parameter receive a
        ``TransformEditContext`` for transactional edits to related
        graph nodes.

        Args:
            node_id: Graph node identifier.
            transform_fn: ``(CommentedMap, ViolationDict) -> bool``,
                ``async (CommentedMap, ViolationDict) -> bool``, or a
                context-aware variant accepting ``TransformEditContext`` as
                its third positional parameter.
            violation: Violation dict passed to the transform.
            accepts_context: Explicitly state whether the callable takes a
                ``TransformEditContext``. When omitted, signature inspection
                preserves compatibility for direct callers.

        Returns:
            True if the transform modified the node.
        """
        from ruamel.yaml.comments import CommentedMap, CommentedSeq  # noqa: PLC0415

        from apme_engine.graph.yaml_utils import FormattedYAML  # noqa: PLC0415

        node = self.get_node(node_id)
        if node is None or not node.yaml_lines:
            return False

        frag_config = dict(FormattedYAML.default_config)
        frag_config["explicit_start"] = False
        yaml = FormattedYAML(
            typ="rt",
            pure=True,
            version=(1, 1),
            config=frag_config,  # type: ignore[arg-type]
        )
        try:
            data = yaml.load(node.yaml_lines)
        except Exception:  # noqa: BLE001
            data = None

        anchored_fallback = False
        task: CommentedMap | None = None
        wrapper_seq: CommentedSeq | None = None
        if isinstance(data, CommentedSeq) and len(data) == 1 and isinstance(data[0], CommentedMap):
            task = data[0]
            wrapper_seq = data
        elif isinstance(data, CommentedMap):
            task = data
        if task is None:
            sanitized_fragment = _sanitize_external_aliases(node.yaml_lines)
            if sanitized_fragment is None:
                return False
            try:
                data = yaml.load(sanitized_fragment.text)
            except Exception:  # noqa: BLE001
                return False
            if isinstance(data, CommentedSeq) and len(data) == 1 and isinstance(data[0], CommentedMap):
                task = data[0]
                wrapper_seq = data
            elif isinstance(data, CommentedMap):
                task = data
            if task is None:
                return False
            anchored_fallback = True

        anchored_keys = _anchored_top_level_keys(node.yaml_lines) if not anchored_fallback else frozenset()
        anchored_before = (
            {key: copy.deepcopy(task[key]) for key in anchored_keys if key in task} if anchored_keys else {}
        )
        before_task = copy.deepcopy(task) if anchored_fallback else None

        transform_violation = dict(violation)
        inherited_notify = False
        stack = [node_id]
        seen = {node_id}
        while stack and not inherited_notify:
            current = stack.pop()
            for src, _, data in self.g.in_edges(current, data=True):
                if data.get("edge_type") not in {
                    EdgeType.CONTAINS.value,
                    EdgeType.IMPORT.value,
                    EdgeType.INCLUDE.value,
                }:
                    continue
                if src in seen:
                    continue
                seen.add(src)
                ancestor = self.get_node(src)
                if ancestor is None:
                    continue
                if ancestor.node_type == NodeType.BLOCK and bool(ancestor.notify):
                    inherited_notify = True
                    break
                stack.append(src)
        if inherited_notify:
            transform_violation["_inherited_notify"] = True

        defaults_paths, defaults_overflow = _collect_defaults_paths(self, node_id)
        module_defaults_mode = defaults_overflow or any(
            _defaults_supply_mode(path, node.module) for path in defaults_paths if path
        )
        module_defaults_update_only = defaults_overflow or any(
            _defaults_supply_update_only(path, node.module) for path in defaults_paths if path
        )
        if module_defaults_mode:
            transform_violation["_module_defaults_mode"] = True
        if module_defaults_update_only:
            transform_violation["_module_defaults_update_only"] = True

        owner_before = node.yaml_lines

        def _postprocess_after_transform() -> tuple[str, dict[str, object] | None] | None:
            if anchored_keys:
                for key in anchored_keys:
                    if key not in anchored_before or key not in task:
                        return None
                    if type(anchored_before[key]) is not type(task[key]) or anchored_before[key] != task[key]:
                        return None
            if before_task is not None:
                changes = _top_level_scalar_changes(before_task, task)
                if changes is None:
                    return None
                patched = _patch_top_level_scalars(node.yaml_lines, changes, yaml)
                if patched is None:
                    return None
                return patched, changes
            if wrapper_seq is not None:
                _preserve_named_anchors(wrapper_seq)
                text = yaml.dumps(wrapper_seq)
            else:
                _preserve_named_anchors(task)
                text = yaml.dumps(task)
            if node.indent_depth and _detect_indent(text) != node.indent_depth:
                text = _reindent(text, node.indent_depth)
            return text, None

        def _apply_postprocessed_text(postprocessed: tuple[str, dict[str, object] | None]) -> str:
            new_text, scalar_changes = postprocessed
            if scalar_changes is not None:
                node.yaml_lines = new_text
                _apply_top_level_scalar_changes(node, scalar_changes)
                self._dirty_nodes.add(node_id)
                self._mark_content_changed()
            else:
                node.update_from_yaml(new_text)
                self._dirty_nodes.add(node_id)
                self._mark_content_changed()
            return new_text

        if accepts_context if accepts_context is not None else _accepts_transform_context(transform_fn):
            session = TransformEditContext(self, node_id, task, owner_before)  # type: ignore[arg-type]
            contextual = cast(
                "Callable[[_CommentedMap, ViolationDict, TransformEditContext], bool | Awaitable[bool]]",
                transform_fn,
            )
            context_result = contextual(task, transform_violation, session)
            if inspect.isawaitable(context_result):
                context_applied = await context_result
            else:
                context_applied = context_result
            if not context_applied:
                return False
            postprocessed = _postprocess_after_transform()
            if postprocessed is None:
                return False
            new_text = _apply_postprocessed_text(postprocessed)
            session.commit(new_text)
            return True

        plain = cast("Callable[[_CommentedMap, ViolationDict], bool | Awaitable[bool]]", transform_fn)
        result = plain(task, transform_violation)
        if inspect.isawaitable(result):
            plain_applied = await result
        else:
            plain_applied = result
        if not plain_applied:
            return False
        postprocessed = _postprocess_after_transform()
        if postprocessed is None:
            return False
        new_text = _apply_postprocessed_text(postprocessed)
        mutators: tuple[Callable[[_CommentedMap], bool], ...] = ()
        if not inspect.isawaitable(result):

            def _mutator(
                mapping: _CommentedMap,
                _fn: Callable[[_CommentedMap, ViolationDict], bool | Awaitable[bool]] = plain,
                _violation: ViolationDict = violation,
            ) -> bool:
                return bool(_fn(mapping, _violation))

            mutators = (_mutator,)
        self.register_transform_edits(
            node_id,
            {node_id: TransformNodeEdit(owner_before, new_text, mutators)},
        )
        return True
