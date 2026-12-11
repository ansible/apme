from __future__ import annotations

# Tests use names as specifications; per-test docstrings add no signal.
# ruff: noqa: D100,D103
# pytest's decorator is intentionally untyped in the installed test stubs.
# mypy: disable-error-code="untyped-decorator"
import httpx
import pytest

from apme_mcp.gateway_client import GatewayClient, GatewayError, project_path, strip_url_credentials


@pytest.mark.asyncio
async def test_client_posts_json() -> None:
    request = httpx.Request("POST", "http://127.0.0.1/api/v1/projects")
    response = httpx.Response(201, json={"id": "p1"}, request=request)

    async def handler(_: httpx.Request) -> httpx.Response:
        return response

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        assert await client.post("/api/v1/projects", {"name": "demo"}) == {"id": "p1"}


@pytest.mark.asyncio
async def test_client_redacts_credentials_in_errors() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"scm_token": "secret-value", "message": "invalid"}, request=request)

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError, match=r"\[REDACTED\]"):
            await client.post("/api/v1/projects", {"scm_token": "secret-value"})


@pytest.mark.asyncio
async def test_client_does_not_expose_non_json_error_body() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="scm_token=secret-value", request=request)

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/projects", {"scm_token": "secret-value"})
        assert "secret-value" not in str(error.value)


def test_project_path_rejects_path_injection() -> None:
    with pytest.raises(ValueError):
        project_path("p1/operation")


def test_project_path_quotes_reserved_characters() -> None:
    assert project_path("p1?x=violations") == "/api/v1/projects/p1%3Fx%3Dviolations"


def test_client_rejects_remote_gateway_by_default() -> None:
    with pytest.raises(ValueError, match="loopback"):
        GatewayClient("https://gateway.example")


@pytest.mark.asyncio
async def test_client_scrubs_url_credentials_embedded_in_validation_messages() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://ci:hunter2@galaxy.example.com/api/'",
                    }
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://galaxy.example.com/api/"})
    message = error.value.detail["detail"][0]["msg"]
    assert "hunter2" not in message
    assert "[REDACTED]@galaxy.example.com" in message
    assert "hunter2" not in str(error.value)
    assert "[REDACTED]@galaxy.example.com" in str(error.value)


@pytest.mark.asyncio
async def test_client_scrubs_password_with_at_sign_in_embedded_url() -> None:
    """Passwords containing ``@`` are redacted whole, not up to the first ``@``."""

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:p@ss@galaxy.example.com/api/'",
                    }
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://galaxy.example.com/api/"})
    message = error.value.detail["detail"][0]["msg"]
    assert "p@ss" not in message
    assert "ss@" not in message
    assert "[REDACTED]@galaxy.example.com" in message
    assert "p@ss" not in str(error.value)
    assert "[REDACTED]@galaxy.example.com" in str(error.value)


@pytest.mark.asyncio
async def test_client_scrubs_quoted_url_without_path() -> None:
    # The Gateway quotes URLs with ``!r`` in validation messages, so a URL
    # with no path ends at the closing quote; that quote must bound the host
    # or the userinfo escapes redaction. Passwords containing ``@`` must
    # still be redacted whole in the same position.

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://ci:hunter2@galaxy.example.com'",
                    },
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:p@ss@galaxy.example.com'",
                    },
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://galaxy.example.com"})
    messages = [entry["msg"] for entry in error.value.detail["detail"]]
    assert "hunter2" not in str(error.value)
    assert "p@ss" not in str(error.value)
    assert "ss@" not in str(error.value)
    assert "[REDACTED]@galaxy.example.com" in messages[0]
    assert "[REDACTED]@galaxy.example.com" in messages[1]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://user:pass@example.com/org/repo.git", "https://example.com/org/repo.git"),
        ("https://token@example.com/org/repo.git", "https://example.com/org/repo.git"),
        ("https://example.com/org/repo.git", "https://example.com/org/repo.git"),
        ("https://user:pass@example.com:8443/org/repo.git", "https://example.com:8443/org/repo.git"),
        ("ssh://git@github.com/org/repo.git", "ssh://github.com/org/repo.git"),
        ("https://user:p%40ss@example.com/repo.git", "https://example.com/repo.git"),
        ("https://user:p@ss@example.com/org/repo.git", "https://example.com/org/repo.git"),
        ("https://user:p@ss@example.com:8443/org/repo.git", "https://example.com:8443/org/repo.git"),
        # Malformed URLs (unterminated IPv6 literal) cannot be parsed safely;
        # the stored value may embed credentials, so it is replaced whole.
        ("https://user:pass@[::1/repo.git", "[REDACTED]"),
        ("https://user:pass@bad@example.com:8443/x", "https://example.com:8443/x"),
    ],
)
def test_strip_url_credentials(url: str, expected: str) -> None:
    assert strip_url_credentials(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://[::1/repo.git",
        "http://[fe80::1%zone/path",
    ],
)
def test_strip_url_credentials_malformed_url_returns_placeholder(url: str) -> None:
    # urlsplit raises ValueError for these; the placeholder must be returned
    # even when no credentials are visible, since the raw value cannot be
    # inspected safely.
    assert strip_url_credentials(url) == "[REDACTED]"
