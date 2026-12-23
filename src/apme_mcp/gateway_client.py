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
# leak the password tail). Quotes are allowed inside the userinfo because
# real credentials may contain them; excluding them (earlier revisions did)
# let ``user:pa'ss@`` and ``user:pa"ss@`` prefixes slip through unredacted.
# Whitespace cannot join that allowlist without scrubbing unrelated prose,
# so passwords containing spaces stay out of this scrubber's reach — it is
# defense-in-depth only, and the primary control is upstream: Gateway
# validation messages must not echo raw URLs at all. The lookahead stops
# at the host boundary, which ends at a path slash, a closing quote,
# whitespace, or the end of the string — a host-only URL embedded in YAML
# or prose is followed by a line break or comment, so whitespace must
# terminate the host too. Allowing quotes can over-redact pathological
# prose where an ``@`` directly follows a closing quote; over-redaction is
# safe where a leaked credential is not.
_EMBEDDED_CREDENTIALS = re.compile(r"(?<=://)[^/\s]*@(?=[^/@\s\"']*(?:[\"'/\s]|$))")
# Legacy Gateway clone diagnostics echoed `repo_url[:60]`; when the
# truncation cut the userinfo `@`, no userinfo pattern can match the stored
# text and the password fragment survives. Redact the whole echoed tail —
# `re.DOTALL` included, because a rejected authority-less URL can hide
# credentials after a line break, where a single-line `.*` would stop.
_LEGACY_URL_DIAGNOSTICS = re.compile(
    r"(Invalid repository URL for authentication: |Only https:// clone URLs are allowed, got: ).*",
    re.DOTALL,
)


_SENSITIVE_KEY = (
    r"(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|"
    r"private[_-]?key|client[_-]?key|credential|credentials|authorization)"
)
_SECRET_YAML_LINE = re.compile(rf"(?im)^([+-]?\s*(?:-\s*)?[\"']?{_SENSITIVE_KEY}[\"']?\s*:\s*).*$")
_SECRET_INLINE = re.compile(rf"(?i)\b({_SENSITIVE_KEY})\s*=\s*[^\s\"',;]+")
_BEARER_TOKEN = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/-]{4,}")
_OPAQUE_TOKEN = re.compile(
    r"\b(?:AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|xox[baprs]-[A-Za-z0-9-]+|"
    r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]*|sk[_-](?:live|test)[_-][A-Za-z0-9_-]+)\b"
)
_PRIVATE_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL)


def _redact_secret_text(value: str) -> str:
    """Redact credential-bearing URLs and literal secret-shaped text.

    Args:
        value: Text that may contain URL userinfo, secret assignments, or tokens.

    Returns:
        Text with credential-like values replaced by ``[REDACTED]``.
    """
    redacted = _LEGACY_URL_DIAGNOSTICS.sub(r"\1[REDACTED]", value)
    redacted = _EMBEDDED_CREDENTIALS.sub("[REDACTED]@", redacted)
    redacted = _PRIVATE_KEY_BLOCK.sub("[REDACTED]", redacted)
    redacted = _BEARER_TOKEN.sub(r"\1[REDACTED]", redacted)
    redacted = _OPAQUE_TOKEN.sub("[REDACTED]", redacted)
    redacted = _SECRET_YAML_LINE.sub(r"\1[REDACTED]", redacted)
    return _SECRET_INLINE.sub(r"\1=[REDACTED]", redacted)


def strip_url_credentials(url: str) -> str:
    """Return ``url`` without any userinfo credentials.

    Credential-free URLs are returned unchanged, including ports and IPv6
    hosts. Credentials are removed by splitting the netloc at its final
    ``@``, so URLs whose userinfo itself contains ``@`` are still handled.
    URLs that fail RFC 3986 parsing entirely (for example unterminated
    IPv6 literals), and URLs without an authority to inspect (for example
    scheme-less ``user:pass@host`` values, whose credentials parse into
    the path), cannot be inspected safely — the stored value may still
    embed credentials — so a fixed placeholder is returned instead of the
    original.

    Args:
        url: Absolute URL that may embed ``user:pass@`` userinfo.

    Returns:
        The URL with any userinfo prefix removed from the netloc, or
        ``[REDACTED]`` when the URL is too malformed to parse or carries
        no authority whose userinfo could be inspected.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        # urlsplit raises ValueError for malformed netlocs (invalid IPv6
        # literals, NFKC-normalizable characters, ...). Never echo the
        # original: it may contain credentials.
        return "[REDACTED]"
    if not parts.netloc:
        # Without an authority there is no userinfo to inspect, and the
        # raw value may still embed credentials (scheme-less
        # ``user:pass@host`` parses them into the path), so it is never
        # returned as credential-free.
        return "[REDACTED]"
    if "@" not in parts.netloc:
        return url
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, parts.query, parts.fragment))


def scrub_embedded_credentials(value: Any) -> Any:
    """Recursively scrub credential-bearing URLs and secrets from strings.

    Unlike :func:`_redact` this only rewrites strings — secret-looking dict
    keys are left intact — because operation snapshots and SSE payloads are
    functional data, not validation errors: redacting their fields would
    break MCP consumers. Operation diagnostics (``error`` text, result
    details) and repository-derived proposal/finding text may echo
    credential-bearing URLs or literal secret assignments, so every payload
    returned to the MCP host passes through this before leaving the client
    boundary. Legacy clone diagnostics that truncated a credential URL before
    its ``@`` are redacted whole.

    Args:
        value: Parsed JSON value (dict, list, scalar, or None).

    Returns:
        The value with credential-shaped text replaced by ``[REDACTED]``.
    """
    if isinstance(value, str):
        return _redact_secret_text(value)
    if isinstance(value, dict):
        return {key: scrub_embedded_credentials(item) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub_embedded_credentials(item) for item in value]
    return value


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
        return _redact_secret_text(value)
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


def path_segment(value: str, *, name: str) -> str:
    """Validate and quote one identifier for use as a URL path segment.

    Args:
        value: Identifier to place in the path.
        name: Parameter name used in the error message.

    Returns:
        Percent-encoded path segment.

    Raises:
        ValueError: If ``value`` is empty, contains a slash, or is a dot
            segment (``.`` or ``..``), which HTTP clients normalize away.
    """
    if not value or "/" in value or value in {".", ".."}:
        raise ValueError(f"{name} must be a non-empty identifier")
    return quote(value, safe="")


def project_path(project_id: str, suffix: str = "") -> str:
    """Build project operation path without accepting arbitrary URL paths.

    Args:
        project_id: Project identifier; validated and quoted by
            :func:`path_segment`, so it is non-empty, slash-free, and not a
            dot segment (``.`` or ``..``), which HTTP clients normalize away
            and would turn the project-scoped path back into a collection
            path.
        suffix: Operation path suffix appended after the identifier.

    Returns:
        The quoted Gateway path for the project operation.
    """
    return f"/api/v1/projects/{path_segment(project_id, name='project_id')}{suffix}"
