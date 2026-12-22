"""Gateway router: routes_activity."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from apme_gateway.api.router_common import (
    _proposals_for_activity,
    _to_activity_summary,
    _to_violation_detail,
)
from apme_gateway.api.schemas import (
    ActivityDetail,
    AiAcceptanceEntry,
    DashboardSummary,
    LogEntry,
    PaginatedResponse,
    PatchDetail,
    ProjectRanking,
    RemediationRateEntry,
    SessionDetail,
    SessionSummary,
    TopViolation,
    TrendPoint,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)


router = APIRouter()


@router.get("/operations/active")  # type: ignore[untyped-decorator]
async def list_active_operations() -> list[dict[str, object]]:
    """Return all currently active (non-terminal) operations.

    Returns:
        List of active operation summaries with project metadata.
    """
    from apme_gateway.operation_registry import get_operation_registry

    registry = get_operation_registry()
    ops = registry.list_active()
    if not ops:
        return []

    project_ids = [op.project_id for op in ops]
    name_map: dict[str, str] = {}
    try:
        async with get_session() as db:
            name_map = await q.project_names(db, project_ids)
    except (ImportError, AttributeError, KeyError):
        logger.debug("Could not resolve project names for active operations", exc_info=True)

    return [
        {
            "operation_id": op.operation_id,
            "project_id": op.project_id,
            "project_name": name_map.get(op.project_id, ""),
            "scan_id": op.scan_id,
            "status": op.status.value,
            "scan_type": op.scan_type,
            "started_at": op.started_at.isoformat(),
        }
        for op in ops
    ]


@router.get("/dashboard/summary")  # type: ignore[untyped-decorator]
async def dashboard_summary_endpoint() -> DashboardSummary:
    """Return cross-project aggregate statistics.

    Returns:
        Dashboard summary with totals and averages.
    """
    async with get_session() as db:
        summary = await q.dashboard_summary(db)
    return DashboardSummary(**summary)


@router.get("/dashboard/rankings")  # type: ignore[untyped-decorator]
async def dashboard_rankings(
    sort_by: str = Query(default="health_score"),
    order: str = Query(default="desc"),
    limit: int = Query(default=10, ge=1, le=50),
) -> list[ProjectRanking]:
    """Return ranked projects for dashboard tables.

    Args:
        sort_by: Ranking criterion.
        order: Sort direction.
        limit: Max results.

    Returns:
        Ranked list of projects.
    """
    async with get_session() as db:
        rankings = await q.project_rankings(db, sort_by=sort_by, order=order, limit=limit)
    return [ProjectRanking(**r) for r in rankings]


@router.get("/sessions")  # type: ignore[untyped-decorator]
async def list_sessions(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PaginatedResponse:
    """List sessions ordered by most recently seen.

    Args:
        limit: Page size.
        offset: Row offset.

    Returns:
        Paginated list of sessions.
    """
    async with get_session() as db:
        total = await q.session_count(db)
        rows = await q.list_sessions(db, limit=limit, offset=offset)
    items = [
        SessionSummary(
            session_id=s.session_id,
            project_path=s.project_path,
            first_seen=s.first_seen,
            last_seen=s.last_seen,
        )
        for s in rows
    ]
    return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.get("/sessions/{session_id}")  # type: ignore[untyped-decorator]
async def get_session_detail(session_id: str) -> SessionDetail:
    """Fetch a session and its activity rows.

    Args:
        session_id: Deterministic session hash.

    Returns:
        Session with embedded activity list.

    Raises:
        HTTPException: 404 if session not found.
    """
    async with get_session() as db:
        sess = await q.get_session(db, session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return SessionDetail(
        session_id=sess.session_id,
        project_path=sess.project_path,
        first_seen=sess.first_seen,
        last_seen=sess.last_seen,
        scans=[_to_activity_summary(s) for s in sess.scans],
    )


@router.get("/activity")  # type: ignore[untyped-decorator]
async def list_activity(
    session_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PaginatedResponse:
    """List activity, optionally filtered by session.

    Args:
        session_id: Optional session filter.
        limit: Page size.
        offset: Row offset.

    Returns:
        Paginated list of activity summaries.
    """
    async with get_session() as db:
        total = await q.scan_count(db, session_id=session_id)
        rows = await q.list_scans(db, session_id=session_id, limit=limit, offset=offset)
    items = [_to_activity_summary(s) for s in rows]
    return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.get("/activity/{activity_id}")  # type: ignore[untyped-decorator]
async def get_activity_detail(activity_id: str) -> ActivityDetail:
    """Fetch one activity run with violations, proposals, and logs.

    Violations matched by an active suppression (ADR-055) are annotated
    with ``suppressed=True``.  Fingerprints are computed using the canonical
    normalized-YAML algorithm from ``apme_engine.fingerprint``.

    Args:
        activity_id: UUID of the run (``scans.scan_id``).

    Returns:
        Full activity detail.

    Raises:
        HTTPException: 404 if not found.
    """
    async with get_session() as db:
        scan = await q.get_scan(db, activity_id)
        if scan is None:
            raise HTTPException(status_code=404, detail="Activity not found")
        suppressed_hashes = await q.get_suppression_hashes(
            db,
            project_id=scan.project_id,
            fingerprint_mode="full",
        )
        rule_only_hashes = await q.get_suppression_hashes(
            db,
            project_id=scan.project_id,
            fingerprint_mode="rule_only",
        )
    display_path = scan.project.name if scan.project is not None else scan.project_path
    return ActivityDetail(
        scan_id=scan.scan_id,
        session_id=scan.session_id,
        project_id=scan.project_id,
        project_path=display_path,
        source=scan.source,
        created_at=scan.created_at,
        scan_type=scan.scan_type,
        total_violations=scan.total_violations,
        fixable=scan.auto_fixable,
        ai_candidate=scan.ai_candidate,
        ai_proposed=scan.ai_proposed,
        ai_declined=scan.ai_declined,
        ai_accepted=scan.ai_accepted,
        manual_review=scan.manual_review,
        remediated_count=scan.fixed_count if scan.scan_type == "remediate" else 0,
        pr_url=scan.pr_url,
        branch_name=scan.branch_name,
        commit_sha=scan.commit_sha,
        diagnostics_json=scan.diagnostics_json,
        violations=[_to_violation_detail(v, suppressed_hashes, rule_only_hashes) for v in scan.violations],
        proposals=_proposals_for_activity(scan),
        logs=[
            LogEntry(
                id=lg.id,
                message=lg.message,
                phase=lg.phase,
                progress=lg.progress,
                level=lg.level,
            )
            for lg in scan.logs
        ],
        patches=[PatchDetail(id=pt.id, file=pt.file, diff=pt.diff) for pt in scan.patches],
    )


@router.delete("/activity/{activity_id}", status_code=204)  # type: ignore[untyped-decorator]
async def delete_activity(activity_id: str) -> None:
    """Delete an activity row and its related data.

    Args:
        activity_id: UUID of the run to delete (``scans.scan_id``).

    Raises:
        HTTPException: 404 if not found.
    """
    async with get_session() as db:
        deleted = await q.delete_scan(db, activity_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Activity not found")


@router.get("/violations/top")  # type: ignore[untyped-decorator]
async def top_violations(
    limit: int = Query(default=20, ge=1, le=100),
) -> list[TopViolation]:
    """Return the most frequently violated rules across all activity.

    Args:
        limit: Maximum number of rules to return.

    Returns:
        List of rules sorted by violation count descending.
    """
    async with get_session() as db:
        rows = await q.top_violations(db, limit=limit)
    return [TopViolation(rule_id=rule_id, count=count) for rule_id, count in rows]


@router.get("/sessions/{session_id}/trend")  # type: ignore[untyped-decorator]
async def session_trend_endpoint(session_id: str) -> list[TrendPoint]:
    """Return violation trend for a session over time.

    Args:
        session_id: Deterministic session hash.

    Returns:
        List of trend data points.

    Raises:
        HTTPException: 404 if session not found.
    """
    async with get_session() as db:
        sess = await q.get_session(db, session_id)
        if sess is None:
            raise HTTPException(status_code=404, detail="Session not found")
        scans = await q.session_trend(db, session_id)
    return [
        TrendPoint(
            scan_id=s.scan_id,
            created_at=s.created_at,
            total_violations=s.total_violations,
            fixable=s.auto_fixable,
            scan_type=s.scan_type,
        )
        for s in scans
    ]


@router.get("/stats/remediation-rates")  # type: ignore[untyped-decorator]
async def remediation_rates_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
) -> list[RemediationRateEntry]:
    """Return most frequently violated rules in remediate runs.

    Args:
        limit: Maximum number of rules to return.

    Returns:
        List of rules sorted by remediation count descending.
    """
    async with get_session() as db:
        rows = await q.remediation_rates(db, limit=limit)
    return [RemediationRateEntry(rule_id=rule_id, fix_count=count) for rule_id, count in rows]


@router.get("/stats/ai-acceptance")  # type: ignore[untyped-decorator]
async def ai_acceptance_endpoint() -> list[AiAcceptanceEntry]:
    """Return per-rule AI proposal acceptance statistics.

    Returns:
        List of rules with approval/rejection counts and confidence.
    """
    async with get_session() as db:
        rows = await q.ai_acceptance(db)
    return [
        AiAcceptanceEntry(
            rule_id=rule_id,
            approved=approved,
            rejected=rejected,
            pending=pending,
            avg_confidence=round(avg_conf, 3),
        )
        for rule_id, approved, rejected, pending, avg_conf in rows
    ]
