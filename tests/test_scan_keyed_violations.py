"""Unit tests for scan-keyed violation reads (issue #1029)."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db.models import Project, Scan, Session, Violation
from apme_gateway.db.queries import project_violations

pytestmark = pytest.mark.usefixtures("gateway_db")


@pytest.fixture  # type: ignore[untyped-decorator]
async def client() -> AsyncIterator[AsyncClient]:
    """Build an async test client for the gateway app.

    Yields:
        AsyncClient: Client bound to the ASGI app.
    """
    from httpx import ASGITransport

    app = create_app()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _seed_scan(
    project_id: str,
    scan_id: str,
    created_at: str,
    violation_suffixes: list[str],
    *,
    session_id: str | None = None,
) -> None:
    """Insert a session, scan, and violations for one project.

    Args:
        project_id: Owning project UUID.
        scan_id: Scan UUID.
        created_at: ISO timestamp (orders "latest").
        violation_suffixes: One violation per suffix, rule L{suffix}.
        session_id: Optional explicit session id.
    """
    sess = session_id or f"s-{scan_id}"
    async with get_session() as db:
        db.add(Session(session_id=sess, project_path="/tmp", first_seen="t0", last_seen="t1"))
        db.add(
            Scan(
                scan_id=scan_id,
                session_id=sess,
                project_id=project_id,
                project_path="/tmp/project",
                source="gateway",
                created_at=created_at,
                scan_type="check",
                total_violations=len(violation_suffixes),
            )
        )
        for suffix in violation_suffixes:
            db.add(
                Violation(
                    scan_id=scan_id,
                    rule_id=f"L{suffix}",
                    level="error",
                    message=f"violation {suffix}",
                    file="a.yml",
                )
            )
        await db.commit()


async def _seed_project(project_id: str) -> None:
    """Insert a project row.

    Args:
        project_id: Project UUID.
    """
    async with get_session() as db:
        db.add(
            Project(
                id=project_id,
                name=f"Project {project_id}",
                repo_url="https://github.com/test/repo.git",
                branch="main",
                created_at="2026-03-01T00:00:00Z",
                health_score=100,
            )
        )
        await db.commit()


async def test_query_pinned_scan_read() -> None:
    """project_violations pinned to a scan ignores newer scans."""
    await _seed_project("proj-1")
    await _seed_scan("proj-1", "scan-a", "2026-03-15T12:00:00Z", ["001", "002"])
    await _seed_scan("proj-1", "scan-b", "2026-03-16T12:00:00Z", ["003"])

    async with get_session() as db:
        pinned = await project_violations(db, "proj-1", scan_id="scan-a")
        latest = await project_violations(db, "proj-1")
    assert [v.rule_id for v in pinned] == ["L001", "L002"]
    assert [v.rule_id for v in latest] == ["L003"]


async def test_query_foreign_scan_returns_nothing() -> None:
    """A scan_id from another project leaks no rows."""
    await _seed_project("proj-1")
    await _seed_project("proj-2")
    await _seed_scan("proj-2", "scan-other", "2026-03-15T12:00:00Z", ["009"])
    async with get_session() as db:
        rows = await project_violations(db, "proj-1", scan_id="scan-other")
    assert rows == []


async def test_mid_paging_scan_change_race(client: AsyncClient) -> None:
    """Pages pinned to a scan stay stable when a newer scan lands mid-paging.

    Args:
        client: Async HTTP test client.
    """
    await _seed_project("proj-1")
    await _seed_scan("proj-1", "scan-a", "2026-03-15T12:00:00Z", ["001", "002"])

    # Page 1 of the pinned read.
    page1 = await client.get("/api/v1/projects/proj-1/scans/scan-a/violations?limit=1")
    assert page1.status_code == 200
    assert [row["rule_id"] for row in page1.json()] == ["L001"]
    assert page1.json()[0]["scan_id"] == "scan-a"

    # A newer scan finishes between pages.
    await _seed_scan("proj-1", "scan-b", "2026-03-16T12:00:00Z", ["003"])

    # Page 2 of the pinned read still serves scan-a's tail — not scan-b.
    page2 = await client.get("/api/v1/projects/proj-1/scans/scan-a/violations?limit=1&offset=1")
    assert page2.status_code == 200
    assert [row["rule_id"] for row in page2.json()] == ["L002"]

    # The unpinned endpoint documents the old behavior: latest scan wins.
    latest = await client.get("/api/v1/projects/proj-1/violations")
    assert [row["rule_id"] for row in latest.json()] == ["L003"]
    assert all(row["scan_id"] == "scan-b" for row in latest.json())


async def test_scan_violations_endpoint_not_found(client: AsyncClient) -> None:
    """Unknown project or scan returns 404.

    Args:
        client: Async HTTP test client.
    """
    await _seed_project("proj-1")
    await _seed_scan("proj-1", "scan-a", "2026-03-15T12:00:00Z", ["001"])
    assert (await client.get("/api/v1/projects/missing/scans/scan-a/violations")).status_code == 404
    assert (await client.get("/api/v1/projects/proj-1/scans/missing/violations")).status_code == 404


async def test_scan_violations_endpoint_rejects_foreign_scan(client: AsyncClient) -> None:
    """A scan belonging to another project returns 404, not its rows.

    Args:
        client: Async HTTP test client.
    """
    await _seed_project("proj-1")
    await _seed_project("proj-2")
    await _seed_scan("proj-2", "scan-other", "2026-03-15T12:00:00Z", ["009"])
    resp = await client.get("/api/v1/projects/proj-1/scans/scan-other/violations")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Scan not found"


async def test_scan_violations_endpoint_filters(client: AsyncClient) -> None:
    """Severity and rule filters apply within the pinned scan.

    Args:
        client: Async HTTP test client.
    """
    await _seed_project("proj-1")
    async with get_session() as db:
        db.add(Session(session_id="s-f", project_path="/tmp", first_seen="t0", last_seen="t1"))
        db.add(
            Scan(
                scan_id="scan-f",
                session_id="s-f",
                project_id="proj-1",
                project_path="/tmp/project",
                source="gateway",
                created_at="2026-03-15T12:00:00Z",
                scan_type="check",
                total_violations=2,
            )
        )
        db.add(Violation(scan_id="scan-f", rule_id="L001", level="error", message="e", file="a.yml"))
        db.add(Violation(scan_id="scan-f", rule_id="L002", level="warning", message="w", file="a.yml"))
        await db.commit()

    by_rule = await client.get("/api/v1/projects/proj-1/scans/scan-f/violations?rule_id=L002")
    assert [row["rule_id"] for row in by_rule.json()] == ["L002"]
    by_sev = await client.get("/api/v1/projects/proj-1/scans/scan-f/violations?severity=error")
    assert [row["rule_id"] for row in by_sev.json()] == ["L001"]


async def test_mcp_pins_scan_when_given(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MCP tool routes to the scan-keyed endpoint when scan_id is given.

    Args:
        monkeypatch: pytest fixture for patching the gateway call.
    """
    import apme_mcp.server as server

    calls: list[tuple[str, str]] = []

    async def fake_call(method: str, path: str, payload: object = None) -> dict[str, object]:
        calls.append((method, path))
        return {"ok": True}

    monkeypatch.setattr(server, "_call", fake_call)

    assert await server.get_project_violations("project-1", scan_id="scan-42") == {"ok": True}
    assert calls == [("GET", "/api/v1/projects/project-1/scans/scan-42/violations?limit=50&offset=0")]

    calls.clear()
    assert await server.get_project_violations("project-1") == {"ok": True}
    assert calls == [("GET", "/api/v1/projects/project-1/violations?limit=50&offset=0")]


async def test_live_stub_scan_is_not_servable() -> None:
    """A live proposal stub has no persisted snapshot and must not read as empty."""
    await _seed_project("proj-1")
    await _seed_scan("proj-1", "scan-live", "2026-03-15T12:00:00Z", [], session_id="op-scan-live")

    async with get_session() as db:
        assert await project_violations(db, "proj-1", scan_id="scan-live") == []


async def test_live_stub_scan_endpoint_returns_404(client: AsyncClient) -> None:
    """The pinned endpoint 404s until the scan's snapshot is persisted.

    Args:
        client: Async HTTP test client.
    """
    await _seed_project("proj-1")
    await _seed_scan("proj-1", "scan-live", "2026-03-15T12:00:00Z", [], session_id="op-scan-live")

    resp = await client.get("/api/v1/projects/proj-1/scans/scan-live/violations")
    assert resp.status_code == 404
    assert resp.json()["detail"] == "Scan not found"

    # ReportFixCompleted rewrites the placeholder session; the scan is then servable.
    async with get_session() as db:
        db.add(Session(session_id="s-completed", project_path="/tmp", first_seen="t0", last_seen="t2"))
        scan = (await db.execute(select(Scan).where(Scan.scan_id == "scan-live"))).scalar_one()
        scan.session_id = "s-completed"
        await db.commit()

    resp = await client.get("/api/v1/projects/proj-1/scans/scan-live/violations")
    assert resp.status_code == 200
    assert resp.json() == []
