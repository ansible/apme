"""Violation ledger and approval workflow mixin for ContentGraph."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from apme_engine.graph.audit_metadata import AI_TRIAGE_SKIPPED
from apme_engine.graph.types import RemediationResolution, ViolationDict

if TYPE_CHECKING:
    pass

from apme_engine.graph.content_model import GraphState as GraphState
from apme_engine.graph.content_model import ViolationRecord as ViolationRecord
from apme_engine.graph.content_model import _violation_key as _violation_key


class GraphViolationMixin(GraphState):
    """Violation ledger and approval workflow methods."""

    def collect_violations(self) -> list[ViolationDict]:
        """Collect all remaining (open) violations from the graph.

        Delegates to ``query_violations(status="open")``.

        Returns:
            Combined list of ``ViolationDict`` from all nodes.
        """
        return self.query_violations(status="open")

    def register_violations(
        self,
        violations: list[ViolationDict],
        pass_number: int,
    ) -> None:
        """Register violations into the ledger of their respective nodes.

        New violations are inserted with ``status="open"``.  Already-open
        violations are no-ops (re-confirmed).  Previously-fixed violations
        that reappear are reopened (regression).

        Args:
            violations: Violation dicts (``path`` must be a graph node ID).
            pass_number: Convergence pass that produced these violations.
        """
        for v in violations:
            node_id = str(v.get("path", ""))
            node = self.get_node(node_id)
            if node is None:
                continue
            key = _violation_key(v)
            existing = node.violation_ledger.get(key)
            if existing is None:
                node.violation_ledger[key] = ViolationRecord(
                    key=key,
                    violation=v,
                    status="open",
                    discovered_in_pass=pass_number,
                )
            elif existing.status == "ai_abstained":
                # Keep abstention; refresh payload only.
                existing.violation = v
            elif existing.status == "declined" or existing.ai_triage_skipped:
                # Gate 1/2 user rejection is sticky for the session (ADR-062).
                # A triage skip can be fixed by another patch. If the finding
                # reappears, keep it excluded from AI execution.
                existing.status = "declined"
                existing.violation = v
                existing.fixed_by = None
                existing.fixed_in_pass = None
            elif existing.status in ("fixed", "pending_review", "proposed"):
                existing.status = "open"
                existing.violation = v
                existing.fixed_by = None
                existing.fixed_in_pass = None
            else:
                existing.violation = v

    def resolve_violations(
        self,
        node_id: str,
        remaining_rule_ids: set[str],
        *,
        fixed_by: str,
        pass_number: int,
        status: str = "fixed",
        remaining_violations: list[ViolationDict] | None = None,
        unassessed_rule_ids: frozenset[str] = frozenset(),
        deferred_sources: frozenset[str] = frozenset(),
    ) -> int:
        """Transition open violations when absent from a rescan.

        For the given node, any open ledger entry whose rule_id is
        **not** in ``remaining_rule_ids`` transitions to *status*. When rescan
        payloads are supplied, distinct argspec diagnostics resolve separately.
        Rules with incomplete assessment retain their ledger entries. A patch
        can also resolve a skipped triage finding on the node it changes.

        Use ``status="fixed"`` for deterministic transforms (auto-approved),
        ``status="pending_review"`` for deterministic transforms awaiting
        Gate 1 approval (interactive), and ``status="proposed"`` for AI
        transforms (pending human review).

        Args:
            node_id: Graph node whose ledger to update.
            remaining_rule_ids: Normalized rule IDs still present
                after the rescan.
            fixed_by: Attribution (``"deterministic"`` or ``"ai"``).
            pass_number: Convergence pass of the resolution.
            status: Target status (``"fixed"`` or ``"proposed"``).
            remaining_violations: Rescan payloads for distinguishing diagnostics
                with the same rule ID; None retains rule-level reconciliation.
            unassessed_rule_ids: Rules that could not assess every invocation
                context on this node, independent of visible findings.
            deferred_sources: Validator ``source`` values whose findings must
                remain open because that validator failed the rescan; ``"*"``
                defers every source.

        Returns:
            Number of violations transitioned.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        remaining_keys = {_violation_key(v) for v in remaining_violations} if remaining_violations is not None else None
        has_pending_patch = any(
            not step.approved and step.source in {"ai", "deterministic"} for step in node.progression
        )
        count = 0
        for record in node.violation_ledger.values():
            skipped_with_patch = record.status == "declined" and record.ai_triage_skipped and has_pending_patch
            if record.status != "open" and not skipped_with_patch:
                continue
            record_source = str(record.violation.get("source") or "")
            if deferred_sources and ("*" in deferred_sources or record_source in deferred_sources):
                continue
            rule_id = record.key[1]
            if rule_id in unassessed_rule_ids:
                continue
            if rule_id not in remaining_rule_ids or (
                len(record.key) == 3 and remaining_keys is not None and record.key not in remaining_keys
            ):
                record.status = status
                record.fixed_by = fixed_by
                record.fixed_in_pass = pass_number
                count += 1
        return count

    def abstain_violations(
        self,
        node_id: str,
        rule_ids: frozenset[str],
        *,
        reasons: dict[str, tuple[str, str]] | None = None,
    ) -> int:
        """Transition ``open`` violations to ``ai_abstained`` on a node.

        Called when the AI attempted violations on this node but could
        not produce a fix (returned ``None`` or ``AISkipped``).

        ``fixed_in_pass`` is intentionally **not** set because
        ``ai_abstained`` is not a resolution — the violation remains
        open for manual review.

        The ``remediation_resolution`` is stamped by
        :meth:`query_violations` at query time based on
        ``ViolationRecord.status`` — no dict mutation here.

        Args:
            node_id: Graph node whose violations to mark.
            rule_ids: Set of normalized rule IDs the AI abstained from.
            reasons: Optional mapping of ``normalized_rule_id`` to
                ``(reason, suggestion)`` from the AI provider.

        Returns:
            Number of violations transitioned to ``ai_abstained``.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        count = 0
        for record in node.violation_ledger.values():
            if record.status != "open":
                continue
            rule_id = record.key[1]
            if rule_id in rule_ids:
                record.status = "ai_abstained"
                if reasons is not None:
                    reason_pair = reasons.get(rule_id)
                    if reason_pair is not None:
                        record.ai_reason, record.ai_suggestion = reason_pair
                count += 1
        return count

    def _transition_violations(
        self,
        node_id: str,
        from_status: str,
        to_status: str,
        *,
        clear_attribution: bool = False,
    ) -> int:
        """Move a node's ledger entries from one status to another.

        Args:
            node_id: Graph node whose violations to transition.
            from_status: Only entries currently in this status move.
            to_status: Status to assign to matching entries.
            clear_attribution: When True, reset ``fixed_by`` and
                ``fixed_in_pass`` on transitioned entries (declines).

        Returns:
            Number of violations transitioned.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        count = 0
        for record in node.violation_ledger.values():
            if record.status == from_status:
                record.status = to_status
                if clear_attribution:
                    record.fixed_by = None
                    record.fixed_in_pass = None
                count += 1
        return count

    def approve_pending_review(self, node_id: str) -> int:
        """Promote ``pending_review`` violations to ``fixed`` on a node.

        Called when the user approves a deterministic Gate 1 proposal.

        Args:
            node_id: Graph node whose pending reviews to approve.

        Returns:
            Number of violations promoted.
        """
        return self._transition_violations(node_id, "pending_review", "fixed")

    def decline_pending_review(self, node_id: str) -> int:
        """Transition ``pending_review`` violations to ``declined`` on a node.

        Called when the user rejects a deterministic Gate 1 proposal.

        Args:
            node_id: Graph node whose pending reviews to decline.

        Returns:
            Number of violations declined.
        """
        return self._transition_violations(node_id, "pending_review", "declined", clear_attribution=True)

    def approve_proposed(self, node_id: str) -> int:
        """Promote ``proposed`` violations to ``fixed`` on a node.

        Called when the user approves an AI proposal.

        Args:
            node_id: Graph node whose proposals to approve.

        Returns:
            Number of violations promoted.
        """
        return self._transition_violations(node_id, "proposed", "fixed")

    def decline_proposed(self, node_id: str) -> int:
        """Transition ``proposed`` violations to ``declined`` on a node.

        Called when the user rejects an AI proposal.  The node's YAML
        should already be rolled back via ``reject_node()`` before
        calling this.

        Args:
            node_id: Graph node whose proposals to decline.

        Returns:
            Number of violations declined.
        """
        return self._transition_violations(node_id, "proposed", "declined", clear_attribution=True)

    def decline_open_violations(self, violations: list[ViolationDict]) -> int:
        """Transition matching ``open`` ledger entries to sticky ``declined``.

        Used by AI escalation triage (Skip / not Included) so a Gate 2
        rescan cannot reopen skipped AI-candidates (ADR-062).

        Args:
            violations: Violation dicts identifying ledger rows (``path`` + rule).

        Returns:
            Number of violations declined.
        """
        count = 0
        for v in violations:
            node_id = str(v.get("path", ""))
            node = self.get_node(node_id)
            if node is None:
                continue
            key = _violation_key(v)
            record = node.violation_ledger.get(key)
            if record is not None and record.status == "open":
                record.status = "declined"
                record.fixed_by = None
                record.fixed_in_pass = None
                record.ai_triage_skipped = True
                count += 1
        return count

    def query_violations(
        self,
        *,
        status: str | None = None,
        fixed_by: str | None = None,
    ) -> list[ViolationDict]:
        """Query violations across all nodes with optional filters.

        The ledger ``ViolationRecord.status`` is the single source of
        truth for resolution.  This method stamps
        ``remediation_resolution`` on returned dicts for statuses that
        have a deterministic mapping (``ai_abstained``, ``proposed``,
        ``declined``).  Downstream code should not re-derive resolution
        for these statuses.

        Args:
            status: Filter by status: ``"open"``, ``"fixed"``,
                ``"pending_review"``, ``"proposed"``, ``"declined"``, or
                ``"ai_abstained"`` (``None`` = all).
            fixed_by: Filter by attribution (``None`` = all).

        Returns:
            Flat list of ``ViolationDict`` from matching records.
        """
        _status_resolution: dict[str, RemediationResolution] = {
            "ai_abstained": RemediationResolution.AI_ABSTAINED,
            "proposed": RemediationResolution.AI_PROPOSED,
            "declined": RemediationResolution.USER_REJECTED,
        }
        # pending_review is deterministic Gate 1 only — do not map to AI_PROPOSED.

        result: list[ViolationDict] = []
        for node in self.nodes():
            for record in node.violation_ledger.values():
                if status is not None and record.status != status:
                    continue
                if fixed_by is not None and record.fixed_by != fixed_by:
                    continue
                vdict = dict(record.violation)
                mapped = _status_resolution.get(record.status)
                if mapped is not None and not (record.status == "proposed" and record.fixed_by == "deterministic"):
                    vdict["remediation_resolution"] = mapped
                if record.ai_reason:
                    vdict["ai_reason"] = record.ai_reason
                if record.ai_suggestion:
                    vdict["ai_suggestion"] = record.ai_suggestion
                if record.status == "declined" and record.ai_triage_skipped:
                    vdict[AI_TRIAGE_SKIPPED] = "true"
                result.append(vdict)
        return result

    def _blocked_approval_groups(self, source_filter: str) -> set[int]:
        """Return transform groups whose changes cannot be auto-approved.

        A group is blocked when its own source does not match the filter, when
        it was built on an unapproved filtered-out snapshot, when it depends
        transitively on another blocked group, or when its edit contributes to
        a progression boundary blocked by another group or filtered-out entry.

        Args:
            source_filter: Source value being auto-approved.

        Returns:
            Set of blocked transform group identifiers.
        """
        groups = list(self._transform_groups)
        blocked: set[int] = set()
        changed = True
        while changed:
            changed = False
            for group in groups:
                if group.group_id in blocked:
                    continue
                if group.source and group.source != source_filter:
                    blocked.add(group.group_id)
                    changed = True
                    continue
                if group.depends_on_ai and any(
                    node is not None
                    and any(
                        not entry.approved and entry.source and entry.source != source_filter
                        for entry in node.progression
                    )
                    for node_id in group.edits
                    for node in (self.get_node(node_id),)
                ):
                    blocked.add(group.group_id)
                    changed = True
                    continue
                if any(dependency in blocked for dependency in group.depends_on_groups):
                    blocked.add(group.group_id)
                    changed = True
            starts = self._blocked_progression_starts_for(blocked, source_filter)
            for group in groups:
                if group.group_id in blocked:
                    continue
                for node_id, edit in group.edits.items():
                    start = starts.get(node_id)
                    if start is None:
                        continue
                    node = self.get_node(node_id)
                    if node is None:
                        continue
                    if not any(state.yaml_lines == edit.after_yaml for state in node.progression[:start]):
                        blocked.add(group.group_id)
                        changed = True
                        break
        return blocked

    def _blocked_progression_starts_for(
        self,
        blocked_ids: set[int],
        source_filter: str,
    ) -> dict[str, int]:
        """Locate progression boundaries blocked by groups or filtered sources.

        Args:
            blocked_ids: Transform group identifiers that cannot settle.
            source_filter: Source value being auto-approved.

        Returns:
            Mapping of node ID to the earliest progression index that must not
            be auto-approved.
        """
        starts: dict[str, int] = {}
        for node in self.nodes():
            for index, state in enumerate(node.progression):
                if not state.approved and state.source and state.source != source_filter:
                    starts[node.node_id] = min(starts.get(node.node_id, len(node.progression)), index)
                    break
        for group in self._transform_groups:
            if group.group_id not in blocked_ids:
                continue
            for node_id, edit in group.edits.items():
                target_node = self.get_node(node_id)
                if target_node is None:
                    continue
                match_index = next(
                    (
                        index
                        for index, state in enumerate(target_node.progression)
                        if state.yaml_lines == edit.after_yaml
                    ),
                    None,
                )
                blocked_at = match_index if match_index is not None else 1
                starts[node_id] = min(starts.get(node_id, len(target_node.progression)), blocked_at)
        return starts

    def _blocked_progression_starts(self, source_filter: str) -> dict[str, int]:
        """Locate progression entries blocked by groups or filtered sources.

        Args:
            source_filter: Source value being auto-approved.

        Returns:
            Mapping of node ID to the earliest progression index that must not
            be auto-approved.
        """
        blocked_ids = self._blocked_approval_groups(source_filter)
        return self._blocked_progression_starts_for(blocked_ids, source_filter)

    def approve_pending(
        self,
        node_id: str | None = None,
        *,
        source_filter: str | None = None,
    ) -> int:
        """Approve pending progression entries.

        When ``node_id`` is given, only that node's entries are approved.
        When ``None``, entries across the entire graph are approved.

        When ``source_filter`` is set (e.g., ``"deterministic"``), only
        entries whose ``source`` matches the filter **or** whose
        ``source`` is empty (scan entries, initial state) are approved.
        This auto-approves Tier 1 transforms and their associated scan
        snapshots while leaving ``source="ai"`` entries pending. Entries
        that build on an unapproved entry or a blocked transform group
        (including coupled notify edits that depend on pending AI changes)
        stay pending as well, and later entries on the same node remain
        pending because they include those unapproved bytes.

        Since ``NodeState`` is frozen, each pending entry is replaced
        with a copy that has ``approved=True``.

        Args:
            node_id: Optional node to scope approval to.
            source_filter: When set, skip entries whose non-empty
                ``source`` differs from this value.

        Returns:
            Number of entries approved.
        """
        count = 0
        blocked_starts = self._blocked_progression_starts(source_filter) if source_filter is not None else {}
        targets = [self.get_node(node_id)] if node_id else list(self.nodes())
        for node in targets:
            if node is None:
                continue
            blocked_tail = False
            blocked_from = blocked_starts.get(node.node_id)
            for i, entry in enumerate(node.progression):
                if entry.approved:
                    continue
                if source_filter is not None and entry.source and entry.source != source_filter:
                    blocked_tail = True
                    continue
                if source_filter is not None and (blocked_tail or (blocked_from is not None and i >= blocked_from)):
                    blocked_tail = True
                    continue
                node.progression[i] = replace(entry, approved=True)
                count += 1
            if node.progression:
                last_approved = next(
                    (s for s in reversed(node.progression) if s.approved),
                    node.progression[-1],
                )
                node.state = last_approved
        if count:
            self._mark_content_changed()
        return count

    def approve_node(self, node_id: str) -> bool:
        """Approve pending entries for a node and its coupled transform edits.

        Args:
            node_id: Graph node identifier.

        Returns:
            True if any entries were approved or coupled edits settled.
        """
        node = self.get_node(node_id)
        if node is None:
            return False
        before = (
            any(not entry.approved for entry in node.progression),
            any(record.status == "pending_review" for record in node.violation_ledger.values()),
            bool(self.transform_groups_for_owner(node_id) or self.transform_groups_containing(node_id)),
        )
        _, approved = self.apply_approval_decisions({node_id: True})
        return node_id in approved or any(before)

    def reject_node(self, node_id: str) -> bool:
        """Reject unapproved entries for a node and its coupled transform edits.

        Args:
            node_id: Graph node identifier.

        Returns:
            True if any entries or coupled edits were reverted.
        """
        node = self.get_node(node_id)
        if node is None:
            return False
        rejected, _ = self.apply_approval_decisions({node_id: False})
        return node_id in rejected
