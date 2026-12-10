"""Unit tests for ADR-062 Phase 2 draft PATCH, gate commit, and abandon."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db.models import Project, Proposal, Scan, Session, Violation
from apme_gateway.proposals.draft import (
    commit_gate_decisions,
    upsert_live_proposal_stubs,
)

pytestmark = pytest.mark.usefixtures("gateway_db")


@pytest.fixture  # type: ignore[untyped-decorator]
async def client() -> AsyncIterator[AsyncClient]:
    """Build an async test client for the gateway app.

    Yields:
        AsyncClient: Client bound to the ASGI app.
    """
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


async def _seed_project_scan(*, with_draft: bool = False) -> tuple[str, str]:
    """Create project + scan + one proposal stub.

    Args:
        with_draft: When True, mark the proposal as an interactive draft.

    Returns:
        ``(project_id, scan_id)``.
    """
    project_id = "proj-draft-1"
    scan_id = "scan-draft-1"
    async with get_session() as db:
        db.add(
            Project(
                id=project_id,
                name="Draft Proj",
                repo_url="https://example.com/r.git",
                branch="main",
                created_at="2026-01-01T00:00:00+00:00",
            )
        )
        db.add(
            Session(
                session_id="sess-draft",
                project_path="/tmp/p",
                first_seen="2026-01-01T00:00:00+00:00",
                last_seen="2026-01-01T00:00:00+00:00",
            )
        )
        db.add(
            Scan(
                scan_id=scan_id,
                session_id="sess-draft",
                project_id=project_id,
                project_path="/tmp/p",
                source="gateway",
                trigger="ui",
                created_at="2026-01-01T00:00:00+00:00",
                scan_type="remediate",
            )
        )
        await db.flush()
        db.add(
            Proposal(
                scan_id=scan_id,
                proposal_id="prop-ai-abc",
                rule_id="L007",
                file="a.yml",
                tier=2,
                confidence=0.9,
                status="pending",
                path="a.yml::t[0]",
                source="ai",
                gate="ai",
                rule_ids_json='["L007"]',
                violation_ids_json="[]",
                engine_proposal_id="ai-0001",
                draft=1 if with_draft else 0,
                stamp_rule_ids_json='["L007"]',
            )
        )
        await db.commit()
    return project_id, scan_id


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_upsert_reconciles_duplicate_engine_rows() -> None:
    """Duplicate live rows for one engine id are deleted, keeping the newest."""
    scan_id = "scan-dupe-reconcile"
    async with get_session() as db:
        db.add(
            Session(
                session_id="sess-dupe",
                project_path="/tmp",
                first_seen="2026-01-01T00:00:00+00:00",
                last_seen="2026-01-01T00:00:00+00:00",
            )
        )
        db.add(
            Scan(
                scan_id=scan_id,
                session_id="sess-dupe",
                project_path="/tmp",
                source="gateway",
                trigger="ui",
                created_at="2026-01-01T00:00:00+00:00",
                scan_type="remediate",
            )
        )
        await db.flush()
        db.add(
            Proposal(
                scan_id=scan_id,
                proposal_id="prop-old",
                rule_id="L007",
                file="a.yml",
                tier=2,
                confidence=0.5,
                status="pending",
                path="",
                source="ai",
                gate="ai",
                rule_ids_json='["L007"]',
                violation_ids_json="[]",
                engine_proposal_id="eng-dup",
                draft=0,
            )
        )
        db.add(
            Proposal(
                scan_id=scan_id,
                proposal_id="prop-new",
                rule_id="L007",
                file="a.yml",
                tier=2,
                confidence=0.9,
                status="approved",
                path="",
                source="ai",
                gate="ai",
                rule_ids_json='["L007"]',
                violation_ids_json="[]",
                engine_proposal_id="eng-dup",
                draft=0,
            )
        )
        await db.commit()
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id=scan_id,
            project_id=None,
            proposals=[
                {
                    "id": "eng-dup",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 2,
                    "status": "pending",
                    "source": "ai",
                }
            ],
        )
        await db.commit()
        stored = list((await db.execute(select(Proposal).where(Proposal.scan_id == scan_id))).scalars().all())
        assert len(stored) == 1
        assert stored[0].engine_proposal_id == "eng-dup"
        assert rows[0].id == stored[0].id


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_upsert_explicit_zero_clears_and_blank_preserves() -> None:
    """Numeric 0 is explicit (clears); None/blank preserves stored values."""
    scan_id = "scan-explicit-zero"
    async with get_session() as db:
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id=scan_id,
            project_id=None,
            proposals=[
                {
                    "id": "eng-zero",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 1,
                    "status": "pending",
                    "source": "deterministic",
                    "line_start": 10,
                    "line_end": 14,
                    "confidence": 0.8,
                }
            ],
        )
        await db.commit()
        assert rows[0].confidence == 0.8

        # Explicit numeric 0 clears stale values.
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id=scan_id,
            project_id=None,
            proposals=[
                {
                    "id": "eng-zero",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 0,
                    "status": "pending",
                    "source": "deterministic",
                    "line_start": 0,
                    "line_end": 0,
                    "confidence": 0,
                }
            ],
        )
        await db.commit()
        assert rows[0].line_start == 0
        assert rows[0].line_end == 0
        assert rows[0].confidence == 0.0
        assert rows[0].tier == 0

    async with get_session() as db:
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id="scan-blank-preserve",
            project_id=None,
            proposals=[
                {
                    "id": "eng-blank",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 1,
                    "status": "pending",
                    "source": "deterministic",
                    "line_start": 10,
                    "line_end": 14,
                    "confidence": 0.8,
                }
            ],
        )
        await db.commit()
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id="scan-blank-preserve",
            project_id=None,
            proposals=[
                {
                    "id": "eng-blank",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": "",
                    "status": "pending",
                    "source": "deterministic",
                    "line_start": "",
                    "line_end": "",
                    "confidence": "",
                }
            ],
        )
        await db.commit()
        assert rows[0].line_start == 10
        assert rows[0].line_end == 14
        assert rows[0].confidence == 0.8
        assert rows[0].tier == 1


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_upsert_string_zero_confidence_is_explicit() -> None:
    """String '0' confidence is explicit and clears to 0.0."""
    scan_id = "scan-str-zero"
    async with get_session() as db:
        await upsert_live_proposal_stubs(
            db,
            scan_id=scan_id,
            project_id=None,
            proposals=[
                {
                    "id": "eng-szero",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 1,
                    "status": "pending",
                    "source": "deterministic",
                    "confidence": 0.8,
                }
            ],
        )
        await db.commit()
        rows = await upsert_live_proposal_stubs(
            db,
            scan_id=scan_id,
            project_id=None,
            proposals=[
                {
                    "id": "eng-szero",
                    "rule_id": "L007",
                    "file": "a.yml",
                    "tier": 1,
                    "status": "pending",
                    "source": "deterministic",
                    "confidence": "0",
                }
            ],
        )
        await db.commit()
        assert rows[0].confidence == 0.0


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_gate_commit_rejects_bool_violation_ids() -> None:
    """Bool violation ids never stamp the wrong row (True must not become 1)."""
    project_id, scan_id = await _seed_project_scan(with_draft=True)
    async with get_session() as db:
        for _ in range(3):
            db.add(
                Violation(
                    scan_id=scan_id,
                    rule_id="L007",
                    level="warning",
                    message="x",
                    file="a.yml",
                    line=1,
                    path="a.yml::t[0]",
                    remediation_class=2,
                    remediation_resolution=0,
                    scope=0,
                    fixed_yaml="",
                )
            )
        await db.flush()
        violations = list((await db.execute(select(Violation).where(Violation.scan_id == scan_id))).scalars().all())
        assert [v.id for v in violations] == [1, 2, 3]
        prop = (await db.execute(select(Proposal).where(Proposal.scan_id == scan_id))).scalar_one()
        prop.violation_ids_json = '[true, "12.0", 3]'
        prop.status = "pending"
        await db.commit()

    async with get_session() as db:
        n = await commit_gate_decisions(
            db,
            scan_id=scan_id,
            project_id=project_id,
            approved_engine_ids=["ai-0001"],
        )
        await db.commit()
        assert n == 1

    async with get_session() as db:
        by_id = {
            v.id: v for v in (await db.execute(select(Violation).where(Violation.scan_id == scan_id))).scalars().all()
        }
        # True must not coerce to 1; "12.0" coerces to 12 (absent) — only 3 stamps.
        assert by_id[1].review_status is None
        assert by_id[2].review_status is None
        assert by_id[3].review_status == "ai_approved"
