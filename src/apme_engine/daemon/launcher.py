"""Local daemon launcher: start/stop/manage APME services on localhost.

Provides standalone users the same gRPC architecture as the Podman pod
without requiring containers.  The daemon runs Engine + validators as
localhost gRPC servers in a single background process.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import errno
import fcntl
import ipaddress
import json
import logging
import os
import signal
import socket
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib.metadata import version as pkg_version
from pathlib import Path
from types import FrameType
from typing import TYPE_CHECKING, Protocol

from apme_engine.daemon.event_emitter import stop_sinks
from apme_engine.daemon.health_status import status_is_ok
from apme_engine.daemon.shutdown import PROXY_STOP_GRACE_S as PROXY_STOP_GRACE_S
from apme_engine.daemon.shutdown import SHUTDOWN_TIMEOUT_S as SHUTDOWN_TIMEOUT_S
from apme_engine.daemon.shutdown import STOP_GRACE_S as STOP_GRACE_S
from apme_engine.daemon.shutdown import gather_stop_tasks

if TYPE_CHECKING:
    import grpc

_DATA_DIR = Path(os.environ.get("APME_DATA_DIR", "~/.apme-data")).expanduser()
_STATE_FILE = _DATA_DIR / "daemon.json"
_MARKER_FILE = _DATA_DIR / "daemon.marker"

_DEFAULT_PORTS = {
    "engine": 50051,
    "native": 50055,
    "opa": 50054,
    "ansible": 50053,
    "galaxy_proxy": 8765,
}

_OPTIONAL_SERVICES = {
    "gitleaks": 50056,
    "collection_health": 50058,
    "dep_audit": 50059,
}

_HEALTH_TIMEOUT = 10.0
_HEALTH_POLL_INTERVAL = 0.3

#: How often the daemon wait loop checks the shutdown flag.  Signal handlers
#: only record the request (they may run in signal context), so the loop polls.
_SHUTDOWN_POLL_INTERVAL_S = 0.1
#: How often the parent re-checks whether the daemon process exited.
_STOP_POLL_INTERVAL_S = 0.1

logger = logging.getLogger(__name__)

_shutdown_requested = False


class _StoppableProxy(Protocol):
    """Minimal Uvicorn server surface the daemon needs to stop the proxy.

    Attributes:
        should_exit: Set to True to ask Uvicorn to stop serving.
    """

    should_exit: bool


def _request_daemon_shutdown() -> None:
    """Record that the daemon child received an intentional stop signal."""
    global _shutdown_requested
    _shutdown_requested = True


def _request_proxy_shutdown(proxy_server: _StoppableProxy | None) -> None:
    """Ask the Galaxy Proxy server to stop during daemon shutdown.

    Uvicorn installs its own signal handler only once ``serve()`` runs, so a
    stop signal received during startup would otherwise leave the proxy
    serving until the parent force-kills the daemon.

    Args:
        proxy_server: Uvicorn server instance, when the proxy is enabled.
    """
    if proxy_server is not None:
        proxy_server.should_exit = True


def _chain_uvicorn_shutdown(proxy_server: object) -> None:
    """Chain Uvicorn's ``handle_exit`` to the daemon shutdown flag.

    Uvicorn installs ``Server.handle_exit`` via ``signal.signal`` during
    ``serve()``, replacing any ``loop.add_signal_handler`` hooks. Wrap the
    server handler so an intentional SIGTERM/SIGINT stop is recorded before
    the proxy task completes.

    Args:
        proxy_server: Uvicorn ``Server`` instance about to start serving.
    """
    original = getattr(proxy_server, "handle_exit", None)
    if original is None:
        return

    def handle_exit(sig: int, frame: FrameType | None) -> None:
        _request_daemon_shutdown()
        original(sig, frame)

    proxy_server.handle_exit = handle_exit  # type: ignore[attr-defined]


def _log_proxy_task_done(task: asyncio.Task[None]) -> None:
    """Done-callback for the Galaxy Proxy server task (PE-27).

    The proxy is a required core service: any termination is loud (error
    level with the service name) so it is never a silent fire-and-forget
    failure.

    Args:
        task: Completed Galaxy Proxy ``serve()`` task.
    """
    if task.cancelled():
        # Cancellation also fires on clean shutdown (the engine-first branch
        # cancels the proxy task) — that is routine teardown, not a crash.
        logger.debug("galaxy-proxy task cancelled during shutdown")
    elif (exc := task.exception()) is not None:
        logger.error("galaxy-proxy task failed (Galaxy Proxy is a required core service): %s", exc)
    elif _shutdown_requested:
        logger.debug("galaxy-proxy task stopped during requested shutdown")
    else:
        logger.error("galaxy-proxy task exited unexpectedly (Galaxy Proxy is a required core service)")


@contextlib.contextmanager
def _daemon_lifecycle_lock() -> Iterator[None]:
    """Exclusive lock for daemon start/stop/status to prevent concurrent races.

    Yields:
        None: Exclusive lock hold for the caller.
    """
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_file = _DATA_DIR / "daemon.lock"
    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


@dataclass
class DaemonState:
    """Persisted daemon state (written to daemon.json).

    Attributes:
        pid: Process ID of the daemon.
        engine: Engine service gRPC address.
        version: APME engine version at start time.
        started_at: ISO-format timestamp of daemon start.
        services: Map of service name to gRPC address.
        tls: Whether the daemon serves TLS. Persisted so a later CLI process
            without TLS settings does not mistake a TLS daemon for a dead one.
    """

    pid: int
    engine: str
    version: str
    started_at: str
    services: dict[str, str] = field(default_factory=dict)
    tls: bool = False

    def save(self) -> None:
        """Persist daemon state to disk."""
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        _STATE_FILE.write_text(json.dumps(asdict(self), indent=2) + "\n")

    @classmethod
    def load(cls) -> DaemonState | None:
        """Load daemon state from disk, or None if absent/corrupt.

        Returns:
            Loaded DaemonState or None.
        """
        if not _STATE_FILE.exists():
            return None
        try:
            data = json.loads(_STATE_FILE.read_text())
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        engine_addr = data.get("engine")
        if engine_addr is None:
            return None
        try:
            return cls(
                pid=int(data["pid"]),
                engine=str(engine_addr),
                version=str(data.get("version", "0.0.0-dev")),
                started_at=str(data["started_at"]),
                services=dict(data.get("services") or {}),
                tls=bool(data.get("tls", False)),
            )
        except (KeyError, TypeError, ValueError):
            return None

    @staticmethod
    def remove() -> None:
        """Delete the persisted daemon state file."""
        with contextlib.suppress(FileNotFoundError):
            _STATE_FILE.unlink()
        _remove_daemon_marker()


def _require_proc_identity() -> None:
    """Raise when ``/proc`` starttime identity checks are unavailable.

    Daemon start and stop both require a verifiable process identity. Writing a
    PID-only marker would leave ``stop_daemon()`` unable to signal the process.

    Raises:
        RuntimeError: When ``/proc/<pid>/stat`` starttime cannot be read.
    """
    if _proc_starttime(os.getpid()) is None:
        msg = (
            "Daemon requires /proc for process identity verification "
            "(cannot read starttime). Refusing to start without a stop-safe marker."
        )
        raise RuntimeError(msg)


def _write_daemon_marker(pid: int) -> None:
    """Record the daemon PID and process start time for ownership checks.

    Args:
        pid: Process ID of the running daemon child.

    Raises:
        RuntimeError: When ``/proc`` identity is unavailable.
    """
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    starttime = _proc_starttime(pid)
    if starttime is None:
        msg = f"Cannot write a stop-safe daemon marker: /proc starttime unavailable for pid {pid}."
        raise RuntimeError(msg)
    _MARKER_FILE.write_text(f"{pid}\n{starttime}\n")


def _remove_daemon_marker() -> None:
    with contextlib.suppress(FileNotFoundError):
        _MARKER_FILE.unlink()


def _proc_stat_fields(pid: int) -> list[str] | None:
    """Return ``/proc/<pid>/stat`` fields after the command name.

    Args:
        pid: Process ID to inspect via ``/proc/<pid>/stat``.

    Returns:
        Fields starting at the process state (kernel field 3), or None when
        ``/proc`` is unavailable or the process is gone.
    """
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # ``comm`` is wrapped in parentheses and may contain spaces or ``)``.
    rparen = data.rfind(")")
    if rparen < 0:
        return None
    return data[rparen + 2 :].split()


def _proc_starttime(pid: int) -> int | None:
    """Return the kernel starttime tick count for *pid*, or None if unavailable.

    Args:
        pid: Process ID to inspect via ``/proc/<pid>/stat``.

    Returns:
        Field 22 (starttime) from ``/proc/<pid>/stat``, or None on error.
    """
    fields = _proc_stat_fields(pid)
    if fields is None:
        return None
    try:
        # After pid + comm, remaining fields are numbered from 3; starttime is 22.
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def _proc_is_zombie(pid: int) -> bool:
    """Return True when *pid* has exited but has not been reaped yet.

    A zombie still answers ``kill(pid, 0)`` and keeps its ``/proc`` starttime,
    so identity checks alone cannot tell it apart from a running process.

    Args:
        pid: Process ID to inspect.

    Returns:
        True when ``/proc/<pid>/stat`` reports the ``Z`` (zombie) state.
    """
    fields = _proc_stat_fields(pid)
    if not fields:
        return False
    return fields[0] == "Z"


def _reap_daemon_child(pid: int) -> None:
    """Reap *pid* when it is this process's exited child (best effort).

    Only the parent that forked the daemon can reap it. Callers in other
    processes (for example a later ``apme daemon stop``) get
    ``ChildProcessError`` and rely on the ``/proc`` state check instead.

    Args:
        pid: Process ID to reap without blocking.
    """
    with contextlib.suppress(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


def _marker_starttime(pid: int) -> int | None:
    """Return the process starttime recorded for *pid* in the daemon marker.

    Args:
        pid: Process ID from daemon.json.

    Returns:
        Recorded starttime, or None when the marker is absent, unreadable, or
        identifies a different PID.
    """
    if not _MARKER_FILE.exists():
        return None
    try:
        lines = _MARKER_FILE.read_text().splitlines()
        marker_pid = int(lines[0].strip())
        if marker_pid != pid or len(lines) < 2:
            return None
        return int(lines[1].strip())
    except (OSError, ValueError, IndexError):
        return None


def _verify_daemon_ownership(pid: int) -> bool:
    """Return True when the marker file identifies *pid* as the local daemon.

    Compares both PID and ``/proc`` starttime so a recycled PID cannot pass
    ownership checks after an abnormal shutdown.

    Args:
        pid: Process ID from daemon.json.

    Returns:
        True when the marker matches the live process identity.
    """
    if not _pid_alive(pid):
        return False
    marker_start = _marker_starttime(pid)
    if marker_start is None:
        return False
    live_start = _proc_starttime(pid)
    return live_start is not None and live_start == marker_start


def _current_version() -> str:
    try:
        return pkg_version("apme-engine")
    except Exception:
        return "0.0.0-dev"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _health_check(address: str, timeout: float = 3.0) -> bool:
    """Synchronous gRPC health check against a running service.

    Args:
        address: gRPC address to probe.
        timeout: Seconds to wait before giving up.

    Returns:
        True if the service responds with a healthy status (see
        :func:`apme_engine.daemon.health_status.status_is_ok`).

    Raises:
        EngineTlsConfigError: When the Engine client TLS configuration is
            invalid; propagated so callers do not mistake it for a dead
            daemon (which would kill a healthy process).
    """
    from apme.v1 import engine_pb2_grpc
    from apme.v1.common_pb2 import HealthRequest
    from apme_engine.daemon.grpc_tls import EngineTlsConfigError, sync_engine_channel

    channel = None
    try:
        channel = sync_engine_channel(address)
        stub = engine_pb2_grpc.EngineStub(channel)  # type: ignore[no-untyped-call]
        resp = stub.Health(HealthRequest(), timeout=timeout)
        return status_is_ok(resp.status)
    except EngineTlsConfigError:
        # A misconfigured TLS client must not be conflated with a dead
        # daemon: callers would otherwise kill a healthy process (or poll
        # until timeout) instead of reporting the configuration error.
        raise
    except Exception:  # noqa: BLE001 - health probe must degrade to False
        return False
    finally:
        if channel is not None:
            channel.close()


# Wildcard / all-interfaces hosts must never reach sock.bind() (CWE-200 /
# CodeQL py/bind-socket-all-network-interfaces). Expand them to concrete
# local addresses instead so conflicts on any interface are still detected.
_WILDCARD_IPV4 = frozenset({"", "0.0.0.0"})
_WILDCARD_IPV6 = frozenset({"::", "[::]"})


def _unbracket_host(host: str) -> str:
    """Strip IPv6 brackets from *host* when present.

    Args:
        host: Host string, optionally bracketed.

    Returns:
        Host without surrounding ``[]``.
    """
    if host.startswith("[") and host.endswith("]"):
        return host[1:-1]
    return host


def _resolved_bind_ips(host: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve *host* to IP addresses the kernel would use for bind/connect.

    Empty string is treated as IPv4 unspecified (``INADDR_ANY``). Literal IPs
    are parsed directly; other forms (``0``, ``0x0``, hostnames) go through
    ``getaddrinfo`` so alternate unspecified spellings are not missed.

    Args:
        host: Bind host from a listen address or probe target.

    Returns:
        Parsed addresses (may be empty when resolution fails).
    """
    if host in {"", "0.0.0.0"}:
        return [ipaddress.IPv4Address("0.0.0.0")]
    if host in {"::", "[::]"}:
        return [ipaddress.IPv6Address("::")]
    candidate = _unbracket_host(host)
    try:
        return [ipaddress.ip_address(candidate)]
    except ValueError:
        pass
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    try:
        for info in socket.getaddrinfo(candidate, None, type=socket.SOCK_STREAM):
            sockaddr = info[4]
            raw_ip = sockaddr[0]
            if not isinstance(raw_ip, str):
                continue
            scope_id = sockaddr[3] if info[0] == socket.AF_INET6 and len(sockaddr) > 3 else 0
            if isinstance(scope_id, int) and scope_id > 0 and "%" not in raw_ip:
                raw_ip = f"{raw_ip}%{scope_id}"
            try:
                found.append(ipaddress.ip_address(raw_ip))
            except ValueError:
                continue
    except OSError:
        pass
    return found


def _ipv6_wildcard_probe_targets() -> list[tuple[int, str]]:
    """Concrete probe targets for dual-stack IPv6 wildcard listeners.

    Returns:
        Local IPv6 and IPv4 addresses to probe for ``::`` listeners.
    """
    targets: list[tuple[int, str]] = [(socket.AF_INET6, addr) for addr in sorted(_local_addresses(socket.AF_INET6))]
    targets.extend((socket.AF_INET, addr) for addr in sorted(_local_addresses(socket.AF_INET)))
    return targets


class _InterfaceAddress(ctypes.Structure):
    """Subset of the POSIX ``ifaddrs`` structure used for address discovery."""


_InterfaceAddress._fields_ = [
    ("ifa_next", ctypes.POINTER(_InterfaceAddress)),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint),
    ("ifa_addr", ctypes.c_void_p),
    ("ifa_netmask", ctypes.c_void_p),
    ("ifa_ifu", ctypes.c_void_p),
    ("ifa_data", ctypes.c_void_p),
]


def _assigned_interface_addresses(family: int) -> set[str]:
    """Return assigned, concrete interface addresses for an IP family.

    ``getifaddrs`` enumerates every address, including secondary addresses
    that hostname lookup and route selection do not expose. The other
    discovery paths in ``_local_addresses`` remain as best-effort fallbacks
    for systems without this API.

    Args:
        family: ``socket.AF_INET`` or ``socket.AF_INET6``.

    Returns:
        Assigned address strings, excluding IPv6 link-local addresses.
    """
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        getifaddrs = libc.getifaddrs
        freeifaddrs = libc.freeifaddrs
    except (AttributeError, OSError):
        return set()

    getifaddrs.argtypes = [ctypes.POINTER(ctypes.POINTER(_InterfaceAddress))]
    getifaddrs.restype = ctypes.c_int
    freeifaddrs.argtypes = [ctypes.POINTER(_InterfaceAddress)]
    freeifaddrs.restype = None

    interface_list = ctypes.POINTER(_InterfaceAddress)()
    if getifaddrs(ctypes.byref(interface_list)) != 0:
        return set()

    addresses: set[str] = set()
    try:
        current = interface_list
        while current:
            address = current.contents.ifa_addr
            if address:
                raw_family = ctypes.string_at(address, 2)
                address_family = ctypes.c_ushort.from_address(address).value
                # BSD sockaddr starts with sa_len, then sa_family; Linux
                # stores sa_family in the first two bytes.
                if address_family not in {socket.AF_INET, socket.AF_INET6}:
                    address_family = raw_family[1]

                if address_family == family:
                    offset, size = (4, 4) if family == socket.AF_INET else (8, 16)
                    raw_ip = ctypes.string_at(address + offset, size)
                    ip = ipaddress.ip_address(raw_ip)
                    if not ip.is_unspecified and not (isinstance(ip, ipaddress.IPv6Address) and ip.is_link_local):
                        addresses.add(str(ip))
            current = current.contents.ifa_next
    finally:
        freeifaddrs(interface_list)
    return addresses


def _is_wildcard_bind_addr(addr: str) -> bool:
    """Return True when *addr* would bind all interfaces.

    Covers canonical wildcards, expanded IPv6 unspecified forms, and
    alternate IPv4 spellings the kernel maps to ``INADDR_ANY`` (``0``,
    ``0x0``, ``00.00.00.00``, hostnames that resolve to ``0.0.0.0``, …).

    Args:
        addr: Candidate bind address or hostname.

    Returns:
        True when any resolved address is unspecified.
    """
    if addr in _WILDCARD_IPV4 or addr in _WILDCARD_IPV6:
        return True
    return any(ip.is_unspecified for ip in _resolved_bind_ips(addr))


def _resolved_concrete_bind_ip(addr: str, family: int) -> str | None:
    """Resolve *addr* to a concrete IP string safe for ``sock.bind()``.

    Args:
        addr: Candidate bind address or hostname.
        family: Address family for the probe socket.

    Returns:
        A non-unspecified IP string matching *family*, or ``None`` when
        *addr* has no matching address, is/resolves to an all-interfaces
        address in that family, or cannot be resolved.
    """
    if addr in _WILDCARD_IPV4 or addr in _WILDCARD_IPV6:
        return None
    if family == socket.AF_INET:
        address_type: type[ipaddress.IPv4Address] | type[ipaddress.IPv6Address] = ipaddress.IPv4Address
    elif family == socket.AF_INET6:
        address_type = ipaddress.IPv6Address
    else:
        return None
    for ip in _resolved_bind_ips(addr):
        if not isinstance(ip, address_type):
            continue
        if ip.is_unspecified:
            return None
        return str(ip)
    return None


def _local_addresses(family: int) -> frozenset[str]:
    """Best-effort set of assigned local addresses for *family*.

    Includes bindable candidates. Retains the loopback sentinel when its bind
    fails with ``EADDRNOTAVAIL`` and candidates when the family is unsupported,
    so callers can preserve an unverified-family signal. Never returns wildcards.

    Args:
        family: ``socket.AF_INET`` or ``socket.AF_INET6``.

    Returns:
        Address strings to probe, including retained unverified sentinels.
    """
    loopback = "127.0.0.1" if family == socket.AF_INET else "::1"
    found: set[str] = {loopback}
    found.update(
        addr for addr in _assigned_interface_addresses(family) if not ipaddress.ip_address(addr).is_unspecified
    )
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, family, socket.SOCK_STREAM):
            raw_ip = info[4][0]
            if not isinstance(raw_ip, str) or not raw_ip or "%" in raw_ip:
                continue
            if family == socket.AF_INET6 and raw_ip.lower().startswith("fe80:"):
                continue
            if _is_wildcard_bind_addr(raw_ip):
                continue
            found.add(raw_ip)
    except OSError:
        pass
    try:
        # TEST-NET / documentation prefix — connect does not send packets.
        remote = ("192.0.2.1", 1) if family == socket.AF_INET else ("2001:db8::1", 1)
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect(remote)
            raw_ip = sock.getsockname()[0]
            if isinstance(raw_ip, str) and raw_ip and "%" not in raw_ip and not _is_wildcard_bind_addr(raw_ip):
                found.add(raw_ip)
    except OSError:
        pass

    bindable: set[str] = set()
    for addr in found:
        try:
            with socket.socket(family, socket.SOCK_STREAM) as sock:
                if family == socket.AF_INET6:
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                sock.bind((addr, 0))
        except OSError as exc:
            # Keep disabled-family candidates and the loopback sentinel as an
            # unverified signal; discard stale non-loopback addresses.
            if exc.errno == errno.EAFNOSUPPORT or (addr == loopback and exc.errno == errno.EADDRNOTAVAIL):
                bindable.add(addr)
        else:
            bindable.add(addr)
    return frozenset(bindable)


def _probe_targets(host: str) -> list[tuple[int, str]]:
    """Resolve *host* into concrete ``(family, address)`` bind probe targets.

    Each resolved unspecified address expands to concrete local addresses so
    wildcard listeners never reach ``sock.bind()``. IPv6 wildcards also probe
    local IPv4 addresses because dual-stack ``::`` listeners accept IPv4
    traffic. Hostnames probe every resolved address in its matching family.

    Args:
        host: Host from a gRPC listen address or caller-supplied bind target.

    Returns:
        ``(address_family, ip)`` pairs to probe. Returns an empty list when
        name resolution fails so callers can treat the port as unverified.
    """
    resolved = _resolved_bind_ips(host)
    if not resolved:
        return []

    targets: list[tuple[int, str]] = []
    for ip in resolved:
        if ip.is_unspecified:
            if isinstance(ip, ipaddress.IPv4Address):
                targets.extend((socket.AF_INET, addr) for addr in sorted(_local_addresses(socket.AF_INET)))
            else:
                targets.extend(_ipv6_wildcard_probe_targets())
        else:
            family = socket.AF_INET6 if isinstance(ip, ipaddress.IPv6Address) else socket.AF_INET
            targets.append((family, str(ip)))
    return list(dict.fromkeys(targets))


def _bind_probe(family: int, addr: str, port: int) -> bool | None:
    """Probe whether *port* is free on *addr*.

    Args:
        family: Address family for the temporary socket.
        addr: Candidate bind address; wildcards return ``None`` without binding.
        port: TCP port number.

    Returns:
        ``True`` if the bind succeeded (port free), ``False`` if the port is
        in use or *addr* cannot resolve to the requested family, or ``None``
        if *addr* is a wildcard or the address/family is unavailable to probe.
    """
    concrete = _resolved_concrete_bind_ip(addr, family)
    if concrete is None:
        if _is_wildcard_bind_addr(addr):
            return None
        # An unresolved or family-mismatched address is not proof the port is
        # free. Keep recovery conservative rather than dropping daemon state.
        return False
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((concrete, port))
    except OSError as exc:
        # An unavailable address or family is unprobeable, not proof that a
        # recorded daemon port is free.
        if exc.errno in {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}:
            return None
        return False
    return True


def _check_port_available(host: str, port: int, *, fail_on_unprobeable: bool = False) -> bool:
    """Return True if *port* on *host* is free (bind succeeds).

    Uses ``bind()`` instead of ``connect()`` so the check works for
    non-loopback listen addresses and avoids socket leaks. Wildcard hosts
    (``0.0.0.0``, ``::``, empty string) are expanded to concrete local
    interface addresses so the temporary socket never binds to all
    interfaces, while still detecting conflicts on any local interface.

    Args:
        host: Host to probe.
        port: TCP port number.
        fail_on_unprobeable: Treat unavailable addresses and families as
            unavailable. Stale-daemon checks use this to avoid deleting state
            without verifying every target.

    Returns:
        True when no probeable target reports a conflict. Resolution failures
        always yield False; when *fail_on_unprobeable* is set, any target that
        cannot be probed also yields False.
    """
    targets = _probe_targets(host)
    if not targets:
        return False
    for family, addr in targets:
        result = _bind_probe(family, addr, port)
        if result is False or (result is None and fail_on_unprobeable):
            return False
    # The default startup check skips unsupported families and relies on the
    # remaining probeable addresses. If none can be probed, defer to the
    # daemon's real bind rather than inventing a false conflict.
    return True


def _address_port_bound(address: str) -> bool:
    """Return True when the host:port in *address* is bound or unverified.

    Args:
        address: gRPC-style ``host:port`` string from daemon state.

    Returns:
        True when the port is in use, cannot be probed, or the address cannot
        be parsed. Hostnames are treated as unverified because state does not
        store the original DNS answers used by the daemon.
    """
    host, _, port_s = address.rpartition(":")
    if not host or not port_s.isdigit():
        return True
    try:
        ipaddress.ip_address(_unbracket_host(host))
    except ValueError:
        # A hostname's current answers cannot prove where the daemon bound
        # when its state was written; avoid deleting that state on a new DNS set.
        return True
    return not _check_port_available(host, int(port_s), fail_on_unprobeable=True)


def _assert_ports_free(host: str, ports: dict[str, int]) -> None:
    """Raise RuntimeError if any port in *ports* is bound or unverified.

    Args:
        host: Host to probe.
        ports: Map of service name to port number.

    Raises:
        RuntimeError: When a port is in use or cannot be verified.
    """
    for name, port in ports.items():
        if not _check_port_available(host, port):
            msg = (
                f"Port {port} ({name}) is in use or could not be verified — is a Podman pod or "
                f"another daemon running? Set APME_ENGINE_ADDRESS to connect "
                f"to an existing service instead of starting a new daemon."
            )
            raise RuntimeError(msg)


def _daemon_child_exit_code(services: dict[str, str]) -> int:
    """Run the daemon in a child process and map failures to an exit code.

    Args:
        services: Service name to ``host:port`` map for the child.

    Returns:
        Process exit code (0 success, non-zero on crash or ``SystemExit``).
    """
    try:
        asyncio.run(_run_daemon(services))
        return 0
    except KeyboardInterrupt:
        return 0
    except SystemExit as e:
        code = e.code
        exit_code = code if isinstance(code, int) else (0 if code is None else 1)
        if exit_code:
            sys.stderr.write(f"Daemon exited during startup: {e}\n")
            sys.stderr.flush()
        return exit_code
    except Exception as e:
        sys.stderr.write(f"Daemon crashed: {e}\n")
        import traceback

        traceback.print_exc(file=sys.stderr)
        sys.stderr.flush()
        return 1


type _ValidatorStarter = Callable[[str], Awaitable[grpc.aio.Server]]


async def _serve_native(address: str) -> grpc.aio.Server:
    """Lazily import and start the Native validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running Native validator gRPC server.
    """
    from apme_engine.daemon import native_validator_server

    return await native_validator_server.serve(address)


async def _serve_opa(address: str) -> grpc.aio.Server:
    """Lazily import and start the OPA validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running OPA validator gRPC server.
    """
    from apme_engine.daemon import opa_validator_server

    return await opa_validator_server.serve(address)


async def _serve_ansible(address: str) -> grpc.aio.Server:
    """Lazily import and start the Ansible validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running Ansible validator gRPC server.
    """
    from apme_engine.daemon import ansible_validator_server

    return await ansible_validator_server.serve(address)


async def _serve_gitleaks(address: str) -> grpc.aio.Server:
    """Lazily import and start the Gitleaks validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running Gitleaks validator gRPC server.
    """
    from apme_engine.daemon import gitleaks_validator_server

    return await gitleaks_validator_server.serve(address)


async def _serve_collection_health(address: str) -> grpc.aio.Server:
    """Lazily import and start the Collection Health validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running Collection Health validator gRPC server.
    """
    from apme_engine.daemon import collection_health_server

    return await collection_health_server.serve(address)


async def _serve_dep_audit(address: str) -> grpc.aio.Server:
    """Lazily import and start the Dep Audit validator gRPC server.

    Args:
        address: Listen address for the gRPC server.

    Returns:
        The running Dep Audit validator gRPC server.
    """
    from apme_engine.daemon import dep_audit_server

    return await dep_audit_server.serve(address)


_VALIDATOR_SERVICES: dict[str, tuple[_ValidatorStarter, str]] = {
    "native": (_serve_native, "Native validator"),
    "opa": (_serve_opa, "OPA validator"),
    "ansible": (_serve_ansible, "Ansible validator"),
    "gitleaks": (_serve_gitleaks, "Gitleaks validator"),
    "collection_health": (_serve_collection_health, "Collection Health validator"),
    "dep_audit": (_serve_dep_audit, "Dep Audit validator"),
}


async def _start_validator_service(name: str, address: str) -> grpc.aio.Server:
    """Start a gRPC validator service by name and report its listen address.

    Args:
        name: Service key from ``_VALIDATOR_SERVICES``.
        address: Listen address for the gRPC server.

    Returns:
        The running gRPC server instance.
    """
    starter, label = _VALIDATOR_SERVICES[name]
    server = await starter(address)
    sys.stderr.write(f"  {label} on {address}\n")
    return server


async def _wait_for_shutdown(
    engine_server: grpc.aio.Server,
    proxy_task: asyncio.Task[None] | None,
    proxy_server: _StoppableProxy | None = None,
) -> None:
    """Wait for a shutdown request, stopping the Engine gracefully first.

    Signal handlers only record the request: the asyncio handler must stay
    signal-safe, and the Galaxy Proxy's Uvicorn handler replaces it while
    serving.  Polling the flag keeps task creation out of signal context while
    still ending the wait when no proxy is running to trigger its own exit.

    Args:
        engine_server: Started Engine gRPC server.
        proxy_task: Galaxy Proxy server task, when the proxy is enabled.
        proxy_server: Galaxy Proxy Uvicorn server, when the proxy is enabled.
            Used to request its shutdown explicitly when a stop signal arrives
            before Uvicorn installed its own handler.

    Raises:
        RuntimeError: If the Galaxy Proxy terminates without a shutdown
            request (required core service), or the Engine terminates first
            while the proxy is still serving.
    """
    engine_wait = asyncio.create_task(engine_server.wait_for_termination(), name="engine-wait")
    waiters: set[asyncio.Task[object]] = {engine_wait}
    if proxy_task is not None:
        waiters.add(proxy_task)
    try:
        while not _shutdown_requested:
            done, _pending = await asyncio.wait(
                waiters,
                timeout=_SHUTDOWN_POLL_INTERVAL_S,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if _shutdown_requested:
                break
            if proxy_task is not None and proxy_task in done:
                msg = "Galaxy Proxy terminated unexpectedly; failing daemon (required core service)"
                sys.stderr.write(f"{msg}\n")
                logger.error(msg)
                # Stop the Engine before the sink drain: it must not keep
                # accepting RPCs while its required Galaxy Proxy is down.
                await engine_server.stop(grace=STOP_GRACE_S)
                raise RuntimeError(msg)
            if engine_wait in done:
                if proxy_task is None:
                    # Engine-only daemon: nothing else is being served.
                    return
                msg = "Engine terminated unexpectedly; failing daemon"
                sys.stderr.write(f"{msg}\n")
                logger.error(msg)
                raise RuntimeError(msg)
        # Requested shutdown: ask the proxy to stop as well.  It may still be
        # starting, before Uvicorn installed its signal handler, so relying on
        # the signal alone could leave it serving until the parent kills us.
        _request_proxy_shutdown(proxy_server)
        # Stop the Engine with grace so active session streams can finish
        # before the sink drain in _run_daemon's finally.
        await engine_server.stop(grace=STOP_GRACE_S)
        logger.info("Daemon shutdown complete (Engine stopped after stop signal)")
        # Gather (rather than suppressing CancelledError around each await):
        # a cancelled task is tolerated, but cancellation of this waiter must
        # still propagate to the caller.
        await gather_stop_tasks(engine_wait, *([proxy_task] if proxy_task is not None else []))
    finally:
        for task in waiters:
            if not task.done():
                task.cancel()
        await asyncio.gather(*waiters, return_exceptions=True)


async def _run_daemon(services: dict[str, str]) -> None:
    """Run all daemon services in a single event loop (blocks forever).

    Args:
        services: Map of service name -> listen address.

    Raises:
        RuntimeError: If the Galaxy Proxy task dies (required core
            service) or the Engine server terminates unexpectedly.
    """
    from apme_engine.log_bridge import install_handler

    install_handler()

    global _shutdown_requested
    _shutdown_requested = False
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError, ValueError):
            loop.add_signal_handler(sig, _request_daemon_shutdown)

    from apme_engine.daemon.engine_server import serve as engine_serve

    servers: list[grpc.aio.Server] = []

    # Set validator env vars so Engine knows where to fan out
    env_map = {
        "native": "NATIVE_GRPC_ADDRESS",
        "opa": "OPA_GRPC_ADDRESS",
        "ansible": "ANSIBLE_GRPC_ADDRESS",
        "gitleaks": "GITLEAKS_GRPC_ADDRESS",
        "collection_health": "COLLECTION_HEALTH_GRPC_ADDRESS",
        "dep_audit": "DEP_AUDIT_GRPC_ADDRESS",
    }
    for name, env_var in env_map.items():
        if name in services:
            os.environ[env_var] = services[name]

    # Start async validators
    for name in _VALIDATOR_SERVICES:
        if name in services:
            servers.append(await _start_validator_service(name, services[name]))

    # Galaxy Proxy (uvicorn, not gRPC) — must start before Engine so
    # APME_GALAXY_PROXY_URL is set when the engine creates session venvs.
    proxy_task: asyncio.Task[None] | None = None
    proxy_server: _StoppableProxy | None = None
    if "galaxy_proxy" in services:
        proxy_addr = services["galaxy_proxy"]
        proxy_host, _, proxy_port_s = proxy_addr.rpartition(":")
        proxy_url = f"http://{proxy_addr}"
        os.environ["APME_GALAXY_PROXY_URL"] = proxy_url

        import uvicorn  # noqa: PLC0415

        from galaxy_proxy.cli import _setup_logging  # noqa: PLC0415
        from galaxy_proxy.proxy.server import create_app  # noqa: PLC0415

        log_level = _setup_logging(0)

        proxy_app = await asyncio.to_thread(create_app)
        config = uvicorn.Config(
            proxy_app,
            host=proxy_host or "127.0.0.1",
            port=int(proxy_port_s),
            log_level=logging.getLevelName(log_level).lower(),
            # Bound the proxy's own graceful phase: active requests get the
            # same grace as gRPC RPCs, then Uvicorn cancels what remains.
            timeout_graceful_shutdown=PROXY_STOP_GRACE_S,
        )
        uvicorn_server = uvicorn.Server(config)
        _chain_uvicorn_shutdown(uvicorn_server)
        proxy_task = asyncio.create_task(uvicorn_server.serve(), name="apme-galaxy-proxy")
        proxy_task.add_done_callback(_log_proxy_task_done)
        proxy_server = uvicorn_server
        sys.stderr.write(f"  Galaxy Proxy on {proxy_url}\n")

    # Start Engine last (depends on validators being up)
    engine_server = await engine_serve(services["engine"])
    servers.append(engine_server)
    sys.stderr.write(f"  Engine on {services['engine']}\n")
    sys.stderr.flush()

    # PE-27: Galaxy Proxy is a required core service. If its task already
    # died during startup, fail the daemon instead of serving without it
    # (the parent's startup/health gate then observes the dead child).
    if proxy_task is not None and proxy_task.done():
        msg = "Galaxy Proxy terminated during startup; failing daemon startup (required core service)"
        sys.stderr.write(f"{msg}\n")
        logger.error(msg)
        raise RuntimeError(msg)

    # Wait until terminated — but fail the daemon if the proxy task ends
    # first, so a mid-life proxy crash cannot leave the daemon half-healthy.
    try:
        await _wait_for_shutdown(engine_server, proxy_task, proxy_server)
    finally:
        # Deliver already-scheduled best-effort reporting events (issue #537)
        # before the process exits.
        await stop_sinks()


def start_daemon(
    *,
    include_optional: bool = False,
    host: str = "127.0.0.1",
) -> DaemonState:
    """Fork a background daemon process running Engine + all validators.

    Args:
        include_optional: Also start optional validators (Gitleaks, Collection Health, Dep Audit).
        host: Bind address (default 127.0.0.1 for localhost-only).

    Returns:
        DaemonState with PID and addresses.
    """
    with _daemon_lifecycle_lock():
        return _start_daemon_unlocked(include_optional=include_optional, host=host)


def _start_daemon_unlocked(
    *,
    include_optional: bool = False,
    host: str = "127.0.0.1",
) -> DaemonState:
    """Start daemon without acquiring the lifecycle lock (caller must hold it).

    Args:
        include_optional: Also start optional validators (Gitleaks, Collection Health, Dep Audit).
        host: Bind address (default 127.0.0.1 for localhost-only).

    Returns:
        DaemonState with PID and addresses.

    Raises:
        RuntimeError: If daemon fails to become healthy, or ``/proc`` identity
            checks are unavailable.
        OSError: If daemon state cannot be persisted after the child is forked;
            the child is terminated and the ownership marker is removed first.
        EngineTlsConfigError: If the Engine client TLS configuration is invalid
            during the startup health poll; the forked child is stopped first.
    """
    _require_proc_identity()

    existing = _daemon_status_unlocked()
    if existing is not None and _pid_alive(existing.pid) and _health_check(existing.engine, timeout=1.0):
        return existing
    if existing is not None:
        _stop_daemon_unlocked()

    services: dict[str, str] = {}
    all_ports = dict(_DEFAULT_PORTS)
    if include_optional:
        all_ports.update(_OPTIONAL_SERVICES)

    _assert_ports_free(host, all_ports)

    for name, port in all_ports.items():
        services[name] = f"{host}:{port}"

    pid = os.fork()
    if pid == 0:
        # Child: detach and run services
        os.setsid()
        # Redirect stdout/stderr to log file
        log_path = _DATA_DIR / "daemon.log"
        _DATA_DIR.mkdir(parents=True, exist_ok=True)
        log_fd = open(log_path, "a")  # noqa: SIM115
        os.dup2(log_fd.fileno(), sys.stdout.fileno())
        os.dup2(log_fd.fileno(), sys.stderr.fileno())

        sys.stderr.write(f"\n--- daemon start {datetime.now(UTC).isoformat()} ---\n")
        sys.stderr.flush()

        os._exit(_daemon_child_exit_code(services))

    # Parent: publish ownership marker before daemon.json so stop_daemon can
    # always verify the child (race if state is visible without a marker).
    try:
        _write_daemon_marker(pid)
    except (RuntimeError, OSError):
        with contextlib.suppress(ProcessLookupError, OSError):
            os.kill(pid, signal.SIGTERM)
        with contextlib.suppress(ChildProcessError, OSError):
            os.waitpid(pid, 0)
        raise

    from apme_engine.daemon.grpc_tls import engine_server_tls_configured

    state = DaemonState(
        pid=pid,
        engine=services["engine"],
        version=_current_version(),
        started_at=datetime.now(UTC).isoformat(),
        services=services,
        tls=engine_server_tls_configured(),
    )
    try:
        state.save()
    except OSError:
        with contextlib.suppress(ProcessLookupError, OSError):
            os.kill(pid, signal.SIGTERM)
        with contextlib.suppress(ChildProcessError, OSError):
            os.waitpid(pid, 0)
        _remove_daemon_marker()
        raise

    # Poll until Engine, required validators, and Galaxy Proxy are healthy
    from apme_engine.daemon.grpc_tls import EngineTlsConfigError
    from apme_engine.daemon.health_check import run_health_checks

    deadline = time.monotonic() + _HEALTH_TIMEOUT
    while time.monotonic() < deadline:
        try:
            results = run_health_checks(state.engine, timeout=1.0)
        except EngineTlsConfigError:
            # The forked daemon is running but cannot be probed with this
            # client TLS configuration; stop it before surfacing the error so
            # a failed start leaves neither an orphan child nor daemon.json.
            _stop_daemon_unlocked()
            raise
        required_ok = all(results[name].get("ok") for name in ("engine", "native", "opa", "ansible", "galaxy_proxy"))
        if required_ok:
            return state
        if not _pid_alive(pid) or _proc_is_zombie(pid):
            # A crashed child stays a zombie until reaped; detect it as exited
            # instead of waiting out the whole health timeout.
            _reap_daemon_child(pid)
            DaemonState.remove()
            msg = "Daemon process exited before becoming healthy"
            raise RuntimeError(msg)
        time.sleep(_HEALTH_POLL_INTERVAL)

    # Timed out — kill the child and clean up
    _stop_daemon_unlocked()
    msg = f"Daemon did not become healthy within {_HEALTH_TIMEOUT}s"
    raise RuntimeError(msg)


def stop_daemon() -> bool:
    """Stop a running daemon.

    Returns:
        True if a daemon was stopped, False if none was running.
    """
    with _daemon_lifecycle_lock():
        return _stop_daemon_unlocked()


def _stop_daemon_unlocked() -> bool:
    """Stop daemon without acquiring the lifecycle lock (caller must hold it).

    Returns:
        True if a daemon was stopped, False if none was running.
    """
    state = DaemonState.load()
    if state is None:
        return False

    if not _verify_daemon_ownership(state.pid):
        DaemonState.remove()
        return False

    if _pid_alive(state.pid):
        try:
            # Record the identity before signaling: the PID may be recycled
            # while we wait for the daemon's graceful shutdown.
            starttime = _marker_starttime(state.pid)
            os.kill(state.pid, signal.SIGTERM)
            # The daemon stops its servers with grace and then drains in-flight
            # reporting emissions; SIGKILL only after that whole budget is
            # spent, otherwise a pending best-effort report is lost.
            if not _wait_for_daemon_exit(state.pid, starttime) and _verify_daemon_ownership(state.pid):
                os.kill(state.pid, signal.SIGKILL)
        except OSError:
            pass

    DaemonState.remove()
    return True


def _process_identity_alive(pid: int, starttime: int | None) -> bool:
    """Return True while *pid* is alive with the recorded starttime.

    Args:
        pid: Process ID to check.
        starttime: Starttime recorded before signaling, or None when the
            marker could not be read (fall back to PID liveness).

    Returns:
        True when the process is still the one that was signaled.
    """
    if not _pid_alive(pid):
        return False
    if _proc_is_zombie(pid):
        # An exited-but-unreaped child still answers kill(pid, 0) and keeps its
        # /proc starttime. Count it as exited so stop does not wait out the
        # whole shutdown budget for a process that is already gone, and reap
        # it when it is this process's child.
        _reap_daemon_child(pid)
        return False
    if starttime is None:
        return True
    return _proc_starttime(pid) == starttime


def _wait_for_daemon_exit(pid: int, starttime: int | None = None) -> bool:
    """Wait up to the graceful shutdown budget for *pid* to exit.

    Stops early when the PID no longer belongs to the signaled process, so a
    recycled PID is never mistaken for a still-running daemon.

    Args:
        pid: Daemon process ID that received SIGTERM.
        starttime: Kernel starttime recorded for *pid* before signaling.

    Returns:
        True when the process exited (or its identity changed) within the
        budget, False otherwise.
    """
    polls = max(1, int(SHUTDOWN_TIMEOUT_S / _STOP_POLL_INTERVAL_S))
    for _ in range(polls):
        if not _process_identity_alive(pid, starttime):
            return True
        time.sleep(_STOP_POLL_INTERVAL_S)
    return not _process_identity_alive(pid, starttime)


def _is_within_startup_window(state: DaemonState) -> bool:
    """Return True when *state* was published recently and may still be starting.

    Args:
        state: Persisted daemon state with ``started_at``.

    Returns:
        True when ``started_at`` is within ``_HEALTH_TIMEOUT`` of now.
    """
    try:
        started = datetime.fromisoformat(state.started_at)
    except ValueError:
        return False
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return (datetime.now(UTC) - started).total_seconds() < _HEALTH_TIMEOUT


def daemon_status() -> DaemonState | None:
    """Check daemon status.

    Returns:
        DaemonState if running, None otherwise.
    """
    with _daemon_lifecycle_lock():
        return _daemon_status_unlocked()


def _daemon_status_unlocked() -> DaemonState | None:
    """Check daemon status without acquiring the lifecycle lock.

    Returns:
        DaemonState if running, None otherwise.

    Raises:
        RuntimeError: When a live process owns daemon ports but cannot be
            verified or health-checked (blocks unsafe auto-start), or when a
            verified daemon is still within its startup health window.
    """
    state = DaemonState.load()
    if state is None:
        return None
    if not _pid_alive(state.pid):
        DaemonState.remove()
        return None
    if not _health_check(state.engine, timeout=1.0):
        # Crashed process, unbound marker, or PID reuse without a stop-safe marker.
        if _verify_daemon_ownership(state.pid):
            # Concurrent ensure_daemon() during start_daemon()'s health poll must
            # not treat the still-starting process as stale and kill it.
            if _is_within_startup_window(state):
                msg = (
                    f"Daemon (pid {state.pid}) is still starting. "
                    f"Wait for required health checks to complete, then retry."
                )
                raise RuntimeError(msg)
            from apme_engine.daemon.grpc_tls import engine_tls_env_configured

            if engine_tls_env_configured() or state.tls:
                # A running owned daemon that fails only the TLS-aware probe is
                # more likely a client/server policy mismatch than a dead
                # process; killing it would destroy a healthy daemon and the
                # restart cannot pass the same probe. The persisted policy
                # covers a caller that has no TLS settings while the daemon
                # serves TLS.
                msg = (
                    f"Daemon (pid {state.pid}) is running but did not answer the health "
                    f"probe with the configured Engine TLS settings (daemon TLS: "
                    f"{'on' if state.tls else 'off'}). Verify APME_ENGINE_CLIENT_TLS_* "
                    f"matches the daemon's APME_ENGINE_TLS_* configuration (or unset "
                    f"both for the loopback default) before stopping it."
                )
                raise RuntimeError(msg)
            _stop_daemon_unlocked()
            return None
        # Live PID, failed Engine health, no ownership proof. If the recorded
        # Engine port is bound or cannot be checked, auto-start may collide —
        # ask the operator to investigate instead of deleting state and retrying.
        if _address_port_bound(state.engine):
            msg = (
                f"A live process (pid {state.pid}) does not answer Engine health "
                f"and cannot be verified for ownership. Its recorded Engine "
                f"port is in use or could not be checked. Verify the process "
                f"and port owner before stopping anything; after confirming "
                f"the state is stale and the port is free, remove "
                f"`{_STATE_FILE}` if it remains, then retry. "
                f"Auto-start is blocked to avoid port conflicts."
            )
            raise RuntimeError(msg)
        DaemonState.remove()
        return None
    return state


def ensure_daemon() -> str:
    """Ensure a daemon is running and return the Engine address.

    Discovery order:
    1. APME_ENGINE_ADDRESS env var (explicit, wins always)
    2. daemon.json exists and PID is alive
    3. Auto-start daemon

    Restarts on version mismatch.  Delegates to ``start_daemon()``
    which raises ``RuntimeError`` if the daemon fails to start.

    Returns:
        Engine gRPC address (e.g. "127.0.0.1:50051").
    """
    # 1. Explicit env var
    addr = os.environ.get("APME_ENGINE_ADDRESS")
    if addr:
        return addr

    # 2. Existing daemon / 3. Auto-start — serialized to prevent concurrent forks
    with _daemon_lifecycle_lock():
        state = _daemon_status_unlocked()
        if state is not None:
            current = _current_version()
            if state.version != current:
                sys.stderr.write(f"Daemon version {state.version} != installed {current}, restarting...\n")
                sys.stderr.flush()
                _stop_daemon_unlocked()
            else:
                return state.engine

        sys.stderr.write("Starting APME daemon...\n")
        sys.stderr.flush()
        state = _start_daemon_unlocked()
        sys.stderr.write(f"Daemon ready on {state.engine} (pid {state.pid})\n")
        sys.stderr.flush()
        return state.engine
