"""Unit tests for the gateway gRPC Reporting servicer."""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from apme.v1 import common_pb2, engine_pb2, reporting_pb2
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import Notification, Project, Scan, ScanGraph, Session
from apme_gateway.grpc_reporting.servicer import ReportingServicer, drain_notification_tasks
from apme_gateway.proposals.grouping import group_violations


def _mock_context() -> MagicMock:
    """Build a mock gRPC servicer context.

    Returns:
        MagicMock with async abort.
    """
    ctx = MagicMock()
    ctx.abort = AsyncMock()
    return ctx


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_completed_persists_scan() -> None:
    """FixCompletedEvent is persisted to the database."""
    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-1",
        session_id="sess-1",
        project_path="/proj",
        source="cli",
    )
    ctx = _mock_context()
    result = await servicer.ReportFixCompleted(event, ctx)
    assert isinstance(result, reporting_pb2.ReportAck)

    async with get_session() as db:
        scan = await q.get_scan(db, "scan-1")
    assert scan is not None
    assert scan.scan_type == "remediate"
    assert scan.session_id == "sess-1"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_creates_session() -> None:
    """Session row is created on first event."""
    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="s1",
        session_id="sess-new",
        project_path="/new",
        source="ci",
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        sess = await q.get_session(db, "sess-new")
    assert sess is not None
    assert sess.project_path == "/new"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_with_violations() -> None:
    """Violations in the event are persisted."""
    servicer = ReportingServicer()
    viol = common_pb2.Violation(
        rule_id="L001",
        severity=common_pb2.SEVERITY_ERROR,
        message="bad task",
        file="a.yml",
        line=10,
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="s1",
        session_id="sess-1",
        project_path="/p",
        remaining_violations=[viol],
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "s1")
    assert scan is not None
    assert len(scan.violations) == 1
    assert scan.violations[0].rule_id == "L001"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_persists_skipped_ai_review_on_the_exact_finding() -> None:
    """Another occurrence of the same rule retains its own review state."""
    findings = [
        common_pb2.Violation(
            rule_id="L050",
            file="a.yml",
            path=f"a.yml/plays[0]/tasks[{index}]",
            metadata=metadata,
        )
        for index, metadata in enumerate(({"ai_triage_skipped": "true"}, {}))
    ]
    findings[0].remediation_resolution = common_pb2.REMEDIATION_RESOLUTION_USER_REJECTED  # type: ignore[attr-defined]
    findings[0].remediation_class = common_pb2.REMEDIATION_CLASS_MANUAL_REVIEW  # type: ignore[attr-defined]
    findings[1].remediation_class = common_pb2.REMEDIATION_CLASS_AUTO_FIXABLE  # type: ignore[attr-defined]
    findings[1].fixed_yaml = "- name: Fixed task"
    outcome = reporting_pb2.ProposalOutcome(rule_id="L050", file="a.yml", tier=2, status="approved")
    event = reporting_pb2.FixCompletedEvent(
        scan_id="ai-triage",
        session_id="sess-1",
        remaining_violations=[findings[0]],
        fixed_violations=[findings[1]],
        proposals=[outcome],
    )
    await ReportingServicer().ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "ai-triage")
    assert scan is not None
    assert {v.path: v.review_status for v in scan.violations} == {
        findings[0].path: "ai_declined",
        findings[1].path: "ai_approved",
    }
    assert [(p.path, p.status, p.source) for p in scan.proposals] == [(findings[1].path, "approved", "ai")]
    assert [p.path for p in group_violations(scan.violations)] == [findings[1].path]


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_persists_structured_audit_metadata() -> None:
    """Audit metadata JSON strings are decoded once before Gateway persistence."""
    import json

    servicer = ReportingServicer()
    payload = [{"name": "my_var", "source": "play", "task": "tasks[0]"}]
    viol = common_pb2.Violation(
        rule_id="R402",
        severity=common_pb2.SEVERITY_INFO,
        message="audit",
        file="a.yml",
        line=1,
        metadata={"variables_used": json.dumps(payload)},
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="audit-scan",
        session_id="sess-1",
        project_path="/p",
        remaining_violations=[viol],
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "audit-scan")
    assert scan is not None
    assert len(scan.violations) == 1
    stored = json.loads(scan.violations[0].audit_metadata)
    assert stored["variables_used"] == payload


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_resanitizes_variable_set_before_persistence() -> None:
    """Gateway persistence scrubs cleartext values from audit metadata blobs."""
    import json

    servicer = ReportingServicer()
    payload = [{"name": "db_password", "value": "s3cret", "source": "play"}]
    viol = common_pb2.Violation(
        rule_id="R404",
        severity=common_pb2.SEVERITY_INFO,
        message="audit",
        file="a.yml",
        line=1,
        metadata={"variable_set": json.dumps(payload)},
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="audit-r404",
        session_id="sess-1",
        project_path="/p",
        remaining_violations=[viol],
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "audit-r404")
    assert scan is not None
    assert len(scan.violations) == 1
    stored = json.loads(scan.violations[0].audit_metadata)
    assert stored["variable_set"][0]["name"] == "[REDACTED]"
    assert stored["variable_set"][0]["value"] == "[REDACTED]"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_with_logs() -> None:
    """Pipeline logs in the event are persisted."""
    servicer = ReportingServicer()
    log = common_pb2.ProgressUpdate(
        message="scanning",
        phase="engine",
        progress=0.5,
        level=2,
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="s1",
        session_id="sess-1",
        project_path="/p",
        logs=[log],
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "s1")
    assert scan is not None
    assert len(scan.logs) == 1
    assert scan.logs[0].phase == "engine"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_completed_persists() -> None:
    """Remediate event is persisted with scan_type='remediate'."""
    servicer = ReportingServicer()
    proposal = reporting_pb2.ProposalOutcome(
        proposal_id="p1",
        rule_id="L001",
        file="a.yml",
        tier=2,
        confidence=0.9,
        status="approved",
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="fix-1",
        session_id="sess-1",
        project_path="/proj",
        source="cli",
        proposals=[proposal],
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "fix-1")
    assert scan is not None
    assert scan.scan_type == "remediate"
    assert len(scan.proposals) == 1
    assert scan.proposals[0].status == "approved"


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_updates_session_last_seen() -> None:
    """Second event updates session last_seen timestamp."""
    servicer = ReportingServicer()
    ctx = _mock_context()

    ev1 = reporting_pb2.FixCompletedEvent(scan_id="s1", session_id="sess", project_path="/p")
    await servicer.ReportFixCompleted(ev1, ctx)

    async with get_session() as db:
        sess1 = await q.get_session(db, "sess")
    assert sess1 is not None
    ts1 = sess1.last_seen

    ev2 = reporting_pb2.FixCompletedEvent(scan_id="s2", session_id="sess", project_path="/p")
    await servicer.ReportFixCompleted(ev2, ctx)

    async with get_session() as db:
        sess2 = await q.get_session(db, "sess")
    assert sess2 is not None
    assert sess2.last_seen >= ts1


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_with_summary() -> None:
    """Summary fields are extracted from the event."""
    servicer = ReportingServicer()
    summary = common_pb2.ScanSummary(total=10, auto_fixable=3, ai_candidate=4, manual_review=3)
    event = reporting_pb2.FixCompletedEvent(
        scan_id="s1",
        session_id="sess-1",
        project_path="/p",
        summary=summary,
    )
    await servicer.ReportFixCompleted(event, _mock_context())

    async with get_session() as db:
        scan = await q.get_scan(db, "s1")
    assert scan is not None
    assert scan.total_violations == 10
    assert scan.auto_fixable == 3
    assert scan.ai_candidate == 4
    assert scan.manual_review == 3


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_creates_scan_complete_notification() -> None:
    """Successful persistence also writes a scan_complete notification."""
    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-notif",
        session_id="sess-notif",
        project_path="/proj",
        source="cli",
        summary=common_pb2.ScanSummary(total=4, auto_fixable=1, ai_candidate=1, manual_review=2),
        report=engine_pb2.FixReport(fixed=4),
    )
    ctx = _mock_context()
    await servicer.ReportFixCompleted(event, ctx)
    await drain_notification_tasks()

    async with get_session() as db:
        rows = list(
            (await db.execute(select(Notification).where(Notification.scan_id == "scan-notif"))).scalars().all()
        )
    assert len(rows) == 1
    assert rows[0].type == "scan_complete"
    assert "4 findings resolved" in rows[0].message
    ctx.abort.assert_not_awaited()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_notification_uses_project_name() -> None:
    """Stub scans with a project FK resolve the display name by project id."""
    async with get_session() as db:
        db.add(
            Project(
                id="proj-ui",
                name="Playground App",
                repo_url="https://github.com/test/playground.git",
                branch="main",
                created_at="2026-09-04T00:00:00Z",
                health_score=50,
            )
        )
        db.add(
            Session(
                session_id="sess-ui",
                project_path="/tmp/playground",
                first_seen="t0",
                last_seen="t1",
            )
        )
        db.add(
            Scan(
                scan_id="scan-ui",
                session_id="sess-ui",
                project_id="proj-ui",
                project_path="/tmp/playground",
                source="gateway",
                trigger="ui",
                created_at="2026-09-04T00:00:00Z",
                scan_type="remediate",
                total_violations=0,
            )
        )
        await db.commit()

    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-ui",
        session_id="sess-ui",
        project_path="/tmp/playground",
        source="gateway",
        summary=common_pb2.ScanSummary(total=3, auto_fixable=1, ai_candidate=1, manual_review=1),
        report=engine_pb2.FixReport(fixed=2),
    )
    ctx = _mock_context()
    await servicer.ReportFixCompleted(event, ctx)
    await drain_notification_tasks()

    async with get_session() as db:
        rows = list((await db.execute(select(Notification).where(Notification.scan_id == "scan-ui"))).scalars().all())
        scan = await q.get_scan(db, "scan-ui")
    assert len(rows) == 1
    assert "Playground App" in rows[0].message
    assert rows[0].title == "Remediation Complete"
    assert rows[0].project_id == "proj-ui"
    assert scan is not None
    ctx.abort.assert_not_awaited()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_notification_session_failure_does_not_abort() -> None:
    """Opening the notification session must not be reported as persistence failure."""
    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-sess-fail",
        session_id="sess-sess-fail",
        project_path="/proj",
        source="cli",
    )
    ctx = _mock_context()
    real_get_session = get_session
    persist_calls = 0

    def _flaky_session() -> object:
        nonlocal persist_calls
        persist_calls += 1
        if persist_calls == 1:
            return real_get_session()
        msg = "notification session unavailable"
        raise RuntimeError(msg)

    with patch("apme_gateway.grpc_reporting.servicer.get_session", side_effect=_flaky_session):
        result = await servicer.ReportFixCompleted(event, ctx)
        await drain_notification_tasks()

    assert isinstance(result, reporting_pb2.ReportAck)
    ctx.abort.assert_not_awaited()
    async with get_session() as db:
        scan = await q.get_scan(db, "scan-sess-fail")
    assert scan is not None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_notification_failure_does_not_abort() -> None:
    """Notification errors must not be reported as persistence failures."""
    servicer = ReportingServicer()
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-notif-fail",
        session_id="sess-notif-fail",
        project_path="/proj",
        source="cli",
    )
    ctx = _mock_context()
    with patch(
        "apme_gateway.notifications.generate_notifications",
        side_effect=RuntimeError("simulated notification failure"),
    ):
        result = await servicer.ReportFixCompleted(event, ctx)
        await drain_notification_tasks()

    assert isinstance(result, reporting_pb2.ReportAck)
    ctx.abort.assert_not_awaited()
    async with get_session() as db:
        scan = await q.get_scan(db, "scan-notif-fail")
    assert scan is not None


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_notification_uses_persisted_violations_after_replay() -> None:
    """Deferred notifications follow the latest committed violations, not a stale request.

    An earlier ReportFixCompleted with SEC:* can leave a scheduled task pending while
    a replay commits a non-SEC set. Generation must query the DB so it does not emit
    a false secrets_detected notification.
    """
    from apme_gateway.db.models import Violation as ViolationModel
    from apme_gateway.grpc_reporting.servicer import _generate_scan_notifications

    servicer = ReportingServicer()
    sec = common_pb2.Violation(
        rule_id="SEC:aws-access-key",
        severity=common_pb2.SEVERITY_CRITICAL,
        message="secret",
        file="creds.yml",
        line=1,
    )
    lint = common_pb2.Violation(
        rule_id="L001",
        severity=common_pb2.SEVERITY_ERROR,
        message="bad task",
        file="a.yml",
        line=10,
    )
    ctx = _mock_context()
    with patch("apme_gateway.grpc_reporting.servicer._schedule_scan_notifications"):
        await servicer.ReportFixCompleted(
            reporting_pb2.FixCompletedEvent(
                scan_id="scan-replay-sec",
                session_id="sess-replay-sec",
                project_path="/proj",
                source="cli",
                remaining_violations=[sec],
                summary=common_pb2.ScanSummary(total=1, auto_fixable=0, ai_candidate=0, manual_review=1),
            ),
            ctx,
        )
        await servicer.ReportFixCompleted(
            reporting_pb2.FixCompletedEvent(
                scan_id="scan-replay-sec",
                session_id="sess-replay-sec",
                project_path="/proj",
                source="cli",
                remaining_violations=[lint],
                summary=common_pb2.ScanSummary(total=1, auto_fixable=1, ai_candidate=0, manual_review=0),
            ),
            ctx,
        )

    async with get_session() as db:
        await _generate_scan_notifications(db, "scan-replay-sec")

    async with get_session() as db:
        rows = list(
            (await db.execute(select(Notification).where(Notification.scan_id == "scan-replay-sec"))).scalars().all()
        )
        violations = list(
            (await db.execute(select(ViolationModel).where(ViolationModel.scan_id == "scan-replay-sec")))
            .scalars()
            .all()
        )

    assert [v.rule_id for v in violations] == ["L001"]
    assert {r.type for r in rows} == {"scan_complete"}
    ctx.abort.assert_not_awaited()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_completed_stream_persists_scan() -> None:
    """Multi-chunk ReportFixCompletedStream reassembles and persists once."""
    from apme_engine.daemon.chunked_reporting import yield_fix_completed_chunks

    servicer = ReportingServicer()
    viol = common_pb2.Violation(
        rule_id="L001",
        severity=common_pb2.SEVERITY_ERROR,
        message="bad task",
        file="a.yml",
        line=10,
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="stream-1",
        session_id="sess-stream",
        project_path="/proj",
        source="cli",
        remaining_violations=[viol],
        content_graph_json='{"nodes":[{"id":"n1"}],"edges":[]}',
        summary=common_pb2.ScanSummary(total=1, auto_fixable=0, ai_candidate=0, manual_review=1),
    )
    chunks = list(yield_fix_completed_chunks(event, chunk_max_bytes=40, max_message_bytes=20))
    assert all(chunk.HasField("serialized_event_fragment") for chunk in chunks)

    async def _aiter() -> AsyncIterator[reporting_pb2.FixCompletedChunk]:
        for chunk in chunks:
            yield chunk

    ctx = _mock_context()
    result = await servicer.ReportFixCompletedStream(_aiter(), ctx)
    assert isinstance(result, reporting_pb2.ReportAck)
    ctx.abort.assert_not_awaited()

    async with get_session() as db:
        scan = await q.get_scan(db, "stream-1")
        assert scan is not None
        assert scan.session_id == "sess-stream"
        assert len(scan.violations) == 1
        assert scan.violations[0].rule_id == "L001"
        graph = (await db.execute(select(ScanGraph).where(ScanGraph.scan_id == "stream-1"))).scalar_one_or_none()
    assert graph is not None
    assert "n1" in graph.graph_json


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_report_fix_completed_stream_rejects_missing_last() -> None:
    """Stream without last=true aborts and does not persist a scan."""
    import grpc

    servicer = ReportingServicer()
    chunk = reporting_pb2.FixCompletedChunk(
        header=reporting_pb2.FixCompletedEvent(
            scan_id="no-last",
            session_id="sess",
            project_path="/p",
        ),
        last=False,
    )

    async def _aiter() -> AsyncIterator[reporting_pb2.FixCompletedChunk]:
        yield chunk

    ctx = _mock_context()
    await servicer.ReportFixCompletedStream(_aiter(), ctx)
    ctx.abort.assert_awaited_once_with(
        grpc.StatusCode.INVALID_ARGUMENT,
        "FixCompletedChunk stream ended without last=true",
    )

    async with get_session() as db:
        scan = await q.get_scan(db, "no-last")
    assert scan is None


async def test_report_fix_completed_stream_rejects_missing_scan_id() -> None:
    """Stream with last but no header scan_id aborts without persist."""
    import grpc

    servicer = ReportingServicer()

    async def _aiter() -> AsyncIterator[reporting_pb2.FixCompletedChunk]:
        yield reporting_pb2.FixCompletedChunk(last=True)

    ctx = _mock_context()
    await servicer.ReportFixCompletedStream(_aiter(), ctx)
    ctx.abort.assert_awaited_once_with(
        grpc.StatusCode.INVALID_ARGUMENT,
        "FixCompletedChunk stream missing scan_id header",
    )


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_replay_keeps_violation_row_ids() -> None:
    """Re-delivering the same completion keeps violation IDs and review state."""
    from apme_gateway.db.models import Violation as ViolationModel

    servicer = ReportingServicer()
    viol = common_pb2.Violation(
        rule_id="L001",
        severity=common_pb2.SEVERITY_ERROR,
        message="bad task",
        file="a.yml",
        line=10,
    )
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-replay-stable",
        session_id="sess-replay-stable",
        project_path="/proj",
        source="cli",
        remaining_violations=[viol],
        summary=common_pb2.ScanSummary(total=1, auto_fixable=0, ai_candidate=0, manual_review=1),
    )
    ctx = _mock_context()

    async def _ids() -> list[int]:
        async with get_session() as db:
            return list(
                (
                    await db.execute(
                        select(ViolationModel.id)
                        .where(ViolationModel.scan_id == "scan-replay-stable")
                        .order_by(ViolationModel.id)
                    )
                )
                .scalars()
                .all()
            )

    with patch("apme_gateway.grpc_reporting.servicer._schedule_scan_notifications"):
        await servicer.ReportFixCompleted(event, ctx)
        first = await _ids()
        await servicer.ReportFixCompleted(event, ctx)
        second = await _ids()

    assert first == second
    assert len(second) == 1
    ctx.abort.assert_not_awaited()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_replay_with_tied_snapshot_and_mixed_line_values_stays_stable() -> None:
    """Replay compares snapshot keys as a multiset when a line is unset.

    ``line`` is ``None`` for a violation without ``line_oneof``; ordering such a
    key against an integer one used to raise ``TypeError`` and abort the RPC.
    """
    from apme_gateway.db.models import Violation as ViolationModel

    servicer = ReportingServicer()
    tied = {
        "rule_id": "L001",
        "severity": common_pb2.SEVERITY_ERROR,
        "message": "bad task",
        "file": "a.yml",
    }
    event = reporting_pb2.FixCompletedEvent(
        scan_id="scan-replay-tied-lines",
        session_id="sess-replay-tied-lines",
        project_path="/proj",
        remaining_violations=[
            common_pb2.Violation(**tied),
            common_pb2.Violation(**tied, line=10),
        ],
    )
    ctx = _mock_context()

    async def _ids() -> list[int]:
        async with get_session() as db:
            return list(
                (
                    await db.execute(
                        select(ViolationModel.id)
                        .where(ViolationModel.scan_id == "scan-replay-tied-lines")
                        .order_by(ViolationModel.id)
                    )
                )
                .scalars()
                .all()
            )

    with patch("apme_gateway.grpc_reporting.servicer._schedule_scan_notifications"):
        await servicer.ReportFixCompleted(event, ctx)
        first = await _ids()
        await servicer.ReportFixCompleted(event, ctx)
        second = await _ids()

    assert first == second
    assert len(second) == 2
    ctx.abort.assert_not_awaited()


@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_replay_with_changed_audit_metadata_repersists_rows() -> None:
    """A changed audit payload replaces the stored blob instead of preserving it."""
    import json

    from apme_gateway.db.models import Violation as ViolationModel

    servicer = ReportingServicer()
    finding = {
        "rule_id": "R402",
        "severity": common_pb2.SEVERITY_INFO,
        "message": "audit",
        "file": "a.yml",
        "line": 1,
    }

    def _event(metadata: dict[str, str]) -> reporting_pb2.FixCompletedEvent:
        return reporting_pb2.FixCompletedEvent(
            scan_id="scan-replay-audit",
            session_id="sess-replay-audit",
            project_path="/proj",
            remaining_violations=[common_pb2.Violation(**finding, metadata=metadata)],
        )

    ctx = _mock_context()
    with patch("apme_gateway.grpc_reporting.servicer._schedule_scan_notifications"):
        await servicer.ReportFixCompleted(_event({}), ctx)
        await servicer.ReportFixCompleted(_event({"ai_triage_skipped": "true"}), ctx)

    async with get_session() as db:
        rows = (
            (await db.execute(select(ViolationModel).where(ViolationModel.scan_id == "scan-replay-audit")))
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert json.loads(rows[0].audit_metadata) == {"ai_triage_skipped": True}
    ctx.abort.assert_not_awaited()
