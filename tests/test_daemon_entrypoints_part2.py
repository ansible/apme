"""Unit tests for daemon entrypoints, validator gRPC helper, and CLI wrappers."""

from __future__ import annotations

import argparse
import json
from unittest.mock import AsyncMock, MagicMock, patch

import grpc
import pytest
from pytest import CaptureFixture

from apme_engine.cli.health import run_health_check
from apme_engine.daemon.launcher import DaemonState


def _make_server() -> MagicMock:
    """Create a fake gRPC server with an awaitable termination method.

    Returns:
        Fake server mock with ``wait_for_termination`` as AsyncMock.
    """
    server: MagicMock = MagicMock()
    server.wait_for_termination = AsyncMock(return_value=None)
    return server


def _daemon_state(
    pid: int = 4242,
    engine: str = "127.0.0.1:50051",
    version: str = "0.1.0",
    started_at: str = "2026-01-01T00:00:00+00:00",
    services: dict[str, str] | None = None,
) -> DaemonState:
    """Build a DaemonState with sensible defaults.

    Args:
        pid: Daemon process ID.
        engine: Engine gRPC address.
        version: Installed version string.
        started_at: ISO-format start timestamp.
        services: Service name to address map.

    Returns:
        DaemonState instance for daemon_cmd tests.

    """
    return DaemonState(
        pid=pid,
        engine=engine,
        version=version,
        started_at=started_at,
        services=dict(services) if services is not None else {"engine": "127.0.0.1:50051"},
    )


def _health_args(**overrides: object) -> argparse.Namespace:
    """Build CLI args for the health-check subcommand.

    Args:
        **overrides: Argument overrides.

    Returns:
        Parsed-args namespace for ``run_health_check``.

    """
    defaults: dict[str, object] = {"json": False, "timeout": 5.0}
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


class TestHealthCheck:
    """Tests for the health-check subcommand (stub/channel mocked, no network)."""

    def test_health_ok_text_output(self, capsys: CaptureFixture[str]) -> None:
        """Healthy engine plus downstream prints a checkmark table.

        Args:
            capsys: Pytest capture fixture.
        """
        svc: MagicMock = MagicMock()
        svc.name = "native"
        svc.status = "ok"
        svc.address = "127.0.0.1:50055"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [svc]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
        ):
            run_health_check(_health_args(json=False, timeout=5.0))
        out = capsys.readouterr().out
        assert "engine" in out
        assert "native" in out
        assert "\u2714" in out
        channel.close.assert_called_once()

    def test_health_ok_json_output(self, capsys: CaptureFixture[str]) -> None:
        """Healthy engine with --json prints machine-readable results.

        Args:
            capsys: Pytest capture fixture.
        """
        svc: MagicMock = MagicMock()
        svc.name = "opa"
        svc.status = "ok"
        svc.address = "127.0.0.1:50054"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [svc]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
        ):
            run_health_check(_health_args(json=True, timeout=5.0))
        payload = json.loads(capsys.readouterr().out)
        assert payload["engine"]["status"] == "ok"
        assert payload["opa"]["status"] == "ok"
        channel.close.assert_called_once()

    def test_health_ok_diagnostic_suffix_passes(self, capsys: CaptureFixture[str]) -> None:
        """Healthy optional validators with ``ok (…)`` statuses exit 0.

        Regression for issue #936: Gitleaks and Dep Audit report tool
        versions in their success status; the checkmark, exit code, and
        output detail must all reflect a healthy service.

        Args:
            capsys: Pytest capture fixture.
        """
        gitleaks: MagicMock = MagicMock()
        gitleaks.name = "gitleaks"
        gitleaks.status = "ok (gitleaks v8.30.1)"
        gitleaks.address = "127.0.0.1:50056"
        dep_audit: MagicMock = MagicMock()
        dep_audit.name = "dep_audit"
        dep_audit.status = "ok (pip-audit 2.10.0)"
        dep_audit.address = "127.0.0.1:50059"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [gitleaks, dep_audit]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
        ):
            run_health_check(_health_args(json=False, timeout=5.0))
        out = capsys.readouterr().out
        assert "\u2714" in out
        assert "\u2718" not in out
        assert "ok (gitleaks v8.30.1)" in out
        assert "ok (pip-audit 2.10.0)" in out
        channel.close.assert_called_once()

    def test_health_text_output_renders_statuses_on_one_line(self, capsys: CaptureFixture[str]) -> None:
        """Text rows never emit raw newlines from a status string.

        A status carrying embedded control characters must not be able to
        forge additional health rows in text output; control characters
        render as spaces.

        Args:
            capsys: Pytest capture fixture.
        """
        hostile: MagicMock = MagicMock()
        hostile.name = "gitleaks"
        hostile.status = "error: probe failed\n  \u2714 engine ok \u202e\x9b"
        hostile.address = "127.0.0.1:50056"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [hostile]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
            pytest.raises(SystemExit) as exc_info,
        ):
            run_health_check(_health_args(json=False, timeout=5.0))
        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "\u2718 gitleaks" in out
        # One line per service: the embedded newline must not create a
        # forged healthy row, and non-printable characters (newline, bidi
        # override, C1 control) render as spaces.
        assert out.count("\n") == 2
        assert "\u202e" not in out
        assert "\x9b" not in out
        assert "error: probe failed   \u2714 engine ok" in out
        channel.close.assert_called_once()

    def test_health_ok_diagnostic_suffix_json_preserves_detail(self, capsys: CaptureFixture[str]) -> None:
        """JSON output keeps the diagnostic suffix verbatim for healthy services.

        Args:
            capsys: Pytest capture fixture.
        """
        svc: MagicMock = MagicMock()
        svc.name = "dep_audit"
        svc.status = "ok (pip-audit 2.10.0)"
        svc.address = "127.0.0.1:50059"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [svc]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
        ):
            run_health_check(_health_args(json=True, timeout=5.0))
        payload = json.loads(capsys.readouterr().out)
        assert payload["dep_audit"]["status"] == "ok (pip-audit 2.10.0)"
        channel.close.assert_called_once()

    def test_health_not_ok_exits_1(self) -> None:
        """Any non-ok service status exits 1 even when the RPC succeeds."""
        svc: MagicMock = MagicMock()
        svc.name = "native"
        svc.status = "unhealthy"
        svc.address = "127.0.0.1:50055"
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = [svc]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
            pytest.raises(SystemExit) as exc_info,
        ):
            run_health_check(_health_args(json=False, timeout=5.0))
        assert exc_info.value.code == 1
        channel.close.assert_called_once()

    def test_health_rpc_error_text_exits_1(self, capsys: CaptureFixture[str]) -> None:
        """RPC failure without --json writes to stderr and exits 1.

        Args:
            capsys: Pytest capture fixture.
        """
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(side_effect=grpc.RpcError("boom"))
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
            pytest.raises(SystemExit) as exc_info,
        ):
            run_health_check(_health_args(json=False, timeout=5.0))
        assert exc_info.value.code == 1
        assert "error" in capsys.readouterr().err
        channel.close.assert_called_once()

    def test_health_rpc_error_json_exits_1(self, capsys: CaptureFixture[str]) -> None:
        """RPC failure with --json prints an error payload and exits 1.

        Args:
            capsys: Pytest capture fixture.
        """
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(side_effect=grpc.RpcError("boom"))
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
            pytest.raises(SystemExit) as exc_info,
        ):
            run_health_check(_health_args(json=True, timeout=5.0))
        assert exc_info.value.code == 1
        payload = json.loads(capsys.readouterr().out)
        assert "error" in payload["engine"]["status"]
        channel.close.assert_called_once()

    def test_health_uses_default_timeout(self) -> None:
        """Missing timeout attribute falls back to 5 seconds."""
        resp: MagicMock = MagicMock()
        resp.status = "ok"
        resp.downstream = []
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
        ):
            run_health_check(argparse.Namespace(json=False))
        _, kwargs = stub.Health.call_args
        assert kwargs["timeout"] == 5.0
        channel.close.assert_called_once()

    def test_health_unhealthy_symbol_for_down_service(self, capsys: CaptureFixture[str]) -> None:
        """Down services render the cross mark before the command exits 1.

        Args:
            capsys: Pytest capture fixture.
        """
        svc: MagicMock = MagicMock()
        svc.name = "ansible"
        svc.status = "down"
        svc.address = "127.0.0.1:50053"
        resp: MagicMock = MagicMock()
        resp.status = "down"
        resp.downstream = [svc]
        stub: MagicMock = MagicMock()
        stub.Health = MagicMock(return_value=resp)
        channel: MagicMock = MagicMock()
        channel.close = MagicMock(return_value=None)
        with (
            patch(
                "apme_engine.cli.health.resolve_engine",
                return_value=(channel, "127.0.0.1:50051"),
            ),
            patch("apme_engine.cli.health.engine_pb2_grpc.EngineStub", return_value=stub),
            pytest.raises(SystemExit) as exc_info,
        ):
            run_health_check(_health_args(json=False, timeout=1.0))
        assert exc_info.value.code == 1
        assert "\u2718" in capsys.readouterr().out
