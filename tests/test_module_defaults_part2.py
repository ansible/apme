"""Module defaults resolution, invocation isolation, and argspec regressions."""

from __future__ import annotations

import subprocess
import sys
import sysconfig
import venv
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from apme_engine.validators.ansible.module_defaults import resolve_module_defaults


def _task(
    layers: list[object],
    *,
    module: str = "ansible.builtin.file",
    arguments: dict[str, object] | None = None,
    key: str = "task#defaults",
) -> dict[str, object]:
    """Build a source-attributed task with one ordered invocation context.

    Args:
        layers: Raw root-to-task defaults layers.
        module: Authored module or action name.
        arguments: Explicit task arguments.
        key: Stable source task identity.

    Returns:
        A task accepted by the shared resolver and both argspec rules.
    """
    return {
        "key": key,
        "file": "playbooks/site.yml",
        "line": [12, 15],
        "module": module,
        "module_options": dict(arguments or {}),
        "module_defaults_contexts": [layers],
    }


def _arguments(task: dict[str, object]) -> dict[str, object]:
    """Read prepared arguments while rejecting malformed helper output.

    Args:
        task: Prepared task payload.

    Returns:
        The effective argument mapping.
    """
    arguments = task["module_options"]
    assert isinstance(arguments, dict)
    return cast(dict[str, object], arguments)


def _write_collection(site: Path, namespace: str, name: str, runtime: str) -> None:
    """Install inert module/action candidates and runtime metadata in a test venv.

    Args:
        site: Temporary venv's installed site-packages directory.
        namespace: Collection namespace.
        name: Collection name.
        runtime: Literal runtime metadata, including action groups and redirects.
    """
    root = site / "ansible_collections" / namespace / name
    metadata = root / "meta/runtime.yml"
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text(runtime, encoding="utf-8")
    for relative in ("plugins/modules/sample.py", "plugins/action/action_only.py"):
        candidate = root / relative
        candidate.parent.mkdir(parents=True, exist_ok=True)
        candidate.write_text(
            "raise AssertionError('Defaults resolution must never execute plugin code')\n", encoding="utf-8"
        )


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def runtime_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide real Ansible plus synthetic collections under an installed root.

    Args:
        tmp_path_factory: Factory for a module-scoped temporary environment.

    Returns:
        Venv root suitable for the resolver's isolated subprocess.
    """
    root = cast(Path, tmp_path_factory.mktemp("module-defaults-runtime")) / "venv"
    venv.EnvBuilder(system_site_packages=True, with_pip=False, symlinks=True).create(root)
    site = root / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    # Reuse installed Ansible/dependencies, without exposing the project root.
    (site / "installed-test-runtime.pth").write_text(sysconfig.get_path("purelib") + "\n", encoding="utf-8")
    _write_collection(
        site,
        "review",
        "defaults",
        "plugin_routing:\n"
        "  modules:\n"
        "    old_sample:\n"
        "      redirect: review.defaults.sample\n"
        "action_groups:\n"
        "  first:\n"
        "    - sample\n"
        "  second:\n"
        "    - review.defaults.old_sample\n"
        "  nested:\n"
        "    - metadata:\n"
        "        extend_group: [first, review.defaults.second]\n"
        "  action_group:\n"
        "    - action_only\n",
    )
    _write_collection(site, "amazon", "aws", "action_groups:\n  aws:\n    - sample\n")
    return root


def test_project_configuration_and_plugin_paths_cannot_override_installed_resolution(
    runtime_venv: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Project environment overrides cannot contribute defaults metadata or code.

    Args:
        runtime_venv: Installed synthetic collection runtime.
        tmp_path: Untrusted project containing a config and shadow collection.
        monkeypatch: Changes the parent process cwd and hostile environment.
    """
    project = tmp_path / "project"
    project.mkdir()
    library = project / "library"
    library.mkdir()
    marker = project / "plugin-executed"
    (library / "file.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\nraise RuntimeError('untrusted module')\n",
        encoding="utf-8",
    )
    config = project / "ansible.cfg"
    config.write_text(f"[defaults]\nlibrary = {library}\ncollections_path = {project}\n", encoding="utf-8")
    _write_collection(project, "review", "defaults", "action_groups:\n  first: []\n")
    hostile = {
        "ANSIBLE_CONFIG": str(config),
        "ANSIBLE_LIBRARY": str(library),
        "ANSIBLE_ACTION_PLUGINS": str(library),
        "ANSIBLE_COLLECTIONS_PATH": str(project),
        "ANSIBLE_COLLECTIONS_PATHS": str(project),
        "ANSIBLE_COLLECTIONS_SCAN_SYS_PATH": "False",
        "PYTHONPATH": str(project),
        "HOME": str(project),
        "ANSIBLE_HOME": str(project),
    }
    monkeypatch.chdir(project)
    for name, value in hostile.items():
        monkeypatch.setenv(name, value)
    result = resolve_module_defaults(
        [_task([{"group/review.defaults.first": {"region": "installed"}}], module="review.defaults.sample")],
        runtime_venv,
        env_extra=hostile,
    )
    assert result.violations == []
    assert [_arguments(task) for task in result.tasks] == [{"region": "installed"}]
    assert not marker.exists()


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "failure", ["timeout", "invalid-json", "nonzero", "short-response"]
)
def test_runtime_failure_produces_explicit_coverage_warning(runtime_venv: Path, failure: str) -> None:
    """Resolver failure cannot produce apparently clean prepared arguments.

    Args:
        runtime_venv: Existing runtime executable, bypassed by the mock.
        failure: Representative timeout, invalid response, or process failure.
    """
    process = subprocess.CompletedProcess(["python"], 1 if failure == "nonzero" else 0, "[]", "")
    if failure == "invalid-json":
        process.stdout = "not JSON"
    with patch("subprocess.run") as execute:
        if failure == "timeout":
            execute.side_effect = subprocess.TimeoutExpired("python", 30)
        else:
            execute.return_value = process
        result = resolve_module_defaults([_task([{"file": {"owner": "root"}}])], runtime_venv)
    assert result.tasks == []
    assert len(result.violations) == 1
    assert result.violations[0]["rule_id"] == "L058"
    assert result.violations[0]["severity"] == "warning"
    assert result.violations[0]["remediation_class"] == "manual-review"


@pytest.mark.parametrize("choices,invalid", [(["present", "absent"], True), (["yes"], False), (["yes", "true"], True)])  # type: ignore[untyped-decorator]
def test_boolean_choice_remapping_requires_unique_match(choices: list[str], invalid: bool) -> None:
    """Only a unique allowed boolean spelling is remapped by Ansible.

    Args:
        choices: Allowed scalar choices.
        invalid: Whether the stringified boolean is invalid.
    """
    from apme_engine.validators.ansible.module_defaults import has_invalid_choice

    assert has_invalid_choice("True", choices, "str") is invalid
    assert has_invalid_choice(["True"], ["yes"], "list", "str")
