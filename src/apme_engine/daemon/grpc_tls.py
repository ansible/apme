"""TLS transport policy for the Engine's credential-bearing gRPC hop (issue #509).

Galaxy server tokens, SCM credentials, and remediation content cross the
Gateway-to-Engine FixSession channel. Deployments that span host or
network boundaries must protect that hop with TLS or mutual TLS; the
insecure default remains for single-pod loopback deployments.

Server configuration (Engine):

- ``APME_ENGINE_TLS_CERT_FILE`` / ``APME_ENGINE_TLS_KEY_FILE``: PEM server
  pair. When both are set the engine binds with ``add_secure_port``.
- ``APME_ENGINE_TLS_CLIENT_CA_FILE``: optional CA bundle. When set, clients must
  present a certificate signed by it (mutual TLS).

Client configuration (Gateway, CLI, health probes):

- ``APME_ENGINE_CLIENT_TLS_CA_FILE``: trust anchor for verifying the
  engine certificate (defaults to system roots when unset).
- ``APME_ENGINE_CLIENT_TLS_CERT_FILE`` +
  ``APME_ENGINE_CLIENT_TLS_KEY_FILE``: optional client pair for mutual
  TLS (both or neither).

Unix-socket targets never negotiate TLS: they are pod-local and carry no
network exposure. Validator channels are engine-internal and carry no
credentials, so they keep plain connections regardless of this policy.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from pathlib import Path

import grpc

logger = logging.getLogger(__name__)

_SERVER_CERT_ENV = "APME_ENGINE_TLS_CERT_FILE"
_SERVER_KEY_ENV = "APME_ENGINE_TLS_KEY_FILE"
_SERVER_CA_ENV = "APME_ENGINE_TLS_CLIENT_CA_FILE"
_CLIENT_CA_ENV = "APME_ENGINE_CLIENT_TLS_CA_FILE"
_CLIENT_CERT_ENV = "APME_ENGINE_CLIENT_TLS_CERT_FILE"
_CLIENT_KEY_ENV = "APME_ENGINE_CLIENT_TLS_KEY_FILE"

_insecure_warned = False
_client_tls_warned = False

_ClientTlsCacheKey = tuple[tuple[str, int | None, int | None, int | None], ...]
_client_credentials_cache: tuple[_ClientTlsCacheKey, grpc.ChannelCredentials | None] | None = None
_client_credentials_lock = threading.Lock()


class EngineTlsConfigError(RuntimeError):
    """Raised when TLS environment configuration is incomplete or unreadable."""


def _read_pem(env: str) -> bytes | None:
    """Load a PEM file referenced by an environment variable.

    Args:
        env: Variable name holding the path.

    Returns:
        File contents, or None when the variable is unset or empty
        (deployment templates may define optional variables as empty
        strings, which means "not configured").

    Raises:
        EngineTlsConfigError: When the variable holds only whitespace
            (almost certainly a typo — failing loudly beats silently
            falling back to an insecure channel), or the file is missing,
            unreadable, or empty.
    """
    raw = os.environ.get(env, "")
    stripped = raw.strip()
    if raw and not stripped:
        msg = f"{env} is set to whitespace only; clear it or set a real path"
        raise EngineTlsConfigError(msg)
    if not stripped:
        return None
    try:
        data = Path(stripped).read_bytes()
    except OSError as exc:
        msg = f"Cannot read TLS file {env}={stripped}: {exc}"
        raise EngineTlsConfigError(msg) from exc
    if not data:
        msg = f"TLS file {env}={stripped} is empty"
        raise EngineTlsConfigError(msg)
    return data


def engine_server_credentials() -> grpc.ServerCredentials | None:
    """Build server-side TLS credentials for the Engine gRPC server.

    Returns:
        Credentials when a server pair is configured, otherwise None
        (bind insecure). Setting the optional CA bundle enables mutual
        TLS by requiring client certificates.

    Raises:
        EngineTlsConfigError: When only one half of the pair is set, when the
            client CA is set without the server pair (an incomplete mutual
            TLS configuration must not silently fall back to insecure), or
            a configured file cannot be read.
    """
    cert = _read_pem(_SERVER_CERT_ENV)
    key = _read_pem(_SERVER_KEY_ENV)
    ca = _read_pem(_SERVER_CA_ENV)
    if cert is None and key is None:
        if ca is not None:
            msg = f"{_SERVER_CA_ENV} enables mutual TLS and requires both {_SERVER_CERT_ENV} and {_SERVER_KEY_ENV}"
            raise EngineTlsConfigError(msg)
        return None
    if cert is None or key is None:
        msg = f"Both {_SERVER_CERT_ENV} and {_SERVER_KEY_ENV} must be set to enable Engine TLS"
        raise EngineTlsConfigError(msg)
    server_credentials = grpc.ssl_server_credentials(
        [(key, cert)], root_certificates=ca, require_client_auth=ca is not None
    )
    return server_credentials


def _client_tls_cache_key() -> _ClientTlsCacheKey:
    """Build a cache key for the configured client TLS files.

    Returns:
        A tuple of (environment value, mtime_ns, size, inode) for each
        client TLS variable. Missing or unreadable files have None stats,
        so they are never confused with a previously cached file.
    """
    key: list[tuple[str, int | None, int | None, int | None]] = []
    for env in (_CLIENT_CA_ENV, _CLIENT_CERT_ENV, _CLIENT_KEY_ENV):
        raw = os.environ.get(env, "")
        stripped = raw.strip()
        mtime_ns: int | None = None
        size: int | None = None
        inode: int | None = None
        if stripped:
            try:
                stat_result = os.stat(stripped)
            except OSError:
                pass
            else:
                mtime_ns = stat_result.st_mtime_ns
                size = stat_result.st_size
                inode = stat_result.st_ino
        key.append((raw, mtime_ns, size, inode))
    return tuple(key)


def engine_client_credentials() -> grpc.ChannelCredentials | None:
    """Build client-side TLS credentials for channels to the Engine.

    Credentials are cached per environment/file state so repeated channel
    creation does not re-read and re-parse the same PEM files.

    Returns:
        Credentials when any client TLS variable is set, otherwise None
        (connect insecure).

    Raises:
        EngineTlsConfigError: When only one half of the client pair is
            set, or a configured file cannot be read.
    """
    global _client_credentials_cache  # noqa: PLW0603
    cache_key = _client_tls_cache_key()
    with _client_credentials_lock:
        cached = _client_credentials_cache
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        ca = _read_pem(_CLIENT_CA_ENV)
        cert = _read_pem(_CLIENT_CERT_ENV)
        key = _read_pem(_CLIENT_KEY_ENV)
        if ca is None and cert is None and key is None:
            _client_credentials_cache = (cache_key, None)
            return None
        if (cert is None) != (key is None):
            msg = f"Both {_CLIENT_CERT_ENV} and {_CLIENT_KEY_ENV} must be set for mutual TLS"
            raise EngineTlsConfigError(msg)
        channel_credentials = grpc.ssl_channel_credentials(
            root_certificates=ca, private_key=key, certificate_chain=cert
        )
        _client_credentials_cache = (cache_key, channel_credentials)
        return channel_credentials


def _uses_tls(address: str) -> bool:
    """Return whether a target address should negotiate TLS.

    Args:
        address: gRPC target (``host:port`` or ``unix:///path``).

    Returns:
        False for unix-socket targets, True otherwise.
    """
    return not address.startswith("unix:")


def _log_client_tls_mismatch_hint() -> None:
    """Warn once that client TLS requires a TLS-serving Engine.

    A client configured for TLS against an insecure Engine fails with a
    bare ``UNAVAILABLE`` that gives no hint about the mismatch, so name
    the server-side variables at channel creation.
    """
    global _client_tls_warned  # noqa: PLW0603
    if _client_tls_warned:
        return
    _client_tls_warned = True
    logger.warning(
        "Opening TLS-protected channels to the Engine (client TLS configured). If the "
        "Engine itself does not serve TLS, connections fail with UNAVAILABLE; set %s "
        "and %s on the Engine.",
        _SERVER_CERT_ENV,
        _SERVER_KEY_ENV,
    )


def engine_tls_env_configured() -> bool:
    """Return whether any Engine TLS variable holds a non-empty value.

    The launcher uses this to tell a transport/TLS mismatch apart from a dead
    daemon: when TLS settings exist but the health RPC fails, the daemon may
    be healthy behind a mismatched policy and must not be killed.

    Returns:
        True when at least one server- or client-side TLS variable is set.
    """
    names = (
        _SERVER_CERT_ENV,
        _SERVER_KEY_ENV,
        _SERVER_CA_ENV,
        _CLIENT_CA_ENV,
        _CLIENT_CERT_ENV,
        _CLIENT_KEY_ENV,
    )
    return any(os.environ.get(name, "").strip() for name in names)


def engine_server_tls_configured() -> bool:
    """Return whether the Engine server has a TLS certificate pair configured.

    The launcher persists this policy in the daemon state so a later CLI
    process without TLS settings can tell a TLS-serving daemon apart from a
    dead one instead of stopping it.

    Returns:
        True when both the server certificate and key variables are set.
    """
    return bool(os.environ.get(_SERVER_CERT_ENV, "").strip() and os.environ.get(_SERVER_KEY_ENV, "").strip())


async def aio_engine_channel(address: str, *, options: list[tuple[str, int]] | None = None) -> grpc.aio.Channel:
    """Open an async channel to the Engine, TLS-aware.

    Credential resolution (environment parsing and PEM file reads) runs in a
    worker thread so channel creation never blocks the event loop (ADR-007).

    Args:
        address: Engine target (``host:port`` or ``unix:///path``).
        options: Channel options (message size limits).

    Returns:
        A secure channel when client TLS is configured, else insecure.
    """
    credentials = await asyncio.to_thread(engine_client_credentials) if _uses_tls(address) else None
    if credentials is not None:
        _log_client_tls_mismatch_hint()
        return grpc.aio.secure_channel(address, credentials, options=options)
    return grpc.aio.insecure_channel(address, options=options)


def sync_engine_channel(address: str, *, options: list[tuple[str, int]] | None = None) -> grpc.Channel:
    """Open a synchronous channel to the Engine, TLS-aware.

    Args:
        address: Engine target (``host:port`` or ``unix:///path``).
        options: Channel options (message size limits).

    Returns:
        A secure channel when client TLS is configured, else insecure.
    """
    credentials = engine_client_credentials() if _uses_tls(address) else None
    if credentials is not None:
        _log_client_tls_mismatch_hint()
        return grpc.secure_channel(address, credentials, options=options)
    return grpc.insecure_channel(address, options=options)


def log_insecure_engine_warning() -> None:
    """Warn once when the Engine serves credentials without TLS.

    The warning names the variables that enable TLS so operators of
    non-loopback deployments can act on it directly.
    """
    global _insecure_warned  # noqa: PLW0603
    if _insecure_warned:
        return
    _insecure_warned = True
    logger.warning(
        "Engine gRPC server bound without TLS; Galaxy tokens and SCM credentials cross this "
        "hop in cleartext on non-loopback networks. Set %s and %s to enable TLS.",
        _SERVER_CERT_ENV,
        _SERVER_KEY_ENV,
    )


def reset_tls_config_state() -> None:
    """Reset the one-shot TLS warnings and cached credentials (test helper).

    Intended for tests that exercise both configured and unconfigured states.
    """
    global _insecure_warned, _client_tls_warned, _client_credentials_cache  # noqa: PLW0603
    _insecure_warned = False
    _client_tls_warned = False
    _client_credentials_cache = None
