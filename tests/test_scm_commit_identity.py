"""Unit tests for ADR-056 APME commit identity on SCM pushes.

Every commit APME pushes carries ``Author: APME <apme@redhat.com>`` so
``git blame``/``git log --author`` attributes remediation work to APME rather
than to the token owner. Providers whose APIs expose no author override
(Bitbucket Server/DC browse API) are asserted to remain token-owner authored
rather than silently diverging from their documented behavior.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

from apme_gateway.scm.base import APME_AUTHOR_EMAIL, APME_AUTHOR_NAME, APME_AUTHOR_RAW
from apme_gateway.scm.bitbucket import BitbucketCloudProvider, BitbucketServerProvider
from apme_gateway.scm.github import GitHubProvider
from apme_gateway.scm.gitlab import GitLabProvider


def _httpx_like_response(json_data: dict[str, object] | None = None, status: int = 200) -> MagicMock:
    """Build a mock httpx response carrying *json_data*.

    Args:
        json_data: Payload for ``.json()``; ``None`` signals an empty body.
        status: HTTP status code to report.

    Returns:
        MagicMock shaped like an httpx Response.
    """
    resp = MagicMock()
    resp.status_code = status
    resp.json = MagicMock(return_value=json_data or {})
    resp.raise_for_status = MagicMock()
    return resp


async def test_github_commit_carries_apme_author_and_committer() -> None:
    """GitHub git/commits payload sets author and committer to APME."""
    provider = GitHubProvider()
    commit_payloads: list[dict[str, object]] = []

    async def _fake_get(*args: object, **kwargs: object) -> MagicMock:
        url = str(args[0]) if args else str(kwargs.get("url", ""))
        if "/git/commits/" in url:
            return _httpx_like_response({"tree": {"sha": "basetree"}})
        return _httpx_like_response({"object": {"sha": "a" * 40}})

    async def _fake_request(*args: object, **kwargs: object) -> MagicMock:
        url = str(args[1]) if len(args) > 1 else str(kwargs.get("url", ""))
        body = kwargs.get("json")
        if url.endswith("/git/blobs"):
            return _httpx_like_response({"sha": "blobsha"})
        if url.endswith("/git/trees"):
            return _httpx_like_response({"sha": "treesha"})
        if url.endswith("/git/commits"):
            assert isinstance(body, dict)
            commit_payloads.append(dict(body))
            return _httpx_like_response({"sha": "commitsha"})
        return _httpx_like_response({})

    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(side_effect=_fake_get)
    client.request = AsyncMock(side_effect=_fake_request)

    with (
        patch("apme_gateway.scm.github._BLOB_MIN_INTERVAL_S", 0.0),
        patch.object(GitHubProvider, "_client", return_value=client),
    ):
        await provider.push_files(
            "https://github.com/o/r.git",
            "apme/fix",
            {"hello.txt": b"hello"},
            "msg",
            "tok",
            parent_commit_sha="a" * 40,
        )

    assert len(commit_payloads) == 1
    assert commit_payloads[0]["author"] == {"name": APME_AUTHOR_NAME, "email": APME_AUTHOR_EMAIL}
    assert commit_payloads[0]["committer"] == {"name": APME_AUTHOR_NAME, "email": APME_AUTHOR_EMAIL}


async def test_gitlab_commit_carries_apme_author() -> None:
    """GitLab repository/commits payload sets author_name/author_email to APME."""
    provider = GitLabProvider()
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=_httpx_like_response({"id": "newsha"}))

    with patch.object(GitLabProvider, "_client", return_value=client):
        await provider.push_files(
            "https://gitlab.com/g/r.git",
            "apme/fix",
            {"hello.txt": b"hello"},
            "msg",
            "tok",
        )

    payload = client.post.call_args.kwargs["json"]
    assert payload["author_name"] == APME_AUTHOR_NAME
    assert payload["author_email"] == APME_AUTHOR_EMAIL


async def test_bitbucket_cloud_push_carries_apme_author_part() -> None:
    """Bitbucket Cloud /src multipart form includes an author part for APME."""
    provider = BitbucketCloudProvider()
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.post = AsyncMock(return_value=_httpx_like_response({}, status=201))

    with (
        patch.object(BitbucketCloudProvider, "_client", return_value=client),
        patch.object(
            BitbucketCloudProvider,
            "branch_head_sha",
            new=AsyncMock(return_value="newsha123"),
        ),
    ):
        await provider.push_files(
            "https://bitbucket.org/ws/repo.git",
            "apme/fix",
            {"roles/a.yml": b"x: 1\n"},
            "commit msg",
            "token",
            parent_commit_sha="parentsha",
        )

    files_arg = client.post.call_args.kwargs["files"]
    by_name = {name: value for name, value in files_arg}
    assert by_name["author"] == (None, APME_AUTHOR_RAW)


async def test_bitbucket_server_push_has_no_author_override() -> None:
    """Bitbucket Server browse API exposes no author field — token owner authors.

    This test documents the known provider limitation from ADR-056 rather than
    pretending an override exists.
    """
    provider = BitbucketServerProvider("https://bb.example.com")
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    client.get = AsyncMock(return_value=_httpx_like_response({}, status=200))
    client.put = AsyncMock(return_value=_httpx_like_response({}, status=200))

    with (
        patch.object(BitbucketServerProvider, "_client", return_value=client),
        patch.object(
            BitbucketServerProvider,
            "branch_head_sha",
            new=AsyncMock(return_value="tipsha"),
        ),
    ):
        await provider.push_files(
            "https://bb.example.com/scm/PROJ/my-repo.git",
            "apme/fix",
            {"roles/a.yml": b"x: 1\n"},
            "commit msg",
            "token",
            parent_commit_sha="parentsha",
        )

    for _call in client.put.call_args_list:
        parts = {name: value for name, value in (_call.kwargs.get("files") or [])}
        assert "author" not in parts
