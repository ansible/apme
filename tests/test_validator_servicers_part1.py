"""Tests for unified Validator gRPC servicers (OPA wrapper, Native, Ansible migration).

All servicers are now async (grpc.aio), so tests use pytest-asyncio.
"""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme.v1 import common_pb2, validate_pb2
from apme_engine.daemon import engine_scan
from apme_engine.engine.models import YAMLDict


class FakeGrpcContext:
    """Minimal stub for grpc.ServicerContext. Use cast when passing to servicers."""

    def set_code(self, code: type) -> None:
        """Stub for set_code.

        Args:
            code: gRPC status code type.
        """
        pass

    def set_details(self, details: str) -> None:
        """Stub for set_details.

        Args:
            details: Error details string.
        """
        pass


class TestOpaValidatorServicer:
    """Tests for OPA validator gRPC servicer (in-process via OpaValidator)."""

    async def test_validate_runs_opa_and_returns_violations(self) -> None:
        """Validate runs OPA via subprocess and returns violations."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer

        hierarchy: YAMLDict = {"hierarchy": [{"tree_type": "playbook", "nodes": []}]}
        violations = [{"rule_id": "L024", "severity": "low", "message": "m", "file": "f.yml", "line": 1, "path": "p"}]

        request = validate_pb2.ValidateRequest(
            request_id="test-req-1",
            hierarchy_payload=json.dumps(hierarchy).encode(),
        )

        servicer = OpaValidatorServicer()

        with patch("apme_engine.daemon.opa_validator_server._run_opa", return_value=violations):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.violations[0].rule_id == "L024"  # type: ignore[attr-defined]
        assert resp.request_id == "test-req-1"  # type: ignore[attr-defined]

    async def test_validate_returns_diagnostics(self) -> None:
        """Validate returns ValidatorDiagnostics with rule timings."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer

        violations = [
            {"rule_id": "L024", "severity": "low", "message": "m1", "file": "a.yml", "line": 1, "path": ""},
            {"rule_id": "L024", "severity": "low", "message": "m2", "file": "a.yml", "line": 5, "path": ""},
            {"rule_id": "L007", "severity": "low", "message": "m3", "file": "b.yml", "line": 3, "path": ""},
        ]

        request = validate_pb2.ValidateRequest(
            request_id="diag-opa-1",
            hierarchy_payload=json.dumps({"hierarchy": []}).encode(),
        )
        servicer = OpaValidatorServicer()

        with patch("apme_engine.daemon.opa_validator_server._run_opa", return_value=violations):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        diag = resp.diagnostics  # type: ignore[attr-defined]
        assert diag.validator_name == "opa"
        assert diag.request_id == "diag-opa-1"
        assert diag.violations_found == 3
        assert diag.total_ms > 0

        rule_ids = [rt.rule_id for rt in diag.rule_timings]
        assert "L007" in rule_ids
        assert "L024" in rule_ids
        l024_timing = next(rt for rt in diag.rule_timings if rt.rule_id == "L024")
        assert l024_timing.violations == 2

    async def test_validate_empty_payload_returns_empty(self) -> None:
        """Validate with empty payload returns empty violations."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer

        request = validate_pb2.ValidateRequest(request_id="test-req-2")
        servicer = OpaValidatorServicer()

        with patch("apme_engine.daemon.opa_validator_server._run_opa", return_value=[]):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 0  # type: ignore[attr-defined]
        assert resp.request_id == "test-req-2"  # type: ignore[attr-defined]
        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        assert resp.diagnostics.violations_found == 0  # type: ignore[attr-defined]

    async def test_validate_opa_error_returns_infra_violation(self) -> None:
        """Validate returns R902 when OPA evaluation fails."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer
        from apme_engine.daemon.validator_errors import PUBLIC_VALIDATOR_ERROR, RULE_VALIDATOR_FAILURE

        request = validate_pb2.ValidateRequest(
            request_id="test-req-3",
            hierarchy_payload=json.dumps({"hierarchy": []}).encode(),
        )

        servicer = OpaValidatorServicer()
        with patch(
            "apme_engine.daemon.opa_validator_server._run_opa", side_effect=RuntimeError("opa binary not found")
        ):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]
        assert resp.violations[0].message == PUBLIC_VALIDATOR_ERROR  # type: ignore[attr-defined]

    async def test_validate_opa_infra_error_returns_infra_violation(self) -> None:
        """Validate returns R902 when OPA infrastructure fails."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer
        from apme_engine.daemon.validator_errors import PUBLIC_VALIDATOR_ERROR, RULE_VALIDATOR_FAILURE
        from apme_engine.opa_client import OpaInfrastructureError

        request = validate_pb2.ValidateRequest(
            request_id="test-req-3b",
            hierarchy_payload=json.dumps({"hierarchy": []}).encode(),
        )

        servicer = OpaValidatorServicer()
        with patch(
            "apme_engine.daemon.opa_validator_server._run_opa",
            side_effect=OpaInfrastructureError("OPA binary is not available"),
        ):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]
        assert resp.violations[0].message == PUBLIC_VALIDATOR_ERROR  # type: ignore[attr-defined]

    async def test_health_returns_ok(self) -> None:
        """Health always returns ok (no external dependency)."""
        from apme_engine.daemon.opa_validator_server import OpaValidatorServicer

        servicer = OpaValidatorServicer()
        resp = await servicer.Health(common_pb2.HealthRequest(), FakeGrpcContext())  # type: ignore[arg-type]
        assert resp.status == "ok"


class TestNativeValidatorServicer:
    """Tests for Native validator gRPC servicer."""

    async def test_validate_graph_path_returns_violations(self) -> None:
        """Validate deserializes ContentGraph and runs GraphRules."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        request = validate_pb2.ValidateRequest(
            request_id="native-1",
            content_graph_data=graph_data,
        )

        mock_result = _GraphRunResult(
            violations=[
                {
                    "rule_id": "L026",
                    "severity": "low",
                    "message": "non-fqcn",
                    "file": "f.yml",
                    "line": 5,
                    "path": "p",
                    "source": "native",
                },
            ],
        )

        servicer = NativeValidatorServicer()
        with patch("apme_engine.daemon.native_validator_server._run_graph", return_value=mock_result) as mock_run:
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.violations[0].rule_id == "L026"  # type: ignore[attr-defined]
        assert resp.request_id == "native-1"  # type: ignore[attr-defined]
        mock_run.assert_called_once_with(graph_data, None, [], [], source_files=None)

    async def test_validate_passes_graph_rule_opt_in(self) -> None:
        """graph_rule_opt_in from ValidateRequest is forwarded to _run_graph."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()
        request = validate_pb2.ValidateRequest(
            request_id="native-opt-in",
            content_graph_data=graph_data,
            graph_rule_opt_in=["R402", "R404"],
        )
        mock_result = _GraphRunResult(violations=[])

        servicer = NativeValidatorServicer()
        with patch("apme_engine.daemon.native_validator_server._run_graph", return_value=mock_result) as mock_run:
            await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        mock_run.assert_called_once_with(graph_data, None, ["R402", "R404"], [], source_files=None)

    async def test_validate_passes_enforced_rule_ids(self) -> None:
        """enforced_rule_ids from ValidateRequest reaches _run_graph."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()
        request = validate_pb2.ValidateRequest(
            request_id="native-enforced",
            content_graph_data=graph_data,
            enforced_rule_ids=["L026"],
        )
        mock_result = _GraphRunResult(violations=[])

        servicer = NativeValidatorServicer()
        with patch("apme_engine.daemon.native_validator_server._run_graph", return_value=mock_result) as mock_run:
            await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        mock_run.assert_called_once_with(graph_data, None, [], ["L026"], source_files=None)

    async def test_validate_returns_diagnostics(self) -> None:
        """Validate returns ValidatorDiagnostics with violation count."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        request = validate_pb2.ValidateRequest(
            request_id="diag-native-1",
            content_graph_data=graph_data,
        )

        mock_result = _GraphRunResult(
            violations=[
                {
                    "rule_id": "L026",
                    "severity": "low",
                    "message": "m1",
                    "file": "f.yml",
                    "line": 1,
                    "path": "",
                    "source": "native",
                },
                {
                    "rule_id": "L030",
                    "severity": "low",
                    "message": "m2",
                    "file": "f.yml",
                    "line": 3,
                    "path": "",
                    "source": "native",
                },
            ],
        )

        servicer = NativeValidatorServicer()
        with patch("apme_engine.daemon.native_validator_server._run_graph", return_value=mock_result):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        diag = resp.diagnostics  # type: ignore[attr-defined]
        assert diag.validator_name == "native"
        assert diag.request_id == "diag-native-1"
        assert diag.violations_found == 2
        assert diag.total_ms > 0

    async def test_validate_no_graph_data_returns_empty(self) -> None:
        """Validate with no content_graph_data returns empty violations."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer

        request = validate_pb2.ValidateRequest(request_id="native-2")
        servicer = NativeValidatorServicer()

        resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 0  # type: ignore[attr-defined]

    async def test_validate_bad_graph_data_returns_infra_violation(self) -> None:
        """Validate with invalid content_graph_data returns R902."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer
        from apme_engine.daemon.validator_errors import PUBLIC_VALIDATOR_ERROR, RULE_VALIDATOR_FAILURE

        request = validate_pb2.ValidateRequest(
            request_id="native-3",
            content_graph_data=b"not-valid-json{{{",
        )
        servicer = NativeValidatorServicer()
        resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]
        assert resp.violations[0].message == PUBLIC_VALIDATOR_ERROR  # type: ignore[attr-defined]

    async def test_health_returns_ok(self) -> None:
        """Health returns ok for Native validator."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer

        servicer = NativeValidatorServicer()
        resp = await servicer.Health(common_pb2.HealthRequest(), FakeGrpcContext())  # type: ignore[arg-type]
        assert resp.status == "ok"

    def test_run_graph_with_dirty_ids_calls_rescan_dirty(self) -> None:
        """_run_graph with dirty_node_ids uses rescan_dirty instead of full scan."""
        from apme_engine.daemon.native_validator_server import _run_graph
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        with (
            patch("apme_engine.daemon.native_validator_server.load_graph_rules", return_value=([], [])),
            patch("apme_engine.daemon.native_validator_server.rescan_dirty") as mock_rescan,
            patch("apme_engine.daemon.native_validator_server.graph_scan") as mock_scan,
        ):
            from apme_engine.graph.scanner import GraphScanReport

            mock_rescan.return_value = GraphScanReport()
            result = _run_graph(graph_data, frozenset({"node-x"}), enforced_rule_ids=["L026"])

        mock_rescan.assert_called_once()
        assert mock_rescan.call_args.kwargs["enforced_rule_ids"] == ["L026"]
        mock_scan.assert_not_called()
        assert result.violations == []

    def test_run_graph_without_dirty_ids_calls_full_scan(self) -> None:
        """_run_graph without dirty_node_ids uses full graph_scan."""
        from apme_engine.daemon.native_validator_server import _run_graph
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        with (
            patch("apme_engine.daemon.native_validator_server.load_graph_rules", return_value=([], [])),
            patch("apme_engine.daemon.native_validator_server.rescan_dirty") as mock_rescan,
            patch("apme_engine.daemon.native_validator_server.graph_scan") as mock_scan,
        ):
            from apme_engine.graph.scanner import GraphScanReport

            mock_scan.return_value = GraphScanReport()
            result = _run_graph(graph_data)

        mock_scan.assert_called_once()
        mock_rescan.assert_not_called()
        assert result.violations == []

    async def test_validate_dirty_node_ids_triggers_rescan(self) -> None:
        """Validate with dirty_node_ids calls rescan_dirty instead of full scan."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        request = validate_pb2.ValidateRequest(
            request_id="native-dirty-1",
            content_graph_data=graph_data,
            dirty_node_ids=["node-a", "node-b"],
        )

        mock_result = _GraphRunResult(violations=[])

        servicer = NativeValidatorServicer()
        with patch(
            "apme_engine.daemon.native_validator_server._run_graph",
            return_value=mock_result,
        ) as mock_run:
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        mock_run.assert_called_once()
        _data, dirty_arg, opt_in_arg, enforced_arg = mock_run.call_args[0]
        assert dirty_arg == frozenset({"node-a", "node-b"})
        assert opt_in_arg == []
        assert enforced_arg == []
        assert mock_run.call_args.kwargs == {"source_files": None}
        assert len(resp.violations) == 0  # type: ignore[attr-defined]

    async def test_validate_empty_dirty_node_ids_triggers_full_scan(self) -> None:
        """Validate with empty dirty_node_ids calls full graph scan."""
        from apme_engine.daemon.native_validator_server import NativeValidatorServicer, _GraphRunResult
        from apme_engine.graph.content_graph import ContentGraph

        graph = ContentGraph()
        graph_data = json.dumps(graph.to_dict()).encode()

        request = validate_pb2.ValidateRequest(
            request_id="native-full-1",
            content_graph_data=graph_data,
        )

        mock_result = _GraphRunResult(violations=[])

        servicer = NativeValidatorServicer()
        with patch(
            "apme_engine.daemon.native_validator_server._run_graph",
            return_value=mock_result,
        ) as mock_run:
            await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        mock_run.assert_called_once()
        _data, dirty_arg, opt_in_arg, enforced_arg = mock_run.call_args[0]
        assert dirty_arg is None
        assert opt_in_arg == []
        assert enforced_arg == []
        assert mock_run.call_args.kwargs == {"source_files": None}


class TestGitleaksValidatorServicerDiagnostics:
    """Tests for Gitleaks validator diagnostics."""

    async def test_validate_returns_diagnostics(self) -> None:
        """Validate returns ValidatorDiagnostics with rule timings."""
        from apme_engine.daemon.gitleaks_validator_server import GitleaksValidatorServicer

        request = validate_pb2.ValidateRequest(
            request_id="diag-gl-1",
            files=[common_pb2.File(path="test.yml", content=b"password: hunter2\n")],
        )

        mock_violations: list[dict[str, str | int | list[int] | bool | None]] = [
            {"rule_id": "R502", "severity": "critical", "message": "secret", "file": "test.yml", "line": 1, "path": ""},
        ]

        servicer = GitleaksValidatorServicer()
        with patch("apme_engine.daemon.gitleaks_validator_server._run_scan", return_value=(mock_violations, 1)):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        diag = resp.diagnostics  # type: ignore[attr-defined]
        assert diag.validator_name == "gitleaks"
        assert diag.request_id == "diag-gl-1"
        assert diag.violations_found == 1
        assert diag.total_ms > 0
        assert len(diag.rule_timings) == 1
        assert diag.rule_timings[0].rule_id == "gitleaks_subprocess"
        assert "nodes_scanned" in diag.metadata
        assert diag.metadata["nodes_scanned"] == "1"

    async def test_validate_empty_files_no_diagnostics(self) -> None:
        """Validate with empty files returns empty violations."""
        from apme_engine.daemon.gitleaks_validator_server import GitleaksValidatorServicer

        request = validate_pb2.ValidateRequest(request_id="diag-gl-2")
        servicer = GitleaksValidatorServicer()
        resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]
        assert len(resp.violations) == 0  # type: ignore[attr-defined]


class TestAnsibleValidatorServicerMigration:
    """Verify Ansible validator now uses the unified Validator service."""

    def test_servicer_extends_validator_servicer(self) -> None:
        """AnsibleValidatorServicer has Validate method from base."""
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer

        assert hasattr(AnsibleValidatorServicer, "Validate")

    def test_serve_is_async(self) -> None:
        """AnsibleValidator serve is an async coroutine."""
        import inspect

        from apme_engine.daemon.ansible_validator_server import serve

        assert inspect.iscoroutinefunction(serve)

    async def test_validate_returns_diagnostics(self) -> None:
        """Validate returns ValidatorDiagnostics with ansible metadata."""
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer, _AnsibleResult
        from apme_engine.validators.ansible import AnsibleRuleTiming, AnsibleRunResult

        request = validate_pb2.ValidateRequest(
            request_id="diag-ans-1",
            ansible_core_version="2.18",
            files=[common_pb2.File(path="playbook.yml", content=b"---\n- hosts: all\n  tasks: []\n")],
        )

        mock_result = _AnsibleResult(
            run_result=AnsibleRunResult(
                violations=[
                    {
                        "rule_id": "L057",
                        "severity": "error",
                        "message": "syntax",
                        "file": "playbook.yml",
                        "line": 1,
                        "path": "",
                    },
                ],
                rule_timings=[
                    AnsibleRuleTiming(rule_id="L057", elapsed_ms=120.0, violations=1),
                ],
            ),
            ansible_core_version="2.18",
        )

        servicer = AnsibleValidatorServicer()
        with patch("apme_engine.daemon.ansible_validator_server._run_ansible_validate", return_value=mock_result):
            resp = await servicer.Validate(request, FakeGrpcContext())  # type: ignore[arg-type]

        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        diag = resp.diagnostics  # type: ignore[attr-defined]
        assert diag.validator_name == "ansible"
        assert diag.request_id == "diag-ans-1"
        assert diag.violations_found == 1
        assert diag.total_ms > 0
        assert len(diag.rule_timings) == 1
        assert diag.rule_timings[0].rule_id == "L057"
        assert diag.rule_timings[0].elapsed_ms == pytest.approx(120.0)
        assert diag.metadata["ansible_core_version"] == "2.18"

    async def test_validate_stream_reassembles_request_before_validation(self) -> None:
        """The streamed transport reconstructs the unary request losslessly."""
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer, _AnsibleResult
        from apme_engine.validators.ansible import AnsibleRunResult

        request = validate_pb2.ValidateRequest(
            request_id="streamed-ans-1",
            ansible_core_version="2.18",
            hierarchy_payload=b'{"hierarchy": []}',
            files=[common_pb2.File(path="plugin.py", content=b"plugin source")],
        )
        serialized = request.SerializeToString()

        async def chunks() -> AsyncIterator[validate_pb2.ValidateRequestChunk]:
            """Yield deliberately small pieces of a serialized request.

            Yields:
                validate_pb2.ValidateRequestChunk: A part of the serialized request.
            """
            for offset in range(0, len(serialized), 7):
                yield validate_pb2.ValidateRequestChunk(serialized_request_chunk=serialized[offset : offset + 7])

        result = _AnsibleResult(run_result=AnsibleRunResult(violations=[]), ansible_core_version="2.18")
        with patch("apme_engine.daemon.ansible_validator_server._run_ansible_validate", return_value=result) as run:
            response = await AnsibleValidatorServicer().ValidateStream(chunks(), FakeGrpcContext())  # type: ignore[arg-type]

        assert response.diagnostics.request_id == "streamed-ans-1"  # type: ignore[attr-defined]
        sent_files = run.call_args.args[0]
        assert [(file.path, file.content) for file in sent_files] == [("plugin.py", b"plugin source")]


class TestEngineFanOut:
    """Verify Engine uses async fan-out for all backends."""

    async def test_call_validator_uses_async_channel(self) -> None:
        """_call_validator uses grpc.aio channel and returns violations."""
        from apme_engine.daemon.engine_scan import _call_validator

        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=False)

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(request_id="engine-1")
                result = await _call_validator("localhost:50055", request)

        mock_stub.Validate.assert_called_once()
        assert result.violations == []

    async def test_call_validator_streams_oversized_request_in_bounded_chunks(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Large Ansible requests use the stream endpoint with bounded messages.

        Args:
            monkeypatch: Fixture used to lower the limits for this test.
        """
        from apme_engine.daemon.engine_scan import _call_validator

        monkeypatch.setattr(engine_scan, "_GRPC_MAX_MSG", 16)
        monkeypatch.setattr(engine_scan, "_GRPC_STREAM_CHUNK_BYTES", 13)
        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=False)
        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock()
        mock_stub.ValidateStream = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(
                    request_id="large-ansible-context",
                    hierarchy_payload=b"hierarchy" * 8,
                    files=[common_pb2.File(path="plugins/module.py", content=b"source" * 8)],
                )
                result = await _call_validator("localhost:50055", request, stream_large_request=True)

        chunks = [chunk async for chunk in mock_stub.ValidateStream.call_args.args[0]]
        assert all(len(chunk.serialized_request_chunk) <= 13 for chunk in chunks)
        reconstructed = validate_pb2.ValidateRequest.FromString(
            b"".join(chunk.serialized_request_chunk for chunk in chunks)
        )
        assert reconstructed == request
        mock_stub.Validate.assert_not_called()
        assert result.violations == []

    async def test_call_validator_captures_diagnostics(self) -> None:
        """_call_validator captures diagnostics from response."""
        from apme_engine.daemon.engine_scan import _call_validator

        diag = common_pb2.ValidatorDiagnostics(
            validator_name="native",
            total_ms=42.0,
            violations_found=5,
        )
        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=True)
        mock_resp.diagnostics = diag

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(request_id="engine-diag-1")
                result = await _call_validator("localhost:50055", request)

        assert result.diagnostics is not None
        assert result.diagnostics.validator_name == "native"
        assert result.diagnostics.total_ms == 42.0

    async def test_call_validator_propagates_dirty_node_ids(self) -> None:
        """_call_validator round-trips dirty_node_ids in the ValidateRequest."""
        from apme_engine.daemon.engine_scan import _call_validator

        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=False)

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(
                    request_id="rescan-1",
                    content_graph_data=b'{"version":1}',
                    dirty_node_ids=["node-a", "node-b"],
                )
                await _call_validator("localhost:50055", request)

        call_args = mock_stub.Validate.call_args
        sent_request = call_args[0][0]
        assert list(sent_request.dirty_node_ids) == ["node-a", "node-b"]

    async def test_rescan_sends_dirty_node_ids_to_native_on_the_wire(self) -> None:
        """Rescan-style request forwards sorted dirty_node_ids with rescan request_id."""
        from apme_engine.daemon.engine_scan import _call_validator

        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=False)

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(
                    request_id="scan-1-rescan",
                    content_graph_data=b'{"version":1}',
                    dirty_node_ids=sorted({"node-b", "node-a"}),
                )
                await _call_validator("localhost:50055", request)

        call_args = mock_stub.Validate.call_args
        sent_request = call_args[0][0]
        assert list(sent_request.dirty_node_ids) == ["node-a", "node-b"]
        assert sent_request.request_id == "scan-1-rescan"

    # NOTE: import-absence source-substring checks
    # (test_engine_no_longer_imports_native_validator,
    # test_engine_no_longer_imports_opa_client) were removed: they assert on
    # production source text, so they pass even when wiring is broken. The
    # engine/validator service boundary is a deployment concern, not a unit
    # test assertion — enforce it via packaging review if needed.

    async def test_call_validator_propagates_request_id_on_the_wire(self) -> None:
        """_call_validator forwards request_id to the validator stub."""
        from apme_engine.daemon.engine_scan import _call_validator

        mock_resp = MagicMock()
        mock_resp.violations = []
        mock_resp.HasField = MagicMock(return_value=False)

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(return_value=mock_resp)

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                request = validate_pb2.ValidateRequest(
                    request_id="scan-42",
                    content_graph_data=b'{"version":1}',
                )
                await _call_validator("localhost:50055", request)

        call_args = mock_stub.Validate.call_args
        sent_request = call_args[0][0]
        assert sent_request.request_id == "scan-42"

    def test_engine_serve_is_async(self) -> None:
        """Engine serve function is an async coroutine."""
        import inspect

        from apme_engine.daemon.engine_server import serve

        assert inspect.iscoroutinefunction(serve)

    async def test_validator_diagnostics_aggregate_into_scan_diagnostics(self) -> None:
        """Diagnostics surfaced by _call_validator aggregate into ScanDiagnostics."""
        from apme.v1 import engine_pb2
        from apme_engine.daemon.engine_scan import _call_validator

        def _resp_with_diag(name: str) -> MagicMock:
            diag = common_pb2.ValidatorDiagnostics(
                validator_name=name,
                total_ms=10.0,
                violations_found=1,
            )
            resp = MagicMock()
            resp.violations = []
            resp.HasField = MagicMock(return_value=True)
            resp.diagnostics = diag
            return resp

        mock_stub = MagicMock()
        mock_stub.Validate = AsyncMock(side_effect=[_resp_with_diag("native"), _resp_with_diag("opa")])

        with patch("apme_engine.daemon.engine_server.grpc.aio.insecure_channel") as mock_channel:
            mock_channel_instance = MagicMock()
            mock_channel_instance.close = AsyncMock()
            mock_channel.return_value = mock_channel_instance
            with patch("apme_engine.daemon.engine_scan.validate_pb2_grpc.ValidatorStub", return_value=mock_stub):
                collected = []
                for _ in range(2):
                    request = validate_pb2.ValidateRequest(request_id="agg-1")
                    result = await _call_validator("localhost:50055", request)
                    assert result.diagnostics is not None
                    collected.append(result.diagnostics)

        scan_diag = engine_pb2.ScanDiagnostics(validators=collected, total_ms=50.0)
        assert len(scan_diag.validators) == 2
        assert {v.validator_name for v in scan_diag.validators} == {"native", "opa"}


class TestGrpcAioConsistency:
    """Verify all servers use grpc.aio."""

    @pytest.mark.parametrize(
        "module_path",
        [
            "apme_engine.daemon.engine_server",
            "apme_engine.daemon.native_validator_server",
            "apme_engine.daemon.opa_validator_server",
            "apme_engine.daemon.ansible_validator_server",
            "apme_engine.daemon.gitleaks_validator_server",
        ],
    )  # type: ignore[untyped-decorator]
    def test_serve_is_async_coroutine(self, module_path: str) -> None:
        """Each module's serve function is async.

        Args:
            module_path: Parametrized module path string (e.g. apme_engine.daemon.engine_server).

        """
        import importlib
        import inspect

        mod = importlib.import_module(str(module_path))
        assert inspect.iscoroutinefunction(mod.serve), f"{module_path}.serve should be async"

    @pytest.mark.parametrize(
        "module_path",
        [
            "apme_engine.daemon.engine_server",
            "apme_engine.daemon.native_validator_server",
            "apme_engine.daemon.opa_validator_server",
            "apme_engine.daemon.ansible_validator_server",
            "apme_engine.daemon.gitleaks_validator_server",
        ],
    )  # type: ignore[untyped-decorator]
    def test_server_uses_grpc_aio(self, module_path: str) -> None:
        """Each module uses grpc.aio in source.

        Args:
            module_path: Parametrized module path string (e.g. apme_engine.daemon.engine_server).

        """
        import importlib

        mod = importlib.import_module(module_path)
        source = Path(str(mod.__file__)).read_text()
        assert "grpc.aio" in source, f"{module_path} should use grpc.aio"

    @pytest.mark.parametrize(
        "module_path",
        [
            "apme_engine.daemon.native_validator_server",
            "apme_engine.daemon.opa_validator_server",
            "apme_engine.daemon.ansible_validator_server",
            "apme_engine.daemon.gitleaks_validator_server",
        ],
    )  # type: ignore[untyped-decorator]
    def test_validator_echoes_request_id(self, module_path: str) -> None:
        """Validator modules handle request_id in source.

        Args:
            module_path: Parametrized module path string (e.g. apme_engine.daemon.native_validator_server).

        """
        import importlib

        mod = importlib.import_module(module_path)
        source = Path(str(mod.__file__)).read_text()
        assert "request_id" in source, f"{module_path} should handle request_id"

    @pytest.mark.parametrize(
        "module_path",
        [
            "apme_engine.daemon.native_validator_server",
            "apme_engine.daemon.opa_validator_server",
            "apme_engine.daemon.ansible_validator_server",
            "apme_engine.daemon.gitleaks_validator_server",
        ],
    )  # type: ignore[untyped-decorator]
    def test_validator_returns_diagnostics(self, module_path: str) -> None:
        """Validator modules build ValidatorDiagnostics in response.

        Args:
            module_path: Parametrized module path string (e.g. apme_engine.daemon.native_validator_server).

        """
        import importlib

        mod = importlib.import_module(str(module_path))
        source = Path(str(mod.__file__ or "")).read_text()
        assert "ValidatorDiagnostics" in source, f"{module_path} should build ValidatorDiagnostics"
        assert "diagnostics=" in source, f"{module_path} should set diagnostics= in response"


class TestRequestIdPropagation:
    """Verify request_id flows through the proto contract."""

    def test_validate_request_has_request_id_field(self) -> None:
        """ValidateRequest has request_id field."""
        req = validate_pb2.ValidateRequest(request_id="abc-123")
        assert req.request_id == "abc-123"

    def test_validate_response_has_request_id_field(self) -> None:
        """ValidateResponse has request_id field."""
        resp = validate_pb2.ValidateResponse(request_id="abc-123")
        assert resp.request_id == "abc-123"  # type: ignore[attr-defined]

    def test_validate_response_has_diagnostics_field(self) -> None:
        """ValidateResponse has diagnostics field."""
        diag = common_pb2.ValidatorDiagnostics(
            validator_name="test",
            total_ms=10.0,
            violations_found=2,
        )
        resp = validate_pb2.ValidateResponse(
            request_id="abc-123",
            diagnostics=diag,
        )
        assert resp.HasField("diagnostics")  # type: ignore[attr-defined]
        assert resp.diagnostics.validator_name == "test"  # type: ignore[attr-defined]
        assert resp.diagnostics.total_ms == 10.0  # type: ignore[attr-defined]
