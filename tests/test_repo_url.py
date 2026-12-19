"""Tests for repository URL normalization."""

from __future__ import annotations

import pytest

from apme_gateway.scm.repo_url import normalize_repo_url, repo_origin, validate_repo_url


def test_normalize_repo_url_strips_git_suffix() -> None:
    """Strip a trailing ``.git`` suffix from HTTPS repo URLs."""
    assert normalize_repo_url("https://github.com/acme-scm/amazon.aws.git") == "https://github.com/acme-scm/amazon.aws"


def test_normalize_repo_url_lowercases_host() -> None:
    """Lowercase the URL host while trimming trailing slashes."""
    assert normalize_repo_url("https://GitHub.com/acme-scm/release-222/") == "https://github.com/acme-scm/release-222"


def test_normalize_repo_url_preserves_path_case() -> None:
    """Preserve owner and repository path casing."""
    assert normalize_repo_url("https://github.com/Org/MyRepo") == "https://github.com/Org/MyRepo"


def test_normalize_repo_url_keeps_ipv6_address_and_port_distinct() -> None:
    """Keep literal host brackets so a port cannot be mistaken for part of the address."""
    assert normalize_repo_url("https://[2001:DB8::1]:443/acme/repo.git") == "https://[2001:db8::1]/acme/repo"
    assert normalize_repo_url("https://[2001:db8::1]:8443/acme/repo") == "https://[2001:db8::1]:8443/acme/repo"
    assert normalize_repo_url("https://[2001:db8::1:8443]/acme/repo") == "https://[2001:db8::1:8443]/acme/repo"


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "url",
    [
        "https://github.com/org/repo.git",
        "https://git.internal.example:8443/team/repo",
        "https://user:secret@git.example/org/repo.git",
        "https://10.20.30.40/team/repo.git",
        "https://[fd00:1234::10]/team/repo.git",
        "  https://github.com/org/repo.git  ",
    ],
)
def test_validate_repo_url_accepts_cloud_self_hosted_and_private_urls(url: str) -> None:
    """Valid HTTPS cloud, self-hosted and private-CIDR hosts remain accepted.

    Args:
        url: Candidate repository URL.
    """
    assert validate_repo_url(url) == url.strip()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "url",
    [
        "",
        "   ",
        "http://github.com/org/repo.git",
        "ssh://git@github.com/org/repo.git",
        "file:///tmp/repo.git",
        "git@github.com:org/repo.git",
        "https:///org/repo.git",
        "https://github.com:badport/org/repo.git",
        "https://github.com/org/repo.git#fragment",
        "https://github.com/org/repo with space.git",
        "https://localhost/org/repo.git",
        "https://127.0.0.1/org/repo.git",
        "https://169.254.169.254/org/repo.git",
        "https://[::1]/org/repo.git",
        "https://0.0.0.0/org/repo.git",
    ],
)
def test_validate_repo_url_rejects_blank_invalid_and_local_urls(url: str) -> None:
    """Blank, non-HTTPS and literal local destinations fail validation.

    Args:
        url: Candidate repository URL.
    """
    with pytest.raises(ValueError, match="repo_url"):
        validate_repo_url(url)


def test_repo_origin_normalizes_default_ports_and_scheme() -> None:
    """Credential scoping compares effective origins, not raw URL spellings."""
    assert repo_origin("https://GitHub.com:443/org/repo.git") == repo_origin("https://github.com/org/other")
    assert repo_origin("https://github.com/org/repo.git") != repo_origin("https://gitlab.com/org/repo.git")
    assert repo_origin("https://github.com:8443/org/repo.git") != repo_origin("https://github.com:443/org/repo.git")
