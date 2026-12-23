"""Reporting gRPC servicer — persists fix events to the configured database.

Engine pods push ``FixCompletedEvent`` messages to this servicer via gRPC
(ADR-020 push model).  Each event is decomposed into ORM rows and committed
in a persistence transaction. Notification rows are scheduled afterwards as
fire-and-forget background tasks (separate sessions) so notification latency
and failures cannot delay or fail the RPC acknowledgement (ADR-029).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Sequence
from typing import Any

import grpc
from google.protobuf.message import DecodeError
from sqlalchemy import delete as sa_delete
from sqlalchemy import select as sa_select
from sqlalchemy.ext.asyncio import AsyncSession

from apme.v1 import common_pb2, engine_pb2, reporting_pb2, reporting_pb2_grpc
from apme_engine.graph.audit_metadata import AI_TRIAGE_SKIPPED, build_audit_metadata_blob
from apme_engine.graph.severity import severity_from_proto, severity_to_label
from apme_gateway.db import get_session
from apme_gateway.db.models import (
    PatchedFile,
    Rule,
    Scan,
    ScanCollection,
    ScanGraph,
    ScanLog,
    ScanManifest,
    ScanPatch,
    ScanPythonPackage,
    Session,
    Violation,
)
from apme_gateway.db.queries.common import is_live_scan_stub
from apme_gateway.proposals.flush import replace_scan_proposals
from apme_gateway.proposals.grouping import (
    REVIEW_AI_DECLINED,
    group_violations,
    merge_outcomes,
    review_status_for_proposal,
    violation_accepts_review_status,
)
from apme_gateway.time_utils import now_iso as _now_iso

logger = logging.getLogger(__name__)

# Strong refs so fire-and-forget notification tasks are not GC'd mid-flight.
_pending_notification_tasks: set[asyncio.Task[None]] = set()

# A streamed event is bounded even though it can exceed the unary gRPC limit.
# The chunk-count limit also rejects streams made from tiny or empty frames.
MAX_STREAM_BYTES = 256 * 1024 * 1024
MAX_STREAM_CHUNKS = 4096
MAX_STREAM_CHUNK_BYTES = 50 * 1024 * 1024


def _diagnostics_to_json(diag: engine_pb2.ScanDiagnostics) -> str | None:
    """Serialise ScanDiagnostics to a JSON string for storage.

    Args:
        diag: Proto ScanDiagnostics message.

    Returns:
        JSON string or None when diagnostics are empty.
    """
    if diag.ByteSize() == 0:  # type: ignore[attr-defined]
        return None
    return json.dumps(
        {
            "engine_parse_ms": diag.engine_parse_ms,
            "engine_annotate_ms": diag.engine_annotate_ms,
            "engine_total_ms": diag.engine_total_ms,
            "files_scanned": diag.files_scanned,
            "graph_nodes_built": diag.graph_nodes_built,
            "total_violations": diag.total_violations,
            "fan_out_ms": diag.fan_out_ms,
            "total_ms": diag.total_ms,
        }
    )


def _merge_fix_completed_chunk(
    event: reporting_pb2.FixCompletedEvent,
    graph_parts: list[str],
    chunk: reporting_pb2.FixCompletedChunk,
) -> None:
    """Merge one legacy typed chunk into an in-progress event.

    Args:
        event: Event being assembled.
        graph_parts: UTF-8 graph fragments received so far.
        chunk: Typed FixCompletedChunk to merge.
    """
    if chunk.HasField("header"):
        header = chunk.header
        event.scan_id = header.scan_id
        event.session_id = header.session_id
        event.project_path = header.project_path
        event.source = header.source
        if header.HasField("diagnostics"):
            event.diagnostics.CopyFrom(header.diagnostics)
        if header.HasField("summary"):
            event.summary.CopyFrom(header.summary)
        if header.HasField("report"):
            event.report.CopyFrom(header.report)
        if header.HasField("manifest"):
            event.manifest.CopyFrom(header.manifest)
    event.remaining_violations.extend(chunk.remaining_violations)
    event.fixed_violations.extend(chunk.fixed_violations)
    event.patches.extend(chunk.patches)
    event.logs.extend(chunk.logs)
    event.proposals.extend(chunk.proposals)
    if chunk.content_graph_json_fragment:
        graph_parts.append(chunk.content_graph_json_fragment)


class ReportingServicer(reporting_pb2_grpc.ReportingServicer):
    """Concrete Reporting servicer that persists events to the configured database."""

    async def ReportFixCompleted(  # noqa: N802
        self,
        request: reporting_pb2.FixCompletedEvent,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> reporting_pb2.ReportAck:
        """Persist a completed remediate (fix) event.

        Scan rows are committed first. Notification generation is scheduled as
        a fire-and-forget background task so this RPC returns immediately after
        a successful persist (ADR-029).

        Args:
            request: The remediate completion event from an engine pod.
            context: gRPC servicer context.

        Returns:
            Empty acknowledgement.
        """
        return await self._persist_fix_completed(request, context)

    async def ReportFixCompletedStream(  # noqa: N802
        self,
        request_iterator: AsyncIterator[reporting_pb2.FixCompletedChunk],
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> reporting_pb2.ReportAck:
        """Reassemble a streamed FixCompletedEvent and persist once (ADR-020).

        Chunks are merged incrementally and bounded by total bytes and count.
        Persistence runs only after full reassembly so ADR-062 stub rewrite
        stays atomic.

        Args:
            request_iterator: Client stream of FixCompletedChunk messages.
            context: gRPC servicer context.

        Returns:
            Empty acknowledgement after successful persist.
        """
        event = reporting_pb2.FixCompletedEvent()
        graph_parts: list[str] = []
        serialized_event = bytearray()
        stream_mode: bool | None = None
        total_bytes = 0
        chunk_count = 0
        got_last = False
        async for chunk in request_iterator:
            if got_last:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "FixCompletedChunk stream contains data after last=true",
                )
                return reporting_pb2.ReportAck()

            chunk_count += 1
            if chunk_count > MAX_STREAM_CHUNKS:
                await context.abort(
                    grpc.StatusCode.RESOURCE_EXHAUSTED,
                    f"FixCompletedChunk stream exceeds {MAX_STREAM_CHUNKS} chunks",
                )
                return reporting_pb2.ReportAck()

            chunk_size = chunk.ByteSize()
            if chunk_size > MAX_STREAM_CHUNK_BYTES:
                await context.abort(
                    grpc.StatusCode.RESOURCE_EXHAUSTED,
                    f"FixCompletedChunk exceeds {MAX_STREAM_CHUNK_BYTES} bytes",
                )
                return reporting_pb2.ReportAck()
            total_bytes += chunk_size
            if total_bytes > MAX_STREAM_BYTES:
                await context.abort(
                    grpc.StatusCode.RESOURCE_EXHAUSTED,
                    f"FixCompletedChunk stream exceeds {MAX_STREAM_BYTES} bytes",
                )
                return reporting_pb2.ReportAck()

            is_serialized = chunk.HasField("serialized_event_fragment")
            if stream_mode is None:
                stream_mode = is_serialized
            elif stream_mode != is_serialized:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "FixCompletedChunk stream mixes serialized and typed chunks",
                )
                return reporting_pb2.ReportAck()

            if is_serialized:
                serialized_event.extend(chunk.serialized_event_fragment)
            else:
                _merge_fix_completed_chunk(event, graph_parts, chunk)
            if chunk.last:
                got_last = True

        if not got_last:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "FixCompletedChunk stream ended without last=true",
            )
            return reporting_pb2.ReportAck()

        if stream_mode:
            serialized_bytes = bytes(serialized_event)
            serialized_event = bytearray()
            try:
                event.ParseFromString(serialized_bytes)
            except DecodeError:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "FixCompletedChunk serialized event is malformed",
                )
                return reporting_pb2.ReportAck()
            del serialized_bytes
        elif graph_parts:
            event.content_graph_json = "".join(graph_parts)

        if not event.scan_id:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "FixCompletedChunk stream missing scan_id header",
            )
            return reporting_pb2.ReportAck()

        logger.info(
            "ReportFixCompletedStream reassembled scan_id=%s chunks=%d",
            event.scan_id,
            chunk_count,
        )
        return await self._persist_fix_completed(event, context)

    async def _persist_fix_completed(
        self,
        request: reporting_pb2.FixCompletedEvent,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> reporting_pb2.ReportAck:
        """Persist a fully assembled FixCompletedEvent in one transaction.

        Args:
            request: Complete remediate/check completion event.
            context: gRPC servicer context.

        Returns:
            Empty acknowledgement after commit (notifications scheduled OOB).
        """
        logger.info("ReportFixCompleted scan_id=%s session=%s", request.scan_id, request.session_id)
        try:
            async with get_session() as db:
                await _upsert_session(db, request.session_id, request.project_path)
                existing = (
                    await db.execute(sa_select(Scan).where(Scan.scan_id == request.scan_id))
                ).scalar_one_or_none()
                # A persisted scan (engine session hash, not the op- stub) that
                # receives the same snapshot again is a retry, not a new result:
                # keep its violation rows so paging sees stable IDs and states.
                preserve_snapshot = (
                    existing is not None
                    and not is_live_scan_stub(existing.session_id)
                    and await _replay_preserves_snapshot(db, request)
                )
                if existing is None:
                    scan = Scan(
                        scan_id=request.scan_id,
                        session_id=request.session_id,
                        project_id=None,
                        project_path=request.project_path,
                        source=request.source or "cli",
                        trigger="cli",
                        created_at=_now_iso(),
                        scan_type="remediate",
                        total_violations=request.summary.total if request.summary else 0,
                        auto_fixable=request.summary.auto_fixable if request.summary else 0,
                        ai_candidate=request.summary.ai_candidate if request.summary else 0,
                        manual_review=request.summary.manual_review if request.summary else 0,
                        fixed_count=request.report.fixed if request.report else 0,
                        diagnostics_json=_diagnostics_to_json(request.diagnostics),
                    )
                    db.add(scan)
                else:
                    # Live ProposalsReady may have created a stub scan (ADR-062 Phase 2).
                    scan = existing
                    scan.session_id = request.session_id
                    scan.project_path = request.project_path
                    if not scan.source or scan.source == "gateway":
                        scan.source = request.source or scan.source or "cli"
                    scan.total_violations = request.summary.total if request.summary else scan.total_violations
                    scan.auto_fixable = request.summary.auto_fixable if request.summary else scan.auto_fixable
                    scan.ai_candidate = request.summary.ai_candidate if request.summary else scan.ai_candidate
                    scan.manual_review = request.summary.manual_review if request.summary else scan.manual_review
                    scan.fixed_count = request.report.fixed if request.report else scan.fixed_count
                    scan.diagnostics_json = _diagnostics_to_json(request.diagnostics)
                    if not preserve_snapshot:
                        # Idempotent replay: clear append-only children before re-add.
                        # Keep Proposal rows until replace_scan_proposals bridges them.
                        await _clear_scan_children_for_replay(db, request.scan_id)
                await db.flush()
                if not preserve_snapshot:
                    # An identical replay keeps the violation rows above; the
                    # remaining children are skipped with them, not refreshed.
                    _add_violations(db, request.scan_id, list(request.remaining_violations))
                    _add_violations(db, request.scan_id, list(request.fixed_violations))
                    await db.flush()
                    await _persist_grouped_proposals(
                        db,
                        scan_id=request.scan_id,
                        outcomes=list(request.proposals),
                    )
                    _add_logs(db, request.scan_id, list(request.logs))
                    _add_patches(db, request.scan_id, list(request.patches))
                    _add_manifest(db, request.scan_id, request.manifest)
                    _add_graph(db, request.scan_id, request.content_graph_json)
                await db.commit()
            from apme_gateway.db.persist_events import mark_scan_persisted  # noqa: PLC0415

            mark_scan_persisted(request.scan_id)
        except Exception:
            logger.exception("Failed to persist remediate event %s", request.scan_id)
            await context.abort(grpc.StatusCode.INTERNAL, "Persistence failure")
            return reporting_pb2.ReportAck()

        # Acknowledge immediately; notifications run out-of-band.
        _schedule_scan_notifications(request.scan_id)
        return reporting_pb2.ReportAck()

    async def RegisterRules(  # noqa: N802
        self,
        request: reporting_pb2.RegisterRulesRequest,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> reporting_pb2.RegisterRulesResponse:
        """Reconcile the rule catalog from an Engine registration (ADR-041).

        Args:
            request: Full rule set from the registering Engine.
            context: gRPC servicer context.

        Returns:
            Response with reconciliation counts.
        """
        logger.info(
            "RegisterRules pod_id=%s is_authority=%s rules=%d",
            request.pod_id,
            request.is_authority,
            len(request.rules),
        )
        if not request.is_authority:
            logger.info("Ignoring registration from non-authority pod %s", request.pod_id)
            return reporting_pb2.RegisterRulesResponse(
                accepted=False,
                message="Registration rejected: pod is not the rule authority",
            )

        try:
            async with get_session() as db:
                added, removed, unchanged = await _reconcile_rules(db, request.rules)
                await db.commit()
            logger.info("Rule catalog reconciled: added=%d removed=%d unchanged=%d", added, removed, unchanged)
            return reporting_pb2.RegisterRulesResponse(
                accepted=True,
                message="Catalog reconciled",
                rules_added=added,
                rules_removed=removed,
                rules_unchanged=unchanged,
            )
        except Exception:
            logger.exception("Failed to reconcile rule catalog from pod %s", request.pod_id)
            await context.abort(grpc.StatusCode.INTERNAL, "Rule reconciliation failure")
            return reporting_pb2.RegisterRulesResponse(accepted=False, message="Internal error")


async def _reconcile_rules(
    db: AsyncSession,
    incoming: Sequence[reporting_pb2.RuleDefinition],
) -> tuple[int, int, int]:
    """Full reconciliation: add new, remove absent, update changed.

    Args:
        db: Active async database session.
        incoming: Proto RuleDefinition messages from the registering Engine.

    Returns:
        Tuple of (added, removed, unchanged) counts.
    """
    now = _now_iso()
    incoming_map: dict[str, reporting_pb2.RuleDefinition] = {r.rule_id: r for r in incoming}

    result = await db.execute(sa_select(Rule))
    existing_rules = {r.rule_id: r for r in result.scalars().all()}

    incoming_ids = set(incoming_map.keys())
    existing_ids = set(existing_rules.keys())

    added = 0
    for rule_id in incoming_ids - existing_ids:
        rd = incoming_map[rule_id]
        db.add(
            Rule(
                rule_id=rd.rule_id,
                default_severity=rd.default_severity,
                category=rd.category,
                source=rd.source,
                description=rd.description,
                scope=rd.scope,
                enabled=rd.enabled,
                ansible_core_version=rd.ansible_core_version,
                registered_at=now,
            )
        )
        added += 1

    removed = 0
    for rule_id in existing_ids - incoming_ids:
        existing = existing_rules[rule_id]
        await db.delete(existing)
        removed += 1

    unchanged = 0
    for rule_id in incoming_ids & existing_ids:
        rd = incoming_map[rule_id]
        existing = existing_rules[rule_id]
        existing.default_severity = rd.default_severity
        existing.category = rd.category
        existing.source = rd.source
        existing.description = rd.description
        existing.scope = rd.scope
        existing.enabled = rd.enabled
        existing.ansible_core_version = rd.ansible_core_version
        existing.registered_at = now
        unchanged += 1

    return added, removed, unchanged


async def _clear_scan_children_for_replay(db: AsyncSession, scan_id: str) -> None:
    """Delete append-only scan children so ReportFixCompleted can re-insert.

    Preserves ``Proposal`` rows so the live stub → archival bridge in
    ``replace_scan_proposals`` still sees prior gate-commit state.

    Args:
        db: Active async session.
        scan_id: Scan whose child rows to clear.
    """
    for model in (
        Violation,
        ScanLog,
        ScanPatch,
        PatchedFile,
        ScanManifest,
        ScanCollection,
        ScanPythonPackage,
        ScanGraph,
    ):
        await db.execute(sa_delete(model).where(model.scan_id == scan_id))


async def _upsert_session(db: AsyncSession, session_id: str, project_path: str) -> None:
    """Create or update the session row with the latest timestamp.

    Args:
        db: Active async database session.
        session_id: Deterministic session hash.
        project_path: Project root path.
    """
    stmt = sa_select(Session).where(Session.session_id == session_id)
    result = await db.execute(stmt)
    existing = result.scalar_one_or_none()
    now = _now_iso()
    if existing is None:
        db.add(Session(session_id=session_id, project_path=project_path, first_seen=now, last_seen=now))
    else:
        existing.last_seen = now


# Columns that describe the engine-payload identity of a persisted violation.
# ``review_status`` is excluded: it is user/gate state, not engine output, and a
# replay must not be able to rewrite it.
_VIOLATION_SNAPSHOT_FIELDS = (
    "rule_id",
    "level",
    "message",
    "file",
    "line",
    "path",
    "remediation_class",
    "remediation_resolution",
    "scope",
    "validator_source",
    "original_yaml",
    "fixed_yaml",
    "co_fixes",
    "node_line_start",
    "node_type",
    "ai_reason",
    "ai_suggestion",
)


def _violation_values(v: common_pb2.Violation) -> dict[str, Any]:
    """Normalize a proto Violation to the columns persisted on ``Violation``.

    Args:
        v: Proto Violation message.

    Returns:
        Column name to value mapping shared by persistence and replay checks.
    """
    line_val: int | None = None
    oneof = v.WhichOneof("line_oneof")  # type: ignore[attr-defined]
    if oneof == "line":
        line_val = v.line
    elif oneof == "line_range":
        line_val = v.line_range.start
    return {
        "rule_id": v.rule_id,
        "level": severity_to_label(severity_from_proto(v.severity)),
        "message": v.message,
        "file": v.file,
        "line": line_val,
        "path": v.path,
        "remediation_class": v.remediation_class,
        "remediation_resolution": v.remediation_resolution,
        "scope": v.scope,
        "validator_source": v.source,
        "original_yaml": v.original_yaml,
        "fixed_yaml": v.fixed_yaml,
        "co_fixes": ",".join(v.co_fixes),
        "node_line_start": v.node_line_start,
        "node_type": v.node_type,
        "ai_reason": v.metadata.get("ai_reason", ""),
        "ai_suggestion": v.metadata.get("ai_suggestion", ""),
    }


def _snapshot_key(values: dict[str, Any]) -> tuple[Any, ...]:
    """Build a comparable snapshot key from normalized violation values.

    Args:
        values: Column name to value mapping.

    Returns:
        Tuple ordered by ``_VIOLATION_SNAPSHOT_FIELDS``.
    """
    return tuple(values[name] for name in _VIOLATION_SNAPSHOT_FIELDS)


async def _replay_preserves_snapshot(db: AsyncSession, request: reporting_pb2.FixCompletedEvent) -> bool:
    """Return whether re-persisting this event would keep the same violations.

    A replay of an already persisted scan must not delete and re-insert its
    violation rows: paging clients would see rows with new IDs or review
    states for the same ``scan_id``. Violation rows are preserved only when
    their engine fields and normalized audit blob match the stored ones;
    ``review_status`` stays out of the comparison so an identical replay
    preserves user decisions. Keys are compared as multisets: values such as
    an unset ``line`` (``None``) are not orderable against integers.

    Only violation rows and audit blobs are compared. When this returns True
    the caller also skips re-persisting the scan's other children (proposals,
    logs, patches, manifest, content graph), so a replay whose violations are
    unchanged but whose children differ keeps the stored children. A changed
    violation payload still replaces the stored rows.

    Args:
        db: Active async session.
        request: Complete completion event.

    Returns:
        True when the stored violation snapshot already matches the event.
    """
    rows = list((await db.execute(sa_select(Violation).where(Violation.scan_id == request.scan_id))).scalars().all())
    incoming = [
        (_snapshot_key(_violation_values(v)), build_audit_metadata_blob(dict(v.metadata)))
        for v in (*request.remaining_violations, *request.fixed_violations)
    ]
    if len(rows) != len(incoming):
        return False
    stored_keys = Counter(
        (
            _snapshot_key({name: getattr(row, name) for name in _VIOLATION_SNAPSHOT_FIELDS}),
            row.audit_metadata or "",
        )
        for row in rows
    )
    return stored_keys == Counter(incoming)


def _add_violations(db: AsyncSession, scan_id: str, violations: Sequence[common_pb2.Violation]) -> None:
    """Convert proto Violations to ORM rows and add to the session.

    Args:
        db: Active async database session.
        scan_id: Owning scan UUID.
        violations: Proto Violation messages.
    """
    for v in violations:
        audit_blob = build_audit_metadata_blob(dict(v.metadata))
        db.add(
            Violation(
                scan_id=scan_id,
                review_status=(
                    REVIEW_AI_DECLINED
                    if v.metadata.get(AI_TRIAGE_SKIPPED) == "true"
                    and v.remediation_resolution == common_pb2.REMEDIATION_RESOLUTION_USER_REJECTED  # type: ignore[attr-defined]
                    else None
                ),
                audit_metadata=audit_blob,
                **_violation_values(v),
            )
        )


async def _persist_grouped_proposals(
    db: AsyncSession,
    *,
    scan_id: str,
    outcomes: Sequence[reporting_pb2.ProposalOutcome],
) -> None:
    """Build ADR-062 working-set proposals from persisted violations.

    When the engine sends ProposalOutcome rows without matching violations
    (legacy thin outcome path), fall back to outcome-only proposals so
    historical activity still has a working set.

    Args:
        db: Active async session (violations already flushed).
        scan_id: Owning scan id.
        outcomes: Engine ProposalOutcome messages to overlay.
    """
    from apme_gateway.proposals.grouping import GroupedProposal  # noqa: PLC0415

    result = await db.execute(sa_select(Violation).where(Violation.scan_id == scan_id))
    violations = list(result.scalars().all())
    grouped = group_violations(violations, include_diff=True)
    merged = merge_outcomes(grouped, outcomes)

    if not merged and outcomes:
        fallback: list[GroupedProposal] = []
        for raw in outcomes:
            status = str(raw.status or "pending")
            if status == "rejected":
                status = "declined"
            tier = int(raw.tier or 0)
            source = "ai" if tier >= 2 else "outcome"
            gate = "ai" if tier >= 2 else ""
            rule_id = str(raw.rule_id or "")
            fallback.append(
                GroupedProposal(
                    proposal_id=str(raw.proposal_id or ""),
                    rule_id=rule_id,
                    rule_ids=(rule_id,) if rule_id else (),
                    violation_ids=(),
                    file=str(raw.file or ""),
                    path="",
                    line_start=0,
                    tier=tier,
                    source=source,
                    gate=gate,
                    status=status,
                    confidence=float(raw.confidence or 0.0),
                    coupled=False,
                )
            )
        merged = fallback

    await replace_scan_proposals(db, scan_id=scan_id, proposals=list(merged))

    # Stamp review_status from persisted rows so gate-commit decisions bridged
    # across replace_scan_proposals (and non-interactive Tier 1 promotions
    # written by replace) are applied once violation_ids exist.
    from apme_gateway.db.models import Proposal  # noqa: PLC0415
    from apme_gateway.proposals.grouping import (  # noqa: PLC0415
        parse_json_list,
        stamp_rule_allowlist,
    )

    by_id = {v.id: v for v in violations}
    persisted = list((await db.execute(sa_select(Proposal).where(Proposal.scan_id == scan_id))).scalars().all())
    for prop in persisted:
        review = review_status_for_proposal(prop.source, prop.status)
        if not review:
            continue
        v_ids = parse_json_list(prop.violation_ids_json)
        int_ids = [int(v) for v in v_ids if str(v).isdigit() or isinstance(v, int)]
        if not int_ids:
            continue
        stamp_rules = stamp_rule_allowlist(
            stamp_rule_ids_json=prop.stamp_rule_ids_json,
            rule_ids_json=prop.rule_ids_json,
        )
        for vid in int_ids:
            violation = by_id.get(vid)
            if violation is None or violation.review_status is not None:
                continue
            if stamp_rules:
                v_rule = str(violation.rule_id or "")
                if v_rule not in stamp_rules:
                    continue
            if not violation_accepts_review_status(prop.source, violation, decision=prop.status):
                continue
            violation.review_status = review


def _add_logs(db: AsyncSession, scan_id: str, logs: Sequence[common_pb2.ProgressUpdate]) -> None:
    """Convert proto ProgressUpdate to ORM rows.

    Args:
        db: Active async database session.
        scan_id: Owning scan UUID.
        logs: Proto ProgressUpdate messages.
    """
    for entry in logs:
        db.add(
            ScanLog(
                scan_id=scan_id,
                message=entry.message,
                phase=entry.phase,
                progress=entry.progress,
                level=entry.level,
            )
        )


def _add_patches(db: AsyncSession, scan_id: str, patches: Sequence[engine_pb2.FilePatch]) -> None:
    """Convert proto FilePatch messages to ORM rows.

    Also stores full patched file content in ``patched_files`` for async
    PR creation (ADR-050).

    Args:
        db: Active async database session.
        scan_id: Owning scan UUID.
        patches: Proto FilePatch messages.
    """
    for p in patches:
        diff = p.diff
        if diff:
            db.add(
                ScanPatch(
                    scan_id=scan_id,
                    file=p.path,
                    diff=diff,
                )
            )
        patched_bytes: bytes = p.patched
        if patched_bytes:
            db.add(
                PatchedFile(
                    scan_id=scan_id,
                    path=p.path,
                    content=patched_bytes,
                )
            )


def _add_manifest(db: AsyncSession, scan_id: str, manifest: common_pb2.ProjectManifest) -> None:
    """Persist ProjectManifest data from a scan event (ADR-040).

    Args:
        db: Active async database session.
        scan_id: Owning scan UUID.
        manifest: Proto ProjectManifest message (may be empty).
    """
    if manifest.ByteSize() == 0:
        return

    requirements = list(manifest.requirements_files)
    db.add(
        ScanManifest(
            scan_id=scan_id,
            ansible_core_version=manifest.ansible_core_version,
            requirements_files_json=json.dumps(requirements),
            dependency_tree=manifest.dependency_tree,
        )
    )
    seen_fqcns: set[str] = set()
    for c in manifest.collections:
        if c.fqcn in seen_fqcns:
            logger.debug("Skipping duplicate collection FQCN '%s' for scan '%s'", c.fqcn, scan_id)
            continue
        seen_fqcns.add(c.fqcn)
        db.add(
            ScanCollection(
                scan_id=scan_id,
                fqcn=c.fqcn,
                version=c.version,
                source=c.source or "unknown",
                license=c.license,
                supplier=c.supplier,
                repository=c.repository,
            )
        )
    seen_pkg_names: set[str] = set()
    for p in manifest.python_packages:
        if p.name in seen_pkg_names:
            logger.debug("Skipping duplicate python package '%s' for scan '%s'", p.name, scan_id)
            continue
        seen_pkg_names.add(p.name)
        db.add(
            ScanPythonPackage(
                scan_id=scan_id,
                name=p.name,
                version=p.version,
                license=p.license,
                supplier=p.supplier,
            )
        )


def _add_graph(db: AsyncSession, scan_id: str, content_graph_json: str) -> None:
    """Persist ContentGraph JSON from a scan event.

    Args:
        db: Active async database session.
        scan_id: Owning scan UUID.
        content_graph_json: JSON string from ``ContentGraph.to_dict()``.
    """
    if not content_graph_json:
        return

    node_count = 0
    edge_count = 0
    try:
        parsed = json.loads(content_graph_json)
        if isinstance(parsed, dict):
            node_count = len(parsed.get("nodes", []))
            edge_count = len(parsed.get("edges", []))
        else:
            logger.warning("content_graph_json for scan %s is not a JSON object, storing raw", scan_id)
    except (json.JSONDecodeError, TypeError, ValueError):
        logger.warning("Invalid content_graph_json for scan %s, storing raw", scan_id)

    db.add(
        ScanGraph(
            scan_id=scan_id,
            graph_json=content_graph_json,
            node_count=node_count,
            edge_count=edge_count,
        )
    )


def _schedule_scan_notifications(scan_id: str) -> None:
    """Schedule best-effort notification generation off the RPC critical path.

    Opens its own session, logs failures, and never propagates to the caller.
    Strong references keep the task alive until completion. Violations are
    read from the database (not the gRPC request) so a deferred task always
    sees the latest committed set after an idempotent replay.

    Args:
        scan_id: Persisted scan UUID to notify for.
    """

    async def _run() -> None:
        try:
            async with get_session() as db:
                await _generate_scan_notifications(db, scan_id)
        except Exception:
            logger.warning(
                "Notification generation failed for scan %s",
                scan_id,
                exc_info=True,
            )

    task = asyncio.create_task(_run(), name=f"scan-notifications-{scan_id}")
    _pending_notification_tasks.add(task)
    task.add_done_callback(_pending_notification_tasks.discard)


async def drain_notification_tasks() -> None:
    """Await outstanding notification tasks (test helper).

    Returns:
        None. Exceptions from tasks are swallowed (they are already logged).
    """
    pending = list(_pending_notification_tasks)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


async def _generate_scan_notifications(
    db: AsyncSession,
    scan_id: str,
) -> None:
    """Create notifications from a persisted scan event (best-effort).

    Reloads the scan and its ``Violation`` rows by primary key so deferred
    tasks reflect the latest committed set (not a stale gRPC request after
    replay). Display names are resolved by ``generate_notifications`` via
    ``Project`` lookup by id, never ``Scan.project`` lazy-load. Failures are
    logged and never propagated to the RPC caller. An unattributed
    ``scan_complete`` is replaced once the scan is linked to a project so
    the operate path can correct title and display name.

    Args:
        db: Active async database session (post-persistence).
        scan_id: Persisted scan UUID.
    """
    try:
        from apme_gateway.notifications import (  # noqa: PLC0415
            broadcast_notifications,
            generate_notifications,
        )

        scan = (await db.execute(sa_select(Scan).where(Scan.scan_id == scan_id))).scalar_one_or_none()
        if scan is None:
            logger.warning("Notification generation skipped: scan %s not found", scan_id)
            return

        violations = list((await db.execute(sa_select(Violation).where(Violation.scan_id == scan_id))).scalars().all())
        payloads = await generate_notifications(db, scan, violations)
        await db.commit()
        broadcast_notifications(payloads)
    except Exception:
        try:
            await db.rollback()
        except Exception:
            logger.debug("Rollback after notification failure also failed", exc_info=True)
        logger.warning("Notification generation failed for scan %s", scan_id, exc_info=True)
