"""Static deployment checks for the bootc VM image."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BOOTC_ROOT = REPO_ROOT / "deploy" / "bootc"
QUADLET_ROOT = BOOTC_ROOT / "quadlet"
MAX_GIT_FETCH_BYTES = 512 * 1024 * 1024
MAX_GIT_FETCH_INODES = 65536


@dataclass(frozen=True)
class _PublishedPort:
    host_ip: str
    host_port: str
    container_port: str


def _parse_publish_port(line: str) -> _PublishedPort:
    """Parse a Quadlet PublishPort entry.

    Args:
        line: Full `PublishPort=` line from a Quadlet file.

    Returns:
        Parsed host IP, host port, and container port.
    """
    assert line.startswith("PublishPort=")
    spec = line.partition("=")[2].split("/", 1)[0].strip()
    if spec.startswith("["):
        host_ip, _, remainder = spec[1:].partition("]")
        remainder = remainder.removeprefix(":")
        host_port, container_port = remainder.split(":", 1)
    else:
        parts = spec.split(":")
        if len(parts) == 3:
            host_ip, host_port, container_port = parts
        elif len(parts) == 2:
            host_ip = ""
            host_port, container_port = parts
        else:
            host_ip = ""
            host_port = ""
            container_port = parts[0]
    return _PublishedPort(host_ip=host_ip, host_port=host_port, container_port=container_port)


def _published_ports(quadlet: Path) -> list[_PublishedPort]:
    """Return all published port entries in file order.

    Args:
        quadlet: Pod Quadlet file.

    Returns:
        Published port configurations.
    """
    return [
        _parse_publish_port(line.strip())
        for line in quadlet.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("PublishPort=")
    ]


def _parse_size(value: str) -> int:
    """Convert a tmpfs size option to bytes.

    Args:
        value: Size value such as `512m` or `65536k`.

    Returns:
        Size in bytes.
    """
    units = {"k": 1024, "m": 1024**2, "g": 1024**3}
    suffix = value[-1].lower()
    if suffix in units:
        return int(value[:-1]) * units[suffix]
    return int(value)


def _quadlet_values(quadlet: Path, key: str) -> list[str]:
    """Read all values for a Quadlet key.

    Args:
        quadlet: Quadlet file to inspect.
        key: Key prefix including `=`.

    Returns:
        Values in file order.
    """
    return [
        line.strip().partition("=")[2]
        for line in quadlet.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith(key)
    ]


@pytest.mark.parametrize("port", ["8080", "50051"])  # type: ignore[untyped-decorator]
def test_bootc_unauthenticated_ports_publish_on_loopback_only(port: str) -> None:
    """Gateway REST and Engine gRPC must not be publicly published by default.

    Args:
        port: Container port to verify.
    """
    entries = [entry for entry in _published_ports(QUADLET_ROOT / "apme.pod") if entry.container_port == port]
    assert entries
    for entry in entries:
        assert entry.host_port == port
        assert entry.host_ip in {"127.0.0.1", "::1"}


def test_bootc_public_firewall_opens_only_ui() -> None:
    """The public firewalld zone must not expose Gateway REST or Engine gRPC."""
    service = ET.parse(BOOTC_ROOT / "apme-firewall.xml").getroot()
    ports = {(port.attrib["port"], port.attrib["protocol"]) for port in service.findall("port")}
    assert ports == {("8081", "tcp")}


def test_bootc_ui_stays_published_for_remote_browser_access() -> None:
    """The UI remains published on the VM interface and proxied API stays local."""
    entries = [entry for entry in _published_ports(QUADLET_ROOT / "apme.pod") if entry.container_port == "8081"]
    assert entries
    for entry in entries:
        assert entry.host_port == "8081"
        assert entry.host_ip in {"", "0.0.0.0"}


def test_bootc_docs_describe_loopback_access_and_outer_auth() -> None:
    """Docs must not advertise public Gateway REST and must explain safe access."""
    readme = (BOOTC_ROOT / "README.md").read_text(encoding="utf-8")
    env_example = (BOOTC_ROOT / "apme.env.example").read_text(encoding="utf-8")
    assert "http://<vm-ip>:8080" not in readme
    assert "http://<vm-ip>:8081" in readme
    assert "SSH tunnel" in readme
    assert "authenticating" in readme
    assert "8080" in readme and "50051" in readme
    assert "loopback" in env_example


def test_bootc_gateway_env_defaults_precede_operator_file() -> None:
    """Shipped defaults are read before apme.env so operators can override them."""
    gateway = QUADLET_ROOT / "apme-gateway.container"
    env_files = [
        line.strip() for line in gateway.read_text(encoding="utf-8").splitlines() if line.startswith("EnvironmentFile=")
    ]
    assert env_files == [
        "EnvironmentFile=/usr/share/apme/apme.env.defaults",
        "EnvironmentFile=/etc/apme/env/apme.env",
    ]
    defaults = (BOOTC_ROOT / "apme.env.defaults").read_text(encoding="utf-8")
    assert "APME_GATEWAY_TOKEN_KEY_FILE=/var/lib/apme/gateway/token.key" in defaults
    # The Quadlet must not force the key path with Environment=: podman applies
    # --env after --env-file, which would override the operator's apme.env.
    assert not any(
        value.startswith("APME_GATEWAY_TOKEN_KEY_FILE=") for value in _quadlet_values(gateway, "Environment=")
    )


def test_bootc_gateway_configures_bounded_git_fetch_tmpfs() -> None:
    """The Gateway Quadlet wires APME_GIT_FETCH_ROOT to a bounded tmpfs."""
    gateway = QUADLET_ROOT / "apme-gateway.container"
    assert "APME_GIT_FETCH_ROOT=/run/apme-git" in _quadlet_values(gateway, "Environment=")
    tmpfs_values = _quadlet_values(gateway, "Tmpfs=")
    assert len(tmpfs_values) == 1
    mount_path, separator, options = tmpfs_values[0].partition(":")
    assert separator and mount_path == "/run/apme-git"
    tokens = options.split(",")
    parsed: dict[str, str] = {}
    for token in tokens:
        key, _, value = token.partition("=")
        parsed[key] = value
    assert "rw" in parsed
    assert _parse_size(parsed["size"]) <= MAX_GIT_FETCH_BYTES
    inodes = int(parsed["nr_inodes"])
    assert 0 < inodes <= MAX_GIT_FETCH_INODES
    assert parsed["mode"] == "0700"
    assert parsed["uid"] == "1001"
    assert parsed["gid"] == "0"


def test_bootc_docs_and_env_cover_git_fetch_storage_and_private_cidrs() -> None:
    """Bootc docs describe the tmpfs limits and private Git CIDR allowlist."""
    readme = (BOOTC_ROOT / "README.md").read_text(encoding="utf-8")
    env_example = (BOOTC_ROOT / "apme.env.example").read_text(encoding="utf-8")
    assert "/run/apme-git" in readme
    assert "APME_GIT_PRIVATE_CIDRS" in readme
    assert "APME_GIT_FETCH_ROOT" in readme
    assert "APME_GIT_PRIVATE_CIDRS" in env_example
    assert "SAFE_GIT_FETCH.md" in readme
