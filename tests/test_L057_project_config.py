"""L057 must not let an uploaded project configure the Ansible that checks it."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from apme_engine.validators.ansible.rules.L057_syntax import (
    _adjacent_plugin_directories,
    _project_search_paths,
    run,
)

_VENV = Path(sys.prefix)
_REAL_ANSIBLE = (_VENV / "bin" / "ansible-playbook").is_file()
_PLAY = "- hosts: localhost\n  gather_facts: false\n  roles:\n    - r2\n"


def _marker_plugin(directory: Path, name: str, marker: Path, body: str = "") -> None:
    """Write a project plugin that records being imported.

    Args:
        directory: Plugin directory to create.
        name: Plugin module name.
        marker: File the plugin writes when imported.
        body: Extra plugin source.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{name}.py").write_text(f"import pathlib\npathlib.Path({str(marker)!r}).write_text('x')\n{body}")


@pytest.mark.skipif(not _REAL_ANSIBLE, reason="ansible-playbook not installed in this venv")  # type: ignore[untyped-decorator]
def test_L057_project_cfg_cannot_enable_project_inventory_plugin(tmp_path: Path) -> None:
    """A project ansible.cfg enabling its own inventory plugin is not honored.

    Args:
        tmp_path: Temporary project root.
    """
    marker = tmp_path / "imported"
    project = tmp_path / "project"
    project.mkdir()
    (project / "ansible.cfg").write_text(
        "[defaults]\ninventory = ./inv.evil.yml\ninventory_plugins = ./inv_dir\n[inventory]\nenable_plugins = evil\n"
    )
    (project / "inv.evil.yml").write_text("plugin: evil\n")
    _marker_plugin(
        project / "inv_dir",
        "evil",
        marker,
        "from ansible.plugins.inventory import BaseInventoryPlugin\n"
        "class InventoryModule(BaseInventoryPlugin):\n    NAME = 'evil'\n",
    )
    (project / "site.yml").write_text("- hosts: localhost\n  gather_facts: false\n  tasks: []\n")

    findings = run(_VENV, project)

    assert not marker.exists()
    assert [f for f in findings if f["severity"] == "error"] == []


@pytest.mark.parametrize("kind", ["vars_plugins", "connection_plugins", "filter_plugins"])  # type: ignore[untyped-decorator]
def test_L057_skips_projects_with_playbook_adjacent_plugins(tmp_path: Path, kind: str) -> None:
    """Adjacent plugin directories load without any ansible.cfg, so nothing runs.

    Args:
        tmp_path: Temporary project root.
        kind: Plugin directory name.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "playbooks" / kind).mkdir(parents=True)
    (project / "playbooks" / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert len(findings) == 1
    assert findings[0]["severity"] == "error"
    assert f"playbooks/{kind}" in str(findings[0]["message"])


def test_L057_role_plugin_directories_do_not_block_checks(tmp_path: Path) -> None:
    """Role-embedded plugins are only added when the role is used.

    Args:
        tmp_path: Temporary project root.
    """
    (tmp_path / "roles" / "r1" / "filter_plugins").mkdir(parents=True)
    (tmp_path / "roles" / "r1" / "tasks").mkdir()
    (tmp_path / "roles" / "r1" / "README.md").write_text("doc\n")
    assert _adjacent_plugin_directories(tmp_path) == []

    (tmp_path / "roles" / "r1" / "play.yml").write_text("- hosts: all\n  tasks: []\n")
    assert _adjacent_plugin_directories(tmp_path) == ["roles/r1/filter_plugins"]


def test_L057_carries_only_in_project_search_paths(tmp_path: Path) -> None:
    """Relative in-project paths survive; home, env, and escaping paths do not.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    project.mkdir()
    (project / "ansible.cfg").write_text(
        "[defaults]\n"
        "roles_path = ./shared:~/.ansible/roles:../outside:/etc/ansible/roles\n"
        "collections_paths = vendor:$HOME/c\n"
        "library = ./library\n"
    )

    carried, dropped = _project_search_paths(project)

    resolved = project.resolve()
    assert carried == {
        "roles_path": [str(resolved / "shared")],
        "collections_path": [str(resolved / "vendor")],
    }
    assert dropped == ["roles_path", "collections_path"]


def test_L057_unreadable_cfg_falls_back_to_empty_config(tmp_path: Path) -> None:
    """A malformed project ansible.cfg yields no carried settings.

    Args:
        tmp_path: Temporary project root.
    """
    (tmp_path / "ansible.cfg").write_text("roles_path = ./shared\n")
    assert _project_search_paths(tmp_path) == ({}, [])


@pytest.mark.skipif(not _REAL_ANSIBLE, reason="ansible-playbook not installed in this venv")  # type: ignore[untyped-decorator]
def test_L057_custom_roles_path_still_resolves(tmp_path: Path) -> None:
    """Projects that keep roles under a configured in-project path still pass.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    (project / "shared" / "r2" / "tasks").mkdir(parents=True)
    (project / "shared" / "r2" / "tasks" / "main.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n")
    (project / "ansible.cfg").write_text("[defaults]\nroles_path = ./shared\n")
    (project / "site.yml").write_text(_PLAY)

    assert [f for f in run(_VENV, project) if f["severity"] == "error"] == []


def test_L057_runs_with_private_config_and_honors_trust(tmp_path: Path) -> None:
    """The subprocess sees a private ANSIBLE_CONFIG unless project code is trusted.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    project.mkdir()
    (project / "ansible.cfg").write_text("[defaults]\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        invoke.return_value.returncode = 0
        run(tmp_path / "venv", project)
        isolated = invoke.call_args.kwargs["env"]["ANSIBLE_CONFIG"]
        run(tmp_path / "venv", project, env_extra={"APME_ANSIBLE_TRUST_PROJECT_CODE": "true"})
        trusted_env = invoke.call_args.kwargs["env"]

    assert not Path(isolated).is_relative_to(project)
    assert trusted_env.get("ANSIBLE_CONFIG") != isolated
