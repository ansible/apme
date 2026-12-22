"""Engine AI escalation and proposal assembly."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import os
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import TYPE_CHECKING

from apme.v1.common_pb2 import (
    ProgressUpdate,
)
from apme.v1.engine_pb2 import (
    AWAITING_AI_TRIAGE,
    AWAITING_APPROVAL,
    COMPLETE,
    PROCESSING,
    AiTriageReady,
    FixOptions,
    FixReport,
    Proposal,
    ProposalsReady,
    SessionError,
    SessionEvent,
)
from apme_engine.daemon.deadline import (
    BudgetConfigError,
    parse_ai_concurrency,
)
from apme_engine.daemon.engine_server_helpers import _collect_ai_triage_candidates as _collect_ai_triage_candidates
from apme_engine.daemon.engine_server_helpers import _decline_skipped_ai_escalation as _decline_skipped_ai_escalation
from apme_engine.daemon.engine_server_helpers import (
    _filter_violations_by_escalate_targets as _filter_violations_by_escalate_targets,
)
from apme_engine.daemon.engine_server_helpers import (
    _finish_pending_file_reassessment as _finish_pending_file_reassessment,
)
from apme_engine.daemon.engine_server_helpers import logger as logger
from apme_engine.daemon.engine_server_state import EngineServicerState

if TYPE_CHECKING:
    from apme_engine.remediation.ai_provider import AIProvider
from apme_engine.daemon.engine_session_stream import EngineSessionStreamMixin
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.daemon.session_approval import (
    _current_approval_token,
    _enrich_violations_from_graph,
    _extend_with_unattached,
    _format_spliced_patches,
    _reconcile_after_approval,
    _record_rejected_proposal,
    _reject_unapproved_graph_progress,
    _write_patches_to_session,
)
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.engine.models import RemediationClass, ViolationDict
from apme_engine.graph.content_graph import ContentGraph
from apme_engine.remediation.graph_engine import GraphFixReport, SpliceConflictError


class EngineAiProposalMixin(EngineServicerState):
    """Engine AI escalation and proposal assembly."""

    @staticmethod
    def _resolve_ai_provider(fix_opts: FixOptions | None) -> AIProvider | None:
        """Create an AbbenayProvider when AI escalation is requested.

        Uses fix_opts.ai_model for the model, falls back to APME_AI_MODEL
        env var.  Abbenay address is auto-discovered or read from
        APME_ABBENAY_ADDR.

        Args:
            fix_opts: FixOptions from the client request (may be None).

        Returns:
            AbbenayProvider instance, or None if AI is not enabled or
            prerequisites are missing.
        """
        if not fix_opts or not fix_opts.enable_ai:
            return None

        try:
            from apme_engine.remediation.abbenay_provider import (  # noqa: PLC0415
                AbbenayProvider,
                discover_abbenay,
            )
        except ImportError:
            logger.warning("AI escalation requested but abbenay_grpc is not installed")
            return None

        addr = os.environ.get("APME_ABBENAY_ADDR") or discover_abbenay()
        if not addr:
            logger.warning("AI escalation requested but no Abbenay daemon found")
            return None

        model = fix_opts.ai_model or os.environ.get("APME_AI_MODEL")
        if not model:
            logger.warning("AI escalation requested but no model specified (--model or APME_AI_MODEL)")
            return None

        token = os.environ.get("APME_ABBENAY_TOKEN")

        try:
            provider = AbbenayProvider(addr, token=token, model=model)
        except ImportError:
            logger.warning("Failed to create AbbenayProvider — abbenay-client not installed")
            return None
        except ValueError:
            logger.warning("Failed to create AbbenayProvider — invalid APME_ABBENAY_ADDR %r", addr)
            return None

        logger.info("AI provider ready: %s model=%s", addr, model)
        return provider

    @staticmethod
    def _normalized_proposal_yaml_pair(
        before_yaml: str,
        after_yaml: str,
        fromfile: str,
        tofile: str,
    ) -> tuple[str, str, str]:
        """Normalize proposal YAML and build a unified diff from the result.

        Args:
            before_yaml: Original YAML text.
            after_yaml: Proposed YAML text.
            fromfile: Label for the diff "from" side.
            tofile: Label for the diff "to" side.

        Returns:
            Tuple of normalized before text, normalized after text, and unified diff.
        """
        from apme_engine.remediation.proposal_yaml import normalize_proposal_yaml

        before = normalize_proposal_yaml(before_yaml)
        after = normalize_proposal_yaml(after_yaml)
        diff_hunk = "".join(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=fromfile,
                tofile=tofile,
            )
        )
        return before, after, diff_hunk

    @staticmethod
    def _build_tier1_proposals(
        tier1_node_proposals: Sequence[object],
    ) -> list[Proposal]:
        """Convert ``Tier1NodeProposal`` objects to proto ``Proposal``.

        Args:
            tier1_node_proposals: ``Tier1NodeProposal`` objects from the graph engine.

        Returns:
            List of Proposal protos with ``source="deterministic"``, ``tier=1``.
        """
        from apme_engine.remediation.graph_engine import Tier1NodeProposal  # noqa: PLC0415

        proposals: list[Proposal] = []
        for idx, item in enumerate(tier1_node_proposals):
            tnp: Tier1NodeProposal = item  # type: ignore[assignment]
            rule_id = ",".join(tnp.rule_ids) if tnp.rule_ids else "deterministic"

            before_text, after_text, diff_hunk = EngineAiProposalMixin._normalized_proposal_yaml_pair(
                tnp.before_yaml,
                tnp.after_yaml,
                fromfile=f"a/{tnp.file_path}",
                tofile=f"b/{tnp.file_path} (Tier 1)",
            )

            summaries = getattr(tnp, "violation_summaries", None) or []
            explanation_lines = [str(s) for s in summaries if s]
            diff_parts = [diff_hunk] if diff_hunk else []
            coupled_changes = getattr(tnp, "coupled_changes", None) or []
            for change in coupled_changes:
                change_before, change_after, change_diff = EngineAiProposalMixin._normalized_proposal_yaml_pair(
                    str(getattr(change, "before_yaml", "")),
                    str(getattr(change, "after_yaml", "")),
                    fromfile=f"a/{getattr(change, 'file_path', '')}",
                    tofile=f"b/{getattr(change, 'file_path', '')} (Tier 1 coupled)",
                )
                if change_before == change_after and not change_diff:
                    continue
                if change_diff:
                    diff_parts.append(change_diff)
                change_path = str(getattr(change, "file_path", "") or "")
                change_node = str(getattr(change, "node_id", "") or "")
                explanation_lines.append(f"Coupled change in {change_path} ({change_node})")
            diff_hunk = "".join(diff_parts)
            explanation = "\n".join(explanation_lines) if explanation_lines else f"Deterministic fix for {rule_id}"
            proposals.append(
                Proposal(
                    id=f"t1-{idx:04d}",
                    file=tnp.file_path,
                    rule_id=rule_id,
                    line_start=tnp.line_start,
                    line_end=tnp.line_end,
                    before_text=before_text,
                    after_text=after_text,
                    diff_hunk=diff_hunk,
                    confidence=1.0,
                    explanation=explanation,
                    tier=1,
                    status="proposed",
                    source="deterministic",
                    path=tnp.node_id,
                    node_type=getattr(tnp, "node_type", "") or "",
                )
            )
        return proposals

    @staticmethod
    def _build_graph_proposals(
        ai_node_proposals: Sequence[object],
    ) -> list[Proposal]:
        """Convert graph-based ``AINodeProposal`` objects to proto ``Proposal``.

        Args:
            ai_node_proposals: ``AINodeProposal`` objects from the graph engine.

        Returns:
            List of Proposal protos with ``status="proposed"``.
        """
        from apme_engine.remediation.graph_engine import AINodeProposal  # noqa: PLC0415

        proposals: list[Proposal] = []
        for idx, item in enumerate(ai_node_proposals):
            anp: AINodeProposal = item  # type: ignore[assignment]
            rule_id = ",".join(anp.rule_ids) if anp.rule_ids else "ai-fix"

            before_text, after_text, diff_hunk = EngineAiProposalMixin._normalized_proposal_yaml_pair(
                anp.before_yaml,
                anp.after_yaml,
                fromfile=f"a/{anp.file_path}",
                tofile=f"b/{anp.file_path} (AI proposed)",
            )

            proposals.append(
                Proposal(
                    id=f"ai-{idx:04d}",
                    file=anp.file_path,
                    rule_id=rule_id,
                    line_start=anp.line_start,
                    line_end=anp.line_end,
                    before_text=before_text,
                    after_text=after_text,
                    diff_hunk=diff_hunk,
                    confidence=anp.confidence,
                    explanation=anp.explanation,
                    tier=2,
                    status="proposed",
                    source="ai",
                    path=anp.node_id,
                    node_type=getattr(anp, "node_type", "") or "",
                )
            )
        return proposals

    @staticmethod
    def _consolidate_gate2_proposals(
        ai_proposals: list[Proposal],
        tier1_proposals: list[Proposal],
    ) -> list[Proposal]:
        """Return one selectable Gate 2 proposal per graph node.

        AI and post-AI Tier 1 cleanup can target the same node. Approval applies
        to the whole node, so duplicate rows would let conflicting decisions
        override each other in ``_apply_graph_approvals``.

        On collision Tier-1 bytes (``after_text``/``diff_hunk``) win, and the
        rationale follows the bytes: the Tier-1 explanation leads and any AI
        rationale is kept only as clearly labeled context, so authorized bytes
        are never presented under another tier's rationale.

        Args:
            ai_proposals: Gate 2 AI proposals from ``_build_graph_proposals``.
            tier1_proposals: Gate 2 Tier 1 proposals (``g2-t1-*`` ids).

        Returns:
            Ordered proposals with at most one row per ``Proposal.path``.
        """
        by_node: dict[str, Proposal] = {}
        order: list[str] = []
        for proposal in ai_proposals:
            key = (proposal.path or "").strip() or proposal.id
            if key not in by_node:
                order.append(key)
            by_node[key] = proposal
        for tier1 in tier1_proposals:
            key = (tier1.path or "").strip() or tier1.id
            if key in by_node:
                existing = by_node[key]
                merged_rules = {r.strip() for r in existing.rule_id.split(",") if r.strip()}
                merged_rules.update(r.strip() for r in tier1.rule_id.split(",") if r.strip())
                if merged_rules:
                    existing.rule_id = ",".join(sorted(merged_rules))
                existing.after_text = tier1.after_text
                existing.diff_hunk = tier1.diff_hunk
                rationale: list[str] = []
                if tier1.explanation:
                    rationale.append(f"[tier-1/deterministic] {tier1.explanation}")
                if existing.explanation:
                    rationale.append(f"[tier-2/ai] {existing.explanation}")
                existing.explanation = "\n".join(rationale)
            else:
                if key not in by_node:
                    order.append(key)
                by_node[key] = tier1
        return [by_node[key] for key in order]

    async def _session_enter_ai_phase(
        self,
        session: SessionState,
        *,
        report_completion: bool = True,
    ) -> AsyncIterator[SessionEvent]:
        """Pause for AI escalation triage, or skip when no candidates remain.

        Emits ``AiTriageReady`` and returns when there are AI-candidate findings.
        Empty candidate set skips triage and AI (COMPLETE).

        Args:
            session: Session after Tier 1 apply (graph spliced).
            report_completion: Emit reporting after the result; approval callers
                defer reporting until their durable continuation releases its guard.

        Yields:
            SessionEvent: AiTriageReady, or SessionResult when nothing to escalate.
        """
        candidates = _collect_ai_triage_candidates(session)
        if not candidates:
            session.status = COMPLETE
            result_events = (
                self._session_build_result(session) if report_completion else self._session_serialize_result(session)
            )
            async for event in result_events:
                yield event
            return

        protos = [violation_dict_to_proto(v) for v in candidates]
        session.ai_triage_candidates = list(protos)
        session.awaiting_ai_triage = True
        session.ai_escalate_targets = None
        session.status = AWAITING_AI_TRIAGE
        session.touch()
        yield SessionEvent(
            ai_triage=AiTriageReady(
                candidates=protos,
                status=session.status,
                ttl_seconds=session.ttl_seconds,
            ),
        )

    async def _session_handle_ai_escalate(
        self,
        session: SessionState,
        targets: list[tuple[str, frozenset[str]]],
    ) -> AsyncIterator[SessionEvent]:
        """Leave AI escalation triage and run Gate 2 on the allow-list.

        Args:
            session: Session in ``awaiting_ai_triage``.
            targets: ``(path, rule_ids)`` allow-list; empty list skips AI.

        Yields:
            SessionEvent: Gate 2 ProposalsReady or SessionResult.
        """
        if not session.awaiting_ai_triage:
            logger.warning(
                "AiEscalate ignored — session %s not in AI triage",
                session.session_id,
            )
            return

        session.awaiting_ai_triage = False
        session.ai_escalate_targets = list(targets)
        session.touch()
        # Sticky-decline Skipped locations before Gate 2 so post-AI rescans
        # cannot reopen them and send them to Abbenay.
        _decline_skipped_ai_escalation(session)

        if not targets:
            if isinstance(session.content_graph, ContentGraph):
                _reconcile_after_approval(session, session.content_graph, set())
            session.status = COMPLETE  # User skipped all AI escalation
            async for event in self._session_build_result(session):
                yield event
            return

        async for event in self._session_run_ai_gate(session):
            yield event

    async def _session_run_ai_gate(
        self,
        session: SessionState,
    ) -> AsyncIterator[SessionEvent]:
        """Run Tier 2 AI on the post-Gate-1 graph and emit Gate 2 proposals.

        Args:
            session: Session after Tier 1 approval (graph already spliced).
                ``ai_escalate_targets`` filters which open findings Abbenay sees.

        Yields:
            SessionEvent: Progress, ProposalsReady (Gate 2), or SessionResult if no AI proposals.
        """
        from apme_engine.graph.content_graph import ContentGraph  # noqa: PLC0415
        from apme_engine.remediation.graph_engine import GraphRemediationEngine  # noqa: PLC0415

        graph = session.content_graph
        engine = session.graph_engine
        if not isinstance(engine, GraphRemediationEngine) or not isinstance(graph, ContentGraph):
            session.status = COMPLETE
            async for event in self._session_build_result(session):
                yield event
            return

        session.status = PROCESSING
        session.current_tier = 2
        # Snapshot Gate-1 (or format-only) bytes before AI mutates the graph.
        # Decline-all must restore these — splice-after-reject can be a no-op
        # when hashes match originals while working_files still hold leaked AI.
        session.pre_gate2_files = dict(session.working_files)
        _ai_msg = ProgressUpdate(
            message="Starting AI escalation (Tier 1 decisions already applied)",
            phase="graph-ai",
            level=2,
        )
        session.progress_logs.append(_ai_msg)
        yield SessionEvent(progress=_ai_msg)

        # Gate 2 pending proposals must contain only current AI proposals.
        # Preserve anything already pending as telemetry-visible rejections.
        for pid, proposal in list(session.proposals.items()):
            _record_rejected_proposal(session, pid, proposal)
            session.proposals.pop(pid, None)

        # Continue from current open violations only. skip_tier1 prevents
        # re-applying Gate 1 declines; sticky declined ledger rows are the
        # other half of that guarantee (ADR-062 Option C).
        # interactive=True keeps AI + post-AI Tier 1 unapproved until Gate 2
        # ApprovalRequest — never auto-approve deterministic cleanup on top of
        # pending AI YAML (that leaked into PRs when users accepted nothing).
        open_violations = [dict(v) for v in graph.query_violations(status="open")]
        open_violations = _filter_violations_by_escalate_targets(
            open_violations,
            session.ai_escalate_targets,
        )
        # Empty allow-list after triage means skip AI (COMPLETE). Unfiltered
        # empty open set still calls remediate (legacy / mock test path).
        if session.ai_escalate_targets is not None and not open_violations:
            _reconcile_after_approval(session, graph, set())
            session.status = COMPLETE
            async for event in self._session_build_result(session):
                yield event
            return

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()
        loop = asyncio.get_event_loop()

        def _gate2_progress(
            phase: str,
            message: str,
            fraction: float = 0.0,
            level: int = 2,
            *,
            ai_completed: int = 0,
            ai_total: int = 0,
        ) -> None:
            update = ProgressUpdate(
                message=message,
                phase=phase,
                progress=fraction,
                level=level,
                ai_completed=ai_completed,
                ai_total=ai_total,
            )
            EngineSessionStreamMixin._stamp_progress_update(update, session)
            loop.call_soon_threadsafe(progress_queue.put_nowait, update)

        engine._progress_cb = _gate2_progress  # noqa: SLF001

        async def _gate2_heartbeat() -> None:
            while True:
                await asyncio.sleep(15)
                progress_queue.put_nowait(
                    ProgressUpdate(message="Processing...", phase="heartbeat", level=1),
                )

        ai_concurrency = parse_ai_concurrency()
        try:
            self._begin_ai_operation_budget(
                session,
                violations=open_violations,
                registry=engine._registry,  # noqa: SLF001
                max_ai_attempts=engine._max_ai_attempts,  # noqa: SLF001
                concurrency=ai_concurrency,
            )
        except BudgetConfigError as exc:
            yield SessionEvent(error=SessionError(code="invalid_budget_config", message=str(exc)))
            return

        hb_task: asyncio.Task[None] = asyncio.create_task(_gate2_heartbeat())
        remediate_task = asyncio.create_task(
            engine.remediate(
                open_violations,
                interactive=True,
                skip_ai=False,
                skip_tier1=True,
            ),
        )

        try:
            async for event in self._drain_remediate_task(session, remediate_task, progress_queue):
                yield event
                if event.WhichOneof("event") == "error":
                    return

            if remediate_task.cancelled():
                return
            graph_report = remediate_task.result()
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task
            if not remediate_task.done():
                remediate_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await remediate_task

        remaining = self._finalize_ai_gate_report(session, graph, graph_report)

        proposed_proposals, declined_proposals, all_proposals = self._build_ai_gate_proposals(graph_report, remaining)

        if all_proposals:
            # Do NOT splice into working_files until Gate 2 approve/decline.
            for p in proposed_proposals:
                session.proposals[p.id] = p
            session.review_declined_proposals = {p.id: p for p in declined_proposals}
            session.ai_proposals = list(graph_report.ai_proposals) if graph_report.ai_proposals else []
            session.tier1_proposals = list(getattr(graph_report, "tier1_proposals", None) or [])
            session.status = AWAITING_APPROVAL
            yield SessionEvent(
                proposals=ProposalsReady(
                    approval_token=_current_approval_token(session),
                    proposals=all_proposals,
                    tier=2,
                    status=session.status,
                ),
            )
        else:
            # No AI proposals to review — drop any staged unapproved AI/det
            # progression, then sync working_files from approved snapshots only.
            async for event in self._finalize_ai_gate_without_proposals(session, graph):
                yield event

    def _finalize_ai_gate_report(
        self,
        session: SessionState,
        graph: ContentGraph,
        graph_report: GraphFixReport,
    ) -> list[ViolationDict]:
        """Assemble the Gate 2 FixReport, including findings skipped during triage.

        Args:
            session: Active session state.
            graph: Remediated content graph.
            graph_report: Graph remediation convergence result.

        Returns:
            Remaining (unfixed) violations after classification and enrichment.
        """
        from apme_engine.remediation.partition import (  # noqa: PLC0415
            add_classification_to_violations,
            count_by_remediation_class,
        )

        remaining = [dict(v) for v in graph_report.remaining_violations]
        remaining.extend(session.dep_health_violations)
        remaining.extend(dict(v) for v in session.file_violations)
        _extend_with_unattached(remaining, session)
        add_classification_to_violations(remaining)
        # Declines are sticky so they stay out of AI execution. They still
        # represent unresolved findings and require manual review.
        declined = graph.query_violations(status="declined")
        for violation in declined:
            violation["remediation_class"] = RemediationClass.MANUAL_REVIEW
        remaining.extend(declined)
        rem_counts = count_by_remediation_class(remaining)
        _enrich_violations_from_graph(remaining, graph, fixed=False)
        remaining_protos = [violation_dict_to_proto(v) for v in remaining]
        # Gate 2 interactive: ledger ``fixed`` is authoritative (do not add to
        # prev_fixed — that double-counts Gate 1 fixes already in the ledger).
        fixed = [dict(fv) for fv in graph.query_violations(status="fixed")]
        _enrich_violations_from_graph(fixed, graph, fixed=True)
        fixed_protos = [violation_dict_to_proto(v) for v in fixed]
        session.report = FixReport(
            passes=(session.report.passes if session.report else 0) + graph_report.passes,
            fixed=len(fixed_protos),
            remaining_ai=rem_counts.get("ai-candidate", 0),
            remaining_manual=rem_counts.get("manual-review", 0),
            oscillation_detected=bool(session.report and session.report.oscillation_detected)
            or graph_report.oscillation_detected,
            remaining_violations=remaining_protos,
            fixed_violations=fixed_protos,
        )
        session.remaining_ai = [v for v in remaining if v.get("remediation_class") == RemediationClass.AI_CANDIDATE]
        session.remaining_manual = [
            v for v in remaining if v.get("remediation_class") == RemediationClass.MANUAL_REVIEW
        ]
        return remaining

    def _build_ai_gate_proposals(
        self,
        graph_report: GraphFixReport,
        remaining: Sequence[Mapping[str, object]],
    ) -> tuple[list[Proposal], list[Proposal], list[Proposal]]:
        """Build Gate 2 AI/Tier-1 proposals plus declined AI-candidate stand-ins.

        Args:
            graph_report: Graph remediation convergence result.
            remaining: Violations still open after remediation.

        Returns:
            Proposed, declined, and combined proposal lists.
        """
        ai_built: list[Proposal] = []
        if graph_report.ai_proposals:
            ai_built = self._build_graph_proposals(graph_report.ai_proposals)
        gate2_t1_built: list[Proposal] = []
        tier1_proposals = getattr(graph_report, "tier1_proposals", None)
        if tier1_proposals:
            gate2_t1_raw = self._build_tier1_proposals(tier1_proposals)
            for offset, proposal in enumerate(gate2_t1_raw):
                proposal.id = f"g2-t1-{offset:04d}"
                proposal.tier = 2
            gate2_t1_built = gate2_t1_raw
        proposed_proposals = self._consolidate_gate2_proposals(ai_built, gate2_t1_built)
        proposed_rule_files: set[tuple[str, str]] = set()
        for p in proposed_proposals:
            for raw_rid in p.rule_id.split(","):
                clean_rid = raw_rid.strip()
                if clean_rid:
                    proposed_rule_files.add((clean_rid, p.file))
        declined_proposals = self._build_declined_proposals(
            remaining,
            proposed_rule_files,
            start_idx=len(proposed_proposals),
        )
        return proposed_proposals, declined_proposals, proposed_proposals + declined_proposals

    async def _finalize_ai_gate_without_proposals(
        self,
        session: SessionState,
        graph: ContentGraph,
    ) -> AsyncIterator[SessionEvent]:
        """Finish Gate 2 with no proposals, syncing working files from approved snapshots.

        Args:
            session: Active session state.
            graph: Remediated content graph.

        Yields:
            SessionEvent: Session events for the Gate 2 finish.
        """
        originals = session.graph_originals or {}
        from apme_engine.remediation.graph_engine import splice_modifications  # noqa: PLC0415

        try:
            rejected = _reject_unapproved_graph_progress(graph)
            patches = splice_modifications(graph, originals)
        except SpliceConflictError as exc:
            yield SessionEvent(error=SessionError(code="remediation_failed", message=str(exc)))
            return
        _format_spliced_patches(patches, originals, session.temp_dir)
        _write_patches_to_session(session, patches)
        if rejected:
            _reconcile_after_approval(session, graph, rejected)
        if patches:
            session.pending_file_reassessment = "complete"
            session.pending_file_patches = list(patches)
            await _finish_pending_file_reassessment(session)
        session.status = COMPLETE
        async for event in self._session_build_result(session):
            yield event

    @staticmethod
    def _build_declined_proposals(
        remaining_violations: Sequence[Mapping[str, object]],
        proposed_rule_files: set[tuple[str, str]],
        start_idx: int = 0,
    ) -> list[Proposal]:
        """Build declined proposals for AI-candidate violations the AI couldn't fix.

        These let the user see all AI-candidate violations in the review panel,
        not just the ones the AI successfully produced fixes for.

        Args:
            remaining_violations: Remaining violations after remediation.
            proposed_rule_files: Set of (rule_id, file) already covered by proposed proposals.
            start_idx: Starting index for declined proposal IDs.

        Returns:
            List of Proposal protos with ``status="declined"``.
        """
        from apme_engine.engine.models import RemediationClass  # noqa: PLC0415

        declined: list[Proposal] = []
        idx = start_idx
        for v in remaining_violations:
            rc = v.get("remediation_class")
            rc_val = rc.value if hasattr(rc, "value") else str(rc) if rc else ""
            if rc_val != RemediationClass.AI_CANDIDATE.value:
                continue
            rule_id = str(v.get("rule_id", ""))
            file_path = str(v.get("file", ""))
            if (rule_id, file_path) in proposed_rule_files:
                continue
            raw_line = v.get("line")
            line_start = 0
            if raw_line is not None:
                try:
                    if isinstance(raw_line, (list, tuple)):
                        line_start = int(str(raw_line[0])) if raw_line else 0
                    else:
                        line_start = int(str(raw_line))
                except (TypeError, ValueError, IndexError):
                    line_start = 0
            declined.append(
                Proposal(
                    id=f"ai-declined-{idx:04d}",
                    file=file_path,
                    rule_id=rule_id,
                    line_start=line_start,
                    tier=2,
                    status="declined",
                    suggestion=str(v.get("message", "")),
                    explanation="AI could not generate a fix for this violation.",
                    source="ai",
                    path=str(v.get("path", "") or ""),
                    node_type=str(v.get("node_type", "") or ""),
                )
            )
            idx += 1
        return declined
