"""Gateway router: routes_projects."""

from __future__ import annotations

import logging
import uuid
from typing import cast

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse

from apme_engine.licensing import classify_license
from apme_gateway.api.router_common import (
    _TOOLS_VERSION,
    _compute_violation_trend,
    _compute_violation_trend_from_points,
    _normalize_scm_provider,
    _parse_requirements_files,
    _require_scm_provider_for_repo,
    _to_activity_summary,
    _to_violation_detail,
)
from apme_gateway.api.schemas import (
    ActiveOperationSummary,
    CollectionDetail,
    CollectionHealthSummary,
    CollectionProjectRef,
    CollectionRefSchema,
    CollectionSummary,
    CreateProjectRequest,
    DepHealthSummary,
    PaginatedResponse,
    ProjectDependencies,
    ProjectDetail,
    ProjectSummary,
    PythonCveSummary,
    PythonPackageDetail,
    PythonPackageProjectRef,
    PythonPackageRefSchema,
    PythonPackageSummary,
    TrendPoint,
    UpdateProjectRequest,
    ViolationDetail,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import (
    GitRequirementsSettings,
)

logger = logging.getLogger(__name__)


router = APIRouter()


@router.post("/projects", status_code=201)  # type: ignore[untyped-decorator]
async def create_project(body: CreateProjectRequest) -> ProjectSummary:
    """Create a new project.

    Args:
        body: Project creation payload.

    Returns:
        Newly created project summary.

    Raises:
        HTTPException: 409 if a project with the same name already exists.
    """
    from sqlalchemy.exc import IntegrityError

    project_id = uuid.uuid4().hex
    scm_provider = _normalize_scm_provider(body.scm_provider)
    _require_scm_provider_for_repo(body.repo_url, scm_provider)
    try:
        async with get_session() as db:
            proj = await q.create_project(
                db,
                project_id=project_id,
                name=body.name,
                repo_url=body.repo_url,
                branch=body.branch,
                scm_token=body.scm_token.strip() or None if body.scm_token else None,
                scm_provider=scm_provider,
                requirements_token=body.requirements_token.strip() or None if body.requirements_token else None,
            )
    except IntegrityError:
        raise HTTPException(status_code=409, detail=f"Project named '{body.name}' already exists") from None
    return ProjectSummary(
        id=proj.id,
        name=proj.name,
        repo_url=proj.repo_url,
        branch=proj.branch,
        created_at=proj.created_at,
        health_score=proj.health_score,
        scm_provider=proj.scm_provider,
        has_requirements_token=bool(proj.requirements_token),
        has_scm_token=bool(proj.scm_token),
        last_scanned_commit=proj.last_scanned_commit,
    )


@router.get("/projects/lookup")  # type: ignore[untyped-decorator]
async def lookup_project_by_repo_url(
    repo_url: str = Query(..., min_length=1),
    branch: str | None = Query(default=None, min_length=1),
) -> ProjectDetail:
    """Resolve a project by normalized SCM clone URL.

    Used by the Backstage portal to map catalog git-repository entities to
    APME projects without fetching the full project list.

    Args:
        repo_url: HTTPS clone URL (with or without ``.git`` suffix).
        branch: Optional branch name. When provided, both URL and branch must
            match (required when one repo is registered per branch).

    Returns:
        Full project detail for the matching project.

    Raises:
        HTTPException: 404 when no project matches the normalized URL.
    """
    async with get_session() as db:
        proj = await q.find_project_by_repo_url(db, repo_url, branch=branch)
        if proj is None:
            raise HTTPException(status_code=404, detail="Project not found")
        project_id = proj.id
    return cast(ProjectDetail, await get_project_detail(project_id))


@router.get("/projects")  # type: ignore[untyped-decorator]
async def list_projects(
    sort_by: str = Query(default="created_at"),
    order: str = Query(default="desc"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PaginatedResponse:
    """List all projects with summary data.

    Args:
        sort_by: Column to sort by.
        order: Sort direction (asc or desc).
        limit: Page size.
        offset: Page offset.

    Returns:
        Paginated list of project summaries.
    """
    from apme_gateway.operation_registry import get_operation_registry
    from apme_gateway.operation_types import TERMINAL_STATUSES

    registry = get_operation_registry()

    async with get_session() as db:
        projects = await q.list_projects(
            db,
            limit=limit,
            offset=offset,
            sort_by=sort_by,
            order=order,
        )
        total = await q.project_count(db)
        project_ids = [proj.id for proj in projects]
        scan_counts = await q.project_scan_counts(db, project_ids)
        overview = await q.project_scan_overview(db, project_ids, per_project=2)
        items: list[ProjectSummary] = []
        for proj in projects:
            scan_cnt = scan_counts.get(proj.id, 0)
            points = overview.get(proj.id, [])
            last_scan_at = points[0][0] if points else None
            vt = _compute_violation_trend_from_points(points)
            violation_count = points[0][1] if points else 0

            active_op_summary = None
            op = registry.get_by_project(proj.id)
            if op is not None and op.status not in TERMINAL_STATUSES:
                active_op_summary = ActiveOperationSummary(
                    operation_id=op.operation_id,
                    status=op.status.value,
                    scan_type=op.scan_type,
                    started_at=op.started_at.isoformat(),
                )

            items.append(
                ProjectSummary(
                    id=proj.id,
                    name=proj.name,
                    repo_url=proj.repo_url,
                    branch=proj.branch,
                    created_at=proj.created_at,
                    health_score=proj.health_score,
                    total_violations=violation_count,
                    violation_trend=vt,
                    scan_count=scan_cnt,
                    last_scanned_at=last_scan_at,
                    scm_provider=proj.scm_provider,
                    has_requirements_token=bool(proj.requirements_token),
                    has_scm_token=bool(proj.scm_token),
                    last_scanned_commit=proj.last_scanned_commit,
                    active_operation=active_op_summary,
                )
            )
    return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.get("/projects/{project_id}")  # type: ignore[untyped-decorator]
async def get_project_detail(project_id: str) -> ProjectDetail:
    """Fetch a project with latest activity info.

    Performs a lightweight ``git ls-remote`` to detect whether the remote
    branch has new commits since the last scan.

    Args:
        project_id: Project UUID.

    Returns:
        Full project detail.

    Raises:
        HTTPException: 404 if project not found.
    """
    from apme_gateway.scan.driver import fetch_remote_head
    from apme_gateway.scm.tokens import select_usable_scm_token

    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        severity = await q.project_severity_breakdown(db, proj.id)
        trend = await q.project_trend(db, proj.id, limit=2)
        scan_cnt = await q.project_scan_count(db, proj.id)
        scans = await q.project_scans(db, proj.id, limit=1)
        latest = scans[0] if scans else None
        total_v = latest.total_violations if latest else 0
        latest_summary = _to_activity_summary(latest) if latest else None
        vt = _compute_violation_trend(trend)
        last_scan_at = trend[0].created_at if trend else None
        git_policy = await db.get(GitRequirementsSettings, 1)
        git_requirements_enabled = bool(git_policy and git_policy.enabled)

    has_new = False
    if proj.last_scanned_commit:
        from apme_gateway.config import load_config

        cfg = load_config()
        token = select_usable_scm_token(proj.scm_token, cfg.scm_token)
        remote_sha = await fetch_remote_head(
            proj.repo_url, proj.branch, scm_token=token, scm_provider=proj.scm_provider
        )
        if remote_sha and remote_sha != proj.last_scanned_commit:
            has_new = True

    active_op_summary = None
    try:
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import TERMINAL_STATUSES

        op = get_operation_registry().get_by_project(proj.id)
        if op is not None and op.status not in TERMINAL_STATUSES:
            active_op_summary = ActiveOperationSummary(
                operation_id=op.operation_id,
                status=op.status.value,
                scan_type=op.scan_type,
                started_at=op.started_at.isoformat(),
            )
    except (ImportError, AttributeError, KeyError):
        logger.debug("Could not resolve active operation for project %s", project_id, exc_info=True)

    return ProjectDetail(
        git_requirements_enabled=git_requirements_enabled,
        id=proj.id,
        name=proj.name,
        repo_url=proj.repo_url,
        branch=proj.branch,
        created_at=proj.created_at,
        health_score=proj.health_score,
        total_violations=total_v,
        violation_trend=vt,
        scan_count=scan_cnt,
        last_scanned_at=last_scan_at,
        scm_provider=proj.scm_provider,
        has_requirements_token=bool(proj.requirements_token),
        has_scm_token=bool(proj.scm_token),
        last_scanned_commit=proj.last_scanned_commit,
        has_new_commits=has_new,
        latest_scan=latest_summary,
        severity_breakdown=severity,
        active_operation=active_op_summary,
    )


@router.patch("/projects/{project_id}")  # type: ignore[untyped-decorator]
async def update_project(
    project_id: str,
    body: UpdateProjectRequest,
) -> ProjectSummary:
    """Update project metadata.

    Args:
        project_id: Project UUID.
        body: Fields to update.

    Returns:
        Updated project summary.

    Raises:
        HTTPException: 400 if no fields provided, 404 if not found,
            422 if the repository URL is blank or invalid.
    """
    updates: dict[str, str | None] = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.repo_url is not None:
        updates["repo_url"] = body.repo_url
    if body.branch is not None:
        updates["branch"] = body.branch
    if body.requirements_token is not None:
        updates["requirements_token"] = body.requirements_token.strip() or None
    if body.scm_token is not None:
        scm_token = body.scm_token.strip()
        updates["scm_token"] = scm_token or None
    if "scm_provider" in body.model_fields_set:
        updates["scm_provider"] = _normalize_scm_provider(body.scm_provider)
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    async with get_session() as db:
        existing = await q.resolve_project(db, project_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Project not found")
        if "repo_url" in updates or "scm_provider" in updates:
            effective_url = updates.get("repo_url", existing.repo_url)
            if effective_url is None:
                raise HTTPException(status_code=422, detail="repo_url cannot be empty or blank")
            # Use `in` — clearing scm_provider stores None and must not fall back.
            effective_provider = updates["scm_provider"] if "scm_provider" in updates else existing.scm_provider  # noqa: SIM401
            _require_scm_provider_for_repo(effective_url, effective_provider)
        proj = await q.update_project(db, project_id, **updates)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
    return ProjectSummary(
        id=proj.id,
        name=proj.name,
        repo_url=proj.repo_url,
        branch=proj.branch,
        created_at=proj.created_at,
        health_score=proj.health_score,
        scm_provider=proj.scm_provider,
        has_requirements_token=bool(proj.requirements_token),
        has_scm_token=bool(proj.scm_token),
        last_scanned_commit=proj.last_scanned_commit,
    )


@router.get("/projects/{project_id}/activity")  # type: ignore[untyped-decorator]
async def list_project_activity(
    project_id: str,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> PaginatedResponse:
    """Return activity (check/remediate runs) for a project.

    Args:
        project_id: Project UUID.
        limit: Page size.
        offset: Page offset.

    Returns:
        Paginated activity summaries.

    Raises:
        HTTPException: 404 if project not found.
    """
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        scans = await q.project_scans(db, proj.id, limit=limit, offset=offset)
        total = await q.project_scan_count(db, proj.id)
    items = [_to_activity_summary(s) for s in scans]
    return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.get("/projects/{project_id}/violations")  # type: ignore[untyped-decorator]
async def list_project_violations(
    project_id: str,
    severity: str | None = Query(default=None),
    rule_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[ViolationDetail]:
    """Return violations from the latest check run of a project.

    Args:
        project_id: Project UUID.
        severity: Optional severity filter.
        rule_id: Optional rule_id filter.
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of violation details.

    Raises:
        HTTPException: 404 if project not found.
    """
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        violations = await q.project_violations(
            db,
            proj.id,
            severity=severity,
            rule_id=rule_id,
            limit=limit,
            offset=offset,
        )
        suppressed_hashes = await q.get_suppression_hashes(
            db,
            project_id=proj.id,
            fingerprint_mode="full",
        )
        rule_only_hashes = await q.get_suppression_hashes(
            db,
            project_id=proj.id,
            fingerprint_mode="rule_only",
        )
    return [_to_violation_detail(v, suppressed_hashes, rule_only_hashes) for v in violations]


@router.get("/projects/{project_id}/scans/{scan_id}/violations")  # type: ignore[untyped-decorator]
async def list_scan_violations(
    project_id: str,
    scan_id: str,
    severity: str | None = Query(default=None),
    rule_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[ViolationDetail]:
    """Return violations pinned to one scan of a project (issue #1029).

    Unlike ``GET /projects/{id}/violations`` (always the latest scan), this
    read is stable: a newer scan finishing mid-paging cannot change the
    serving set. Each row carries its ``scan_id``.

    Args:
        project_id: Project UUID.
        scan_id: UUID of the scan (activity) to read.
        severity: Optional severity filter.
        rule_id: Optional rule_id filter.
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of violation details for the pinned scan.

    Raises:
        HTTPException: 404 if the project or scan is not found, the scan
            belongs to a different project, or the scan has not completed
            yet (a live proposal stub has no persisted findings).
    """
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        owner_id = await q.get_servable_scan_project_id(db, scan_id)
        if owner_id != proj.id:
            raise HTTPException(status_code=404, detail="Scan not found")
        violations = await q.project_violations(
            db,
            proj.id,
            severity=severity,
            rule_id=rule_id,
            limit=limit,
            offset=offset,
            scan_id=scan_id,
        )
        suppressed_hashes = await q.get_suppression_hashes(
            db,
            project_id=proj.id,
            fingerprint_mode="full",
        )
        rule_only_hashes = await q.get_suppression_hashes(
            db,
            project_id=proj.id,
            fingerprint_mode="rule_only",
        )
    return [_to_violation_detail(v, suppressed_hashes, rule_only_hashes) for v in violations]


@router.get("/projects/{project_id}/trend")  # type: ignore[untyped-decorator]
async def project_trend_endpoint(
    project_id: str,
    limit: int = Query(default=20, ge=1, le=100),
) -> list[TrendPoint]:
    """Return violation trend for a project over time.

    Args:
        project_id: Project UUID.
        limit: Max number of data points.

    Returns:
        List of trend points ordered newest-first.

    Raises:
        HTTPException: 404 if project not found.
    """
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        trend = await q.project_trend(db, proj.id, limit=limit)
    return [
        TrendPoint(
            scan_id=t.scan_id,
            created_at=t.created_at,
            total_violations=t.total_violations,
            fixable=t.auto_fixable,
            scan_type=t.scan_type,
        )
        for t in trend
    ]


@router.get("/projects/{project_id}/dependencies")  # type: ignore[untyped-decorator]
async def project_dependencies_endpoint(project_id: str) -> ProjectDependencies:
    """Return the dependency manifest for a project's latest scan.

    Args:
        project_id: Project UUID.

    Returns:
        Collections, Python packages, and ansible-core version.

    Raises:
        HTTPException: 404 if project not found.
    """
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        manifest, collections, packages = await q.project_dependencies(db, proj.id)

    return ProjectDependencies(
        ansible_core_version=manifest.ansible_core_version if manifest else "",
        collections=[
            CollectionRefSchema(
                fqcn=c.fqcn,
                version=c.version,
                source=c.source,
                license=c.license,
                supplier=c.supplier,
                repository=c.repository,
                license_status=classify_license(c.license),
            )
            for c in collections
        ],
        python_packages=[
            PythonPackageRefSchema(
                name=p.name,
                version=p.version,
                license=p.license,
                supplier=p.supplier,
                license_status=classify_license(p.license),
            )
            for p in packages
        ],
        requirements_files=_parse_requirements_files(manifest),
        dependency_tree=manifest.dependency_tree if manifest else "",
    )


@router.get("/projects/{project_id}/sbom")  # type: ignore[untyped-decorator]
async def project_sbom_endpoint(
    project_id: str,
    format: str = Query(default="cyclonedx"),
) -> JSONResponse:
    """Return an SBOM for a project's latest scan.

    Args:
        project_id: Project UUID or name.
        format: SBOM output format (currently only ``cyclonedx``).

    Returns:
        CycloneDX 1.5 JSON response.

    Raises:
        HTTPException: 400 for unsupported format, 404 if project or scan data not found.
    """
    if format not in ("cyclonedx",):
        raise HTTPException(status_code=400, detail=f"Unsupported SBOM format: {format}")

    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        manifest, collections, packages = await q.project_dependencies(db, proj.id)

    if manifest is None:
        raise HTTPException(status_code=404, detail="No scan data available")

    from apme_gateway.api.sbom import manifest_to_cyclonedx  # noqa: PLC0415

    bom = manifest_to_cyclonedx(manifest, collections, packages, tools_version=_TOOLS_VERSION)
    return JSONResponse(content=bom, media_type="application/vnd.cyclonedx+json")


@router.get("/projects/{project_id}/graph")  # type: ignore[untyped-decorator]
async def project_graph_endpoint(project_id: str) -> JSONResponse:
    """Return the ContentGraph JSON for a project's latest scan.

    The response is the raw ``ContentGraph.to_dict()`` output — nodes,
    edges, and execution_edges — ready for client-side D3/dagre rendering.

    Args:
        project_id: Project UUID or name.

    Returns:
        JSON response with graph data.

    Raises:
        HTTPException: 404 if project not found or no graph data available.
    """
    import json as _json  # noqa: PLC0415

    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        if not proj:
            raise HTTPException(status_code=404, detail="Project not found")
        graph = await q.project_graph(db, proj.id)

    if graph is None:
        raise HTTPException(status_code=404, detail="No graph data available")

    try:
        graph_content = _json.loads(graph.graph_json)
    except (_json.JSONDecodeError, TypeError) as exc:
        raise HTTPException(
            status_code=500,
            detail="Stored graph data is invalid JSON",
        ) from exc

    if not isinstance(graph_content, dict):
        raise HTTPException(
            status_code=500,
            detail="Stored graph data is not a JSON object",
        )

    return JSONResponse(content=graph_content)


@router.get("/collections")  # type: ignore[untyped-decorator]
async def list_collections(
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[CollectionSummary]:
    """Return all collections seen across projects with usage counts.

    Args:
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of collection summaries.
    """
    async with get_session() as db:
        rows = await q.all_collections(db, limit=limit, offset=offset)
    return [
        CollectionSummary(
            fqcn=str(r["fqcn"]),
            version=str(r["version"]),
            source=str(r["source"]),
            project_count=cast(int, r["project_count"]),
        )
        for r in rows
    ]


@router.get("/collections/{fqcn}")  # type: ignore[untyped-decorator]
async def get_collection_detail(fqcn: str) -> CollectionDetail:
    """Return detail for a specific collection.

    Args:
        fqcn: Fully-qualified collection name (e.g. ``community.general``).

    Returns:
        Collection detail with version list and dependent projects.

    Raises:
        HTTPException: 404 if collection not found.
    """
    async with get_session() as db:
        detail = await q.collection_detail(db, fqcn)
    if detail is None:
        raise HTTPException(status_code=404, detail="Collection not found")
    projects_list = cast(list[dict[str, object]], detail.get("projects", []))
    return CollectionDetail(
        fqcn=str(detail["fqcn"]),
        versions=cast(list[str], detail.get("versions", [])),
        source=str(detail.get("source", "unknown")),
        project_count=cast(int, detail.get("project_count", 0)),
        projects=[
            CollectionProjectRef(
                id=str(p["id"]),
                name=str(p["name"]),
                health_score=cast(int, p.get("health_score", 0)),
                collection_version=str(p.get("version", "")),
                last_scan_id=str(p.get("last_scan_id", "")),
            )
            for p in projects_list
        ],
    )


@router.get("/collections/{fqcn}/projects")  # type: ignore[untyped-decorator]
async def list_collection_projects(fqcn: str) -> list[CollectionProjectRef]:
    """Return projects that depend on a specific collection.

    Args:
        fqcn: Fully-qualified collection name.

    Returns:
        List of project references with the collection version.
    """
    async with get_session() as db:
        rows = await q.collection_projects(db, fqcn)
    return [
        CollectionProjectRef(
            id=str(r["id"]),
            name=str(r["name"]),
            health_score=cast(int, r.get("health_score", 0)),
            collection_version=str(r.get("collection_version", "")),
            last_scan_id=str(r.get("last_scan_id", "")),
        )
        for r in rows
    ]


@router.get("/python-packages")  # type: ignore[untyped-decorator]
async def list_python_packages(
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[PythonPackageSummary]:
    """Return all Python packages seen across projects with usage counts.

    Args:
        limit: Maximum rows.
        offset: Rows to skip.

    Returns:
        List of package summaries.
    """
    async with get_session() as db:
        rows = await q.all_python_packages(db, limit=limit, offset=offset)
    return [
        PythonPackageSummary(
            name=str(r["name"]),
            version=str(r["version"]),
            project_count=cast(int, r["project_count"]),
        )
        for r in rows
    ]


@router.get("/python-packages/{name}")  # type: ignore[untyped-decorator]
async def get_python_package_detail(name: str) -> PythonPackageDetail:
    """Return detail for a specific Python package.

    Args:
        name: PyPI package name.

    Returns:
        Package detail with version list and dependent projects.

    Raises:
        HTTPException: 404 if package not found.
    """
    async with get_session() as db:
        detail = await q.python_package_detail(db, name)
    if detail is None:
        raise HTTPException(status_code=404, detail="Python package not found")
    pkg_projects = cast(list[dict[str, object]], detail.get("projects", []))
    return PythonPackageDetail(
        name=str(detail["name"]),
        versions=cast(list[str], detail.get("versions", [])),
        project_count=cast(int, detail.get("project_count", 0)),
        projects=[
            PythonPackageProjectRef(
                id=str(p["id"]),
                name=str(p["name"]),
                health_score=cast(int, p.get("health_score", 0)),
                package_version=str(p.get("package_version", "")),
                last_scan_id=str(p.get("last_scan_id", "")),
            )
            for p in pkg_projects
        ],
    )


@router.get("/dep-health")  # type: ignore[untyped-decorator]
async def dep_health_summary() -> DepHealthSummary:
    """Return aggregated dependency health findings from latest scans.

    Suppressed violations (ADR-055) are excluded from counts.

    Returns:
        Summary of collection health findings and Python CVEs.
    """
    async with get_session() as db:
        excluded = await q.suppressed_violation_ids(db)
        coll_rows = await q.collection_health_counts(db, exclude_ids=excluded)
        cve_rows = await q.python_cve_counts(db, exclude_ids=excluded)
    return DepHealthSummary(
        collection_findings=[
            CollectionHealthSummary(
                fqcn=str(r["fqcn"]),
                finding_count=cast(int, r["finding_count"]),
                critical=cast(int, r.get("critical", 0)),
                error=cast(int, r.get("error", 0)),
                high=cast(int, r.get("high", 0)),
                medium=cast(int, r.get("medium", 0)),
                low=cast(int, r.get("low", 0)),
                info=cast(int, r.get("info", 0)),
            )
            for r in coll_rows
        ],
        python_cves=[
            PythonCveSummary(
                rule_id=str(r["rule_id"]),
                level=str(r["level"]),
                message=str(r["message"]),
                occurrence_count=cast(int, r["occurrence_count"]),
            )
            for r in cve_rows
        ],
        suppressed_count=len(excluded),
    )


@router.get("/projects/{project_id}/dep-health")  # type: ignore[untyped-decorator]
async def project_dep_health_summary(project_id: str) -> DepHealthSummary:
    """Return dependency health findings for a specific project.

    Args:
        project_id: UUID of the project.

    Returns:
        Summary of collection health findings and Python CVEs for this project.

    Raises:
        HTTPException: 404 if project not found.
    """
    async with get_session() as db:
        proj = await q.get_project(db, project_id)
        if proj is None:
            raise HTTPException(status_code=404, detail="Project not found")
        excluded = await q.suppressed_violation_ids(db, project_id=proj.id)
        coll_rows = await q.project_collection_health_counts(db, proj.id, exclude_ids=excluded)
        cve_rows = await q.project_python_cve_counts(db, proj.id, exclude_ids=excluded)
    return DepHealthSummary(
        collection_findings=[
            CollectionHealthSummary(
                fqcn=str(r["fqcn"]),
                finding_count=cast(int, r["finding_count"]),
                critical=cast(int, r.get("critical", 0)),
                error=cast(int, r.get("error", 0)),
                high=cast(int, r.get("high", 0)),
                medium=cast(int, r.get("medium", 0)),
                low=cast(int, r.get("low", 0)),
                info=cast(int, r.get("info", 0)),
            )
            for r in coll_rows
        ],
        python_cves=[
            PythonCveSummary(
                rule_id=str(r["rule_id"]),
                level=str(r["level"]),
                message=str(r["message"]),
                occurrence_count=cast(int, r["occurrence_count"]),
            )
            for r in cve_rows
        ],
        suppressed_count=len(excluded),
    )
