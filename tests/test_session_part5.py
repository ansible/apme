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


class TestSessionApprovalGatesPart4:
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

    @pytest.mark.parametrize("splice_conflict", [False, True])  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize("fail_write", [False, True])  # type: ignore[untyped-decorator]
    async def test_ai_gate_filters_stale_t1_and_formats_splice(
        self, tmp_path: Path, fail_write: bool, splice_conflict: bool
    ) -> None:
        """Gate 2 drops stale t1-* pending IDs; no-proposal path may sync files.

        Args:
            tmp_path: Pytest temporary directory fixture.
            fail_write: Fail the first write and resume the pending work.
            splice_conflict: Whether source assembly reports conflicting edits.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.daemon.session_approval import _write_patches_to_temp_dir
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import FilePatch as SplicedFilePatch
        from apme_engine.remediation.graph_engine import SpliceConflictError

        class _DummyGraphEngine:
            def __init__(self) -> None:
                from apme_engine.remediation.transforms import build_default_registry

                self._registry = build_default_registry()
                self._ai_provider = None
                self._max_ai_attempts = 2
                self.remediate = AsyncMock(
                    return_value=SimpleNamespace(
                        passes=1,
                        fixed=0,
                        remaining_violations=[],
                        fixed_violations=[],
                        oscillation_detected=False,
                        ai_proposals=[],
                        tier1_proposals=[],
                    )
                )

        servicer = EngineServicer()
        session = SessionState(session_id="gate-filter")
        session.content_graph = ContentGraph()
        session.graph_engine = _DummyGraphEngine()
        session.working_files = {"play.yml": b"- name: test\n  debug:\n    msg: hi\n"}
        session.proposals = {
            "t1-0000": Proposal(
                id="t1-0000",
                file="play.yml",
                rule_id="L001",
                tier=1,
                source="deterministic",
            )
        }
        session.fix_options = FixOptions(enable_ai=True)
        session.graph_originals = {"play.yml": "- name: test\n  debug:\n    msg: hi\n"}
        session.temp_dir = tmp_path

        file_finding: ViolationDict = {
            "rule_id": "L115",
            "file": "molecule/default/molecule.yml",
            "line": 1,
            "path": "$.provisioner",
            "scope": "collection",
            "remediation_class": "manual-review",
        }
        session.file_violations = [file_finding]
        session.remaining_manual = [dict(file_finding)]

        async def _fake_build_result(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            async for event in _self._session_serialize_result(_session):
                yield event

        writes = 0

        def write(root: Path, patches: list[SplicedFilePatch]) -> None:
            nonlocal writes
            writes += 1
            if fail_write and writes == 1:
                raise OSError("temporary write failure")
            _write_patches_to_temp_dir(root, patches)

        with (
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine", _DummyGraphEngine),
            patch(
                "apme_engine.remediation.graph_engine.splice_modifications",
                return_value=[SimpleNamespace(path="play.yml", patched="- name: test\n  debug:\n    msg: hi\n")],
                side_effect=SpliceConflictError("conflicting gate edits") if splice_conflict else None,
            ),
            patch(
                "apme_engine.formatter.format_content",
                return_value=SimpleNamespace(changed=True, formatted="- name: test\n  debug:\n    msg: hi there\n"),
            ),
            patch.object(EngineServicer, "_session_build_result", _fake_build_result),
            patch("apme_engine.daemon.engine_server._write_patches_to_temp_dir", side_effect=write),
            patch(
                "apme_engine.daemon.engine_server._refresh_session_file_violations", new_callable=AsyncMock
            ) as refresh,
        ):
            events: list[SessionEvent] = []
            if fail_write and not splice_conflict:
                with pytest.raises(OSError, match="temporary write failure"):
                    async for event in servicer._session_run_ai_gate(session):
                        events.append(event)
                assert session.pending_file_reassessment == "complete"
                assert len(session.pending_file_patches) == 1
                refresh.assert_not_awaited()
                events.extend([event async for event in servicer._session_replay_state(session)])
            else:
                events = [e async for e in servicer._session_run_ai_gate(session)]

        event_types = [e.WhichOneof("event") for e in events]
        if splice_conflict:
            assert event_types == ["progress", "error"]
            assert events[-1].error.code == "remediation_failed"
            assert events[-1].error.message == "conflicting gate edits"
            assert session.working_files["play.yml"] == session.pre_gate2_files["play.yml"]
            assert not (tmp_path / "play.yml").exists()
            assert session.status != 3
            return
        refresh.assert_awaited_once_with(session)
        assert writes == (2 if fail_write else 1)
        assert event_types == ["progress", "result"]
        assert session.remaining_ai == []
        assert session.remaining_manual == [file_finding]
        assert session.report is not None
        assert session.report.remaining_manual == 1
        assert len(session.report.remaining_violations) == 1
        assert len(events[-1].result.remaining_violations) == 1
        assert session.proposals == {}
        assert "t1-0000" in session.rejected_proposals
        assert session.pre_gate2_files["play.yml"] == b"- name: test\n  debug:\n    msg: hi\n"
        # No AI proposals → complete path may format-sync working_files.
        assert session.working_files["play.yml"] == b"- name: test\n  debug:\n    msg: hi there\n"
        assert (tmp_path / "play.yml").read_text(encoding="utf-8") == "- name: test\n  debug:\n    msg: hi there\n"
        # Gate 2 must not re-run Gate 1 Tier 1; keep AI pending until approval.
        session.graph_engine.remediate.assert_awaited()
        await_args = session.graph_engine.remediate.await_args
        assert await_args is not None
        _args, kwargs = await_args
        assert kwargs.get("skip_tier1") is True
        assert kwargs.get("skip_ai") is False
        assert kwargs.get("interactive") is True

    async def test_ai_gate_does_not_write_working_files_while_awaiting(self, tmp_path: Path) -> None:
        """Pending Gate 2 proposals must not mutate working_files before approve.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import AINodeProposal

        ai_prop = AINodeProposal(
            node_id="play.yml/plays[0]/tasks[0]",
            file_path="play.yml",
            before_yaml="- name: test\n  debug:\n    msg: hi\n",
            after_yaml="- name: test\n  debug:\n    msg: GUTTED\n",
            rule_ids=["L050"],
            explanation="rename",
            confidence=0.9,
            line_start=1,
            line_end=3,
        )

        class _DummyGraphEngine:
            def __init__(self) -> None:
                from apme_engine.remediation.transforms import build_default_registry

                self._registry = build_default_registry()
                self._ai_provider = None
                self._max_ai_attempts = 2
                self.remediate = AsyncMock(
                    return_value=SimpleNamespace(
                        passes=1,
                        fixed=0,
                        remaining_violations=[],
                        fixed_violations=[],
                        oscillation_detected=False,
                        ai_proposals=[ai_prop],
                        tier1_proposals=[],
                    )
                )

        servicer = EngineServicer()
        session = SessionState(session_id="gate-no-leak")
        session.content_graph = ContentGraph()
        session.graph_engine = _DummyGraphEngine()
        baseline = b"- name: test\n  debug:\n    msg: hi\n"
        session.working_files = {"play.yml": baseline}
        session.fix_options = FixOptions(enable_ai=True)
        session.graph_originals = {"play.yml": baseline.decode()}
        session.temp_dir = tmp_path
        (tmp_path / "play.yml").write_bytes(baseline)

        with (
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine", _DummyGraphEngine),
            patch(
                "apme_engine.remediation.graph_engine.splice_modifications",
                return_value=[
                    SimpleNamespace(path="play.yml", patched="- name: test\n  debug:\n    msg: GUTTED\n"),
                ],
            ),
        ):
            events = [e async for e in servicer._session_run_ai_gate(session)]

        assert [e.WhichOneof("event") for e in events] == ["progress", "proposals"]
        assert session.status == 1  # AWAITING_APPROVAL
        assert session.working_files["play.yml"] == baseline
        assert (tmp_path / "play.yml").read_bytes() == baseline
        assert session.pre_gate2_files["play.yml"] == baseline

    async def test_ai_gate_pauses_on_declined_only_proposals(self, tmp_path: Path) -> None:
        """Gate 2 emits ProposalsReady when AI produces only declined rows.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph

        remaining = {
            "rule_id": "L043",
            "file": "play.yml",
            "path": "play.yml/plays[0]/tasks[0]",
            "message": "Fix Jinja2 spacing.",
            "severity": "medium",
            "line": 1,
            "scope": "task",
        }

        class _DummyGraphEngine:
            def __init__(self) -> None:
                from apme_engine.remediation.transforms import build_default_registry

                self._registry = build_default_registry()
                self._ai_provider = None
                self._max_ai_attempts = 2
                self.remediate = AsyncMock(
                    return_value=SimpleNamespace(
                        passes=1,
                        fixed=0,
                        remaining_violations=[remaining],
                        fixed_violations=[],
                        oscillation_detected=False,
                        ai_proposals=[],
                        tier1_proposals=[],
                    )
                )

        servicer = EngineServicer()
        session = SessionState(session_id="gate-declined-only")
        session.content_graph = ContentGraph()
        session.graph_engine = _DummyGraphEngine()
        baseline = b"- name: test\n  command: echo hi\n"
        session.working_files = {"play.yml": baseline}
        session.fix_options = FixOptions(enable_ai=True)
        session.graph_originals = {"play.yml": baseline.decode()}
        session.temp_dir = tmp_path
        (tmp_path / "play.yml").write_bytes(baseline)

        with patch("apme_engine.remediation.graph_engine.GraphRemediationEngine", _DummyGraphEngine):
            events = [e async for e in servicer._session_run_ai_gate(session)]

        assert [e.WhichOneof("event") for e in events] == ["progress", "proposals"]
        assert session.status == 1  # AWAITING_APPROVAL
        assert session.proposals == {}
        assert list(session.review_declined_proposals) == ["ai-declined-0000"]
        emitted = events[1].proposals.proposals
        assert len(emitted) == 1
        assert emitted[0].id == "ai-declined-0000"
        assert emitted[0].status == "declined"
        assert emitted[0].tier == 2
        assert session.working_files["play.yml"] == baseline
        assert (tmp_path / "play.yml").read_bytes() == baseline

    async def test_ai_gate_pauses_on_post_ai_tier1_cleanup(self, tmp_path: Path) -> None:
        """Post-AI deterministic cleanup is staged as g2-t1-* Gate 2 review.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import Tier1NodeProposal

        t1_prop = Tier1NodeProposal(
            node_id="play.yml/plays[0]/tasks[0]",
            file_path="play.yml",
            before_yaml="- name: test\n  command: echo hi\n",
            after_yaml="- name: test\n  ansible.builtin.command:\n    cmd: echo hi\n",
            rule_ids=["L001"],
            violation_summaries=["[L001]: FQCN"],
            line_start=1,
            line_end=2,
            node_type="task",
        )

        class _DummyGraphEngine:
            def __init__(self) -> None:
                from apme_engine.remediation.transforms import build_default_registry

                self._registry = build_default_registry()
                self._ai_provider = None
                self._max_ai_attempts = 2
                self.remediate = AsyncMock(
                    return_value=SimpleNamespace(
                        passes=1,
                        fixed=0,
                        remaining_violations=[],
                        fixed_violations=[],
                        oscillation_detected=False,
                        ai_proposals=[],
                        tier1_proposals=[t1_prop],
                    )
                )

        servicer = EngineServicer()
        session = SessionState(session_id="gate-g2-t1")
        session.content_graph = ContentGraph()
        session.graph_engine = _DummyGraphEngine()
        baseline = b"- name: test\n  command: echo hi\n"
        session.working_files = {"play.yml": baseline}
        session.fix_options = FixOptions(enable_ai=True)
        session.graph_originals = {"play.yml": baseline.decode()}
        session.temp_dir = tmp_path
        (tmp_path / "play.yml").write_bytes(baseline)

        with patch("apme_engine.remediation.graph_engine.GraphRemediationEngine", _DummyGraphEngine):
            events = [e async for e in servicer._session_run_ai_gate(session)]

        assert [e.WhichOneof("event") for e in events] == ["progress", "proposals"]
        assert session.status == 1
        assert list(session.proposals) == ["g2-t1-0000"]
        emitted = events[1].proposals.proposals
        assert emitted[0].id == "g2-t1-0000"
        assert emitted[0].tier == 2
        assert emitted[0].source == "deterministic"
        assert session.working_files["play.yml"] == baseline
        assert (tmp_path / "play.yml").read_bytes() == baseline

    def test_consolidate_gate2_proposals_merges_same_node(self) -> None:
        """AI and post-AI Tier 1 rows for one node become a single proposal."""
        from apme_engine.daemon.engine_server import EngineServicer

        ai_row = Proposal(
            id="ai-0000",
            file="play.yml",
            path="play.yml/plays[0]/tasks[0]",
            rule_id="L050",
            after_text="ai after",
            explanation="AI rewrite",
            tier=2,
            source="ai",
        )
        t1_same = Proposal(
            id="g2-t1-0000",
            file="play.yml",
            path="play.yml/plays[0]/tasks[0]",
            rule_id="L001",
            after_text="t1 after",
            diff_hunk="@@ t1 @@",
            explanation="FQCN cleanup",
            tier=2,
            source="deterministic",
        )
        t1_other = Proposal(
            id="g2-t1-0001",
            file="other.yml",
            path="other.yml/plays[0]/tasks[0]",
            rule_id="M001",
            after_text="other after",
            tier=2,
            source="deterministic",
        )

        merged = EngineServicer._consolidate_gate2_proposals([ai_row], [t1_same, t1_other])
        assert [p.id for p in merged] == ["ai-0000", "g2-t1-0001"]
        assert merged[0].after_text == "t1 after"
        assert merged[0].diff_hunk == "@@ t1 @@"
        assert set(merged[0].rule_id.split(",")) == {"L001", "L050"}
        assert "FQCN cleanup" in merged[0].explanation
        assert merged[1].id == "g2-t1-0001"
