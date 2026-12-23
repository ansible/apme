"""Tests for Galaxy Proxy admin-token auth and gateway forwarding parity.

Covers fail-closed admin auth by default (finding #1: unset token rejects
unless the single-host opt-out is set), ``/convert-tarballs`` being
operator-only (rollout order gateway-first then proxy), unsafe Galaxy
server URL rejection on the push path, and header/env literal parity
across the proxy and gateway services.

Deterministic: ``TestClient`` with monkeypatched env, stubbed httpx/DB —
no network.
"""

from __future__ import annotations

import hmac
import logging
import tempfile
from collections.abc import Sequence
from pathlib import Path
from types import TracebackType

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from httpx import Response
from starlette.requests import Request

from galaxy_proxy.proxy import server as proxy_server
from galaxy_proxy.proxy.server import create_app

_TEST_TOKEN = "s3cret-proxy-token"

_ADMIN_ENDPOINTS: list[str] = ["/admin/galaxy-config", "/convert-tarballs"]

REPO_ROOT = Path(__file__).resolve().parents[1]


def _post_admin(
    client: TestClient,
    endpoint: str,
    tarball_dir: Path,
    headers: dict[str, str] | None,
) -> Response:
    """Post to a proxy admin endpoint with the body each endpoint expects.

    Args:
        client: Test client bound to the proxy app.
        endpoint: Admin path under test.
        tarball_dir: Directory advertised to ``/convert-tarballs``.
        headers: Optional request headers (the auth token under test).

    Returns:
        The HTTP response.
    """
    if endpoint == "/admin/galaxy-config":
        return client.post(endpoint, json={"servers": []}, headers=headers)
    return client.post(endpoint, params={"tarball_dir": str(tarball_dir)}, headers=headers)


def _files_containing(root: Path, needle: str) -> list[str]:
    """List repo-relative ``*.py`` files under root containing a substring.

    Args:
        root: Directory to search recursively.
        needle: Literal substring to look for.

    Returns:
        Sorted list of repo-relative path strings.
    """
    return sorted(
        str(path.relative_to(REPO_ROOT)) for path in root.rglob("*.py") if needle in path.read_text(encoding="utf-8")
    )


def _install_push_stubs(
    monkeypatch: pytest.MonkeyPatch,
    *,
    servers: Sequence[object] | None = None,
) -> dict[str, object]:
    """Stub the gateway DB layer and httpx client for ``push_galaxy_config``.

    Stubs at the narrowest seam that still proves the header reaches the
    wire: the ``httpx.AsyncClient`` used for the POST, plus the DB helpers
    the push reads servers from.

    Args:
        monkeypatch: Pytest fixture for patching.
        servers: Optional server rows returned by the stubbed DB query.

    Returns:
        Capture dict populated with the outgoing POST url and kwargs.
    """
    import httpx

    import apme_gateway.db as gateway_db
    from apme_gateway.db import queries as gateway_queries

    posted: dict[str, object] = {}

    class _FakeResponse:
        def raise_for_status(self) -> None:
            return None

    class _FakeAsyncClient:
        def __init__(self, *args: object, **kwargs: object) -> None:
            return None

        async def __aenter__(self) -> _FakeAsyncClient:
            return self

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> bool:
            return False

        async def post(self, url: str, **kwargs: object) -> _FakeResponse:
            posted["url"] = url
            posted["kwargs"] = kwargs
            return _FakeResponse()

    class _FakeServer:
        def __init__(self) -> None:
            self.name = "hub"
            self.url = "https://hub.example.com"
            self.token = "secret"
            self.auth_url = ""
            self.validate_certs = None

    class _FakeSession:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(
            self,
            exc_type: type[BaseException] | None,
            exc: BaseException | None,
            tb: TracebackType | None,
        ) -> None:
            return None

    async def _fake_list_servers(db: object, **kwargs: object) -> list[object]:
        return [_FakeServer()] if servers is None else list(servers)

    def _fake_get_session() -> _FakeSession:
        return _FakeSession()

    monkeypatch.setattr(gateway_db, "get_session", _fake_get_session)
    monkeypatch.setattr(gateway_queries, "list_galaxy_servers", _fake_list_servers)
    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    return posted


class TestUnsetTokenFailClosed:
    """Without a configured token the admin surface rejects (finding #1)."""

    @pytest.mark.parametrize("endpoint", _ADMIN_ENDPOINTS)  # type: ignore[untyped-decorator]
    def test_admin_forbidden_without_token(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str
    ) -> None:
        """Unset token rejects both admin endpoints with 403 by default.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            endpoint: Admin path under test.
        """
        monkeypatch.delenv(proxy_server._ADMIN_TOKEN_ENV, raising=False)
        monkeypatch.delenv(proxy_server._ALLOW_UNAUTH_ADMIN_ENV, raising=False)
        tarball_dir = tmp_path / "tarballs"
        tarball_dir.mkdir()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = _post_admin(client, endpoint, tarball_dir, None)
        assert resp.status_code == 403

    @pytest.mark.parametrize("endpoint", _ADMIN_ENDPOINTS)  # type: ignore[untyped-decorator]
    def test_opt_out_opens_admin_for_local_daemon(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str
    ) -> None:
        """Explicit ``APME_PROXY_ALLOW_UNAUTH_ADMIN=1`` restores open admin.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            endpoint: Admin path under test.
        """
        monkeypatch.delenv(proxy_server._ADMIN_TOKEN_ENV, raising=False)
        monkeypatch.setenv(proxy_server._ALLOW_UNAUTH_ADMIN_ENV, "1")
        tarball_dir = tmp_path / "tarballs"
        tarball_dir.mkdir()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = _post_admin(client, endpoint, tarball_dir, None)
        assert resp.status_code == 200

    @pytest.mark.parametrize("opt_out", ["0", "false", "no", "off", ""])  # type: ignore[untyped-decorator]
    def test_falsy_opt_out_stays_closed(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, opt_out: str) -> None:
        """Falsy opt-out values do not open the admin surface.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            opt_out: Falsy opt-out value under test.
        """
        monkeypatch.delenv(proxy_server._ADMIN_TOKEN_ENV, raising=False)
        monkeypatch.setenv(proxy_server._ALLOW_UNAUTH_ADMIN_ENV, opt_out)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = client.post("/admin/galaxy-config", json={"servers": []})
        assert resp.status_code == 403

    def test_blank_token_counts_as_unset(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A whitespace-only token is stripped to empty, so requests are rejected.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, "   ")
        monkeypatch.delenv(proxy_server._ALLOW_UNAUTH_ADMIN_ENV, raising=False)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = client.post("/admin/galaxy-config", json={"servers": []})
        assert resp.status_code == 403

    def test_invalid_token_does_not_log_unset_warning(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A non-ASCII token rejects requests without logging the unset-token warning.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            caplog: Pytest log capture fixture.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, "tokén")
        monkeypatch.delenv(proxy_server._ALLOW_UNAUTH_ADMIN_ENV, raising=False)
        caplog.set_level("WARNING")
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = client.post("/admin/galaxy-config", json={"servers": []})
        assert resp.status_code == 403
        assert not any("is not configured" in record.getMessage() for record in caplog.records)


class TestGalaxyServerUrlValidation:
    """Pushed Galaxy server URLs must be safe token recipients (finding #1)."""

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("http://hub.example.com/api/", id="http-scheme"),
            pytest.param("ftp://hub.example.com/", id="non-http-scheme"),
            pytest.param("https://user:secret@hub.example.com/api/", id="embedded-userinfo"),
            pytest.param("https://127.0.0.1/api/", id="ipv4-loopback"),
            pytest.param("https://[::1]/api/", id="ipv6-loopback"),
            pytest.param("https://169.254.169.254/latest/", id="cloud-metadata"),
            pytest.param("https://169.254.10.20/api/", id="link-local"),
            pytest.param("https://0.0.0.0/api/", id="unspecified"),
            pytest.param("not-a-url", id="no-host"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_unsafe_server_url_rejected(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str) -> None:
        """Unsafe push URLs are rejected with 422 before reaching app state.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            url: Unsafe Galaxy server URL under test.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={"servers": [{"name": "hub", "url": url}]},
                headers=headers,
            )
        assert resp.status_code == 422
        assert client.app.state.galaxy_servers is None

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("https://galaxy.ansible.com/api/", id="public-https"),
            pytest.param("https://hub.example.com:8443/api/", id="public-https-port"),
            pytest.param("https://hub.corp.example:8443/api/", id="private-hostname"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_safe_server_url_accepted(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str) -> None:
        """Public and private hostnames over https are accepted and stored.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            url: Safe Galaxy server URL under test.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={"servers": [{"name": "hub", "url": url}]},
                headers=headers,
            )
        assert resp.status_code == 200
        assert client.app.state.galaxy_servers[0].url == url


class TestGalaxyServerUrlRejectionMessages:
    """Rejection diagnostics omit the raw URL and its credentials."""

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param('https://user:pa"ss@galaxy.example.com/api/', id="double-quote"),
            pytest.param("https://user:pa ss@galaxy.example.com/api/", id="space"),
            pytest.param("https://user:pa'ss@galaxy.example.com/api/", id="apostrophe"),
            pytest.param("https://user:p@ss@galaxy.example.com/api/", id="embedded-at"),
            pytest.param("https://user:hunter2@galaxy.example.com/api/", id="password"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_userinfo_rejection_omits_raw_url(self, url: str) -> None:
        """Userinfo rejection names the rule without echoing the URL.

        Args:
            url: Credential-bearing Galaxy server URL under test.
        """
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._validate_galaxy_server_url(url)
        assert excinfo.value.status_code == 422
        message = str(excinfo.value.detail)
        assert message == "Galaxy server url must not embed userinfo credentials."
        assert url not in message
        assert url.split("://", 1)[1] not in message
        assert "hunter2" not in message

    def test_scheme_rejection_omits_raw_url(self) -> None:
        """Non-HTTPS rejection omits credentials and the rejected URL."""
        url = "http://user:hunter2@galaxy.example.com/api/"
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._validate_galaxy_server_url(url)
        assert excinfo.value.status_code == 422
        message = str(excinfo.value.detail)
        assert message == "Galaxy server url must use https with a host."
        assert url not in message
        assert "hunter2" not in message

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("not-a-url", id="no-scheme-or-host"),
            pytest.param("https:///api/", id="no-host"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_host_rejection_omits_raw_url(self, url: str) -> None:
        """Missing-host rejection uses the fixed https-with-host message.

        Args:
            url: Hostless Galaxy server URL under test.
        """
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._validate_galaxy_server_url(url)
        assert excinfo.value.status_code == 422
        message = str(excinfo.value.detail)
        assert message == "Galaxy server url must use https with a host."
        assert url not in message

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param("https://localhost/api/", id="localhost"),
            pytest.param("https://127.0.0.1/api/", id="ipv4-loopback"),
            pytest.param("https://169.254.1.1/api/", id="link-local"),
            pytest.param("https://2130706433/api/", id="encoded-loopback"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_local_address_rejection_omits_raw_url(self, url: str) -> None:
        """Local-address rejection names the rule without echoing the URL.

        Args:
            url: Local/link-local Galaxy server URL under test.
        """
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._validate_galaxy_server_url(url)
        assert excinfo.value.status_code == 422
        message = str(excinfo.value.detail)
        assert message == "Galaxy server url must not target a local/link-local address."
        assert url not in message

    @pytest.mark.parametrize(
        "url",
        [
            pytest.param(
                "https://user:pa ss@galaxy.example.com\uff1a443/api/",
                id="space-and-fullwidth-colon",
            ),
            pytest.param(
                "https://user:hunter2@galaxy.example.com\uff1a443/api/",
                id="password-and-fullwidth-colon",
            ),
        ],
    )  # type: ignore[untyped-decorator]
    def test_parser_error_rejection_omits_raw_url(self, url: str) -> None:
        """Unparseable-URL rejection hides parser-echoed netloc credentials.

        Args:
            url: URL whose netloc makes ``urlsplit`` raise ``ValueError``.
        """
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._validate_galaxy_server_url(url)
        assert excinfo.value.status_code == 422
        message = str(excinfo.value.detail)
        assert message == "Galaxy server url could not be parsed as a URL."
        assert url not in message
        assert "user:" not in message
        assert "hunter2" not in message
        assert "galaxy.example.com" not in message

    def test_admin_push_rejection_omits_raw_url(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The HTTP 422 detail returned to the Gateway omits credentials.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        url = "https://user:hunter2@hub.example.com/api/"
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={"servers": [{"name": "hub", "url": url}]},
                headers=headers,
            )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Galaxy server url must not embed userinfo credentials."
        assert url not in resp.text
        assert "hunter2" not in resp.text


class TestGalaxyServerAuthUrlValidation:
    """Pushed Galaxy auth URLs use the same safety gate as server URLs."""

    @pytest.mark.parametrize(
        "auth_url",
        [
            pytest.param("http://sso.example.com/auth", id="http-scheme"),
            pytest.param("ftp://sso.example.com/auth", id="non-http-scheme"),
            pytest.param("https://user:secret@sso.example.com/auth", id="embedded-userinfo"),
            pytest.param("https://localhost/auth", id="localhost"),
            pytest.param("https://127.0.0.1:9999/auth", id="ipv4-loopback"),
            pytest.param("https://[::1]/auth", id="ipv6-loopback"),
            pytest.param("https://169.254.169.254/latest/meta-data", id="cloud-metadata"),
            pytest.param("https://169.254.10.20/auth", id="link-local"),
            pytest.param("https://0.0.0.0/auth", id="unspecified"),
            pytest.param("not-a-url", id="no-host"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_unsafe_auth_url_rejected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        auth_url: str,
    ) -> None:
        """Unsafe auth_url pushes return 422 before reaching app state.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            auth_url: Unsafe Galaxy auth URL under test.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={
                    "servers": [
                        {
                            "name": "hub",
                            "url": "https://hub.example.com/api/",
                            "auth_url": auth_url,
                        },
                    ],
                },
                headers=headers,
            )
        assert resp.status_code == 422
        assert client.app.state.galaxy_servers is None

    def test_safe_auth_url_accepted(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """A valid HTTPS auth_url is accepted and stored.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        auth_url = "https://sso.example.com/auth"
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={
                    "servers": [
                        {
                            "name": "hub",
                            "url": "https://hub.example.com/api/",
                            "auth_url": auth_url,
                        },
                    ],
                },
                headers=headers,
            )
        assert resp.status_code == 200
        assert client.app.state.galaxy_servers[0].auth_url == auth_url

    @pytest.mark.parametrize("auth_url", ["", "   "])  # type: ignore[untyped-decorator]
    def test_empty_auth_url_accepted(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        auth_url: str,
    ) -> None:
        """Empty or blank optional auth_url values remain accepted.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            auth_url: Empty or whitespace-only auth URL under test.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={
                    "servers": [
                        {
                            "name": "hub",
                            "url": "https://hub.example.com/api/",
                            "auth_url": auth_url,
                        },
                    ],
                },
                headers=headers,
            )
        assert resp.status_code == 200

    def test_auth_url_rejection_omits_raw_url(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The HTTP 422 detail for a bad auth_url omits credentials.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        auth_url = "https://user:hunter2@sso.example.com/auth"
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={
                    "servers": [
                        {
                            "name": "hub",
                            "url": "https://hub.example.com/api/",
                            "auth_url": auth_url,
                        },
                    ],
                },
                headers=headers,
            )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Galaxy server auth_url must not embed userinfo credentials."
        assert auth_url not in resp.text
        assert "hunter2" not in resp.text

    def test_auth_url_scheme_rejection_names_field(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """The 422 detail names ``auth_url`` for scheme rejections too.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={
                    "servers": [
                        {
                            "name": "hub",
                            "url": "https://hub.example.com/api/",
                            "auth_url": "http://sso.example.com/auth",
                        },
                    ],
                },
                headers=headers,
            )
        assert resp.status_code == 422
        assert resp.json()["detail"] == "Galaxy server auth_url must use https with a host."


class TestLegacyGalaxyAuthUrlReconciliation:
    """Gateway sync drops unsafe legacy auth_url values and restores safe config."""

    async def test_sync_omits_legacy_unsafe_auth_url_and_restores_safe_servers(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A legacy unsafe auth_url does not block a restarted proxy's config push.

        Args:
            monkeypatch: Pytest fixture for patching.
            tmp_path: Pytest-provided temporary directory.
            caplog: Pytest log capture fixture.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        class _Server:
            def __init__(self, name: str, url: str, auth_url: str) -> None:
                self.name = name
                self.url = url
                self.token = ""
                self.auth_url = auth_url
                self.validate_certs: bool | None = None

        servers = [
            _Server("legacy", "https://legacy.example.com/api/", "https://user:secret@sso.example.com/auth"),
            _Server("safe", "https://safe.example.com/api/", "https://sso.example.com/auth"),
        ]
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        monkeypatch.delenv("APME_GALAXY_PROXY_URL", raising=False)
        posted = _install_push_stubs(monkeypatch, servers=servers)
        caplog.set_level(logging.WARNING, logger=sync.__name__)

        assert await sync.push_galaxy_config() is True
        raw_kwargs = posted["kwargs"]
        assert isinstance(raw_kwargs, dict)
        payload = raw_kwargs["json"]
        assert payload == {
            "servers": [
                {
                    "name": "legacy",
                    "url": "https://legacy.example.com/api/",
                    "token": "",
                    "auth_url": "",
                    "validate_certs": None,
                },
                {
                    "name": "safe",
                    "url": "https://safe.example.com/api/",
                    "token": "",
                    "auth_url": "https://sso.example.com/auth",
                    "validate_certs": None,
                },
            ]
        }
        assert any("legacy" in record.getMessage() and "auth_url" in record.getMessage() for record in caplog.records)
        assert "secret" not in caplog.text

        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = client.post("/admin/galaxy-config", json=payload, headers=headers)
        assert resp.status_code == 200
        assert [s.name for s in client.app.state.galaxy_servers] == ["legacy", "safe"]
        assert client.app.state.galaxy_servers[0].auth_url is None
        assert client.app.state.galaxy_servers[1].auth_url == "https://sso.example.com/auth"


class TestSetTokenEnforcement:
    """A configured token locks both admin endpoints until the exact header arrives."""

    @pytest.mark.parametrize("endpoint", _ADMIN_ENDPOINTS)  # type: ignore[untyped-decorator]
    def test_exact_header_allowed(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, endpoint: str) -> None:
        """The exact header value is accepted on both admin endpoints.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            endpoint: Admin path under test.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        tarball_dir = tmp_path / "tarballs"
        tarball_dir.mkdir()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = {proxy_server._ADMIN_TOKEN_HEADER: _TEST_TOKEN}
        with TestClient(app) as client:
            resp = _post_admin(client, endpoint, tarball_dir, headers)
        assert resp.status_code == 200

    @pytest.mark.parametrize("endpoint", _ADMIN_ENDPOINTS)  # type: ignore[untyped-decorator]
    @pytest.mark.parametrize(
        "presented",
        [
            pytest.param(None, id="missing"),
            pytest.param("wrong-token", id="wrong"),
            pytest.param(_TEST_TOKEN + " ", id="extra-space"),
        ],
    )  # type: ignore[untyped-decorator]
    def test_bad_header_forbidden(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        endpoint: str,
        presented: str | None,
    ) -> None:
        """Missing, wrong, and padded tokens are all rejected with 403.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
            endpoint: Admin path under test.
            presented: Token value sent in the header (None sends no header).
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        tarball_dir = tmp_path / "tarballs"
        tarball_dir.mkdir()
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        headers = None if presented is None else {proxy_server._ADMIN_TOKEN_HEADER: presented}
        with TestClient(app) as client:
            resp = _post_admin(client, endpoint, tarball_dir, headers)
        assert resp.status_code == 403

    def test_non_ascii_request_token_returns_403(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Non-ASCII request tokens are rejected with 403 instead of a 500.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
        """
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/admin/galaxy-config",
                "headers": [
                    (proxy_server._ADMIN_TOKEN_HEADER.encode(), "tokén".encode()),
                ],
            }
        )
        with pytest.raises(HTTPException) as excinfo:
            proxy_server._require_admin_token(request)
        assert excinfo.value.status_code == 403


class TestAdminTokenComparison:
    """Token comparison rejects near-misses without leaking an oracle."""

    def test_wrong_length_and_wrong_content_share_one_forbidden_response(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Short and same-length wrong tokens get identical 403 responses.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        token = "s3cret-token"
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, token)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        header = proxy_server._ADMIN_TOKEN_HEADER
        with TestClient(app) as client:
            short = client.post(
                "/admin/galaxy-config",
                json={"servers": []},
                headers={header: "short"},
            )
            same_length = client.post(
                "/admin/galaxy-config",
                json={"servers": []},
                headers={header: "X3cret-token"},
            )
        assert short.status_code == 403
        assert same_length.status_code == 403
        assert short.json() == same_length.json()
        assert token not in short.text
        assert token not in same_length.text

    def test_rejection_goes_through_constant_time_compare(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Admin auth delegates to ``hmac.compare_digest`` with the configured token.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        real_compare = hmac.compare_digest
        calls: list[tuple[str, str]] = []

        def _spy(provided: str, expected: str) -> bool:
            calls.append((provided, expected))
            return bool(real_compare(provided, expected))

        monkeypatch.setattr(hmac, "compare_digest", _spy)
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, _TEST_TOKEN)
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={"servers": []},
                headers={proxy_server._ADMIN_TOKEN_HEADER: "wrong-token"},
            )
        assert resp.status_code == 403
        assert calls == [("wrong-token", _TEST_TOKEN)]

    def test_non_ascii_configured_token_returns_forbidden_without_compare_digest(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """Non-ASCII configured tokens reject requests without raising TypeError.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
            tmp_path: Pytest-provided temporary directory.
        """
        calls: list[tuple[str, str]] = []

        def _spy(provided: str, expected: str) -> bool:
            calls.append((provided, expected))
            return False

        monkeypatch.setattr(hmac, "compare_digest", _spy)
        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, "tokén")
        app = create_app(cache_dir=tmp_path / "cache", enable_passthrough=False)
        with TestClient(app) as client:
            resp = client.post(
                "/admin/galaxy-config",
                json={"servers": []},
            )
        assert resp.status_code == 403
        assert calls == []


class TestGatewayAdminTokenHeaders:
    """Gateway forwards the proxy admin token only when configured."""

    def test_set_token_yields_stripped_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A set token is stripped and sent under the proxy header name.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "  push-token  ")
        assert sync._admin_token_headers() == {sync._PROXY_ADMIN_TOKEN_HEADER: "push-token"}

    def test_unset_token_yields_no_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An unset token produces no auth header (open proxy default).

        Args:
            monkeypatch: Pytest fixture for modifying environment.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.delenv("APME_PROXY_ADMIN_TOKEN", raising=False)
        assert sync._admin_token_headers() == {}

    def test_blank_token_yields_no_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A whitespace-only token is stripped to empty and produces no header.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "   ")
        assert sync._admin_token_headers() == {}

    def test_non_ascii_token_yields_no_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A non-ASCII token is rejected at config read and produces no header.

        Args:
            monkeypatch: Pytest fixture for modifying environment.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "tokén")
        assert sync._admin_token_headers() == {}


class TestPushGalaxyConfigForwardsToken:
    """``push_galaxy_config`` carries the admin token to the proxy wire."""

    async def test_push_sends_admin_token_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The config push POSTs the token header to ``/admin/galaxy-config``.

        Args:
            monkeypatch: Pytest fixture for patching.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.setenv(proxy_server._ADMIN_TOKEN_ENV, "push-token")
        monkeypatch.delenv("APME_GALAXY_PROXY_URL", raising=False)
        posted = _install_push_stubs(monkeypatch)

        assert await sync.push_galaxy_config() is True
        assert posted["url"] == "http://127.0.0.1:8765/admin/galaxy-config"
        raw_kwargs = posted["kwargs"]
        assert isinstance(raw_kwargs, dict)
        assert raw_kwargs["headers"] == {sync._PROXY_ADMIN_TOKEN_HEADER: "push-token"}
        assert raw_kwargs["json"] == {
            "servers": [
                {
                    "name": "hub",
                    "url": "https://hub.example.com",
                    "token": "secret",
                    "auth_url": "",
                    "validate_certs": None,
                },
            ]
        }

    async def test_push_without_token_sends_no_auth_header(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without a token the push still succeeds, headerless (open proxy).

        Args:
            monkeypatch: Pytest fixture for patching.
        """
        from apme_gateway import _galaxy_proxy_sync as sync

        monkeypatch.delenv(proxy_server._ADMIN_TOKEN_ENV, raising=False)
        monkeypatch.delenv("APME_GALAXY_PROXY_URL", raising=False)
        posted = _install_push_stubs(monkeypatch)

        assert await sync.push_galaxy_config() is True
        raw_kwargs = posted["kwargs"]
        assert isinstance(raw_kwargs, dict)
        assert raw_kwargs["headers"] == {}


class TestProxyGatewayAuthContract:
    """Header and env literals must match across proxy and gateway (finding #30)."""

    def test_header_literal_shared(self) -> None:
        """Both services name the same admin token header on the wire."""
        from apme_gateway import _galaxy_proxy_sync as sync

        assert proxy_server._ADMIN_TOKEN_HEADER == sync._PROXY_ADMIN_TOKEN_HEADER
        assert proxy_server._ADMIN_TOKEN_HEADER == "x-apme-proxy-token"

    def test_env_literal_shared(self) -> None:
        """Both services read the token from the same environment variable."""
        from apme_gateway import _galaxy_proxy_sync as sync

        assert proxy_server._ADMIN_TOKEN_ENV == sync._PROXY_ADMIN_TOKEN_ENV
        assert proxy_server._ADMIN_TOKEN_ENV == "APME_PROXY_ADMIN_TOKEN"


class TestConvertTarballsRollout:
    """``/convert-tarballs`` stays operator-only with gateway-first rollout (finding #7)."""

    def test_only_proxy_server_references_convert_tarballs_path(self) -> None:
        """The ``/convert-tarballs`` HTTP path is defined only by the proxy server."""
        assert _files_containing(REPO_ROOT / "src", "/convert-tarballs") == [
            "src/galaxy_proxy/proxy/server.py",
        ]

    def test_gateway_never_posts_to_convert_tarballs(self) -> None:
        """The gateway has no ``convert-tarballs`` caller; pushes target galaxy-config."""
        assert _files_containing(REPO_ROOT / "src" / "apme_gateway", "convert-tarballs") == []

    def test_engine_has_no_convert_tarballs_client(self) -> None:
        """The engine has no ``convert-tarballs`` HTTP client (operator-only endpoint)."""
        assert _files_containing(REPO_ROOT / "src" / "apme_engine", "convert-tarballs") == []

    def test_gateway_push_targets_galaxy_config_only(self) -> None:
        """The gateway sync module pushes ``/admin/galaxy-config`` and nothing else admin."""
        text = (REPO_ROOT / "src" / "apme_gateway" / "_galaxy_proxy_sync.py").read_text(encoding="utf-8")
        assert "/admin/galaxy-config" in text
        assert "convert-tarballs" not in text
