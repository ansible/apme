"""Gateway database queries: scans domain."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import NamedTuple, cast

from sqlalchemy import case, func, or_, select, update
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
from apme_gateway.db.queries.common import LIVE_SCAN_SESSION_PREFIX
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


async def get_servable_scan_project_id(db: AsyncSession, scan_id: str) -> str | None:
    """Return the owning project id of a completed scan without loading collections.

    A live proposal stub (ADR-062 Phase 2) is treated as absent: its violation
    snapshot is not persisted yet, so serving it would present an incomplete
    scan as an empty completed result. Only ``project_id`` is selected, so the
    ownership check costs one scan row regardless of scan size.

    Args:
        db: Active async database session.
        scan_id: The UUID of the scan.

    Returns:
        The scan's project id, or None when the scan is unknown, still live,
        or not attached to a project.
    """
    stmt = select(Scan.project_id).where(
        Scan.scan_id == scan_id,
        ~Scan.session_id.startswith(LIVE_SCAN_SESSION_PREFIX),
    )
    result = await db.execute(stmt)
    return cast("str | None", result.scalar_one_or_none())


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


class ScmPublishClaim(NamedTuple):
    """Outcome of atomically claiming a scan for SCM publish (issue #617).

    Attributes:
        claimed: True when this caller holds the exclusive claim.
        reason: Why the claim was refused — ``"not_found"``,
            ``"pr_exists"``, or ``"in_progress"``; ``None`` when claimed.
        pr_url: Stored PR URL when ``reason`` is ``"pr_exists"``.
        claim_token: Unique token identifying this caller's claim; only the
            holder can renew, release, or clear it.
    """

    claimed: bool
    reason: str | None = None
    pr_url: str | None = None
    claim_token: str | None = None


#: Claims older than this are considered stale (crashed publisher) and
#: may be reclaimed by a new submit. A live submit renews its claim while
#: the SCM operation runs, so the TTL only expires abandoned claims.
SCM_CLAIM_TTL_SECONDS = 15 * 60


async def claim_scan_for_scm_publish(
    db: AsyncSession,
    scan_id: str,
    *,
    ttl_seconds: int = SCM_CLAIM_TTL_SECONDS,
) -> ScmPublishClaim:
    """Atomically claim a scan before SCM submit side effects (issue #617).

    Compare-and-sets ``scm_publish_claimed_at`` and stores a fresh
    ``scm_publish_claim_token`` so exactly one concurrent submit proceeds to
    ``create_branch`` / ``push_files`` / ``create_pull_request``. A claim left
    behind by a crashed publisher becomes reclaimable after ``ttl_seconds``;
    a live publisher renews its claim with ``renew_scan_scm_publish``.

    Args:
        db: Active async database session.
        scan_id: UUID of the scan (activity).
        ttl_seconds: Age at which an existing claim is considered stale.

    Returns:
        ``ScmPublishClaim`` describing whether this caller now holds the
        claim, and if not, why (for the matching HTTP status).
    """
    now = datetime.now(UTC)
    claim_token = uuid.uuid4().hex
    stmt = (
        update(Scan)
        .where(
            Scan.scan_id == scan_id,
            Scan.pr_url.is_(None),
            or_(
                Scan.scm_publish_claimed_at.is_(None),
                Scan.scm_publish_claimed_at < (now - timedelta(seconds=ttl_seconds)).isoformat(),
            ),
        )
        .values(scm_publish_claimed_at=now.isoformat(), scm_publish_claim_token=claim_token)
        .returning(Scan.scan_id)
    )
    result = await db.execute(stmt)
    if result.first() is not None:
        await db.commit()
        return ScmPublishClaim(claimed=True, claim_token=claim_token)
    row = (await db.execute(select(Scan.pr_url, Scan.scm_publish_claimed_at).where(Scan.scan_id == scan_id))).first()
    await db.commit()
    if row is None:
        return ScmPublishClaim(claimed=False, reason="not_found")
    stored_pr_url = row[0]
    if stored_pr_url is not None:
        return ScmPublishClaim(claimed=False, reason="pr_exists", pr_url=stored_pr_url)
    return ScmPublishClaim(claimed=False, reason="in_progress")


async def renew_scan_scm_publish(db: AsyncSession, scan_id: str, *, claim_token: str) -> bool:
    """Refresh a live SCM publish claim so a slow operation keeps ownership.

    The submit endpoint runs this periodically while ``create_branch`` /
    ``push_files`` / ``create_pull_request`` are in flight, so the claim TTL
    only expires when the publisher has actually stopped (issue #617).

    Args:
        db: Active async database session.
        scan_id: UUID of the scan (activity).
        claim_token: Token returned by the claim this caller holds.

    Returns:
        True when the caller still owns the claim; False when it was
        released or reclaimed by another submit.
    """
    stmt = (
        update(Scan)
        .where(
            Scan.scan_id == scan_id,
            Scan.pr_url.is_(None),
            Scan.scm_publish_claim_token == claim_token,
        )
        .values(scm_publish_claimed_at=datetime.now(UTC).isoformat())
        .returning(Scan.scan_id)
    )
    result = await db.execute(stmt)
    renewed = result.first() is not None
    await db.commit()
    return renewed


async def release_scan_scm_publish(db: AsyncSession, scan_id: str, *, claim_token: str) -> bool:
    """Release an SCM publish claim after failed side effects (issue #617).

    Only clears the claim held by *claim_token* while no PR URL is stored,
    so an older submit can never clear a newer owner's claim, and a
    successful publish (or one whose persistence failed after the PR was
    created) keeps blocking competing submits.

    Args:
        db: Active async database session.
        scan_id: UUID of the scan (activity).
        claim_token: Token returned by the claim this caller holds.

    Returns:
        True when this caller's claim was released; False when it was
        already gone, reclaimed, or a PR URL is stored.
    """
    stmt = (
        update(Scan)
        .where(
            Scan.scan_id == scan_id,
            Scan.pr_url.is_(None),
            Scan.scm_publish_claim_token == claim_token,
        )
        .values(scm_publish_claimed_at=None, scm_publish_claim_token=None)
        .returning(Scan.scan_id)
    )
    result = await db.execute(stmt)
    released = result.first() is not None
    await db.commit()
    return released


class ScmPublishRecord(NamedTuple):
    """Outcome of recording SCM publish metadata on a scan row.

    Attributes:
        found: True if the scan row existed.
        pr_url: PR URL stored on the row after persist (existing or
            newly recorded), or ``None`` if none is stored.
        claim_lost: True when the caller's claim token no longer owns the
            row, so no metadata, PR URL, or proposal flush was written.
    """

    found: bool
    pr_url: str | None = None
    claim_lost: bool = False


async def record_scan_scm_publish(
    db: AsyncSession,
    scan_id: str,
    *,
    branch_name: str,
    commit_sha: str,
    pr_url: str | None = None,
    claim_token: str | None = None,
) -> ScmPublishRecord:
    """Record SCM publish metadata on an activity (ADR-050).

    Stamps ``branch_name`` and ``commit_sha`` after a successful push
    (including branch-only submit). When *claim_token* is provided, only
    the current claim holder may stamp that metadata, clear the claim, or
    store the PR URL (issue #617): the token check, the metadata writes,
    and the ``pr_url`` compare-and-set (``WHERE pr_url IS NULL``) happen in
    one statement, so a submit whose claim was reclaimed writes nothing and
    cannot overwrite the newer owner's state or flush its proposals. A
    successful PR write then flushes this scan's ephemeral proposal working
    set (ADR-062).

    Args:
        db: Active async database session.
        scan_id: UUID of the scan (activity).
        branch_name: Head branch that received the push.
        commit_sha: SHA of the commit pushed to the branch.
        pr_url: Web URL of the created pull request, or ``None`` for
            a branch-only submit.
        claim_token: Token returned by the claim this caller holds, or
            ``None`` for callers outside the claim flow.

    Returns:
        ``ScmPublishRecord`` with ``found`` False if the scan does not
        exist. When the caller still owns the claim (or no token was
        supplied), ``found`` is True and ``pr_url`` is the value stored on
        the row (the existing URL if compare-and-set declined, or the newly
        recorded URL). When the claim was reclaimed, ``found`` is True and
        ``claim_lost`` is True with nothing written.
    """
    from apme_gateway.proposals.flush import flush_proposals_for_scan  # noqa: PLC0415

    row = (
        await db.execute(
            select(Scan.project_id, Scan.pr_url, Scan.scm_publish_claim_token).where(Scan.scan_id == scan_id)
        )
    ).first()
    if row is None:
        await db.commit()
        return ScmPublishRecord(found=False)

    project_id = row[0] or ""
    stored_pr_url = row[1]
    if claim_token is not None and row[2] != claim_token:
        # A newer submit reclaimed the claim: report the loss without
        # writing metadata, the PR URL, or flushing proposals.
        await db.commit()
        return ScmPublishRecord(found=True, pr_url=stored_pr_url, claim_lost=True)

    write_pr_url = bool(pr_url) and stored_pr_url is None
    record_stmt = update(Scan).where(Scan.scan_id == scan_id)
    if claim_token is not None:
        record_stmt = record_stmt.where(Scan.scm_publish_claim_token == claim_token)
    if write_pr_url:
        record_stmt = record_stmt.where(Scan.pr_url.is_(None))
    values: dict[str, object] = {
        "branch_name": branch_name,
        "commit_sha": commit_sha,
        "scm_publish_claimed_at": None,
        "scm_publish_claim_token": None,
    }
    if write_pr_url:
        values["pr_url"] = pr_url
    written = (await db.execute(record_stmt.values(**values).returning(Scan.pr_url))).first()

    if written is None:
        # The claim was reclaimed (or a PR URL was stored elsewhere) between
        # the read and the write. Re-read so the caller learns which.
        current = (
            await db.execute(select(Scan.pr_url, Scan.scm_publish_claim_token).where(Scan.scan_id == scan_id))
        ).first()
        await db.commit()
        if current is None:  # pragma: no cover - the row existed moments ago
            return ScmPublishRecord(found=False)
        current_pr_url, current_token = current
        claim_lost = claim_token is not None and current_token != claim_token
        return ScmPublishRecord(found=True, pr_url=current_pr_url, claim_lost=claim_lost)

    stored_pr_url = written[0]
    if write_pr_url:
        # Publish flush is scan-scoped so PR on activity A cannot wipe an open
        # remediate working set on activity B for the same project.
        await flush_proposals_for_scan(db, scan_id, project_id=project_id)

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
