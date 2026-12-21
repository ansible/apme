"""Regression tests for Galaxy server URL validation diagnostics.

Rejection messages must not echo the rejected URL: the URL may embed
userinfo credentials — including characters no downstream scrubber can
reliably match, such as double quotes and whitespace — and validation
errors surface through Gateway and MCP diagnostics where an echoed URL
would expose them.
"""

from __future__ import annotations

# Tests use names as specifications; per-test docstrings add no signal.
# ruff: noqa: D103
# pytest's decorator is intentionally untyped in the installed test stubs.
# mypy: disable-error-code="untyped-decorator"
import pytest

from apme_gateway.api.schemas import _require_https_galaxy_url


@pytest.mark.parametrize(
    "url",
    [
        'https://user:pa"ss@galaxy.example.com/api/',
        "https://user:pa ss@galaxy.example.com/api/",
        "https://user:pa'ss@galaxy.example.com/api/",
        "https://user:p@ss@galaxy.example.com/api/",
        "https://user:hunter2@galaxy.example.com/api/",
    ],
)
def test_userinfo_rejection_omits_raw_url(url: str) -> None:
    with pytest.raises(ValueError, match="must not embed userinfo credentials") as excinfo:
        _require_https_galaxy_url(url)
    message = str(excinfo.value)
    assert url not in message
    assert url.split("://", 1)[1] not in message


def test_scheme_rejection_omits_raw_url() -> None:
    url = "http://user:hunter2@galaxy.example.com/api/"
    with pytest.raises(ValueError, match="must use https with a host") as excinfo:
        _require_https_galaxy_url(url)
    message = str(excinfo.value)
    assert url not in message
    assert "hunter2" not in message


@pytest.mark.parametrize(
    "url",
    [
        "https://localhost/api/",
        "https://127.0.0.1/api/",
        "https://169.254.1.1/api/",
    ],
)
def test_local_address_rejection_omits_raw_url(url: str) -> None:
    with pytest.raises(ValueError, match="must not target a local/link-local address") as excinfo:
        _require_https_galaxy_url(url)
    assert url not in str(excinfo.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://galaxy.example.com/api/",
        "https://galaxy.example.com/",
        "https://example.internal/api/",
    ],
)
def test_valid_urls_pass_through_unchanged(url: str) -> None:
    assert _require_https_galaxy_url(url) == url


@pytest.mark.parametrize(
    "url",
    [
        # A fullwidth colon makes urlsplit raise ValueError; its message
        # echoes the raw netloc — userinfo included — into diagnostics.
        "https://user:pa ss@galaxy.example.com\uff1a443/api/",
        "https://user:hunter2@galaxy.example.com\uff1a443/api/",
    ],
)
def test_parser_error_rejection_omits_raw_url(url: str) -> None:
    with pytest.raises(ValueError, match="could not be parsed as a URL") as excinfo:
        _require_https_galaxy_url(url)
    message = str(excinfo.value)
    assert url not in message
    assert "user:pa ss" not in message
    assert "hunter2" not in message
    assert "galaxy.example.com" not in message


@pytest.mark.parametrize("auth_url", ["", "   "])
def test_auth_url_empty_values_allowed(auth_url: str) -> None:
    assert _require_https_galaxy_url(auth_url, allow_empty=True) == auth_url


@pytest.mark.parametrize(
    "auth_url",
    [
        "http://sso.example.com/auth",
        "https://localhost/auth",
        "https://127.0.0.1/auth",
        "https://169.254.169.254/latest/meta-data",
        "https://user:secret@sso.example.com/auth",
        "not-a-url",
    ],
)
def test_auth_url_rejections_match_url_policy(auth_url: str) -> None:
    with pytest.raises(ValueError):
        _require_https_galaxy_url(auth_url, allow_empty=True)


def test_valid_https_auth_url_passes_through_unchanged() -> None:
    auth_url = "https://sso.example.com/auth"
    assert _require_https_galaxy_url(auth_url, allow_empty=True) == auth_url
