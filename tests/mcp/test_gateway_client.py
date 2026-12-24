from __future__ import annotations

# Tests use names as specifications; per-test docstrings add no signal.
# ruff: noqa: D100,D103
# pytest's decorator is intentionally untyped in the installed test stubs.
# mypy: disable-error-code="untyped-decorator"
import httpx
import pytest

from apme_mcp.gateway_client import (
    GatewayClient,
    GatewayError,
    path_segment,
    project_path,
    scrub_embedded_credentials,
    strip_url_credentials,
)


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


@pytest.mark.asyncio
async def test_client_scrubs_password_with_apostrophe_in_embedded_url() -> None:
    # Apostrophes occur in real credentials, and the Gateway quotes URLs
    # with ``!r`` in validation messages. A password containing ``'`` (with
    # or without ``@``) must be redacted whole; the earlier pattern excluded
    # ``'`` from the userinfo class, which left ``pa'ss@`` — and the tail of
    # ``p@ss'word@`` — visible in the diagnostic.

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:pa'ss@galaxy.example.com/api/'",
                    },
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:p@ss'word@galaxy.example.com/api/'",
                    },
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://galaxy.example.com/api/"})
    messages = [entry["msg"] for entry in error.value.detail["detail"]]
    assert "pa'ss" not in str(error.value)
    assert "p@ss'word" not in str(error.value)
    assert "ss'word" not in str(error.value)
    assert "[REDACTED]@galaxy.example.com" in messages[0]
    assert "[REDACTED]@galaxy.example.com" in messages[1]


@pytest.mark.asyncio
async def test_client_scrubs_password_with_double_quote_in_embedded_url() -> None:
    # Double quotes occur in real credentials, and the Gateway quotes URLs
    # with ``!r`` (single quotes) in validation messages, so an embedded
    # ``"`` survives into the diagnostic. A password containing ``"`` (with
    # or without ``@``) must be redacted whole; the earlier pattern excluded
    # ``"`` from the userinfo class, which left ``pa"ss@`` — and the tail of
    # ``p@ss"word`` — visible in the diagnostic.

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:pa\"ss@galaxy.example.com/api/'",
                    },
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials: "
                        "'https://user:p@ss\"word@galaxy.example.com/api/'",
                    },
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://galaxy.example.com/api/"})
    messages = [entry["msg"] for entry in error.value.detail["detail"]]
    assert 'pa"ss' not in str(error.value)
    assert 'p@ss"word' not in str(error.value)
    assert '"word@' not in str(error.value)
    assert "[REDACTED]@galaxy.example.com" in messages[0]
    assert "[REDACTED]@galaxy.example.com" in messages[1]


@pytest.mark.asyncio
async def test_gateway_userinfo_rejections_omit_raw_url() -> None:
    # The Gateway no longer echoes the rejected URL in its validation
    # messages: passwords containing characters the client scrubber cannot
    # reliably match (whitespace, for one) would leak through any echo, so
    # the fixed message must carry no URL at all. The client surfaces it
    # verbatim, and no credential can appear in the error text.

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "loc": ["body", "url"],
                        "type": "value_error",
                        "msg": "Galaxy server URL must not embed userinfo credentials.",
                    }
                ]
            },
            request=request,
        )

    async with GatewayClient(
        "http://127.0.0.1", httpx.AsyncClient(base_url="http://127.0.0.1", transport=httpx.MockTransport(handler))
    ) as client:
        with pytest.raises(GatewayError) as error:
            await client.post("/api/v1/settings/galaxy-servers", {"url": "https://user:pa ss@galaxy.example.com/api/"})
    message = error.value.detail["detail"][0]["msg"]
    assert message == "Galaxy server URL must not embed userinfo credentials."
    assert "pa ss" not in str(error.value)
    assert "galaxy.example.com" not in str(error.value)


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


@pytest.mark.parametrize(
    ("diagnostic", "expected"),
    [
        # Truncation cut the userinfo "@": no userinfo pattern can match, so
        # the whole echoed tail must be redacted.
        (
            "Invalid repository URL for authentication: https://user:" + "x" * 47,
            "Invalid repository URL for authentication: [REDACTED]",
        ),
        # Untruncated legacy diagnostic: redacted whole even though the
        # embedded-credentials pattern could also match it.
        (
            "Invalid repository URL for authentication: https://user:pass@example.com/repo.git",
            "Invalid repository URL for authentication: [REDACTED]",
        ),
        # The sibling legacy scheme-check echo redacts the same way.
        (
            "Only https:// clone URLs are allowed, got: https://user:" + "y" * 33,
            "Only https:// clone URLs are allowed, got: [REDACTED]",
        ),
        # A rejected authority-less URL can hide credentials after a line
        # break; the redaction must cover the whole multi-line tail.
        (
            "Only https:// clone URLs are allowed, got: x\nuser:pass@host",
            "Only https:// clone URLs are allowed, got: [REDACTED]",
        ),
        # Embedded in a longer composite message.
        (
            "scan failed: Invalid repository URL for authentication: https://user:zz",
            "scan failed: Invalid repository URL for authentication: [REDACTED]",
        ),
    ],
)
def test_scrub_embedded_credentials_redacts_legacy_clone_diagnostics(diagnostic: str, expected: str) -> None:
    assert scrub_embedded_credentials(diagnostic) == expected


def test_scrub_embedded_credentials_redacts_legacy_diagnostic_fields_recursively() -> None:
    payload = {
        "status": "failed",
        "error": "Invalid repository URL for authentication: https://user:" + "x" * 47,
        "result": {"details": ["Only https:// clone URLs are allowed, got: https://user:" + "y" * 33]},
    }
    scrubbed = scrub_embedded_credentials(payload)
    assert scrubbed["error"] == "Invalid repository URL for authentication: [REDACTED]"
    assert scrubbed["result"]["details"][0] == "Only https:// clone URLs are allowed, got: [REDACTED]"


def test_scrub_embedded_credentials_redacts_host_only_urls() -> None:
    # Host-only URLs must redact at whitespace, newlines, and end of string.
    assert (
        scrub_embedded_credentials("url: https://user:pass@repo.example # comment")
        == "url: https://[REDACTED]@repo.example # comment"
    )
    assert (
        scrub_embedded_credentials("url: https://user:pass@repo.example\nnext: value")
        == "url: https://[REDACTED]@repo.example\nnext: value"
    )
    assert scrub_embedded_credentials("url: https://user:pass@repo.example") == "url: https://[REDACTED]@repo.example"


def test_scrub_embedded_credentials_redacts_literal_secrets() -> None:
    text = (
        "password: hunter2\n"
        "+ token: abc123\n"
        "Authorization: Bearer abcdef123\n"
        "aws_key=AKIAIOSFODNN7EXAMPLE\n"
        "api_key=inline-secret"
    )
    scrubbed = scrub_embedded_credentials(text)
    for secret in ("hunter2", "abc123", "abcdef123", "AKIAIOSFODNN7EXAMPLE", "inline-secret"):
        assert secret not in scrubbed
    assert scrubbed.startswith("password: [REDACTED]")
    assert "+ token: [REDACTED]" in scrubbed


@pytest.mark.parametrize(
    "url",
    [
        # Without an authority there is no userinfo to inspect, and the raw
        # value may embed credentials that parsed into the path or scheme.
        "user:pass@host",
        "user:pass@host/path",
        "git@host:path/repo.git",
        "github.com/org/repo.git",
        "localhost:8443",
    ],
)
def test_strip_url_credentials_redacts_authorityless_values(url: str) -> None:
    assert strip_url_credentials(url) == "[REDACTED]"


def test_strip_url_credentials_preserves_authority_bearing_urls() -> None:
    # A scheme-less authority still exposes inspectable userinfo.
    stripped = strip_url_credentials("//user:pass@host/repo.git")
    assert "@" not in stripped
    assert stripped.endswith("host/repo.git")


def test_project_path_rejects_dot_segments() -> None:
    # HTTP clients normalize "." and ".." path segments away, which would
    # turn a project-scoped path back into the projects collection path.
    with pytest.raises(ValueError):
        project_path(".")
    with pytest.raises(ValueError):
        project_path("..")
    with pytest.raises(ValueError):
        project_path(".", "/operation")


def test_path_segment_rejects_dot_segments_and_slashes() -> None:
    for bad in (".", "..", "a/b", ""):
        with pytest.raises(ValueError):
            path_segment(bad, name="scan_id")


def test_path_segment_quotes_reserved_characters() -> None:
    assert path_segment("scan 42#x", name="scan_id") == "scan%2042%23x"
