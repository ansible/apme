"""Unit tests for the gateway project scan driver (ADR-037)."""

from __future__ import annotations

import base64
import os
import tempfile
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme_gateway.scan.driver import (
    _REMOTE_HEAD_CACHE,
    _REMOTE_HEAD_NEG_CACHE,
    _strip_url_userinfo,
    clone_repo,
    fetch_remote_head,
)
from apme_gateway.scm.redaction import redact_credentials


@pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
def _stub_git_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub destination policy; dedicated tests cover network validation.

    Most driver tests exercise auth, caching, redaction and process handling.
    They also patch ``asyncio.get_running_loop`` for executor stubs, which
    would conflict with real DNS resolution. Destination rejection, private
    CIDR allowlists and DNS pinning are covered in
    ``test_scan_driver_destination.py``.

    Args:
        monkeypatch: Pytest fixture used to replace destination resolution.
    """

    async def resolve(url: str) -> tuple[str, str]:
        return url, ""

    monkeypatch.setattr("apme_gateway.scan.driver.resolve_destination", resolve)


def _decode_auth_env(env: dict[str, str]) -> str:
    """Decode the ``http.extraHeader`` basic credentials from a git env mapping.

    Args:
        env: Git subprocess environment containing ``GIT_CONFIG_*`` entries.

    Returns:
        Decoded ``username:password`` credential string.
    """
    count = int(env["GIT_CONFIG_COUNT"])
    value = next(
        env[f"GIT_CONFIG_VALUE_{i}"]
        for i in range(count - 1, -1, -1)
        if env.get(f"GIT_CONFIG_KEY_{i}", "").endswith(".extraHeader")
    )
    scheme, _, encoded = value.partition("Basic ")
    assert scheme.strip().rstrip(":").upper() == "AUTHORIZATION"
    return base64.b64decode(encoded.strip()).decode("utf-8")


async def _async_iter(
    items: list[object],
) -> AsyncIterator[object]:
    """Wrap items into an async iterator for mocking gRPC streams.

    Args:
        items: Objects to yield.

    Yields:
        object: Each item in sequence.
    """
    for item in items:
        yield item


class TestRedactTightenedPatterns:
    """Tightened Basic/Bearer patterns avoid prose while covering headers."""

    def test_bearer_token_masked(self) -> None:
        """Bearer tokens are masked."""
        token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.c29tZXBheWxvYWQ.c2lnbmF0dXJl"
        text = f"Authorization: Bearer {token}"
        result = redact_credentials(text)
        assert token not in result
        assert "[REDACTED]" in result

    def test_plain_english_untouched(self) -> None:
        """Plain English mentioning bearer/basic is left alone."""
        text = "The bearer of bad news arrived yesterday with a Basic understanding of the system"
        assert redact_credentials(text) == text

    def test_bare_basic_prose_untouched(self) -> None:
        """Bare Basic prose without an Authorization prefix is not redacted."""
        text = "This is a Basic understanding of the configuration format"
        assert redact_credentials(text) == text

    def test_short_bearer_fragment_untouched(self) -> None:
        """Short Bearer fragments below the token floor are not redacted."""
        text = "Bearer of light"
        assert redact_credentials(text) == text

    def test_short_basic_auth_header_masked(self) -> None:
        """Short Basic auth values are redacted when prefixed by Authorization."""
        text = "AUTHORIZATION: Basic YTpi"
        result = redact_credentials(text)
        assert "YTpi" not in result
        assert "Basic [REDACTED]" in result

    def test_short_bearer_token_masked(self) -> None:
        """Short bearer access tokens are redacted."""
        text = "Authorization: Bearer ghp_ab"
        result = redact_credentials(text)
        assert "ghp_ab" not in result
        assert "[REDACTED]" in result


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_fetch_remote_head_cache_normalizes_repo_url() -> None:
    """Variant URL spellings share one cache entry; raw URL still goes to git."""
    fake_sha = "e" * 40
    _REMOTE_HEAD_CACHE.clear()
    _REMOTE_HEAD_NEG_CACHE.clear()
    with (
        patch("apme_gateway.scan.driver.asyncio.get_running_loop") as mock_loop,
        patch("apme_gateway.scan.driver.subprocess.run") as mock_run,
    ):
        result = MagicMock()
        result.returncode = 0
        result.stdout = f"{fake_sha}\trefs/heads/main\n"
        mock_run.return_value = result
        mock_loop.return_value.run_in_executor = AsyncMock(side_effect=lambda _exec, func: func())

        sha1 = await fetch_remote_head("https://github.com/org/repo.git", "main")
        assert sha1 == fake_sha
        assert mock_run.call_count == 1
        raw_argv = mock_run.call_args[0][0]
        assert raw_argv[3] == "https://github.com/org/repo.git"

        sha2 = await fetch_remote_head("https://GitHub.com/org/repo", "main")
        assert sha2 == fake_sha
        assert mock_run.call_count == 1


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_redacts_tokens_straddling_stderr_truncation() -> None:
    """Tokens straddling the 500-char cut are masked (redact before truncate)."""
    secret = "ghp_straddlingsecret123456"
    filler = "E" * 470
    stderr = f"{filler} https://x-access-token:{secret}@github.com/org/repo not found"
    assert "@" not in stderr[:500]
    with patch("apme_gateway.scan.driver.asyncio.get_running_loop") as mock_loop:
        result = MagicMock()
        result.returncode = 128
        result.stderr = stderr
        mock_loop.return_value.run_in_executor = AsyncMock(return_value=result)

        with tempfile.TemporaryDirectory() as td:
            dest = os.path.join(td, "repo")
            with pytest.raises(RuntimeError) as exc_info:
                await clone_repo("https://github.com/bad/repo.git", "main", dest)

        assert secret not in str(exc_info.value)
        assert "[REDACTED]" in str(exc_info.value)


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_fetch_remote_head_stores_fresh_timestamp() -> None:
    """Cache entries use the post-subprocess clock reading, not the stale one."""
    fake_sha = "d" * 40
    _REMOTE_HEAD_CACHE.clear()
    _REMOTE_HEAD_NEG_CACHE.clear()
    with (
        patch("apme_gateway.scan.driver.time.monotonic", side_effect=[100.0, 200.0]),
        patch("apme_gateway.scan.driver.asyncio.get_running_loop") as mock_loop,
        patch("apme_gateway.scan.driver.subprocess.run") as mock_run,
    ):
        result = MagicMock()
        result.returncode = 0
        result.stdout = f"{fake_sha}\trefs/heads/main\n"
        mock_run.return_value = result
        mock_loop.return_value.run_in_executor = AsyncMock(side_effect=lambda _exec, func: func())

        sha = await fetch_remote_head("https://github.com/org/fresh.git", "main")
        assert sha == fake_sha

    assert len(_REMOTE_HEAD_CACHE) == 1
    stored_ts = next(iter(_REMOTE_HEAD_CACHE.values()))[0]
    assert stored_ts == 200.0


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_fetch_remote_head_rejects_invalid_branch() -> None:
    """Invalid branch names resolve to None without spawning git."""
    _REMOTE_HEAD_CACHE.clear()
    with patch("apme_gateway.scan.driver.subprocess.run") as mock_run:
        assert await fetch_remote_head("https://github.com/o/r.git", "../escape") is None
    mock_run.assert_not_called()


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_rejects_traversal_branch() -> None:
    """clone_repo validates branch names with the shared validator."""
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError, match="Invalid branch name"):
        await clone_repo("https://github.com/o/r.git", "a/b/../../c", td + "/repo")


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_branch_error_surfaces_rule_reason() -> None:
    """Branch validation errors keep the ref-rule reason via message and cause."""
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError) as exc_info:
        await clone_repo("https://github.com/o/r.git", "a/b/../../c", td + "/repo")
    assert "Invalid branch name" in str(exc_info.value)
    assert ".." in str(exc_info.value)
    assert isinstance(exc_info.value.__cause__, ValueError)


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_fetch_remote_head_rejects_none_branch() -> None:
    """None branch returns None without spawning git or querying refs/heads/None."""
    _REMOTE_HEAD_CACHE.clear()
    with patch("apme_gateway.scan.driver.subprocess.run") as mock_run:
        assert await fetch_remote_head("https://github.com/o/r.git", None) is None  # type: ignore[arg-type]
        assert await fetch_remote_head("https://github.com/o/r.git", 123) is None  # type: ignore[arg-type]
    mock_run.assert_not_called()


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_rejects_none_branch() -> None:
    """None or non-str branch raises before the shared validator."""
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError, match="Invalid branch name"):
        await clone_repo("https://github.com/o/r.git", None, td + "/repo")  # type: ignore[arg-type]
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError, match="Invalid branch name"):
        await clone_repo("https://github.com/o/r.git", 123, td + "/repo")  # type: ignore[arg-type]


def test_strip_url_userinfo_redacts_unsafe_urls() -> None:
    """Unparseable and hostless userinfo URLs never round-trip verbatim."""
    assert _strip_url_userinfo("https://user:pass@[::1/repo.git") == "[REDACTED]"
    assert _strip_url_userinfo("https://user:pass@/repo.git") == "[REDACTED]"
    assert _strip_url_userinfo("https://user:pass@git.example/repo.git") == "https://git.example/repo.git"
    assert _strip_url_userinfo("https://git.example/repo.git") == "https://git.example/repo.git"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_rejects_malformed_url_without_echoing_credentials() -> None:
    """Malformed credential URLs fail at the scheme gate without echoing the value."""
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError) as exc_info:
        await clone_repo("https://user:hunter2!@[::1/repo.git", "main", td + "/repo", "token")
    message = str(exc_info.value)
    assert "Only https:// clone URLs are allowed" in message
    assert "hunter2" not in message
    assert "[::1" not in message


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_scheme_rejection_omits_multiline_credential_url() -> None:
    """Authority-less URLs with embedded line breaks never reach the diagnostic."""
    with tempfile.TemporaryDirectory() as td, pytest.raises(ValueError) as exc_info:
        await clone_repo("x\nuser:pass@host", "main", td + "/repo", None)
    message = str(exc_info.value)
    assert message == "Only https:// clone URLs are allowed."
    assert "pass@host" not in message


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
async def test_clone_repo_auth_failure_diagnostic_omits_url() -> None:
    """Auth-env failures report a fixed diagnostic without echoing the URL."""
    with (
        patch("apme_gateway.scan.driver._apply_git_auth_env", side_effect=ValueError("bad port")),
        tempfile.TemporaryDirectory() as td,
        pytest.raises(ValueError) as exc_info,
    ):
        await clone_repo("https://user:hunter2@git.example/repo.git", "main", td + "/repo", "token")
    assert str(exc_info.value) == "Invalid repository URL for authentication"
