"""Repository URL normalization for cross-system project lookup."""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse, urlsplit


def validate_repo_url(repo_url: str) -> str:
    """Validate a project repository clone URL.

    Accepts absolute ``https://`` URLs with a hostname, including cloud and
    self-hosted SCM hosts, non-default ports, and embedded userinfo. Private
    network hosts remain valid here; deployment destination policy is enforced
    when Gateway actually contacts Git. Loopback, link-local, multicast and
    unspecified literal addresses are rejected because the Git destination
    policy never permits them.

    Args:
        repo_url: Candidate repository clone URL.

    Returns:
        The trimmed URL unchanged apart from surrounding whitespace.

    Raises:
        ValueError: The URL is blank, not HTTPS, lacks a host, has a malformed
            port, contains whitespace or a fragment, or targets a prohibited
            literal address.
    """
    value = repo_url.strip()
    if not value:
        raise ValueError("repo_url cannot be empty or blank")
    if any(character.isspace() for character in value):
        raise ValueError("repo_url must not contain whitespace")
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise ValueError("repo_url has an invalid host or port") from None
    if parsed.scheme.lower() != "https" or not hostname:
        raise ValueError("repo_url must be an absolute https:// URL with a hostname")
    if parsed.fragment:
        raise ValueError("repo_url must not include a fragment")
    bare_host = hostname.rstrip(".").lower()
    if bare_host == "localhost" or bare_host.endswith(".localhost"):
        raise ValueError("repo_url must not target a local or link-local address")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return value
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    if address.is_loopback or address.is_link_local or address.is_multicast or address.is_unspecified:
        raise ValueError("repo_url must not target a local or link-local address")
    return value


def repo_origin(repo_url: str) -> tuple[str, str | None, int | None]:
    """Return the credential-scoping origin for a repository URL.

    Args:
        repo_url: Project or dependency clone URL.

    Returns:
        Lowercase scheme, hostname and effective port tuple.
    """
    parsed = urlsplit(repo_url)
    scheme = parsed.scheme.lower()
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80 if scheme == "http" else None
    return scheme, parsed.hostname, port


def normalize_repo_url(repo_url: str) -> str:
    """Normalize a clone URL for stable comparison across portal and gateway.

    Strips trailing slashes, ``.git`` suffix, userinfo (``user:pass@``), and
    lowercases the hostname. Default ports are stripped (443 for ``https``,
    80 for ``http``) so explicit-default and implicit spellings share one
    identity; all other scheme/port combinations stay distinct (``http`` vs
    ``https``, non-default ports). The path keeps its case: ``Org/Repo``
    and ``org/repo`` are treated as distinct projects. Non-URL inputs are
    returned trimmed without scheme normalization.

    Args:
        repo_url: Raw SCM clone URL from catalog or API clients.

    Returns:
        Canonical ``scheme://host[:port]/org/repo`` form when parseable.
    """
    value = repo_url.strip().rstrip("/")
    try:
        parsed = urlparse(value)
        if not parsed.scheme or not parsed.netloc:
            return value.removesuffix(".git")
        scheme = parsed.scheme.lower()
        try:
            port = parsed.port
        except ValueError:
            # Malformed port (e.g. ``:notaport``) — still strip userinfo from host.
            port = None
        netloc_no_userinfo = parsed.netloc.rsplit("@", 1)[-1]
        hostname = parsed.hostname
        host = hostname.lower() if hostname else netloc_no_userinfo.lower()
        if hostname and ":" in hostname:
            host = f"[{host}]"
        if port is not None:
            is_default = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
            if not is_default:
                host = f"{host}:{port}"
        path = parsed.path.rstrip("/").removesuffix(".git")
        return f"{scheme}://{host}{path}"
    except ValueError:
        return value.removesuffix(".git")
