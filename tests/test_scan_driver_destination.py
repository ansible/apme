"""Git destination policy regressions for Gateway project clone and ls-remote."""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme_gateway.scan import driver
from apme_gateway.scan.driver import (
    _REMOTE_HEAD_CACHE,
    _REMOTE_HEAD_NEG_CACHE,
    clone_repo,
    fetch_remote_head,
)


@pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
def _clear_remote_head_cache() -> None:
    """Keep remote-head lookups isolated between destination policy cases."""
    _REMOTE_HEAD_CACHE.clear()
    _REMOTE_HEAD_NEG_CACHE.clear()


@pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
def _stub_curlopt_resolve_probe(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Stub the Git capability probe; dedicated cases cover failure.

    Args:
        monkeypatch: Pytest fixture used to replace the capability probe.

    Returns:
        Stub capability probe for explicit failure cases.
    """
    probe = AsyncMock()
    monkeypatch.setattr(driver, "ensure_git_curlopt_resolve_supported", probe)
    return probe


def _git_config_value(env: dict[str, str], key: str) -> str | None:
    """Return the last merged Git config value for *key*.

    Args:
        env: Git subprocess environment with ``GIT_CONFIG_*`` entries.
        key: Git config key to look up.

    Returns:
        Config value when present, else ``None``.
    """
    for index in range(int(env.get("GIT_CONFIG_COUNT", "0")) - 1, -1, -1):
        if env.get(f"GIT_CONFIG_KEY_{index}") == key:
            return env.get(f"GIT_CONFIG_VALUE_{index}")
    return None


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "url",
    [
        "https://127.0.0.1/org/repo.git",
        "https://169.254.169.254/org/repo.git",
        "https://[::1]/org/repo.git",
        "https://10.0.0.1/org/repo.git",
    ],
)
async def test_clone_repo_rejects_restricted_destinations_before_subprocess(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loopback, link-local and private destinations never spawn git clone.

    Args:
        url: Restricted destination URL.
        tmp_path: Destination parent directory.
        monkeypatch: Clear deployment private CIDR allowlist.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "")
    with (
        patch("apme_gateway.scan.driver.subprocess.run") as run,
        pytest.raises(ValueError, match="restricted"),
    ):
        await clone_repo(
            url,
            "main",
            str(tmp_path / "repo"),
            scm_token="ghp_secret",
            scm_provider="github",
        )
    run.assert_not_called()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "url",
    [
        "https://127.0.0.1/org/repo.git",
        "https://169.254.169.254/org/repo.git",
        "https://[::1]/org/repo.git",
        "https://10.0.0.1/org/repo.git",
    ],
)
async def test_fetch_remote_head_rejects_restricted_destinations_before_subprocess(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loopback, link-local and private destinations never spawn ls-remote.

    Args:
        url: Restricted destination URL.
        monkeypatch: Clear deployment private CIDR allowlist.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "")
    with patch("apme_gateway.scan.driver.subprocess.run") as run:
        assert (
            await fetch_remote_head(
                url,
                "main",
                scm_token="ghp_secret",
                scm_provider="github",
            )
            is None
        )
    run.assert_not_called()


async def test_dns_answer_to_loopback_is_rejected_before_subprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hostname resolving to loopback is rejected before Git starts.

    Args:
        tmp_path: Destination parent directory.
        monkeypatch: Clear deployment private CIDR allowlist and override DNS.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "")
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, 0, 0, "", ("127.0.0.1", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    with (
        patch("apme_gateway.scan.driver.subprocess.run") as run,
        pytest.raises(ValueError, match="restricted"),
    ):
        await clone_repo(
            "https://rebind.example/repo.git",
            "main",
            str(tmp_path / "repo"),
            scm_token="ghp_secret",
            scm_provider="github",
        )
    run.assert_not_called()
    with patch("apme_gateway.scan.driver.subprocess.run") as run:
        assert await fetch_remote_head("https://rebind.example/repo.git", "main") is None
    run.assert_not_called()
    assert lookup.await_count == 2


async def test_private_cidr_allowlist_permits_clone_and_pins_dns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Configured private CIDRs allow self-hosted SCM with DNS pinning.

    Args:
        tmp_path: Destination parent directory.
        monkeypatch: Deployment allowlist and executor/DNS overrides.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "10.20.30.40/32")
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, 0, 0, "", ("10.20.30.40", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    monkeypatch.setattr(loop, "run_in_executor", AsyncMock(side_effect=lambda _executor, func: func()))
    result = MagicMock(returncode=0, stderr="", stdout="")
    with patch("apme_gateway.scan.driver.subprocess.run", return_value=result) as run:
        await clone_repo(
            "https://git.example/repo.git",
            "main",
            str(tmp_path / "repo"),
            scm_token="ghp_secret",
            scm_provider="github",
        )
    run.assert_called_once()
    argv = run.call_args.args[0]
    assert argv[-2] == "https://git.example:443/repo.git"
    env = run.call_args.kwargs["env"]
    assert _git_config_value(env, "http.curloptResolve") == "git.example:443:10.20.30.40"
    assert _git_config_value(env, "http.followRedirects") == "false"
    assert _git_config_value(env, "http.proxy") == ""
    assert _git_config_value(env, "protocol.https.allow") == "always"
    lookup.assert_awaited_once_with("git.example", 443, type=socket.SOCK_STREAM)


async def test_private_cidr_allowlist_pins_ls_remote(monkeypatch: pytest.MonkeyPatch) -> None:
    """Allowed self-hosted destinations pin ls-remote to the approved address.

    Args:
        monkeypatch: Deployment allowlist and executor/DNS overrides.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "10.20.30.40/32")
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, 0, 0, "", ("10.20.30.40", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    monkeypatch.setattr(loop, "run_in_executor", AsyncMock(side_effect=lambda _executor, func: func()))
    sha = "c" * 40
    result = MagicMock(returncode=0, stdout=f"{sha}\trefs/heads/main\n")
    with patch("apme_gateway.scan.driver.subprocess.run", return_value=result) as run:
        resolved = await fetch_remote_head(
            "https://git.example/repo.git",
            "main",
            scm_token="ghp_secret",
            scm_provider="github",
        )
    assert resolved == sha
    run.assert_called_once()
    argv = run.call_args.args[0]
    assert argv[3] == "https://git.example:443/repo.git"
    env = run.call_args.kwargs["env"]
    assert _git_config_value(env, "http.curloptResolve") == "git.example:443:10.20.30.40"
    assert _git_config_value(env, "http.followRedirects") == "false"
    assert _git_config_value(env, "http.proxy") == ""
    lookup.assert_awaited_once_with("git.example", 443, type=socket.SOCK_STREAM)


async def test_rejected_destination_does_not_add_negative_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """A policy rejection returns None without caching or contacting the host.

    Args:
        monkeypatch: Clear deployment private CIDR allowlist.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "")
    with patch("apme_gateway.scan.driver.subprocess.run") as run:
        assert await fetch_remote_head("https://127.0.0.1/repo.git", "main") is None
        assert await fetch_remote_head("https://127.0.0.1/repo.git", "main") is None
    assert run.call_count == 0
    assert _REMOTE_HEAD_CACHE == {}
    assert _REMOTE_HEAD_NEG_CACHE == {}


def test_apply_git_destination_policy_omits_literal_resolve() -> None:
    """Literal destinations have no DNS resolve override but still block redirects."""
    env: dict[str, str] = {}
    merged = driver._apply_git_destination_policy(env, "")
    assert _git_config_value(merged, "http.curloptResolve") is None
    assert _git_config_value(merged, "http.followRedirects") == "false"
    assert _git_config_value(merged, "http.proxy") == ""


def test_apply_git_destination_policy_scrubs_inherited_git_env() -> None:
    """Ambient Git config, proxies and helpers cannot rewrite the validated URL."""
    base = {
        "PATH": "/usr/bin",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://127.0.0.1/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://git.example/",
        "GIT_SSL_NO_VERIFY": "true",
        "GIT_SSL_CAINFO": "/etc/ssl/certs/custom-ca.pem",
        "HTTPS_PROXY": "https://untrusted.proxy",
        "SSH_ASKPASS": "/untrusted/helper",
    }
    merged = driver._apply_git_destination_policy(base, "git.example:443:10.20.30.40")
    assert merged["GIT_CONFIG_NOSYSTEM"] == "1"
    assert merged["GIT_CONFIG_GLOBAL"] == "/dev/null"
    assert merged["GIT_ASKPASS"] == "/bin/false"
    assert merged["GIT_SSL_CAINFO"] == "/etc/ssl/certs/custom-ca.pem"
    assert "GIT_SSL_NO_VERIFY" not in merged
    assert "HTTPS_PROXY" not in merged
    assert "SSH_ASKPASS" not in merged
    assert _git_config_value(merged, "url.https://127.0.0.1/.insteadOf") is None
    assert _git_config_value(merged, "http.curloptResolve") == "git.example:443:10.20.30.40"


async def test_clone_repo_fails_closed_without_curlopt_resolve_support(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _stub_curlopt_resolve_probe: AsyncMock,
) -> None:
    """Unsupported Git never launches a clone without destination pinning.

    Args:
        tmp_path: Destination parent directory.
        monkeypatch: Deployment allowlist and DNS overrides.
        _stub_curlopt_resolve_probe: Capability probe stub set to fail.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "10.20.30.40/32")
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, 0, 0, "", ("10.20.30.40", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    _stub_curlopt_resolve_probe.side_effect = RuntimeError(
        "Git must support http.curloptResolve for destination enforcement"
    )
    with (
        patch("apme_gateway.scan.driver.subprocess.run") as run,
        pytest.raises(RuntimeError, match="must support http.curloptResolve"),
    ):
        await clone_repo("https://git.example/repo.git", "main", str(tmp_path / "repo"))
    run.assert_not_called()


async def test_fetch_remote_head_fails_closed_without_curlopt_resolve_support(
    monkeypatch: pytest.MonkeyPatch,
    _stub_curlopt_resolve_probe: AsyncMock,
) -> None:
    """Unsupported Git returns no remote head instead of fetching unpinned.

    Args:
        monkeypatch: Deployment allowlist and DNS overrides.
        _stub_curlopt_resolve_probe: Capability probe stub set to fail.
    """
    monkeypatch.setenv("APME_GIT_PRIVATE_CIDRS", "10.20.30.40/32")
    loop = asyncio.get_running_loop()
    lookup = AsyncMock(return_value=[(socket.AF_INET, 0, 0, "", ("10.20.30.40", 443))])
    monkeypatch.setattr(loop, "getaddrinfo", lookup)
    _stub_curlopt_resolve_probe.side_effect = RuntimeError(
        "Git must support http.curloptResolve for destination enforcement"
    )
    with patch("apme_gateway.scan.driver.subprocess.run") as run:
        assert await fetch_remote_head("https://git.example/repo.git", "main") is None
    run.assert_not_called()
