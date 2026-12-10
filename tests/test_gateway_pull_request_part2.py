"""Unit tests for the SCM integration feature (ADR-050)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db.models import PatchedFile, Project, Scan, Session
from apme_gateway.db.queries import ScmPublishRecord
from apme_gateway.operation_registry import get_operation_registry
from apme_gateway.operation_types import OperationResult, OperationStatus
from apme_gateway.scm.base import PullRequestResult

pytestmark = pytest.mark.usefixtures("gateway_db")


@pytest.fixture  # type: ignore[untyped-decorator]
async def client() -> AsyncIterator[AsyncClient]:
    """Build an async test client for the gateway app.

    Yields:
        AsyncClient: Client bound to the ASGI app.
    """
    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _seed_project_with_remediation(
    *,
    project_id: str = "proj-1",
    scan_id: str = "scan-1",
    scm_token: str | None = None,
    scm_provider: str | None = None,
    add_patched_files: bool = True,
    pr_url: str | None = None,
) -> None:
    """Insert a project, session, scan, and optionally patched files.

    Args:
        project_id: Project UUID.
        scan_id: Scan UUID.
        scm_token: Per-project SCM token.
        scm_provider: Explicit provider type.
        add_patched_files: Whether to add PatchedFile rows.
        pr_url: Pre-existing PR URL on the scan.
    """
    async with get_session() as db:
        db.add(
            Project(
                id=project_id,
                name="test-project",
                repo_url="https://github.com/org/repo.git",
                branch="main",
                created_at="2026-01-01T00:00:00Z",
                scm_token=scm_token,
                scm_provider=scm_provider,
            )
        )
        db.add(
            Session(
                session_id="sess-1",
                project_path="/proj",
                first_seen="t0",
                last_seen="t1",
            )
        )
        db.add(
            Scan(
                scan_id=scan_id,
                session_id="sess-1",
                project_id=project_id,
                project_path="/proj",
                source="gateway",
                created_at="2026-01-01T00:00:00Z",
                scan_type="remediate",
                total_violations=5,
                auto_fixable=3,
                fixed_count=3,
                pr_url=pr_url,
            )
        )
        if add_patched_files:
            db.add(
                PatchedFile(
                    scan_id=scan_id,
                    path="playbooks/main.yml",
                    content=b"---\n- hosts: all\n  tasks: []\n",
                )
            )
            db.add(
                PatchedFile(
                    scan_id=scan_id,
                    path="roles/web/tasks/main.yml",
                    content=b"---\n- name: Install nginx\n  ansible.builtin.package:\n    name: nginx\n",
                )
            )
        await db.commit()


_MOCK_PR_RESULT = PullRequestResult(
    pr_url="https://github.com/org/repo/pull/99",
    branch_name="apme/remediate-scan-1",
    provider="github",
)


def _setup_completed_operation(
    *,
    project_id: str = "proj-1",
    scan_id: str = "scan-1",
    scan_type: str = "remediate",
    patches: list[dict[str, str]] | None = None,
) -> None:
    """Register a completed remediation operation in the registry.

    Args:
        project_id: Project UUID.
        scan_id: Scan UUID.
        scan_type: Operation type.
        patches: Patch diffs to include in the result.
    """
    registry = get_operation_registry()
    state = registry.create(
        operation_id=f"op-{scan_id}",
        project_id=project_id,
        scan_id=scan_id,
        scan_type=scan_type,
    )
    registry.transition(state.operation_id, OperationStatus.SCANNING)
    result = OperationResult(
        total_violations=5,
        fixable=3,
        remediated_count=3,
        patches=patches or [{"file": "playbooks/main.yml", "diff": "--- a\n+++ b"}],
    )
    registry.set_result(state.operation_id, result)
    registry.transition(state.operation_id, OperationStatus.COMPLETED)


class TestSubmitEndpoint:
    """Tests for POST /api/v1/projects/{id}/operation/submit."""

    async def test_success_with_pr(self, client: AsyncClient) -> None:
        """Successful submit with create_pr=true returns PR URL.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123def")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 200
        data = resp.json()
        assert data["pr_url"] == "https://github.com/org/repo/pull/99"
        assert data["commit_sha"] == "abc123def"
        assert data["provider"] == "github"
        assert data["branch_name"].startswith("apme/remediate-")

        listed = await client.get("/api/v1/activity")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["pr_url"] == "https://github.com/org/repo/pull/99"
        assert item["branch_name"] == data["branch_name"]
        assert item["commit_sha"] == "abc123def"

        detail = await client.get("/api/v1/activity/scan-1")
        assert detail.status_code == 200
        body = detail.json()
        assert body["pr_url"] == "https://github.com/org/repo/pull/99"
        assert body["branch_name"] == data["branch_name"]
        assert body["commit_sha"] == "abc123def"

    async def test_push_only_without_pr(self, client: AsyncClient) -> None:
        """Submit with create_pr=false pushes but does not open a PR.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="deadbeef")
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": False},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["pr_url"] is None
        assert data["commit_sha"] == "deadbeef"
        mock_provider.push_files.assert_called_once()
        assert mock_provider.push_files.call_args.kwargs.get("parent_commit_sha") == "parent_sha"
        mock_provider.create_pull_request.assert_not_called()

        listed = await client.get("/api/v1/activity")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert item["pr_url"] is None
        assert item["branch_name"] == data["branch_name"]
        assert item["commit_sha"] == "deadbeef"

        detail = await client.get("/api/v1/activity/scan-1")
        assert detail.status_code == 200
        body = detail.json()
        assert body["pr_url"] is None
        assert body["branch_name"] == data["branch_name"]
        assert body["commit_sha"] == "deadbeef"

    async def test_persist_miss_restores_completed(self, client: AsyncClient) -> None:
        """Live submit restores COMPLETED if the scan row is gone after push.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
            patch(
                "apme_gateway.api.operation_router.q.record_scan_scm_publish",
                new_callable=AsyncMock,
                return_value=ScmPublishRecord(found=False),
            ),
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123def")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 404
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.COMPLETED
        assert op.error == "Activity not found"

    async def test_persist_exception_restores_completed(self, client: AsyncClient) -> None:
        """Live submit restores COMPLETED if persist raises after push.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
            patch(
                "apme_gateway.api.operation_router.q.record_scan_scm_publish",
                new_callable=AsyncMock,
                side_effect=RuntimeError("db down"),
            ),
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123def")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 500
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.COMPLETED
        assert op.error == "Failed to persist SCM publish metadata"

    async def test_submit_uses_persisted_pr_url(self, client: AsyncClient) -> None:
        """Submit response and registry use the PR URL stored on the scan.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")
        _setup_completed_operation()
        stored = "https://github.com/org/repo/pull/1"

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
            patch(
                "apme_gateway.api.operation_router.q.record_scan_scm_publish",
                new_callable=AsyncMock,
                return_value=ScmPublishRecord(found=True, pr_url=stored),
            ),
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123def")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 200
        assert resp.json()["pr_url"] == stored
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.pr_url == stored

    async def test_no_operation(self, client: AsyncClient) -> None:
        """Return 404 when no operation exists for the project.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")
        resp = await client.post("/api/v1/projects/proj-1/operation/submit")
        assert resp.status_code == 404

    async def test_operation_not_completed(self, client: AsyncClient) -> None:
        """Return 409 when operation is not in completed state.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")
        registry = get_operation_registry()
        registry.create(
            operation_id="op-running",
            project_id="proj-1",
            scan_id="scan-1",
            scan_type="remediate",
        )
        registry.transition("op-running", OperationStatus.SCANNING)

        resp = await client.post("/api/v1/projects/proj-1/operation/submit")
        assert resp.status_code == 409
        assert "not 'completed'" in resp.json()["detail"]

    async def test_check_operation_rejected(self, client: AsyncClient) -> None:
        """Return 409 when operation is a check, not remediate.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")
        _setup_completed_operation(scan_type="check")

        resp = await client.post("/api/v1/projects/proj-1/operation/submit")
        assert resp.status_code == 409
        assert "remediate" in resp.json()["detail"]

    async def test_no_scm_token(self, client: AsyncClient) -> None:
        """Return 422 when no SCM token is configured.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation()
        _setup_completed_operation()

        with patch("apme_gateway.config.load_config") as mock_cfg:
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 422
        assert "No SCM token" in resp.json()["detail"]

    @pytest.mark.parametrize("project_token", [None, " \t"])  # type: ignore[untyped-decorator]
    async def test_global_token_fallback(self, client: AsyncClient, project_token: str | None) -> None:
        """Use global APME_SCM_TOKEN when the project token is blank.

        Args:
            client: Async test client.
            project_token: Project-level token to test before global fallback.
        """
        await _seed_project_with_remediation(scm_token=project_token)
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = "ghp_global_token"
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 200
        assert mock_provider.create_branch.await_args is not None
        assert mock_provider.create_branch.await_args.args[-1] == "ghp_global_token"

    async def test_custom_branch_and_title(self, client: AsyncClient) -> None:
        """Custom branch_name and title are forwarded to the provider.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="abc123")
            mock_provider.create_pull_request = AsyncMock(
                return_value=PullRequestResult(
                    pr_url="https://github.com/org/repo/pull/100",
                    branch_name="custom/branch",
                    provider="github",
                )
            )
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={
                    "branch_name": "custom/branch",
                    "title": "Custom title",
                },
            )

        assert resp.status_code == 200
        mock_provider.create_branch.assert_called_once()
        call_args = mock_provider.create_branch.call_args
        assert call_args[0][2] == "custom/branch"

    async def test_scm_provider_error_returns_502(self, client: AsyncClient) -> None:
        """Return 502 when the SCM provider raises an exception.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")
        _setup_completed_operation()

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(side_effect=RuntimeError("API down"))
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post("/api/v1/projects/proj-1/operation/submit")

        assert resp.status_code == 502
        assert "SCM provider error" in resp.json()["detail"]

    async def test_activity_id_from_db(self, client: AsyncClient) -> None:
        """Submit with activity_id loads patched files from DB.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="db_commit_sha")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1"},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["pr_url"] == "https://github.com/org/repo/pull/99"
        assert data["commit_sha"] == "db_commit_sha"

    async def test_submit_create_pr_pushes_when_branch_exists(self, client: AsyncClient) -> None:
        """Retry/submit with an existing branch still pushes patched files.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test123")

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.branch_head_sha = AsyncMock(return_value="existing_commit_sha")
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="pushed_commit_sha")
            mock_provider.create_pull_request = AsyncMock(return_value=_MOCK_PR_RESULT)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1", "create_pr": True},
            )

        assert resp.status_code == 200
        data = resp.json()
        assert data["pr_url"] == "https://github.com/org/repo/pull/99"
        assert data["commit_sha"] == "pushed_commit_sha"
        mock_provider.create_branch.assert_not_called()
        mock_provider.push_files.assert_called_once()
        assert mock_provider.push_files.call_args.kwargs.get("parent_commit_sha") == "existing_commit_sha"
        mock_provider.create_pull_request.assert_called_once()

    async def test_activity_id_wrong_project(self, client: AsyncClient) -> None:
        """Reject activity_id that does not belong to the project.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(scm_token="ghp_test")

        with patch("apme_gateway.config.load_config") as mock_cfg:
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/wrong-project/operation/submit",
                json={"activity_id": "scan-1"},
            )

        assert resp.status_code == 404
        assert "does not belong" in resp.json()["detail"]

    async def test_activity_id_no_patched_files(self, client: AsyncClient) -> None:
        """Reject activity_id when no patched files exist in DB.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(
            scm_token="ghp_test",
            add_patched_files=False,
        )

        with patch("apme_gateway.config.load_config") as mock_cfg:
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1"},
            )

        assert resp.status_code == 404
        assert "No patched files" in resp.json()["detail"]

    async def test_activity_id_check_scan_rejected(self, client: AsyncClient) -> None:
        """Reject activity_id that references a check scan (not remediate).

        Args:
            client: Async test client.
        """
        async with get_session() as db:
            db.add(
                Project(
                    id="proj-1",
                    name="test-project",
                    repo_url="https://github.com/org/repo.git",
                    branch="main",
                    created_at="2026-01-01T00:00:00Z",
                    scm_token="ghp_test",
                )
            )
            db.add(
                Session(
                    session_id="sess-1",
                    project_path="/proj",
                    first_seen="t0",
                    last_seen="t1",
                )
            )
            db.add(
                Scan(
                    scan_id="scan-check",
                    session_id="sess-1",
                    project_id="proj-1",
                    project_path="/proj",
                    source="gateway",
                    created_at="2026-01-01T00:00:00Z",
                    scan_type="check",
                    total_violations=5,
                    auto_fixable=3,
                )
            )
            await db.commit()

        with patch("apme_gateway.config.load_config") as mock_cfg:
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-check"},
            )

        assert resp.status_code == 409
        assert "remediate" in resp.json()["detail"]

    async def test_activity_id_pr_already_exists(self, client: AsyncClient) -> None:
        """Reject when activity already has a PR URL.

        Args:
            client: Async test client.
        """
        await _seed_project_with_remediation(
            scm_token="ghp_test",
            pr_url="https://github.com/org/repo/pull/1",
        )

        with patch("apme_gateway.config.load_config") as mock_cfg:
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1"},
            )

        assert resp.status_code == 409
        assert "already created" in resp.json()["detail"]


class TestProjectScmApi:
    """Tests for SCM fields in project CRUD endpoints."""

    async def test_create_with_scm_fields(self, client: AsyncClient) -> None:
        """Project creation accepts and returns SCM fields.

        Args:
            client: Async test client.
        """
        resp = await client.post(
            "/api/v1/projects",
            json={
                "name": "scm-test",
                "repo_url": "https://github.com/org/repo",
                "scm_token": "ghp_secret",
                "scm_provider": "github",
            },
        )
        assert resp.status_code == 201
        data = resp.json()
        assert data["scm_provider"] == "github"
        assert data["has_scm_token"] is True

    async def test_update_scm_token(self, client: AsyncClient) -> None:
        """Project update can set/clear SCM token.

        Args:
            client: Async test client.
        """
        create_resp = await client.post(
            "/api/v1/projects",
            json={"name": "scm-update", "repo_url": "https://github.com/org/repo"},
        )
        project_id = create_resp.json()["id"]
        assert create_resp.json()["has_scm_token"] is False

        patch_resp = await client.patch(
            f"/api/v1/projects/{project_id}",
            json={"scm_token": "ghp_new_token"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["has_scm_token"] is True

    async def test_scm_provider_normalized(self, client: AsyncClient) -> None:
        """SCM provider is stripped and lowercased on create and update.

        Args:
            client: Async test client.
        """
        resp = await client.post(
            "/api/v1/projects",
            json={
                "name": "norm-test",
                "repo_url": "https://github.com/org/repo",
                "scm_provider": "  GitHub  ",
            },
        )
        assert resp.status_code == 201
        assert resp.json()["scm_provider"] == "github"

        project_id = resp.json()["id"]
        patch_resp = await client.patch(
            f"/api/v1/projects/{project_id}",
            json={"scm_provider": " GITHUB "},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["scm_provider"] == "github"

    async def test_scm_provider_empty_clears(self, client: AsyncClient) -> None:
        """Empty string for scm_provider clears the value.

        Args:
            client: Async test client.
        """
        resp = await client.post(
            "/api/v1/projects",
            json={
                "name": "clear-provider",
                "repo_url": "https://github.com/org/repo",
                "scm_provider": "github",
            },
        )
        project_id = resp.json()["id"]

        patch_resp = await client.patch(
            f"/api/v1/projects/{project_id}",
            json={"scm_provider": ""},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["scm_provider"] is None
