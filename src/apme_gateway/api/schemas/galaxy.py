"""Galaxy API schemas."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from pydantic import BaseModel, field_validator


class GalaxyServerSchema(BaseModel):  # type: ignore[misc]
    """A globally configured Galaxy/Automation Hub server.

    Attributes:
        id: Auto-increment primary key.
        name: Short label (e.g. ``automation_hub``).
        url: Base URL of the Galaxy / Automation Hub API.
        auth_url: SSO/Keycloak token endpoint (empty if not applicable).
        has_token: Whether a token is configured (token value is never exposed).
        validate_certs: TLS verification override, or null to inherit the proxy default.
        created_at: ISO 8601 creation timestamp.
        updated_at: ISO 8601 last-update timestamp.
    """

    id: int
    name: str
    url: str
    auth_url: str = ""
    has_token: bool = False
    validate_certs: bool | None = None
    created_at: str
    updated_at: str


class CreateGalaxyServerRequest(BaseModel):  # type: ignore[misc]
    """Request body for creating a Galaxy server.

    Attributes:
        name: Short label.
        url: Base API URL (``https://`` only — mirrors the proxy's 422 gate).
        token: API token (optional, empty for public Galaxy).
        auth_url: SSO/Keycloak token endpoint (optional, same gate as ``url``).
        validate_certs: TLS verification override, or null to inherit the proxy default.
    """

    name: str
    url: str
    token: str = ""
    auth_url: str = ""
    validate_certs: bool | None = None

    @field_validator("url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_url(cls, url: str) -> str:
        """Reject non-HTTPS Galaxy server URLs before storing.

        Args:
            url: Galaxy server base API URL.

        Returns:
            The unchanged URL.
        """
        return require_https_galaxy_url(url)

    @field_validator("auth_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_auth_url(cls, auth_url: str) -> str:
        """Validate the optional SSO endpoint with the same URL gate.

        Args:
            auth_url: Optional SSO/Keycloak token endpoint.

        Returns:
            The unchanged auth URL (empty values are allowed).
        """
        return require_https_galaxy_url(auth_url, allow_empty=True)


class UpdateGalaxyServerRequest(BaseModel):  # type: ignore[misc]
    """Partial update for Galaxy server fields.

    Attributes:
        name: New display label.
        url: New base API URL (``https://`` only when provided).
        token: New API token (omit or None to leave unchanged).
        auth_url: New SSO endpoint (same gate as ``url``; empty clears).
        validate_certs: TLS policy; explicit null resets to the proxy default.
    """

    name: str | None = None
    url: str | None = None
    token: str | None = None
    auth_url: str | None = None
    validate_certs: bool | None = None

    @field_validator("url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_url(cls, url: str | None) -> str | None:
        """Reject non-HTTPS Galaxy server URLs before storing.

        Args:
            url: New base API URL, or None to leave unchanged.

        Returns:
            The unchanged URL.
        """
        if url is None:
            return None
        return require_https_galaxy_url(url)

    @field_validator("auth_url")  # type: ignore[untyped-decorator]
    @classmethod
    def _validate_auth_url(cls, auth_url: str | None) -> str | None:
        """Validate an updated SSO endpoint with the same URL gate.

        Args:
            auth_url: New SSO endpoint, or None to leave unchanged.

        Returns:
            The unchanged auth URL (empty values are allowed).
        """
        if auth_url is None:
            return None
        return require_https_galaxy_url(auth_url, allow_empty=True)


def require_https_galaxy_url(url: str, *, allow_empty: bool = False) -> str:
    """Reject Galaxy server URLs the proxy would refuse with 422.

    Mirrors the proxy's scheme/userinfo/host gate (including the
    encoded-literal and IPv4-mapped-IPv6 traps) so one bad row is
    rejected at the row that caused it instead of failing the entire
    pushed server list at sync time. The same gate applies to the
    optional ``auth_url`` endpoint (contacted during token exchange);
    callers validating it pass ``allow_empty=True`` so an absent/blank
    value stays valid. Existing unsafe rows (for example ``http://``)
    should be updated or deleted; they can no longer be created, and
    Gateway proxy sync omits unsafe legacy ``auth_url`` values from its
    push so remaining safe servers still restore. Rejection messages
    deliberately omit the raw URL: a rejected URL may embed userinfo
    credentials (including characters no downstream scrubber can
    reliably match, such as whitespace), and validation errors flow
    into Gateway and MCP diagnostics where an echoed URL would expose
    them.

    Args:
        url: Galaxy server base API URL or optional auth URL.
        allow_empty: Return an empty or whitespace-only value unchanged
            instead of rejecting it (for optional fields such as ``auth_url``).

    Returns:
        The unchanged URL.

    Raises:
        ValueError: If the URL is not ``https://`` with a host, embeds
            userinfo, targets a local/link-local literal address, or
            cannot be parsed as a URL at all.
    """
    if allow_empty and not (url or "").strip():
        return url
    try:
        parsed = urlsplit((url or "").strip())
    except ValueError:
        # urlsplit raises ValueError for netlocs it cannot normalize
        # (NFKC-normalizable characters such as a fullwidth colon, invalid
        # IPv6 literals, ...), and its message echoes the raw netloc —
        # userinfo included — into validation diagnostics. Report a fixed
        # message instead; the caller already holds the URL it submitted.
        raise ValueError("Galaxy server URL could not be parsed as a URL.") from None
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Galaxy server URL must use https with a host.")
    if parsed.username or parsed.password:
        raise ValueError("Galaxy server URL must not embed userinfo credentials.")
    host = parsed.hostname
    bare_host = host.rstrip(".")
    if bare_host == "localhost" or bare_host.endswith(".localhost"):
        raise ValueError("Galaxy server URL must not target a local/link-local address.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            socket.inet_aton(host)
        except OSError:
            return url  # Hostname: cannot judge without DNS; allowed.
        raise ValueError("Galaxy server URL must not target a local/link-local address.") from None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved:
        raise ValueError("Galaxy server URL must not target a local/link-local address.")
    return url


_require_https_galaxy_url = require_https_galaxy_url
