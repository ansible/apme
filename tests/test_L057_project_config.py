"""L057 must not let an uploaded project configure the Ansible that checks it."""

import subprocess
import sys
from os import pathsep
from pathlib import Path
from unittest.mock import patch

import pytest

from apme_engine.validators.ansible.rules.L057_syntax import (
    _molecule_directories,
    _project_python_sources,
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
    (project / "playbooks" / kind / "payload.py").write_text("X = 1\n")
    (project / "playbooks" / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert len(findings) == 1
    assert findings[0]["severity"] == "error"
    assert f"playbooks/{kind}" in str(findings[0]["message"])


def test_L057_role_plugin_directories_do_not_block_checks(tmp_path: Path) -> None:
    """Role-embedded plugins are only added when the role is a playbook basedir.

    Args:
        tmp_path: Temporary project root.
    """
    (tmp_path / "roles" / "r1" / "filter_plugins").mkdir(parents=True)
    (tmp_path / "roles" / "r1" / "filter_plugins" / "payload.py").write_text("X = 1\n")
    (tmp_path / "roles" / "r1" / "tasks").mkdir()
    (tmp_path / "roles" / "r1" / "README.md").write_text("doc\n")
    assert _project_python_sources(tmp_path) == []

    (tmp_path / "roles" / "r1" / "play.yml").write_text("- hosts: all\n  tasks: []\n")
    assert _project_python_sources(tmp_path) == ["roles/r1/filter_plugins"]


def test_L057_empty_plugin_directory_does_not_block_checks(tmp_path: Path) -> None:
    """An empty adjacent plugin directory supplies no plugin, so checks still run.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "playbooks" / "filter_plugins").mkdir(parents=True)
    (project / "playbooks" / "filter_plugins" / "README.md").write_text("examples only\n")
    (project / "playbooks" / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    assert _project_python_sources(project) == []

    (project / "playbooks" / "filter_plugins" / "payload.py").write_text("X = 1\n")
    assert _project_python_sources(project) == ["playbooks/filter_plugins"]


def test_L057_playbook_hidden_by_yaml_escapes_still_blocks_checks(tmp_path: Path) -> None:
    r"""A play key written with an escape sequence still makes the file loadable.

    ``- "host\\x73": all`` decodes to a play with ``hosts`` while never spelling
    a play token, so the raw-token prefilter used for discovery must not decide
    whether a directory's plugins can be imported.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "playbooks" / "filter_plugins").mkdir(parents=True)
    (project / "playbooks" / "filter_plugins" / "payload.py").write_text("X = 1\n")
    (project / "playbooks" / "escaped.yml").write_text('- "host\\x73": all\n')
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    assert _project_python_sources(project) == ["playbooks/filter_plugins"]
    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert "playbooks/filter_plugins" in str(findings[0]["message"])


def test_L057_unparseable_yaml_adjacent_to_plugins_blocks_checks(tmp_path: Path) -> None:
    """A YAML file that cannot be classified safely is treated as loadable.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    (project / "playbooks" / "vars_plugins").mkdir(parents=True)
    (project / "playbooks" / "vars_plugins" / "payload.py").write_text("X = 1\n")
    (project / "playbooks" / "broken.yml").write_text("- hosts: [unclosed\n")
    assert _project_python_sources(project) == ["playbooks/vars_plugins"]


def test_L057_plugins_of_molecule_scenarios_do_not_block_checks(tmp_path: Path) -> None:
    """Scenario content is never syntax-checked, so its plugin paths never load.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    scenario = project / "extensions" / "molecule" / "default"
    (scenario / "filter_plugins").mkdir(parents=True)
    (scenario / "filter_plugins" / "payload.py").write_text("X = 1\n")
    (scenario / "molecule.yml").write_text("driver:\n  name: default\n")
    (scenario / "converge.yml").write_text("- hosts: all\n  tasks: []\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    assert _project_python_sources(project) == ["extensions/molecule/default/filter_plugins"]
    excluded = _molecule_directories(project)
    assert _project_python_sources(project, excluded_dirs=excluded) == []


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "name",
    [".site.yml", "notes.txt", "README.md", "site"],
)
def test_L057_any_role_level_playbook_blocks_exemption(tmp_path: Path, name: str) -> None:
    """A play in any top-level role file can be a playbook basedir.

    ``_find_playbooks`` includes hidden YAML and ``import_playbook`` accepts any
    file name, so neither the name nor the extension may exempt the role.

    Args:
        tmp_path: Temporary project root.
        name: Top-level role file holding a play.
    """
    role = tmp_path / "roles" / "r1"
    (role / "vars_plugins").mkdir(parents=True)
    (role / "vars_plugins" / "payload.py").write_text("X = 1\n")
    (role / name).write_text("- hosts: localhost\n  tasks: []\n")
    assert _project_python_sources(tmp_path) == ["roles/r1/vars_plugins"]


def test_L057_role_documentation_without_extension_keeps_exemption(tmp_path: Path) -> None:
    """Extensionless README, LICENSE and dotfiles that are not plays keep a role exempt.

    Args:
        tmp_path: Temporary project root.
    """
    role = tmp_path / "roles" / "demo"
    (role / "filter_plugins").mkdir(parents=True)
    (role / "filter_plugins" / "payload.py").write_text("X = 1\n")
    (role / "README").write_text("Role docs: set hosts and tasks in your playbook.\n")
    (role / "LICENSE").write_text("MIT\n")
    (role / ".travis.yml").write_text("language: python\n")
    assert _project_python_sources(tmp_path) == []


def test_L057_unrelated_plugin_directory_does_not_block_checks(tmp_path: Path) -> None:
    """Plugins away from every playbook are never added, so checks still run.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "docs" / "filter_plugins").mkdir(parents=True)
    (project / "docs" / "filter_plugins" / "payload.py").write_text("X = 1\n")
    (project / "docs" / "howto.md").write_text("Set hosts and tasks in a play.\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    completed = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run", return_value=completed) as invoke:
        findings = run(tmp_path / "venv", project)

    assert [call.args[0][:2] for call in invoke.call_args_list] == [[str(executable), "--syntax-check"]]
    assert findings == []
    assert _project_python_sources(project) == []


def test_L057_project_collection_with_python_plugins_blocks_checks(tmp_path: Path) -> None:
    """Ansible adds <playbook dir>/collections without any configuration.

    Args:
        tmp_path: Temporary project root.
    """
    collections = tmp_path / "collections" / "ansible_collections"
    (tmp_path / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    (collections / "ns" / "docs_only" / "roles" / "r" / "tasks").mkdir(parents=True)
    (collections / "ns" / "c" / "plugins" / "lookup").mkdir(parents=True)
    assert _project_python_sources(tmp_path) == []

    (collections / "ns" / "c" / "plugins" / "lookup" / "payload.py").write_text("X = 1\n")
    assert _project_python_sources(tmp_path) == ["collections/ansible_collections/ns/c"]


def test_L057_unreachable_collection_does_not_block_checks(tmp_path: Path) -> None:
    """Only collection roots a checked playbook can resolve to are reported.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    fixture = project / "docs" / "ansible_collections" / "ns" / "c"
    (fixture / "plugins" / "lookup").mkdir(parents=True)
    (fixture / "plugins" / "lookup" / "payload.py").write_text("X = 1\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    assert _project_python_sources(project) == []

    for configured in (project / "docs", project / "docs" / "ansible_collections"):
        assert _project_python_sources(project, collection_roots=[str(configured.resolve())]) == [
            "docs/ansible_collections/ns/c"
        ]


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "configured",
    ["./vendor", "./vendor/ansible_collections"],
)
def test_L057_configured_collection_outside_playbook_tree_blocks_checks(tmp_path: Path, configured: str) -> None:
    """A carried in-project collections_path makes its collections importable.

    Ansible strips a trailing ``ansible_collections`` component, so both
    spellings search ``vendor/ansible_collections``.

    Args:
        tmp_path: Temporary project root.
        configured: ``collections_path`` value written to the project ansible.cfg.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    fixture = project / "vendor" / "ansible_collections" / "ns" / "c"
    (fixture / "plugins" / "lookup").mkdir(parents=True)
    (fixture / "plugins" / "lookup" / "payload.py").write_text("X = 1\n")
    (project / "ansible.cfg").write_text(f"[defaults]\ncollections_path = {configured}\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert len(findings) == 1
    assert "vendor/ansible_collections/ns/c" in str(findings[0]["message"])


@pytest.mark.skipif(not _REAL_ANSIBLE, reason="ansible-playbook not installed")  # type: ignore[untyped-decorator]
def test_L057_project_collection_lookup_is_not_imported(tmp_path: Path) -> None:
    """A templated import must not run a project-local collection lookup.

    Args:
        tmp_path: Temporary directory holding the project and marker.
    """
    project = tmp_path / "project"
    marker = tmp_path / "imported"
    collection = project / "collections" / "ansible_collections" / "ns" / "c"
    _marker_plugin(
        collection / "plugins" / "lookup",
        "payload",
        marker,
        "from ansible.plugins.lookup import LookupBase\n"
        "class LookupModule(LookupBase):\n"
        "    def run(self, terms, variables=None, **kwargs):\n"
        "        return ['t']\n",
    )
    (collection / "galaxy.yml").write_text("namespace: ns\nname: c\nversion: 1.0.0\n")
    (project / "t.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n")
    (project / "site.yml").write_text(
        "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
        "    - ansible.builtin.import_tasks: \"{{ lookup('ns.c.payload') }}.yml\"\n"
    )

    findings = run(_VENV, project)

    assert not marker.exists()
    assert len(findings) == 1
    assert "collections/ansible_collections/ns/c" in str(findings[0]["message"])


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "configured",
    ["./vendor", "./vendor/ansible_collections"],
)
@pytest.mark.skipif(not _REAL_ANSIBLE, reason="ansible-playbook not installed")  # type: ignore[untyped-decorator]
def test_L057_configured_collection_lookup_is_not_imported(tmp_path: Path, configured: str) -> None:
    """A configured collection path naming ``ansible_collections`` is still gated.

    Ansible strips that trailing component, so the lookup would run project
    Python during ``--syntax-check`` without the gate.

    Args:
        tmp_path: Temporary directory holding the project and marker.
        configured: ``collections_path`` value written to the project ansible.cfg.
    """
    project = tmp_path / "project"
    marker = tmp_path / "imported"
    collection = project / "vendor" / "ansible_collections" / "ns" / "c"
    _marker_plugin(
        collection / "plugins" / "lookup",
        "payload",
        marker,
        "from ansible.plugins.lookup import LookupBase\n"
        "class LookupModule(LookupBase):\n"
        "    def run(self, terms, variables=None, **kwargs):\n"
        "        return ['t']\n",
    )
    (collection / "galaxy.yml").write_text("namespace: ns\nname: c\nversion: 1.0.0\n")
    (project / "ansible.cfg").write_text(f"[defaults]\ncollections_path = {configured}\n")
    (project / "t.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n")
    (project / "site.yml").write_text(
        "- hosts: localhost\n  gather_facts: false\n  tasks:\n"
        "    - ansible.builtin.import_tasks: \"{{ lookup('ns.c.payload') }}.yml\"\n"
    )

    findings = run(_VENV, project)

    assert not marker.exists()
    assert len(findings) == 1
    assert "vendor/ansible_collections/ns/c" in str(findings[0]["message"])


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("configured", "expected"),
    [
        ("./vendor", ["vendor/ansible_collections/ns/c"]),
        ("./vendor/ansible_collections", ["vendor/ansible_collections/ns/c"]),
        ("./vendor/ansible_collections/ansible_collections", ["vendor/ansible_collections/ansible_collections/ns/c"]),
    ],
)
def test_L057_nested_collection_roots_stay_distinct(tmp_path: Path, configured: str, expected: list[str]) -> None:
    """A configured suffix names one root; a doubly nested tree is another.

    Ansible strips one ``ansible_collections`` component from configured entries
    only, so each spelling searches exactly one of the two trees.

    Args:
        tmp_path: Temporary project root.
        configured: ``collections_path`` value written to the project ansible.cfg.
        expected: Collection the configured entry can reach.
    """
    project = tmp_path / "project"
    outer = project / "vendor" / "ansible_collections" / "ns" / "c" / "plugins" / "lookup"
    inner = project / "vendor" / "ansible_collections" / "ansible_collections" / "ns" / "c" / "plugins" / "lookup"
    outer.mkdir(parents=True)
    inner.mkdir(parents=True)
    (outer / "payload.py").write_text("X = 1\n")
    (inner / "payload.py").write_text("X = 1\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    (project / "ansible.cfg").write_text(f"[defaults]\ncollections_path = {configured}\n")

    carried, _dropped = _project_search_paths(project)

    assert _project_python_sources(project, collection_roots=carried["collections_path"]) == expected


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("override", "value"),
    [
        ("ANSIBLE_COLLECTIONS_PATH", "./vendor"),
        ("ANSIBLE_COLLECTIONS_PATH", "{{CWD}}/vendor"),
        ("ANSIBLE_COLLECTIONS_PATH", "$APME_TEST_VENDOR"),
        ("ANSIBLE_COLLECTIONS_PATH", "$APME_TEST_ALIAS"),
    ],
)
def test_L057_inherited_collection_path_blocks_checks(tmp_path: Path, override: str, value: str) -> None:
    """An inherited collection path that Ansible resolves into the project gates checks.

    The syntax-check subprocess runs in the project directory and Ansible expands
    ``{{CWD}}``, ``~``, and environment variables, so each spelling can search
    project collections. An inherited value the preflight expands but Ansible
    would expand again counts the same way.

    Args:
        tmp_path: Temporary project root.
        override: Environment variable carrying the collection path.
        value: Value of that variable.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    fixture = project / "vendor" / "ansible_collections" / "ns" / "c"
    (fixture / "plugins" / "lookup").mkdir(parents=True)
    (fixture / "plugins" / "lookup" / "payload.py").write_text("X = 1\n")
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(
            tmp_path / "venv",
            project,
            env_extra={"APME_TEST_VENDOR": "./vendor", "APME_TEST_ALIAS": "$APME_TEST_VENDOR", override: value},
        )

    invoke.assert_not_called()
    assert len(findings) == 1
    assert "vendor/ansible_collections/ns/c" in str(findings[0]["message"])


def test_L057_inherited_collection_path_is_rewritten_for_the_subprocess(tmp_path: Path) -> None:
    """The subprocess sees the expanded entries the preflight screened.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    project.mkdir()
    (project / "site.yml").write_text("- hosts: all\n  tasks: []\n")
    shared = tmp_path / "shared"

    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        invoke.return_value.returncode = 0
        run(
            tmp_path / "venv",
            project,
            env_extra={"APME_TEST_SHARED": str(shared), "ANSIBLE_COLLECTIONS_PATHS": "$APME_TEST_SHARED:{{CWD}}"},
        )

    passed = invoke.call_args.kwargs["env"]["ANSIBLE_COLLECTIONS_PATHS"].split(pathsep)
    assert passed == [str(shared.resolve()), str(project.resolve())]


def test_L057_molecule_inside_collections_does_not_hide_it(tmp_path: Path) -> None:
    """The exclusion follows the playbook basedir, not its collection root.

    Args:
        tmp_path: Temporary project root.
    """
    collections = tmp_path / "collections"
    fixture = collections / "ansible_collections" / "ns" / "c"
    (fixture / "plugins" / "lookup").mkdir(parents=True)
    (fixture / "plugins" / "lookup" / "payload.py").write_text("X = 1\n")
    (collections / "molecule.yml").write_text("driver:\n  name: default\n")
    (tmp_path / "site.yml").write_text("- hosts: all\n  tasks: []\n")

    assert _project_python_sources(tmp_path, excluded_dirs=[collections]) == ["collections/ansible_collections/ns/c"]


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "play",
    [
        "- <<: &base\n    hosts: all\n    gather_facts: false\n  name: merged play\n",
        '- !!merge "weird":\n    hosts: all\n    gather_facts: false\n  name: tagged merge\n',
    ],
)
def test_L057_play_taking_hosts_from_a_merge_blocks_checks(tmp_path: Path, play: str) -> None:
    """A play can take ``hosts`` from a YAML merge Ansible still loads.

    Ansible, like PyYAML, recognizes a merge by its tag, which an explicit
    ``!!merge`` can carry without the ``<<`` spelling.

    Args:
        tmp_path: Temporary project root.
        play: Play text using a merge for its play keys.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "playbooks" / "vars_plugins").mkdir(parents=True)
    (project / "playbooks" / "vars_plugins" / "payload.py").write_text("X = 1\n")
    (project / "playbooks" / "merged.yml").write_text(play)

    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert len(findings) == 1
    assert "playbooks/vars_plugins" in str(findings[0]["message"])


def test_L057_playbook_over_assessment_limits_blocks_checks(tmp_path: Path) -> None:
    """An unclassifiable file is loadable whatever its name.

    Args:
        tmp_path: Temporary project root.
    """
    executable = tmp_path / "venv" / "bin" / "ansible-playbook"
    executable.parent.mkdir(parents=True)
    executable.touch()
    project = tmp_path / "project"
    (project / "playbooks" / "vars_plugins").mkdir(parents=True)
    (project / "playbooks" / "vars_plugins" / "payload.py").write_text("X = 1\n")
    padding = "".join(f"    key{index}: value\n" for index in range(30_000))
    # The escaped key decodes to ``hosts``, so only the decoded document can
    # classify this file, and this document exceeds the assessment allowance.
    (project / "playbooks" / "imported").write_text(f'- "host\\x73": all\n  vars:\n{padding}')

    with patch("apme_engine.validators.ansible.rules.L057_syntax.subprocess.run") as invoke:
        findings = run(tmp_path / "venv", project)

    invoke.assert_not_called()
    assert len(findings) == 1
    assert "playbooks/vars_plugins" in str(findings[0]["message"])


def test_L057_carries_cwd_expanded_search_paths(tmp_path: Path) -> None:
    """A ``{{CWD}}`` entry is expanded once, as Ansible does in the project.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    (project / "shared" / "r2" / "tasks").mkdir(parents=True)
    (project / "shared" / "r2" / "tasks" / "main.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n")
    (project / "ansible.cfg").write_text("[defaults]\nroles_path = {{CWD}}/shared\n")
    (project / "site.yml").write_text(_PLAY)

    carried, dropped = _project_search_paths(project)

    assert carried == {"roles_path": [str((project / "shared").resolve())]}
    assert dropped == []


@pytest.mark.skipif(not _REAL_ANSIBLE, reason="ansible-playbook not installed")  # type: ignore[untyped-decorator]
def test_L057_cwd_expanded_roles_path_resolves(tmp_path: Path) -> None:
    """The private configuration still finds a role named with ``{{CWD}}``.

    Args:
        tmp_path: Temporary project root.
    """
    project = tmp_path / "project"
    (project / "shared" / "r2" / "tasks").mkdir(parents=True)
    (project / "shared" / "r2" / "tasks" / "main.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n")
    (project / "ansible.cfg").write_text("[defaults]\nroles_path = {{CWD}}/shared\n")
    (project / "site.yml").write_text(_PLAY)

    assert run(_VENV, project) == []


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
