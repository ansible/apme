"""Tests for session management and FixSession bidirectional stream (ADR-028).

Part 1: SessionState and SessionStore unit tests (no gRPC, no server).
Part 2: FixSession helper method tests (async generators, no server).
Part 3: FixSession RPC integration tests (full servicer with mocked pipeline).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    FixReport,
    Proposal,
    ProposalsReady,
    ScanDiagnostics,
    SessionCommand,
    SessionEvent,
    SessionResult,
    Tier1Summary,
)
from apme_engine.daemon.session import (
    _DEFAULT_TTL,
    _MAX_LIFETIME,
    _MAX_SESSIONS,
    ResourceExhaustedError,
    SessionState,
    SessionStore,
)
from apme_engine.daemon.session_approval import SessionApproval
from apme_engine.engine.models import ViolationDict


class AsyncCommandStream:
    """Async iterator backed by a queue for feeding commands to FixSession."""

    def __init__(self) -> None:
        """Initialize empty command queue."""
        self._queue: asyncio.Queue[SessionCommand | None] = asyncio.Queue()

    def send(self, cmd: SessionCommand) -> None:
        """Enqueue a command for the stream.

        Args:
            cmd: Command to enqueue.
        """
        self._queue.put_nowait(cmd)

    def close(self) -> None:
        """Signal end of stream."""
        self._queue.put_nowait(None)

    def __aiter__(self) -> AsyncCommandStream:
        """Return self as async iterator.

        Returns:
            Self.
        """
        return self

    async def __anext__(self) -> SessionCommand:
        """Return next command or raise StopAsyncIteration.

        Returns:
            Next SessionCommand from the queue.

        Raises:
            StopAsyncIteration: When the queue receives a None sentinel.
        """
        cmd = await self._queue.get()
        if cmd is None:
            raise StopAsyncIteration
        return cmd


class FakeGrpcContext:
    """Minimal stub for grpc.aio.ServicerContext in tests."""

    def __init__(self) -> None:
        """Initialize with no abort state."""
        self._code: object = None
        self._details: str | None = None
        self.aborted: bool = False

    async def abort(self, code: object, details: str) -> None:
        """Record abort and raise to exit the servicer under test.

        Args:
            code: gRPC status code.
            details: Error details string.

        Raises:
            _AbortSignal: Always, to unwind the test call stack.
        """
        self._code = code
        self._details = details
        self.aborted = True
        raise _AbortSignal(code, details)

    def set_code(self, code: object) -> None:
        """Set the recorded status code.

        Args:
            code: gRPC status code.
        """
        self._code = code

    def set_details(self, details: str) -> None:
        """Set the recorded error details.

        Args:
            details: Error details string.
        """
        self._details = details

    def peer(self) -> str:
        """Return a fake peer address.

        Returns:
            Fake peer identifier string.
        """
        return "ipv4:127.0.0.1:50051"


class _AbortSignal(Exception):
    """Raised by FakeGrpcContext.abort to break out of the servicer.

    Args:
        code: gRPC status code.
        details: Error details string.
    """

    def __init__(self, code: object, details: str) -> None:
        super().__init__(f"{code}: {details}")
        self.code = code
        self.details = details


async def _noop_heartbeat() -> None:
    """Heartbeat coroutine that sleeps indefinitely (cancelled by test)."""
    await asyncio.sleep(3600)


def _noop_format(text: str, **kwargs: object) -> object:
    """Format callback that reports no changes.

    Args:
        text: Content to format (ignored).
        **kwargs: Extra keyword arguments (ignored).

    Returns:
        Object with ``changed=False``.
    """
    from types import SimpleNamespace

    return SimpleNamespace(changed=False)


async def _mock_session_process_complete(
    self: object,
    session: SessionState,
    scan_id: str,
) -> AsyncIterator[SessionEvent]:
    """Mock _session_process that completes immediately with no changes.

    Args:
        self: Servicer instance (unused, required by patch.object).
        session: Session state to update.
        scan_id: Scan identifier (unused in this mock).

    Yields:
        SessionEvent: Tier1 summary then final result.
    """
    session.status = 3
    session.report = FixReport(passes=1, fixed=0)
    yield SessionEvent(
        tier1_complete=Tier1Summary(idempotency_ok=True, report=FixReport(passes=1)),
    )
    yield SessionEvent(
        result=SessionResult(patches=[], report=FixReport(passes=1)),
    )


async def _mock_session_process_with_proposals(
    self: object,
    session: SessionState,
    scan_id: str,
) -> AsyncIterator[SessionEvent]:
    """Mock _session_process that yields tier 1 then proposals for approval.

    Args:
        self: Servicer instance (unused, required by patch.object).
        session: Session state to update.
        scan_id: Scan identifier (unused in this mock).

    Yields:
        SessionEvent: Tier1 summary then proposals ready for approval.
    """
    p = Proposal(
        id="t2-0000",
        file="test.yml",
        rule_id="L001",
        before_text="old",
        after_text="new",
        explanation="Replace old with new",
    )
    session.proposals = {"t2-0000": p}
    session.original_files.setdefault("test.yml", b"old content")
    session.working_files.setdefault("test.yml", b"old content")
    session.status = 1  # AWAITING_APPROVAL
    session.report = FixReport(passes=1, fixed=0, remaining_ai=1)

    yield SessionEvent(
        tier1_complete=Tier1Summary(idempotency_ok=True, report=session.report),
    )
    yield SessionEvent(
        proposals=ProposalsReady(proposals=[p], tier=2, status=1),
    )


async def test_pipeline_explicit_native_skip_does_not_call_native(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An explicitly skipped Native is neither required nor dispatched by a scan.

    Args:
        monkeypatch: Replace validator endpoints and local scan dependencies.
        tmp_path: Temporary project and session venv path.
    """
    from unittest.mock import MagicMock

    from apme.v1.common_pb2 import File
    from apme_engine.daemon import engine_scan, engine_server

    for env_var in engine_scan.VALIDATOR_ENV_VARS.values():
        monkeypatch.delenv(env_var, raising=False)
    monkeypatch.setenv("OPA_GRPC_ADDRESS", "opa")
    monkeypatch.setenv("ANSIBLE_GRPC_ADDRESS", "ansible")
    context = SimpleNamespace(
        hierarchy_payload={"hierarchy": [], "collection_set": []},
        scandata=None,
        engine_diagnostics=SimpleNamespace(
            parse_ms=0.0, annotate_ms=0.0, total_ms=0.0, files_scanned=1, graph_nodes_built=0
        ),
    )
    manager = MagicMock()
    manager.get.return_value = None
    manager.peek_warm.return_value = SimpleNamespace(
        venv_root=tmp_path, failed_collections=[], installed_collections=[]
    )
    monkeypatch.setattr(engine_scan, "run_scan", MagicMock(return_value=context))
    monkeypatch.setattr(engine_server.EngineServicer, "_get_venv_manager", MagicMock(return_value=manager))
    dispatch = AsyncMock(return_value=engine_scan._ValidatorResult())
    monkeypatch.setattr(engine_scan, "_call_validator", dispatch)
    findings, *_ = await engine_server.EngineServicer()._scan_pipeline(
        tmp_path,
        [File(path="molecule/default/molecule.yml", content=b"---")],
        "skip-native",
        skip_validators=frozenset({"native"}),
    )
    assert not findings
    assert {call.args[0] for call in dispatch.await_args_list} == {"opa", "ansible"}


class TestSessionState:
    """Unit tests for SessionState dataclass."""

    def test_initial_state(self) -> None:
        """Fresh session has expected defaults."""
        state = SessionState(session_id="abc123")
        assert state.session_id == "abc123"
        assert state.current_tier == 1
        assert state.status == 2  # PROCESSING
        assert state.idempotency_ok is True
        assert state.original_files == {}
        assert state.working_files == {}
        assert state.proposals == {}
        assert state.report is None

    def test_ttl_positive_on_fresh_session(self) -> None:
        """New session TTL is positive and within the default idle window."""
        state = SessionState(session_id="abc")
        assert 0 < state.ttl_seconds <= _DEFAULT_TTL

    def test_not_expired_when_fresh(self) -> None:
        """Fresh session is not expired."""
        state = SessionState(session_id="abc")
        assert state.expired is False

    def test_not_expiring_soon_when_fresh(self) -> None:
        """Fresh session is not in the expiring-soon window."""
        state = SessionState(session_id="abc")
        assert state.expiring_soon is False

    def test_expired_after_idle_timeout(self) -> None:
        """Session expires after idle TTL elapses."""
        state = SessionState(session_id="abc")
        state.last_activity_at = datetime.now(UTC) - timedelta(
            seconds=_DEFAULT_TTL + 1,
        )
        assert state.expired is True

    def test_expired_after_max_lifetime(self) -> None:
        """Session expires after max lifetime is exceeded."""
        state = SessionState(session_id="abc")
        state.created_at = datetime.now(UTC) - timedelta(
            seconds=_MAX_LIFETIME + 1,
        )
        assert state.expired is True

    def test_expiring_soon_within_warning_window(self) -> None:
        """Low remaining TTL marks session as expiring soon."""
        state = SessionState(session_id="abc")
        state.last_activity_at = datetime.now(UTC) - timedelta(
            seconds=_DEFAULT_TTL - 200,
        )
        assert state.expiring_soon is True

    def test_touch_resets_idle_timer(self) -> None:
        """touch() refreshes idle activity and increases remaining TTL."""
        state = SessionState(session_id="abc")
        state.last_activity_at = datetime.now(UTC) - timedelta(seconds=600)
        old_ttl = state.ttl_seconds
        state.touch()
        assert state.ttl_seconds > old_ttl

    def test_lifetime_seconds_near_zero_on_create(self) -> None:
        """lifetime_seconds is near zero immediately after creation."""
        state = SessionState(session_id="abc")
        assert state.lifetime_seconds < 5

    def test_operation_budget_remaining_respects_lifetime_cap(self) -> None:
        """Remaining budget is capped by the session lifetime deadline (ADR-068)."""
        state = SessionState(session_id="abc")
        now = time.monotonic()
        state.operation_budget_s = 600
        state.operation_started_at = now
        state.max_lifetime_deadline_mono = now + 120
        remaining = state.operation_budget_remaining()
        assert 115 <= remaining <= 120

    def test_reset_partial_run_state_clears_per_run_artifacts(self, tmp_path: Path) -> None:
        """Failed runs do not leak progress_logs or gate state into retries.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        state = SessionState(session_id="retry-1")
        state.original_files = {"a.yml": b"orig\n"}
        state.working_files = {"a.yml": b"mutated\n"}
        state.progress_logs.append(
            ProgressUpdate(message="formatting", phase="format", level=2),
        )
        state.report = FixReport()
        state.ai_proposals = [object()]
        state.tier1_proposals = [object()]
        state.remaining_ai = [ViolationDict(rule_id="L001", message="x", path="a.yml")]
        state.remaining_manual = [ViolationDict(rule_id="L002", message="y", path="a.yml")]
        state.dep_health_violations = [ViolationDict(rule_id="R001", message="z", path="a.yml")]
        state.infrastructure_violations = [ViolationDict(rule_id="R902", message="infra", source="gitleaks")]
        state.awaiting_tier1_gate = True
        state.awaiting_assess = True
        state.awaiting_ai_triage = True
        state.content_graph = object()
        state.graph_engine = object()
        state.scan_diagnostics = ScanDiagnostics(files_scanned=3, total_ms=12.0)
        state.review_declined_proposals["p1"] = Proposal(id="p1")
        state.proposals["p2"] = Proposal(id="p2")
        state.status = 3  # COMPLETE
        temp = tmp_path / "session_temp"
        temp.mkdir()
        state.temp_dir = temp
        cfg_dir = tmp_path / "galaxy"
        cfg_dir.mkdir()
        cfg = cfg_dir / "ansible.cfg"
        cfg.write_text("[galaxy]\n")
        state.galaxy_cfg_path = cfg

        state.reset_partial_run_state()

        assert state.working_files == state.original_files
        assert state.format_diffs == []
        assert state.tier1_patches == []
        assert state.proposals == {}
        assert state.review_declined_proposals == {}
        assert state.progress_logs == []
        assert state.report is None
        assert state.ai_proposals == []
        assert state.tier1_proposals == []
        assert state.remaining_ai == []
        assert state.remaining_manual == []
        assert state.dep_health_violations == []
        assert state.infrastructure_violations == []
        assert state.awaiting_tier1_gate is False
        assert state.awaiting_assess is False
        assert state.awaiting_ai_triage is False
        assert state.content_graph is None
        assert state.graph_engine is None
        assert state.scan_diagnostics is None
        assert state.status == 2  # PROCESSING
        assert not temp.exists()
        assert state.temp_dir is None
        assert cfg.exists()
        assert state.galaxy_cfg_path == cfg

    def test_cleanup_removes_temp_dir(self, tmp_path: Path) -> None:
        """cleanup() deletes temp_dir contents and clears the field.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        state = SessionState(session_id="abc")
        temp = tmp_path / "session_temp"
        temp.mkdir()
        (temp / "file.yml").write_text("---\n")
        state.temp_dir = temp

        state.cleanup()
        assert not temp.exists()
        assert state.temp_dir is None

    def test_cleanup_noop_without_temp_dir(self) -> None:
        """cleanup() does nothing when temp_dir is unset."""
        state = SessionState(session_id="abc")
        state.cleanup()
        assert state.temp_dir is None


class TestSessionStore:
    """Unit tests for SessionStore CRUD and capacity limits."""

    def test_create_returns_unique_session(self) -> None:
        """create() yields distinct session IDs and increments count."""
        store = SessionStore()
        s1 = store.create()
        s2 = store.create()
        assert s1.session_id != s2.session_id
        assert store.count == 2

    def test_get_returns_existing_session(self) -> None:
        """get() returns the same object for a known session ID."""
        store = SessionStore()
        s = store.create()
        assert store.get(s.session_id) is s

    def test_get_returns_none_for_unknown_id(self) -> None:
        """get() returns None for an unknown session ID."""
        store = SessionStore()
        assert store.get("nonexistent") is None

    def test_get_auto_removes_expired_session(self) -> None:
        """get() drops expired sessions and returns None."""
        store = SessionStore()
        s = store.create()
        s.last_activity_at = datetime.now(UTC) - timedelta(
            seconds=_DEFAULT_TTL + 1,
        )
        assert store.get(s.session_id) is None
        assert store.count == 0

    def test_touch_refreshes_activity(self) -> None:
        """touch() updates last activity so TTL recovers."""
        store = SessionStore()
        s = store.create()
        s.last_activity_at = datetime.now(UTC) - timedelta(seconds=100)
        store.touch(s.session_id)
        assert s.ttl_seconds > _DEFAULT_TTL - 5

    def test_remove_returns_true(self) -> None:
        """remove() returns True and clears the session from the store."""
        store = SessionStore()
        s = store.create()
        assert store.remove(s.session_id) is True
        assert store.count == 0

    def test_remove_unknown_returns_false(self) -> None:
        """remove() returns False for an unknown session ID."""
        store = SessionStore()
        assert store.remove("nope") is False

    def test_max_sessions_raises(self) -> None:
        """create() raises ResourceExhaustedError at the session cap."""
        store = SessionStore()
        for _ in range(_MAX_SESSIONS):
            store.create()
        with pytest.raises(ResourceExhaustedError, match="Maximum"):
            store.create()

    def test_remove_frees_slot_for_new_session(self) -> None:
        """Removing a session allows create() under the max again."""
        store = SessionStore()
        sessions = [store.create() for _ in range(_MAX_SESSIONS)]
        store.remove(sessions[0].session_id)
        store.create()
        assert store.count == _MAX_SESSIONS

    def test_remove_cleans_up_temp_dir(self, tmp_path: Path) -> None:
        """remove() runs cleanup and deletes the session temp directory.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        store = SessionStore()
        s = store.create()
        temp = tmp_path / "sess_tmp"
        temp.mkdir()
        s.temp_dir = temp
        store.remove(s.session_id)
        assert not temp.exists()


class TestSessionStoreReaper:
    """Unit tests for SessionStore background reaper behavior."""

    async def test_reaper_collects_expired_sessions(self) -> None:
        """Manual sweep removes expired sessions from the store."""
        store = SessionStore()
        s = store.create()
        s.last_activity_at = datetime.now(UTC) - timedelta(
            seconds=_DEFAULT_TTL + 10,
        )

        expired = [sid for sid, st in store._sessions.items() if st.expired]
        for sid in expired:
            store._remove(sid)

        assert store.count == 0

    async def test_reaper_preserves_active_sessions(self) -> None:
        """Sweep keeps non-expired sessions in the store."""
        store = SessionStore()
        store.create().touch()

        expired = [sid for sid, st in store._sessions.items() if st.expired]
        for sid in expired:
            store._remove(sid)

        assert store.count == 1

    async def test_start_and_stop_reaper(self) -> None:
        """start_reaper and stop_reaper manage the background task lifecycle."""
        store = SessionStore()
        store.start_reaper()
        assert store._reaper_task is not None
        assert not store._reaper_task.done()

        store.stop_reaper()
        await asyncio.sleep(0.05)
        assert store._reaper_task is None


class TestSessionApplyApproved:
    """Unit tests for applying approval decisions."""

    def test_full_approval_sets_complete(self) -> None:
        """Approving all proposals marks session complete and clears proposals."""
        session = SessionState(session_id="test")
        session.proposals = {
            "t2-0000": Proposal(
                id="t2-0000",
                file="t.yml",
                rule_id="L001",
                before_text="old",
                after_text="new",
            ),
        }
        session.status = 1
        session.working_files = {"t.yml": b"old content"}

        applied, _ = SessionApproval.apply(session, {"t2-0000"})
        assert applied == 1
        assert session.status == 3  # COMPLETE
        assert session.proposals == {}

    def test_partial_approval_completes_session(self) -> None:
        """Partial approval completes and stashes unapproved proposals for telemetry."""
        session = SessionState(session_id="test")
        session.proposals = {
            "p1": Proposal(id="p1", file="a.yml", rule_id="L001", before_text="old1", after_text="new1"),
            "p2": Proposal(id="p2", file="b.yml", rule_id="L002", before_text="old2", after_text="new2"),
        }
        session.status = 1
        session.working_files = {"a.yml": b"old1", "b.yml": b"old2"}

        applied, _ = SessionApproval.apply(session, {"p1"})
        assert applied == 1
        assert session.status == 3  # COMPLETE after approval processing
        assert session.proposals == {}
        assert "p2" in session.rejected_proposals

    def test_approval_modifies_working_files(self) -> None:
        """Approved proposal replaces before_text with after_text in working_files."""
        session = SessionState(session_id="test")
        session.proposals = {
            "p1": Proposal(
                id="p1",
                file="test.yml",
                rule_id="L001",
                before_text="hello",
                after_text="goodbye",
            ),
        }
        session.status = 1
        session.working_files = {"test.yml": b"hello world"}

        SessionApproval.apply(session, {"p1"})
        assert session.working_files["test.yml"] == b"goodbye world"


class TestSessionBuildResult:
    """Unit tests for _session_build_result async generator."""

    async def test_includes_only_changed_files(self) -> None:
        """Result patches list only files whose content changed."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="test")
        session.original_files = {"a.yml": b"orig-a", "b.yml": b"same"}
        session.working_files = {"a.yml": b"patched-a", "b.yml": b"same"}
        session.report = FixReport(passes=1, fixed=1)

        events = [e async for e in servicer._session_build_result(session)]
        assert len(events) == 1
        patches = events[0].result.patches
        assert len(patches) == 1
        assert patches[0].path == "a.yml"

    async def test_diff_is_unified_format(self) -> None:
        """Patch diff uses unified diff markers and line changes."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="test")
        session.original_files = {"f.yml": b"line1\nline2\n"}
        session.working_files = {"f.yml": b"line1\nchanged\n"}
        session.report = FixReport()

        events = [e async for e in servicer._session_build_result(session)]
        diff = events[0].result.patches[0].diff
        assert "---" in diff and "+++" in diff
        assert "-line2" in diff and "+changed" in diff

    async def test_result_carries_session_scan_diagnostics(self) -> None:
        """SessionResult.diagnostics mirrors the session's captured scan diagnostics."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="diag")
        session.original_files = {"a.yml": b"x\n"}
        session.working_files = {"a.yml": b"x\n"}
        session.report = FixReport()
        session.scan_diagnostics = ScanDiagnostics(files_scanned=2, total_violations=7, total_ms=42.0)

        events = [e async for e in servicer._session_build_result(session)]
        assert events[0].result.HasField("diagnostics")
        assert events[0].result.diagnostics.files_scanned == 2
        assert events[0].result.diagnostics.total_violations == 7
        assert events[0].result.diagnostics.total_ms == pytest.approx(42.0)

    async def test_result_without_diagnostics_leaves_field_unset(self) -> None:
        """Sessions that never scanned do not emit an empty diagnostics message."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="no-diag")
        session.original_files = {"a.yml": b"x\n"}
        session.working_files = {"a.yml": b"x\n"}
        session.report = FixReport()

        events = [e async for e in servicer._session_build_result(session)]
        assert not events[0].result.HasField("diagnostics")

    async def test_reporting_and_direct_result_share_diagnostics(self) -> None:
        """FixCompletedEvent and SessionResult carry the same source diagnostics (issue #512)."""
        from apme_engine.daemon import engine_server

        servicer = engine_server.EngineServicer()
        session = SessionState(session_id="shared")
        session.original_files = {"a.yml": b"x\n"}
        session.working_files = {"a.yml": b"y\n"}
        session.report = FixReport()
        session.scan_diagnostics = ScanDiagnostics(files_scanned=4, graph_nodes_built=15, total_ms=99.5)

        events = [e async for e in servicer._session_build_result(session)]
        result_diag = events[0].result.diagnostics
        event = engine_server.EngineServicer._build_fix_event(session, [])
        assert event.HasField("diagnostics")
        # Same source object: every aggregate field agrees between the
        # reporting path (FixCompletedEvent) and the direct client result.
        assert event.diagnostics == result_diag
        assert event.diagnostics.files_scanned == result_diag.files_scanned == 4
        assert event.diagnostics.total_ms == result_diag.total_ms == pytest.approx(99.5)
