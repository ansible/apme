"""Approval and reconnect recovery for the Engine FixSession stream."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol, cast

from google.protobuf.message import Message

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    AWAITING_AI_TRIAGE,
    AWAITING_APPROVAL,
    COMPLETE,
    PROCESSING,
    AiTriageReady,
    ApprovalAck,
    FindingsReady,
    FixReport,
    Proposal,
    ProposalsReady,
    SessionError,
    SessionEvent,
    SessionResult,
    Tier1Summary,
)
from apme_engine.daemon.session import SessionState
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.engine.finder import TaskfileSourceContext
from apme_engine.engine.models import RemediationClass, ViolationDict
from apme_engine.graph.content_graph import ContentGraph
from apme_engine.remediation.graph_engine import FilePatch as SplicedFilePatch
from apme_engine.remediation.graph_engine import SpliceConflictError
from apme_engine.remediation.partition import add_classification_to_violations, count_by_remediation_class

logger = logging.getLogger("apme.engine")


class _ApprovalEngine(Protocol):
    """Engine continuations invoked by the approval and replay workflow."""

    def _session_enter_ai_phase(
        self, session: SessionState, *, report_completion: bool = True
    ) -> AsyncIterator[SessionEvent]: ...

    def _session_build_result(self, session: SessionState) -> AsyncIterator[SessionEvent]: ...

    def _session_serialize_result(self, session: SessionState) -> AsyncIterator[SessionEvent]: ...

    async def _session_report_result(self, session: SessionState, result: SessionResult) -> None: ...


@dataclass
class _ApprovalEvaluation:
    """Result of validating an approval request against the active gate.

    Attributes:
        offered: Whether the gate has anything to offer right now.
        current_token: Token the client must echo back, if any.
        replay: Whether the request replays an already-decided set.
        error_code: Stable error code (empty when accepted).
    """

    offered: bool
    current_token: str
    replay: bool
    error_code: str


class SessionApproval:
    """Coordinate approval, mutation, and recovery for a FixSession."""

    def __init__(
        self,
        engine: _ApprovalEngine,
        finish_reassessment: Callable[[SessionState], Awaitable[None]],
    ) -> None:
        """Bind the workflow to a servicer and its file reassessment step.

        Args:
            engine: Servicer continuations for AI, results, and reporting.
            finish_reassessment: Finish any pending file assessment.
        """
        self._engine = engine
        self._finish_reassessment = finish_reassessment

    def _evaluate_approval(
        self,
        session: SessionState,
        approved_ids: set[str],
        approval_token: str | None,
    ) -> _ApprovalEvaluation:
        """Validate an approval request against the active proposal gate.

        Args:
            session: Active session state.
            approved_ids: Proposal IDs the client approved.
            approval_token: Token from the previous gate offer, if any.

        Returns:
            The evaluated gate state (offer, token, replay, error).
        """
        offered = bool(session.proposals or session.review_declined_proposals)
        current_token = _current_approval_token(session) if offered else ""
        decided_ids = session.approved_ids | set(session.rejected_proposals)
        offered_ids = set(session.proposals) | set(session.review_declined_proposals)
        replay = bool(approved_ids and approved_ids <= decided_ids)
        error_code = ""
        if approval_token:
            if approval_token in session.approval_decisions:
                replay = session.approval_decisions[approval_token] == frozenset(approved_ids)
                if not replay:
                    error_code = "approval_already_decided"
            elif approval_token != current_token:
                error_code = "stale_approval_gate"
            else:
                # Proposal IDs can be reused by a later gate; its token owns
                # the decision even if those IDs occur in earlier telemetry.
                replay = False
        elif approval_token == "" and offered:
            if not approved_ids and session.approval_decisions:
                # An unscoped decline-all cannot distinguish a delayed retry
                # from a fresh decision after the first completed gate.
                error_code = "approval_token_required"
            elif approved_ids and not replay and not approved_ids <= offered_ids:
                error_code = "stale_approval_gate"
        if not error_code and not replay and offered and not approved_ids <= offered_ids:
            error_code = "invalid_approval_ids"
        return _ApprovalEvaluation(
            offered=offered,
            current_token=current_token,
            replay=replay,
            error_code=error_code,
        )

    async def handle(
        self,
        session: SessionState,
        approved_ids: set[str],
        *,
        approval_token: str | None = None,
    ) -> AsyncIterator[SessionEvent]:
        """Preview in an executor and commit once on the event-loop thread.

        Args:
            session: Active session.
            approved_ids: Proposal identifiers the client accepted.
            approval_token: Echoed gate identity. None is reserved for trusted
                internal transitions; an empty string identifies legacy clients.

        Yields:
            SessionEvent: Approval results or a session-scoped error.

        Raises:
            asyncio.CancelledError: When the approving stream disconnects.
        """
        if session.approval_in_flight:
            yield SessionEvent(
                error=SessionError(
                    recoverable=True, code="approval_in_progress", message="An approval is already in progress"
                )
            )
            return
        evaluation = self._evaluate_approval(session, approved_ids, approval_token)
        offered = evaluation.offered
        replay = evaluation.replay
        current_token = evaluation.current_token
        error_code = evaluation.error_code
        if error_code:
            yield SessionEvent(
                error=SessionError(
                    code=error_code,
                    recoverable=True,
                    message="This approval does not match this proposal gate. Refresh proposals and retry.",
                )
            )
            return
        if replay or (not offered and (session.awaiting_ai_triage or session.status == COMPLETE)):
            yield SessionEvent(
                approval_ack=ApprovalAck(applied_count=0, status=session.status, ttl_seconds=session.ttl_seconds)
            )
            async for event in self.replay(session):
                yield event
            return
        if approval_token is not None and not offered:
            yield SessionEvent(
                error=SessionError(recoverable=True, code="stale_approval_gate", message="No approval gate is active")
            )
            return
        decision_token = current_token or _current_approval_token(session)
        session.approval_in_flight = True
        session.approval_finished.clear()
        release_on_exit = True
        try:
            preview = None
            graph = session.content_graph
            if (
                isinstance(graph, ContentGraph)
                and session.graph_originals is not None
                and any(pid.startswith(("ai-", "t1-", "g2-t1-")) for pid in session.proposals)
            ):
                future = asyncio.get_event_loop().run_in_executor(
                    None, partial(_preview_graph_approvals, session, graph, session.graph_originals, set(approved_ids))
                )
                try:
                    preview = await asyncio.shield(future)
                except asyncio.CancelledError:
                    # The pure worker cannot be stopped. Keep its read guard
                    # until completion; a resumed stream can retry afterward.
                    release_on_exit = False

                    def release(done: asyncio.Future[_GraphApprovalPreview]) -> None:
                        if not done.cancelled():
                            done.exception()
                        session.approval_in_flight = False
                        session.approval_finished.set()

                    future.add_done_callback(release)
                    raise

            ready: asyncio.Future[list[SessionEvent]] = asyncio.get_running_loop().create_future()

            def consume_ready(done: asyncio.Future[list[SessionEvent]]) -> None:
                if not done.cancelled():
                    done.exception()

            ready.add_done_callback(consume_ready)

            async def finish() -> None:
                try:
                    events = [event async for event in self.finish(session, approved_ids, preview)]
                    session.approval_decisions[decision_token] = frozenset(approved_ids)
                    if session.approval_token == decision_token:
                        session.approval_token = ""
                        session.approval_offer_snapshot = ()
                except BaseException as exc:
                    ready.set_exception(exc)
                    raise
                finally:
                    session.approval_in_flight = False
                    session.approval_finished.set()
                ready.set_result(events)
                for event in events:
                    if event.HasField("result"):
                        await self._engine._session_report_result(session, event.result)

            continuation = asyncio.create_task(finish())
            session.approval_tasks.add(continuation)

            def completed(done: asyncio.Task[None]) -> None:
                session.approval_tasks.discard(done)
                if not done.cancelled():
                    done.exception()

            continuation.add_done_callback(completed)
            # The owned task now releases the mutation guard, even if this
            # stream disconnects. Reporting follows readiness independently.
            release_on_exit = False
            events = await asyncio.shield(ready)
            for event in events:
                yield event
        except (SpliceConflictError, OSError) as exc:
            yield SessionEvent(error=SessionError(recoverable=True, code="remediation_failed", message=str(exc)))
        finally:
            if release_on_exit:
                session.approval_in_flight = False
                session.approval_finished.set()

    async def finish(
        self,
        session: SessionState,
        approved_ids: set[str],
        preview: _GraphApprovalPreview | None,
    ) -> AsyncIterator[SessionEvent]:
        """Apply approvals and either complete or advance to Gate 2 (AI).

        Args:
            session: Active session.
            approved_ids: Proposal IDs the user accepted.
            preview: Pure graph approval preview, or None for legacy text proposals.

        Yields:
            SessionEvent: ApprovalAck, optional Gate 2 ProposalsReady, and SessionResult.
        """
        was_tier1_gate = session.awaiting_tier1_gate
        run_ai_gate = was_tier1_gate and bool(session.fix_options and session.fix_options.enable_ai)
        # Persist the prepared source transaction before consuming proposals or
        # changing the live graph. A partial write can retry the entire batch.
        if preview is not None:
            _validate_graph_approval_preview(session, session.content_graph, approved_ids, preview)
            if session.temp_dir is not None and preview.files:
                await asyncio.get_event_loop().run_in_executor(
                    None, _write_files_to_temp_dir, session.temp_dir, preview.files
                )
        applied, temp_patches = self.apply(session, approved_ids, finalize=False, preview=preview)
        session.status = PROCESSING  # Until applied bytes have been assessed
        if applied or temp_patches:
            session.pending_file_reassessment = "ai" if run_ai_gate else "complete"
            # The preview transaction has already persisted these files.
            session.pending_file_patches = [] if preview is not None else list(temp_patches or [])
            await self._finish_reassessment(session)
        if not run_ai_gate:
            session.status = COMPLETE  # Only after file assessment succeeds
        if was_tier1_gate:
            files_touched = len(preview.files) if preview is not None else len(temp_patches or [])
            report_fixed = session.report.fixed if session.report else applied
            _apply_msg = ProgressUpdate(
                message=(
                    f"Applied {applied} approved Tier 1 proposal(s) "
                    f"({report_fixed} violation(s) fixed, {files_touched} file(s) written); "
                    "declined proposals reverted"
                ),
                phase="graph-tier1",
                level=2,
            )
            session.progress_logs.append(_apply_msg)
            yield SessionEvent(progress=_apply_msg)
        yield SessionEvent(
            approval_ack=ApprovalAck(
                applied_count=applied,
                status=session.status,
                ttl_seconds=session.ttl_seconds,
            ),
        )

        if run_ai_gate:
            async for event in self._engine._session_enter_ai_phase(session, report_completion=False):
                yield event
            return

        if session.status == COMPLETE:
            async for event in self._engine._session_serialize_result(session):
                yield event

    @staticmethod
    def apply(
        session: SessionState,
        approved_ids: set[str],
        *,
        finalize: bool = True,
        preview: _GraphApprovalPreview | None = None,
    ) -> tuple[int, list[SplicedFilePatch] | None]:
        """Apply approved proposals to session working state.

        For graph-based proposals (``id`` starts with ``"ai-"`` or ``"t1-"``),
        the ContentGraph already holds the pending changes.  Approved nodes
        are promoted; rejected nodes are reverted.  Post-approval,
        ``splice_modifications`` re-generates working files.

        For legacy file-based proposals, text-based find/replace is used.

        Args:
            session: Active session whose working files will be mutated.
            approved_ids: Set of proposal IDs the user accepted.
            finalize: When true, mark session COMPLETE. When false (Gate 1
                with AI still pending), leave status for the AI gate.
            preview: Optional pure graph approval preview prepared off the event loop.

        Returns:
            Applied proposal count and prepared text patches. The approval
            preview separately carries complete file bytes for persistence.
        """
        if not approved_ids and not session.proposals:
            session.review_declined_proposals.clear()
            if finalize:
                session.status = COMPLETE
            session.awaiting_tier1_gate = False
            return 0, None

        graph = session.content_graph
        originals = session.graph_originals

        has_graph_proposals = graph is not None and any(
            pid.startswith(("ai-", "t1-", "g2-t1-")) for pid in session.proposals
        )

        temp_patches: list[SplicedFilePatch] | None = None
        if has_graph_proposals and graph is not None and originals is not None:
            applied, rejected_nodes, approved_nodes, temp_patches = _apply_graph_approvals(
                session,
                graph,
                originals,
                approved_ids,
                preview=preview,
            )
            _reconcile_after_approval(
                session,
                graph,
                rejected_nodes,
                approved_node_ids=approved_nodes,
            )
        else:
            applied = _apply_text_approvals(session, approved_ids)

        session.awaiting_tier1_gate = False
        session.review_declined_proposals.clear()
        if finalize:
            session.status = COMPLETE  # User has finished reviewing
        else:
            session.status = PROCESSING  # Gate 2 AI next
        logger.info(
            "Approval result: %d/%d proposals applied (session=%s finalize=%s)",
            applied,
            len(approved_ids),
            session.session_id,
            finalize,
        )
        return applied, temp_patches

    async def replay(
        self,
        session: SessionState,
    ) -> AsyncIterator[SessionEvent]:
        """Re-send current session state on resume.

        Args:
            session: Session to replay state for.

        Yields:
            SessionEvent: Events reflecting the session's current state.
        """
        if session.approval_in_flight and (session.status != AWAITING_APPROVAL or session.approval_tasks):
            await session.approval_finished.wait()
        recovered: list[SessionEvent] | None = None
        async with session.file_reassessment_lock:
            if session.pending_file_reassessment:
                continuation = session.pending_file_reassessment
                await self._finish_reassessment(session)
                if continuation == "ai":
                    recovered = [event async for event in self._engine._session_enter_ai_phase(session)]
                else:
                    session.status = COMPLETE  # After a successful retry
                    recovered = [event async for event in self._engine._session_build_result(session)]
        if recovered is not None:
            for event in recovered:
                yield event
            return
        if session.tier1_patches or session.format_diffs:
            yield SessionEvent(
                tier1_complete=Tier1Summary(
                    applied_patches=session.tier1_patches,
                    format_diffs=session.format_diffs,
                    idempotency_ok=session.idempotency_ok,
                    report=session.report or FixReport(),
                ),
            )
        if session.awaiting_assess and session.assess_findings:
            from apme.v1.common_pb2 import Violation as ViolationProto  # noqa: PLC0415

            findings = [v for v in session.assess_findings if isinstance(v, ViolationProto)]
            yield SessionEvent(
                findings=FindingsReady(
                    violations=findings,
                    status=AWAITING_APPROVAL,
                    ttl_seconds=session.ttl_seconds,
                ),
            )
        elif session.awaiting_ai_triage and session.ai_triage_candidates:
            from apme.v1.common_pb2 import Violation as ViolationProto  # noqa: PLC0415

            cands = [v for v in session.ai_triage_candidates if isinstance(v, ViolationProto)]
            yield SessionEvent(
                ai_triage=AiTriageReady(
                    candidates=cands,
                    status=AWAITING_AI_TRIAGE,
                    ttl_seconds=session.ttl_seconds,
                ),
            )
        elif (
            (session.proposals or session.review_declined_proposals)
            and session.status == AWAITING_APPROVAL
            and not session.awaiting_assess
            and not session.awaiting_ai_triage
        ):
            review_proposals = list(session.proposals.values()) + list(session.review_declined_proposals.values())
            yield SessionEvent(
                proposals=ProposalsReady(
                    approval_token=_current_approval_token(session),
                    proposals=review_proposals,
                    tier=session.current_tier,
                    status=AWAITING_APPROVAL,
                ),
            )
        if session.status == COMPLETE:
            async for event in self._engine._session_serialize_result(session):
                yield event


def _enrich_violations_from_graph(
    violations: list[ViolationDict],
    graph: ContentGraph,
    *,
    fixed: bool,
) -> None:
    """Attach node YAML and type from the graph to each violation.

    Graph-backed violations get ``node_type`` from ``ContentNode.node_type``.
    When progression exists, also set ``original_yaml`` and ``node_line_start``.

    Fixed violations additionally get ``fixed_yaml`` (final approved state)
    and ``co_fixes`` (other rule IDs that also modified this node).

    Args:
        violations: Violation dicts to enrich (mutated in place).
        graph: ContentGraph after convergence.
        fixed: When ``True``, also populate ``fixed_yaml`` and ``co_fixes``.
    """
    from apme_engine.remediation.proposal_yaml import normalize_proposal_yaml  # noqa: PLC0415

    for v in violations:
        node_id = str(v.get("path", ""))
        if not node_id:
            continue
        node = graph.get_node(node_id)
        if node is None:
            continue

        v["node_type"] = node.node_type.value
        if not node.progression:
            continue

        # Entry-scoped findings (for example one L038 play-level role
        # reference) carry their own excerpt and source line. Keep both
        # instead of replacing them with the containing node's snapshot,
        # so a suppression of one entry cannot match its siblings.
        if not v.get("original_yaml"):
            v["original_yaml"] = normalize_proposal_yaml(node.progression[0].yaml_lines)
            v["node_line_start"] = node.line_start

        if not fixed:
            continue

        approved = next(
            (s for s in reversed(node.progression) if s.approved),
            node.progression[-1],
        )
        v["fixed_yaml"] = normalize_proposal_yaml(approved.yaml_lines)

        this_rule = str(v.get("rule_id", ""))
        co_fixes = sorted(
            rec.key[1] for rec in node.violation_ledger.values() if rec.status == "fixed" and rec.key[1] != this_rule
        )
        if co_fixes:
            v["co_fixes"] = co_fixes  # type: ignore[assignment]


def _unattached_key(violation: ViolationDict) -> tuple[str, str, object, str, str, str]:
    """Identify one run-level finding for merge decisions.

    Args:
        violation: Finding the graph ledger cannot hold.

    Returns:
        Comparable identity for the finding's reported content and source.
        ``path`` is part of the identity: off-graph findings (for example
        Gitleaks hits) locate themselves by path with an empty ``file``, so
        two findings can agree on every other field and still be distinct.
    """
    line = violation.get("line")
    return (
        str(violation.get("rule_id", "")),
        str(violation.get("file", "")),
        tuple(line) if isinstance(line, list) else line,
        str(violation.get("message", "")),
        str(violation.get("source", "")),
        str(violation.get("path", "")),
    )


def _extend_with_unattached(remaining: list[ViolationDict], session: SessionState) -> None:
    """Add retained run-level findings that no other source reproduces.

    Includes initial unattached findings and rescan infrastructure failures
    retained on the session across approval gates.

    Args:
        remaining: Report findings assembled from the ledger and file state.
        session: Session retaining run-level findings.
    """
    present = {_unattached_key(item) for item in remaining}
    for retained in (session.unattached_violations, session.infrastructure_violations):
        for item in retained:
            key = _unattached_key(item)
            if key in present:
                continue
            present.add(key)
            remaining.append(dict(item))


def _working_files_key(temp_dir: Path | None, path: str) -> str:
    """Normalize a patch path to a relative ``working_files`` key.

    Absolute paths under ``temp_dir`` are rewritten as relative keys so
    splice updates do not create duplicate absolute/relative entries.

    Args:
        temp_dir: Session temp directory root, or ``None``.
        path: Patch path from splice (relative or absolute).

    Returns:
        Relative path string when under ``temp_dir``; otherwise ``path``.
    """
    patch_path = Path(path)
    if temp_dir is None:
        return path
    try:
        return str(patch_path.relative_to(temp_dir))
    except ValueError:
        try:
            return str(patch_path.resolve().relative_to(temp_dir.resolve()))
        except ValueError:
            return path


def _write_patches_to_temp_dir(temp_dir: Path, patches: Sequence[SplicedFilePatch]) -> None:
    """Write spliced patch contents into ``temp_dir`` (blocking I/O).

    Path rules: relative paths that contain ``..`` segments are always
    rejected. Absolute paths are allowed only when the resolved target
    stays under ``temp_dir``. Write failures raise (no silent ``OSError``
    suppress) so later AI-gate / validator rescans cannot read stale temp
    content.

    Args:
        temp_dir: Session temp directory root.
        patches: Splice results with ``path`` and ``patched`` attributes.
    """
    _write_files_to_temp_dir(temp_dir, {patch.path: patch.patched.encode("utf-8") for patch in patches})


def _write_files_to_temp_dir(temp_dir: Path, files: Mapping[str, bytes]) -> None:
    """Persist an approval file batch without decoding unchanged source bytes.

    Args:
        temp_dir: Session temp directory root.
        files: Complete target bytes indexed by source path.

    Raises:
        ValueError: If a source path escapes the root or contains relative "..".
        OSError: If a write fails.
    """
    root = temp_dir.resolve()
    for source_path, content in files.items():
        rel = Path(source_path)
        if rel.is_absolute():
            path = rel.resolve()
        else:
            if ".." in rel.parts:
                raise ValueError(f"Unsafe patch path rejected: {source_path!r}")
            path = (root / rel).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Patch path escapes temp root: {source_path!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            path.write_bytes(content)
        except OSError:
            logger.exception(
                "Failed to write patch to temp_dir path=%s temp_dir=%s",
                path,
                root,
            )
            raise


def _reject_unapproved_graph_progress(graph: object) -> set[str]:
    """Reject every node with unapproved AI or deterministic progression.

    Args:
        graph: ContentGraph (or ignored if wrong type).

    Returns:
        Node IDs that were rejected.

    Raises:
        SpliceConflictError: When a node's baseline state cannot be restored.
    """
    from apme_engine.graph.content_graph import ContentGraph  # noqa: PLC0415

    if not isinstance(graph, ContentGraph):
        return set()
    rejected: set[str] = set()
    for node in graph.nodes():
        has_unapproved = any(
            (not entry.approved) and entry.source in ("ai", "deterministic") for entry in node.progression
        )
        if has_unapproved:
            if not graph.reject_node(node.node_id):
                raise SpliceConflictError(
                    f"Failed to restore node {node.node_id!r} while rejecting unapproved progress"
                )
            rejected.add(node.node_id)
    return rejected


class _SourceFormatter(Protocol):
    """Formatter contract shared by post-splice gates."""

    def __call__(
        self, text: str, filename: str = "<stdin>", *, source_context: TaskfileSourceContext | None = None
    ) -> object:
        """Format source with its declared provenance.

        Args:
            text: Source content to format.
            filename: Source path used for diagnostics and classification.
            source_context: Context established by the owning source inventory.

        Returns:
            Formatting result.
        """
        ...


def _format_spliced_patches(
    patches: Sequence[SplicedFilePatch],
    originals: Mapping[str, str],
    temp_dir: Path | None = None,
    *,
    formatter: _SourceFormatter | None = None,
) -> None:
    """Format every gate's patches using the same file inventory and source context.

    Args:
        patches: Assembled patches to format in place.
        originals: Original file inventory, including standalone role markers.
        temp_dir: Project root for session-relative paths.
        formatter: Optional formatter supplied by the initial remediation caller.
    """
    from apme_engine.engine.finder import role_roots_from_paths, taskfile_source_context
    from apme_engine.formatter import format_content

    format_fn = formatter or format_content

    def source_path(value: str) -> str:
        path = Path(value)
        return str(temp_dir / path) if temp_dir is not None and not path.is_absolute() else value

    roots = role_roots_from_paths([source_path(path) for path in originals])
    for patch in patches:
        context = taskfile_source_context(source_path(patch.path), str(temp_dir) if temp_dir else "", roots)
        result = format_fn(patch.patched, filename=patch.path, source_context=context)
        if getattr(result, "changed", False):
            patch.patched = getattr(result, "formatted", patch.patched)


def _write_patches_to_session(
    session: SessionState,
    patches: list[SplicedFilePatch],
) -> None:
    """Update ``working_files`` from spliced patches (in-memory only).

    Disk sync is the caller's job via ``run_in_executor(_write_patches_to_temp_dir)``
    so the grpc.aio event loop is never blocked (ADR-007).

    Args:
        session: Active session.
        patches: Spliced file patches to materialize.
    """
    for patch in patches:
        rel_path = _working_files_key(session.temp_dir, patch.path)
        session.working_files[rel_path] = patch.patched.encode("utf-8")


@dataclass(frozen=True)
class _GraphApprovalPreview:
    """Prepared source patches without mutations to the live approval state.

    Attributes:
        graph: Live graph whose decisions were previewed.
        proposal_snapshot: Proposal bytes captured before preview.
        approved_ids: Approval choices used for the preview.
        decisions: Resolved proposal and node identifiers.
        patches: Successfully assembled and formatted text source patches.
        files: Complete target bytes for affected files, including restorations.
    """

    graph: ContentGraph
    proposal_snapshot: tuple[tuple[str, bytes], ...]
    approved_ids: frozenset[str]
    decisions: tuple[tuple[str, str], ...]
    patches: list[SplicedFilePatch]
    files: dict[str, bytes]


def _proposal_snapshot(session: SessionState) -> tuple[tuple[str, bytes], ...]:
    """Capture the pending proposal set for approval conflict detection.

    Args:
        session: Session owning the pending proposals.

    Returns:
        Sorted proposal identifiers and serialized values.
    """
    return tuple(
        sorted(
            (pid, cast(Message, proposal).SerializeToString(deterministic=True))
            for pid, proposal in session.proposals.items()
        )
    )


def _current_approval_token(session: SessionState) -> str:
    """Bind an opaque, replay-stable token to the current proposal snapshot.

    Args:
        session: Session owning the currently offered proposals.

    Returns:
        Token to echo with approvals, including empty decline-all decisions.
    """
    snapshot = tuple(
        sorted(
            _proposal_snapshot(session)
            + tuple(
                (pid, cast(Message, row).SerializeToString(deterministic=True))
                for pid, row in session.review_declined_proposals.items()
            )
        )
    )
    if not session.approval_token or session.approval_offer_snapshot != snapshot:
        session.approval_token = uuid.uuid4().hex
        session.approval_offer_snapshot = snapshot
    return session.approval_token


def _apply_node_approval_decisions(
    graph: ContentGraph, decisions: tuple[tuple[str, str], ...], approved_ids: frozenset[str]
) -> tuple[set[str], set[str]]:
    """Apply decisions to an exclusively owned graph or during an atomic commit.

    Args:
        graph: Graph to update.
        decisions: Resolved proposal and node identifiers.
        approved_ids: Accepted proposal identifiers.

    Returns:
        Rejected and approved node identifiers.

    Raises:
        SpliceConflictError: When rejecting a node cannot restore its baseline.
    """
    rejected: set[str] = set()
    approved: set[str] = set()
    decision_by_node: dict[str, bool] = {}
    for pid, node_id in decisions:
        accepted = pid in approved_ids
        decision_by_node[node_id] = decision_by_node.get(node_id, True) and accepted

    rejected, approved = graph.apply_approval_decisions(decision_by_node)

    for pid, node_id in decisions:
        if node_id in approved or node_id in rejected or decision_by_node.get(node_id):
            continue
        node = graph.get_node(node_id)
        if node is not None and any(not entry.approved for entry in node.progression):
            raise SpliceConflictError(f"Failed to restore node {node_id!r} while rejecting proposal {pid!r}")

    for node in graph.nodes():
        if node.node_id in approved or node.node_id in rejected:
            continue
        if any(not entry.approved and entry.source in ("ai", "deterministic") for entry in node.progression):
            if not graph.reject_node(node.node_id):
                raise SpliceConflictError(
                    f"Failed to restore node {node.node_id!r} while rejecting unapproved progress"
                )
            rejected.add(node.node_id)
    return rejected, approved


def _preview_graph_approvals(
    session: SessionState, graph: ContentGraph, originals: dict[str, str], approved_ids: set[str]
) -> _GraphApprovalPreview:
    """Prepare an approval transaction without changing live graph/session data.

    Args:
        session: Read-only session view while its approval guard is held.
        graph: Read-only live graph to copy.
        originals: Original source file contents.
        approved_ids: Accepted proposal identifiers.

    Returns:
        Preview to commit on the event-loop thread after validation.
    """
    from apme_engine.remediation.graph_engine import AINodeProposal, Tier1NodeProposal, splice_modifications

    snapshot = _proposal_snapshot(session)
    proposal_node_map: dict[str, str] = {}
    ai_proposals = [p for p in session.ai_proposals if isinstance(p, AINodeProposal)]
    tier1_proposals = [p for p in session.tier1_proposals if isinstance(p, Tier1NodeProposal)]
    for index, proposal in enumerate(ai_proposals):
        proposal_node_map[f"ai-{index:04d}"] = proposal.node_id
    for index, tier1_proposal in enumerate(tier1_proposals):
        proposal_node_map[f"t1-{index:04d}"] = tier1_proposal.node_id
        proposal_node_map[f"g2-t1-{index:04d}"] = tier1_proposal.node_id
    decisions = tuple(
        (pid, node_id)
        for pid, row in session.proposals.items()
        if (node_id := (row.path or "").strip() or proposal_node_map.get(pid))
    )
    choices = frozenset(approved_ids)
    candidate = deepcopy(graph)
    _apply_node_approval_decisions(candidate, decisions, choices)
    patches = splice_modifications(candidate, originals)
    _format_spliced_patches(patches, originals, session.temp_dir)
    # A retry may change its choices after a partial disk write. Include the
    # baseline for every affected file, even when rejecting its edits produces
    # no splice delta, so the next batch overwrites all prior attempted bytes.
    decided_nodes = {node_id for _pid, node_id in decisions}
    affected_paths = {
        node.file_path
        for node in graph.nodes()
        if node.node_id in decided_nodes
        or any(not entry.approved and entry.source in ("ai", "deterministic") for entry in node.progression)
    }
    restoration = {path: text.encode("utf-8") for path, text in originals.items() if path in affected_paths}
    restoration.update(session.pre_gate2_files)
    files = {_working_files_key(session.temp_dir, path): content for path, content in restoration.items()}
    for patch in patches:
        files[_working_files_key(session.temp_dir, patch.path)] = patch.patched.encode("utf-8")
    return _GraphApprovalPreview(graph, snapshot, choices, decisions, patches, files)


def _validate_graph_approval_preview(
    session: SessionState, graph: object, approved_ids: set[str], prepared: _GraphApprovalPreview
) -> None:
    """Reject stale approval input before disk persistence or live commit.

    Args:
        session: Session owning the pending proposals.
        graph: Current live graph.
        approved_ids: Approval choices to validate.
        prepared: Preview captured while the session guard was held.

    Raises:
        SpliceConflictError: When the graph, proposals, or choices changed.
    """
    if (
        prepared.graph is not graph
        or prepared.proposal_snapshot != _proposal_snapshot(session)
        or prepared.approved_ids != frozenset(approved_ids)
    ):
        raise SpliceConflictError("Approval proposals changed while preparing patches; retry the approval")


def _apply_graph_approvals(
    session: SessionState,
    graph: object,
    originals: dict[str, str],
    approved_ids: set[str],
    *,
    preview: _GraphApprovalPreview | None = None,
) -> tuple[int, set[str], set[str], list[SplicedFilePatch]]:
    """Commit graph approvals only after their source patches were prepared.

    Args:
        session: Session to update on the owning event-loop thread.
        graph: Live graph containing pending proposals.
        originals: Original source file contents.
        approved_ids: Accepted proposal identifiers.
        preview: Optional pure preview already prepared in an executor.

    Returns:
        Applied count, rejected/approved node identifiers, and text patches.
        Complete file bytes are carried separately in the preview.

    Raises:
        SpliceConflictError: When the pending proposal set changed before commit.
    """
    if not isinstance(graph, ContentGraph):
        if preview is not None:
            raise SpliceConflictError("Approval graph changed while preparing patches; retry the approval")
        return (_apply_text_approvals(session, approved_ids), set(), set(), [])
    prepared = preview or _preview_graph_approvals(session, graph, originals, approved_ids)
    _validate_graph_approval_preview(session, graph, approved_ids, prepared)
    rejected, approved = _apply_node_approval_decisions(graph, prepared.decisions, prepared.approved_ids)
    applied = 0
    for pid, node_id in prepared.decisions:
        proposal = session.proposals.pop(pid)
        if node_id in approved:
            session.approved_proposals.append(
                {
                    "proposal_id": pid,
                    "rule_id": proposal.rule_id,
                    "file": proposal.file,
                    "tier": proposal.tier,
                    "confidence": proposal.confidence,
                    "source": proposal.source,
                }
            )
            session.approved_ids.add(pid)
            applied += 1
        else:
            _record_rejected_proposal(session, pid, proposal)
    if session.pre_gate2_files:
        session.working_files = dict(session.pre_gate2_files)
    session.working_files.update(prepared.files)
    return applied, rejected, approved, prepared.patches


def _reconcile_after_approval(
    session: SessionState,
    graph: object,
    rejected_node_ids: set[str],
    approved_node_ids: set[str] | None = None,
) -> None:
    """Reconcile session accounting after AI proposals are approved/rejected.

    Promotes ``proposed`` violations on approved nodes to ``fixed``,
    transitions ``proposed`` violations on rejected nodes to ``declined``,
    then queries the graph ledger for authoritative counts.

    Args:
        session: Active session to reconcile.
        graph: ContentGraph after approve/reject mutations.
        rejected_node_ids: Node IDs whose AI proposals were rejected.
        approved_node_ids: Node IDs whose AI proposals were accepted.
            When omitted, only rejected nodes are updated (safe default).
    """
    from apme_engine.graph.content_graph import ContentGraph  # noqa: PLC0415

    if not isinstance(graph, ContentGraph):
        return

    approved = approved_node_ids or set()
    # Promote only explicitly approved nodes; decline rejected + leftover proposed.
    for node in graph.nodes():
        nid = node.node_id
        if nid in approved:
            graph.approve_proposed(nid)
        else:
            graph.decline_proposed(nid)

    # Remaining = open + declined + ai_abstained (all unresolved violations).
    # Post-approval, AI has already had its chance — graph-derived violations
    # are manual review regardless of what classify_violation would say.
    open_violations = graph.query_violations(status="open")
    declined_violations = graph.query_violations(status="declined")
    ai_abstained_violations = graph.query_violations(status="ai_abstained")
    remaining = [dict(v) for v in open_violations + declined_violations + ai_abstained_violations]
    for v in remaining:
        v["remediation_class"] = RemediationClass.MANUAL_REVIEW
    _enrich_violations_from_graph(remaining, graph, fixed=False)
    remaining.extend(dict(v) for v in session.dep_health_violations)
    remaining.extend(dict(v) for v in session.file_violations)
    _extend_with_unattached(remaining, session)
    add_classification_to_violations(remaining)
    counts = count_by_remediation_class(remaining)

    fixed = [dict(v) for v in graph.query_violations(status="fixed")]
    for v in fixed:
        v["remediation_class"] = RemediationClass.AUTO_FIXABLE
    _enrich_violations_from_graph(fixed, graph, fixed=True)

    session.remaining_ai = []
    session.remaining_manual = []
    for violation in remaining:
        rc = violation.get("remediation_class")
        rc_val = rc.value if isinstance(rc, RemediationClass) else str(rc) if rc is not None else ""
        if rc_val == RemediationClass.AI_CANDIDATE.value:
            session.remaining_ai.append(violation)
        else:
            session.remaining_manual.append(violation)

    old_report = session.report or FixReport()

    remaining_protos = [violation_dict_to_proto(v) for v in session.remaining_ai + session.remaining_manual]
    fixed_protos = [violation_dict_to_proto(v) for v in fixed]

    session.report = FixReport(
        passes=old_report.passes,
        fixed=len(fixed),
        remaining_ai=counts[RemediationClass.AI_CANDIDATE.value],
        remaining_manual=counts[RemediationClass.MANUAL_REVIEW.value],
        oscillation_detected=old_report.oscillation_detected,
        remaining_violations=remaining_protos,
        fixed_violations=fixed_protos,
    )

    logger.info(
        "Post-approval reconciliation: %d fixed, %d remaining (%d declined), %d rejected nodes (session=%s)",
        len(fixed),
        len(remaining),
        len(declined_violations),
        len(rejected_node_ids),
        session.session_id,
    )


def _apply_text_approvals(
    session: SessionState,
    approved_ids: set[str],
) -> int:
    """Apply legacy text-based approvals via find/replace.

    Args:
        session: Active session whose working files will be mutated.
        approved_ids: Set of proposal IDs the user accepted.

    Returns:
        Number of proposals successfully applied.
    """
    applied = 0
    for pid in list(approved_ids):
        proposal = session.proposals.get(pid)
        if not proposal:
            logger.warning("Skipping proposal %s: not found", pid)
            continue
        content = session.working_files.get(proposal.file, b"")
        text = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else str(content)
        if proposal.before_text not in text:
            logger.warning(
                "Skipping proposal %s (%s): before_text not found in working file %s",
                pid,
                proposal.rule_id,
                proposal.file,
            )
            continue
        new_text = text.replace(proposal.before_text, proposal.after_text, 1)
        session.working_files[proposal.file] = new_text.encode("utf-8")
        session.approved_proposals.append(
            {
                "proposal_id": pid,
                "rule_id": proposal.rule_id,
                "file": proposal.file,
                "tier": proposal.tier,
                "confidence": proposal.confidence,
            }
        )
        session.proposals.pop(pid)
        session.approved_ids.add(pid)
        applied += 1

    for pid, proposal in list(session.proposals.items()):
        _record_rejected_proposal(session, pid, proposal)
        session.proposals.pop(pid, None)

    return applied


def _record_rejected_proposal(
    session: SessionState,
    proposal_id: str,
    proposal: Proposal,
) -> None:
    """Persist rejected proposal metadata for FixCompletedEvent telemetry.

    Args:
        session: Active session storing telemetry snapshots.
        proposal_id: Proposal identifier that was rejected.
        proposal: Proposal proto carrying rule/file/tier metadata.
    """
    session.rejected_proposals.setdefault(
        proposal_id,
        {
            "proposal_id": proposal_id,
            "rule_id": proposal.rule_id,
            "file": proposal.file,
            "tier": proposal.tier,
            "confidence": proposal.confidence,
        },
    )
