"""Tests for session management and FixSession bidirectional stream (ADR-028)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from apme.v1.engine_pb2 import (
    ApprovalRequest,
    CloseRequest,
    FixOptions,
    Proposal,
    ProposalsReady,
    ResumeRequest,
    SessionCommand,
    SessionEvent,
    SessionResult,
)
from apme_engine.daemon import session_approval
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
from apme_engine.graph.types import ViolationDict
from tests.support.session_helpers import (
    AsyncCommandStream,
    FakeGrpcContext,
)


class TestWorkingFilesKey:
    """Normalize absolute splice paths to relative working_files keys."""

    def test_absolute_under_temp_becomes_relative(self, tmp_path: Path) -> None:
        """Absolute paths beneath temp_dir map to relative keys.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.session_approval import _working_files_key

        abs_path = str(tmp_path / "playbooks" / "main.yml")
        assert _working_files_key(tmp_path, abs_path) == "playbooks/main.yml"

    def test_relative_path_unchanged(self, tmp_path: Path) -> None:
        """Already-relative keys stay relative.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.session_approval import _working_files_key

        assert _working_files_key(tmp_path, "roles/x.yml") == "roles/x.yml"

    def test_no_temp_dir_returns_path(self) -> None:
        """Without a temp root the raw path is preserved."""
        from apme_engine.daemon.session_approval import _working_files_key

        assert _working_files_key(None, "/abs/file.yml") == "/abs/file.yml"


class TestWritePatchesToTempDir:
    """Path-safety and fail-loud behavior for interactive temp patch writes."""

    def test_writes_relative_path_under_temp_dir(self, tmp_path: Path) -> None:
        """Relative patch paths land under the session temp root.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.session_approval import _write_patches_to_temp_dir
        from apme_engine.remediation.graph_engine import FilePatch

        patch = FilePatch(path="playbooks/main.yml", original="a\n", patched="b\n", diff="", rule_ids=[])
        _write_patches_to_temp_dir(tmp_path, [patch])
        assert (tmp_path / "playbooks" / "main.yml").read_text(encoding="utf-8") == "b\n"

    def test_rejects_path_escape(self, tmp_path: Path) -> None:
        """``..`` segments that escape temp_dir raise ValueError.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.session_approval import _write_patches_to_temp_dir
        from apme_engine.remediation.graph_engine import FilePatch

        patch = FilePatch(path="../escape.yml", original="a\n", patched="b\n", diff="", rule_ids=[])
        with pytest.raises(ValueError, match="Unsafe patch path|escapes temp root"):
            _write_patches_to_temp_dir(tmp_path, [patch])

    def test_absolute_under_temp_ok(self, tmp_path: Path) -> None:
        """Absolute paths still under temp_dir are accepted.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.session_approval import _write_patches_to_temp_dir
        from apme_engine.remediation.graph_engine import FilePatch

        target = tmp_path / "roles" / "x.yml"
        patch = FilePatch(path=str(target), original="a\n", patched="fixed\n", diff="", rule_ids=[])
        _write_patches_to_temp_dir(tmp_path, [patch])
        assert target.read_text(encoding="utf-8") == "fixed\n"


class TestSessionApprovalGatesPart1:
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

    async def test_restarted_processing_rotates_pending_gate_token(self) -> None:
        """A failed processing run cannot reuse its pending gate identity on retry."""
        from apme_engine.daemon import engine_server as server

        session = SessionState(session_id="retry-processing", status=1)
        proposal = Proposal(id="p1", file="tasks.yml")
        session.proposals = {"p1": proposal}
        old_token = session_approval._current_approval_token(session)
        session.reset_partial_run_state()
        session.proposals = {"p1": proposal}
        session.status = 1
        new_token = session_approval._current_approval_token(session)
        assert new_token != old_token
        servicer = server.EngineServicer()
        events = [
            event
            async for event in servicer._session_handle_approval(
                session,
                set(),
                approval_token=old_token,
            )
        ]
        assert len(events) == 1
        assert events[0].error.code == "stale_approval_gate"
        assert set(session.proposals) == {"p1"}
        assert not session.approval_decisions

    @pytest.mark.parametrize(
        "stale_mode", ["token", "legacy", "different", "unknown", "current_foreign", "current_mixed", "current_unknown"]
    )  # type: ignore[untyped-decorator]
    async def test_empty_gate1_retry_cannot_decide_gate2(self, stale_mode: str) -> None:
        """Delayed Gate 1 decisions cannot consume any Gate 2 proposal.

        Args:
            stale_mode: Exact token retry, unscoped legacy retry, changed decision, or unknown token.
        """
        from apme.v1.engine_pb2 import AiEscalateRequest, AiEscalateTarget
        from apme_engine.daemon import engine_server as server

        servicer = server.EngineServicer()
        store = servicer._get_session_store()
        session = store.create()
        session.status = 1
        session.current_tier = 1
        session.awaiting_tier1_gate = True
        session.fix_options = FixOptions(enable_ai=True)
        session.proposals = {"t1-0000": Proposal(id="t1-0000", file="tasks.yml", tier=1)}
        stream = AsyncCommandStream()
        stream.send(SessionCommand(resume=ResumeRequest(session_id=session.session_id)))
        first_token = ""
        second_token = ""
        retry_sent = False
        stale_checked = False
        expected_error = {
            "legacy": "approval_token_required",
            "different": "approval_already_decided",
            "unknown": "stale_approval_gate",
            "current_foreign": "invalid_approval_ids",
            "current_mixed": "invalid_approval_ids",
            "current_unknown": "invalid_approval_ids",
        }

        async def ai_gate(_state: SessionState) -> AsyncIterator[SessionEvent]:
            _state.proposals = {"ai-0000": Proposal(id="ai-0000", file="tasks.yml", tier=2)}
            _state.current_tier = 2
            _state.status = 1
            yield SessionEvent(
                proposals=ProposalsReady(
                    proposals=list(_state.proposals.values()),
                    tier=2,
                    status=1,
                    approval_token=session_approval._current_approval_token(_state),
                )
            )

        def check_and_decline_gate2() -> None:
            nonlocal stale_checked
            assert set(session.proposals) == {"ai-0000"}
            assert session.status == 1
            assert "ai-0000" not in session.rejected_proposals
            assert second_token not in session.approval_decisions
            stale_checked = True
            stream.send(SessionCommand(approve=ApprovalRequest(approval_token=second_token)))

        events = []
        try:
            with (
                patch.object(
                    server,
                    "_collect_ai_triage_candidates",
                    return_value=[
                        {
                            "rule_id": "L999",
                            "path": "tasks.yml/tasks[0]",
                            "file": "tasks.yml",
                        }
                    ],
                ),
                patch.object(servicer, "_session_run_ai_gate", side_effect=ai_gate),
            ):
                async for event in servicer.FixSession(stream, FakeGrpcContext()):  # type: ignore[arg-type]
                    events.append(event)
                    if event.HasField("proposals") and event.proposals.tier == 1:
                        first_token = event.proposals.approval_token
                        assert first_token
                        replay = [item async for item in servicer._session_replay_state(session)]
                        assert replay[-1].proposals.approval_token == first_token
                        stream.send(SessionCommand(approve=ApprovalRequest(approval_token=first_token)))
                    elif event.HasField("ai_triage"):
                        stream.send(
                            SessionCommand(
                                ai_escalate=AiEscalateRequest(
                                    targets=[AiEscalateTarget(path="tasks.yml/tasks[0]")],
                                )
                            )
                        )
                    elif event.HasField("proposals"):
                        if not retry_sent:
                            second_token = event.proposals.approval_token
                            assert second_token and second_token != first_token
                            retry_sent = True
                            stream.send(
                                SessionCommand(
                                    approve=ApprovalRequest(
                                        approval_token=""
                                        if stale_mode == "legacy"
                                        else (
                                            "unknown-token"
                                            if stale_mode == "unknown"
                                            else (second_token if stale_mode.startswith("current_") else first_token)
                                        ),
                                        approved_ids=(
                                            ["ai-0000"]
                                            if stale_mode == "different"
                                            else ["t1-0000"]
                                            if stale_mode == "current_foreign"
                                            else ["ai-0000", "t1-0000"]
                                            if stale_mode == "current_mixed"
                                            else ["unknown"]
                                            if stale_mode == "current_unknown"
                                            else []
                                        ),
                                    )
                                )
                            )
                        else:
                            assert stale_mode == "token"
                            assert event.proposals.approval_token == second_token
                            check_and_decline_gate2()
                    elif event.HasField("error"):
                        assert event.error.code == expected_error[stale_mode]
                        assert event.error.recoverable
                        check_and_decline_gate2()
                    elif event.HasField("result"):
                        assert stale_checked
                        stream.send(SessionCommand(close=CloseRequest()))
            assert events[-1].HasField("closed")
            assert session.approval_decisions[first_token] == frozenset()
            assert session.approval_decisions[second_token] == frozenset()
            assert set(session.rejected_proposals) == {"t1-0000", "ai-0000"}
        finally:
            store.remove(session.session_id)

    async def test_legacy_ids_may_include_offered_declined_rows(self) -> None:
        """A legacy nonempty request can include every offered row without rejecting a valid fix."""
        from apme_engine.daemon import engine_server as server

        session = SessionState(session_id="legacy-offer", status=1)
        session.proposals = {
            "ai-0000": Proposal(
                id="ai-0000",
                file="tasks.yml",
                before_text="before",
                after_text="after",
            )
        }
        session.review_declined_proposals = {
            "ai-declined-0001": Proposal(
                id="ai-declined-0001",
                file="tasks.yml",
                status="declined",
            )
        }
        session.working_files = {"tasks.yml": b"before"}
        session.approval_decisions = {"old-token": frozenset()}
        events = [
            event
            async for event in server.EngineServicer()._session_handle_approval(
                session,
                {"ai-0000", "ai-declined-0001"},
                approval_token="",
            )
        ]
        assert not any(event.HasField("error") for event in events)
        assert events[0].approval_ack.applied_count == 1
        assert session.working_files["tasks.yml"] == b"after"
        assert session.status == 3

    @pytest.mark.parametrize("disconnect", [False, True])  # type: ignore[untyped-decorator]
    async def test_reporting_does_not_hold_close_or_disconnect(self, disconnect: bool) -> None:
        """Reporting stays owned without delaying the result-to-close RPC handshake.

        Args:
            disconnect: Whether the client disconnects instead of closing normally.
        """
        from apme_engine.daemon import engine_server as server

        servicer = server.EngineServicer()
        store = servicer._get_session_store()
        session = store.create()
        session.status = 1
        session.upload_sealed = True
        session.proposals = {"p1": Proposal(id="p1", file="tasks.yml")}
        session.original_files = {"tasks.yml": b"before"}
        session.working_files = {"tasks.yml": b"after"}
        reporting = asyncio.Event()
        release = asyncio.Event()
        result_seen = asyncio.Event()
        stream = AsyncCommandStream()
        stream.send(SessionCommand(resume=ResumeRequest(session_id=session.session_id)))

        async def slow_report(_session: SessionState, _result: SessionResult) -> None:
            reporting.set()
            await release.wait()

        async def consume() -> list[SessionEvent]:
            events = []
            async for event in servicer.FixSession(stream, FakeGrpcContext()):  # type: ignore[arg-type]
                events.append(event)
                if event.HasField("proposals"):
                    stream.send(SessionCommand(approve=ApprovalRequest(approved_ids=["p1"])))
                elif event.HasField("result"):
                    assert event.result.patches[0].patched == b"after"
                    result_seen.set()
                    if not disconnect:
                        stream.send(SessionCommand(close=CloseRequest()))
            return events

        with patch.object(servicer, "_session_report_result", side_effect=slow_report):
            client = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(reporting.wait(), 5)
                await asyncio.wait_for(result_seen.wait(), 5)
                assert not session.approval_in_flight
                assert session.approval_tasks
                if disconnect:
                    client.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await client
                    assert store.get(session.session_id) is session
                else:
                    events = await asyncio.wait_for(client, 5)
                    assert events[-1].HasField("closed")
                    assert store.get(session.session_id) is None
                # Close/cancellation must leave completion reporting running.
                assert session.approval_tasks
            finally:
                pending = list(session.approval_tasks)
                release.set()
                await asyncio.wait_for(asyncio.gather(*pending), 5)
                if not client.done():
                    client.cancel()
                await asyncio.gather(client, return_exceptions=True)
                store.remove(session.session_id)
        assert not session.approval_tasks

    async def test_build_result_does_not_wait_on_reporting_sink(self) -> None:
        """Stream teardown after SessionResult does not wait on the sink (issue #537).

        The direct result path schedules fix-completed reporting as a
        tracked background task: consuming ``_session_build_result`` to
        completion must not block on a slow or down reporting sink.
        """
        from apme.v1 import reporting_pb2
        from apme_engine.daemon import engine_server as server
        from apme_engine.daemon import event_emitter

        servicer = server.EngineServicer()
        store = servicer._get_session_store()
        session = store.create()
        session.status = 3
        session.upload_sealed = True
        session.original_files = {"tasks.yml": b"before"}
        session.working_files = {"tasks.yml": b"after"}

        release = asyncio.Event()
        delivered = asyncio.Event()

        class StuckSink:
            async def start(self) -> None:
                """No-op start."""

            async def stop(self) -> None:
                """No-op stop."""

            async def on_fix_completed(self, event: reporting_pb2.FixCompletedEvent) -> None:
                """Block delivery until released, then record it.

                Args:
                    event: Delivered event (ignored).
                """
                await release.wait()
                delivered.set()

            async def register_rules(
                self, request: reporting_pb2.RegisterRulesRequest
            ) -> reporting_pb2.RegisterRulesResponse | None:
                """Never used by this test.

                Args:
                    request: Registration payload (ignored).

                Returns:
                    None: This sink never registers rules.
                """
                return None

        async def collect() -> list[SessionEvent]:
            """Consume the result generator to completion.

            Returns:
                All events yielded by ``_session_build_result``.
            """
            return [event async for event in servicer._session_build_result(session)]

        event_emitter._sinks.append(StuckSink())
        try:
            events = await asyncio.wait_for(collect(), 5)
            assert events[-1].HasField("result")
            assert events[-1].result.patches[0].patched == b"after"
            # The generator finished while sink delivery is still pending.
            assert not delivered.is_set()
            assert event_emitter._emit_tasks
        finally:
            release.set()
            await event_emitter.stop_sinks()
        assert delivered.is_set()

    @pytest.mark.parametrize("enable_ai", [False, True])  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize("accept", [False, True])  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize("retry_accept", [False, True])  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize("restore_snapshot", [False, True])  # type: ignore[untyped-decorator]
    async def test_failed_approval_persistence_is_retryable(
        self, tmp_path: Path, enable_ai: bool, accept: bool, retry_accept: bool, restore_snapshot: bool
    ) -> None:
        """Retry the full disk batch without losing proposals or doubling decisions.

        Args:
            tmp_path: Session working directory.
            enable_ai: Whether approval should continue to AI triage.
            accept: Whether to accept or reject on the failed first attempt.
            retry_accept: Approval choices on retry, which may differ from the first attempt.
            restore_snapshot: Whether Gate 2 snapshot bytes also need restoration.
        """
        from apme.v1.common_pb2 import Violation
        from apme.v1.engine_pb2 import AiTriageReady
        from apme_engine.daemon import engine_server as server
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

        original = "- name: Task\n  debug: {}\n"
        graph = ContentGraph()
        session = SessionState(session_id="retry-write", status=1)
        session.temp_dir = tmp_path
        session.content_graph = graph
        session.graph_originals = {}
        for index in range(2):
            path = f"tasks{index}.yml"
            node = ContentNode(
                identity=NodeIdentity(path=f"{path}/tasks[0]", node_type=NodeType.TASK),
                file_path=path,
                line_start=1,
                line_end=2,
                yaml_lines=original,
            )
            graph.add_node(node)
            node.record_state(0, "scanned")
            node.update_from_yaml(original.replace("debug:", "ansible.builtin.debug:"))
            node.record_state(1, "transformed", source="deterministic")
            session.graph_originals[path] = original
            session.working_files[path] = original.encode()
            session.proposals[f"t1-{index:04d}"] = Proposal(id=f"t1-{index:04d}", path=node.node_id, file=path, tier=1)
            (tmp_path / path).write_text(original)
        # Gate 2 also needs to restore bytes not represented by changed nodes.
        if restore_snapshot:
            session.pre_gate2_files = dict(session.working_files)
            session.pre_gate2_files["restore.yml"] = b"original: value\n"
            session.pre_gate2_files["template.j2"] = b"caf\xe9\n"
            (tmp_path / "restore.yml").write_text("pending: value\n")
            (tmp_path / "template.j2").write_bytes(b"caf\xe9\n")
        session.awaiting_tier1_gate = True
        session.fix_options = FixOptions(enable_ai=enable_ai)
        pending = dict(session.proposals)
        progressions = {node.node_id: list(node.progression) for node in graph.nodes()}
        working = dict(session.working_files)
        choices = set(pending) if accept else set()
        write_fn = session_approval._write_files_to_temp_dir
        attempts = 0

        def flaky_write(root: Path, files: dict[str, bytes]) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                write_fn(root, dict(list(files.items())[:1]))
                raise OSError("simulated disk failure after first file")
            write_fn(root, files)

        async def enter_ai(
            _self: server.EngineServicer, state: SessionState, *, report_completion: bool = True
        ) -> AsyncIterator[SessionEvent]:
            state.awaiting_ai_triage = True
            state.status = 4
            state.ai_triage_candidates = [Violation(rule_id="L999", file="tasks0.yml")]
            yield SessionEvent(ai_triage=AiTriageReady(status=4))

        servicer = server.EngineServicer()
        gate_token = session_approval._current_approval_token(session)
        with (
            patch.object(session_approval, "_write_files_to_temp_dir", side_effect=flaky_write),
            patch.object(server.EngineServicer, "_session_enter_ai_phase", enter_ai),
        ):
            failed = [event async for event in servicer._session_handle_approval(session, choices)]
            assert [event.WhichOneof("event") for event in failed] == ["error"]
            assert failed[0].error.code == "remediation_failed"
            assert session.status == 1
            assert session.awaiting_tier1_gate
            assert session.proposals == pending
            assert session_approval._current_approval_token(session) == gate_token
            assert not session.approval_decisions
            assert not session.approved_ids
            assert not session.approved_proposals
            assert not session.rejected_proposals
            assert session.working_files == working
            assert {node.node_id: node.progression for node in graph.nodes()} == progressions
            assert not session.approval_in_flight
            replay = [event async for event in servicer._session_replay_state(session)]
            assert set(p.id for event in replay for p in event.proposals.proposals) == set(pending)
            choices = set(pending) if retry_accept else set()
            retried = [event async for event in servicer._session_handle_approval(session, choices)]
            assert not any(event.HasField("error") for event in retried)
            assert next(event for event in retried if event.HasField("approval_ack")).approval_ack.applied_count == (
                2 if retry_accept else 0
            )
            assert any(event.HasField("ai_triage" if enable_ai else "result") for event in retried)
            duplicate = [event async for event in servicer._session_handle_approval(session, choices)]
            assert duplicate[0].approval_ack.applied_count == 0
        assert attempts == 2
        assert len(session.approved_proposals) == (2 if retry_accept else 0)
        assert len(session.rejected_proposals) == (0 if retry_accept else 2)
        assert session.status == (4 if enable_ai else 3)
        assert not session.proposals
        if restore_snapshot:
            assert (tmp_path / "restore.yml").read_text() == "original: value\n"
            assert (tmp_path / "template.j2").read_bytes() == b"caf\xe9\n"
            assert session.working_files["template.j2"] == b"caf\xe9\n"
        for path in ("tasks0.yml", "tasks1.yml"):
            expected = original.replace("debug:", "ansible.builtin.debug:") if retry_accept else original
            assert session.working_files[path].decode().removeprefix("---\n") == expected
            assert (tmp_path / path).read_bytes() == session.working_files[path]


class TestEnrichViolationsFromGraph:
    """Entry-scoped findings keep their own excerpt and source line."""

    def _play_graph(self) -> tuple[ContentGraph, str]:
        """Build a graph with one PLAY node carrying a baseline snapshot.

        Returns:
            Graph and the PLAY node ID.
        """
        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=2,
            line_end=6,
            yaml_lines="- hosts: all\n  roles:\n    - zz_one\n    - zz_two\n",
        )
        graph.add_node(play)
        play.record_state(0, "original")
        return graph, play.node_id

    def test_entry_excerpt_and_line_are_preserved(self) -> None:
        """An entry-scoped finding keeps its excerpt instead of the play snapshot."""
        from apme_engine.daemon.session_approval import _enrich_violations_from_graph

        graph, node_id = self._play_graph()
        violation: ViolationDict = {
            "rule_id": "L038",
            "path": node_id,
            "line": 4,
            "role": "zz_one",
            "role_index": 0,
            "original_yaml": "    - zz_one\n",
        }
        _enrich_violations_from_graph([violation], graph, fixed=False)
        assert violation["original_yaml"] == "    - zz_one\n"
        assert "node_line_start" not in violation
        assert violation["node_type"] == "play"

    def test_plain_finding_gets_play_snapshot(self) -> None:
        """A finding without an entry excerpt falls back to the play snapshot."""
        from apme_engine.daemon.session_approval import _enrich_violations_from_graph

        graph, node_id = self._play_graph()
        violation: ViolationDict = {"rule_id": "L999", "path": node_id, "line": 3}
        _enrich_violations_from_graph([violation], graph, fixed=False)
        assert violation["original_yaml"] == "- hosts: all\n  roles:\n    - zz_one\n    - zz_two\n"
        assert violation["node_line_start"] == 2
