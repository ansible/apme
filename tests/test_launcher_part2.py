"""Tests for apme_engine.daemon.launcher port-conflict guard and state loading."""

from __future__ import annotations

import asyncio
import ctypes
import json
import socket
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pytest import MonkeyPatch

from apme_engine.daemon.launcher import (
    _VALIDATOR_SERVICES,
    _start_validator_service,
    daemon_status,
)


def _getifaddrs_available() -> bool:
    """Return whether the host exposes both interface enumeration calls.

    Returns:
        Whether both getifaddrs and freeifaddrs are available.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
    except OSError:
        return False
    return hasattr(libc, "getifaddrs") and hasattr(libc, "freeifaddrs")


def _ephemeral_port() -> int:
    """Allocate and release an ephemeral port, returning its number.

    Returns:
        An unused TCP port number.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
        return port


def _first_non_loopback_ipv4() -> str | None:
    """Return a non-loopback IPv4 address assigned to this host, if any.

    Returns:
        An IPv4 string, or ``None`` when only loopback is available.
    """
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET, socket.SOCK_STREAM):
            raw_ip = info[4][0]
            if isinstance(raw_ip, str) and raw_ip and not raw_ip.startswith("127."):
                return raw_ip
    except OSError:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 1))
            raw_ip = sock.getsockname()[0]
            if isinstance(raw_ip, str) and raw_ip and not raw_ip.startswith("127."):
                return raw_ip
    except OSError:
        pass
    return None


def test_daemon_status_preserves_starting_daemon(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Owned daemon within the startup window is not stopped on failed health.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from datetime import UTC, datetime

    data_dir = tmp_path / "apme-data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    marker_file = data_dir / "daemon.marker"
    state_file.write_text(
        json.dumps(
            {
                "pid": 4242,
                "engine": "127.0.0.1:50051",
                "version": "0.1.0",
                "started_at": datetime.now(UTC).isoformat(),
            }
        )
        + "\n"
    )
    marker_file.write_text("4242\n1\n")
    monkeypatch.setattr("apme_engine.daemon.launcher._DATA_DIR", data_dir)
    monkeypatch.setattr("apme_engine.daemon.launcher._STATE_FILE", state_file)
    monkeypatch.setattr("apme_engine.daemon.launcher._MARKER_FILE", marker_file)

    with (
        patch("apme_engine.daemon.launcher._pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher._health_check", return_value=False),
        patch("apme_engine.daemon.launcher._verify_daemon_ownership", return_value=True),
        patch("apme_engine.daemon.launcher._stop_daemon_unlocked") as stop_mock,
        pytest.raises(RuntimeError, match="still starting"),
    ):
        daemon_status()

    stop_mock.assert_not_called()
    assert state_file.exists()


def test_start_daemon_returns_existing_healthy_without_fork(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A healthy recorded daemon is reused instead of forking again.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from datetime import UTC, datetime

    data_dir = tmp_path / "apme-data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    marker_file = data_dir / "daemon.marker"
    state_file.write_text(
        json.dumps(
            {
                "pid": 4242,
                "engine": "127.0.0.1:50051",
                "version": "0.1.0",
                "started_at": datetime.now(UTC).isoformat(),
            }
        )
        + "\n"
    )
    marker_file.write_text("4242\n1\n")
    monkeypatch.setattr("apme_engine.daemon.launcher._DATA_DIR", data_dir)
    monkeypatch.setattr("apme_engine.daemon.launcher._STATE_FILE", state_file)
    monkeypatch.setattr("apme_engine.daemon.launcher._MARKER_FILE", marker_file)

    with (
        patch("apme_engine.daemon.launcher._pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher._health_check", return_value=True),
        patch("apme_engine.daemon.launcher.os.fork") as fork_mock,
    ):
        from apme_engine.daemon.launcher import start_daemon

        state = start_daemon()

    fork_mock.assert_not_called()
    assert state.pid == 4242
    assert state.engine == "127.0.0.1:50051"


def test_concurrent_start_daemon_single_fork(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Concurrent start_daemon calls serialize on the lifecycle lock.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import threading

    data_dir = tmp_path / "apme-data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    marker_file = data_dir / "daemon.marker"
    monkeypatch.setattr("apme_engine.daemon.launcher._DATA_DIR", data_dir)
    monkeypatch.setattr("apme_engine.daemon.launcher._STATE_FILE", state_file)
    monkeypatch.setattr("apme_engine.daemon.launcher._MARKER_FILE", marker_file)
    monkeypatch.setattr("apme_engine.daemon.launcher._HEALTH_POLL_INTERVAL", 0.001)

    fork_count = 0
    fork_lock = threading.Lock()

    def counting_fork() -> int:
        nonlocal fork_count
        with fork_lock:
            fork_count += 1
        return 4242 + fork_count

    def fake_write(pid: int) -> None:
        marker_file.write_text(f"{pid}\n1\n")
        state_file.write_text(
            json.dumps(
                {
                    "pid": pid,
                    "engine": "127.0.0.1:50051",
                    "version": "0.1.0",
                    "started_at": "2026-08-05T00:00:00Z",
                    "services": {"engine": "127.0.0.1:50051"},
                }
            )
            + "\n"
        )

    health = {
        "engine": {"ok": True},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }

    errors: list[Exception] = []

    def run_start() -> None:
        try:
            from apme_engine.daemon.launcher import start_daemon

            start_daemon()
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - surfaced after join
            errors.append(exc)

    with (
        patch("apme_engine.daemon.launcher._require_proc_identity"),
        patch("apme_engine.daemon.launcher._assert_ports_free"),
        patch("apme_engine.daemon.launcher._pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher._health_check", return_value=True),
        patch("apme_engine.daemon.launcher.os.fork", side_effect=counting_fork),
        patch("apme_engine.daemon.launcher._write_daemon_marker", side_effect=fake_write),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=health),
    ):
        threads = [threading.Thread(target=run_start) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert not errors
    assert fork_count == 1


@pytest.mark.parametrize(
    ("service_name", "module_path", "expected_label"),
    [
        ("native", "apme_engine.daemon.native_validator_server", "Native validator"),
        ("opa", "apme_engine.daemon.opa_validator_server", "OPA validator"),
        ("ansible", "apme_engine.daemon.ansible_validator_server", "Ansible validator"),
        ("gitleaks", "apme_engine.daemon.gitleaks_validator_server", "Gitleaks validator"),
        ("collection_health", "apme_engine.daemon.collection_health_server", "Collection Health validator"),
        ("dep_audit", "apme_engine.daemon.dep_audit_server", "Dep Audit validator"),
    ],
)
def test_start_validator_service_dispatches_typed_lazy_loader(
    monkeypatch: MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    service_name: str,
    module_path: str,
    expected_label: str,
) -> None:
    """_start_validator_service lazily imports each validator's typed serve().

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        capsys: Pytest stderr capture fixture.
        service_name: Validator key in ``_VALIDATOR_SERVICES``.
        module_path: Fully qualified validator server module path.
        expected_label: Expected display label written to stderr.
    """
    fake_server = MagicMock(name=f"{service_name}-server")
    received: list[str] = []

    async def _fake_serve(address: str) -> MagicMock:
        received.append(address)
        return fake_server

    monkeypatch.setattr(f"{module_path}.serve", _fake_serve)
    address = "127.0.0.1:50999"

    server = asyncio.run(_start_validator_service(service_name, address))

    assert service_name in _VALIDATOR_SERVICES
    assert server is fake_server
    assert received == [address]
    assert capsys.readouterr().err == f"  {expected_label} on {address}\n"


def test_start_validator_service_unknown_key_raises_key_error() -> None:
    """_start_validator_service raises KeyError for an unknown validator name."""
    with pytest.raises(KeyError):
        asyncio.run(_start_validator_service("nonexistent", "127.0.0.1:50999"))
