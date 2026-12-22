"""Gateway database queries: scans domain."""

from __future__ import annotations

import logging
from typing import NamedTuple, cast

from sqlalchemy import case, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from apme_gateway.db.models import (
    PatchedFile,
    Proposal,
    ProposalRuleAnalytics,
    Scan,
    ScanGraph,
    ScanPatch,
    Session,
    Violation,
)
from apme_gateway.db.queries.dependencies import _latest_scan_id_for_project
from apme_gateway.db.queries.projects import link_scan_to_project, update_project_commit, update_project_health

logger = logging.getLogger("apme_gateway.db.queries")


async def list_sessions(db: AsyncSession, *, limit: int = 50, offset: int = 0) -> list[Session]:
    """Return sessions ordered by most recently seen.

    Args:
        db: Active async database session.
        limit: Maximum rows to return.
        offset: Number of rows to skip.

    Returns:
        List of Session objects.
    """
    stmt = select(Session).order_by(Session.last_seen.desc()).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_session(db: AsyncSession, session_id: str) -> Session | None:
    """Fetch a single session with its scans eagerly loaded.

    Args:
        db: Active async database session.
        session_id: The deterministic session hash.

    Returns:
        Session with scans or None.
    """
    stmt = (
        select(Session)
        .where(Session.session_id == session_id)
        .options(selectinload(Session.scans).selectinload(Scan.project))
    )
    result = await db.execute(stmt)
    return cast("Session | None", result.scalar_one_or_none())


async def list_scans(
    db: AsyncSession,
    *,
    session_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Scan]:
    """Return scans ordered by creation time, optionally filtered by session.

    Args:
        db: Active async database session.
        session_id: Optional filter to a single session.
        limit: Maximum rows to return.
        offset: Number of rows to skip.

    Returns:
        List of Scan objects.
    """
    stmt = select(Scan).options(selectinload(Scan.project)).order_by(Scan.created_at.desc())
    if session_id is not None:
        stmt = stmt.where(Scan.session_id == session_id)
    stmt = stmt.limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def get_scan(db: AsyncSession, scan_id: str) -> Scan | None:
    """Fetch a single scan with violations, proposals, and logs.

    Args:
        db: Active async database session.
        scan_id: The UUID of the scan.

    Returns:
        Scan with related objects or None.
    """
    stmt = (
        select(Scan)
        .where(Scan.scan_id == scan_id)
        .options(
            selectinload(Scan.project),
            selectinload(Scan.violations),
            selectinload(Scan.proposals),
            selectinload(Scan.logs),
            selectinload(Scan.patches),
        )
    )
    result = await db.execute(stmt)
    return cast("Scan | None", result.scalar_one_or_none())


async def top_violations(db: AsyncSession, *, limit: int = 20) -> list[tuple[str, int]]:
    """Return the most frequently triggered rule IDs across all scans.

    Args:
        db: Active async database session.
        limit: Maximum rules to return.

    Returns:
        List of (rule_id, count) tuples sorted descending by count.
    """
    stmt = (
        select(Violation.rule_id, func.count().label("cnt"))
        .group_by(Violation.rule_id)
        .order_by(func.count().desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return [(row[0], row[1]) for row in result.all()]


async def delete_scan(db: AsyncSession, scan_id: str) -> bool:
    """Delete a scan and its related rows (cascade).

    Args:
        db: Active async database session.
        scan_id: The UUID of the scan to delete.

    Returns:
        True if the scan existed and was deleted.
    """
    scan = await get_scan(db, scan_id)
    if scan is None:
        return False
    await db.delete(scan)
    await db.commit()
    return True


async def session_count(db: AsyncSession) -> int:
    """Return total number of sessions.

    Args:
        db: Active async database session.

    Returns:
        Row count.
    """
    result = await db.execute(select(func.count()).select_from(Session))
    return int(result.scalar_one())


async def scan_count(db: AsyncSession, *, session_id: str | None = None) -> int:
    """Return total number of scans, optionally filtered by session.

    Args:
        db: Active async database session.
        session_id: Optional session filter.

    Returns:
        Row count.
    """
    stmt = select(func.count()).select_from(Scan)
    if session_id is not None:
        stmt = stmt.where(Scan.session_id == session_id)
    result = await db.execute(stmt)
    return int(result.scalar_one())


async def session_trend(db: AsyncSession, session_id: str) -> list[Scan]:
    """Return scans for a session ordered by creation time (for trend charts).

    Args:
        db: Active async database session.
        session_id: Session to query.

    Returns:
        List of Scan objects ordered chronologically.
    """
    stmt = select(Scan).where(Scan.session_id == session_id).order_by(Scan.created_at)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def remediation_rates(db: AsyncSession, *, limit: int = 20) -> list[tuple[str, int]]:
    """Return the most frequently violated rules in remediate-type runs.

    Args:
        db: Active async database session.
        limit: Maximum rules to return.

    Returns:
        List of (rule_id, count) tuples sorted descending.
    """
    stmt = (
        select(Violation.rule_id, func.count().label("cnt"))
        .join(Scan, Violation.scan_id == Scan.scan_id)
        .where(Scan.scan_type == "remediate")
        .group_by(Violation.rule_id)
        .order_by(func.count().desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return [(row[0], row[1]) for row in result.all()]


async def ai_acceptance(db: AsyncSession) -> list[tuple[str, int, int, int, float]]:
    """Return per-rule AI proposal acceptance statistics.

    Prefers durable ``proposal_rule_analytics`` (survives ADR-062 flush).
    Falls back to live ``proposals`` rows when analytics are empty so
    pre-flush / pre-migration DBs keep working. Response shape is unchanged
    (ADR-060).

    Args:
        db: Active async database session.

    Returns:
        List of (rule_id, approved, rejected, pending, avg_confidence) tuples.
    """
    analytics_stmt = (
        select(
            ProposalRuleAnalytics.rule_id,
            func.sum(ProposalRuleAnalytics.accepted_count).label("approved"),
            func.sum(ProposalRuleAnalytics.declined_count).label("rejected"),
        )
        .where(
            ProposalRuleAnalytics.is_group == 0,
            ProposalRuleAnalytics.source.in_(("ai", "ai-candidate")),
        )
        .group_by(ProposalRuleAnalytics.rule_id)
        .order_by(func.sum(ProposalRuleAnalytics.accepted_count + ProposalRuleAnalytics.declined_count).desc())
    )
    analytics_rows = list((await db.execute(analytics_stmt)).all())
    if analytics_rows:
        # Pending is working-set-only; after flush it is always 0. Confidence
        # is not stored on analytics — return 0.0 (same as empty avg).
        return [
            (
                str(row[0]),
                int(row[1] or 0),
                int(row[2] or 0),
                0,
                0.0,
            )
            for row in analytics_rows
        ]

    approved_expr = case((Proposal.status == "approved", 1), else_=0)
    # Engine historically used "rejected"; ADR-062 normalizes declines to
    # "declined" on ingest. Count both so stats stay correct across eras.
    rejected_expr = case((Proposal.status.in_(("rejected", "declined")), 1), else_=0)
    pending_expr = case((Proposal.status == "pending", 1), else_=0)
    stmt = (
        select(
            Proposal.rule_id,
            func.sum(approved_expr).label("approved"),
            func.sum(rejected_expr).label("rejected"),
            func.sum(pending_expr).label("pending"),
            func.avg(Proposal.confidence).label("avg_conf"),
        )
        .where(Proposal.tier >= 2)
        .group_by(Proposal.rule_id)
        .order_by(func.count().desc())
    )
    result = await db.execute(stmt)
    return [
        (
            row[0],
            int(row[1] or 0),
            int(row[2] or 0),
            int(row[3] or 0),
            float(row[4] or 0.0),
        )
        for row in result.all()
    ]


async def update_ai_counts(
    db: AsyncSession,
    scan_id: str,
    *,
    ai_proposed: int = 0,
    ai_declined: int = 0,
    ai_accepted: int = 0,
    commit: bool = True,
) -> None:
    """Set AI proposal breakdown counts on a scan row.

    Args:
        db: Active async database session.
        scan_id: UUID of the scan to update.
        ai_proposed: Number of proposals the AI offered.
        ai_declined: Number of violations the AI could not fix.
        ai_accepted: Number of proposals the user approved.
        commit: Commit the transaction before returning.
    """
    stmt = select(Scan).where(Scan.scan_id == scan_id)
    result = await db.execute(stmt)
    scan = result.scalar_one_or_none()
    if scan is None:
        return
    scan.ai_proposed = ai_proposed
    scan.ai_declined = ai_declined
    scan.ai_accepted = ai_accepted
    if commit:
        await db.commit()


async def store_patches(
    db: AsyncSession,
    scan_id: str,
    patches: list[dict[str, str]],
    *,
    commit: bool = True,
) -> None:
    """Persist per-file diffs for a scan.

    Args:
        db: Active async database session.
        scan_id: UUID of the owning scan.
        patches: List of dicts with ``file`` and ``diff`` keys.
        commit: Commit the transaction before returning.
    """
    for p in patches:
        db.add(ScanPatch(scan_id=scan_id, file=p["file"], diff=p["diff"]))
    if commit:
        await db.commit()


async def finalize_operation_scan(
    db: AsyncSession,
    *,
    project_id: str,
    scan_id: str,
    scan_type: str,
    clone_commit: str,
    captured_patches: list[dict[str, str]],
    ai_proposed_count: int,
    ai_declined_count: int,
    ai_accepted_count: int,
) -> None:
    """Link and finalize a persisted operation scan in one transaction.

    Args:
        db: Active async database session.
        project_id: Owning project UUID.
        scan_id: Engine scan identifier.
        scan_type: ``check`` or ``remediate``.
        clone_commit: Cloned repo HEAD SHA, or empty.
        captured_patches: Per-file diffs from the session result.
        ai_proposed_count: AI proposals offered.
        ai_declined_count: AI proposals declined.
        ai_accepted_count: AI proposals accepted.
    """
    if clone_commit:
        await update_project_commit(db, project_id, clone_commit)
    await link_scan_to_project(
        db, scan_id, project_id, trigger="ui", scan_type=scan_type, source="gateway", commit=False
    )
    await update_ai_counts(
        db,
        scan_id,
        ai_proposed=ai_proposed_count,
        ai_declined=ai_declined_count,
        ai_accepted=ai_accepted_count,
        commit=False,
    )
    if captured_patches:
        existing = await db.execute(select(ScanPatch.id).where(ScanPatch.scan_id == scan_id).limit(1))
        if existing.first() is None:
            await store_patches(db, scan_id, captured_patches, commit=False)
    await update_project_health(db, project_id, commit=False)
    await db.commit()


async def get_patched_files(
    db: AsyncSession,
    scan_id: str,
) -> list[PatchedFile]:
    """Return all patched files for a scan.

    Args:
        db: Active async database session.
        scan_id: UUID of the scan.

    Returns:
        List of PatchedFile rows.
    """
    stmt = select(PatchedFile).where(PatchedFile.scan_id == scan_id).order_by(PatchedFile.path)
    result = await db.execute(stmt)
    return list(result.scalars().all())


class ScmPublishRecord(NamedTuple):
    """Outcome of recording SCM publish metadata on a scan row.

    Attributes:
        found: True if the scan row existed and was updated.
        pr_url: PR URL stored on the row after persist (existing or
            newly recorded), or ``None`` if none is stored.
    """

    found: bool
    pr_url: str | None = None


async def record_scan_scm_publish(
    db: AsyncSession,
    scan_id: str,
    *,
    branch_name: str,
    commit_sha: str,
    pr_url: str | None = None,
) -> ScmPublishRecord:
    """Record SCM publish metadata on an activity (ADR-050).

    Always stamps ``branch_name`` and ``commit_sha`` after a successful
    push (including branch-only submit). When *pr_url* is provided,
    uses a compare-and-set update (``WHERE pr_url IS NULL``) so that
    concurrent PR creates cannot both succeed, then flushes this
    scan's ephemeral proposal working set (ADR-062).

    Args:
        db: Active async database session.
        scan_id: UUID of the scan (activity).
        branch_name: Head branch that received the push.
        commit_sha: SHA of the commit pushed to the branch.
        pr_url: Web URL of the created pull request, or ``None`` for
            a branch-only submit.

    Returns:
        ``ScmPublishRecord`` with ``found`` False if the scan does not
        exist; otherwise ``found`` True and ``pr_url`` set to the
        value stored on the row (the existing URL if compare-and-set
        declined, or the newly recorded URL).
    """
    from apme_gateway.proposals.flush import flush_proposals_for_scan  # noqa: PLC0415

    stmt = (
        update(Scan)
        .where(Scan.scan_id == scan_id)
        .values(branch_name=branch_name, commit_sha=commit_sha)
        .returning(Scan.project_id, Scan.pr_url)
    )
    result = await db.execute(stmt)
    row = result.first()
    if row is None:
        await db.commit()
        return ScmPublishRecord(found=False)

    project_id = row[0] or ""
    stored_pr_url = row[1]
    if pr_url and stored_pr_url is None:
        pr_stmt = (
            update(Scan)
            .where(Scan.scan_id == scan_id, Scan.pr_url.is_(None))
            .values(pr_url=pr_url)
            .returning(Scan.pr_url)
        )
        pr_result = await db.execute(pr_stmt)
        cas_row = pr_result.first()
        if cas_row is not None:
            stored_pr_url = cas_row[0]
            # Publish flush is scan-scoped so PR on activity A cannot wipe an open
            # remediate working set on activity B for the same project.
            await flush_proposals_for_scan(db, scan_id, project_id=project_id)
        else:
            stored = await db.execute(select(Scan.pr_url).where(Scan.scan_id == scan_id))
            stored_pr_url = stored.scalar_one_or_none()

    await db.commit()
    return ScmPublishRecord(found=True, pr_url=stored_pr_url)


async def project_graph(db: AsyncSession, project_id: str) -> ScanGraph | None:
    """Return the ContentGraph JSON for a project's latest scan.

    Args:
        db: Active async database session.
        project_id: UUID of the project.

    Returns:
        ScanGraph row or None if no graph exists.
    """
    scan_id = await _latest_scan_id_for_project(db, project_id)
    if scan_id is None:
        return None
    stmt = select(ScanGraph).where(ScanGraph.scan_id == scan_id)
    result = await db.execute(stmt)
    return cast("ScanGraph | None", result.scalar_one_or_none())
