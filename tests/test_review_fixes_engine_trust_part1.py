"""Trust-boundary tests for the engine daemon (review fixes #1, #10, #14-#17, #21, #26).

Covers upload path normalization, session upload caps, FixSession replay/unseal/drop
semantics, health fan-out bounds, hierarchy decode failures, rule-catalog audit, and
real diagnostics aggregation through the scan pipeline.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import NoReturn
from unittest.mock import patch

import grpc
import pytest

import apme_engine.daemon.engine_upload as engine_upload
from apme.v1.common_pb2 import File
from apme.v1.engine_pb2 import (
    CloseRequest,
    ScanChunk,
    SessionCommand,
    SessionError,
    SessionEvent,
)
from apme_engine.daemon.engine_scan import RequiredValidatorDependencyError
from apme_engine.daemon.engine_server import EngineServicer
from apme_engine.daemon.engine_upload import _normalize_upload_path, _session_upload_append
from apme_engine.daemon.session import ResourceExhaustedError, SessionState


def _upload_chunk(files: dict[str, bytes], *, last: bool = False, scan_id: str = "s") -> ScanChunk:
    """Build an upload ScanChunk from a path-to-bytes mapping.

    Args:
        files: File paths mapped to content bytes.
        last: Whether this is the terminal chunk.
        scan_id: Scan identifier for the chunk.

    Returns:
        ScanChunk proto with the given files.
    """
    return ScanChunk(
        scan_id=scan_id,
        files=[File(path=path, content=content) for path, content in files.items()],
        last=last,
    )


class _AbortSignal(Exception):
    """Raised by _FakeGrpcContext.abort to unwind the servicer under test."""

    def __init__(self, code: object, details: str) -> None:
        """Record the abort code and details.

        Args:
            code: gRPC status code.
            details: Error details string.
        """
        super().__init__(f"{code}: {details}")
        self.code = code
        self.details = details


class _FakeGrpcContext:
    """Minimal stub for grpc.aio.ServicerContext in tests."""

    def __init__(self) -> None:
        """Initialize with no abort state."""
        self.code: object = None
        self.details: str | None = None
        self.aborted: bool = False

    async def abort(self, code: object, details: str) -> NoReturn:
        """Record abort and raise to exit the servicer under test.

        Args:
            code: gRPC status code.
            details: Error details string.

        Raises:
            _AbortSignal: Always, to unwind the test call stack.
        """
        self.code = code
        self.details = details
        self.aborted = True
        raise _AbortSignal(code, details)

    def set_code(self, code: object) -> None:
        """Set the recorded status code.

        Args:
            code: gRPC status code.
        """
        self.code = code

    def set_details(self, details: str) -> None:
        """Set the recorded error details.

        Args:
            details: Error details string.
        """
        self.details = details

    def peer(self) -> str:
        """Return a fake peer address.

        Returns:
            Fake peer identifier string.
        """
        return "ipv4:127.0.0.1:50051"


class _AsyncCommandStream:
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

    def __aiter__(self) -> _AsyncCommandStream:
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


class _TimeoutChannel:
    """Fake grpc.aio channel that never dials."""

    async def close(self, grace: object = None) -> None:
        """No-op close.

        Args:
            grace: Grace period (ignored).
        """


class _TimeoutValidatorStub:
    """Stub whose Health always times out."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Ignore channel args.

        Args:
            *args: Positional args (ignored).
            **kwargs: Keyword args (ignored).
        """

    async def Health(self, *args: object, **kwargs: object) -> object:
        """Raise TimeoutError like a hung probe.

        Args:
            *args: Positional args (ignored).
            **kwargs: Keyword args (ignored).

        Returns:
            Never returns.

        Raises:
            TimeoutError: Always, simulating a hung probe.
        """
        raise TimeoutError("hung")


class _RefusedValidatorStub(_TimeoutValidatorStub):
    """Stub whose Health fails fast with a connection error."""

    async def Health(self, *args: object, **kwargs: object) -> object:
        """Raise RuntimeError like a refused connection.

        Args:
            *args: Positional args (ignored).
            **kwargs: Keyword args (ignored).

        Returns:
            Never returns.

        Raises:
            RuntimeError: Always, simulating a refused connection.
        """
        raise RuntimeError("refused")


class _InvalidBodyResponse:
    """200 response whose JSON body is invalid.

    Attributes:
        status_code: HTTP status code (always 200 in this stub).
    """

    status_code = 200

    def json(self) -> dict[str, object]:
        """Raise to simulate a non-JSON /health body.

        Returns:
            Never returns.

        Raises:
            ValueError: Always, simulating an invalid body.
        """
        raise ValueError("not json")


class _FakeGalaxyClient:
    """Minimal async stand-in for httpx.AsyncClient."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Ignore client args.

        Args:
            *args: Positional args (ignored).
            **kwargs: Keyword args (ignored).
        """

    async def __aenter__(self) -> _FakeGalaxyClient:
        """Return self as the client.

        Returns:
            Self.
        """
        return self

    async def __aexit__(self, *exc: object) -> bool:
        """Exit without suppressing.

        Args:
            *exc: Exception info (ignored).

        Returns:
            False (never suppress).
        """
        return False

    async def get(self, url: str) -> _InvalidBodyResponse:
        """Return a 200 response with an invalid body.

        Args:
            url: Request URL (ignored).

        Returns:
            Invalid-body response.
        """
        return _InvalidBodyResponse()


class TestNormalizeUploadPath:
    """Tests for _normalize_upload_path canonicalization and escape rejection (#1)."""

    def test_backslash_and_leading_slash(self) -> None:
        """Backslashes become slashes and leading slashes are stripped."""
        cases = {
            "a\\b\\c.yml": "a/b/c.yml",
            "/a/b.yml": "a/b.yml",
            "///a/b.yml": "a/b.yml",
            "\\a\\b.yml": "a/b.yml",
        }
        for raw, expected in cases.items():
            assert _normalize_upload_path(raw) == expected

    def test_dot_segments_collapse(self) -> None:
        """Dot segments collapse so ./a and a are the same key."""
        assert _normalize_upload_path("./a.yml") == "a.yml"
        assert _normalize_upload_path("a/./b.yml") == "a/b.yml"
        assert _normalize_upload_path("a//b.yml") == "a/b.yml"
        assert _normalize_upload_path("a/x/../b.yml") == "a/b.yml"
        assert _normalize_upload_path("a.yml") == "a.yml"

    def test_dot_forms_share_one_key(self) -> None:
        """./a.yml and a.yml normalize identically (enables last-wins dedup)."""
        assert _normalize_upload_path("./a.yml") == _normalize_upload_path("a.yml")

    def test_empty_and_escape_paths_raise(self) -> None:
        """Empty, dot-only, and root-escaping paths raise ValueError."""
        for raw in ["", ".", "./", "..", "../evil.yml", "a/../../evil.yml", "/../evil.yml", "a/.."]:
            with pytest.raises(ValueError, match="escapes session root or is empty"):
                _normalize_upload_path(raw)


class TestSessionUploadAppend:
    """Tests for _session_upload_append caps and dedup semantics (#1)."""

    def test_dedup_last_wins_single_count(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """One chunk repeating a path (a.yml + ./a.yml) stores one entry, last wins.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """
        monkeypatch.setattr(engine_upload, "_SESSION_MAX_UPLOAD_BYTES", 2)
        session = SessionState(session_id="dedup-1")
        chunk = ScanChunk(
            scan_id="s",
            files=[File(path="a.yml", content=b"v1"), File(path="./a.yml", content=b"v2")],
            last=False,
        )
        _session_upload_append(session, chunk)
        assert list(session.original_files) == ["a.yml"]
        assert session.original_files["a.yml"] == b"v2"
        assert session.working_files["a.yml"] == b"v2"

    def test_replace_byte_math(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replaced bytes are subtracted: 5B replaced by 7B plus 2B new == 9B total.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """
        session = SessionState(session_id="repl-1")
        session.original_files["a.yml"] = b"12345"
        monkeypatch.setattr(engine_upload, "_SESSION_MAX_UPLOAD_BYTES", 8)
        with pytest.raises(ValueError, match="size limit exceeded"):
            _session_upload_append(session, _upload_chunk({"a.yml": b"1234567", "b.yml": b"12"}))
        monkeypatch.setattr(engine_upload, "_SESSION_MAX_UPLOAD_BYTES", 9)
        session2 = SessionState(session_id="repl-2")
        session2.original_files["a.yml"] = b"12345"
        _session_upload_append(session2, _upload_chunk({"a.yml": b"1234567", "b.yml": b"12"}))
        assert session2.original_files["a.yml"] == b"1234567"

    def test_file_cap_raises_without_mutation(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Exceeding the file cap raises before mutating any session state.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """
        monkeypatch.setattr(engine_upload, "_SESSION_MAX_UPLOAD_FILES", 1)
        session = SessionState(session_id="cap-1")
        with pytest.raises(ValueError, match="file limit exceeded"):
            _session_upload_append(session, _upload_chunk({"a.yml": b"1", "b.yml": b"2"}))
        assert session.original_files == {}
        assert session.working_files == {}

    def test_byte_cap_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Exceeding the byte cap raises ValueError.

        Args:
            monkeypatch: Pytest monkeypatch fixture.
        """
        monkeypatch.setattr(engine_upload, "_SESSION_MAX_UPLOAD_BYTES", 10)
        session = SessionState(session_id="cap-2")
        with pytest.raises(ValueError, match="size limit exceeded"):
            _session_upload_append(session, _upload_chunk({"a.yml": b"x" * 11}))

    def test_sealed_rejects(self) -> None:
        """Appending to a sealed session raises ValueError."""
        session = SessionState(session_id="seal-1")
        session.upload_sealed = True
        with pytest.raises(ValueError, match="already processed"):
            _session_upload_append(session, _upload_chunk({"a.yml": b"1"}))

    def test_escape_path_raises(self) -> None:
        """Escaping paths are rejected by the shared normalizer."""
        session = SessionState(session_id="esc-1")
        with pytest.raises(ValueError, match="escapes session root"):
            _session_upload_append(session, _upload_chunk({"../evil.yml": b"x"}))


class TestFixSessionTrust:
    """FixSession replay / unseal / drop semantics (#10)."""

    async def test_duplicate_terminal_replays_without_rerun(self) -> None:
        """An identical duplicate terminal chunk replays state; process runs exactly once."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"orig: 1\n"}, last=True, scan_id="dup-1")))

        process_calls: list[str] = []
        replay_calls: list[str] = []
        seen: list[SessionState] = []
        real_append = engine_upload._session_upload_append

        async def _noop_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Record the call and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: No events (empty stream).
            """
            process_calls.append(scan_id)
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        async def _noop_replay(self: EngineServicer, session: SessionState) -> AsyncIterator[SessionEvent]:
            """Record the replay and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.

            Yields:
                SessionEvent: No events (empty stream).
            """
            replay_calls.append(session.session_id)
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        def _spy_append(session: SessionState, chunk: ScanChunk) -> None:
            """Record the session then delegate to the real append.

            Args:
                session: Session state under test.
                chunk: Upload chunk to append.
            """
            seen.append(session)
            real_append(session, chunk)

        fed = False
        with (
            patch.object(EngineServicer, "_session_process", _noop_process),
            patch.object(EngineServicer, "_session_replay_state", _noop_replay),
            patch.object(engine_upload, "_session_upload_append", _spy_append),
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                if event.WhichOneof("event") == "created" and not fed:
                    fed = True
                    stream.send(
                        SessionCommand(
                            upload=ScanChunk(
                                scan_id="dup-1",
                                files=[File(path="play.yml", content=b"orig: 1\n")],
                                last=True,
                            )
                        )
                    )
                    stream.send(SessionCommand(close=CloseRequest()))
                elif event.WhichOneof("event") == "closed":
                    break

        assert process_calls == ["dup-1"]
        assert len(replay_calls) == 1
        assert seen[0].original_files["play.yml"] == b"orig: 1\n"

    async def test_duplicate_terminal_replays_after_multichunk_upload(self) -> None:
        """A retried terminal chunk after a multi-chunk upload replays state."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"a.yml": b"a: 1\n"}, last=False, scan_id="multi-1")))
        terminal = ScanChunk(
            scan_id="multi-1",
            files=[File(path="b.yml", content=b"b: 2\n")],
            last=True,
        )
        stream.send(SessionCommand(upload=terminal))
        stream.send(
            SessionCommand(
                upload=ScanChunk(
                    scan_id="multi-1",
                    files=[File(path="b.yml", content=b"b: 2\n")],
                    last=True,
                )
            )
        )
        stream.send(SessionCommand(close=CloseRequest()))

        process_calls: list[str] = []
        replay_calls: list[str] = []

        async def _noop_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Record the call and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: No events (empty stream).
            """
            process_calls.append(scan_id)
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        async def _noop_replay(self: EngineServicer, session: SessionState) -> AsyncIterator[SessionEvent]:
            """Record the replay and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.

            Yields:
                SessionEvent: No events (empty stream).
            """
            replay_calls.append(session.session_id)
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        with (
            patch.object(EngineServicer, "_session_process", _noop_process),
            patch.object(EngineServicer, "_session_replay_state", _noop_replay),
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                if event.WhichOneof("event") == "closed":
                    break

        assert process_calls == ["multi-1"]
        assert len(replay_calls) == 1
        assert not ctx.aborted

    async def test_unseal_on_exception(self) -> None:
        """An exception in _session_process unseals the session for retry."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="unseal-1")))

        seen: list[SessionState] = []
        real_append = engine_upload._session_upload_append

        async def _boom_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Yield nothing, then fail to exercise unseal-on-exception.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: Single empty event before failing.

            Raises:
                RuntimeError: Always, to exercise unseal-on-exception.
            """
            yield SessionEvent()
            raise RuntimeError("boom")

        def _spy_append(session: SessionState, chunk: ScanChunk) -> None:
            """Record the session then delegate to the real append.

            Args:
                session: Session state under test.
                chunk: Upload chunk to append.
            """
            seen.append(session)
            real_append(session, chunk)

        with (
            patch.object(EngineServicer, "_session_process", _boom_process),
            patch.object(engine_upload, "_session_upload_append", _spy_append),
            pytest.raises(RuntimeError, match="boom"),
        ):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        assert seen[0].upload_sealed is False

    async def test_unseal_on_error_event(self) -> None:
        """A terminal error event from _session_process unseals the session for retry."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="err-1")))
        stream.send(SessionCommand(close=CloseRequest()))

        seen: list[SessionState] = []
        real_append = engine_upload._session_upload_append

        async def _error_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Yield a terminal error event without raising.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: Single error event.
            """
            session.format_diffs.append(SimpleNamespace(path="play.yml"))  # type: ignore[arg-type]
            yield SessionEvent(error=SessionError(code="operation_deadline", message="timed out"))

        def _spy_append(session: SessionState, chunk: ScanChunk) -> None:
            """Record the session then delegate to the real append.

            Args:
                session: Session state under test.
                chunk: Upload chunk to append.
            """
            seen.append(session)
            real_append(session, chunk)

        events: list[SessionEvent] = []
        with (
            patch.object(EngineServicer, "_session_process", _error_process),
            patch.object(engine_upload, "_session_upload_append", _spy_append),
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                events.append(event)
                if event.WhichOneof("event") == "closed":
                    break

        assert [e.WhichOneof("event") for e in events if e.WhichOneof("event") != "closed"] == ["created", "error"]
        assert seen[0].upload_sealed is False
        assert seen[0].format_diffs == []

    async def test_value_error_drops_created_session(self) -> None:
        """A ValueError (bad upload) removes the created session and aborts."""
        servicer = EngineServicer()
        store = servicer._get_session_store()
        removed: list[str] = []
        real_remove = store.remove

        def _spy_remove(session_id: str) -> bool:
            """Record the removal then delegate to the real remove.

            Args:
                session_id: Session identifier to remove.

            Returns:
                True if the session was removed.
            """
            removed.append(session_id)
            return real_remove(session_id)

        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"../evil.yml": b"x"}, last=True, scan_id="evil-1")))

        with patch.object(store, "remove", _spy_remove), pytest.raises(_AbortSignal):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        assert ctx.aborted
        assert ctx.code == grpc.StatusCode.INVALID_ARGUMENT
        assert len(removed) == 1
        assert store.count == 0

    async def test_resource_exhausted_drops_unsealed_created_session(self) -> None:
        """RESOURCE_EXHAUSTED removes upload-created sessions that never sealed."""
        servicer = EngineServicer()
        store = servicer._get_session_store()
        removed: list[str] = []
        real_remove = store.remove

        def _spy_remove(session_id: str) -> bool:
            removed.append(session_id)
            return real_remove(session_id)

        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="rex-1")))

        async def _exhaust_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            raise ResourceExhaustedError("No venv build slot")
            yield SessionEvent()  # pragma: no cover - makes this an async generator

        with (
            patch.object(store, "remove", _spy_remove),
            patch.object(EngineServicer, "_session_process", _exhaust_process),
            pytest.raises(_AbortSignal),
        ):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        assert ctx.aborted
        assert ctx.code == grpc.StatusCode.RESOURCE_EXHAUSTED
        assert len(removed) == 1
        assert store.count == 0

    async def test_required_validator_dependency_drops_unsealed_created_session(self) -> None:
        """UNAVAILABLE validator dependency removes unsealed upload-created sessions."""
        servicer = EngineServicer()
        store = servicer._get_session_store()
        removed: list[str] = []
        real_remove = store.remove

        def _spy_remove(session_id: str) -> bool:
            removed.append(session_id)
            return real_remove(session_id)

        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="dep-1")))

        async def _dep_fail_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            raise RequiredValidatorDependencyError("opa unavailable")
            yield SessionEvent()  # pragma: no cover - makes this an async generator

        with (
            patch.object(store, "remove", _spy_remove),
            patch.object(EngineServicer, "_session_process", _dep_fail_process),
            pytest.raises(_AbortSignal),
        ):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        assert ctx.aborted
        assert ctx.code == grpc.StatusCode.UNAVAILABLE
        assert len(removed) == 1
        assert store.count == 0

    async def test_unseal_resets_partial_run_state(self) -> None:
        """Failed processing restores uploaded bytes and clears per-run artifacts."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="reset-1")))

        seen: list[SessionState] = []
        real_append = engine_upload._session_upload_append

        async def _boom_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            session.working_files["play.yml"] = b"formatted\n"
            session.format_diffs.append(object())  # type: ignore[arg-type]
            session.tier1_patches.append(object())  # type: ignore[arg-type]
            session.proposals["p1"] = object()  # type: ignore[assignment]
            yield SessionEvent()
            raise RuntimeError("boom")

        def _spy_append(session: SessionState, chunk: ScanChunk) -> None:
            seen.append(session)
            real_append(session, chunk)

        with (
            patch.object(EngineServicer, "_session_process", _boom_process),
            patch.object(engine_upload, "_session_upload_append", _spy_append),
            pytest.raises(RuntimeError, match="boom"),
        ):
            async for _event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                pass

        session = seen[0]
        assert session.upload_sealed is False
        assert session.working_files == session.original_files
        assert session.format_diffs == []
        assert session.tier1_patches == []
        assert session.proposals == {}


class TestFixSessionCharacterization:
    """Characterization of current FixSession seal/replay/drop behavior (#14 evidence)."""

    async def test_characterize_seal_set_before_process_and_kept(self) -> None:
        """Seal is set before process runs and stays set after success."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="seal-1")))

        process_calls: list[str] = []
        seen: list[SessionState] = []
        real_append = engine_upload._session_upload_append

        async def _noop_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Record the call and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: No events (empty stream).
            """
            process_calls.append(scan_id)
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        def _spy_append(session: SessionState, chunk: ScanChunk) -> None:
            """Record the session then delegate to the real append.

            Args:
                session: Session state under test.
                chunk: Upload chunk to append.
            """
            seen.append(session)
            real_append(session, chunk)

        fed = False
        with (
            patch.object(EngineServicer, "_session_process", _noop_process),
            patch.object(engine_upload, "_session_upload_append", _spy_append),
        ):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                if event.WhichOneof("event") == "created" and not fed:
                    fed = True
                    stream.send(SessionCommand(close=CloseRequest()))
                elif event.WhichOneof("event") == "closed":
                    break

        assert process_calls == ["seal-1"]
        assert seen[0].upload_sealed is True

    async def test_nonterminal_after_seal_aborts_but_keeps_session(self) -> None:
        """A stray non-terminal chunk after the seal aborts but keeps the session for resume."""
        servicer = EngineServicer()
        stream = _AsyncCommandStream()
        ctx = _FakeGrpcContext()
        stream.send(SessionCommand(upload=_upload_chunk({"play.yml": b"x: 1\n"}, last=True, scan_id="seal-2")))

        async def _noop_process(
            self: EngineServicer, session: SessionState, scan_id: str
        ) -> AsyncIterator[SessionEvent]:
            """Record nothing and yield no events.

            Args:
                self: Servicer instance (unused, required by patch.object).
                session: Session state under test.
                scan_id: Scan identifier of the terminal chunk.

            Yields:
                SessionEvent: No events (empty stream).
            """
            empty: list[SessionEvent] = []
            for event in empty:
                yield event

        fed = False
        seen_id: list[str] = []
        with patch.object(EngineServicer, "_session_process", _noop_process), pytest.raises(_AbortSignal):
            async for event in servicer.FixSession(stream, ctx):  # type: ignore[arg-type]
                if event.WhichOneof("event") == "created" and not fed:
                    fed = True
                    seen_id.append(event.created.session_id)
                    stream.send(SessionCommand(upload=_upload_chunk({"late.yml": b"y: 2\n"})))

        assert ctx.aborted
        assert ctx.code == grpc.StatusCode.INVALID_ARGUMENT
        kept = servicer._get_session_store().get(seen_id[0])
        assert kept is not None
        assert kept.upload_sealed is True
