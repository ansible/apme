"""Unit tests for the SCM integration feature (ADR-050)."""

from __future__ import annotations

import asyncio
import ssl
import time
from unittest.mock import patch

import httpx
import pytest

from apme_gateway.db import get_session
from apme_gateway.db.models import PatchedFile, Scan, Session
from apme_gateway.scm.base import detect_provider
from apme_gateway.scm.github import GitHubProvider, _custom_ca_bundle, _http_verify, _parse_owner_repo
from apme_gateway.scm.registry import get_provider


class TestDetectProvider:
    """Tests for detect_provider URL parsing."""

    def test_github_com(self) -> None:
        """Detect github from github.com URL."""
        assert detect_provider("https://github.com/org/repo.git") == "github"

    def test_gitlab_com(self) -> None:
        """Detect gitlab from gitlab.com URL."""
        assert detect_provider("https://gitlab.com/org/repo.git") == "gitlab"

    def test_bitbucket_org(self) -> None:
        """Detect bitbucket from bitbucket.org URL."""
        assert detect_provider("https://bitbucket.org/org/repo.git") == "bitbucket"

    def test_unknown_host(self) -> None:
        """Return None for unrecognised hosts."""
        assert detect_provider("https://selfhosted.example.com/org/repo") is None

    def test_invalid_url(self) -> None:
        """Return None for garbage input."""
        assert detect_provider("not a url") is None


class TestParseOwnerRepo:
    """Tests for GitHub URL parsing."""

    def test_standard_url(self) -> None:
        """Parse owner/repo from standard HTTPS URL."""
        owner, repo = _parse_owner_repo("https://github.com/ansible/apme.git")
        assert owner == "ansible"
        assert repo == "apme"

    def test_url_without_git_suffix(self) -> None:
        """Parse works without .git suffix."""
        owner, repo = _parse_owner_repo("https://github.com/ansible/apme")
        assert owner == "ansible"
        assert repo == "apme"

    def test_invalid_url_raises(self) -> None:
        """Raise ValueError for unparseable URL."""
        with pytest.raises(ValueError, match="Cannot extract"):
            _parse_owner_repo("https://github.com/")


class TestProviderRegistry:
    """Tests for get_provider."""

    def test_github_provider(self) -> None:
        """Return GitHubProvider for 'github'."""
        provider = get_provider("github")
        assert isinstance(provider, GitHubProvider)

    def test_gitlab_provider(self) -> None:
        """Return GitLabProvider for 'gitlab'."""
        from apme_gateway.scm.gitlab import GitLabProvider

        provider = get_provider("gitlab")
        assert isinstance(provider, GitLabProvider)

    def test_bitbucket_cloud_provider(self) -> None:
        """Return Bitbucket Cloud provider for default API URL."""
        from apme_gateway.scm.bitbucket import BitbucketCloudProvider

        provider = get_provider("bitbucket")
        assert isinstance(provider, BitbucketCloudProvider)

    def test_bitbucket_server_provider(self) -> None:
        """Return Bitbucket Server provider for non-cloud API URL."""
        from apme_gateway.scm.bitbucket import BitbucketServerProvider

        provider = get_provider(
            "bitbucket",
            api_base_url="https://bitbucket.example.com/rest/api/1.0",
        )
        assert isinstance(provider, BitbucketServerProvider)

    def test_github_with_custom_url(self) -> None:
        """Return GitHubProvider with custom API URL for GHE."""
        provider = get_provider("github", api_base_url="https://ghe.example.com/api/v3")
        assert isinstance(provider, GitHubProvider)
        assert provider._api == "https://ghe.example.com/api/v3"  # noqa: SLF001

    def test_unsupported_provider_raises(self) -> None:
        """Raise ValueError for unknown provider type."""
        with pytest.raises(ValueError, match="Unsupported SCM provider"):
            get_provider("svn")


class TestGitHubProviderTls:
    """Tests for GitHub provider TLS configuration."""

    def test_custom_ca_bundle_prefers_ssl_cert_file(self) -> None:
        """SCM API calls use the injected CA bundle when configured."""
        with patch.dict(
            "os.environ",
            {
                "SSL_CERT_FILE": "/etc/ssl/certs/custom-ca-bundle.pem",
                "REQUESTS_CA_BUNDLE": "",
                "CURL_CA_BUNDLE": "",
            },
            clear=True,
        ):
            assert _custom_ca_bundle() == "/etc/ssl/certs/custom-ca-bundle.pem"

    def test_http_verify_builds_ssl_context_with_custom_bundle(self) -> None:
        """Custom CA configuration merges platform roots and the extra bundle."""
        fake_paths = ssl.DefaultVerifyPaths(
            cafile="/env/selected/custom.pem",
            capath="",
            openssl_cafile_env="SSL_CERT_FILE",
            openssl_cafile="/platform/ca.pem",
            openssl_capath_env="SSL_CERT_DIR",
            openssl_capath="/platform/capath",
        )
        with (
            patch.dict("os.environ", {"SSL_CERT_FILE": "/etc/ssl/certs/custom-ca-bundle.pem"}, clear=True),
            patch.object(ssl.SSLContext, "load_verify_locations") as mock_verify_locations,
            patch("apme_gateway.scm._http.ssl.get_default_verify_paths", return_value=fake_paths),
        ):
            verify = _http_verify()

        assert isinstance(verify, ssl.SSLContext)
        mock_verify_locations.assert_any_call(cafile="/platform/ca.pem")
        mock_verify_locations.assert_any_call(capath="/platform/capath")
        mock_verify_locations.assert_any_call(cafile="/etc/ssl/certs/custom-ca-bundle.pem")

    def test_client_passes_verify_to_httpx(self) -> None:
        """Provider clients pass the resolved TLS settings to ``httpx``."""
        with (
            patch.dict("os.environ", {"SSL_CERT_FILE": "/etc/ssl/certs/custom-ca-bundle.pem"}, clear=True),
            patch.object(ssl.SSLContext, "load_verify_locations"),
            patch("apme_gateway.scm._http.httpx.AsyncClient") as mock_client,
        ):
            provider = GitHubProvider()
            provider._client(timeout=30)  # noqa: SLF001

        assert isinstance(mock_client.call_args.kwargs["verify"], ssl.SSLContext)
        assert mock_client.call_args.kwargs["timeout"] == 30


class TestGitHubBlobRateLimit:
    """Tests for GitHub blob upload pacing and secondary rate-limit retries."""

    def test_is_secondary_rate_limit_detects_message(self) -> None:
        """Secondary rate-limit responses are recognized from the JSON body."""
        from apme_gateway.scm.github import _is_secondary_rate_limit

        response = httpx.Response(
            403,
            json={"message": "You have exceeded a secondary rate limit. Please wait."},
        )
        assert _is_secondary_rate_limit(response) is True

    async def test_paced_post_json_retries_secondary_rate_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Blob uploads retry after GitHub secondary rate-limit responses.

        Args:
            monkeypatch: Pytest monkeypatch fixture to skip real asyncio sleeps.
        """
        from apme_gateway.scm.github import _BLOB_MIN_INTERVAL_S, _paced_post_json

        sleep_calls: list[float] = []

        async def _track_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", _track_sleep)

        calls = {"count": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] == 1:
                return httpx.Response(
                    403,
                    json={"message": "You have exceeded a secondary rate limit."},
                    headers={"retry-after": "0"},
                )
            return httpx.Response(201, json={"sha": "abc123"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            response, _ = await _paced_post_json(
                client,
                url="https://api.github.com/repos/o/r/git/blobs",
                headers={},
                json={"content": "x", "encoding": "utf-8"},
                last_request_at=None,
            )

        assert response.status_code == 201
        assert calls["count"] == 2
        assert len(sleep_calls) == 1
        assert sleep_calls[0] >= _BLOB_MIN_INTERVAL_S

    async def test_paced_post_json_closes_rate_limited_response_before_retry(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Rate-limited responses are closed before retry sleeps to release connections.

        Args:
            monkeypatch: Pytest monkeypatch fixture to skip real asyncio sleeps.
        """
        from apme_gateway.scm.github import _paced_post_json

        closed: list[httpx.Response] = []
        original_aclose = httpx.Response.aclose

        async def _tracked_aclose(self: httpx.Response) -> None:
            closed.append(self)
            await original_aclose(self)

        monkeypatch.setattr(httpx.Response, "aclose", _tracked_aclose)

        async def _track_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(asyncio, "sleep", _track_sleep)

        calls = {"count": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] == 1:
                return httpx.Response(
                    403,
                    json={"message": "You have exceeded a secondary rate limit."},
                    headers={"retry-after": "0"},
                )
            return httpx.Response(201, json={"sha": "abc123"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            response, _ = await _paced_post_json(
                client,
                url="https://api.github.com/repos/o/r/git/blobs",
                headers={},
                json={"content": "x", "encoding": "utf-8"},
                last_request_at=None,
            )

        assert response.status_code == 201
        assert len(closed) == 1

    async def test_paced_post_json_skips_sleep_on_final_rate_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Exhausted retries fail immediately without a trailing sleep.

        Args:
            monkeypatch: Pytest monkeypatch fixture to skip real asyncio sleeps.
        """
        from apme_gateway.scm.github import _BLOB_MAX_RETRIES, _paced_post_json

        sleep_calls: list[float] = []

        async def _track_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", _track_sleep)

        calls = {"count": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            return httpx.Response(
                403,
                json={"message": "You have exceeded a secondary rate limit."},
                headers={"retry-after": "0"},
            )

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await _paced_post_json(
                    client,
                    url="https://api.github.com/repos/o/r/git/blobs",
                    headers={},
                    json={"content": "x", "encoding": "utf-8"},
                    last_request_at=None,
                )

        assert calls["count"] == _BLOB_MAX_RETRIES
        assert len(sleep_calls) == _BLOB_MAX_RETRIES - 1

    async def test_paced_post_json_caps_retry_after(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Retry-After values above the cap use _MAX_RETRY_AFTER_S for pacing.

        Args:
            monkeypatch: Pytest monkeypatch fixture to skip real asyncio sleeps.
        """
        from apme_gateway.scm.github import _MAX_RETRY_AFTER_S, _paced_post_json

        sleep_calls: list[float] = []

        async def _track_sleep(seconds: float) -> None:
            sleep_calls.append(seconds)

        monkeypatch.setattr(asyncio, "sleep", _track_sleep)

        calls = {"count": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            if calls["count"] == 1:
                return httpx.Response(
                    403,
                    json={"message": "You have exceeded a secondary rate limit."},
                    headers={"retry-after": "180"},
                )
            return httpx.Response(201, json={"sha": "abc123"})

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            response, _ = await _paced_post_json(
                client,
                url="https://api.github.com/repos/o/r/git/blobs",
                headers={},
                json={"content": "x", "encoding": "utf-8"},
                last_request_at=None,
            )

        assert response.status_code == 201
        assert calls["count"] == 2
        assert sleep_calls == [_MAX_RETRY_AFTER_S]

    def test_max_rate_limit_retry_wait_uses_cap(self) -> None:
        """Retry budget assumes the Retry-After cap enforced by _paced_post_json."""
        from apme_gateway.scm.github import (
            _BLOB_MAX_RETRIES,
            _MAX_RETRY_AFTER_S,
            _max_rate_limit_retry_wait_s,
        )

        assert _max_rate_limit_retry_wait_s() == (_BLOB_MAX_RETRIES - 1) * _MAX_RETRY_AFTER_S

    def test_blob_operation_timeout_covers_worst_case_retry_budget(self) -> None:
        """Operation deadline covers the full capped Retry-After retry budget."""
        from apme_gateway.scm.github import (
            _blob_operation_timeout_s,
            _max_rate_limit_retry_wait_s,
        )

        assert _blob_operation_timeout_s(1) >= _max_rate_limit_retry_wait_s()

    def test_blob_operation_timeout_includes_request_time(self) -> None:
        """Operation deadline covers per-request timeouts for blob and non-blob calls."""
        from apme_gateway.scm.github import (
            _BLOB_MAX_RETRIES,
            _BLOB_MIN_INTERVAL_S,
            _PUSH_NON_BLOB_REQUEST_COUNT,
            _PUSH_PER_REQUEST_TIMEOUT_S,
            _blob_operation_timeout_s,
            _max_rate_limit_retry_wait_s,
        )

        file_count = 1
        expected_min = (
            file_count * (_BLOB_MIN_INTERVAL_S * (_BLOB_MAX_RETRIES + 1) + _max_rate_limit_retry_wait_s())
            + file_count * _BLOB_MAX_RETRIES * _PUSH_PER_REQUEST_TIMEOUT_S
            + _PUSH_NON_BLOB_REQUEST_COUNT * _PUSH_PER_REQUEST_TIMEOUT_S
        )
        assert _blob_operation_timeout_s(file_count) >= expected_min

    def test_blob_operation_timeout_scales_for_large_submissions(self) -> None:
        """Very large submissions scale past the base budget to fit pacing and requests."""
        from apme_gateway.scm.github import (
            _BLOB_MIN_INTERVAL_S,
            _PUSH_BASE_OPERATION_TIMEOUT_S,
            _PUSH_NON_BLOB_REQUEST_COUNT,
            _PUSH_PER_REQUEST_TIMEOUT_S,
            _blob_operation_timeout_s,
        )

        file_count = 217
        floor = file_count * (_BLOB_MIN_INTERVAL_S + _PUSH_PER_REQUEST_TIMEOUT_S) + (
            _PUSH_NON_BLOB_REQUEST_COUNT * _PUSH_PER_REQUEST_TIMEOUT_S
        )
        assert floor > _PUSH_BASE_OPERATION_TIMEOUT_S
        assert _blob_operation_timeout_s(file_count) == floor

    async def test_paced_post_json_respects_operation_deadline(self) -> None:
        """Rate-limit retries stop when the push operation budget is exhausted."""
        from apme_gateway.scm.github import _paced_post_json

        calls = {"count": 0}

        async def handler(request: httpx.Request) -> httpx.Response:
            calls["count"] += 1
            return httpx.Response(
                403,
                json={"message": "You have exceeded a secondary rate limit."},
                headers={"retry-after": "60"},
            )

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(TimeoutError, match="operation deadline"):
                await _paced_post_json(
                    client,
                    url="https://api.github.com/repos/o/r/git/blobs",
                    headers={},
                    json={"content": "x", "encoding": "utf-8"},
                    last_request_at=None,
                    operation_deadline=time.monotonic() + 5.0,
                )

        assert calls["count"] == 1


@pytest.mark.usefixtures("gateway_db")
class TestPatchedFileModel:
    """Tests for the PatchedFile DB model."""

    async def test_store_and_retrieve(self) -> None:
        """PatchedFile rows are persisted and retrievable."""
        from apme.v1.engine_pb2 import FilePatch
        from apme_gateway.db.queries import get_patched_files
        from apme_gateway.grpc_reporting.servicer import _add_patches

        async with get_session() as db:
            db.add(Session(session_id="s1", project_path="/p", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="sc1",
                    session_id="s1",
                    project_path="/p",
                    created_at="2026-01-01T00:00:00Z",
                )
            )
            await db.commit()

        async with get_session() as db:
            _add_patches(
                db,
                "sc1",
                [FilePatch(path="a.yml", patched=b"content-a"), FilePatch(path="b.yml", patched=b"content-b")],
            )
            await db.commit()

        async with get_session() as db:
            files = await get_patched_files(db, "sc1")
        assert len(files) == 2
        assert files[0].path == "a.yml"
        assert files[0].content == b"content-a"
        assert files[1].path == "b.yml"

    async def test_cascade_delete(self) -> None:
        """PatchedFile rows are deleted when scan is deleted."""
        from apme_gateway.db.queries import delete_scan, get_patched_files

        async with get_session() as db:
            db.add(Session(session_id="s1", project_path="/p", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="sc1",
                    session_id="s1",
                    project_path="/p",
                    created_at="2026-01-01T00:00:00Z",
                )
            )
            db.add(PatchedFile(scan_id="sc1", path="a.yml", content=b"data"))
            await db.commit()

        async with get_session() as db:
            await delete_scan(db, "sc1")

        async with get_session() as db:
            files = await get_patched_files(db, "sc1")
        assert files == []


@pytest.mark.usefixtures("gateway_db")
class TestScanPrUrl:
    """Tests for the pr_url field on Scan."""

    async def test_record_scm_publish(self) -> None:
        """Branch, commit SHA, and PR URL are recorded on a scan row."""
        from apme_gateway.db.queries import get_scan, record_scan_scm_publish

        async with get_session() as db:
            db.add(Session(session_id="s1", project_path="/p", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="sc1",
                    session_id="s1",
                    project_path="/p",
                    created_at="2026-01-01T00:00:00Z",
                )
            )
            await db.commit()

        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "sc1",
                branch_name="apme/remediate-sc1",
                commit_sha="abc123def",
                pr_url="https://github.com/org/repo/pull/42",
            )
        assert record.found is True
        assert record.pr_url == "https://github.com/org/repo/pull/42"

        async with get_session() as db:
            scan = await get_scan(db, "sc1")
        assert scan is not None
        assert scan.branch_name == "apme/remediate-sc1"
        assert scan.commit_sha == "abc123def"
        assert scan.pr_url == "https://github.com/org/repo/pull/42"

    async def test_record_scm_publish_branch_only(self) -> None:
        """Branch-only publish stamps branch and SHA without a PR URL."""
        from apme_gateway.db.queries import get_scan, record_scan_scm_publish

        async with get_session() as db:
            db.add(Session(session_id="s1", project_path="/p", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="sc1",
                    session_id="s1",
                    project_path="/p",
                    created_at="2026-01-01T00:00:00Z",
                )
            )
            await db.commit()

        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "sc1",
                branch_name="apme/remediate-sc1",
                commit_sha="deadbeef",
            )
        assert record.found is True
        assert record.pr_url is None

        async with get_session() as db:
            scan = await get_scan(db, "sc1")
        assert scan is not None
        assert scan.branch_name == "apme/remediate-sc1"
        assert scan.commit_sha == "deadbeef"
        assert scan.pr_url is None

    async def test_record_scm_publish_does_not_overwrite_pr_url(self) -> None:
        """A later publish updates branch/SHA but does not replace an existing PR URL."""
        from apme_gateway.db.queries import get_scan, record_scan_scm_publish

        async with get_session() as db:
            db.add(Session(session_id="s1", project_path="/p", first_seen="t0", last_seen="t1"))
            db.add(
                Scan(
                    scan_id="sc1",
                    session_id="s1",
                    project_path="/p",
                    created_at="2026-01-01T00:00:00Z",
                    pr_url="https://github.com/org/repo/pull/1",
                )
            )
            await db.commit()

        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "sc1",
                branch_name="apme/remediate-sc1",
                commit_sha="newsha",
                pr_url="https://github.com/org/repo/pull/2",
            )
        assert record.found is True
        assert record.pr_url == "https://github.com/org/repo/pull/1"

        async with get_session() as db:
            scan = await get_scan(db, "sc1")
        assert scan is not None
        assert scan.branch_name == "apme/remediate-sc1"
        assert scan.commit_sha == "newsha"
        assert scan.pr_url == "https://github.com/org/repo/pull/1"

    async def test_record_scm_publish_not_found(self) -> None:
        """record_scan_scm_publish reports not found for a missing scan."""
        from apme_gateway.db.queries import record_scan_scm_publish

        async with get_session() as db:
            record = await record_scan_scm_publish(
                db,
                "nonexistent",
                branch_name="apme/remediate-x",
                commit_sha="abc",
            )
        assert record.found is False
        assert record.pr_url is None


@pytest.mark.usefixtures("gateway_db")
class TestProjectScmFields:
    """Tests for SCM-related project fields (ADR-050)."""

    async def test_create_project_with_scm_fields(self) -> None:
        """Project stores scm_token and scm_provider."""
        from apme_gateway.db.queries import create_project, get_project

        async with get_session() as db:
            await create_project(
                db,
                project_id="p1",
                name="test",
                repo_url="https://github.com/o/r",
                scm_token="ghp_secret",
                scm_provider="github",
            )

        async with get_session() as db:
            proj = await get_project(db, "p1")
        assert proj is not None
        assert proj.scm_token == "ghp_secret"
        assert proj.scm_provider == "github"
