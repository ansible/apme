"""Unit tests for the gateway database layer and query functions."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from apme_gateway.db import close_db, get_engine, get_session, init_db, reset_db
from apme_gateway.db import queries as q
from apme_gateway.db.models import Project, Proposal, Scan, ScanLog, Session, Violation

pytestmark = pytest.mark.usefixtures("gateway_db")


async def _seed_session(session_id: str = "abc123", project_path: str = "/proj") -> None:
    """Insert a test session row.

    Args:
        session_id: Session hash.
        project_path: Project root.
    """
    async with get_session() as db:
        db.add(Session(session_id=session_id, project_path=project_path, first_seen="t0", last_seen="t0"))
        await db.commit()


async def _seed_scan(
    scan_id: str = "scan-1",
    session_id: str = "abc123",
    project_path: str = "/proj",
    scan_type: str = "check",
) -> None:
    """Insert a test scan row (requires session to exist).

    Args:
        scan_id: Scan UUID.
        session_id: Owning session.
        project_path: Project root.
        scan_type: Either "check" or "remediate".
    """
    async with get_session() as db:
        db.add(
            Scan(
                scan_id=scan_id,
                session_id=session_id,
                project_path=project_path,
                source="cli",
                created_at="2026-01-01T00:00:00Z",
                scan_type=scan_type,
                total_violations=3,
                auto_fixable=1,
                ai_candidate=1,
                manual_review=1,
            )
        )
        await db.commit()


async def test_list_sessions_empty() -> None:
    """Listing sessions on empty DB returns empty list."""
    async with get_session() as db:
        result = await q.list_sessions(db)
    assert result == []


async def test_list_sessions_returns_rows() -> None:
    """Seeded session appears in list."""
    await _seed_session()
    async with get_session() as db:
        result = await q.list_sessions(db)
    assert len(result) == 1
    assert result[0].session_id == "abc123"


async def test_get_session_not_found() -> None:
    """Missing session returns None."""
    async with get_session() as db:
        result = await q.get_session(db, "missing")
    assert result is None


async def test_get_session_with_scans() -> None:
    """Session detail eagerly loads scans."""
    await _seed_session()
    await _seed_scan()
    async with get_session() as db:
        result = await q.get_session(db, "abc123")
    assert result is not None
    assert len(result.scans) == 1


async def test_list_scans_filter_by_session() -> None:
    """Scans filter by session_id."""
    await _seed_session("s1", "/a")
    await _seed_session("s2", "/b")
    await _seed_scan("scan-1", "s1")
    await _seed_scan("scan-2", "s2")
    async with get_session() as db:
        result = await q.list_scans(db, session_id="s1")
    assert len(result) == 1
    assert result[0].scan_id == "scan-1"


async def test_get_scan_detail() -> None:
    """Scan detail loads violations and logs."""
    await _seed_session()
    await _seed_scan()
    async with get_session() as db:
        db.add(Violation(scan_id="scan-1", rule_id="L001", level="error", message="bad", file="a.yml"))
        db.add(ScanLog(scan_id="scan-1", message="starting", phase="engine"))
        await db.commit()
    async with get_session() as db:
        scan = await q.get_scan(db, "scan-1")
    assert scan is not None
    assert len(scan.violations) == 1
    assert len(scan.logs) == 1


async def test_top_violations() -> None:
    """Top violations aggregates across scans."""
    await _seed_session()
    await _seed_scan("s1")
    await _seed_scan("s2")
    async with get_session() as db:
        for sid in ("s1", "s2"):
            db.add(Violation(scan_id=sid, rule_id="L001", level="error", message="x", file="a.yml"))
        db.add(Violation(scan_id="s1", rule_id="L002", level="medium", message="y", file="b.yml"))
        await db.commit()
    async with get_session() as db:
        result = await q.top_violations(db, limit=5)
    assert result[0] == ("L001", 2)
    assert result[1] == ("L002", 1)


async def test_delete_scan() -> None:
    """Deleting a scan removes it from the DB."""
    await _seed_session()
    await _seed_scan()
    async with get_session() as db:
        deleted = await q.delete_scan(db, "scan-1")
    assert deleted is True
    async with get_session() as db:
        scan = await q.get_scan(db, "scan-1")
    assert scan is None


async def test_delete_scan_not_found() -> None:
    """Deleting a non-existent scan returns False."""
    async with get_session() as db:
        deleted = await q.delete_scan(db, "missing")
    assert deleted is False


async def test_session_count() -> None:
    """Session count reflects inserted rows."""
    await _seed_session("s1")
    await _seed_session("s2")
    async with get_session() as db:
        count = await q.session_count(db)
    assert count == 2


async def test_scan_count_with_filter() -> None:
    """Scan count filters by session_id."""
    await _seed_session("s1", "/a")
    await _seed_session("s2", "/b")
    await _seed_scan("sc1", "s1")
    await _seed_scan("sc2", "s1")
    await _seed_scan("sc3", "s2")
    async with get_session() as db:
        total = await q.scan_count(db)
        filtered = await q.scan_count(db, session_id="s1")
    assert total == 3
    assert filtered == 2


async def test_proposals_stored() -> None:
    """Proposals are persisted and queryable."""
    await _seed_session()
    await _seed_scan()
    async with get_session() as db:
        db.add(
            Proposal(
                scan_id="scan-1",
                proposal_id="p1",
                rule_id="L001",
                file="a.yml",
                tier=2,
                confidence=0.85,
                status="approved",
            )
        )
        await db.commit()
    async with get_session() as db:
        scan = await q.get_scan(db, "scan-1")
    assert scan is not None
    assert len(scan.proposals) == 1
    assert scan.proposals[0].status == "approved"


async def test_session_trend() -> None:
    """Trend returns scans in chronological order."""
    async with get_session() as db:
        db.add(Session(session_id="trend-s", project_path="/p", first_seen="t1", last_seen="t2"))
        db.add(
            Scan(
                scan_id="t1",
                session_id="trend-s",
                project_path="/p",
                created_at="2024-01-01T00:00:00Z",
                scan_type="check",
                total_violations=10,
                auto_fixable=3,
            )
        )
        db.add(
            Scan(
                scan_id="t2",
                session_id="trend-s",
                project_path="/p",
                created_at="2024-01-02T00:00:00Z",
                scan_type="remediate",
                total_violations=5,
                auto_fixable=2,
            )
        )
        await db.commit()

    async with get_session() as db:
        rows = await q.session_trend(db, "trend-s")

    assert len(rows) == 2
    assert rows[0].scan_id == "t1"
    assert rows[1].scan_id == "t2"
    assert rows[0].total_violations == 10


async def test_remediation_rates() -> None:
    """Remediation rates counts violations in remediate-type runs only."""
    async with get_session() as db:
        db.add(Session(session_id="fr-s", project_path="/p", first_seen="t1", last_seen="t2"))
        db.add(
            Scan(
                scan_id="fr-scan",
                session_id="fr-s",
                project_path="/p",
                created_at="t1",
                scan_type="check",
                total_violations=2,
            )
        )
        db.add(
            Scan(
                scan_id="fr-fix",
                session_id="fr-s",
                project_path="/p",
                created_at="t2",
                scan_type="remediate",
                total_violations=1,
            )
        )
        db.add(Violation(scan_id="fr-scan", rule_id="L001", level="medium", message="m"))
        db.add(Violation(scan_id="fr-fix", rule_id="L001", level="medium", message="m"))
        db.add(Violation(scan_id="fr-fix", rule_id="L002", level="error", message="m"))
        await db.commit()

    async with get_session() as db:
        rows = await q.remediation_rates(db)

    rule_ids = {r[0] for r in rows}
    assert "L001" in rule_ids
    assert "L002" in rule_ids
    scan_only = [r for r in rows if r[0] == "L001"]
    assert scan_only[0][1] == 1  # only the remediate-run violation counts


async def test_ai_acceptance() -> None:
    """AI acceptance aggregates proposal statuses per rule."""
    async with get_session() as db:
        db.add(Session(session_id="ai-s", project_path="/p", first_seen="t1", last_seen="t2"))
        db.add(
            Scan(
                scan_id="ai-scan",
                session_id="ai-s",
                project_path="/p",
                created_at="t1",
                scan_type="remediate",
            )
        )
        db.add(
            Proposal(
                scan_id="ai-scan",
                proposal_id="p1",
                rule_id="L010",
                tier=2,
                confidence=0.9,
                status="approved",
            )
        )
        db.add(
            Proposal(
                scan_id="ai-scan",
                proposal_id="p2",
                rule_id="L010",
                tier=2,
                confidence=0.8,
                status="rejected",
            )
        )
        db.add(
            Proposal(
                scan_id="ai-scan",
                proposal_id="p2b",
                rule_id="L010",
                tier=2,
                confidence=0.75,
                status="declined",
            )
        )
        db.add(
            Proposal(
                scan_id="ai-scan",
                proposal_id="p3",
                rule_id="L010",
                tier=3,
                confidence=0.7,
                status="pending",
            )
        )
        await db.commit()

    async with get_session() as db:
        rows = await q.ai_acceptance(db)

    assert len(rows) == 1
    rule_id, approved, rejected, pending, avg_conf = rows[0]
    assert rule_id == "L010"
    assert approved == 1
    assert rejected == 2  # rejected + declined
    assert pending == 1
    assert 0.78 < avg_conf < 0.80


async def test_startup_upgrades_existing_postgresql_schema_once() -> None:
    """Startup preserves legacy data, and lookups repair URLs changed after the upgrade."""
    async with get_session() as db:
        db.add(
            Project(id="old-project", name="Old project", repo_url="https://example.com/team/repo.git", created_at="t0")
        )
        await db.commit()
    await _seed_session()
    await _seed_scan()
    url = get_engine().url.render_as_string(hide_password=False)
    async with get_engine().begin() as conn:
        await conn.execute(text("UPDATE scans SET project_id = 'old-project' WHERE scan_id = 'scan-1'"))
        await conn.execute(text("DROP TABLE apme_schema_migrations"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN normalized_repo_url"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN scm_token"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN scm_provider"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN last_scanned_commit"))
        await conn.execute(text("ALTER TABLE scans DROP COLUMN pr_url"))
        await conn.execute(text("ALTER TABLE scan_collections DROP COLUMN repository"))
        await conn.execute(
            text(
                "INSERT INTO scan_collections (scan_id, fqcn, version, source, license, supplier) "
                "VALUES ('scan-1', 'ansible.posix', '2.2.0', 'specified', '', '')"
            )
        )
        await conn.execute(text("DROP INDEX uq_notifications_scan_id_type"))
        await conn.execute(
            text(
                """
                CREATE UNIQUE INDEX uq_notifications_scan_id_type
                ON notifications (scan_id, type) WHERE scan_id IS NOT NULL
                """
            )
        )

    await close_db()
    await init_db(url)
    async with get_engine().begin() as conn:
        versions = list(await conn.scalars(text("SELECT version FROM apme_schema_migrations ORDER BY version")))
        assert versions == [1, 2, 3, 4]
        project = (
            await conn.execute(
                text(
                    "SELECT name, normalized_repo_url, scm_token, scm_provider, last_scanned_commit "
                    "FROM projects WHERE id = 'old-project'"
                )
            )
        ).one()
        assert tuple(project) == ("Old project", "https://example.com/team/repo", None, None, "")
        scan = (await conn.execute(text("SELECT project_id, pr_url FROM scans WHERE scan_id = 'scan-1'"))).one()
        assert tuple(scan) == ("old-project", None)
        assert await conn.scalar(text("SELECT repository FROM scan_collections WHERE scan_id = 'scan-1'")) == ""
        assert (
            await conn.scalar(
                text(
                    "SELECT indisunique AND indpred IS NULL FROM pg_index "
                    "WHERE indexrelid = 'uq_notifications_scan_id_type'::regclass"
                )
            )
            is True
        )
        # A legacy backfill rerun would overwrite this value.
        await conn.execute(text("UPDATE projects SET normalized_repo_url = 'changed-after-upgrade'"))

    await close_db()
    await init_db(url)
    async with get_engine().begin() as conn:
        versions = list(await conn.scalars(text("SELECT version FROM apme_schema_migrations ORDER BY version")))
        assert versions == [1, 2, 3, 4]
        assert await conn.scalar(text("SELECT normalized_repo_url FROM projects")) == "changed-after-upgrade"

    async with get_session() as db:
        found = await q.find_project_by_repo_url(db, "https://example.com/team/repo.git")
        assert found is not None
        assert found.id == "old-project"
        assert found.scm_token is None
        assert found.scm_provider is None
        assert found.last_scanned_commit == ""
        projects = await q.list_projects(db)
        assert [project.id for project in projects] == ["old-project"]
        await db.refresh(found)
        assert found.normalized_repo_url == "https://example.com/team/repo"


async def test_startup_repairs_ledgered_projects_schema_missing_scm_columns() -> None:
    """Migrations 3 and 4 repair schemas recorded at versions 1 and 2."""
    url = get_engine().url.render_as_string(hide_password=False)
    async with get_engine().begin() as conn:
        await conn.execute(text("DELETE FROM apme_schema_migrations WHERE version IN (3, 4)"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN scm_token"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN scm_provider"))
        await conn.execute(text("ALTER TABLE projects DROP COLUMN last_scanned_commit"))
        await conn.execute(
            text(
                "INSERT INTO projects "
                "(id, name, repo_url, normalized_repo_url, branch, created_at, health_score, requirements_token) "
                "VALUES ('legacy-project', 'Legacy project', 'https://example.com/legacy.git', "
                "'https://example.com/legacy', 'main', 't0', 0, NULL)"
            )
        )

    await close_db()
    await init_db(url)
    async with get_engine().begin() as conn:
        versions = list(await conn.scalars(text("SELECT version FROM apme_schema_migrations ORDER BY version")))
        assert versions == [1, 2, 3, 4]
        row = (
            await conn.execute(
                text("SELECT scm_token, scm_provider, last_scanned_commit FROM projects WHERE id = 'legacy-project'")
            )
        ).one()
        assert tuple(row) == (None, None, "")

    async with get_session() as db:
        projects = await q.list_projects(db)
        assert [project.id for project in projects] == ["legacy-project"]
        assert projects[0].scm_token is None
        assert projects[0].scm_provider is None
        assert projects[0].last_scanned_commit == ""


async def test_startup_repairs_ledgered_scans_claim_columns() -> None:
    """Migration version 4 repairs a scans table recorded at versions 1-3."""
    url = get_engine().url.render_as_string(hide_password=False)
    async with get_engine().begin() as conn:
        await conn.execute(text("DELETE FROM apme_schema_migrations WHERE version = 4"))
        await conn.execute(text("ALTER TABLE scans DROP COLUMN scm_publish_claimed_at"))
        await conn.execute(text("ALTER TABLE scans DROP COLUMN scm_publish_claim_token"))

    await close_db()
    await init_db(url)
    async with get_engine().begin() as conn:
        versions = list(await conn.scalars(text("SELECT version FROM apme_schema_migrations ORDER BY version")))
        assert versions == [1, 2, 3, 4]
        columns = {
            row[0]
            for row in (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'scans' AND column_name IN "
                        "('scm_publish_claimed_at', 'scm_publish_claim_token')"
                    )
                )
            ).all()
        }
        assert columns == {"scm_publish_claimed_at", "scm_publish_claim_token"}


async def test_startup_refuses_newer_schema_before_creating_tables() -> None:
    """A Gateway with an older migration list leaves a newer schema untouched."""
    url = get_engine().url.render_as_string(hide_password=False)
    async with get_engine().begin() as conn:
        await conn.execute(text("INSERT INTO apme_schema_migrations (version) VALUES (999)"))
        await conn.execute(text("DROP TABLE rules CASCADE"))
    try:
        with pytest.raises(RuntimeError, match="Unsupported Gateway schema migration history"):
            await init_db(url)
        async with get_engine().connect() as conn:
            assert await conn.scalar(text("SELECT to_regclass('rules')")) is None
    finally:
        await reset_db()
