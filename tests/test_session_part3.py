"""Tests for session management and FixSession bidirectional stream (ADR-028).

Part 1: SessionState and SessionStore unit tests (no gRPC, no server).
Part 2: FixSession helper method tests (async generators, no server).
Part 3: FixSession RPC integration tests (full servicer with mocked pipeline).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from apme.v1.engine_pb2 import (
    FixOptions,
    FixReport,
    Proposal,
    ProposalsReady,
    SessionCommand,
    SessionEvent,
    SessionResult,
    Tier1Summary,
)
from apme_engine.daemon import session_approval
from apme_engine.daemon.session import (
    SessionState,
)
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


class TestSessionApprovalGatesPart2:
    """Unit tests for multi-gate approval sequencing and proposal isolation."""

    @pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
    def _mock_native_for_upstream_transaction_tests(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Isolate approval transaction tests from the Native RPC.

        Args:
            request: Current test identity.
            monkeypatch: Installs the isolated RPC mock.
        """
        isolated = {
            "test_legacy_ids_may_include_offered_declined_rows",
            "test_reporting_does_not_hold_close_or_disconnect",
            "test_failed_approval_persistence_is_retryable",
            "test_disconnect_during_persistence_finishes_ai_transition",
            "test_gates_format_the_same_role_include_patch",
            "test_resumed_approvals_do_not_race_preview",
            "test_conflicting_approval_emits_session_error",
        }
        if request.node.name.split("[", 1)[0] in isolated:
            from apme_engine.daemon import engine_server

            monkeypatch.setattr(engine_server, "_refresh_session_file_violations", AsyncMock())

    async def test_disconnect_during_persistence_finishes_ai_transition(self, tmp_path: Path) -> None:
        """A disconnected approval persists before committing and exposes durable triage on resume.

        Args:
            tmp_path: Session working directory.
        """
        import threading

        from apme.v1.common_pb2 import Violation
        from apme.v1.engine_pb2 import AiTriageReady
        from apme_engine.daemon import engine_server as server
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

        original = "- name: Task\n  debug: {}\n"
        graph = ContentGraph()
        node = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="tasks.yml",
            line_start=1,
            line_end=2,
            yaml_lines=original,
        )
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.update_from_yaml(original.replace("debug:", "ansible.builtin.debug:"))
        node.record_state(1, "transformed", source="deterministic")
        session = SessionState(session_id="post-commit", status=1)
        session.temp_dir = tmp_path
        session.content_graph = graph
        session.graph_originals = {"tasks.yml": original}
        session.working_files = {"tasks.yml": original.encode()}
        session.proposals = {"t1-0000": Proposal(id="t1-0000", path=node.node_id, file="tasks.yml", tier=1)}
        session.awaiting_tier1_gate = True
        session.fix_options = FixOptions(enable_ai=True)
        servicer = server.EngineServicer()
        loop = asyncio.get_running_loop()
        writing = asyncio.Event()
        release_write = threading.Event()
        write_fn = session_approval._write_files_to_temp_dir

        def slow_write(root: Path, files: dict[str, bytes]) -> None:
            loop.call_soon_threadsafe(writing.set)
            assert release_write.wait(5), "write was never released"
            write_fn(root, files)

        async def enter_ai(
            _self: server.EngineServicer, state: SessionState, *, report_completion: bool = True
        ) -> AsyncIterator[SessionEvent]:
            state.awaiting_ai_triage = True
            state.status = 4
            state.ai_triage_candidates = [Violation(rule_id="L999", file="tasks.yml", path=node.node_id)]
            yield SessionEvent(ai_triage=AiTriageReady(status=4))

        async def approve() -> list[SessionEvent]:
            return [event async for event in servicer._session_handle_approval(session, {"t1-0000"})]

        async def replay() -> list[SessionEvent]:
            return [event async for event in servicer._session_replay_state(session)]

        with (
            patch.object(session_approval, "_write_files_to_temp_dir", side_effect=slow_write) as writer,
            patch.object(server.EngineServicer, "_session_enter_ai_phase", enter_ai),
        ):
            first = asyncio.create_task(approve())
            resumed: asyncio.Task[list[SessionEvent]] | None = None
            try:
                await asyncio.wait_for(writing.wait(), 5)
                assert session.proposals
                assert not session.approved_ids
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert session.approval_in_flight
                resumed = asyncio.create_task(replay())
                await asyncio.sleep(0)
                assert not resumed.done()
                busy = await approve()
                assert busy[0].error.code == "approval_in_progress"
                release_write.set()
                events = await asyncio.wait_for(resumed, 5)
                assert any(event.HasField("ai_triage") for event in events)
                assert session.awaiting_ai_triage and session.status == 4
                duplicate = await approve()
                assert duplicate[0].approval_ack.applied_count == 0
                assert any(event.HasField("ai_triage") for event in duplicate)
                assert session.awaiting_ai_triage and session.status == 4
                assert writer.call_count == 1
            finally:
                release_write.set()
                if not first.done():
                    first.cancel()
                await asyncio.gather(first, return_exceptions=True)
                if resumed is not None and not resumed.done():
                    await asyncio.wait_for(resumed, 5)
        assert not session.approval_in_flight
        assert len(session.approved_proposals) == 1
        assert b"ansible.builtin.debug" in (tmp_path / "tasks.yml").read_bytes()

    @pytest.mark.parametrize("gate", ["initial", "approval", "ai"])  # type: ignore[untyped-decorator]
    async def test_gates_format_the_same_role_include_patch(self, tmp_path: Path, gate: str) -> None:
        """All gates expand identical role-include patches with identical context.

        Args:
            tmp_path: Session working directory.
            gate: Remediation gate receiving the flow-style source patch.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon import engine_server as server
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
        from apme_engine.remediation.graph_engine import FilePatch as SourcePatch
        from apme_engine.remediation.graph_engine import GraphFixReport
        from apme_engine.remediation.transforms import build_default_registry

        class DummyEngine:
            """Supply a completed engine run so this test isolates gate assembly."""

            def __init__(self, *args: object, **kwargs: object) -> None:
                """Accept the production engine constructor's inputs.

                Args:
                    *args: Positional engine options.
                    **kwargs: Named engine options.
                """
                self._registry = build_default_registry()
                self._max_ai_attempts = 2
                self._ai_provider = None
                self.remediate = AsyncMock(return_value=GraphFixReport(passes=1, fixed=1, nodes_modified=1))

        relative = "roles/web/includes/setup.yml"
        original = "- name: Original\n  debug: {}\n"
        flow = "[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        expected = "---\n- name: first task\n  custom_module: {}\n\n- name: second task\n  custom_module: {}\n"
        path = tmp_path / relative
        path.parent.mkdir(parents=True)
        path.write_text(original)
        graph = ContentGraph()
        node = ContentNode(
            identity=NodeIdentity(path=f"{relative}/tasks[0]", node_type=NodeType.TASK),
            file_path=relative,
            yaml_lines=original,
            line_start=1,
            line_end=2,
        )
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.record_state(1, "transformed", source="deterministic")
        session = SessionState(session_id=f"format-{gate}", status=1)
        session.temp_dir = tmp_path
        session.content_graph = graph
        session.graph_engine = DummyEngine()
        session.graph_originals = {relative: original}
        session.working_files = {relative: original.encode()}
        session.original_files = dict(session.working_files)
        session.fix_options = FixOptions(enable_ai=gate == "ai")
        servicer = server.EngineServicer()

        async def result_event(_self: server.EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult())

        async def scan(_paths: list[str]) -> list[ViolationDict]:
            return []

        with (
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine", DummyEngine),
            patch(
                "apme_engine.remediation.graph_engine.splice_modifications",
                return_value=[SourcePatch(path=relative, original=original, patched=flow, diff="")],
            ),
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch.object(server.EngineServicer, "_session_build_result", result_event),
        ):
            if gate == "initial":
                from apme_engine.formatter import format_content

                events = [
                    event
                    async for event in servicer._session_graph_remediate(
                        session=session,
                        scan_id="gate-format",
                        registry=MagicMock(),
                        scan_fn=scan,
                        captured_graph=[graph],
                        yaml_paths=[str(path)],
                        temp_dir=tmp_path,
                        max_passes=1,
                        progress_queue=asyncio.Queue(),
                        progress_callback=lambda *args: None,
                        _heartbeat=_noop_heartbeat,
                        format_content=format_content,
                        format_diffs=[],
                    )
                ]
            elif gate == "approval":
                session.proposals = {"t1-0000": Proposal(id="t1-0000", path=node.node_id, file=relative, tier=1)}
                events = [event async for event in servicer._session_handle_approval(session, {"t1-0000"})]
            else:
                events = [event async for event in servicer._session_run_ai_gate(session)]
        assert not any(event.HasField("error") for event in events)
        assert session.working_files[relative].decode() == expected
        assert path.read_text() == expected

    @pytest.mark.parametrize("cancel_first", [False, True])  # type: ignore[untyped-decorator]
    async def test_resumed_approvals_do_not_race_preview(self, tmp_path: Path, cancel_first: bool) -> None:
        """Concurrent approval and replay see stable state, including after disconnect.

        Args:
            tmp_path: Session working directory.
            cancel_first: Whether the first approving stream disconnects during preview.
        """
        import threading

        from apme_engine.daemon import engine_server as server
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

        original = "- name: Task\n  debug: {}\n"
        graph = ContentGraph()
        node = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="tasks.yml",
            line_start=1,
            line_end=2,
            yaml_lines=original,
        )
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.update_from_yaml(original.replace("debug:", "ansible.builtin.debug:"))
        node.record_state(1, "transformed", source="deterministic")
        session = SessionState(session_id="resumed-approval", status=1)
        session.temp_dir = tmp_path
        session.content_graph = graph
        session.graph_originals = {"tasks.yml": original}
        session.working_files = {"tasks.yml": original.encode()}
        session.proposals = {"t1-0000": Proposal(id="t1-0000", path=node.node_id, file="tasks.yml", tier=1)}
        pending = dict(session.proposals)
        servicer = server.EngineServicer()
        loop = asyncio.get_running_loop()
        entered = asyncio.Event()
        released = threading.Event()
        preview_fn = session_approval._preview_graph_approvals
        apply_fn = session_approval._apply_node_approval_decisions
        mutation_threads: list[int] = []

        def slow_preview(
            s: SessionState, g: ContentGraph, originals: dict[str, str], choices: set[str]
        ) -> session_approval._GraphApprovalPreview:
            loop.call_soon_threadsafe(entered.set)
            assert released.wait(5), "preview was never released"
            return preview_fn(s, g, originals, choices)

        def record_mutations(
            g: ContentGraph, decisions: tuple[tuple[str, str], ...], choices: frozenset[str]
        ) -> tuple[set[str], set[str]]:
            mutation_threads.append(threading.get_ident())
            return apply_fn(g, decisions, choices)

        async def consume() -> list[SessionEvent]:
            return [event async for event in servicer._session_handle_approval(session, {"t1-0000"})]

        async def result_event(_self: server.EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult())

        async def preview_finished() -> None:
            while session.approval_in_flight:
                await asyncio.sleep(0.001)

        with (
            patch.object(session_approval, "_preview_graph_approvals", side_effect=slow_preview),
            patch.object(session_approval, "_apply_node_approval_decisions", side_effect=record_mutations),
            patch.object(server.EngineServicer, "_session_build_result", result_event),
        ):
            first = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                assert session.approval_in_flight
                replay = [event async for event in servicer._session_replay_state(session)]
                assert [proposal.id for event in replay for proposal in event.proposals.proposals] == ["t1-0000"]
                busy = await consume()
                assert [event.WhichOneof("event") for event in busy] == ["error"]
                assert busy[0].error.code == "approval_in_progress"
                assert session.proposals == pending
                assert not session.approved_proposals
                assert session.working_files == {"tasks.yml": original.encode()}
                if cancel_first:
                    first.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await first
                    assert session.approval_in_flight
                released.set()
                if cancel_first:
                    await asyncio.wait_for(preview_finished(), 5)
                    assert session.proposals == pending
                    assert not session.approved_proposals
                    events = await consume()
                else:
                    events = await asyncio.wait_for(first, 5)
                assert next(event for event in events if event.HasField("approval_ack")).approval_ack.applied_count == 1
            finally:
                released.set()
                if not first.done():
                    first.cancel()
                await asyncio.gather(first, return_exceptions=True)
        assert not session.approval_in_flight
        assert len(session.approved_proposals) == 1
        assert not session.proposals
        assert mutation_threads[-1] == threading.get_ident()
        assert all(thread != threading.get_ident() for thread in mutation_threads[:-1])
        assert b"ansible.builtin.debug" in session.working_files["tasks.yml"]

    async def test_conflicting_approval_emits_session_error(self, tmp_path: Path) -> None:
        """A real splice conflict remains a session error and cannot write partial patches.

        Args:
            tmp_path: Temporary session working directory.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

        original = "- name: Parent\n  block:\n    - debug: {}\n"
        graph = ContentGraph()
        session = SessionState(session_id="conflict")
        session.temp_dir = tmp_path
        session.status = 1
        session.working_files = {"tasks.yml": original.encode()}
        session.pre_gate2_files = {"tasks.yml": b"must not replace working files\n"}
        session.graph_originals = {"tasks.yml": original}
        session.content_graph = graph
        for index, (before, after, start, node_type) in enumerate(
            (
                (original, original.replace("debug: {}", "ansible.builtin.command: echo hello"), 1, NodeType.BLOCK),
                ("    - debug: {}\n", "    - ansible.builtin.debug: {}\n", 3, NodeType.TASK),
            )
        ):
            node = ContentNode(
                identity=NodeIdentity(path=f"tasks.yml/tasks[{index}]", node_type=node_type),
                file_path="tasks.yml",
                line_start=start,
                line_end=3,
                yaml_lines=before,
            )
            graph.add_node(node)
            node.record_state(0, "scanned")
            node.update_from_yaml(after)
            node.record_state(1, "transformed", source="deterministic")
            pid = f"t1-{index:04d}"
            session.proposals[pid] = Proposal(id=pid, path=node.node_id, file="tasks.yml", tier=1)
        servicer = EngineServicer()
        pending = dict(session.proposals)
        progressions = {node.node_id: list(node.progression) for node in graph.nodes()}
        events = [event async for event in servicer._session_handle_approval(session, set(session.proposals))]
        assert [event.WhichOneof("event") for event in events] == ["error"]
        assert events[0].error.code == "remediation_failed"
        assert "Conflicting remediation edits" in events[0].error.message
        assert session.working_files == {"tasks.yml": original.encode()}
        assert not (tmp_path / "tasks.yml").exists()
        assert session.status != 3
        assert session.proposals == pending
        assert not session.approved_ids
        assert not session.approved_proposals
        assert not session.rejected_proposals
        assert {node.node_id: node.progression for node in graph.nodes()} == progressions

        async def result_event(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult())

        with patch.object(EngineServicer, "_session_build_result", result_event):
            retry = [event async for event in servicer._session_handle_approval(session, {"t1-0001"})]
        assert [event.WhichOneof("event") for event in retry] == ["approval_ack", "result"]
        assert retry[0].approval_ack.applied_count == 1
        expected = "---\n" + original.replace("- debug:", "- ansible.builtin.debug:")
        assert session.working_files["tasks.yml"] == expected.encode()
        assert (tmp_path / "tasks.yml").read_text() == expected
