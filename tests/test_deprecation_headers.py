"""Tests for the RFC 9745/8594 deprecation header middleware (ADR-060)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI, WebSocket
from httpx import ASGITransport, AsyncClient

from apme_gateway.api import deprecation
from apme_gateway.api.deprecation import (
    DEPRECATED_ENDPOINTS,
    DeprecationHeaderMiddleware,
    DeprecationInfo,
    _template_regex,
    clear_deprecation_registry,
    register_deprecation,
)


@pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
def _clean_registry() -> Iterator[None]:
    """Keep the global registry isolated between tests."""
    DEPRECATED_ENDPOINTS.clear()
    yield
    DEPRECATED_ENDPOINTS.clear()


def _make_app() -> FastAPI:
    """Build a test app with the deprecation middleware registered.

    Returns:
        FastAPI app exposing one HTTP and one WebSocket endpoint.
    """
    app = FastAPI()

    @app.get("/api/v1/scans/{scan_id}")  # type: ignore[untyped-decorator]
    def _get_scan(scan_id: str) -> dict[str, str]:
        """Return the scan id for middleware header tests.

        Args:
            scan_id: Scan identifier from the path.

        Returns:
            Echo payload with the scan id.
        """
        return {"scan_id": scan_id}

    @app.websocket("/api/v1/ws/live")  # type: ignore[untyped-decorator]
    async def _live(ws: WebSocket) -> None:
        """Minimal WebSocket endpoint used to verify WS responses pass through.

        Args:
            ws: WebSocket connection to echo one message on.
        """
        await ws.accept()
        await ws.send_json({"ok": True})
        await ws.close()

    app.add_middleware(DeprecationHeaderMiddleware)
    return app


async def _get(path: str) -> tuple[int, dict[str, str]]:
    """Fetch *path* from a fresh app and return status and headers.

    Args:
        path: Request path to fetch.

    Returns:
        Tuple of HTTP status code and response headers.
    """
    transport = ASGITransport(app=_make_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get(path)
    return resp.status_code, dict(resp.headers)


def test_template_regex_matches_single_segment() -> None:
    """Template params match a single path segment only."""
    regex = _template_regex("/api/v1/scans/{scan_id}")
    assert regex.match("/api/v1/scans/abc-123")
    assert not regex.match("/api/v1/scans")
    assert not regex.match("/api/v1/scans/a/b")
    assert regex.match("/api/v1/scans/abc/")  # tolerate a trailing slash


def test_template_regex_no_params_exact_match() -> None:
    """Parameterless templates require an exact path match."""
    regex = _template_regex("/api/v1/health")
    assert regex.match("/api/v1/health")
    assert not regex.match("/api/v1/health/extra")


async def test_registered_endpoint_emits_deprecation_sunset_and_link() -> None:
    """Registered endpoint responses carry RFC 9745/8594 headers."""
    register_deprecation(
        "GET",
        "/api/v1/scans/{scan_id}",
        DeprecationInfo(
            deprecated_at=datetime(2026, 9, 1, tzinfo=UTC),
            sunset_at=datetime(2027, 3, 1, tzinfo=UTC),
            migration_link="https://docs.example.com/v2-migration",
        ),
    )
    status, headers = await _get("/api/v1/scans/abc")
    assert status == 200
    assert headers["deprecation"] == f"@{int(datetime(2026, 9, 1, tzinfo=UTC).timestamp())}"
    assert headers["sunset"] == "Mon, 01 Mar 2027 00:00:00 GMT"
    assert headers["link"] == '<https://docs.example.com/v2-migration>; rel="sunset"'


async def test_deprecated_without_date_omits_deprecation_header() -> None:
    """No deprecation date omits the RFC 9745 header entirely."""
    register_deprecation("GET", "/api/v1/scans/{scan_id}", DeprecationInfo())
    status, headers = await _get("/api/v1/scans/abc")
    assert status == 200
    assert "deprecation" not in headers
    assert "sunset" not in headers
    assert "link" not in headers


async def test_unregistered_endpoint_has_no_deprecation_headers() -> None:
    """Unregistered endpoints are served without deprecation headers."""
    status, headers = await _get("/api/v1/scans/abc")
    assert status == 200
    assert "deprecation" not in headers
    assert "sunset" not in headers
    assert "link" not in headers


async def test_method_mismatch_has_no_deprecation_headers() -> None:
    """Deprecation registry lookups are method-scoped."""
    register_deprecation("POST", "/api/v1/scans/{scan_id}", DeprecationInfo())
    status, headers = await _get("/api/v1/scans/abc")
    assert status == 200
    assert "deprecation" not in headers


async def test_sunset_only_emits_sunset_header() -> None:
    """A sunset-only registration emits Sunset without a Deprecation header."""
    register_deprecation(
        "GET",
        "/api/v1/scans/{scan_id}",
        DeprecationInfo(sunset_at=datetime(2027, 1, 1, tzinfo=UTC)),
    )
    status, headers = await _get("/api/v1/scans/abc")
    assert status == 200
    assert "deprecation" not in headers
    assert headers["sunset"] == "Fri, 01 Jan 2027 00:00:00 GMT"
    assert "link" not in headers


async def test_registry_clear_helper_empties_entries() -> None:
    """clear_deprecation_registry() empties the process-global registry."""
    register_deprecation("GET", "/api/v1/health", DeprecationInfo())
    assert deprecation.DEPRECATED_ENDPOINTS
    clear_deprecation_registry()
    assert not deprecation.DEPRECATED_ENDPOINTS
