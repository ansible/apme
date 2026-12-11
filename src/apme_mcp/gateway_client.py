"""Typed, credential-safe HTTP client for the APME Gateway REST API."""
# ruff: noqa: D102,D105,D107

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit

import httpx

_SECRET_FIELDS = frozenset({"token", "scm_token", "requirements_token", "password", "secret", "api_key"})
# Matches a scheme://...@ userinfo prefix up to the final ``@`` before the host,
# so passwords containing ``@`` are redacted whole (a first-``@`` match would
# leak the password tail). The lookahead stops at the host boundary, which
# ends at a path slash, a closing quote (Gateway validation messages quote
# URLs with ``!r``), or the end of the string.
_EMBEDDED_CREDENTIALS = re.compile(r"(?<=://)[^/\s\"']*@(?=[^/@\s\"']*(?:[\"'/]|$))")


def strip_url_credentials(url: str) -> str:
    """Return ``url`` without any userinfo credentials.

    Credential-free URLs are returned unchanged, including ports and IPv6
    hosts. Credentials are removed by splitting the netloc at its final
    ``@``, so URLs whose userinfo itself contains ``@`` are still handled.
    URLs that fail RFC 3986 parsing entirely (for example unterminated
    IPv6 literals) cannot be inspected safely — the stored value may still
    embed credentials — so a fixed placeholder is returned instead of the
    original.

    Args:
        url: Absolute URL that may embed ``user:pass@`` userinfo.

    Returns:
        The URL with any userinfo prefix removed from the netloc, or
        ``[REDACTED]`` when the URL is too malformed to parse.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        # urlsplit raises ValueError for malformed netlocs (invalid IPv6
        # literals, NFKC-normalizable characters, ...). Never echo the
        # original: it may contain credentials.
        return "[REDACTED]"
    if "@" not in parts.netloc:
        return url
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, parts.query, parts.fragment))


def _redact(value: Any) -> Any:
    """Return value with credential-shaped fields removed from diagnostics.

    Strings are additionally scrubbed of URLs that embed userinfo
    credentials, so validation messages that echo a credential-bearing URL
    cannot leak it to the MCP host.

    Args:
        value: Parsed JSON value to sanitize recursively.

    Returns:
        The value with secret-looking keys and locations replaced by
        ``[REDACTED]`` and credential-bearing URLs scrubbed from strings.
    """
    if isinstance(value, str):
        return _EMBEDDED_CREDENTIALS.sub("[REDACTED]@", value)
    if isinstance(value, dict):
        location = value.get("loc", [])
        secret_location = isinstance(location, list) and any(
            isinstance(item, str) and item.lower() in _SECRET_FIELDS for item in location
        )
        return {
            key: "[REDACTED]"
            if key.lower() in _SECRET_FIELDS or (secret_location and key.lower() in {"input", "value"})
            else _redact(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


class GatewayError(RuntimeError):
    """Gateway request failure with safe diagnostic context."""

    def __init__(self, status_code: int, path: str, detail: Any) -> None:
        """Create a Gateway failure with redacted diagnostic context.

        Args:
            status_code: HTTP status returned by the Gateway.
            path: Request path that failed.
            detail: Parsed error body; redacted before storage.
        """
        self.status_code = status_code
        self.path = path
        self.detail = _redact(detail)
        super().__init__(f"Gateway request failed ({status_code}) at {path}: {self.detail}")


class GatewayClient:
    """Small async client for existing versioned Gateway routes."""

    def __init__(self, base_url: str | None = None, client: httpx.AsyncClient | None = None) -> None:
        """Create a loopback-only Gateway client.

        Args:
            base_url: Optional Gateway URL; defaults to ``APME_GATEWAY_URL``.
            client: Optional caller-owned HTTP client.

        Raises:
            ValueError: If the URL does not target a loopback hostname.
        """
        configured_url = base_url or os.getenv("APME_GATEWAY_URL") or "http://127.0.0.1:8080"
        self.base_url = configured_url.rstrip("/")
        hostname = urlsplit(self.base_url).hostname
        if hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("APME MCP Gateway URL must target loopback; remote Gateways are unsupported")
        self._client = client
        self._owns_client = client is None

    async def __aenter__(self) -> GatewayClient:
        if self._client is None:
            self._client = httpx.AsyncClient(base_url=self.base_url, timeout=30.0, trust_env=False)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("GatewayClient must be used as an async context manager")
        return self._client

    async def request(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self.client.request(method, path, **kwargs)
        if response.is_error:
            try:
                detail: Any = response.json()
            except ValueError:
                detail = "Gateway returned a non-JSON error response"
            raise GatewayError(response.status_code, path, detail)
        if response.status_code == 204:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise GatewayError(response.status_code, path, "Gateway returned non-JSON response") from exc

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return await self.request("POST", path, json=payload)

    async def patch(self, path: str, payload: dict[str, Any]) -> Any:
        return await self.request("PATCH", path, json=payload)


def project_path(project_id: str, suffix: str = "") -> str:
    """Build project operation path without accepting arbitrary URL paths.

    Args:
        project_id: Project identifier; must be non-empty without slashes.
        suffix: Operation path suffix appended after the identifier.

    Returns:
        The quoted Gateway path for the project operation.

    Raises:
        ValueError: If ``project_id`` is empty or contains a slash.
    """
    if not project_id or "/" in project_id:
        raise ValueError("project_id must be a non-empty identifier")
    return f"/api/v1/projects/{quote(project_id, safe='')}{suffix}"
