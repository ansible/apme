"""RFC 9745 (Deprecation) and RFC 8594 (Sunset) headers for the Gateway API (ADR-060).

External consumers of ``/api/v1`` need a machine-readable signal that an
endpoint is on its way out — well before removal. The Gateway registers
deprecated endpoints in :data:`DEPRECATED_ENDPOINTS` and injects the
``Deprecation``, ``Sunset`` and ``Link`` response headers on matching
requests.

Until an endpoint is actually deprecated the registry is empty; the
middleware and registry ship now so that deprecation announcements are a
one-line registry entry instead of a new implementation.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass(frozen=True)
class DeprecationInfo:
    """Deprecation metadata for one endpoint.

    Attributes:
        sunset_at: UTC datetime after which the endpoint may be removed
            (RFC 8594 ``Sunset`` header, HTTP-date format). ``None`` when no
            removal date has been committed to yet.
        deprecated_at: UTC datetime at which the deprecation was announced
            (RFC 9745 ``Deprecation`` header as an SF Date ``@<unix>``).
            ``None`` omits the RFC 9745 header entirely; RFC 9745 defines
            no boolean placeholder, so none is ever sent.
        migration_link: URL of migration documentation; emitted as
            ``Link: <url>; rel="sunset"`` when set.
    """

    sunset_at: datetime | None = None
    deprecated_at: datetime | None = None
    migration_link: str | None = None


# Keyed by (HTTP method, path template with ``{param}`` placeholders).
# Empty until a real endpoint is deprecated — adding an entry here is the
# trigger for RFC 9745/8594 headers on that endpoint.
DEPRECATED_ENDPOINTS: dict[tuple[str, str], DeprecationInfo] = {}


def _template_regex(template: str) -> re.Pattern[str]:
    """Compile an OpenAPI-style path template to a full-match regex.

    Args:
        template: Path template, e.g. ``/api/v1/scans/{scan_id}``.

    Returns:
        Compiled regex matching concrete paths (parameters match one segment).
    """
    parts = re.split(r"(\{[^}/]+\})", template)
    rebuilt = "".join("[^/]+" if p.startswith("{") else re.escape(p) for p in parts)
    return re.compile(f"^{rebuilt}/?$")


@dataclass(frozen=True)
class _RouteMatcher:
    method: str
    regex: re.Pattern[str]
    info: DeprecationInfo


def _build_matchers() -> list[_RouteMatcher]:
    matchers: list[_RouteMatcher] = []
    for (method, template), info in DEPRECATED_ENDPOINTS.items():
        matchers.append(_RouteMatcher(method=method.upper(), regex=_template_regex(template), info=info))
    return matchers


def register_deprecation(method: str, path_template: str, info: DeprecationInfo) -> None:
    """Register *info* for the endpoint *path_template* and *method*.

    Args:
        method: HTTP method (case-insensitive).
        path_template: OpenAPI-style path template, e.g. ``/api/v1/scans/{id}``.
        info: Deprecation metadata to emit on matching responses.
    """
    DEPRECATED_ENDPOINTS[(method.upper(), path_template)] = info


def clear_deprecation_registry() -> None:
    """Empty :data:`DEPRECATED_ENDPOINTS` (test helper)."""
    DEPRECATED_ENDPOINTS.clear()


def _deprecation_header_value(info: DeprecationInfo) -> str | None:
    if info.deprecated_at is None:
        return None
    return f"@{int(info.deprecated_at.astimezone(UTC).timestamp())}"


def _sunset_header_value(sunset_at: datetime) -> str:
    return format_datetime(sunset_at.astimezone(UTC), usegmt=True)


class DeprecationHeaderMiddleware:
    """Inject RFC 9745/8594 headers on responses for registered endpoints."""

    def __init__(self, app: ASGIApp) -> None:
        """Wrap *app* with the deprecation header injector.

        Args:
            app: Downstream ASGI application.
        """
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """ASGI entrypoint: stamp deprecation headers on matching HTTP responses.

        Args:
            scope: ASGI connection scope.
            receive: ASGI receive callable.
            send: ASGI send callable.
        """
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        matchers = _build_matchers()
        if not matchers:
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))
        info: DeprecationInfo | None = None
        for matcher in matchers:
            if matcher.method == method and matcher.regex.match(path):
                info = matcher.info
                break

        if info is None:
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                deprecation_value = _deprecation_header_value(info)
                if deprecation_value is not None:
                    headers.append((b"deprecation", deprecation_value.encode()))
                if info.sunset_at is not None:
                    headers.append((b"sunset", _sunset_header_value(info.sunset_at).encode()))
                if info.migration_link:
                    headers.append((b"link", f'<{info.migration_link}>; rel="sunset"'.encode()))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)
