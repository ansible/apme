"""Tests for session management and FixSession bidirectional stream (ADR-028).

Part 1: SessionState and SessionStore unit tests (no gRPC, no server).
Part 2: FixSession helper method tests (async generators, no server).
Part 3: FixSession RPC integration tests (full servicer with mocked pipeline).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import grpc
import pytest

from apme.v1.engine_pb2 import (
    COMPLETE,
    ApprovalRequest,
    CloseRequest,
    ExtendRequest,
    FilePatch,
    FixReport,
    Proposal,
    ProposalsReady,
    ResumeRequest,
    ScanChunk,
    SessionCommand,
    SessionEvent,
    SessionResult,
    Tier1Summary,
)
from apme_engine.daemon.session import (
    _DEFAULT_TTL,
    _MAX_SESSIONS,
    SessionState,
)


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


class TestFixSessionRPC:
    """Integration tests for FixSession RPC on the servicer."""

    async def test_session_created_on_first_upload(self) -> None:
        """First upload yields SessionCreated with ID and positive TTL."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()

        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="test-1", last=True),
            )
        )

        created = None
        with patch.object(
            EngineServicer,
            "_session_process",
            _mock_session_process_complete,
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                oneof = event.WhichOneof("event")
                if oneof == "created" and created is None:
                    created = event.created
                elif oneof == "result":
                    stream.send(SessionCommand(close=CloseRequest()))
                elif oneof == "closed":
                    break

        assert created is not None
        assert len(created.session_id) == 12
        assert created.ttl_seconds > 0

    async def test_session_process_empty_files_emits_result(self) -> None:
        """Zero-file processing emits created, tier1, and a zero-violation result."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="empty-process")
        events = [event async for event in servicer._session_process(session, "empty-scan")]
        types = [event.WhichOneof("event") for event in events]

        assert types == ["created", "tier1_complete", "result"]
        result_event = events[-1]
        assert result_event.HasField("result")
        assert list(result_event.result.remaining_violations) == []
        assert list(result_event.result.patches) == []
        report = result_event.result.report
        assert report is not None
        assert report.fixed == 0
        assert report.remaining_ai == 0
        assert report.remaining_manual == 0
        assert session.status == COMPLETE

    async def test_empty_upload_completes_with_result_and_close(self) -> None:
        """FixSession zero-file upload does not stall before close."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="empty-upload", files=[], last=True),
            )
        )

        events = []
        async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
            events.append(event)
            oneof = event.WhichOneof("event")
            if oneof == "result":
                stream.send(SessionCommand(close=CloseRequest()))
            elif oneof == "closed":
                break

        types = [event.WhichOneof("event") for event in events]
        assert types.count("created") >= 1
        assert "tier1_complete" in types
        assert "result" in types
        assert types[-1] == "closed"
        result = next(event.result for event in events if event.WhichOneof("event") == "result")
        assert list(result.remaining_violations) == []
        report = result.report
        assert report is not None
        assert report.fixed == 0

    async def test_close_yields_closed_event(self) -> None:
        """Close command cleanly ends the stream."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()

        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="test-close", last=True),
            )
        )

        last_event = None
        with patch.object(
            EngineServicer,
            "_session_process",
            _mock_session_process_complete,
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                last_event = event
                oneof = event.WhichOneof("event")
                if oneof in ("tier1_complete", "result"):
                    stream.send(SessionCommand(close=CloseRequest()))
                elif oneof == "closed":
                    break

        assert last_event is not None
        assert last_event.WhichOneof("event") == "closed"

    async def test_idle_expiration_warning_preserves_command_stream(self) -> None:
        """An idle stream emits a warning and still handles extension and close."""
        from contextlib import aclosing

        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(SessionCommand(upload=ScanChunk(scan_id="test-expiring", last=True)))

        with patch.object(EngineServicer, "_session_process", _mock_session_process_complete):
            async with aclosing(servicer.FixSession(stream, ctx)) as events:  # type: ignore[arg-type]
                created = await anext(events)
                assert created.WhichOneof("event") == "created"
                session = servicer._get_session_store().get(created.created.session_id)
                assert session is not None
                assert (await anext(events)).WhichOneof("event") == "tier1_complete"
                assert (await anext(events)).WhichOneof("event") == "result"

                session.last_activity_at = datetime.now(UTC) - timedelta(seconds=_DEFAULT_TTL - 200)
                warning = await asyncio.wait_for(anext(events), timeout=2)
                assert warning.WhichOneof("event") == "expiring"
                assert 0 < warning.expiring.ttl_seconds <= 200

                stream.send(SessionCommand(extend=ExtendRequest()))
                refreshed = await asyncio.wait_for(anext(events), timeout=2)
                assert refreshed.WhichOneof("event") == "created"
                assert refreshed.created.ttl_seconds > warning.expiring.ttl_seconds

                stream.send(SessionCommand(close=CloseRequest()))
                assert (await anext(events)).WhichOneof("event") == "closed"

    @pytest.mark.parametrize("command", ["close", "resume", "extend", "none"])  # type: ignore[untyped-decorator]
    async def test_expired_stream_dispatches_only_close_and_resume(self, command: str) -> None:
        """An expired stream accepts control commands within a bounded wait.

        Args:
            command: Command sent after expiry, or "none" to test stream timeout.
        """
        from contextlib import aclosing

        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(SessionCommand(upload=ScanChunk(scan_id="test-expired", last=True)))

        with patch.object(EngineServicer, "_session_process", _mock_session_process_complete):
            async with aclosing(servicer.FixSession(stream, ctx)) as events:  # type: ignore[arg-type]
                created = await anext(events)
                session = store.get(created.created.session_id)
                assert session is not None
                assert (await anext(events)).WhichOneof("event") == "tier1_complete"
                assert (await anext(events)).WhichOneof("event") == "result"

                session.last_activity_at -= timedelta(seconds=_DEFAULT_TTL)
                assert store.get(session.session_id) is None

                if command == "none":
                    with (
                        patch("apme_engine.daemon.engine_server._EXPIRED_SESSION_COMMAND_GRACE_S", 0),
                        pytest.raises(_AbortSignal) as exc,
                    ):
                        await asyncio.wait_for(anext(events), timeout=2)
                    assert exc.value.code == grpc.StatusCode.NOT_FOUND
                    return

                next_event = asyncio.ensure_future(anext(events))
                await asyncio.sleep(0)  # Let the expired stream start waiting for a command.
                if command == "close":
                    stream.send(SessionCommand(close=CloseRequest()))
                    assert (await asyncio.wait_for(next_event, timeout=2)).WhichOneof("event") == "closed"
                elif command == "resume":
                    live_session = store.create()
                    stream.send(SessionCommand(resume=ResumeRequest(session_id=live_session.session_id)))
                    resumed = await asyncio.wait_for(next_event, timeout=2)
                    assert resumed.WhichOneof("event") == "created"
                    assert resumed.created.session_id == live_session.session_id
                else:
                    stream.send(SessionCommand(extend=ExtendRequest()))
                    with pytest.raises(_AbortSignal) as exc:
                        await asyncio.wait_for(next_event, timeout=2)
                    assert exc.value.code == grpc.StatusCode.NOT_FOUND

    async def test_extend_refreshes_session_ttl(self) -> None:
        """Extend command responds with SessionCreated carrying refreshed TTL."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()

        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="test-ext", last=True),
            )
        )

        created_count = 0
        extend_sent = False
        with patch.object(
            EngineServicer,
            "_session_process",
            _mock_session_process_complete,
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                oneof = event.WhichOneof("event")
                if oneof == "created":
                    created_count += 1
                    if created_count == 2:
                        assert event.created.ttl_seconds > 0
                        stream.send(SessionCommand(close=CloseRequest()))
                elif oneof == "tier1_complete" and not extend_sent or oneof == "result" and not extend_sent:
                    stream.send(SessionCommand(extend=ExtendRequest()))
                    extend_sent = True
                elif oneof == "closed":
                    break

        assert created_count >= 2

    async def test_resume_existing_session(self) -> None:
        """Resuming an active session replays its state."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()

        session = store.create()
        session.tier1_patches = [
            FilePatch(path="x.yml", original=b"o", patched=b"p"),
        ]
        session.report = FixReport(passes=1, fixed=1)
        session.status = 3
        session.original_files = {"x.yml": b"o"}
        session.working_files = {"x.yml": b"p"}

        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(
            SessionCommand(
                resume=ResumeRequest(session_id=session.session_id),
            )
        )

        events = []
        async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
            events.append(event)
            oneof = event.WhichOneof("event")
            if oneof == "result":
                stream.send(SessionCommand(close=CloseRequest()))
            elif oneof == "closed":
                break

        types = [e.WhichOneof("event") for e in events]
        assert "created" in types
        assert "tier1_complete" in types
        assert "result" in types

    async def test_resume_nonexistent_aborts(self) -> None:
        """Resuming an unknown session aborts with NOT_FOUND."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()

        stream.send(
            SessionCommand(
                resume=ResumeRequest(session_id="does-not-exist"),
            )
        )

        with pytest.raises(_AbortSignal):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        assert ctx.aborted

    async def test_approval_flow_end_to_end(self) -> None:
        """Upload → proposals → approve → result → close."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()

        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="test-approval", last=True),
            )
        )

        events: list[SessionEvent] = []
        with (
            patch.object(EngineServicer, "_session_process", _mock_session_process_with_proposals),
            patch(
                "apme_engine.daemon.engine_server._refresh_session_file_violations", new_callable=AsyncMock
            ) as refresh,
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                events.append(event)
                oneof = event.WhichOneof("event")
                if oneof == "proposals":
                    ids = [p.id for p in event.proposals.proposals]
                    stream.send(
                        SessionCommand(
                            approve=ApprovalRequest(approved_ids=ids),
                        )
                    )
                elif oneof == "result":
                    stream.send(SessionCommand(close=CloseRequest()))
                elif oneof == "closed":
                    break

        refresh.assert_awaited_once()
        types = [e.WhichOneof("event") for e in events]
        assert "created" in types
        assert "tier1_complete" in types
        assert "proposals" in types
        assert "approval_ack" in types
        assert "result" in types
        assert "closed" in types

    async def test_max_sessions_returns_resource_exhausted(self) -> None:
        """Exceeding max sessions raises RESOURCE_EXHAUSTED."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()

        for _ in range(_MAX_SESSIONS):
            store.create()

        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="over-limit", last=True),
            )
        )

        with pytest.raises(_AbortSignal):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

    async def test_resume_stream_end_preserves_session(self) -> None:
        """Disconnecting a resumed stream without close keeps the session alive."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()

        session = store.create()
        session.report = FixReport(passes=1, fixed=0)
        session.status = 1
        session.proposals = {
            "t2-0000": Proposal(id="t2-0000", file="test.yml", rule_id="L001"),
        }

        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(
            SessionCommand(
                resume=ResumeRequest(session_id=session.session_id),
            )
        )

        async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
            if event.WhichOneof("event") == "proposals":
                stream.close()
                # Keep draining so FixSession consumes the upload EOF
                # and runs its retention logic before the assert below.

        assert store.get(session.session_id) is session

    async def test_upload_stream_end_preserves_session(self) -> None:
        """Disconnecting an upload stream without close keeps the session for resume."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()
        before = store.count

        stream = AsyncCommandStream()
        ctx = FakeGrpcContext()
        stream.send(
            SessionCommand(
                upload=ScanChunk(scan_id="test-persist", last=True),
            )
        )

        session_id = None
        with patch.object(
            EngineServicer,
            "_session_process",
            _mock_session_process_with_proposals,
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                oneof = event.WhichOneof("event")
                if oneof == "created" and session_id is None:
                    session_id = event.created.session_id
                elif oneof == "proposals":
                    stream.close()
                    # Keep draining so FixSession consumes the upload
                    # EOF and runs its retention logic before the
                    # asserts below.

        assert session_id is not None
        assert store.count == before + 1
        assert store.get(session_id) is not None

    @pytest.mark.parametrize(
        "phase,preserve",
        [  # type: ignore[untyped-decorator]
            ("upload", False),
            ("processing", False),
            ("approval", True),
            ("review", True),
            ("complete", True),
            ("triage", True),
        ],
    )
    async def test_client_cancel_removes_created_session(self, phase: str, preserve: bool) -> None:
        """Client cancellation discards incomplete work and retains resumable phases.

        Args:
            phase: Session phase active when the client disconnects.
            preserve: Whether the session has a durable or owned resumable phase.
        """
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()
        before = store.count
        created_session_id: str | None = None

        class _CancellingStream:
            """Yield one upload, then raise CancelledError like a dead client."""

            def __init__(self) -> None:
                """Initialize with the first command not yet delivered."""
                self._sent_first = False

            def __aiter__(self) -> _CancellingStream:
                """Return self as async iterator.

                Returns:
                    Self.
                """
                return self

            async def __anext__(self) -> SessionCommand:
                """Deliver the upload once, then simulate client cancel.

                Returns:
                    The initial upload command.

                Raises:
                    asyncio.CancelledError: On every call after the first.
                """
                if not self._sent_first:
                    self._sent_first = True
                    return SessionCommand(
                        upload=ScanChunk(scan_id="test-cancel", last=False),
                    )
                assert created_session_id is not None
                created = store.get(created_session_id)
                assert created is not None
                created.upload_sealed = phase != "upload"
                created.approval_in_flight = phase == "approval"
                created.status = {"review": 1, "complete": 3, "triage": 4}.get(phase, 2)
                raise asyncio.CancelledError

        ctx = FakeGrpcContext()
        with (
            patch.object(
                EngineServicer,
                "_session_process",
                _mock_session_process_complete,
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            async for event in servicer.FixSession(_CancellingStream(), ctx):  # type: ignore[arg-type]
                if event.HasField("created"):
                    created_session_id = event.created.session_id

        try:
            assert store.count == before + int(preserve)
            assert created_session_id is not None
            assert (store.get(created_session_id) is not None) == preserve
        finally:
            if created_session_id is not None:
                store.remove(created_session_id)

    async def test_cancel_after_upload_then_resume_removes_upload_session(self) -> None:
        """Cancellation removes the upload-created session, not a later resume target."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        store = servicer._get_session_store()
        resume_session = store.create()
        resume_session.report = FixReport(passes=1, fixed=0)

        upload_created_id: str | None = None

        class _UploadThenResumeCancelStream:
            """Upload into one session, resume another, then cancel."""

            def __init__(self) -> None:
                self._step = 0

            def __aiter__(self) -> _UploadThenResumeCancelStream:
                return self

            async def __anext__(self) -> SessionCommand:
                if self._step == 0:
                    self._step = 1
                    return SessionCommand(
                        upload=ScanChunk(scan_id="upload-then-resume", last=False),
                    )
                if self._step == 1:
                    self._step = 2
                    return SessionCommand(
                        resume=ResumeRequest(session_id=resume_session.session_id),
                    )
                raise asyncio.CancelledError

        ctx = FakeGrpcContext()
        with pytest.raises(asyncio.CancelledError):
            async for event in servicer.FixSession(
                _UploadThenResumeCancelStream(),
                ctx,  # type: ignore[arg-type]
            ):
                if event.WhichOneof("event") == "created" and upload_created_id is None:
                    upload_created_id = event.created.session_id

        assert upload_created_id is not None
        assert store.get(upload_created_id) is None
        assert store.get(resume_session.session_id) is resume_session
