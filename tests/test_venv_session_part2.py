"""Tests for session-scoped venv manager (multi-version layout)."""

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from apme_engine.venv_manager.session import VenvSessionManager

_PATCH_CREATE = "apme_engine.venv_manager.session.create_base_venv"
_PATCH_INSTALL = "apme_engine.venv_manager.session.install_collections_incremental"
_INSTALL_RETURN: list[str] = []


def _fake_create_base_venv(venv_dir: Path, ansible_core_version: str, **_kw: object) -> None:
    """Create a minimal venv skeleton for testing.

    Args:
        venv_dir: Target directory.
        ansible_core_version: Version string written to pyvenv.cfg.
        **_kw: Absorbed extra kwargs.
    """
    venv_dir.mkdir(parents=True, exist_ok=True)
    (venv_dir / "pyvenv.cfg").write_text(f"version = {ansible_core_version}\n")
    lib = venv_dir / "lib" / "python3.12" / "site-packages" / "ansible_collections"
    lib.mkdir(parents=True)
    bindir = venv_dir / "bin"
    bindir.mkdir()
    (bindir / "python").touch()


@pytest.fixture()  # type: ignore[untyped-decorator]
def sessions_root(tmp_path: Path) -> Path:
    """Provide a temporary sessions root directory.

    Args:
        tmp_path: Pytest built-in temporary directory fixture.

    Returns:
        Path to a fresh ``sessions/`` directory.
    """
    root = tmp_path / "sessions"
    root.mkdir()
    return root


@pytest.fixture()  # type: ignore[untyped-decorator]
def manager(sessions_root: Path) -> VenvSessionManager:
    """Provide a VenvSessionManager with a temporary root.

    Args:
        sessions_root: Temporary sessions root directory fixture.

    Returns:
        A VenvSessionManager configured for testing.
    """
    return VenvSessionManager(sessions_root=sessions_root, ttl_seconds=60)


class TestListInstalledCollections:
    """Tests for list_installed_collections (ansible-galaxy collection list)."""

    def test_parses_json_with_manifest_metadata(self, tmp_path: Path) -> None:
        """Parses collection list and reads license/supplier from MANIFEST.json.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        cg_dir = coll_path / "community" / "general"
        cg_dir.mkdir(parents=True)
        (cg_dir / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "collection_info": {
                        "license": ["GPL-3.0-or-later"],
                        "authors": ["Ansible Project"],
                    }
                }
            )
        )
        ap_dir = coll_path / "ansible" / "posix"
        ap_dir.mkdir(parents=True)
        (ap_dir / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "collection_info": {
                        "license": ["GPL-3.0-or-later"],
                        "namespace": "ansible",
                    }
                }
            )
        )

        galaxy_output = json.dumps(
            {
                str(coll_path): {
                    "community.general": {"version": "8.0.0"},
                    "ansible.posix": {"version": "1.5.4"},
                },
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert ("ansible.posix", "1.5.4", "GPL-3.0-or-later", "ansible") in colls
        assert ("community.general", "8.0.0", "GPL-3.0-or-later", "Ansible Project") in colls

    def test_manifest_with_empty_license_uses_license_files(self, tmp_path: Path) -> None:
        """Collections declaring ``license: []`` fall back to on-disk files.

        Real-world regression: 7 of 9 popular collections (community.general,
        amazon.aws, ansible.posix, kubernetes.core, ...) ship
        ``license: []`` with a ``license_file`` and/or an SPDX-named
        ``LICENSES/`` directory, so they used to report no license at all.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        reuse_dir = coll_path / "community" / "general"
        reuse_dir.mkdir(parents=True)
        (reuse_dir / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "collection_info": {
                        "license": [],
                        "license_file": "COPYING",
                        "authors": ["Ansible Project"],
                    }
                }
            )
        )
        (reuse_dir / "COPYING").write_text("GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n")
        licenses_dir = reuse_dir / "LICENSES"
        licenses_dir.mkdir()
        (licenses_dir / "GPL-3.0-or-later.txt").write_text("placeholder\n")
        (licenses_dir / "MIT.txt").write_text("placeholder\n")

        aws_dir = coll_path / "amazon" / "aws"
        aws_dir.mkdir(parents=True)
        (aws_dir / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "collection_info": {
                        "license": [],
                        "license_file": "COPYING",
                        "authors": ["Ansible Cloud Team"],
                    }
                }
            )
        )
        (aws_dir / "COPYING").write_text(
            " GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n\n"
            "   This program is free software: you can redistribute it and/or modify\n"
            "   it under the terms of the GNU General Public License as published by\n"
            "   the Free Software Foundation, either version 3 of the License, or\n"
            "   (at your option) any later version.\n"
        )

        galaxy_output = json.dumps(
            {
                str(coll_path): {
                    "community.general": {"version": "10.0.0"},
                    "amazon.aws": {"version": "8.0.0"},
                },
            }
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert ("community.general", "10.0.0", "GPL-3.0-or-later AND MIT", "Ansible Project") in colls
        assert ("amazon.aws", "8.0.0", "GPL-3.0-or-later", "Ansible Cloud Team") in colls

    def test_manifest_license_list_wins_over_license_files(self, tmp_path: Path) -> None:
        """A declared (even free-text) license is not replaced by a file.

        Real-world risk: a collection that declares ``license: ["Commercial
        license"]`` while shipping ``LICENSES/MIT.txt`` must keep its
        restriction, or the dependency loses its legal-review warning.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        coll_dir = coll_path / "acme" / "tools"
        coll_dir.mkdir(parents=True)
        (coll_dir / "MANIFEST.json").write_text(
            json.dumps(
                {
                    "collection_info": {
                        "license": ["Commercial license"],
                        "license_file": "LICENSE",
                        "authors": ["Acme"],
                    }
                }
            )
        )
        (coll_dir / "LICENSE").write_text("MIT License\n")
        licenses_dir = coll_dir / "LICENSES"
        licenses_dir.mkdir()
        (licenses_dir / "MIT.txt").write_text("placeholder\n")

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({str(coll_path): {"acme.tools": {"version": "1.0.0"}}})

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert ("acme.tools", "1.0.0", "Commercial license", "Acme") in colls

    def test_malformed_manifest_license_does_not_abort_the_scan(self, tmp_path: Path) -> None:
        """A non-list ``license`` value is ignored, not raised on.

        ``license: 42`` would make ``list()`` raise ``TypeError``, which no
        caller catches: one broken manifest would then wipe the session's whole
        installed-metadata record.  The value falls back to the license files.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        coll_dir = coll_path / "acme" / "tools"
        coll_dir.mkdir(parents=True)
        (coll_dir / "MANIFEST.json").write_text(
            json.dumps({"collection_info": {"license": 42, "license_file": "COPYING", "authors": ["Acme"]}})
        )
        (coll_dir / "COPYING").write_text("Permission is hereby granted, free of charge, to any person\n")

        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = json.dumps({str(coll_path): {"acme.tools": {"version": "1.0.0"}}})

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert ("acme.tools", "1.0.0", "MIT", "Acme") in colls

    def test_falls_back_to_galaxy_yml(self, tmp_path: Path) -> None:
        """Reads license/supplier from galaxy.yml when MANIFEST.json is absent.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        cg_dir = coll_path / "community" / "general"
        cg_dir.mkdir(parents=True)
        (cg_dir / "galaxy.yml").write_text(
            "license:\n  - GPL-3.0-or-later\nauthors:\n  - Community\nnamespace: community\n"
        )

        galaxy_output = json.dumps({str(coll_path): {"community.general": {"version": "8.0.0"}}})
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert colls == [("community.general", "8.0.0", "GPL-3.0-or-later", "Community")]

    def test_missing_metadata_returns_empty_strings(self, tmp_path: Path) -> None:
        """Returns empty license/supplier when no metadata files exist.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        coll_path = tmp_path / "collections"
        cg_dir = coll_path / "community" / "general"
        cg_dir.mkdir(parents=True)

        galaxy_output = json.dumps({str(coll_path): {"community.general": {"version": "8.0.0"}}})
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert colls == [("community.general", "8.0.0", "", "")]

    def test_star_version_becomes_empty(self, tmp_path: Path) -> None:
        """Version '*' (missing MANIFEST.json) is normalized to empty string.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        galaxy_output = json.dumps(
            {"/p": {"community.general": {"version": "*"}}},
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert colls[0][0] == "community.general"
        assert colls[0][1] == ""

    def test_skips_internal_collections(self, tmp_path: Path) -> None:
        """Internal ansible._vendor-like collections are excluded.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        galaxy_output = json.dumps(
            {"/p": {"ansible._vendor_x": {"version": "1.0.0"}, "real.coll": {"version": "2.0.0"}}},
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert len(colls) == 1
        assert colls[0][0] == "real.coll"
        assert colls[0][1] == "2.0.0"

    def test_returns_empty_on_missing_venv(self, tmp_path: Path) -> None:
        """Returns empty list if venv has no python executable.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        colls = list_installed_collections(tmp_path / "nonexistent")
        assert colls == []

    def test_returns_empty_on_subprocess_failure(self, tmp_path: Path) -> None:
        """Returns empty list when ansible-galaxy returns non-zero.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        mock_result = MagicMock()
        mock_result.returncode = 1
        mock_result.stderr = "ansible not found"

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        assert colls == []

    def test_sorted_output(self, tmp_path: Path) -> None:
        """Output is deterministically sorted by FQCN.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        galaxy_output = json.dumps(
            {"/p": {"z.z": {"version": "1.0"}, "a.a": {"version": "2.0"}, "m.m": {"version": "3.0"}}},
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        fqcns = [c[0] for c in colls]
        assert fqcns == ["a.a", "m.m", "z.z"]

    def test_deduplicates_across_install_paths(self, tmp_path: Path) -> None:
        """Same FQCN under multiple install paths is returned only once.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import list_installed_collections

        venv = tmp_path / "venv"
        bindir = venv / "bin"
        bindir.mkdir(parents=True)
        (bindir / "python").write_text("#!/bin/sh\n")
        (bindir / "python").chmod(0o755)

        galaxy_output = json.dumps(
            {
                "/path/one/site-packages": {
                    "community.general": {"version": "8.3.0"},
                    "ansible.posix": {"version": "1.5.4"},
                },
                "/path/two/collections": {
                    "community.general": {"version": "8.3.0"},
                },
            },
        )
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = galaxy_output

        with patch("apme_engine.venv_manager.session.subprocess.run", return_value=mock_result):
            colls = list_installed_collections(venv)

        fqcns = [c[0] for c in colls]
        assert fqcns == ["ansible.posix", "community.general"]


class TestCreateBaseVenvTimeout:
    """Bounded venv creation maps stalls to PipInstallTimeout."""

    def test_venv_creation_timeout_raises(self, tmp_path: Path) -> None:
        """TimeoutExpired during venv creation raises PipInstallTimeout.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import (
            _PIP_INSTALL_TIMEOUT_S,
            PipInstallTimeout,
            create_base_venv,
        )

        venv_dir = tmp_path / "venv"
        with (
            patch(
                "apme_engine.venv_manager.session._run_subprocess_timed",
                side_effect=subprocess.TimeoutExpired(cmd="uv venv", timeout=_PIP_INSTALL_TIMEOUT_S),
            ) as mock_run,
            pytest.raises(PipInstallTimeout),
        ):
            create_base_venv(venv_dir, "2.17.0")

        assert mock_run.call_count == 1
        assert mock_run.call_args[1].get("timeout") == _PIP_INSTALL_TIMEOUT_S

    def test_ansible_core_install_timeout_raises(self, tmp_path: Path) -> None:
        """TimeoutExpired during ansible-core install raises PipInstallTimeout.

        Args:
            tmp_path: Pytest-provided temporary directory.
        """
        from apme_engine.venv_manager.session import (
            _PIP_INSTALL_TIMEOUT_S,
            PipInstallTimeout,
            create_base_venv,
        )

        venv_dir = tmp_path / "venv"
        ok_result = MagicMock()
        ok_result.returncode = 0
        with (
            patch(
                "apme_engine.venv_manager.session._uv_available",
                return_value=False,
            ),
            patch(
                "apme_engine.venv_manager.session._run_subprocess_timed",
                side_effect=[
                    ok_result,
                    subprocess.TimeoutExpired(cmd="pip install", timeout=_PIP_INSTALL_TIMEOUT_S),
                ],
            ) as mock_run,
            patch(
                "apme_engine.venv_manager.session.get_venv_python",
                return_value=tmp_path / "venv" / "bin" / "python",
            ),
            pytest.raises(PipInstallTimeout),
        ):
            create_base_venv(venv_dir, "2.17.0")

        assert mock_run.call_count == 2
        for call in mock_run.call_args_list:
            assert call[1].get("timeout") == _PIP_INSTALL_TIMEOUT_S


class TestRunSubprocessTimed:
    """Process-group isolation and teardown for bounded subprocess runs."""

    def test_run_subprocess_timed_uses_isolated_process_group(self) -> None:
        """Pip/uv installs start in a new session so timeouts can kill the group."""
        from apme_engine.venv_manager.session import _run_subprocess_timed

        mock_proc = MagicMock()
        mock_proc.communicate.return_value = ("ok", "")
        mock_proc.returncode = 0

        with patch("apme_engine.venv_manager.session.subprocess.Popen", return_value=mock_proc) as mock_popen:
            result = _run_subprocess_timed(["uv", "pip", "install", "pkg"], timeout=30)

        assert result.returncode == 0
        assert mock_popen.call_args[1]["start_new_session"] is True

    def test_run_subprocess_timed_terminates_process_group_on_timeout(self) -> None:
        """TimeoutExpired triggers process-group termination before re-raising."""
        from apme_engine.venv_manager.session import _run_subprocess_timed

        mock_proc = MagicMock()
        mock_proc.pid = 4242
        mock_proc.communicate.side_effect = subprocess.TimeoutExpired(cmd=["uv"], timeout=30)

        with (
            patch("apme_engine.venv_manager.session.subprocess.Popen", return_value=mock_proc),
            patch("apme_engine.venv_manager.session._terminate_process_group") as mock_term,
            patch("apme_engine.venv_manager.session._kill_process_group") as mock_kill,
            pytest.raises(subprocess.TimeoutExpired),
        ):
            _run_subprocess_timed(["uv", "pip", "install", "pkg"], timeout=30)

        mock_term.assert_called_once_with(mock_proc)
        mock_kill.assert_called_once_with(mock_proc)


def test_prepare_collections_uses_shared_proxy_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Engine prepares exact and range specs through the authenticated proxy.

    Args:
        monkeypatch: Pytest environment fixture.
    """
    from apme_engine.venv_manager.session import _prepare_collections_via_proxy

    monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "shared-secret")
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {"prepared": [], "failed_specs": []}
    with patch("apme_engine.venv_manager.session.httpx.post", return_value=response) as post:
        _prepare_collections_via_proxy("http://127.0.0.1:8765/", ["ansible.posix:1.5.4", "community.general:>=9"])

    assert post.call_args.args[0] == "http://127.0.0.1:8765/admin/prepare-collections"
    assert post.call_args.kwargs["headers"] == {"x-apme-proxy-token": "shared-secret"}
    assert post.call_args.kwargs["json"] == {"specs": ["ansible.posix:1.5.4", "community.general:>=9"]}


def test_prepare_collection_error_does_not_skip_pip_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed prepare request still allows the ordinary install fallback.

    Args:
        monkeypatch: Pytest fixture for replacing external calls.
    """
    from types import SimpleNamespace

    from apme_engine.venv_manager.session import _install_collections_via_proxy

    monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "shared-secret")
    with (
        patch("apme_engine.venv_manager.session.httpx.post", side_effect=httpx.ConnectError("proxy down")),
        patch(
            "apme_engine.venv_manager.session._run_pip_install",
            return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
        ) as install,
    ):
        failures = _install_collections_via_proxy(
            Path("/venv/bin/python"), ["ansible.posix:1.5.4"], "http://proxy", use_uv=False
        )
    assert failures == []
    install.assert_called_once()


def test_prepare_invalid_json_does_not_skip_pip_install(monkeypatch: pytest.MonkeyPatch) -> None:
    """A malformed success response still allows the ordinary install path.

    Args:
        monkeypatch: Pytest fixture for replacing external calls.
    """
    from types import SimpleNamespace

    from apme_engine.venv_manager.session import _install_collections_via_proxy

    monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "shared-secret")
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.side_effect = ValueError("invalid JSON")
    with (
        patch("apme_engine.venv_manager.session.httpx.post", return_value=response),
        patch(
            "apme_engine.venv_manager.session._run_pip_install",
            return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
        ) as install,
    ):
        failures = _install_collections_via_proxy(
            Path("/venv/bin/python"), ["ansible.posix:1.5.4"], "http://proxy", use_uv=False
        )
    assert failures == []
    install.assert_called_once()


def test_prepare_retries_once_after_config_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    """A config-sync conflict retries preparation before pip resolution.

    Args:
        monkeypatch: Pytest fixture for replacing external calls.
    """
    from types import SimpleNamespace

    from apme_engine.venv_manager.session import _install_collections_via_proxy

    monkeypatch.setenv("APME_PROXY_ADMIN_TOKEN", "shared-secret")
    request = httpx.Request("POST", "http://proxy/admin/prepare-collections")
    response_409 = httpx.Response(409, request=request)
    conflict = httpx.HTTPStatusError("config changed", request=request, response=response_409)
    success = MagicMock()
    success.raise_for_status.return_value = None
    success.json.return_value = {"prepared": [], "failed_specs": []}
    with (
        patch("apme_engine.venv_manager.session.httpx.post", side_effect=[conflict, success]) as prepare,
        patch(
            "apme_engine.venv_manager.session._run_pip_install",
            return_value=SimpleNamespace(returncode=0, stdout="", stderr=""),
        ) as install,
    ):
        failures = _install_collections_via_proxy(
            Path("/venv/bin/python"), ["ansible.posix:1.5.4"], "http://proxy", use_uv=False
        )
    assert failures == []
    assert prepare.call_count == 2
    install.assert_called_once()


def test_spec_to_pip_preserves_range_constraints() -> None:
    """Galaxy version constraints survive conversion to pip requirements."""
    from apme_engine.venv_manager.venv_collections import _spec_to_bare_pip, _spec_to_pip

    assert _spec_to_pip("ansible.posix:1.5.4") == "ansible-collection-ansible-posix==1.5.4"
    assert _spec_to_pip("community.general:>=9,<10") == "ansible-collection-community-general>=9,<10"
    assert _spec_to_pip("ansible.posix:*") == "ansible-collection-ansible-posix"
    assert _spec_to_bare_pip("community.general:>=9,<10") == "ansible-collection-community-general"
    assert _spec_to_bare_pip("ansible.posix:1.5.4") == "ansible-collection-ansible-posix"
