"""Tests for apme_engine.engine.model_loader."""

from __future__ import annotations

import io
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

import apme_engine.engine.logger as engine_logger
from apme_engine.engine import model_loader
from apme_engine.engine import scanner as scanner_module
from apme_engine.engine.model_loader import (
    load_file,
    load_role,
    load_roles,
)
from apme_engine.engine.models import (
    File,
    LoadType,
    Role,
    YAMLDict,
)
from apme_engine.engine.scan_state import SingleScan
from apme_engine.engine.scanner import AnsibleProjectLoader

SIMPLE_PLAYBOOK_YAML = (
    "---\n"
    "- name: Test play\n"
    "  hosts: localhost\n"
    "  tasks:\n"
    "    - name: Debug\n"
    "      ansible.builtin.debug:\n"
    "        msg: hello\n"
)
SIMPLE_TASKFILE_YAML = "---\n- name: Copy file\n  ansible.builtin.copy:\n    src: a.txt\n    dest: /tmp/a.txt\n"
GALAXY_YML_CONTENT = (
    "namespace: testns\n"
    "name: testcol\n"
    "version: 1.0.0\n"
    "readme: README.md\n"
    "dependencies:\n"
    "  ansible.utils: '>=2.0.0'\n"
    "repository: https://github.com/example/testcol\n"
)


def _make_source_collection(tmp_path: Path, *, galaxy_yml: bool = True) -> Path:
    """Create a minimal source-tree collection layout under ``tmp_path``.

    Returns the collection root (``tmp_path/testns/testcol``).

    Args:
        tmp_path: Pytest temporary directory fixture.
        galaxy_yml: Whether to write a ``galaxy.yml`` file.

    Returns:
        Path to the collection root directory.
    """
    col_root = tmp_path / "testns" / "testcol"
    col_root.mkdir(parents=True)
    if galaxy_yml:
        (col_root / "galaxy.yml").write_text(GALAXY_YML_CONTENT)
    (col_root / "README.md").write_text("# Test Collection\n")
    (col_root / "LICENSE").write_text("MIT\n")
    plugins_dir = col_root / "plugins" / "modules"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "my_module.py").write_text("def main(): pass\n")
    meta_dir = col_root / "meta"
    meta_dir.mkdir()
    (meta_dir / "runtime.yml").write_text("requires_ansible: '>=2.14'\n")
    roles_dir = col_root / "roles" / "myrole" / "tasks"
    roles_dir.mkdir(parents=True)
    (roles_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")
    return col_root


@pytest.fixture  # type: ignore[untyped-decorator]
def engine_log_capture(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    """Capture logs emitted through the engine logging shim at debug level.

    The engine logging shim is a no-op until its underlying logger is set, so
    point it at a propagating test channel for the duration of a test.

    Args:
        caplog: Pytest log capture fixture.

    Yields:
        pytest.LogCaptureFixture: Log capture fixture populated with engine shim records.
    """
    channel = logging.getLogger("test.model_loader.exceptions")
    saved_level = channel.level
    saved_handlers = channel.handlers[:]
    channel.setLevel(logging.DEBUG)
    channel.propagate = True
    channel.handlers.clear()
    saved_shim_logger = engine_logger._logger
    engine_logger._logger = channel
    try:
        with caplog.at_level(logging.DEBUG, logger="test.model_loader.exceptions"):
            yield caplog
    finally:
        engine_logger._logger = saved_shim_logger
        channel.handlers = saved_handlers
        channel.setLevel(saved_level)


@pytest.fixture  # type: ignore[untyped-decorator]
def default_engine_handler(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[io.StringIO, io.StringIO]]:
    """Capture output from the shim-installed default engine handler.

    Saves and clears the real ``apme.loader`` stdlib logger and resets the
    shim globals so ``set_logger_channel`` installs its default handler on
    buffers this fixture controls. Constructing a scanner inside the test
    then exercises the real wiring (channel setup, silent flag) against
    those buffers. All state is restored on teardown.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Yields:
        tuple[io.StringIO, io.StringIO]: A (stdout, stderr) buffer pair
        capturing anything written through the default handler or print().
    """
    real_chain = [logging.getLogger("apme.loader"), logging.getLogger("apme"), logging.getLogger()]
    saved = [(lg.handlers[:], lg.level, lg.propagate) for lg in real_chain]
    monkeypatch.setattr(engine_logger, "_logger", None)
    monkeypatch.setattr(engine_logger, "_handler", None, raising=False)
    monkeypatch.setattr(engine_logger, "_silent", False, raising=False)
    out = io.StringIO()
    err = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    # ancestor handlers (e.g. pytest's root LogCaptureHandler) make hasHandlers()
    # true, which would suppress the default-handler path under test
    for lg in real_chain:
        lg.handlers.clear()
    try:
        assert engine_logger.set_logger_channel("apme.loader")
        engine_logger.set_log_level("info")
        yield out, err
    finally:
        for lg, (handlers, level, propagate) in zip(real_chain, saved, strict=True):
            lg.handlers[:] = handlers
            lg.setLevel(level)
            lg.propagate = propagate


class TestLoadRoles:
    """Tests for load_roles directory discovery."""

    def test_loads_roles_from_every_roles_dir(self, tmp_path: Path) -> None:
        """Roles in nested per-playbook roles dirs are all loaded.

        Regression test for a repository that defines one roles/ dir per
        playbook subtree: only the first roles dir used to be loaded, so
        every other subtree's roles were silently dropped.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        for subtree in ("one", "two"):
            tasks_dir = tmp_path / subtree / "roles" / "shared_role" / "tasks"
            tasks_dir.mkdir(parents=True)
            (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        roles = load_roles(str(tmp_path), basedir=str(tmp_path), load_children=False)

        assert [str(r) for r in roles] == ["one/roles/shared_role", "two/roles/shared_role"]

    def test_test_content_roles_are_opt_in(self, tmp_path: Path) -> None:
        """Roles under tests/ or molecule/ load only with include_test_contents.

        Nested test trees (a tests/ dir below the project root) are excluded
        too, not just tests/ as the first path component.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        for location in (
            "tests/integration/targets/demo/roles/helper",
            "molecule/default/roles/helper",
            "roles/app/tests/roles/helper",
        ):
            tasks_dir = tmp_path / location / "tasks"
            tasks_dir.mkdir(parents=True)
            (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        assert load_roles(str(tmp_path), basedir=str(tmp_path), load_children=False) == []

        roles = load_roles(
            str(tmp_path),
            basedir=str(tmp_path),
            include_test_contents=True,
            load_children=False,
        )

        assert sorted(str(r) for r in roles) == [
            "molecule/default/roles/helper",
            "roles/app/tests/roles/helper",
            "tests/integration/targets/demo/roles/helper",
        ]

    def test_symlinked_roles_outside_scan_root_are_ignored(self, tmp_path: Path) -> None:
        """Roles reached through a symlink outside the scan root are not loaded.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        outside_role = tmp_path / "outside" / "roles" / "external"
        (outside_role / "tasks").mkdir(parents=True)
        (outside_role / "tasks" / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        root = tmp_path / "project"
        root.mkdir()
        # Nested roles symlink discovered by the recursive search.
        (root / "sub").mkdir()
        (root / "sub" / "roles").symlink_to(tmp_path / "outside" / "roles", target_is_directory=True)
        # A role symlink inside a real roles dir.
        (root / "roles").mkdir()
        (root / "roles" / "linked").symlink_to(outside_role, target_is_directory=True)

        assert load_roles(str(root), basedir=str(root), load_children=False) == []

    def test_same_name_redirect_symlink_outside_scan_root_is_ignored(self, tmp_path: Path) -> None:
        """A same-named child redirect escaping the scan root is not loaded.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        outside_role = tmp_path / "outside" / "role"
        (outside_role / "tasks").mkdir(parents=True)
        (outside_role / "tasks" / "main.yml").write_text(
            "---\n- name: Outside\n  ansible.builtin.debug:\n    msg: outside\n"
        )

        root = tmp_path / "project"
        app_role = root / "roles" / "app"
        (app_role / "tasks").mkdir(parents=True)
        (app_role / "tasks" / "main.yml").write_text("---\n- name: Inside\n  ansible.builtin.debug:\n    msg: inside\n")
        (app_role / "app").symlink_to(outside_role, target_is_directory=True)

        assert load_roles(str(root), basedir=str(root), load_children=False) == []

    def test_test_target_symlink_outside_scan_root_is_ignored(self, tmp_path: Path) -> None:
        """A symlinked test target resolving outside the scan root is ignored.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        outside_target = tmp_path / "outside" / "target"
        (outside_target / "tasks").mkdir(parents=True)
        (outside_target / "tasks" / "main.yml").write_text(
            "---\n- name: Outside\n  ansible.builtin.debug:\n    msg: outside\n"
        )

        root = tmp_path / "project"
        targets = root / "tests" / "integration" / "targets"
        targets.mkdir(parents=True)
        (targets / "demo").symlink_to(outside_target, target_is_directory=True)

        assert (
            load_roles(
                str(root),
                basedir=str(root),
                include_test_contents=True,
                load_children=False,
            )
            == []
        )

    def test_hidden_role_directories_are_ignored(self, tmp_path: Path) -> None:
        """Dot-prefixed role directories are not project content.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        for location in (".ansible/roles/helper", "roles/.hidden"):
            tasks_dir = tmp_path / location / "tasks"
            tasks_dir.mkdir(parents=True)
            (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        visible_tasks = tmp_path / "roles" / "visible" / "tasks"
        visible_tasks.mkdir(parents=True)
        (visible_tasks / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        assert load_roles(str(tmp_path), basedir=str(tmp_path), load_children=False) == ["roles/visible"]

        roles = load_roles(
            str(tmp_path),
            basedir=str(tmp_path),
            include_test_contents=True,
            load_children=False,
        )
        assert roles == ["roles/visible"]

    def test_skips_requirements_yml_file_under_roles(self, tmp_path: Path) -> None:
        """roles/requirements.yml as a file must not raise NotADirectoryError.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        roles_dir = tmp_path / "roles"
        roles_dir.mkdir()
        (roles_dir / "requirements.yml").write_text("---\ncollections: []\n")

        real_role_tasks = roles_dir / "web" / "tasks"
        real_role_tasks.mkdir(parents=True)
        (real_role_tasks / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        roles = load_roles(str(tmp_path), basedir=str(tmp_path), load_children=False)

        assert len(roles) == 1
        assert "web" in str(roles[0])

    def test_skips_non_directory_under_test_sub_roles(self, tmp_path: Path) -> None:
        """Files under tests/.../roles/ must not be treated as role dirs.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        # A top-level roles/ dir exercises the explicit pattern alongside the
        # nested test roles dir found by the recursive search.
        (tmp_path / "roles").mkdir()

        # Target has roles/ but no top-level tasks/ (hits the elif branch).
        sub_roles = tmp_path / "tests" / "integration" / "targets" / "demo" / "roles"
        sub_roles.mkdir(parents=True)
        (sub_roles / "requirements.yml").write_text("---\ncollections: []\n")

        real_role_tasks = sub_roles / "helper" / "tasks"
        real_role_tasks.mkdir(parents=True)
        (real_role_tasks / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        roles = load_roles(
            str(tmp_path),
            basedir=str(tmp_path),
            include_test_contents=True,
            load_children=False,
        )

        assert len(roles) == 1
        assert "helper" in str(roles[0])
        assert not any("requirements.yml" in str(r) for r in roles)

    def test_failed_role_is_skipped_not_crash_or_duplicate(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A role that fails to load is skipped without crashing or duplicating.

        Regression test: ``load_roles`` previously referenced ``r`` after the
        ``except`` block, so the first failing role raised ``UnboundLocalError``
        and a later failure silently duplicated the previous role.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest fixture for patching ``load_role``.
        """
        for name in ("alpha", "beta", "gamma"):
            tasks_dir = tmp_path / "roles" / name / "tasks"
            tasks_dir.mkdir(parents=True)
            (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        real_load_role = model_loader.load_role

        def flaky_load_role(path: str, **kwargs: object) -> Role:
            if path.endswith("beta"):
                raise RuntimeError("boom")
            return real_load_role(path, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(model_loader, "load_role", flaky_load_role)

        roles = load_roles(str(tmp_path), basedir=str(tmp_path), load_children=True)

        assert len(roles) == 2
        alpha, gamma = roles
        assert isinstance(alpha, Role) and alpha.name == "alpha"
        assert isinstance(gamma, Role) and gamma.name == "gamma"

    def test_load_children_forwarded_to_load_role(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """``load_roles`` forwards ``load_children`` so the paths-only fast path stays fast.

        Regression test: the flag was never forwarded, so callers requesting
        paths (``load_children=False``) still paid for full child trees.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest fixture for capturing ``load_role`` arguments.
        """
        tasks_dir = tmp_path / "roles" / "web" / "tasks"
        tasks_dir.mkdir(parents=True)
        (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")

        captured: dict[str, object] = {}
        real_load_role = model_loader.load_role

        def spy_load_role(path: str, **kwargs: object) -> Role:
            captured.update(kwargs)
            return real_load_role(path, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(model_loader, "load_role", spy_load_role)

        roles = load_roles(str(tmp_path), basedir=str(tmp_path), load_children=False)

        assert len(roles) == 1
        assert "web" in str(roles[0])
        assert captured["load_children"] is False


class TestLoadRoleArgumentSpecs:
    """Tests for standalone meta/argument_specs loading in load_role."""

    def _make_role_dir(self, tmp_path: Path) -> Path:
        role_dir = tmp_path / "myrole"
        tasks_dir = role_dir / "tasks"
        tasks_dir.mkdir(parents=True)
        (tasks_dir / "main.yml").write_text("---\n- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n")
        return role_dir

    def test_loads_standalone_argument_specs_yml(self, tmp_path: Path) -> None:
        """Standalone ``meta/argument_specs.yml`` merges into role metadata.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\ngalaxy_info:\n  author: me\ndependencies: []\n")
        (meta_dir / "argument_specs.yml").write_text(
            "---\nmain:\n  short_description: Role description.\n  options: {}\n"
        )

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert role.metadata.get("argument_specs") == {
            "main": {"short_description": "Role description.", "options": {}},
        }

    def test_loads_standalone_argument_specs_yaml(self, tmp_path: Path) -> None:
        """Standalone ``meta/argument_specs.yaml`` merges into role metadata.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\ngalaxy_info:\n  author: me\ndependencies: []\n")
        (meta_dir / "argument_specs.yaml").write_text(
            "---\nargument_specs:\n  main:\n    short_description: Role description.\n"
        )

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert role.metadata.get("argument_specs") == {"main": {"short_description": "Role description."}}

    def test_ignores_malformed_standalone_argument_specs(self, tmp_path: Path) -> None:
        """Malformed standalone argument_specs files are not merged into metadata.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\ngalaxy_info:\n  author: me\ndependencies: []\n")
        (meta_dir / "argument_specs.yml").write_text("invalid\n")

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert "argument_specs" not in role.metadata

    def test_ignores_standalone_galaxy_info_mapping(self, tmp_path: Path) -> None:
        """Standalone files with only galaxy_info are not treated as argument_specs.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\ngalaxy_info:\n  author: me\ndependencies: []\n")
        (meta_dir / "argument_specs.yml").write_text("---\ngalaxy_info:\n  author: me\n")

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert "argument_specs" not in role.metadata

    def test_ignores_standalone_invalid_entry_point(self, tmp_path: Path) -> None:
        """Standalone files with scalar entry-point values are not merged.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\ngalaxy_info:\n  author: me\ndependencies: []\n")
        (meta_dir / "argument_specs.yml").write_text("---\nargument_specs:\n  main: invalid\n")

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert "argument_specs" not in role.metadata

    def test_loads_standalone_when_inline_argument_specs_invalid(self, tmp_path: Path) -> None:
        """Invalid inline argument_specs in main.yml falls back to standalone file.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        role_dir = self._make_role_dir(tmp_path)
        meta_dir = role_dir / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text("---\nargument_specs: invalid\ngalaxy_info:\n  author: me\n")
        (meta_dir / "argument_specs.yml").write_text(
            "---\nmain:\n  short_description: Role description.\n  options: {}\n"
        )

        role = load_role(str(role_dir), basedir=str(tmp_path), load_children=False)

        assert isinstance(role, Role)
        assert role.metadata is not None
        assert role.metadata.get("argument_specs") == {
            "main": {"short_description": "Role description.", "options": {}},
        }


class TestSilentExceptionHandling:
    """Silent exception handlers must log with file-path context (#483)."""

    def test_non_yaml_body_logs_debug_and_keeps_raw_body(
        self, tmp_path: Path, engine_log_capture: pytest.LogCaptureFixture
    ) -> None:
        """A body that fails YAML parsing keeps the raw text and logs at debug level.

        Args:
            tmp_path: Pytest temporary directory fixture.
            engine_log_capture: Captures engine shim logs.
        """
        (tmp_path / "template.j2").write_text("intended: [unclosed flow\n")

        f = load_file(path="template.j2", basedir=str(tmp_path))

        assert isinstance(f, File)
        assert f.body == "intended: [unclosed flow\n"
        assert f.data == ""
        assert f.error == ""
        assert any(
            r.levelno == logging.DEBUG and "template.j2" in r.getMessage() and "YAML" in r.getMessage()
            for r in engine_log_capture.records
        )

    def test_unreadable_path_records_error_and_logs(
        self, tmp_path: Path, engine_log_capture: pytest.LogCaptureFixture
    ) -> None:
        """A path that exists but cannot be read records the error and logs it.

        Args:
            tmp_path: Pytest temporary directory fixture.
            engine_log_capture: Captures engine shim logs.
        """
        # open() on a directory fails for every user, including root in CI.
        (tmp_path / "not_a_file.yml").mkdir()

        f = load_file(path="not_a_file.yml", basedir=str(tmp_path))

        assert isinstance(f, File)
        assert f.body == ""
        assert f.error
        assert any(
            r.levelno == logging.ERROR and "not_a_file.yml" in r.getMessage() for r in engine_log_capture.records
        )

    def test_argless_exception_in_inventory_handler_does_not_crash(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        engine_log_capture: pytest.LogCaptureFixture,
    ) -> None:
        """Handlers must not raise IndexError on exceptions with empty args.

        The handlers used to interpolate e.args[0], which itself raised
        IndexError for exceptions constructed without arguments.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest monkeypatch fixture.
            engine_log_capture: Captures engine shim logs.
        """

        def _raise_argless(*args: object, **kwargs: object) -> object:
            raise RuntimeError()

        monkeypatch.setattr(yaml, "load", _raise_argless)
        (tmp_path / "inventory.yml").write_text("all:\n  hosts:\n    localhost:\n")

        inv = model_loader.load_inventory(str(tmp_path / "inventory.yml"), basedir=str(tmp_path))

        assert inv.variables == {}
        assert any("failed to load this yaml file (inventory)" in r.getMessage() for r in engine_log_capture.records)

    def test_module_argument_required_flag_parse_failure_logs(
        self, tmp_path: Path, engine_log_capture: pytest.LogCaptureFixture
    ) -> None:
        """An unparseable module argument `required` flag logs and defaults to False.

        Args:
            tmp_path: Pytest temporary directory fixture.
            engine_log_capture: Captures engine shim logs.
        """
        module_file = tmp_path / "test_module.py"
        module_file.write_text(
            'DOCUMENTATION = """\n'
            "---\n"
            "module: test_module\n"
            "options:\n"
            "  flag:\n"
            "    description: A flag.\n"
            "    required: definitely not a bool\n"
            '"""\n'
        )

        module = model_loader.load_module(str(module_file), basedir=str(tmp_path), use_ansible_doc=False)

        arg = next(a for a in module.arguments if a.name == "flag")
        assert arg.required is False
        assert any(
            "test_module.flag" in r.getMessage() and "required" in r.getMessage() for r in engine_log_capture.records
        )


class TestSilentScanLogOutput:
    """Read-failure log output must respect stream ownership and the silent flag."""

    def test_unreadable_file_during_silent_scan_emits_nothing(
        self, tmp_path: Path, default_engine_handler: tuple[io.StringIO, io.StringIO]
    ) -> None:
        """A read failure during a silent scan emits no log output on any stream.

        The daemon runs scans with silent=True while results are consumed
        from stdout, so the engine's default handler must stay quiet; the
        traceback is still recorded on File.error.

        Args:
            tmp_path: Pytest temporary directory fixture.
            default_engine_handler: Captures the default engine handler's streams.
        """
        out, err = default_engine_handler
        AnsibleProjectLoader(root_dir=str(tmp_path), silent=True)

        # open() on a directory fails for every user, including root in CI.
        (tmp_path / "not_a_file.yml").mkdir()
        f = load_file(path="not_a_file.yml", basedir=str(tmp_path))

        assert isinstance(f, File)
        assert f.error  # the traceback is still recorded on the File object
        assert "not_a_file.yml" not in out.getvalue()
        assert "not_a_file.yml" not in err.getvalue()

    def test_unreadable_file_logs_to_stderr_not_stdout(
        self, tmp_path: Path, default_engine_handler: tuple[io.StringIO, io.StringIO]
    ) -> None:
        """A read failure during a non-silent scan logs to stderr, keeping stdout clean.

        Logs are diagnostics (ADR-033): stdout carries scan results, so the
        default engine handler must write to stderr.

        Args:
            tmp_path: Pytest temporary directory fixture.
            default_engine_handler: Captures the default engine handler's streams.
        """
        out, err = default_engine_handler
        AnsibleProjectLoader(root_dir=str(tmp_path), silent=False)

        (tmp_path / "not_a_file.yml").mkdir()
        f = load_file(path="not_a_file.yml", basedir=str(tmp_path))

        assert isinstance(f, File)
        assert f.error
        assert "not_a_file.yml" not in out.getvalue()
        assert "not_a_file.yml" in err.getvalue()

    def test_dependency_load_restores_parent_silent_setting(
        self, tmp_path: Path, default_engine_handler: tuple[io.StringIO, io.StringIO]
    ) -> None:
        """A non-silent scan resumes its log output after a silenced dependency load.

        ``load()`` constructs dependency scanners with ``silent=True``, which
        silences the shared engine handler for the duration of the dependency
        load. When the dependency load returns, the parent scan's setting must
        be restored so its diagnostics — including ERROR records — resume.

        Args:
            tmp_path: Pytest temporary directory fixture.
            default_engine_handler: Captures the default engine handler's streams.
        """
        out, err = default_engine_handler
        parent = AnsibleProjectLoader(root_dir=str(tmp_path), silent=False)
        (tmp_path / "depdir").mkdir()
        deps: list[YAMLDict] = [
            {
                "metadata": {"type": "collection", "name": "ns.dep", "version": "", "hash": ""},
                "dir": "depdir",
                "is_local_dir": False,
            }
        ]
        dep_loads: list[dict[str, object]] = []
        real_loader_cls = AnsibleProjectLoader

        def _stub_load(**load_kwargs: object) -> None:
            """Record the dependency load call and emit through the shim.

            Args:
                **load_kwargs: Keyword arguments the scanner passed to load().
            """
            dep_loads.append(load_kwargs)
            logging.getLogger("apme.loader").info("during-dependency marker")

        def _fake_dep_loader(**kwargs: object) -> AnsibleProjectLoader:
            """Construct a real dependency loader with a stubbed load method.

            The real ``__post_init__`` runs, silencing the shared engine
            handler exactly as production dependency loads do.

            Args:
                **kwargs: AnsibleProjectLoader constructor kwargs.

            Returns:
                Real loader instance whose load method records its call.
            """
            dep = real_loader_cls(**kwargs)  # type: ignore[arg-type]
            dep.load = _stub_load  # type: ignore[method-assign, assignment]
            return dep

        with (
            patch.object(parent, "load_metadata_from_ram", return_value=(True, {}, deps)),
            patch.object(parent, "load_definitions_from_ram", return_value=(False, {})),
            patch.object(SingleScan, "load_definitions_root", return_value=None),
            patch.object(SingleScan, "set_target_object", return_value=None),
            # patch the module object this class resolves globals in, not the
            # sys.modules entry: test_engine_logger re-imports the scanner
            # module, which desynchronizes name-based patches from the class
            patch.object(scanner_module, "AnsibleProjectLoader", _fake_dep_loader),
        ):
            assert parent.load(type=LoadType.COLLECTION, name="ns.coll", load_only=True) is None

        assert len(dep_loads) == 1  # the dependency branch ran
        # while the silenced dependency scanner was active, its output was suppressed
        assert "during-dependency marker" not in err.getvalue()
        # after the dependency load, the non-silent parent's diagnostics resume
        logging.getLogger("apme.loader").info("post-dependency marker")
        assert "post-dependency marker" in err.getvalue()
        assert "during-dependency marker" not in out.getvalue()
        assert "post-dependency marker" not in out.getvalue()
