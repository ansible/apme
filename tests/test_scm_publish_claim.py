"""Unit tests for the SCM publish pre-claim (issue #617, ADR-050)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, update

from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db.models import PatchedFile, Project, Scan, Session
from apme_gateway.db.queries import (
    SCM_CLAIM_TTL_SECONDS,
    ScmPublishClaim,
    claim_scan_for_scm_publish,
    record_scan_scm_publish,
    release_scan_scm_publish,
    renew_scan_scm_publish,
)

pytestmark = pytest.mark.usefixtures("gateway_db")


async def _seed_scan(
    *,
    scan_id: str = "scan-1",
    project_id: str = "proj-1",
    pr_url: str | None = None,
) -> None:
    """Insert a project, session, remediate scan, and patched files.

    Args:
        scan_id: Scan UUID.
        project_id: Owning project UUID.
        pr_url: Pre-existing PR URL on the scan, if any.
    """
    async with get_session() as db:
        db.add(
            Project(
                id=project_id,
                name="test-project",
                repo_url="https://github.com/org/repo.git",
                branch="main",
                created_at="2026-01-01T00:00:00Z",
                scm_token="ghp_test123",
            )
        )
        db.add(Session(session_id="sess-1", project_path="/proj", first_seen="t0", last_seen="t1"))
        db.add(
            Scan(
                scan_id=scan_id,
                session_id="sess-1",
                project_id=project_id,
                project_path="/proj",
                source="gateway",
                created_at="2026-01-01T00:00:00Z",
                scan_type="remediate",
                pr_url=pr_url,
            )
        )
        db.add(PatchedFile(scan_id=scan_id, path="playbooks/main.yml", content=b"---\n[]\n"))
        await db.commit()


async def _claim(scan_id: str = "scan-1") -> ScmPublishClaim:
    """Claim a scan through a fresh session.

    Args:
        scan_id: Scan UUID to claim.

    Returns:
        Claim outcome.
    """
    async with get_session() as db:
        return await claim_scan_for_scm_publish(db, scan_id)


async def _scan_claim_state(scan_id: str = "scan-1") -> tuple[str | None, str | None, str | None]:
    """Read the stored claim and publish metadata for a scan.

    Args:
        scan_id: Scan UUID to inspect.

    Returns:
        Tuple of (claimed_at, claim_token, branch_name).
    """
    async with get_session() as db:
        row = (
            await db.execute(
                select(Scan.scm_publish_claimed_at, Scan.scm_publish_claim_token, Scan.branch_name).where(
                    Scan.scan_id == scan_id
                )
            )
        ).one()
    return row[0], row[1], row[2]


async def _seed_live_operation() -> None:
    """Create a completed remediate operation that is ready for submit."""
    from apme_gateway.operation_registry import get_operation_registry
    from apme_gateway.operation_types import OperationResult, OperationStatus

    registry = get_operation_registry()
    state = registry.create(
        operation_id="op-scan-1",
        project_id="proj-1",
        scan_id="scan-1",
        scan_type="remediate",
    )
    registry.transition(state.operation_id, OperationStatus.SCANNING)
    registry.set_result(
        state.operation_id,
        OperationResult(
            total_violations=5,
            fixable=3,
            remediated_count=3,
            patches=[{"path": "playbooks/main.yml", "content": "---\n[]\n"}],
        ),
    )
    registry.transition(state.operation_id, OperationStatus.COMPLETED)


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


class TestClaimQueries:
    """Query-level claim semantics."""

    async def test_first_claim_wins_second_reports_in_progress(self) -> None:
        """A held claim refuses a second claim with reason in_progress."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        assert first.claim_token
        assert first.reason is None

        second = await _claim()
        assert second.claimed is False
        assert second.reason == "in_progress"
        assert second.claim_token is None

    async def test_concurrent_claims_have_exactly_one_winner(self) -> None:
        """Two claims racing on separate sessions yield one winner."""
        await _seed_scan()

        async def _racing_claim() -> ScmPublishClaim:
            async with get_session() as db:
                return await claim_scan_for_scm_publish(db, "scan-1")

        outcomes = await asyncio.gather(_racing_claim(), _racing_claim())
        winners = [outcome for outcome in outcomes if outcome.claimed]
        losers = [outcome for outcome in outcomes if not outcome.claimed]
        assert len(winners) == 1
        assert winners[0].claim_token
        assert len(losers) == 1
        assert losers[0].reason == "in_progress"

    async def test_claim_refused_when_pr_exists(self) -> None:
        """A stored PR URL refuses the claim with the URL."""
        await _seed_scan(pr_url="https://github.com/org/repo/pull/7")
        result = await _claim()
        assert result.claimed is False
        assert result.reason == "pr_exists"
        assert result.pr_url == "https://github.com/org/repo/pull/7"

    async def test_claim_not_found(self) -> None:
        """An unknown scan id reports not_found."""
        result = await _claim("nope")
        assert result.claimed is False
        assert result.reason == "not_found"

    async def test_stale_claim_is_reclaimable(self) -> None:
        """A claim older than the TTL can be reclaimed."""
        await _seed_scan()
        stale = (datetime.now(UTC) - timedelta(seconds=SCM_CLAIM_TTL_SECONDS + 60)).isoformat()
        async with get_session() as db:
            await db.execute(update(Scan).where(Scan.scan_id == "scan-1").values(scm_publish_claimed_at=stale))
            await db.commit()
        result = await _claim()
        assert result.claimed is True

    async def test_fresh_claim_is_not_reclaimable(self) -> None:
        """A claim inside the TTL remains owned by its holder."""
        await _seed_scan()
        fresh = (datetime.now(UTC) - timedelta(seconds=SCM_CLAIM_TTL_SECONDS - 60)).isoformat()
        async with get_session() as db:
            await db.execute(update(Scan).where(Scan.scan_id == "scan-1").values(scm_publish_claimed_at=fresh))
            await db.commit()
        result = await _claim()
        assert result.claimed is False
        assert result.reason == "in_progress"

    async def test_release_enables_new_claim(self) -> None:
        """Releasing the owned claim lets a new claim proceed."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        async with get_session() as db:
            released = await release_scan_scm_publish(db, "scan-1", claim_token=first.claim_token or "")
        assert released is True
        assert (await _claim()).claimed is True

    async def test_release_with_wrong_token_keeps_claim(self) -> None:
        """An older submit cannot release a newer owner's claim."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        async with get_session() as db:
            released = await release_scan_scm_publish(db, "scan-1", claim_token="not-the-owner")
        assert released is False
        assert (await _claim()).reason == "in_progress"

    async def test_release_keeps_claim_when_pr_stored(self) -> None:
        """Release is a no-op once a PR URL is stored."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        async with get_session() as db:
            await db.execute(
                update(Scan).where(Scan.scan_id == "scan-1").values(pr_url="https://github.com/org/repo/pull/9")
            )
            await db.commit()
        async with get_session() as db:
            released = await release_scan_scm_publish(db, "scan-1", claim_token=first.claim_token or "")
        assert released is False
        result = await _claim()
        assert result.claimed is False
        assert result.reason == "pr_exists"

    async def test_renew_refreshes_only_owned_claim(self) -> None:
        """The owner extends the TTL; a non-owner cannot renew."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        older = (datetime.now(UTC) - timedelta(seconds=SCM_CLAIM_TTL_SECONDS - 120)).isoformat()
        async with get_session() as db:
            await db.execute(update(Scan).where(Scan.scan_id == "scan-1").values(scm_publish_claimed_at=older))
            await db.commit()

        async with get_session() as db:
            assert await renew_scan_scm_publish(db, "scan-1", claim_token="not-the-owner") is False
        claimed_at, _, _ = await _scan_claim_state()
        assert claimed_at == older

        async with get_session() as db:
            assert await renew_scan_scm_publish(db, "scan-1", claim_token=first.claim_token or "") is True
        claimed_at, _, _ = await _scan_claim_state()
        assert claimed_at != older
        assert (await _claim()).reason == "in_progress"

    async def test_record_publish_clears_claim_for_branch_only(self) -> None:
        """A branch-only submit clears the claim so a later submit works."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "scan-1",
                branch_name="apme/remediate-scan-1",
                commit_sha="deadbeef",
                claim_token=first.claim_token,
            )
        assert record.found is True
        assert record.pr_url is None
        assert (await _claim()).claimed is True

    async def test_record_with_wrong_token_does_not_clear_or_overwrite(self) -> None:
        """A stale publisher cannot clear the newer owner's claim or metadata."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        newer = "newer-owner-token"
        async with get_session() as db:
            await db.execute(
                update(Scan)
                .where(Scan.scan_id == "scan-1")
                .values(
                    scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                    scm_publish_claim_token=newer,
                )
            )
            await db.commit()

        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "scan-1",
                branch_name="stale-branch",
                commit_sha="stale-sha",
                claim_token=first.claim_token,
            )
        assert record.found is True
        assert record.claim_lost is True
        assert record.pr_url is None
        claimed_at, token, branch_name = await _scan_claim_state()
        assert claimed_at is not None
        assert token == newer
        assert branch_name is None
        assert (await _claim()).reason == "in_progress"

    async def test_record_with_wrong_token_does_not_store_pr_url_or_flush(self) -> None:
        """A stale publisher cannot store its PR URL or flush proposals."""
        await _seed_scan()
        first = await _claim()
        assert first.claimed is True
        newer = "newer-owner-token"
        async with get_session() as db:
            await db.execute(
                update(Scan)
                .where(Scan.scan_id == "scan-1")
                .values(
                    scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                    scm_publish_claim_token=newer,
                )
            )
            await db.commit()

        flush = AsyncMock()
        with patch("apme_gateway.proposals.flush.flush_proposals_for_scan", new=flush):
            async with get_session() as db:
                record = await record_scan_scm_publish(
                    db,
                    "scan-1",
                    branch_name="stale-branch",
                    commit_sha="stale-sha",
                    pr_url="https://github.com/org/repo/pull/99",
                    claim_token=first.claim_token,
                )
        assert record.found is True
        assert record.claim_lost is True
        assert record.pr_url is None
        flush.assert_not_awaited()
        async with get_session() as db:
            scan = (await db.execute(select(Scan).where(Scan.scan_id == "scan-1"))).scalar_one()
        assert scan.pr_url is None
        assert scan.branch_name is None
        assert scan.commit_sha is None
        assert scan.scm_publish_claim_token == newer


class TestSubmitEndpointClaim:
    """Router-level claim behavior on POST /operation/submit."""

    async def test_submit_409_when_publish_in_progress(self, client: AsyncClient) -> None:
        """A held claim rejects a competing submit with 409.

        Args:
            client: Async test client.
        """
        await _seed_scan()
        assert (await _claim()).claimed is True

        resp = await client.post(
            "/api/v1/projects/proj-1/operation/submit",
            json={"activity_id": "scan-1", "create_pr": False},
        )
        assert resp.status_code == 409
        assert "already in progress" in resp.json()["detail"]

    async def test_live_submit_409_leaves_operation_state_alone(self, client: AsyncClient) -> None:
        """A claim loss on a live submit does not complete the shared operation.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationResult, OperationStatus

        await _seed_scan()
        registry = get_operation_registry()
        state = registry.create(
            operation_id="op-scan-1",
            project_id="proj-1",
            scan_id="scan-1",
            scan_type="remediate",
        )
        registry.transition(state.operation_id, OperationStatus.SCANNING)
        registry.set_result(
            state.operation_id,
            OperationResult(
                total_violations=5,
                fixable=3,
                remediated_count=3,
                patches=[{"path": "playbooks/main.yml", "content": "---\n[]\n"}],
            ),
        )
        registry.transition(state.operation_id, OperationStatus.COMPLETED)

        assert (await _claim()).claimed is True

        resp = await client.post(
            "/api/v1/projects/proj-1/operation/submit",
            json={"create_pr": False},
        )
        assert resp.status_code == 409
        assert "SCM publish already in progress for this activity" in resp.json()["detail"]
        op = registry.get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.COMPLETED
        assert op.error is None

    async def test_live_submit_pr_exists_does_not_mutate_operation(self, client: AsyncClient) -> None:
        """A pr_exists claim loss surfaces the URL without changing operation state.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationResult, OperationStatus

        await _seed_scan()
        registry = get_operation_registry()
        state = registry.create(
            operation_id="op-scan-1",
            project_id="proj-1",
            scan_id="scan-1",
            scan_type="remediate",
        )
        registry.transition(state.operation_id, OperationStatus.SCANNING)
        registry.set_result(
            state.operation_id,
            OperationResult(
                total_violations=5,
                fixable=3,
                remediated_count=3,
                patches=[{"path": "playbooks/main.yml", "content": "---\n[]\n"}],
            ),
        )
        registry.transition(state.operation_id, OperationStatus.COMPLETED)
        stored = "https://github.com/org/repo/pull/42"

        with patch(
            "apme_gateway.api.operation_router.q.claim_scan_for_scm_publish",
            new=AsyncMock(return_value=ScmPublishClaim(claimed=False, reason="pr_exists", pr_url=stored)),
        ):
            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": True},
            )

        assert resp.status_code == 409
        assert stored in resp.json()["detail"]
        op = registry.get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.COMPLETED
        assert op.pr_url is None
        assert op.error is None

    async def test_submit_409_detail_when_pr_exists(self, client: AsyncClient) -> None:
        """A stored PR rejects a competing submit with the PR URL.

        Args:
            client: Async test client.
        """
        await _seed_scan(pr_url="https://github.com/org/repo/pull/3")
        resp = await client.post(
            "/api/v1/projects/proj-1/operation/submit",
            json={"activity_id": "scan-1", "create_pr": True},
        )
        assert resp.status_code == 409
        assert "https://github.com/org/repo/pull/3" in resp.json()["detail"]

    async def test_validation_failure_does_not_claim(self, client: AsyncClient) -> None:
        """A 422 raised before the claim leaves no claim behind.

        Args:
            client: Async test client.
        """
        await _seed_scan()
        async with get_session() as db:
            await db.execute(update(Project).where(Project.id == "proj-1").values(scm_token=None))
            await db.commit()

        with (
            patch("apme_gateway.config.load_config") as mock_cfg,
            patch(
                "apme_gateway.api.operation_router.q.claim_scan_for_scm_publish",
                new=AsyncMock(),
            ) as mock_claim,
        ):
            mock_cfg.return_value.scm_token = ""
            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1", "create_pr": False},
            )

        assert resp.status_code == 422
        mock_claim.assert_not_awaited()
        claimed_at, token, _ = await _scan_claim_state()
        assert claimed_at is None
        assert token is None

    async def test_submit_releases_claim_on_scm_error(self, client: AsyncClient) -> None:
        """A failed push releases the claim so a retry can proceed.

        Args:
            client: Async test client.
        """
        await _seed_scan()
        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(side_effect=RuntimeError("boom"))
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1", "create_pr": False},
            )
        assert resp.status_code == 502
        assert (await _claim()).claimed is True

    async def test_submit_success_clears_claim(self, client: AsyncClient) -> None:
        """A successful branch-only submit clears its claim.

        Args:
            client: Async test client.
        """
        await _seed_scan()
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
                json={"activity_id": "scan-1", "create_pr": False},
            )

        assert resp.status_code == 200
        assert resp.json()["commit_sha"] == "deadbeef"
        # The claim was cleared, so a follow-up submit can re-claim.
        assert (await _claim()).claimed is True

    async def test_submit_409_when_claim_reclaimed_mid_publish(self, client: AsyncClient) -> None:
        """A submit reclaimed mid-flight reports 409 and writes no metadata.

        Args:
            client: Async test client.
        """
        await _seed_scan()

        async def _reclaim_during_push(*args: object, **kwargs: object) -> str:
            """Simulate a newer submit reclaiming the claim during push_files.

            Args:
                *args: Ignored provider arguments.
                **kwargs: Ignored provider keyword arguments.

            Returns:
                str: The pushed commit SHA.
            """
            async with get_session() as db:
                await db.execute(
                    update(Scan)
                    .where(Scan.scan_id == "scan-1")
                    .values(
                        scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                        scm_publish_claim_token="newer-owner-token",
                    )
                )
                await db.commit()
            return "deadbeef"

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(side_effect=_reclaim_during_push)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"activity_id": "scan-1", "create_pr": False},
            )

        assert resp.status_code == 409
        assert "lost to a newer submit" in resp.json()["detail"]
        _, token, branch_name = await _scan_claim_state()
        assert token == "newer-owner-token"
        assert branch_name is None

    async def test_live_submit_claim_lost_mid_publish_finalizes_operation(self, client: AsyncClient) -> None:
        """A reclaimed claim leaves the live operation terminal, not SUBMITTING_PR.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationStatus

        await _seed_scan()
        await _seed_live_operation()

        async def _reclaim_during_push(*args: object, **kwargs: object) -> str:
            async with get_session() as db:
                await db.execute(
                    update(Scan)
                    .where(Scan.scan_id == "scan-1")
                    .values(
                        scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                        scm_publish_claim_token="newer-owner-token",
                    )
                )
                await db.commit()
            return "deadbeef"

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(side_effect=_reclaim_during_push)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": False},
            )

        assert resp.status_code == 409
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.COMPLETED
        assert op.error == "SCM publish is in progress under a newer submit"
        assert op.error_code == "scm_publish_in_progress"
        assert op.pr_url is None

    async def test_live_submit_claim_lost_with_stored_pr_reports_success_state(self, client: AsyncClient) -> None:
        """A stored PR URL wins over the lost claim on the live operation.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationStatus

        await _seed_scan()
        await _seed_live_operation()
        stored = "https://github.com/org/repo/pull/77"

        async def _reclaim_and_store_during_push(*args: object, **kwargs: object) -> str:
            async with get_session() as db:
                await db.execute(
                    update(Scan)
                    .where(Scan.scan_id == "scan-1")
                    .values(
                        pr_url=stored,
                        scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                        scm_publish_claim_token="newer-owner-token",
                    )
                )
                await db.commit()
            return "deadbeef"

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(side_effect=_reclaim_and_store_during_push)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": True},
            )

        assert resp.status_code == 409
        assert stored in resp.json()["detail"]
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.PR_SUBMITTED
        assert op.pr_url == stored
        assert op.error is None

    async def test_live_submit_scm_error_after_reclaim_reports_stored_pr(self, client: AsyncClient) -> None:
        """An SCM error does not mask a PR stored by a newer owner.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationStatus

        await _seed_scan()
        await _seed_live_operation()
        stored = "https://github.com/org/repo/pull/78"

        async def _reclaim_store_and_fail(*args: object, **kwargs: object) -> str:
            async with get_session() as db:
                await db.execute(
                    update(Scan)
                    .where(Scan.scan_id == "scan-1")
                    .values(
                        pr_url=stored,
                        scm_publish_claimed_at=datetime.now(UTC).isoformat(),
                        scm_publish_claim_token="newer-owner-token",
                    )
                )
                await db.commit()
            raise RuntimeError("boom")

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(side_effect=_reclaim_store_and_fail)
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": True},
            )

        assert resp.status_code == 409
        assert stored in resp.json()["detail"]
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.PR_SUBMITTED
        assert op.pr_url == stored
        assert op.error is None

    async def test_live_submit_persist_error_after_reclaim_reports_stored_pr(self, client: AsyncClient) -> None:
        """A persistence error does not mask a PR stored by a newer owner.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationStatus

        await _seed_scan()
        await _seed_live_operation()
        stored = "https://github.com/org/repo/pull/79"

        async def _store_then_fail(*args: object, **kwargs: object) -> None:
            async with get_session() as db:
                await db.execute(
                    update(Scan)
                    .where(Scan.scan_id == "scan-1")
                    .values(pr_url=stored, scm_publish_claim_token="newer-owner-token")
                )
                await db.commit()
            raise RuntimeError("db down")

        with (
            patch(
                "apme_gateway.api.operation_router.q.record_scan_scm_publish",
                new=AsyncMock(side_effect=_store_then_fail),
            ),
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

        assert resp.status_code == 409
        assert stored in resp.json()["detail"]
        op = get_operation_registry().get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.PR_SUBMITTED
        assert op.pr_url == stored
        assert op.error is None

    async def test_live_submit_retry_clears_previous_error(self, client: AsyncClient) -> None:
        """A successful retry clears the error left by an earlier submit.

        Args:
            client: Async test client.
        """
        from apme_gateway.operation_registry import get_operation_registry
        from apme_gateway.operation_types import OperationStatus
        from apme_gateway.scm.base import PullRequestResult

        await _seed_scan()
        await _seed_live_operation()
        registry = get_operation_registry()
        registry.transition(
            "op-scan-1",
            OperationStatus.COMPLETED,
            error="SCM publish is in progress under a newer submit",
            error_code="scm_publish_in_progress",
        )
        pr_url = "https://github.com/org/repo/pull/80"

        with (
            patch("apme_gateway.scm.get_provider") as mock_get,
            patch("apme_gateway.config.load_config") as mock_cfg,
        ):
            mock_provider = AsyncMock()
            mock_provider.create_branch = AsyncMock(return_value="parent_sha")
            mock_provider.push_files = AsyncMock(return_value="deadbeef")
            mock_provider.create_pull_request = AsyncMock(
                return_value=PullRequestResult(
                    pr_url=pr_url,
                    branch_name="apme/remediate-scan-1",
                    provider="github",
                )
            )
            mock_get.return_value = mock_provider
            mock_cfg.return_value.scm_token = ""
            mock_cfg.return_value.github_api_url = "https://api.github.com"

            resp = await client.post(
                "/api/v1/projects/proj-1/operation/submit",
                json={"create_pr": True},
            )

        assert resp.status_code == 200
        op = registry.get_by_project("proj-1")
        assert op is not None
        assert op.status == OperationStatus.PR_SUBMITTED
        assert op.pr_url == pr_url
        assert op.error is None
        assert op.error_code is None

    async def test_heartbeat_retries_transient_renewal_error(self) -> None:
        """A transient renewal failure does not stop the claim heartbeat."""
        from apme_gateway.api import operation_router as router_mod

        renew = AsyncMock(side_effect=[RuntimeError("transient"), False])
        with (
            patch("asyncio.sleep", new=AsyncMock()),
            patch("apme_gateway.api.operation_router.q.renew_scan_scm_publish", new=renew),
        ):
            await router_mod._renew_scm_publish_claim("scan-1", "token")
        # First renewal raised and was retried; the second reported the claim lost.
        assert renew.await_count == 2
