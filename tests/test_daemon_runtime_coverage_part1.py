"""Unit tests for daemon runtime modules with prior coverage gaps."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
import types
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_fake_servers() -> tuple[MagicMock, list[MagicMock]]:
    """Build a fake engine server plus validator servers.

    Returns:
        Tuple of engine server mock and list of validator server mocks.
    """
    engine_server = MagicMock()
    engine_server.wait_for_termination = AsyncMock(return_value=None)
    others = [MagicMock() for _ in range(6)]
    return engine_server, others


def test_launcher_load_rejects_corrupt_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Corrupt daemon.json returns None instead of raising.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text("not-json{{{\n")
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    assert launcher.DaemonState.load() is None


def test_launcher_load_rejects_non_dict_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-dict JSON payload returns None.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text("[1, 2, 3]\n")
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    assert launcher.DaemonState.load() is None


def test_launcher_load_rejects_bad_types(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Uncoercible pid and missing started_at return None.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)

    state_file.write_text(
        json.dumps({"pid": "not-an-int", "engine": "127.0.0.1:50051", "started_at": "x", "version": "v"})
    )
    assert launcher.DaemonState.load() is None

    state_file.write_text(json.dumps({"pid": 123, "engine": "127.0.0.1:50051", "version": "v"}))
    assert launcher.DaemonState.load() is None


def test_launcher_load_missing_file_returns_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent daemon.json returns None.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    assert launcher.DaemonState.load() is None


def test_launcher_write_marker_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Valid /proc starttime writes pid and starttime marker.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    marker = data_dir / "daemon.marker"
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with patch.object(launcher, "_proc_starttime", return_value=777):
        launcher._write_daemon_marker(4242)
    assert marker.read_text().splitlines() == ["4242", "777"]


def test_launcher_proc_starttime_oserror_returns_none() -> None:
    """OSError reading /proc stat returns None."""
    from apme_engine.daemon import launcher

    with patch("apme_engine.daemon.launcher.Path.read_text", side_effect=OSError("no proc")):
        assert launcher._proc_starttime(999999) is None


def test_launcher_proc_starttime_no_rparen_returns_none() -> None:
    """Stat line without ')' returns None."""
    from apme_engine.daemon import launcher

    with patch("apme_engine.daemon.launcher.Path.read_text", return_value="no parens at all"):
        assert launcher._proc_starttime(1) is None


def test_launcher_proc_starttime_short_fields_returns_none() -> None:
    """Stat line with too few fields returns None."""
    from apme_engine.daemon import launcher

    with patch("apme_engine.daemon.launcher.Path.read_text", return_value="1 (x) S 1 2"):
        assert launcher._proc_starttime(1) is None


def test_launcher_proc_starttime_non_int_returns_none() -> None:
    """Non-integer starttime field returns None."""
    from apme_engine.daemon import launcher

    line = "1 (x) S 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 abc"
    with patch("apme_engine.daemon.launcher.Path.read_text", return_value=line):
        assert launcher._proc_starttime(1) is None


def test_launcher_verify_ownership_missing_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Absent marker file is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.setattr(launcher, "_MARKER_FILE", tmp_path / "nope.marker")
    assert launcher._verify_daemon_ownership(123) is False


def test_launcher_verify_ownership_corrupt_marker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-integer marker pid is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("not-a-pid\n1\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    assert launcher._verify_daemon_ownership(123) is False


def test_launcher_verify_ownership_pid_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Marker pid differing from state pid is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("111\n222\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with patch.object(launcher, "_pid_alive", return_value=True):
        assert launcher._verify_daemon_ownership(999) is False


def test_launcher_verify_ownership_dead_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Marker pid for a dead process is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("4242\n999\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with patch.object(launcher, "_pid_alive", return_value=False):
        assert launcher._verify_daemon_ownership(4242) is False


def test_launcher_verify_ownership_bad_starttime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-integer marker starttime is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("4242\nabc\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with patch.object(launcher, "_pid_alive", return_value=True):
        assert launcher._verify_daemon_ownership(4242) is False


def test_launcher_verify_ownership_live_starttime_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unavailable live starttime is not owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("4242\n111\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with (
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_proc_starttime", return_value=None),
    ):
        assert launcher._verify_daemon_ownership(4242) is False


def test_launcher_verify_ownership_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Matching pid and starttime is owned.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    marker = tmp_path / "daemon.marker"
    marker.write_text("4242\n555\n")
    monkeypatch.setattr(launcher, "_MARKER_FILE", marker)
    with (
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_proc_starttime", return_value=555),
    ):
        assert launcher._verify_daemon_ownership(4242) is True


def test_launcher_current_version_ok_and_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Version lookup returns package version or dev fallback.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.setattr(launcher, "pkg_version", lambda _name: "9.9.9")
    assert launcher._current_version() == "9.9.9"

    def _boom(_name: str) -> str:
        raise ValueError("missing")

    monkeypatch.setattr(launcher, "pkg_version", _boom)
    assert launcher._current_version() == "0.0.0-dev"


def test_launcher_pid_alive_true_and_false() -> None:
    """_pid_alive maps kill success/failure to bool."""
    from apme_engine.daemon import launcher

    with patch("apme_engine.daemon.launcher.os.kill", return_value=None):
        assert launcher._pid_alive(1) is True
    with patch("apme_engine.daemon.launcher.os.kill", side_effect=OSError("gone")):
        assert launcher._pid_alive(1) is False


def test_launcher_health_check_ok() -> None:
    """Healthy Engine stub returns True and closes channel."""
    from apme_engine.daemon import launcher

    channel = MagicMock()
    stub = MagicMock()
    stub.Health.return_value = MagicMock(status="ok")
    with (
        patch("grpc.insecure_channel", return_value=channel),
        patch("apme.v1.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        assert launcher._health_check("127.0.0.1:50051", timeout=0.1) is True
    channel.close.assert_called_once()


def test_launcher_health_check_bad_status() -> None:
    """Non-ok status returns False."""
    from apme_engine.daemon import launcher

    channel = MagicMock()
    stub = MagicMock()
    stub.Health.return_value = MagicMock(status="bad")
    with (
        patch("grpc.insecure_channel", return_value=channel),
        patch("apme.v1.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        assert launcher._health_check("127.0.0.1:50051", timeout=0.1) is False


def test_launcher_health_check_exception_returns_false() -> None:
    """RPC exception degrades to False."""
    from apme_engine.daemon import launcher

    channel = MagicMock()
    with (
        patch("grpc.insecure_channel", return_value=channel),
        patch("apme.v1.engine_pb2_grpc.EngineStub", side_effect=RuntimeError("down")),
    ):
        assert launcher._health_check("127.0.0.1:50051", timeout=0.1) is False
    channel.close.assert_called_once()


def test_launcher_run_daemon_all_services(monkeypatch: pytest.MonkeyPatch) -> None:
    """_run_daemon starts every validator, proxy, and engine.

    Servers hang until cancelled: the launcher now fails loudly when the
    engine or proxy task terminates (supervision), so immediate-return
    mocks would deterministically raise RuntimeError instead of proving
    startup. The daemon is run as a task, startup is asserted, then the
    task is cancelled.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    import apme_engine.daemon.launcher as launcher

    engine_server = MagicMock()

    async def _hang_termination() -> None:
        """Block until cancelled (like a real serving daemon)."""
        await asyncio.Event().wait()

    engine_server.wait_for_termination = _hang_termination
    monkeypatch.setattr("apme_engine.log_bridge.install_handler", lambda: None)

    serve_calls: list[tuple[str, str]] = []

    def _track(name: str) -> object:
        async def _fake_serve(addr: str) -> MagicMock:
            serve_calls.append((name, addr))
            return MagicMock()

        return _fake_serve

    monkeypatch.setattr("apme_engine.daemon.native_validator_server.serve", _track("native"))
    monkeypatch.setattr("apme_engine.daemon.opa_validator_server.serve", _track("opa"))
    monkeypatch.setattr("apme_engine.daemon.ansible_validator_server.serve", _track("ansible"))
    monkeypatch.setattr("apme_engine.daemon.gitleaks_validator_server.serve", _track("gitleaks"))
    monkeypatch.setattr("apme_engine.daemon.collection_health_server.serve", _track("collection_health"))
    monkeypatch.setattr("apme_engine.daemon.dep_audit_server.serve", _track("dep_audit"))

    engine_env: dict[str, str | None] = {}

    async def _fake_engine(addr: str) -> MagicMock:
        serve_calls.append(("engine", addr))
        engine_env.update(
            {
                "native": os.environ.get("NATIVE_GRPC_ADDRESS"),
                "opa": os.environ.get("OPA_GRPC_ADDRESS"),
                "ansible": os.environ.get("ANSIBLE_GRPC_ADDRESS"),
                "gitleaks": os.environ.get("GITLEAKS_GRPC_ADDRESS"),
                "collection_health": os.environ.get("COLLECTION_HEALTH_GRPC_ADDRESS"),
                "dep_audit": os.environ.get("DEP_AUDIT_GRPC_ADDRESS"),
            }
        )
        return engine_server

    monkeypatch.setattr("apme_engine.daemon.engine_server.serve", _fake_engine)

    fake_app = object()

    def _fake_create_app() -> object:
        return fake_app

    fake_proxy_mod = types.ModuleType("galaxy_proxy.proxy.server")
    fake_proxy_mod.create_app = _fake_create_app  # type: ignore[attr-defined]
    fake_uvicorn = types.ModuleType("uvicorn")

    class _FakeConfig:
        def __init__(self, *args: object, **kwargs: object) -> None:
            """Record constructor args.

            Args:
                *args: Positional args.
                **kwargs: Keyword args.
            """
            self.host = kwargs.get("host")
            self.port = kwargs.get("port")

    class _FakeServer:
        def __init__(self, config: _FakeConfig) -> None:
            """Record config.

            Args:
                config: Server config carrying the bind host and port.
            """
            self._config = config

        async def serve(self) -> None:
            """Record proxy startup, then hang until cancelled."""
            serve_calls.append(("galaxy_proxy", f"{self._config.host}:{self._config.port}"))
            await asyncio.Event().wait()

    fake_uvicorn.Config = _FakeConfig  # type: ignore[attr-defined]
    fake_uvicorn.Server = _FakeServer  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)
    monkeypatch.setitem(sys.modules, "galaxy_proxy.proxy.server", fake_proxy_mod)

    services = {
        "engine": "127.0.0.1:50051",
        "native": "127.0.0.1:50055",
        "opa": "127.0.0.1:50054",
        "ansible": "127.0.0.1:50053",
        "gitleaks": "127.0.0.1:50056",
        "collection_health": "127.0.0.1:50058",
        "dep_audit": "127.0.0.1:50059",
        "galaxy_proxy": "127.0.0.1:8765",
    }

    import contextlib

    async def _run_and_cancel() -> str | None:
        """Start the daemon, let startup complete, then cancel it.

        Returns:
            The ``APME_GALAXY_PROXY_URL`` env value set during startup.
        """
        task = asyncio.create_task(launcher._run_daemon(services))
        # Wait (bounded) until every serve stub has been awaited,
        # including the galaxy proxy's uvicorn server: the proxy app
        # build hops through an executor thread, so a fixed number of
        # event-loop turns cannot guarantee startup completed before
        # cancellation.
        deadline = time.monotonic() + 5.0
        while len(serve_calls) < 8 and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return os.environ.get("APME_GALAXY_PROXY_URL")

    old_env = dict(os.environ)
    launcher_env_vars = (
        "NATIVE_GRPC_ADDRESS",
        "OPA_GRPC_ADDRESS",
        "ANSIBLE_GRPC_ADDRESS",
        "GITLEAKS_GRPC_ADDRESS",
        "COLLECTION_HEALTH_GRPC_ADDRESS",
        "DEP_AUDIT_GRPC_ADDRESS",
        "APME_GALAXY_PROXY_URL",
    )
    try:
        # A pre-set variable would mask a missing launcher export, so
        # start from a clean slate for the validator addresses and the
        # proxy URL the launcher is expected to export.
        for var in launcher_env_vars:
            os.environ.pop(var, None)
        proxy_url = asyncio.run(_run_and_cancel())
    finally:
        os.environ.clear()
        os.environ.update(old_env)
    assert proxy_url == "http://127.0.0.1:8765"
    assert sorted(serve_calls) == sorted(
        (name, services[name])
        for name in (
            "native",
            "opa",
            "ansible",
            "gitleaks",
            "collection_health",
            "dep_audit",
            "galaxy_proxy",
            "engine",
        )
    )
    # Each validator must receive its own address, and the engine must
    # be advertised the same addresses through the fan-out env vars.
    assert engine_env == {
        "native": services["native"],
        "opa": services["opa"],
        "ansible": services["ansible"],
        "gitleaks": services["gitleaks"],
        "collection_health": services["collection_health"],
        "dep_audit": services["dep_audit"],
    }


def test_launcher_start_unlocked_stops_stale_then_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stale recorded daemon is stopped before forking a replacement.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    monkeypatch.setattr(launcher, "_HEALTH_POLL_INTERVAL", 0.001)

    stale = launcher.DaemonState(
        pid=1111, engine="127.0.0.1:50051", version="x", started_at=datetime.now(UTC).isoformat(), services={}
    )
    healthy = {
        "engine": {"ok": True},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=stale),
        patch.object(launcher, "_pid_alive", return_value=False),
        patch.object(launcher, "_stop_daemon_unlocked", return_value=True) as stop_mock,
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=healthy),
    ):
        state = launcher._start_daemon_unlocked()
    stop_mock.assert_called_once()
    assert state.pid == 4242


def test_launcher_child_keyboard_interrupt_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Forked child swallows KeyboardInterrupt then exits zero.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")

    def _raise_kb(_services: object) -> None:
        raise KeyboardInterrupt

    def _fake_exit(_code: int) -> None:
        raise SystemExit(_code)

    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=0),
        patch("apme_engine.daemon.launcher.os.setsid", return_value=0),
        patch("apme_engine.daemon.launcher.os.dup2", return_value=None),
        patch("apme_engine.daemon.launcher.asyncio.run", side_effect=_raise_kb),
        patch("apme_engine.daemon.launcher.os._exit", side_effect=_fake_exit),
        pytest.raises(SystemExit),
    ):
        launcher._start_daemon_unlocked()


def test_launcher_child_exception_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Forked child logs crashes then exits non-zero.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")

    def _raise_runtime(_services: object) -> None:
        raise RuntimeError("boom")

    def _fake_exit(_code: int) -> None:
        raise SystemExit(_code)

    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=0),
        patch("apme_engine.daemon.launcher.os.setsid", return_value=0),
        patch("apme_engine.daemon.launcher.os.dup2", return_value=None),
        patch("apme_engine.daemon.launcher.asyncio.run", side_effect=_raise_runtime),
        patch("apme_engine.daemon.launcher.os._exit", side_effect=_fake_exit),
        pytest.raises(SystemExit) as exc_info,
    ):
        launcher._start_daemon_unlocked()
    assert exc_info.value.code == 1


def test_launcher_start_poll_pid_dies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll loop raises when the child dies before health.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    bad = {
        "engine": {"ok": False},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=bad),
        patch.object(launcher, "_pid_alive", return_value=False),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
        pytest.raises(RuntimeError, match="exited before becoming healthy"),
    ):
        launcher._start_daemon_unlocked()


def test_launcher_start_poll_zombie_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll loop detects an exited-but-unreaped child as dead.

    A zombie still satisfies ``kill(pid, 0)``, so the poll must also check the
    /proc state or it waits out the full health timeout for a dead daemon.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    bad = {
        "engine": {"ok": False},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=bad),
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_proc_is_zombie", return_value=True),
        patch.object(launcher, "_reap_daemon_child") as reap_mock,
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
        pytest.raises(RuntimeError, match="exited before becoming healthy"),
    ):
        launcher._start_daemon_unlocked()
    reap_mock.assert_called_once_with(4242)


def test_launcher_start_poll_timeout_kills_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll timeout stops the child and raises.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    bad = {
        "engine": {"ok": False},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=bad),
        patch.object(launcher, "_pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher.time.monotonic", side_effect=[0.0, 1000.0]),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
        patch.object(launcher, "_stop_daemon_unlocked", return_value=True) as stop_mock,
        pytest.raises(RuntimeError, match="did not become healthy"),
    ):
        launcher._start_daemon_unlocked()
    stop_mock.assert_called_once()


def test_launcher_stop_no_state_returns_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stopping with no state file returns False.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    assert launcher._stop_daemon_unlocked() is False


def test_launcher_stop_unowned_removes_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Unowned state is removed without signaling.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    with patch.object(launcher, "_verify_daemon_ownership", return_value=False):
        assert launcher._stop_daemon_unlocked() is False
    assert not state_file.exists()


def test_launcher_stop_sigkill_after_grace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Stubborn child gets SIGKILL after the grace loop.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    kills: list[int] = []
    with (
        patch.object(launcher, "_verify_daemon_ownership", return_value=True),
        patch.object(launcher, "_pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher.os.kill", side_effect=lambda pid, sig: kills.append(int(sig))),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
    ):
        assert launcher._stop_daemon_unlocked() is True
    assert signal.SIGTERM in kills
    assert signal.SIGKILL in kills


def test_launcher_stop_kill_oserror_suppressed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OSError during signaling still removes state and returns True.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    with (
        patch.object(launcher, "_verify_daemon_ownership", return_value=True),
        patch.object(launcher, "_pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher.os.kill", side_effect=OSError("gone")),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
    ):
        assert launcher._stop_daemon_unlocked() is True


def test_launcher_startup_window_branches() -> None:
    """Startup window handles invalid, naive, recent, and old timestamps."""
    from apme_engine.daemon.launcher import DaemonState, _is_within_startup_window

    bad = DaemonState(pid=1, engine="e", version="v", started_at="not-a-time")
    assert _is_within_startup_window(bad) is False

    naive = DaemonState(pid=1, engine="e", version="v", started_at=datetime.now(UTC).replace(tzinfo=None).isoformat())
    assert _is_within_startup_window(naive) is True

    recent = DaemonState(pid=1, engine="e", version="v", started_at=datetime.now(UTC).isoformat())
    assert _is_within_startup_window(recent) is True

    old = DaemonState(pid=1, engine="e", version="v", started_at=(datetime.now(UTC) - timedelta(hours=1)).isoformat())
    assert _is_within_startup_window(old) is False


def test_launcher_status_no_state_and_dead_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Status returns None for missing state and reaps dead pids.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    assert launcher._daemon_status_unlocked() is None

    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    with patch.object(launcher, "_pid_alive", return_value=False):
        assert launcher._daemon_status_unlocked() is None
    assert not state_file.exists()


def test_launcher_status_healthy_returns_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Healthy engine check returns the recorded state.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    with (
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_health_check", return_value=True),
    ):
        state = launcher._daemon_status_unlocked()
    assert state is not None
    assert state.pid == 4242


def test_launcher_ensure_env_var_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit APME_ENGINE_ADDRESS short-circuits discovery.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.setenv("APME_ENGINE_ADDRESS", "10.0.0.1:50051")
    with patch.object(launcher, "_daemon_status_unlocked") as status_mock:
        assert launcher.ensure_daemon() == "10.0.0.1:50051"
    status_mock.assert_not_called()


def test_launcher_ensure_reuses_version_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Matching version returns the existing engine address.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.delenv("APME_ENGINE_ADDRESS", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    state = launcher.DaemonState(pid=1, engine="127.0.0.1:50051", version="9.9.9", started_at="x")
    with (
        patch.object(launcher, "_daemon_status_unlocked", return_value=state),
        patch.object(launcher, "_current_version", return_value="9.9.9"),
        patch.object(launcher, "_start_daemon_unlocked") as start_mock,
    ):
        assert launcher.ensure_daemon() == "127.0.0.1:50051"
    start_mock.assert_not_called()


def test_launcher_ensure_restarts_on_version_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Version drift stops the old daemon and starts a fresh one.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.delenv("APME_ENGINE_ADDRESS", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    old = launcher.DaemonState(pid=1, engine="127.0.0.1:50051", version="old", started_at="x")
    new = launcher.DaemonState(pid=2, engine="127.0.0.1:50051", version="new", started_at="x")
    with (
        patch.object(launcher, "_daemon_status_unlocked", return_value=old),
        patch.object(launcher, "_current_version", return_value="new"),
        patch.object(launcher, "_stop_daemon_unlocked", return_value=True) as stop_mock,
        patch.object(launcher, "_start_daemon_unlocked", return_value=new),
    ):
        assert launcher.ensure_daemon() == "127.0.0.1:50051"
    stop_mock.assert_called_once()


def test_launcher_ensure_autostarts_when_absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing daemon triggers autostart.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    monkeypatch.delenv("APME_ENGINE_ADDRESS", raising=False)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    new = launcher.DaemonState(pid=2, engine="127.0.0.1:50051", version="v", started_at="x")
    with (
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_start_daemon_unlocked", return_value=new),
    ):
        assert launcher.ensure_daemon() == "127.0.0.1:50051"


def test_health_body_empty_is_unhealthy() -> None:
    """Blank bodies are unhealthy."""
    from apme_engine.daemon.health_check import _http_health_body_ok

    assert _http_health_body_ok("") is False
    assert _http_health_body_ok("   \n  ") is False
    assert _http_health_body_ok("not json") is False


def test_health_stub_protocol_callable() -> None:
    """Protocol Health placeholder executes."""

    class _Impl:
        def Health(self, req: object, timeout: float = 5.0) -> object:
            """Echo stub.

            Args:
                req: Request object.
                timeout: Timeout seconds.

            Returns:
                Placeholder response.
            """
            return {"req": req, "timeout": timeout}

    impl = _Impl()
    assert impl.Health(object(), timeout=1.0) is not None


def test_derive_addresses_with_and_without_port() -> None:
    """Derivation keeps explicit engine addr and handles bare hosts."""
    from apme_engine.daemon.health_check import _derive_addresses

    with_port = _derive_addresses("10.0.0.1:50051")
    assert with_port["engine"] == "10.0.0.1:50051"
    assert with_port["native"] == "10.0.0.1:50055"
    assert with_port["galaxy_proxy"] == "http://10.0.0.1:8765"

    bare = _derive_addresses("myhost")
    assert bare["native"] == "myhost:50055"
    assert bare["galaxy_proxy"] == "http://myhost:8765"


def test_check_grpc_health_success_ok() -> None:
    """OK status maps to ok True."""
    from apme_engine.daemon import health_check

    channel = MagicMock()
    channel.close = MagicMock()
    stub = MagicMock()
    stub.Health.return_value = MagicMock(status="ok")
    with patch("apme_engine.daemon.health_check.grpc.insecure_channel", return_value=channel):
        result = health_check.check_grpc_health("127.0.0.1:1", lambda _ch: stub, timeout=0.1)
    assert result["ok"] is True
    assert result["error"] is None
    channel.close.assert_called_once()


def test_check_grpc_health_success_not_ok() -> None:
    """Non-ok status maps to ok False."""
    from apme_engine.daemon import health_check

    channel = MagicMock()
    stub = MagicMock()
    stub.Health.return_value = MagicMock(status="bad")
    with patch("apme_engine.daemon.health_check.grpc.insecure_channel", return_value=channel):
        result = health_check.check_grpc_health("127.0.0.1:1", lambda _ch: stub, timeout=0.1)
    assert result["ok"] is False
