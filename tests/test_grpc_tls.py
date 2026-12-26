"""Unit tests for Engine gRPC TLS policy (issue #509, ADR-081)."""

from __future__ import annotations

import ipaddress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import grpc
import grpc.aio
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from grpc_health.v1 import health, health_pb2, health_pb2_grpc

from apme_engine.daemon.grpc_tls import (
    EngineTlsConfigError,
    aio_engine_channel,
    engine_client_credentials,
    engine_server_credentials,
    reset_tls_config_state,
    sync_engine_channel,
)

_SERVER_CERT_ENV = "APME_ENGINE_TLS_CERT_FILE"
_SERVER_KEY_ENV = "APME_ENGINE_TLS_KEY_FILE"
_SERVER_CA_ENV = "APME_ENGINE_TLS_CLIENT_CA_FILE"
_CLIENT_CA_ENV = "APME_ENGINE_CLIENT_TLS_CA_FILE"
_CLIENT_CERT_ENV = "APME_ENGINE_CLIENT_TLS_CERT_FILE"
_CLIENT_KEY_ENV = "APME_ENGINE_CLIENT_TLS_KEY_FILE"

_ALL_TLS_ENV = [
    _SERVER_CERT_ENV,
    _SERVER_KEY_ENV,
    _SERVER_CA_ENV,
    _CLIENT_CA_ENV,
    _CLIENT_CERT_ENV,
    _CLIENT_KEY_ENV,
]


def _clear_tls_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset every TLS variable.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    for var in _ALL_TLS_ENV:
        monkeypatch.delenv(var, raising=False)


# ── Certificate fixtures ─────────────────────────────────────────────


def _make_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    """Generate a self-signed CA certificate and key.

    Returns:
        (certificate, private key) pair.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "apme-test-ca")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def _make_leaf(
    ca_cert: x509.Certificate, ca_key: rsa.RSAPrivateKey, cn: str
) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    """Issue a leaf certificate signed by the test CA.

    Args:
        ca_cert: CA certificate.
        ca_key: CA private key.
        cn: Common name for the leaf.

    Returns:
        (certificate, private key) pair.
    """
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)]))
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName(cn), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    return cert, key


def _cert_pem(cert: x509.Certificate) -> bytes:
    """Serialize a certificate to PEM.

    Args:
        cert: Certificate to serialize.

    Returns:
        PEM bytes.
    """
    return cert.public_bytes(serialization.Encoding.PEM)


def _key_pem(key: rsa.RSAPrivateKey) -> bytes:
    """Serialize a private key to PEM.

    Args:
        key: Private key to serialize.

    Returns:
        PEM bytes (PKCS8, unencrypted).
    """
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


class CertBundle:
    """CA plus server/client leaf pairs materialised on disk."""

    def __init__(self, tmp_path: Path) -> None:
        """Generate CA and leaf pairs under a temp directory.

        Args:
            tmp_path: Per-test temporary directory.
        """
        ca_cert, ca_key = _make_ca()
        server_cert, server_key = _make_leaf(ca_cert, ca_key, "engine.local")
        client_cert, client_key = _make_leaf(ca_cert, ca_key, "gateway.local")
        self.ca = tmp_path / "ca.pem"
        self.server_cert = tmp_path / "server.pem"
        self.server_key = tmp_path / "server.key"
        self.client_cert = tmp_path / "client.pem"
        self.client_key = tmp_path / "client.key"
        self.ca.write_bytes(_cert_pem(ca_cert))
        self.server_cert.write_bytes(_cert_pem(server_cert))
        self.server_key.write_bytes(_key_pem(server_key))
        self.client_cert.write_bytes(_cert_pem(client_cert))
        self.client_key.write_bytes(_key_pem(client_key))


# ── Configuration resolution ─────────────────────────────────────────


def test_no_config_means_insecure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset variables produce no credentials (loopback default).

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    _clear_tls_env(monkeypatch)
    assert engine_server_credentials() is None
    assert engine_client_credentials() is None


def test_server_pair_missing_half_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A cert without a key (or vice versa) fails configuration validation.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_SERVER_CERT_ENV, str(bundle.server_cert))
    with pytest.raises(EngineTlsConfigError, match="must be set"):
        engine_server_credentials()


def test_server_ca_without_pair_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client CA without the server pair is rejected, not served insecure.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_SERVER_CA_ENV, str(bundle.ca))
    with pytest.raises(EngineTlsConfigError, match="requires both"):
        engine_server_credentials()


def test_client_pair_missing_half_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client cert without a key fails configuration validation.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CERT_ENV, str(bundle.client_cert))
    with pytest.raises(EngineTlsConfigError, match="must be set"):
        engine_client_credentials()


def test_missing_file_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Unreadable TLS files fail with a clear configuration error.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_SERVER_CERT_ENV, str(tmp_path / "missing.pem"))
    monkeypatch.setenv(_SERVER_KEY_ENV, str(tmp_path / "missing.key"))
    with pytest.raises(EngineTlsConfigError, match="Cannot read"):
        engine_server_credentials()


def test_whitespace_only_env_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """A whitespace-only TLS variable fails loudly, not silently insecure.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_SERVER_CERT_ENV, "   ")
    with pytest.raises(EngineTlsConfigError, match="whitespace only"):
        engine_server_credentials()


def test_empty_env_means_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty-string variables from deployment templates mean "off".

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_SERVER_CERT_ENV, "")
    monkeypatch.setenv(_SERVER_KEY_ENV, "")
    monkeypatch.setenv(_CLIENT_CA_ENV, "")
    assert engine_server_credentials() is None
    assert engine_client_credentials() is None


def test_full_config_builds_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Complete server and client configurations build credential objects.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    monkeypatch.setenv(_SERVER_CERT_ENV, str(bundle.server_cert))
    monkeypatch.setenv(_SERVER_KEY_ENV, str(bundle.server_key))
    monkeypatch.setenv(_SERVER_CA_ENV, str(bundle.ca))
    assert engine_server_credentials() is not None

    monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
    monkeypatch.setenv(_CLIENT_CERT_ENV, str(bundle.client_cert))
    monkeypatch.setenv(_CLIENT_KEY_ENV, str(bundle.client_key))
    assert engine_client_credentials() is not None


def test_client_credentials_cache_reuses_and_invalidates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Client credentials are cached until env, files, or reset state change.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
    reset_tls_config_state()
    with patch(
        "apme_engine.daemon.grpc_tls.grpc.ssl_channel_credentials",
        wraps=grpc.ssl_channel_credentials,
    ) as build:
        first = engine_client_credentials()
        assert first is not None
        assert engine_client_credentials() is first
        assert build.call_count == 1

        bundle.ca.write_bytes(bundle.ca.read_bytes() + b"\n")
        changed = engine_client_credentials()
        assert changed is not None
        assert changed is not first
        assert build.call_count == 2

        assert engine_client_credentials() is changed
        assert build.call_count == 2
        reset_tls_config_state()
        rebuilt = engine_client_credentials()
        assert rebuilt is not None
        assert rebuilt is not changed
        assert build.call_count == 3


async def test_aio_engine_channel_reuses_cached_credentials(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Async channel creation reuses cached credentials across channels.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
    reset_tls_config_state()
    seen: list[grpc.ChannelCredentials] = []

    def fake_secure_channel(address: str, credentials: grpc.ChannelCredentials, options: object = None) -> object:
        seen.append(credentials)
        return object()

    with (
        patch(
            "apme_engine.daemon.grpc_tls.grpc.ssl_channel_credentials",
            wraps=grpc.ssl_channel_credentials,
        ) as build,
        patch(
            "apme_engine.daemon.grpc_tls.grpc.aio.secure_channel",
            side_effect=fake_secure_channel,
        ),
    ):
        await aio_engine_channel("127.0.0.1:1")
        await aio_engine_channel("127.0.0.1:2")
    assert build.call_count == 1
    assert seen[0] is seen[1]


def test_unix_targets_bypass_tls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Unix-socket targets open plain channels even with TLS configured.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
    channel = sync_engine_channel("unix:///tmp/apme-test.sock")
    assert channel is not None
    channel.close()


# ── End-to-end transport ─────────────────────────────────────────


def test_health_check_propagates_tls_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A bad client TLS config is not reported as an unhealthy service.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_engine.daemon import health_check

    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CERT_ENV, "/nonexistent/client.pem")
    stub_factory = lambda channel: health_pb2_grpc.HealthStub(channel)  # noqa: E731
    with pytest.raises(EngineTlsConfigError):
        health_check.check_grpc_health("127.0.0.1:1", stub_factory, use_engine_tls=True)


def test_launcher_health_check_propagates_tls_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The daemon launcher does not conflate TLS misconfiguration with death.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_engine.daemon import launcher

    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CERT_ENV, "/nonexistent/client.pem")
    with pytest.raises(EngineTlsConfigError):
        launcher._health_check("127.0.0.1:1", timeout=0.1)


def test_client_tls_channel_logs_mismatch_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Opening a TLS client channel hints at the server-side variables once.

    Uses the sync channel helper: the one-shot hint fires on both paths and
    sync channel creation needs no running event loop.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
        caplog: Log capture fixture.
    """
    import logging

    bundle = CertBundle(tmp_path)
    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
    reset_tls_config_state()
    with caplog.at_level(logging.WARNING, logger="apme_engine.daemon.grpc_tls"):
        for _ in range(2):
            channel = sync_engine_channel("127.0.0.1:1")
            channel.close()
    hints = [r for r in caplog.records if "does not serve TLS" in r.message]
    assert len(hints) == 1


def test_discovery_clean_error_on_tls_misconfig(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI discovery exits cleanly on TLS misconfiguration (issue #509).

    Args:
        monkeypatch: Pytest monkeypatch utility.
        capsys: Stdout/stderr capture fixture.
    """
    from apme_engine.cli import discovery
    from apme_engine.cli._exit_codes import EXIT_ERROR

    def _raise() -> str:
        msg = "Both client vars must be set"
        raise EngineTlsConfigError(msg)

    monkeypatch.setattr(discovery, "ensure_daemon", _raise)
    with pytest.raises(SystemExit) as exc_info:
        discovery.resolve_engine()
    assert exc_info.value.code == EXIT_ERROR
    assert "Engine TLS configuration error" in capsys.readouterr().err


async def test_router_engine_probe_degrades_on_bad_tls_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Gateway /health engine probe reports unavailable, not a 500.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_gateway.api import router

    _clear_tls_env(monkeypatch)
    monkeypatch.setenv(_CLIENT_CERT_ENV, "/nonexistent/client.pem")
    assert await router._probe_grpc("127.0.0.1:1", use_engine_tls=True) is False


async def test_ai_models_degrades_on_bad_tls_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """The AI-model listing returns [] instead of 500 on invalid TLS config.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_gateway.api import routes_system

    _clear_tls_env(monkeypatch)
    monkeypatch.setenv("APME_ENGINE_ADDRESS", "127.0.0.1:1")
    monkeypatch.setenv(_CLIENT_CERT_ENV, "/nonexistent/client.pem")
    assert await routes_system.list_ai_models() == []


async def test_engine_serve_rejects_tls_on_unix_bind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Server TLS with a Unix-socket bind is a loud configuration error.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_engine.daemon import engine_server

    monkeypatch.setattr(engine_server, "engine_server_credentials", grpc.local_server_credentials)
    with pytest.raises(EngineTlsConfigError, match="Unix socket"):
        await engine_server.serve("unix:///tmp/apme-test.sock")


def test_launcher_status_keeps_daemon_on_tls_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A TLS probe failure against an owned daemon does not kill it.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch utility.
    """
    import json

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
    monkeypatch.setenv(_CLIENT_CA_ENV, str(tmp_path / "ca.pem"))
    with (
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_health_check", return_value=False),
        patch.object(launcher, "_verify_daemon_ownership", return_value=True),
        patch.object(launcher, "_is_within_startup_window", return_value=False),
        patch.object(launcher, "_stop_daemon_unlocked") as stop_mock,
        pytest.raises(RuntimeError, match="TLS settings"),
    ):
        launcher._daemon_status_unlocked()
    stop_mock.assert_not_called()


def test_launcher_status_keeps_persisted_tls_daemon(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A daemon persisted as TLS-serving survives a probe from a caller without TLS settings.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch utility.
    """
    import json

    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {
                "pid": 4242,
                "engine": "127.0.0.1:50051",
                "version": "v",
                "started_at": datetime.now(UTC).isoformat(),
                "tls": True,
            }
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    _clear_tls_env(monkeypatch)
    with (
        patch.object(launcher, "_pid_alive", return_value=True),
        patch.object(launcher, "_health_check", return_value=False),
        patch.object(launcher, "_verify_daemon_ownership", return_value=True),
        patch.object(launcher, "_is_within_startup_window", return_value=False),
        patch.object(launcher, "_stop_daemon_unlocked") as stop_mock,
        pytest.raises(RuntimeError, match="TLS settings"),
    ):
        launcher._daemon_status_unlocked()
    stop_mock.assert_not_called()


def test_daemon_state_tls_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Daemon state persists the TLS policy and defaults it off for legacy files.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_engine.daemon import launcher

    state_file = tmp_path / "daemon.json"
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    state = launcher.DaemonState(pid=1, engine="127.0.0.1:50051", version="v", started_at="x", tls=True)
    state.save()
    assert launcher.DaemonState.load() == state

    state_file.write_text('{"pid": 1, "engine": "127.0.0.1:50051", "started_at": "x"}')
    legacy = launcher.DaemonState.load()
    assert legacy is not None
    assert legacy.tls is False


def test_launcher_start_tls_config_error_stops_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A TLS config error during the startup poll stops the forked child.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch utility.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch(
            "apme_engine.daemon.health_check.run_health_checks",
            side_effect=EngineTlsConfigError("bad TLS"),
        ),
        patch.object(launcher, "_stop_daemon_unlocked", return_value=True) as stop_mock,
        pytest.raises(EngineTlsConfigError, match="bad TLS"),
    ):
        launcher._start_daemon_unlocked()
    stop_mock.assert_called_once()


async def test_router_plain_probe_still_works() -> None:
    """Validator probes keep plain connections (no TLS policy).

    Returns:
        None: Assertion-only test.
    """
    from apme_gateway.api import router

    server = grpc.aio.server()
    servicer = health.aio.HealthServicer()  # type: ignore[attr-defined]
    health_pb2_grpc.add_HealthServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        assert await router._probe_grpc(f"127.0.0.1:{port}") is True
    finally:
        await server.stop(None)


async def _start_health_server(creds: grpc.ServerCredentials) -> tuple[grpc.aio.Server, int]:
    """Start a TLS health-check server on an ephemeral port.

    Args:
        creds: Server credentials.

    Returns:
        (server, bound_port).
    """
    server = grpc.aio.server()
    servicer = health.aio.HealthServicer()  # type: ignore[attr-defined]
    health_pb2_grpc.add_HealthServicer_to_server(servicer, server)
    port = server.add_secure_port("127.0.0.1:0", creds)
    await server.start()
    return server, port


async def test_mutual_tls_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client with a trusted certificate completes an RPC over mTLS.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    monkeypatch.setenv(_SERVER_CERT_ENV, str(bundle.server_cert))
    monkeypatch.setenv(_SERVER_KEY_ENV, str(bundle.server_key))
    monkeypatch.setenv(_SERVER_CA_ENV, str(bundle.ca))

    creds = engine_server_credentials()
    assert creds is not None
    server, port = await _start_health_server(creds)
    try:
        monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
        monkeypatch.setenv(_CLIENT_CERT_ENV, str(bundle.client_cert))
        monkeypatch.setenv(_CLIENT_KEY_ENV, str(bundle.client_key))

        channel = await aio_engine_channel(f"127.0.0.1:{port}")
        try:
            stub = health_pb2_grpc.HealthStub(channel)
            resp = await stub.Check(health_pb2.HealthCheckRequest(), timeout=5)
            assert resp.status == health_pb2.HealthCheckResponse.SERVING
        finally:
            await channel.close(grace=None)
    finally:
        await server.stop(None)


async def test_mutual_tls_rejects_certificate_less_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A client without a certificate cannot reach an mTLS server.

    Args:
        monkeypatch: Pytest monkeypatch utility.
        tmp_path: Per-test temporary directory.
    """
    bundle = CertBundle(tmp_path)
    monkeypatch.setenv(_SERVER_CERT_ENV, str(bundle.server_cert))
    monkeypatch.setenv(_SERVER_KEY_ENV, str(bundle.server_key))
    monkeypatch.setenv(_SERVER_CA_ENV, str(bundle.ca))

    creds = engine_server_credentials()
    assert creds is not None
    server, port = await _start_health_server(creds)
    try:
        # Client trusts the CA but presents no certificate of its own.
        monkeypatch.setenv(_CLIENT_CA_ENV, str(bundle.ca))
        channel = await aio_engine_channel(f"127.0.0.1:{port}")
        try:
            stub = health_pb2_grpc.HealthStub(channel)
            with pytest.raises(grpc.aio.AioRpcError):
                await stub.Check(health_pb2.HealthCheckRequest(), timeout=5)
        finally:
            await channel.close(grace=None)
    finally:
        await server.stop(None)


async def test_insecure_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without TLS configuration the plain channel still works.

    Args:
        monkeypatch: Pytest monkeypatch utility.
    """
    _clear_tls_env(monkeypatch)
    server = grpc.aio.server()
    servicer = health.aio.HealthServicer()  # type: ignore[attr-defined]
    health_pb2_grpc.add_HealthServicer_to_server(servicer, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        channel = await aio_engine_channel(f"127.0.0.1:{port}")
        try:
            stub = health_pb2_grpc.HealthStub(channel)
            resp = await stub.Check(health_pb2.HealthCheckRequest(), timeout=5)
            assert resp.status == health_pb2.HealthCheckResponse.SERVING
        finally:
            await channel.close(grace=None)
    finally:
        await server.stop(None)
