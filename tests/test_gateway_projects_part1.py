"""Unit tests for project CRUD and dashboard REST API endpoints (ADR-037)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from apme_gateway.api.operation_router import OperateRequest, initiate_operation
from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import Project, Scan, Session, Violation
from apme_gateway.operation_registry import get_operation_registry
from apme_gateway.operation_types import OperationStatus
from apme_gateway.scm.repo_url import normalize_repo_url


@pytest.fixture  # type: ignore[untyped-decorator]
async def client() -> AsyncIterator[AsyncClient]:
    """Build an async test client for the gateway app.

    Yields:
        AsyncClient: Configured HTTPX client targeting the in-process ASGI app.
    """
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _seed_project(
    *,
    project_id: str = "proj-1",
    name: str = "Test Project",
    repo_url: str = "https://github.com/test/repo.git",
    branch: str = "main",
    scm_token: str | None = None,
    add_scan: bool = False,
    scan_violations: int = 0,
) -> None:
    """Insert test project data directly into the DB.

    Args:
        project_id: Primary key for the project.
        name: Display name.
        repo_url: SCM clone URL.
        branch: Git branch.
        scm_token: Optional stored project token.
        add_scan: If True, also seed a scan and associated session.
        scan_violations: Number of violations to attach to the scan.
    """
    async with get_session() as db:
        db.add(
            Project(
                id=project_id,
                name=name,
                repo_url=repo_url,
                branch=branch,
                scm_token=scm_token,
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        if add_scan:
            db.add(Session(session_id="s-" + project_id, project_path="/tmp", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="scan-" + project_id,
                    session_id="s-" + project_id,
                    project_id=project_id,
                    project_path="/tmp/project",
                    source="gateway",
                    trigger="ui",
                    created_at="2026-03-15T12:00:00Z",
                    scan_type="check",
                    total_violations=scan_violations,
                )
            )
            if scan_violations > 0:
                for i in range(scan_violations):
                    db.add(
                        Violation(
                            scan_id="scan-" + project_id,
                            rule_id=f"L{i + 1:03d}",
                            level="error" if i % 2 == 0 else "medium",
                            message=f"violation {i + 1}",
                            file="a.yml",
                        )
                    )
        await db.commit()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_trigger_project_scan(client: AsyncClient) -> None:
    """A CI check returns IDs for polling and shares the active operation guard.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(branch="stable")
    url = "/api/v1/projects/proj-1/scans"
    with patch("apme_gateway.api.operation_router._drive_operation", autospec=True) as drive:
        response = await client.post(url)
        assert response.status_code == 202
        assert response.headers["Location"] == "/api/v1/projects/proj-1/operation"
        snapshot = (await client.get(response.headers["Location"])).json()
        assert response.json() == {key: snapshot[key] for key in ("operation_id", "scan_id")}
        assert snapshot["scan_type"] == "check"
        assert snapshot["start_request_id"] is None
        assert (await client.post(url)).status_code == 409
        assert (await client.post("/api/v1/projects/missing/scans")).status_code == 404
        drive.assert_called_once()
        assert drive.call_args.kwargs["branch"] == "stable"
        assert drive.call_args.kwargs["remediate"] is False


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_cancel_queued_operation_during_galaxy_lookup(client: AsyncClient) -> None:
    """Cancelling an accepted start also cancels its Galaxy setup.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    lookup_started = asyncio.Event()
    release_lookup = asyncio.Event()

    async def lookup() -> list[object]:
        lookup_started.set()
        await release_lookup.wait()
        return []

    url = "/api/v1/projects/proj-1/operation"
    with (
        patch("apme_gateway._galaxy_inject.load_galaxy_server_defs", side_effect=lookup),
        patch("apme_gateway.scan.driver.fetch_remote_head", autospec=True) as remote_head,
        patch("apme_gateway.scan.driver.run_project_operation", autospec=True) as scan,
    ):
        start = asyncio.create_task(client.post(url, json={"action": "check"}))
        try:
            await asyncio.wait_for(lookup_started.wait(), timeout=5)
            snapshot = (await client.get(url)).json()
            assert snapshot["status"] == "queued"
            state = get_operation_registry().get(snapshot["operation_id"])
            assert state is not None
            assert state.grpc_task is not None
            assert (await client.post(f"{url}/cancel")).json() == {"status": "cancelled"}
        finally:
            release_lookup.set()
            response = await asyncio.wait_for(start, timeout=5)
        assert response.status_code == 201
        await asyncio.wait_for(state.grpc_task, timeout=5)
        assert (await client.get(url)).json()["status"] == "cancelled"
        remote_head.assert_not_called()
        scan.assert_not_called()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "fallback,stored_token,deployment_token,expected",
    [
        (True, None, None, "request-token"),
        (True, "project-token", None, "project-token"),
        (True, None, "deployment-token", "deployment-token"),
        (False, "project-token", "deployment-token", "request-token"),
    ],
)
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_operation_uses_request_credential_without_storing_it(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    fallback: bool,
    stored_token: str | None,
    deployment_token: str | None,
    expected: str,
) -> None:
    """Prefer configured credentials for scoped fallback requests and keep explicit overrides.

    Args:
        client: Async HTTPX test client.
        monkeypatch: Isolate the deployment credential.
        fallback: Whether the request token is used after configured credentials.
        stored_token: Optional stored project credential.
        deployment_token: Optional deployment credential.
        expected: Credential accepted by the clone in this test case.
    """
    repo_url = "https://gitlab.example.test/team/./subgroup/repo.git?clone=1"
    scope_url = "https://gitlab.example.test/team/./subgroup/repo"
    monkeypatch.setenv("APME_SCM_TOKEN", deployment_token or "")
    await _seed_project(repo_url=repo_url, scm_token=stored_token)
    url = "/api/v1/projects/proj-1/operation"
    request_id = uuid4().hex
    payload = {
        "action": "check",
        "scm_token": "request-token",
        "scm_token_fallback": fallback,
        "start_request_id": request_id,
    }
    with patch("apme_gateway.api.operation_router._drive_operation", autospec=True) as drive:
        missing = await client.post(url, json=payload)
        assert missing.status_code == 422
        rejected = await client.post(
            url, json={**payload, "scm_token_repo_url": "https://gitlab.example.test/team/other"}
        )
        assert rejected.status_code == 409
        assert get_operation_registry().get_by_project("proj-1") is None
        drive.assert_not_called()
        response = await client.post(url, json={**payload, "scm_token_repo_url": scope_url})
        assert response.status_code == 201
        assert "request-token" not in response.text
        snapshot = (await client.get(url)).json()
        assert snapshot["start_request_id"] == request_id
        operation = get_operation_registry().get(response.json()["operation_id"])
        assert operation is not None
        assert operation.grpc_task is not None
        await operation.grpc_task
        drive.assert_awaited_once()
        awaited = drive.await_args
        assert awaited is not None
        assert awaited.kwargs["scm_token"] == expected
    async with get_session() as db:
        project = await q.get_project(db, "proj-1")
        assert project is not None
        assert project.scm_token == stored_token


async def test_invalid_start_does_not_echo_request_credentials(client: AsyncClient) -> None:
    """Preserve validation messages without including the operation body.

    Args:
        client: Async HTTPX test client.
    """
    response = await client.post(
        "/api/v1/projects/proj-1/operation",
        json={"scm_token": "fixture-credential", "options": {"marker": "private-input"}},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": [{"loc": ["body", "action"], "type": "missing", "msg": "Field required"}]}


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_create_project(client: AsyncClient) -> None:
    """POST /projects creates a project and returns 201.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.post(
        "/api/v1/projects",
        json={
            "name": "My Project",
            "repo_url": "https://github.com/org/repo.git",
            "branch": "develop",
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "My Project"
    assert body["repo_url"] == "https://github.com/org/repo.git"
    assert body["branch"] == "develop"
    assert body["health_score"] == 0
    assert "id" in body


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_list_projects_empty(client: AsyncClient) -> None:
    """Empty DB returns empty project list.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/projects")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 0
    assert body["items"] == []


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_list_projects(client: AsyncClient) -> None:
    """Seeded project appears in list with correct total_violations.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True, scan_violations=5)
    resp = await client.get("/api/v1/projects")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["name"] == "Test Project"
    assert body["items"][0]["total_violations"] == 5


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_get_project_detail(client: AsyncClient) -> None:
    """GET /projects/{id} returns project with scan info.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True, scan_violations=3)
    resp = await client.get("/api/v1/projects/proj-1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Test Project"
    assert body["total_violations"] == 3
    assert body["latest_scan"] is not None
    assert body["latest_scan"]["scan_id"] == "scan-proj-1"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_lookup_project_by_repo_url(client: AsyncClient) -> None:
    """GET /projects/lookup resolves a project by normalized clone URL.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(
        repo_url="https://github.com/acme-scm/amazon.aws.git",
    )
    resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://GitHub.com/acme-scm/amazon.aws"},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == "proj-1"
    assert resp.json()["repo_url"] == "https://github.com/acme-scm/amazon.aws.git"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_lookup_project_by_repo_url_not_found(client: AsyncClient) -> None:
    """GET /projects/lookup returns 404 when no project matches.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://github.com/other/repo"},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Project not found"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_lookup_project_by_repo_url_and_branch(client: AsyncClient) -> None:
    """GET /projects/lookup can disambiguate branches for the same repo URL.

    Args:
        client: Async HTTPX test client.
    """
    repo = "https://github.com/acme-scm/amazon.aws.git"
    await _seed_project(
        project_id="proj-main",
        name="amazon-main",
        repo_url=repo,
        branch="main",
    )
    await _seed_project(
        project_id="proj-backup",
        name="amazon-backup",
        repo_url=repo,
        branch="backup",
    )

    main_resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": repo, "branch": "main"},
    )
    assert main_resp.status_code == 200
    assert main_resp.json()["id"] == "proj-main"
    assert main_resp.json()["branch"] == "main"

    backup_resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": repo, "branch": "backup"},
    )
    assert backup_resp.status_code == 200
    assert backup_resp.json()["id"] == "proj-backup"
    assert backup_resp.json()["branch"] == "backup"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_create_project_populates_normalized_url(client: AsyncClient) -> None:
    """POST /projects stores the canonical URL for indexed lookup.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.post(
        "/api/v1/projects",
        json={
            "name": "Normalized Project",
            "repo_url": "https://GitHub.com/org/Repo.git",
            "branch": "main",
        },
    )
    assert resp.status_code == 201
    async with get_session() as db:
        proj = await q.resolve_project(db, resp.json()["id"])
    assert proj is not None
    assert proj.normalized_repo_url == "https://github.com/org/Repo"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_lookup_finds_indexed_row_by_variant_url(client: AsyncClient) -> None:
    """Lookup resolves variant spellings against the indexed column.

    Args:
        client: Async HTTPX test client.
    """
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Indexed Project",
            "repo_url": "https://github.com/org/repo.git",
            "branch": "main",
        },
    )
    assert created.status_code == 201
    resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://GITHUB.com/org/repo"},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == created.json()["id"]


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_normalized_url_preserves_scheme_and_port(client: AsyncClient) -> None:
    """Canonical URLs keep scheme and explicit ports; paths keep case.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.post(
        "/api/v1/projects",
        json={
            "name": "Port Project",
            "repo_url": "https://git.example.com:8443/org/Repo.git",
            "branch": "main",
            "scm_provider": "github",
        },
    )
    assert resp.status_code == 201
    async with get_session() as db:
        proj = await q.resolve_project(db, resp.json()["id"])
    assert proj is not None
    assert proj.normalized_repo_url == "https://git.example.com:8443/org/Repo"

    other = await client.post(
        "/api/v1/projects",
        json={
            "name": "Other Port Project",
            "repo_url": "https://git.example.com/org/Repo.git",
            "branch": "main",
            "scm_provider": "github",
        },
    )
    assert other.status_code == 201
    async with get_session() as db:
        other_proj = await q.resolve_project(db, other.json()["id"])
    assert other_proj is not None
    assert other_proj.normalized_repo_url != proj.normalized_repo_url


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_refreshes_normalized_url(client: AsyncClient) -> None:
    """PATCH repo_url keeps the indexed canonical URL in sync.

    Args:
        client: Async HTTPX test client.
    """
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Moving Project",
            "repo_url": "https://github.com/org/old.git",
            "branch": "main",
        },
    )
    assert created.status_code == 201
    project_id = created.json()["id"]
    patched = await client.patch(
        f"/api/v1/projects/{project_id}",
        json={"repo_url": "https://github.com/org/new.git"},
    )
    assert patched.status_code == 200
    found = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://github.com/org/new"},
    )
    assert found.status_code == 200
    assert found.json()["id"] == project_id
    gone = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://github.com/org/old"},
    )
    assert gone.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_get_project_not_found(client: AsyncClient) -> None:
    """Missing project returns 404.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/projects/missing")
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project(client: AsyncClient) -> None:
    """PATCH /projects/{id} updates fields.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.patch("/api/v1/projects/proj-1", json={"name": "Renamed"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["name"] == "Renamed"
    assert body["repo_url"] == "https://github.com/test/repo.git"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_no_fields(client: AsyncClient) -> None:
    """PATCH with empty body returns 400.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.patch("/api/v1/projects/proj-1", json={})
    assert resp.status_code == 400


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_partial_without_repo_url(client: AsyncClient) -> None:
    """PATCH without repo_url strips unset fields instead of 500ing.

    The router builds ``updates`` only from explicitly set fields, so a
    partial update that omits ``repo_url`` must never reach
    ``q.update_project`` with ``repo_url=None`` (which raises ValueError).

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.patch("/api/v1/projects/proj-1", json={"branch": "main"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["branch"] == "main"
    assert body["repo_url"] == "https://github.com/test/repo.git"


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "payload",
    [
        {"repo_url": "", "scm_provider": "github"},
        {"repo_url": "   ", "scm_provider": "github"},
        {"repo_url": "http://github.com/org/repo.git"},
        {"repo_url": "ssh://git@github.com/org/repo.git"},
        {"repo_url": "https://127.0.0.1/org/repo.git"},
    ],
)
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_rejects_blank_or_invalid_repo_url(client: AsyncClient, payload: dict[str, str]) -> None:
    """PATCH rejects blank, non-HTTPS and local repository URLs with 422.

    Args:
        client: Async HTTPX test client.
        payload: Invalid repository URL update body.
    """
    await _seed_project()
    resp = await client.patch("/api/v1/projects/proj-1", json=payload)
    assert resp.status_code == 422
    async with get_session() as db:
        proj = await q.resolve_project(db, "proj-1")
    assert proj is not None
    assert proj.repo_url == "https://github.com/test/repo.git"


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "repo_url",
    [
        "",
        "   ",
        "http://github.com/org/repo.git",
        "ssh://git@github.com/org/repo.git",
        "file:///tmp/repo.git",
        "git@github.com:org/repo.git",
        "https://127.0.0.1/org/repo.git",
    ],
)
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_create_project_rejects_invalid_repo_url(client: AsyncClient, repo_url: str) -> None:
    """POST /projects validates repository URL syntax and scheme with 422.

    Args:
        client: Async HTTPX test client.
        repo_url: Invalid repository URL.
    """
    resp = await client.post(
        "/api/v1/projects",
        json={"name": "Invalid URL Project", "repo_url": repo_url},
    )
    assert resp.status_code == 422


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_create_project_accepts_self_hosted_https_url(client: AsyncClient) -> None:
    """Self-hosted HTTPS repositories with an explicit provider remain valid.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.post(
        "/api/v1/projects",
        json={
            "name": "Self Hosted Project",
            "repo_url": "https://git.internal.example/team/repo.git",
            "scm_provider": "gitlab",
        },
    )
    assert resp.status_code == 201


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_patch_project_origin_change_clears_stored_credentials(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing repository origin drops old credentials from detail and scans.

    Args:
        client: Async HTTPX test client.
        monkeypatch: Isolate the deployment SCM credential.
    """
    monkeypatch.setenv("APME_SCM_TOKEN", "")
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Moving Credential Project",
            "repo_url": "https://github.com/org/old.git",
            "scm_token": "old-scm-secret",
            "requirements_token": "old-requirements-secret",
        },
    )
    assert created.status_code == 201
    assert created.json()["has_scm_token"] is True
    assert created.json()["has_requirements_token"] is True
    project_id = created.json()["id"]
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
        assert proj is not None
        proj.last_scanned_commit = "a" * 40
        await db.commit()

    patched = await client.patch(
        f"/api/v1/projects/{project_id}",
        json={"repo_url": "https://gitlab.com/org/new.git"},
    )
    assert patched.status_code == 200
    assert patched.json()["has_scm_token"] is False
    assert patched.json()["has_requirements_token"] is False
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
    assert proj is not None
    assert proj.repo_url == "https://gitlab.com/org/new.git"
    assert proj.scm_token is None
    assert proj.requirements_token is None

    with patch("apme_gateway.scan.driver.fetch_remote_head", new_callable=AsyncMock) as remote_head:
        detail = await client.get(f"/api/v1/projects/{project_id}")
    assert detail.status_code == 200
    remote_head.assert_awaited_once()
    assert remote_head.await_args is not None
    assert remote_head.await_args.kwargs["scm_token"] is None
    assert remote_head.await_args.args[0] == "https://gitlab.com/org/new.git"

    with patch("apme_gateway.api.operation_router._drive_operation", autospec=True) as drive:
        started = await client.post(f"/api/v1/projects/{project_id}/operation", json={"action": "check"})
        assert started.status_code == 201
        operation = get_operation_registry().get(started.json()["operation_id"])
        assert operation is not None
        assert operation.grpc_task is not None
        await operation.grpc_task
        drive.assert_awaited_once()
        assert drive.await_args is not None
        assert drive.await_args.kwargs["scm_token"] is None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_origin_check_refreshes_locked_row() -> None:
    """Origin comparison sees a concurrent move despite a cached session row."""
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="stale-project",
            name="Stale Origin Project",
            repo_url="https://github.com/org/old.git",
            scm_token="old-scm",
            requirements_token="old-requirements",
        )
        cached = await q.resolve_project(db, "stale-project")
        assert cached is not None
        async with get_session() as other:
            other_proj = await q.resolve_project(other, "stale-project")
            assert other_proj is not None
            other_proj.repo_url = "https://gitlab.com/org/new.git"
            other_proj.normalized_repo_url = normalize_repo_url(other_proj.repo_url)
            await other.commit()
        updated = await q.update_project(db, "stale-project", repo_url="https://github.com/org/moved.git")
        assert updated is not None
        assert updated.repo_url == "https://github.com/org/moved.git"
        assert updated.scm_token is None
        assert updated.requirements_token is None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_patch_project_origin_change_preserves_explicit_credentials(client: AsyncClient) -> None:
    """New credentials supplied with a repository move are retained.

    Args:
        client: Async HTTPX test client.
    """
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Recredentialed Project",
            "repo_url": "https://github.com/org/old.git",
            "scm_token": "old-scm-secret",
            "requirements_token": "old-requirements-secret",
        },
    )
    assert created.status_code == 201
    project_id = created.json()["id"]
    patched = await client.patch(
        f"/api/v1/projects/{project_id}",
        json={
            "repo_url": "https://gitlab.com/org/new.git",
            "scm_token": "new-scm-secret",
            "requirements_token": "new-requirements-secret",
        },
    )
    assert patched.status_code == 200
    assert patched.json()["has_scm_token"] is True
    assert patched.json()["has_requirements_token"] is True
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
    assert proj is not None
    assert proj.scm_token == "new-scm-secret"
    assert proj.requirements_token == "new-requirements-secret"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_patch_project_same_origin_change_preserves_credentials(client: AsyncClient) -> None:
    """Moving a repository within one origin keeps its origin-scoped tokens.

    Args:
        client: Async HTTPX test client.
    """
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Same Origin Move",
            "repo_url": "https://github.com/org/old.git",
            "scm_token": "scm-secret",
            "requirements_token": "requirements-secret",
        },
    )
    assert created.status_code == 201
    project_id = created.json()["id"]
    patched = await client.patch(
        f"/api/v1/projects/{project_id}",
        json={"repo_url": "https://github.com:443/org/new.git"},
    )
    assert patched.status_code == 200
    assert patched.json()["has_scm_token"] is True
    assert patched.json()["has_requirements_token"] is True
    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
    assert proj is not None
    assert proj.scm_token == "scm-secret"
    assert proj.requirements_token == "requirements-secret"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_not_found(client: AsyncClient) -> None:
    """PATCH on missing project returns 404.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.patch("/api/v1/projects/missing", json={"name": "x"})
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_delete_project(client: AsyncClient) -> None:
    """DELETE /projects/{id} removes the project.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.delete("/api/v1/projects/proj-1")
    assert resp.status_code == 204
    resp = await client.get("/api/v1/projects/proj-1")
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_delete_project_rejects_an_active_operation(client: AsyncClient) -> None:
    """An active operation keeps its project and history available.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    registry = get_operation_registry()
    operation_id = f"delete-guard-{uuid4().hex}"
    registry.create(
        operation_id=operation_id,
        project_id="proj-1",
        scan_id=f"scan-{uuid4().hex}",
        scan_type="check",
    )
    try:
        response = await client.delete("/api/v1/projects/proj-1")
        assert response.status_code == 409
        assert "operation is active" in response.json()["detail"]
        project_response = await client.get("/api/v1/projects/proj-1")
        assert project_response.status_code == 200
    finally:
        registry.transition(operation_id, OperationStatus.CANCELLED)


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_operation_waiting_for_project_lock_rechecks_after_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An operation queued behind deletion cannot use its stale project lookup.

    Args:
        monkeypatch: pytest fixture used to simulate deletion during lock acquisition.
    """
    await _seed_project()
    registry = get_operation_registry()

    class DeleteProjectOnLock:
        async def __aenter__(self) -> None:
            async with get_session() as db:
                await q.delete_project(db, "proj-1")

        async def __aexit__(self, *_args: object) -> None:
            return None

    monkeypatch.setattr(registry, "project_lock", lambda _project_id: DeleteProjectOnLock())
    with pytest.raises(HTTPException) as exc_info:
        await initiate_operation("proj-1", OperateRequest(action="check"))
    assert exc_info.value.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_delete_project_not_found(client: AsyncClient) -> None:
    """DELETE on missing project returns 404.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.delete("/api/v1/projects/missing")
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_scans(client: AsyncClient) -> None:
    """GET /projects/{id}/activity returns activity for the project.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True)
    resp = await client.get("/api/v1/projects/proj-1/activity")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["scan_id"] == "scan-proj-1"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_scans_not_found(client: AsyncClient) -> None:
    """GET /projects/{id}/activity returns 404 for unknown project.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/projects/missing/activity")
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_violations(client: AsyncClient) -> None:
    """GET /projects/{id}/violations returns violations from latest scan.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True, scan_violations=2)
    resp = await client.get("/api/v1/projects/proj-1/violations")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body) == 2


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_violations_empty(client: AsyncClient) -> None:
    """GET /projects/{id}/violations returns empty for project with no scans.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.get("/api/v1/projects/proj-1/violations")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_trend(client: AsyncClient) -> None:
    """GET /projects/{id}/trend returns trend data.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True)
    resp = await client.get("/api/v1/projects/proj-1/trend")
    assert resp.status_code == 200
    data = resp.json()
    assert isinstance(data, list)
    assert len(data) == 1


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_trend_uses_latest_scans_and_newest_first_order(client: AsyncClient) -> None:
    """Project summaries and trend use the most recent scans only.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    counts = [5, 10, 20, 30, 40, 35]
    timestamps = [f"2026-03-{day:02d}T12:00:00Z" for day in range(10, 16)]
    async with get_session() as db:
        db.add(Session(session_id="s-trend", project_path="/tmp", first_seen="t0", last_seen="t1"))
        for idx, (count, timestamp) in enumerate(zip(counts, timestamps, strict=True), start=1):
            db.add(
                Scan(
                    scan_id=f"scan-trend-{idx}",
                    session_id="s-trend",
                    project_id="proj-1",
                    project_path="/tmp/project",
                    source="gateway",
                    trigger="ui",
                    created_at=timestamp,
                    scan_type="check",
                    total_violations=count,
                )
            )
        await db.commit()

    listed = await client.get("/api/v1/projects")
    assert listed.status_code == 200
    item = listed.json()["items"][0]
    assert item["last_scanned_at"] == timestamps[-1]
    assert item["total_violations"] == counts[-1]
    assert item["violation_trend"] == "improving"

    detail = await client.get("/api/v1/projects/proj-1")
    assert detail.status_code == 200
    body = detail.json()
    assert body["last_scanned_at"] == timestamps[-1]
    assert body["total_violations"] == counts[-1]
    assert body["violation_trend"] == "improving"
    assert body["latest_scan"]["scan_id"] == "scan-trend-6"

    trend = await client.get("/api/v1/projects/proj-1/trend", params={"limit": 3})
    assert trend.status_code == 200
    points = trend.json()
    assert [point["scan_id"] for point in points] == ["scan-trend-6", "scan-trend-5", "scan-trend-4"]
    assert [point["created_at"] for point in points] == list(reversed(timestamps[-3:]))

    async with get_session() as db:
        recent = await q.project_trend(db, "proj-1", limit=2)
    assert [scan.scan_id for scan in recent] == ["scan-trend-6", "scan-trend-5"]


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_project_trend_not_found(client: AsyncClient) -> None:
    """GET /projects/{id}/trend returns 404 for unknown project.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/projects/missing/trend")
    assert resp.status_code == 404


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_dashboard_summary_empty(client: AsyncClient) -> None:
    """Dashboard summary works with no projects.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/dashboard/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_projects"] == 0
    assert body["total_scans"] == 0
    assert body["current_violations"] == 0
    assert body["current_fixable"] == 0
    assert body["current_ai_candidates"] == 0


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_dashboard_summary(client: AsyncClient) -> None:
    """Dashboard summary aggregates across projects.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(project_id="p1", name="Proj 1", add_scan=True, scan_violations=5)
    await _seed_project(project_id="p2", name="Proj 2", add_scan=True, scan_violations=2)
    resp = await client.get("/api/v1/dashboard/summary")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_projects"] == 2
    assert body["total_scans"] == 2
    assert body["current_violations"] == 7
    assert body["current_fixable"] == 0
    assert body["current_ai_candidates"] == 0


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_dashboard_rankings(client: AsyncClient) -> None:
    """Dashboard rankings returns ranked projects.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(project_id="p1", name="Clean", add_scan=True, scan_violations=0)
    await _seed_project(project_id="p2", name="Dirty", add_scan=True, scan_violations=10)
    resp = await client.get("/api/v1/dashboard/rankings", params={"sort_by": "health_score", "order": "desc"})
    assert resp.status_code == 200
    body = resp.json()
    assert isinstance(body, list)
    assert len(body) == 2


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_dashboard_rankings_empty(client: AsyncClient) -> None:
    """Dashboard rankings with no projects returns empty list.

    Args:
        client: Async HTTPX test client.
    """
    resp = await client.get("/api/v1/dashboard/rankings")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_get_project_by_name(client: AsyncClient) -> None:
    """GET /projects/{name} resolves by unique name.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project(add_scan=True, scan_violations=2)
    resp = await client.get("/api/v1/projects/Test Project")
    assert resp.status_code == 200
    assert resp.json()["id"] == "proj-1"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_by_name(client: AsyncClient) -> None:
    """PATCH /projects/{name} resolves by name.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.patch("/api/v1/projects/Test Project", json={"branch": "develop"})
    assert resp.status_code == 200
    assert resp.json()["branch"] == "develop"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_delete_project_by_name(client: AsyncClient) -> None:
    """DELETE /projects/{name} resolves by name.

    Args:
        client: Async HTTPX test client.
    """
    await _seed_project()
    resp = await client.delete("/api/v1/projects/Test Project")
    assert resp.status_code == 204


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_create_duplicate_name_rejected(client: AsyncClient) -> None:
    """POST /projects rejects duplicate name with 409.

    Args:
        client: Async HTTPX test client.
    """
    payload = {"name": "Unique Name", "repo_url": "https://github.com/a/b.git"}
    resp1 = await client.post("/api/v1/projects", json=payload)
    assert resp1.status_code == 201

    resp2 = await client.post("/api/v1/projects", json=payload)
    assert resp2.status_code == 409
    assert "already exists" in resp2.json()["detail"]


def test_normalize_repo_url_strips_default_ports() -> None:
    """Explicit default ports collapse to the implicit identity."""
    assert normalize_repo_url("https://host.example.com:443/org/repo.git") == "https://host.example.com/org/repo"
    assert normalize_repo_url("http://host.example.com:80/org/repo") == "http://host.example.com/org/repo"
    assert normalize_repo_url("https://host.example.com:8443/org/repo") == "https://host.example.com:8443/org/repo"
    assert normalize_repo_url("http://host.example.com:443/org/repo") == "http://host.example.com:443/org/repo"
    assert normalize_repo_url("https://host.example.com/org/repo") != ("http://host.example.com/org/repo")


def test_normalize_repo_url_strips_userinfo() -> None:
    """Userinfo never participates in project identity."""
    assert normalize_repo_url("https://user:token@host.example.com/org/repo.git") == "https://host.example.com/org/repo"


def test_normalize_repo_url_malformed_port_strips_userinfo() -> None:
    """Invalid ports still strip embedded credentials from the canonical URL."""
    assert normalize_repo_url("https://user:secret@github.com:notaport/repo.git") == "https://github.com/repo"


def test_normalize_repo_url_empty_host_strips_userinfo() -> None:
    """Malformed URLs with userinfo but no host never retain credentials."""
    assert normalize_repo_url("https://user:token@") == "https://"
    assert normalize_repo_url("https://user:token@/repo") == "https:///repo"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_lookup_collapses_default_port_variants(client: AsyncClient) -> None:
    """Lookup resolves explicit-default-port spellings to one project.

    Args:
        client: Async HTTPX test client.
    """
    created = await client.post(
        "/api/v1/projects",
        json={
            "name": "Default Port Project",
            "repo_url": "https://default-port.example.com:443/org/repo.git",
            "branch": "main",
            "scm_provider": "github",
        },
    )
    assert created.status_code == 201
    resp = await client.get(
        "/api/v1/projects/lookup",
        params={"repo_url": "https://default-port.example.com/org/repo"},
    )
    assert resp.status_code == 200
    assert resp.json()["id"] == created.json()["id"]


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_ignores_caller_normalized_url() -> None:
    """Caller-supplied normalized URL never bypasses canonical recompute."""
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="proj-spoof",
            name="Spoof Project",
            repo_url="https://github.com/org/old.git",
        )
        updated = await q.update_project(
            db,
            "proj-spoof",
            repo_url="https://github.com/org/new.git",
            normalized_repo_url="https://evil.example.com/spoof",
        )
        assert updated is not None
        assert updated.repo_url == "https://github.com/org/new.git"
        assert updated.normalized_repo_url == normalize_repo_url("https://github.com/org/new.git")


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_update_project_rejects_none_repo_url() -> None:
    """None repo_url is rejected before a NULL write."""
    async with get_session() as db:
        await q.create_project(
            db,
            project_id="proj-null",
            name="Null Project",
            repo_url="https://github.com/org/repo.git",
        )
        with pytest.raises(ValueError, match="repo_url"):
            await q.update_project(db, "proj-null", repo_url=None)


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_rejects_blank_target() -> None:
    """Whitespace-only URLs never match a legacy row."""
    async with get_session() as db:
        db.add(
            Project(
                id="proj-legacy",
                name="Legacy Project",
                repo_url="https://github.com/org/real.git",
                normalized_repo_url="",
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()
        found = await q.find_project_by_repo_url(db, "   ")
        assert found is None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_paginates_legacy_fallback() -> None:
    """Legacy fallback scans past the first bounded batch."""
    target_url = "https://github.com/org/wanted.git"
    async with get_session() as db:
        for idx in range(505):
            db.add(
                Project(
                    id=f"filler-{idx:04d}-abcd1234abcd1234abcd1234abcd12",
                    name=f"Filler {idx}",
                    repo_url=f"https://github.com/org/filler-{idx}.git",
                    normalized_repo_url="",
                    branch="main",
                    created_at="2026-03-01T00:00:00Z",
                    health_score=100,
                )
            )
        db.add(
            Project(
                id="wanted-proj-1234567890abcdef1234567890ab",
                name="Wanted Project",
                repo_url=target_url,
                normalized_repo_url="",
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()
        found = await q.find_project_by_repo_url(db, target_url)
        assert found is not None
        assert found.id == "wanted-proj-1234567890abcdef1234567890ab"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_find_project_by_repo_url_heals_legacy_row() -> None:
    """Fallback hits persist the canonical URL so the next lookup takes the primary path."""
    target_url = "https://github.com/org/healed.git"
    canonical = normalize_repo_url(target_url)
    assert canonical
    async with get_session() as db:
        db.add(
            Project(
                id="healed-proj-1234567890abcdef1234567890ab",
                name="Healed Project",
                repo_url=target_url,
                normalized_repo_url="",
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()
        found = await q.find_project_by_repo_url(db, target_url)
        assert found is not None
        assert found.id == "healed-proj-1234567890abcdef1234567890ab"

    async with get_session() as db:
        stored = await db.get(Project, "healed-proj-1234567890abcdef1234567890ab")
        assert stored is not None
        assert stored.normalized_repo_url == canonical
        second = await q.find_project_by_repo_url(db, target_url)
        assert second is not None
        assert second.id == "healed-proj-1234567890abcdef1234567890ab"
