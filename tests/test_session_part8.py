"""Tests for session management and FixSession bidirectional stream (ADR-028).

Part 1: SessionState and SessionStore unit tests (no gRPC, no server).
Part 2: FixSession helper method tests (async generators, no server).
Part 3: FixSession RPC integration tests (full servicer with mocked pipeline).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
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


class TestSessionRescanBridge:
    """Tests for the validator bridge (rescan_fn) wired into _session_graph_remediate.

    PR 5: Verifies that _session_graph_remediate constructs a bridge
    closure and passes it to GraphRemediationEngine as rescan_fn.
    """

    @pytest.mark.parametrize("argspec_rule", ["L058", "L059"])  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize("coverage_state", ["incomplete", "complete", "missing", "malformed"])  # type: ignore[untyped-decorator]
    async def test_bridge_passed_to_graph_engine_as_rescan_fn(
        self, tmp_path: Path, argspec_rule: str, coverage_state: str
    ) -> None:
        """Bridge closure is constructed and passed into GraphRemediationEngine as rescan_fn.

        Args:
            tmp_path: Pytest temporary directory fixture.
            argspec_rule: Rule whose severity override must also apply on rescan.
            coverage_state: Independent coverage metadata from the Ansible RPC.
        """
        from unittest.mock import MagicMock

        from apme.v1.common_pb2 import SEVERITY_HIGH, ValidatorDiagnostics
        from apme.v1.engine_pb2 import RuleConfig
        from apme_engine.argspec_coverage import ARGSPEC_COVERAGE_KEY, ARGSPEC_RULE_IDS, encode_argspec_coverage
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
        from apme_engine.remediation.graph_engine import FilePatch as EngineFilePatch
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        yaml_content = "- name: Install\n  apt:\n    name: nginx\n    state: present\n"
        patched_content = "- name: Install\n  ansible.builtin.apt:\n    name: nginx\n    state: present\n"
        play_file = tmp_path / "play.yml"
        play_file.write_text(yaml_content)

        graph = ContentGraph()
        graph.add_node(
            ContentNode(
                identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
                file_path=str(play_file),
                yaml_lines=yaml_content,
            )
        )

        session = SessionState(session_id="test-bridge")
        session.working_files = {"play.yml": yaml_content.encode()}
        session.original_files = dict(session.working_files)

        scan_call_count = [0]

        async def scan_fn(paths: list[str]) -> list[ViolationDict]:
            scan_call_count[0] += 1
            if scan_call_count[0] == 1:
                return [{"rule_id": "L001", "message": "Use FQCN", "file": "play.yml", "line": 2, "source": "native"}]
            return []

        mock_report = GraphFixReport(passes=1, fixed=1, nodes_modified=1, fixed_violations=[])
        mock_patches = [
            EngineFilePatch(
                path=str(play_file),
                original=yaml_content,
                patched=patched_content,
                diff="",
                rule_ids=["L001"],
            )
        ]

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        captured_rescan_fn: list[object] = [None]

        def capture_gre_init(*args: object, **kwargs: object) -> MagicMock:
            captured_rescan_fn[0] = kwargs.get("rescan_fn")
            mock_engine = MagicMock()
            mock_engine.remediate = AsyncMock(return_value=mock_report)
            return mock_engine

        configs: list[object] = [
            RuleConfig(rule_id=argspec_rule, enabled=True, severity=SEVERITY_HIGH),
            RuleConfig(rule_id="L001", enabled=False),
        ]
        if argspec_rule == "L059":
            configs.append(RuleConfig(rule_id="L058", enabled=False))

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch(
                "apme_engine.remediation.graph_engine.GraphRemediationEngine",
                side_effect=capture_gre_init,
            ),
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=mock_patches),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
            patch(
                "apme_engine.daemon.engine_server._refresh_session_file_violations", new_callable=AsyncMock
            ) as refresh,
        ):
            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-bridge-1",
                registry=MagicMock(),
                scan_fn=scan_fn,
                captured_graph=[graph],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
                rule_configs=configs,
            ):
                events.append(event)

        refresh.assert_awaited_once_with(session)
        assert captured_rescan_fn[0] is not None, "rescan_fn must be passed to engine"
        assert callable(captured_rescan_fn[0])

        # Rescans retain configuration and local plugins from the same upload.
        import json
        import threading

        from apme_engine.daemon.engine_scan import _ValidatorResult
        from apme_engine.engine import graph_opa_payload
        from apme_engine.graph.content_graph import EdgeType

        play = ContentNode(
            identity=NodeIdentity(path="play.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.file": {"mode": "0644"}}},
        )
        second = ContentNode(
            identity=NodeIdentity(path="play.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            module="ansible.builtin.file",
            module_options={"path": "/tmp/second"},
        )
        graph.add_node(play)
        graph.add_node(second)
        graph.add_edge(play.node_id, "play.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)
        graph.add_edge(play.node_id, second.node_id, EdgeType.CONTAINS)
        event_loop_thread = threading.get_ident()
        serialization_threads: list[int] = []
        original_context_builder = graph_opa_payload._build_module_defaults_contexts

        def record_context_builder(g: ContentGraph) -> object:
            serialization_threads.append(threading.get_ident())
            return original_context_builder(g)

        session.venv_path = "/session/venv"
        session.working_files.update(
            {
                "ansible.cfg": b"[defaults]\nlibrary = ./library\n",
                "library/apt.py": b"# local\n",
                "docs/large-unrelated.bin": b"x" * (50 * 1024 * 1024 + 1),
            }
        )
        dirty_ids = frozenset({"play.yml/plays[0]/tasks[0]", second.node_id})
        coverage = {"play.yml/plays[0]/tasks[0]": ARGSPEC_RULE_IDS} if coverage_state == "incomplete" else {}
        diagnostics = None
        if coverage_state != "missing":
            diagnostics = ValidatorDiagnostics(
                metadata={
                    ARGSPEC_COVERAGE_KEY: "[]" if coverage_state == "malformed" else encode_argspec_coverage(coverage)
                }
            )
        disabled_findings: list[ViolationDict] = []
        if argspec_rule == "L059":
            disabled_findings.append({"rule_id": "L058", "severity": "warning", "path": "play.yml/plays[0]/tasks[0]"})
        with (
            patch.dict(
                os.environ,
                {"NATIVE_GRPC_ADDRESS": "native", "OPA_GRPC_ADDRESS": "opa", "ANSIBLE_GRPC_ADDRESS": "ansible"},
            ),
            patch("apme_engine.daemon.engine_scan._call_validator", new_callable=AsyncMock) as call_validator,
            patch.object(graph_opa_payload, "_build_module_defaults_contexts", side_effect=record_context_builder),
        ):
            call_validator.return_value = _ValidatorResult(
                violations=[
                    {
                        "rule_id": argspec_rule,
                        "severity": "error",
                        "path": "play.yml/plays[0]/tasks[0]",
                        "message": "Missing required parameter 'path' for ansible.builtin.file",
                    },
                    {"rule_id": "L001", "severity": "error", "path": "play.yml/plays[0]/tasks[0]"},
                    *disabled_findings,
                ],
                diagnostics=diagnostics,
            )
            rescanned = await captured_rescan_fn[0](graph, dirty_ids)
        assert rescanned.violations
        assert {finding["rule_id"] for finding in rescanned.violations} == {argspec_rule}
        assert all(finding["severity"] == "high" for finding in rescanned.violations)
        expected = {"*": ARGSPEC_RULE_IDS} if coverage_state in {"missing", "malformed"} else coverage
        assert rescanned.unassessed == expected
        assert len(serialization_threads) == 1
        assert serialization_threads[0] != event_loop_thread
        request = next(call.args[1] for call in call_validator.call_args_list if call.args[0] == "ansible")
        task_payload = json.loads(request.hierarchy_payload)["hierarchy"][0]["nodes"]
        assert {node["key"] for node in task_payload} == dirty_ids
        assert all(node["module_defaults_contexts"] == [[play.options["module_defaults"]]] for node in task_payload)
        assert {file.path: file.content for file in request.files} == {
            "ansible.cfg": b"[defaults]\nlibrary = ./library\n",
            "library/apt.py": b"# local\n",
        }
        assert request.ByteSize() < 50 * 1024 * 1024
        assert set(request.dirty_node_ids) == dirty_ids
        ansible_call = next(call for call in call_validator.call_args_list if call.args[0] == "ansible")
        assert ansible_call.kwargs["stream_large_request"] is True
        native_request = next(call.args[1] for call in call_validator.call_args_list if call.args[0] == "native")
        opa_request = next(call.args[1] for call in call_validator.call_args_list if call.args[0] == "opa")
        assert native_request.content_graph_data and not native_request.hierarchy_payload
        assert opa_request.hierarchy_payload and not opa_request.content_graph_data and not opa_request.files

        if coverage_state == "complete" and argspec_rule == "L058":
            from apme_engine.daemon.engine_scan import GraphTransportError

            for backend in ("native", "gitleaks"):

                async def overflow(
                    address: str, request: object, *, _backend: str = backend, **kwargs: object
                ) -> _ValidatorResult:
                    """Fail one rescan transport without inventing clean coverage.

                    Args:
                        address: Validator endpoint label.
                        request: Complete rescan input.
                        _backend: Endpoint whose transport limit is exceeded.
                        **kwargs: Per-validator transport settings.

                    Returns:
                        An empty response from unaffected validators.

                    Raises:
                        GraphTransportError: The selected request cannot be sent.
                    """
                    if address == _backend:
                        raise GraphTransportError("Complete request exceeds transport; validation is incomplete")
                    return _ValidatorResult()

                with (
                    patch.dict(
                        os.environ,
                        {
                            "NATIVE_GRPC_ADDRESS": "native",
                            "OPA_GRPC_ADDRESS": "opa",
                            "ANSIBLE_GRPC_ADDRESS": "ansible",
                            "GITLEAKS_GRPC_ADDRESS": "gitleaks",
                        },
                    ),
                    patch("apme_engine.daemon.engine_scan._call_validator", side_effect=overflow),
                    pytest.raises(GraphTransportError, match="validation is incomplete"),
                ):
                    await captured_rescan_fn[0](graph, dirty_ids)

    async def test_bridge_uses_correct_rules_dir(self, tmp_path: Path) -> None:
        """load_graph_rules is called with the native rules directory.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        play_file = tmp_path / "play.yml"
        play_file.write_text("- name: OK\n  ansible.builtin.debug:\n    msg: hi\n")

        session = SessionState(session_id="test-rules-dir")
        session.working_files = {"play.yml": play_file.read_bytes()}
        session.original_files = dict(session.working_files)

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        captured_rules_dir: list[str | None] = [None]

        def mock_load_graph_rules(rules_dir: str = "", **kwargs: object) -> tuple[list[object], list[str]]:
            captured_rules_dir[0] = rules_dir
            return [], []

        async def async_scan_fn_rules(_paths: list[str]) -> list[ViolationDict]:
            return []

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", side_effect=mock_load_graph_rules),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=GraphFixReport())

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-rules-dir",
                registry=MagicMock(),
                scan_fn=async_scan_fn_rules,
                captured_graph=[ContentGraph()],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        rules_dir = captured_rules_dir[0]
        assert rules_dir is not None, "load_graph_rules must be called with rules_dir"
        assert rules_dir.endswith("graph/rules"), f"Expected graph rules dir, got: {captured_rules_dir[0]}"
