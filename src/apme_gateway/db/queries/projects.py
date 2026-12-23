"""Gateway database queries: projects domain."""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from apme_gateway.db import get_in_clause_chunk_size
from apme_gateway.db.models import (
    Project,
    Scan,
    Violation,
)
from apme_gateway.db.queries.common import LIVE_SCAN_SESSION_PREFIX, compute_health_score
from apme_gateway.scm.repo_url import normalize_repo_url, repo_origin, validate_repo_url

logger = logging.getLogger("apme_gateway.db.queries")


async def create_project(
    db: AsyncSession,
    *,
    project_id: str,
    name: str,
    repo_url: str,
    branch: str = "main",
    scm_token: str | None = None,
    scm_provider: str | None = None,
    requirements_token: str | None = None,
) -> Project:
    """Insert a new project.

    Args:
        db: Active async database session.
        project_id: UUID hex for the project.
        name: Display label.
        repo_url: SCM clone URL.
        branch: Target branch.
        scm_token: Per-project SCM token (ADR-050).
        scm_provider: Explicit SCM provider type (ADR-050).
        requirements_token: Optional Git requirement credential override.

    Returns:
        The newly created Project.
    """
    repo_url = validate_repo_url(repo_url)
    now = datetime.now(tz=UTC).isoformat()
    project = Project(
        id=project_id,
        name=name,
        repo_url=repo_url,
        normalized_repo_url=normalize_repo_url(repo_url),
        branch=branch,
        created_at=now,
        requirements_token=requirements_token or None,
        scm_token=scm_token or None,
        scm_provider=scm_provider or None,
    )
    db.add(project)
    await db.commit()
    await db.refresh(project)
    return project


async def list_projects(
    db: AsyncSession,
    *,
    sort_by: str = "created_at",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
) -> list[Project]:
    """Return projects with pagination and sorting.

    Args:
        db: Active async database session.
        sort_by: Column name to sort by.
        order: ``asc`` or ``desc``.
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of Project objects.
    """
    _ALLOWED_SORT = {"created_at", "name", "health_score"}
    col_name = sort_by if sort_by in _ALLOWED_SORT else "created_at"
    col = getattr(Project, col_name)
    order_clause = col.asc() if order == "asc" else col.desc()
    stmt = select(Project).order_by(order_clause).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def _heal_project_normalized_url(project_id: str, target: str) -> None:
    """Persist canonical ``normalized_repo_url`` in an isolated write session.

    Uses a separate session so heal failures never commit or roll back the
    caller's transaction.

    Args:
        project_id: Project primary key.
        target: Canonical normalized URL to store.
    """
    from apme_gateway.db import get_session  # noqa: PLC0415

    try:
        async with get_session() as heal_db:
            await heal_db.execute(update(Project).where(Project.id == project_id).values(normalized_repo_url=target))
            await heal_db.commit()
    except Exception:
        logger.debug("find_project_by_repo_url: failed to heal normalized_repo_url", exc_info=True)


async def find_project_by_repo_url(
    db: AsyncSession,
    repo_url: str,
    branch: str | None = None,
) -> Project | None:
    """Find a project whose clone URL matches after normalization.

    Args:
        db: Active async database session.
        repo_url: Raw SCM clone URL from a portal entity or API client.
        branch: Optional branch name. When set, both URL and branch must match.

    Returns:
        Matching project, or ``None`` when no normalized URL matches.
    """
    target = normalize_repo_url(repo_url)
    if not target:
        return None
    conditions = [Project.normalized_repo_url == target]
    if branch is not None:
        conditions.append(Project.branch == branch)
    stmt = select(Project).where(*conditions).order_by(Project.id)
    result = await db.execute(stmt)
    for found in result.scalars():
        if normalize_repo_url(found.repo_url) != target:
            continue
        if found.normalized_repo_url != target:
            await _heal_project_normalized_url(found.id, target)
        return cast(Project, found)
    # Indexed normalized value may be stale — fall through to raw-url scan.
    # Legacy / stale fallback for rows written out-of-band (empty normalized
    # or normalized out of sync with ``repo_url``). Bounded batches; scheduled
    # for removal once all writers go through create_project/update_project.
    fallback = [or_(Project.normalized_repo_url == "", Project.normalized_repo_url != target)]
    if branch is not None:
        fallback.append(Project.branch == branch)
    batch_size = 500
    last_seen_id = ""
    while True:
        result = await db.execute(
            select(Project).where(*fallback, Project.id > last_seen_id).order_by(Project.id).limit(batch_size)
        )
        batch = list(result.scalars().all())
        if not batch:
            break
        for project in batch:
            if normalize_repo_url(project.repo_url) != target:
                continue
            if project.normalized_repo_url != target:
                await _heal_project_normalized_url(project.id, target)
            return cast(Project, project)
        if len(batch) < batch_size:
            break
        last_seen_id = batch[-1].id
    return None


async def get_project(db: AsyncSession, project_id: str) -> Project | None:
    """Fetch a single project with its scans eagerly loaded.

    Args:
        db: Active async database session.
        project_id: UUID of the project.

    Returns:
        Project with scans or None.
    """
    stmt = select(Project).where(Project.id == project_id).options(selectinload(Project.scans))
    result = await db.execute(stmt)
    return cast("Project | None", result.scalar_one_or_none())


async def resolve_project(db: AsyncSession, id_or_name: str, *, for_update: bool = False) -> Project | None:
    """Fetch a project by UUID or by unique name.

    Tries ``id`` first; falls back to ``name`` if no match.

    Args:
        db: Active async database session.
        id_or_name: Project UUID hex **or** unique display name.
        for_update: Lock the matching row until the transaction ends.

    Returns:
        Project with scans or None.
    """
    stmt = select(Project).where(Project.id == id_or_name).options(selectinload(Project.scans))
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(stmt)
    proj = cast("Project | None", result.scalar_one_or_none())
    if proj is not None:
        return proj
    stmt = select(Project).where(Project.name == id_or_name).options(selectinload(Project.scans))
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    result = await db.execute(stmt)
    return cast("Project | None", result.scalar_one_or_none())


async def update_project(db: AsyncSession, project_id: str, **fields: str | None) -> Project | None:
    """Partial-update a project.

    Caller-supplied ``normalized_repo_url`` is ignored; the canonical URL is
    always recomputed from ``repo_url`` when it changes. Changing ``repo_url``
    to a different origin clears stored SCM and Git requirements credentials
    unless the same update explicitly supplies replacements. The project row
    is locked and refreshed before the origin comparison so concurrent updates
    cannot leave credentials bound to a different origin.

    Args:
        db: Active async database session.
        project_id: UUID or name of the project.
        **fields: Column-value pairs to update.  ``None`` clears nullable fields.

    Returns:
        Updated Project or None if not found.

    Raises:
        ValueError: If ``repo_url`` is explicitly ``None``, invalid, or blank.
    """
    if "normalized_repo_url" in fields:
        logger.warning("update_project: ignoring caller-supplied normalized_repo_url")
        fields.pop("normalized_repo_url", None)
    new_repo_url: str | None = None
    if "repo_url" in fields:
        repo_value = fields["repo_url"]
        if repo_value is None:
            msg = "repo_url cannot be None"
            raise ValueError(msg)
        if not isinstance(repo_value, str):
            msg = "repo_url must be a string"
            raise ValueError(msg)
        new_repo_url = validate_repo_url(repo_value)
        fields["repo_url"] = new_repo_url
    project = await resolve_project(db, project_id, for_update=True)
    if project is None:
        return None
    if new_repo_url is not None and repo_origin(new_repo_url) != repo_origin(project.repo_url):
        for credential_field in ("scm_token", "requirements_token"):
            if credential_field not in fields:
                fields[credential_field] = None
    for key, value in fields.items():
        if hasattr(project, key):
            setattr(project, key, value)
    if new_repo_url is not None:
        project.normalized_repo_url = normalize_repo_url(new_repo_url)
    await db.commit()
    await db.refresh(project)
    return project


async def delete_project(db: AsyncSession, project_id: str) -> bool:
    """Delete a project and cascade to its scans.

    Args:
        db: Active async database session.
        project_id: UUID or name of the project.

    Returns:
        True if the project existed and was deleted.
    """
    project = await resolve_project(db, project_id)
    if project is None:
        return False
    await db.delete(project)
    await db.commit()
    return True


async def project_count(db: AsyncSession) -> int:
    """Return total number of projects.

    Args:
        db: Active async database session.

    Returns:
        Row count.
    """
    result = await db.execute(select(func.count()).select_from(Project))
    return int(result.scalar_one())


async def project_names(db: AsyncSession, project_ids: Sequence[str]) -> dict[str, str]:
    """Return project id → display name for the supplied project ids.

    Args:
        db: Active async database session.
        project_ids: Project ids to resolve.

    Returns:
        Mapping of existing project ids to their display names.
    """
    if not project_ids:
        return {}
    result_map: dict[str, str] = {}
    chunk_size = get_in_clause_chunk_size()
    unique_ids = list(dict.fromkeys(project_ids))
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start : start + chunk_size]
        stmt = select(Project.id, Project.name).where(Project.id.in_(chunk))
        result = await db.execute(stmt)
        result_map.update({str(pid): str(name) for pid, name in result.all()})
    return result_map


async def project_scan_counts(db: AsyncSession, project_ids: Sequence[str]) -> dict[str, int]:
    """Count scans per project in one grouped query.

    Args:
        db: Active async database session.
        project_ids: Project ids to count.

    Returns:
        Mapping of project id to total scan count; absent ids have zero scans.
    """
    if not project_ids:
        return {}
    counts: dict[str, int] = {}
    chunk_size = get_in_clause_chunk_size()
    unique_ids = list(dict.fromkeys(project_ids))
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start : start + chunk_size]
        stmt = select(Scan.project_id, func.count()).where(Scan.project_id.in_(chunk)).group_by(Scan.project_id)
        result = await db.execute(stmt)
        counts.update({str(pid): int(count) for pid, count in result.all() if pid is not None})
    return counts


async def project_scan_overview(
    db: AsyncSession,
    project_ids: Sequence[str],
    *,
    per_project: int = 2,
) -> dict[str, list[tuple[str, int]]]:
    """Return the most recent scan points for many projects at once.

    Uses a window function to rank scans per project so list endpoints do not
    issue one query per project.

    Args:
        db: Active async database session.
        project_ids: Project ids to summarize.
        per_project: Number of newest scans to return per project.

    Returns:
        Mapping of project id to newest-first ``(created_at, total_violations)``
        points. Projects without scans are omitted.
    """
    if not project_ids or per_project < 1:
        return {}
    overview: dict[str, list[tuple[str, int]]] = {}
    chunk_size = get_in_clause_chunk_size()
    unique_ids = list(dict.fromkeys(project_ids))
    for start in range(0, len(unique_ids), chunk_size):
        chunk = unique_ids[start : start + chunk_size]
        ranked = (
            select(
                Scan.project_id.label("project_id"),
                Scan.created_at.label("created_at"),
                Scan.total_violations.label("total_violations"),
                func.row_number()
                .over(
                    partition_by=Scan.project_id,
                    order_by=(Scan.created_at.desc(), Scan.scan_id.desc()),
                )
                .label("scan_rank"),
            )
            .where(Scan.project_id.in_(chunk))
            .subquery()
        )
        stmt = (
            select(ranked.c.project_id, ranked.c.created_at, ranked.c.total_violations)
            .where(ranked.c.scan_rank <= per_project)
            .order_by(ranked.c.project_id, ranked.c.scan_rank)
        )
        result = await db.execute(stmt)
        for pid, created_at, total in result.all():
            if pid is None:
                continue
            overview.setdefault(str(pid), []).append((str(created_at), int(total or 0)))
    return overview


async def project_scans(
    db: AsyncSession,
    project_id: str,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[Scan]:
    """Return scans for a project ordered by creation time.

    Args:
        db: Active async database session.
        project_id: UUID of the project.
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of Scan objects.
    """
    stmt = (
        select(Scan)
        .options(selectinload(Scan.project))
        .where(Scan.project_id == project_id)
        .order_by(Scan.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def project_scan_count(db: AsyncSession, project_id: str) -> int:
    """Return total scans for a project.

    Args:
        db: Active async database session.
        project_id: UUID of the project.

    Returns:
        Row count.
    """
    stmt = select(func.count()).select_from(Scan).where(Scan.project_id == project_id)
    result = await db.execute(stmt)
    return int(result.scalar_one())


async def project_violations(
    db: AsyncSession,
    project_id: str,
    *,
    severity: str | None = None,
    rule_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
    scan_id: str | None = None,
) -> list[Violation]:
    """Return violations for a project's scan, with optional filters.

    Uses the latest scan regardless of ``scan_type`` because both check and
    remediate runs produce a complete violation snapshot of the current project
    state (ADR-039).  After remediation the remaining violations *are* the
    current state.  Pass ``scan_id`` to pin the read to a specific completed
    run so paged consumers cannot mix scans when a newer run finishes
    mid-paging (issue #1029).  A live proposal stub is not servable: its
    snapshot may still be written.

    Args:
        db: Active async database session.
        project_id: UUID of the project.
        severity: Optional severity filter (error, warning, info).
        rule_id: Optional rule_id filter.
        limit: Maximum rows.
        offset: Rows to skip.
        scan_id: Optional UUID of the scan to read; defaults to the latest.

    Returns:
        List of Violation objects.
    """
    if scan_id is None:
        latest_scan_stmt = (
            select(Scan.scan_id).where(Scan.project_id == project_id).order_by(Scan.created_at.desc()).limit(1)
        )
        latest_result = await db.execute(latest_scan_stmt)
        latest_scan_id = latest_result.scalar_one_or_none()
        if latest_scan_id is None:
            return []
    else:
        # Ownership check so a foreign scan_id cannot read another
        # project's violations (defense in depth; routes also validate).
        # A live proposal stub has no persisted snapshot yet and is not
        # servable: its findings may still be written.
        owns = await db.execute(
            select(Scan.scan_id).where(
                Scan.scan_id == scan_id,
                Scan.project_id == project_id,
                ~Scan.session_id.startswith(LIVE_SCAN_SESSION_PREFIX),
            )
        )
        latest_scan_id = owns.scalar_one_or_none()
        if latest_scan_id is None:
            return []

    stmt = select(Violation).where(Violation.scan_id == latest_scan_id)
    if severity is not None:
        stmt = stmt.where(Violation.level == severity)
    if rule_id is not None:
        stmt = stmt.where(Violation.rule_id == rule_id)
    stmt = stmt.order_by(Violation.id).limit(limit).offset(offset)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def project_violation_count(
    db: AsyncSession,
    project_id: str,
) -> int:
    """Return the total violation count for a project's latest scan.

    Args:
        db: Active async database session.
        project_id: UUID of the project.

    Returns:
        Total violation count.
    """
    stmt = select(Scan.total_violations).where(Scan.project_id == project_id).order_by(Scan.created_at.desc()).limit(1)
    result = await db.execute(stmt)
    total = result.scalar_one_or_none()
    return int(total or 0)


async def project_severity_breakdown(
    db: AsyncSession,
    project_id: str,
) -> dict[str, int]:
    """Count violations by severity for a project's latest scan (no row limit).

    Uses the latest scan regardless of ``scan_type`` — see
    :func:`project_violations` for rationale.

    Args:
        db: Active async database session.
        project_id: UUID of the project.

    Returns:
        Dict mapping severity level to count.
    """
    latest_scan_stmt = (
        select(Scan.scan_id).where(Scan.project_id == project_id).order_by(Scan.created_at.desc()).limit(1)
    )
    latest_result = await db.execute(latest_scan_stmt)
    latest_scan_id = latest_result.scalar_one_or_none()
    if latest_scan_id is None:
        return {}

    stmt = select(Violation.level, func.count()).where(Violation.scan_id == latest_scan_id).group_by(Violation.level)
    result = await db.execute(stmt)
    return {row[0]: row[1] for row in result.all()}


async def project_trend(
    db: AsyncSession,
    project_id: str,
    *,
    limit: int = 20,
) -> list[Scan]:
    """Return the most recent scans for a project, newest first.

    Args:
        db: Active async database session.
        project_id: UUID of the project.
        limit: Maximum data points.

    Returns:
        List of the most recent Scan objects ordered by created_at descending.
    """
    stmt = (
        select(Scan)
        .where(Scan.project_id == project_id)
        .order_by(Scan.created_at.desc(), Scan.scan_id.desc())
        .limit(limit)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def link_scan_to_project(
    db: AsyncSession,
    scan_id: str,
    project_id: str,
    trigger: str = "ui",
    scan_type: str | None = None,
    source: str | None = None,
    *,
    commit: bool = True,
) -> bool:
    """Associate a scan record with a project after completion.

    Called by the project WebSocket handler once the gRPC reporting servicer
    has persisted the scan row (which defaults to ``project_id=None``).

    Args:
        db: Active async database session.
        scan_id: UUID of the scan to update.
        project_id: UUID of the owning project.
        trigger: Origin of the scan (``ui`` or ``playground``).
        scan_type: Override the scan_type (``check`` or ``remediate``).
            The engine always reports via ``ReportFixCompleted`` which
            sets ``remediate``; the gateway knows the actual intent.
        source: Override the source (``gateway``, ``ci``).
            The engine defaults to ``cli``; the gateway overrides
            to ``gateway`` for UI-initiated operations.
        commit: Commit the transaction before returning. Set ``False`` when
            composing several updates into one unit of work.

    Returns:
        True if the scan row was found and updated, False otherwise.
    """
    stmt = select(Scan).where(Scan.scan_id == scan_id)
    result = await db.execute(stmt)
    scan = result.scalar_one_or_none()
    if scan is None:
        logger.warning(
            "link_scan_to_project: scan row %s not found for project %s",
            scan_id,
            project_id,
        )
        return False
    # ADR-062: flush prior remediate working-set *before* attaching a new
    # remediate scan, so we do not delete the proposals just created for
    # ``scan_id``. Check scans must not wipe an open remediate review —
    # and must discard any proposals/stamps invented at FixCompleted
    # (engine always emits fixed_yaml "would fix" rows).
    effective_type = scan_type if scan_type is not None else scan.scan_type
    if effective_type == "remediate":
        from apme_gateway.proposals.flush import flush_proposals_for_project  # noqa: PLC0415

        # Exclude the scan being linked so live stubs that already set
        # project_id (ADR-062 Phase 2) are not deleted by flush-before-attach.
        await flush_proposals_for_project(db, project_id, exclude_scan_id=scan_id)
    elif effective_type == "check":
        from apme_gateway.proposals.flush import discard_scan_proposals  # noqa: PLC0415

        await discard_scan_proposals(db, scan_id)
    scan.project_id = project_id
    scan.trigger = trigger
    if scan_type is not None:
        scan.scan_type = scan_type
        if scan_type == "check":
            scan.fixed_count = 0
    if source is not None:
        scan.source = source
    if commit:
        await db.commit()
    return True


async def update_project_commit(db: AsyncSession, project_id: str, commit_sha: str) -> None:
    """Store the git commit SHA used in the most recent scan.

    Does **not** commit — the caller is expected to commit the enclosing
    transaction (typically together with :func:`link_scan_to_project`).

    Args:
        db: Active async database session.
        project_id: UUID of the project.
        commit_sha: 40-char hex SHA from the cloned repo HEAD.
    """
    await db.execute(Project.__table__.update().where(Project.id == project_id).values(last_scanned_commit=commit_sha))


async def update_project_health(db: AsyncSession, project_id: str, *, commit: bool = True) -> int:
    """Recompute and persist health score from the latest scan.

    Uses the latest scan regardless of ``scan_type`` — see
    :func:`project_violations` for rationale.  After remediation the
    health score should improve to reflect the project's current state.

    Args:
        db: Active async database session.
        project_id: UUID of the project.
        commit: Commit the transaction before returning.

    Returns:
        The updated health score.
    """
    latest_scan_stmt = (
        select(Scan)
        .where(Scan.project_id == project_id)
        .order_by(Scan.created_at.desc())
        .options(selectinload(Scan.violations))
        .limit(1)
    )
    result = await db.execute(latest_scan_stmt)
    latest = result.scalar_one_or_none()
    score = compute_health_score(latest.violations) if latest else 100

    await db.execute(Project.__table__.update().where(Project.id == project_id).values(health_score=score))
    if commit:
        await db.commit()
    return score


async def dashboard_summary(db: AsyncSession) -> dict[str, object]:
    """Aggregate statistics across all projects (ADR-037).

    Args:
        db: Active async database session.

    Returns:
        Dict with total_projects, total_scans, total_violations,
        current_violations, current_fixable, total_remediated (``total_fixed`` key for API),
        avg_health_score.
    """
    total_projects = await project_count(db)
    total_scans_result = await db.execute(select(func.count()).select_from(Scan).where(Scan.project_id.is_not(None)))
    total_scans = cast(int, total_scans_result.scalar_one())

    violation_result = await db.execute(
        select(func.coalesce(func.sum(Scan.total_violations), 0)).where(Scan.project_id.is_not(None))
    )
    total_violations = cast(int, violation_result.scalar_one())

    latest_scan = (
        select(
            Scan.project_id,
            func.max(Scan.created_at).label("max_created"),
        )
        .where(Scan.project_id.is_not(None))
        .group_by(Scan.project_id)
        .subquery()
    )
    current_viol_result = await db.execute(
        select(func.coalesce(func.sum(Scan.total_violations), 0)).join(
            latest_scan,
            (Scan.project_id == latest_scan.c.project_id) & (Scan.created_at == latest_scan.c.max_created),
        )
    )
    current_violations = cast(int, current_viol_result.scalar_one())

    current_fixable_result = await db.execute(
        select(func.coalesce(func.sum(Scan.auto_fixable), 0)).join(
            latest_scan,
            (Scan.project_id == latest_scan.c.project_id) & (Scan.created_at == latest_scan.c.max_created),
        )
    )
    current_fixable = cast(int, current_fixable_result.scalar_one())

    current_ai_result = await db.execute(
        select(func.coalesce(func.sum(Scan.ai_candidate), 0)).join(
            latest_scan,
            (Scan.project_id == latest_scan.c.project_id) & (Scan.created_at == latest_scan.c.max_created),
        )
    )
    current_ai_candidates = cast(int, current_ai_result.scalar_one())

    fixed_result = await db.execute(
        select(func.coalesce(func.sum(Scan.fixed_count), 0)).where(
            Scan.project_id.is_not(None), Scan.scan_type == "remediate"
        )
    )
    total_fixed = cast(int, fixed_result.scalar_one())

    avg_result = await db.execute(select(func.avg(Project.health_score)))
    avg_raw = avg_result.scalar_one()
    avg_health = round(float(avg_raw)) if avg_raw is not None else 0

    return {
        "total_projects": total_projects,
        "total_scans": total_scans,
        "total_violations": total_violations,
        "current_violations": current_violations,
        "current_fixable": current_fixable,
        "current_ai_candidates": current_ai_candidates,
        "total_fixed": total_fixed,
        "avg_health_score": avg_health,
    }


async def project_rankings(
    db: AsyncSession,
    *,
    sort_by: str = "health_score",
    order: str = "desc",
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return projects ranked by the specified metric (ADR-037).

    Args:
        db: Active async database session.
        sort_by: Ranking metric — health_score, violation_count, scan_count,
            or last_scanned_at.
        order: ``asc`` or ``desc``.
        limit: Maximum rows.

    Returns:
        List of ranking dicts with id, name, health_score, total_violations,
        scan_count, last_scanned_at, days_since_last_scan.
    """
    projects = await list_projects(db, sort_by="created_at", order="asc", limit=500, offset=0)
    project_ids = [proj.id for proj in projects]
    overview = await project_scan_overview(db, project_ids, per_project=1)
    scan_counts = await project_scan_counts(db, project_ids)

    rankings: list[dict[str, object]] = []
    now = datetime.now(tz=UTC)
    for proj in projects:
        points = overview.get(proj.id, [])
        latest = points[0] if points else None
        last_scanned = latest[0] if latest else None
        days_since: int | None = None
        if last_scanned:
            try:
                scanned_dt = datetime.fromisoformat(last_scanned)
                days_since = (now - scanned_dt).days
            except ValueError:
                days_since = None

        rankings.append(
            {
                "id": proj.id,
                "name": proj.name,
                "health_score": proj.health_score,
                "total_violations": latest[1] if latest else 0,
                "scan_count": scan_counts.get(proj.id, 0),
                "last_scanned_at": last_scanned,
                "days_since_last_scan": days_since,
            }
        )

    sort_key_map: dict[str, str] = {
        "health_score": "health_score",
        "violation_count": "total_violations",
        "scan_count": "scan_count",
        "last_scanned_at": "days_since_last_scan",
    }
    key_field = sort_key_map.get(sort_by, "health_score")
    reverse = order == "desc"

    def _sort_key(r: dict[str, object]) -> object:
        val = r.get(key_field)
        if val is None:
            return math.inf if not reverse else -math.inf
        return val

    rankings.sort(key=_sort_key, reverse=reverse)  # type: ignore[arg-type]
    return rankings[:limit]
