"""Transactional PostgreSQL schema upgrades for the Gateway."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from apme_gateway.db.models import Base
from apme_gateway.scm.repo_url import normalize_repo_url


def _migrate_galaxy_servers_table(conn: Connection) -> None:
    """Add nullable TLS policy to existing Gateway Galaxy server rows.

    Args:
        conn: Synchronous connection used during database initialization.
    """
    inspector = inspect(conn)
    if inspector.has_table("galaxy_servers"):
        columns = {column["name"] for column in inspector.get_columns("galaxy_servers")}
        if "validate_certs" not in columns:
            conn.execute(text("ALTER TABLE galaxy_servers ADD COLUMN validate_certs BOOLEAN DEFAULT NULL"))


def _migrate_notifications_table(conn: Connection) -> None:
    """Deduplicate scan notifications and enforce one row per scan and type.

    Existing duplicates keep the most recently created attributed row when
    available; otherwise the newest row is retained. Rows without a scan id
    remain unrestricted.

    Args:
        conn: Synchronous connection used during database initialization.
    """
    if not inspect(conn).has_table("notifications"):
        return

    index_name = "uq_notifications_scan_id_type"
    existing = next(
        (index for index in inspect(conn).get_indexes("notifications") if index["name"] == index_name), None
    )
    if existing is not None:
        if (
            existing["unique"]
            and existing["column_names"] == ["scan_id", "type"]
            and not existing.get("dialect_options", {}).get("postgresql_where")
        ):
            return
        conn.execute(text("DROP INDEX uq_notifications_scan_id_type"))

    conn.execute(
        text(
            """
            DELETE FROM notifications
            WHERE id IN (
                SELECT id FROM (
                    SELECT id, ROW_NUMBER() OVER (
                        PARTITION BY scan_id, type
                        ORDER BY CASE WHEN project_id IS NOT NULL THEN 0 ELSE 1 END,
                                 created_at DESC, id DESC
                    ) AS duplicate_rank
                    FROM notifications
                    WHERE scan_id IS NOT NULL
                ) ranked
                WHERE duplicate_rank > 1
            )
            """
        )
    )
    conn.execute(text("CREATE UNIQUE INDEX uq_notifications_scan_id_type ON notifications (scan_id, type)"))


def _migrate_violations_table(conn: object) -> None:
    """Add columns introduced after the initial schema.

    ``create_all`` only creates missing *tables* — it does not add columns
    to existing tables.  This function inspects the ``violations`` table
    and issues ``ALTER TABLE ADD COLUMN`` for any that are missing.

    Args:
        conn: Synchronous SQLAlchemy connection (from ``run_sync``).
    """
    from sqlalchemy.engine import Connection  # noqa: PLC0415

    if not isinstance(conn, Connection):
        return
    insp = inspect(conn)
    if not insp.has_table("violations"):
        return
    existing = {c["name"] for c in insp.get_columns("violations")}

    migrations: list[str] = []
    if "original_yaml" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN original_yaml TEXT NOT NULL DEFAULT ''")
    if "fixed_yaml" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN fixed_yaml TEXT NOT NULL DEFAULT ''")
    if "co_fixes" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN co_fixes TEXT NOT NULL DEFAULT ''")
    if "node_line_start" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN node_line_start INTEGER NOT NULL DEFAULT 0")
    if "node_type" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN node_type TEXT NOT NULL DEFAULT ''")
    if "remediation_resolution" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN remediation_resolution INTEGER NOT NULL DEFAULT 0")
    if "ai_reason" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN ai_reason TEXT NOT NULL DEFAULT ''")
    if "ai_suggestion" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN ai_suggestion TEXT NOT NULL DEFAULT ''")
    if "audit_metadata" not in existing:
        migrations.append("ALTER TABLE violations ADD COLUMN audit_metadata TEXT NOT NULL DEFAULT ''")

    for stmt in migrations:
        conn.execute(text(stmt))


def _migrate_proposals_table(conn: object) -> None:
    """Add ADR-062 columns to ``proposals`` and ``violations``.

    Args:
        conn: Synchronous SQLAlchemy connection (from ``run_sync``).
    """
    from sqlalchemy.engine import Connection  # noqa: PLC0415

    if not isinstance(conn, Connection):
        return
    insp = inspect(conn)

    if insp.has_table("violations"):
        existing_v = {c["name"] for c in insp.get_columns("violations")}
        if "review_status" not in existing_v:
            conn.execute(text("ALTER TABLE violations ADD COLUMN review_status TEXT DEFAULT NULL"))

    if not insp.has_table("proposals"):
        return
    existing = {c["name"] for c in insp.get_columns("proposals")}
    migrations: list[str] = []
    if "path" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN path TEXT NOT NULL DEFAULT ''")
    if "node_type" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN node_type TEXT NOT NULL DEFAULT ''")
    if "source" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN source TEXT NOT NULL DEFAULT 'outcome'")
    if "gate" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN gate TEXT NOT NULL DEFAULT ''")
    if "rule_ids_json" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN rule_ids_json TEXT NOT NULL DEFAULT '[]'")
    if "violation_ids_json" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN violation_ids_json TEXT NOT NULL DEFAULT '[]'")
    if "line_start" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN line_start INTEGER NOT NULL DEFAULT 0")
    if "line_end" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN line_end INTEGER NOT NULL DEFAULT 0")
    if "diff_hunk" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN diff_hunk TEXT NOT NULL DEFAULT ''")
    if "explanation" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN explanation TEXT NOT NULL DEFAULT ''")
    if "suggestion" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN suggestion TEXT NOT NULL DEFAULT ''")
    if "analytics_flushed" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN analytics_flushed INTEGER NOT NULL DEFAULT 0")
    if "engine_proposal_id" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN engine_proposal_id TEXT DEFAULT NULL")
    if "draft" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN draft INTEGER NOT NULL DEFAULT 0")
    if "stamp_rule_ids_json" not in existing:
        migrations.append("ALTER TABLE proposals ADD COLUMN stamp_rule_ids_json TEXT NOT NULL DEFAULT '[]'")

    for stmt in migrations:
        conn.execute(text(stmt))


def _migrate_scans_table(conn: object) -> None:
    """Add SCM publish columns to ``scans`` (ADR-050).

    ``create_all`` only creates missing *tables* — it does not add columns
    to existing tables.  This function inspects the ``scans`` table and
    issues ``ALTER TABLE ADD COLUMN`` for any that are missing.

    Args:
        conn: Synchronous SQLAlchemy connection (from ``run_sync``).
    """
    from sqlalchemy.engine import Connection  # noqa: PLC0415

    if not isinstance(conn, Connection):
        return
    insp = inspect(conn)
    if not insp.has_table("scans"):
        return
    existing = {c["name"] for c in insp.get_columns("scans")}

    migrations: list[str] = []
    if "pr_url" not in existing:
        migrations.append("ALTER TABLE scans ADD COLUMN pr_url TEXT DEFAULT NULL")
    if "branch_name" not in existing:
        migrations.append("ALTER TABLE scans ADD COLUMN branch_name TEXT DEFAULT NULL")
    if "commit_sha" not in existing:
        migrations.append("ALTER TABLE scans ADD COLUMN commit_sha TEXT DEFAULT NULL")
    if "scm_publish_claimed_at" not in existing:
        migrations.append("ALTER TABLE scans ADD COLUMN scm_publish_claimed_at TEXT DEFAULT NULL")
    if "scm_publish_claim_token" not in existing:
        migrations.append("ALTER TABLE scans ADD COLUMN scm_publish_claim_token TEXT DEFAULT NULL")

    for stmt in migrations:
        conn.execute(text(stmt))


def _migrate_projects_table(conn: Connection) -> None:
    """Add the indexed ``normalized_repo_url`` column to ``projects``.

    ``create_all`` only creates missing *tables* — it does not add columns
    to existing tables.  This function adds the column, ensures the lookup
    index exists, and (re)computes the canonical URL for every row whose
    stored value is empty or stale (e.g. legacy rows, or rows written before
    the normalizer preserved scheme/port).

    Args:
        conn: Synchronous SQLAlchemy connection (from ``run_sync``).

    Raises:
        TypeError: If *conn* is not a SQLAlchemy connection — a wiring
            error that must fail loudly, never silently skip the migration.
    """
    if not isinstance(conn, Connection):
        raise TypeError(f"_migrate_projects_table requires a SQLAlchemy Connection, got {type(conn).__name__}")
    insp = inspect(conn)
    if not insp.has_table("projects"):
        return
    existing = {c["name"] for c in insp.get_columns("projects")}

    if "requirements_token" not in existing:
        conn.execute(text("ALTER TABLE projects ADD COLUMN requirements_token TEXT DEFAULT NULL"))
    if "normalized_repo_url" not in existing:
        conn.execute(text("ALTER TABLE projects ADD COLUMN normalized_repo_url TEXT NOT NULL DEFAULT ''"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_projects_normalized_repo_url ON projects (normalized_repo_url)"))

    rows = conn.execute(text("SELECT id, repo_url, normalized_repo_url FROM projects")).all()
    for row in rows:
        canonical = normalize_repo_url(row[1] or "")
        if (row[2] or "") != canonical:
            conn.execute(
                text("UPDATE projects SET normalized_repo_url = :normalized WHERE id = :pid"),
                {"normalized": canonical, "pid": row[0]},
            )


def _migrate_rules_table(conn: Connection) -> None:
    """Add ADR-057 version applicability metadata to existing rule catalogs.

    Args:
        conn: Synchronous SQLAlchemy connection (from ``run_sync``).
    """
    insp = inspect(conn)
    if not insp.has_table("rules"):
        return
    existing = {c["name"] for c in insp.get_columns("rules")}
    if "ansible_core_version" not in existing:
        if conn.dialect.name == "postgresql":
            conn.execute(
                text("ALTER TABLE rules ADD COLUMN IF NOT EXISTS ansible_core_version TEXT NOT NULL DEFAULT ''")
            )
        else:
            conn.execute(text("ALTER TABLE rules ADD COLUMN ansible_core_version TEXT NOT NULL DEFAULT ''"))


def _upgrade_legacy_schema(conn: Connection) -> None:
    """Bring a pre-ledger PostgreSQL schema up to the current baseline.

    Args:
        conn: Connection holding the schema migration lock.
    """
    _migrate_violations_table(conn)
    _migrate_proposals_table(conn)
    _migrate_scans_table(conn)
    _migrate_projects_table(conn)
    _migrate_galaxy_servers_table(conn)
    _migrate_notifications_table(conn)
    _migrate_rules_table(conn)


def _add_collection_repository(conn: Connection) -> None:
    """Keep historical scans readable with unknown repository provenance.

    Args:
        conn: Database connection for this migration.
    """
    conn.execute(text("ALTER TABLE scan_collections ADD COLUMN IF NOT EXISTS repository TEXT NOT NULL DEFAULT ''"))


def _add_project_scm_columns(conn: Connection) -> None:
    """Add SCM and last-scanned commit columns missing from legacy ``projects``.

    Args:
        conn: Database connection for this migration.
    """
    insp = inspect(conn)
    if not insp.has_table("projects"):
        return
    existing = {column["name"] for column in insp.get_columns("projects")}
    if "scm_token" not in existing:
        conn.execute(text("ALTER TABLE projects ADD COLUMN scm_token TEXT DEFAULT NULL"))
    if "scm_provider" not in existing:
        conn.execute(text("ALTER TABLE projects ADD COLUMN scm_provider TEXT DEFAULT NULL"))
    if "last_scanned_commit" not in existing:
        conn.execute(text("ALTER TABLE projects ADD COLUMN last_scanned_commit TEXT NOT NULL DEFAULT ''"))


def _add_scan_scm_publish_claim_columns(conn: Connection) -> None:
    """Add the SCM publish claim columns to ledgers already at version 3.

    ``_migrate_scans_table`` only runs for legacy bootstrap (version 1), so
    databases that already applied versions 1-3 would otherwise miss the
    columns added to the ``Scan`` model (issue #617).

    Args:
        conn: Database connection for this migration.
    """
    insp = inspect(conn)
    if not insp.has_table("scans"):
        return
    existing = {column["name"] for column in insp.get_columns("scans")}
    if "scm_publish_claimed_at" not in existing:
        conn.execute(text("ALTER TABLE scans ADD COLUMN scm_publish_claimed_at TEXT DEFAULT NULL"))
    if "scm_publish_claim_token" not in existing:
        conn.execute(text("ALTER TABLE scans ADD COLUMN scm_publish_claim_token TEXT DEFAULT NULL"))


# Append new entries in version order. Applied versions are immutable.
_SCHEMA_MIGRATIONS: tuple[tuple[int, Callable[[Connection], None]], ...] = (
    (1, _upgrade_legacy_schema),
    (2, _add_collection_repository),
    (3, _add_project_scm_columns),
    (4, _add_scan_scm_publish_claim_columns),
)


def initialize_schema(conn: Connection, *, reset: bool = False) -> None:
    """Bootstrap missing tables and apply pending migrations under one lock.

    The caller owns a transaction. PostgreSQL releases the advisory lock on
    commit or rollback, and the schema changes commit with their ledger rows.

    Args:
        conn: PostgreSQL connection with an active transaction.
        reset: Recreate the schema and ledger for the test fixture.

    Raises:
        RuntimeError: The migration history is incompatible with this Gateway.
    """
    conn.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || '.apme_gateway_schema', 0))"))
    if reset:
        Base.metadata.drop_all(conn)
        conn.execute(text("DROP TABLE IF EXISTS apme_schema_migrations"))
    conn.execute(text("CREATE TABLE IF NOT EXISTS apme_schema_migrations (version INTEGER PRIMARY KEY)"))
    applied = tuple(conn.scalars(text("SELECT version FROM apme_schema_migrations ORDER BY version")))
    expected = tuple(version for version, _ in _SCHEMA_MIGRATIONS[: len(applied)])
    if applied != expected:
        raise RuntimeError(f"Unsupported Gateway schema migration history: {applied}")
    Base.metadata.create_all(conn)
    for version, upgrade in _SCHEMA_MIGRATIONS[len(applied) :]:
        upgrade(conn)
        conn.execute(text("INSERT INTO apme_schema_migrations (version) VALUES (:version)"), {"version": version})
