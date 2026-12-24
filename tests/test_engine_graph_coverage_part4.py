"""Unit tests for engine graph/model modules.

Covers finder, parser, utils, yaml_utils, scan_state, graph_opa_payload, model_loader, models.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from apme_engine.engine.models import (
    Collection,
    Role,
)


def _write(tmp_path: Path, name: str, content: str) -> str:
    """Write content to a file under tmp_path.

    Args:
        tmp_path: Pytest temporary directory fixture.
        name: Relative file name to create.
        content: Text content to write.

    Returns:
        Absolute path string of the written file.

    """
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return str(p)


PLAYBOOK_YAML = (
    "---\n- name: Test play\n  hosts: localhost\n"
    "  tasks:\n    - name: Hi\n      ansible.builtin.debug:\n        msg: hello\n"
)
TASKFILE_YAML = "---\n- name: Copy\n  ansible.builtin.copy:\n    src: a\n    dest: /tmp/a\n"


class TestModelLoaderExtra:
    """Tests for model_loader pure branches."""

    def test_load_inventory_types(self, tmp_path: Path) -> None:
        """Inventory group/host/unknown and json/ini.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_inventories, load_inventory

        gv = tmp_path / "group_vars" / "all.yml"
        gv.parent.mkdir(parents=True)
        gv.write_text("a: 1\n")
        hv = tmp_path / "host_vars" / "h1.yml"
        hv.parent.mkdir(parents=True)
        hv.write_text("b: 2\n")
        assert load_inventory(str(gv), basedir=str(tmp_path)).inventory_type == "group_vars"
        assert load_inventory(str(hv), basedir=str(tmp_path)).inventory_type == "host_vars"
        jf = tmp_path / "group_vars" / "j.json"
        jf.write_text('{"k": 1}')
        assert load_inventory(str(jf), basedir=str(tmp_path)).variables == {"k": 1}
        ini = tmp_path / "group_vars" / "plain"
        ini.write_text("[g]\nh\n")
        assert load_inventory(str(ini), basedir=str(tmp_path)) is not None
        bad = tmp_path / "group_vars" / "bad.yml"
        bad.write_text("{{{")
        assert load_inventory(str(bad), basedir=str(tmp_path)) is not None
        badj = tmp_path / "group_vars" / "bad.json"
        badj.write_text("{bad")
        assert load_inventory(str(badj), basedir=str(tmp_path)) is not None
        with pytest.raises(ValueError, match="file not found"):
            load_inventory("missing-xyz", basedir=str(tmp_path))
        assert load_inventories(str(tmp_path / "missing")) == []
        assert load_inventories(str(tmp_path))

    def test_load_file_branches(self, tmp_path: Path) -> None:
        """Vault, bad yaml, missing, role/collection keys.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_file, load_files

        f = load_file(path="x.yml", body="$ANSIBLE_VAULT;1.1\nx", read=False)
        assert f.encrypted is True
        f2 = load_file(path="x.yml", body=": bad: [", read=False)
        assert isinstance(f2.body, str)
        f3 = load_file(path="missing.yml", basedir=str(tmp_path))
        assert "not found" in f3.error.lower() or f3.body == ""
        _f4 = load_file(path="d.yml", basedir=str(tmp_path), role_name="r", collection_name="c")
        assert True  # original `f4.role == "" or f4.collection == "" or True` is always True
        p = tmp_path / "v.yml"
        p.write_text("a: 1\n")
        f5 = load_file(path="v.yml", basedir=str(tmp_path), role_name="myrole", collection_name="mycol")
        assert f5.role == "myrole"
        assert load_files(str(tmp_path), yaml_label_list=None) == []
        assert (
            load_files(
                str(tmp_path), yaml_label_list=[("", "", None), ("a.yml", "", None), ("a.yml", "playbook", None)]
            )
            == []
        )
        out = load_files(str(tmp_path), yaml_label_list=[("v.yml", "others", None)], load_children=False)
        assert out == ["v.yml"]

    def test_load_play_errors(self) -> None:
        """Play validation errors and option branches."""
        from apme_engine.engine.model_loader import load_play
        from apme_engine.engine.models import PlaybookFormatError

        with pytest.raises(ValueError, match="play block dict is required"):
            load_play(path="p.yml", index=0, play_block_dict=None)  # type: ignore[arg-type]
        with pytest.raises(PlaybookFormatError):
            load_play(path="p.yml", index=0, play_block_dict=["x"])  # type: ignore[arg-type]
        with pytest.raises(PlaybookFormatError):
            load_play(path="p.yml", index=0, play_block_dict={"name": "x"})
        # vars non-dict skipped, vars_files/module_defaults/import branches
        play = load_play(
            path="p.yml",
            index=0,
            play_block_dict={
                "hosts": "all",
                "vars": ["bad"],
                "vars_files": "bad",
                "module_defaults": "bad",
                "import_playbook": 123,
                "roles": "bad",
                "pre_tasks": "bad",
                "tasks": [{"name": "t", "ansible.builtin.debug": {"msg": "hi"}}],
                "handlers": [{"name": "h", "ansible.builtin.debug": {"msg": "hi"}}],
            },
            yaml_lines="",
        )
        assert play is not None
        play2 = load_play(
            path="p.yml",
            index=0,
            play_block_dict={
                "hosts": "all",
                "vars": {"a": 1},
                "vars_files": ["v.yml"],
                "module_defaults": {"d": 1},
                "import_playbook": "other.yml",
                "roles": ["myrole", {"role": "r2"}],
            },
            yaml_lines="",
        )
        assert play2.import_playbook == "other.yml"
        assert play2.variables == {"a": 1}

    def test_load_roleinplay_name_option(self) -> None:
        """Name popped from options when empty."""
        from apme_engine.engine.model_loader import load_roleinplay

        rip = load_roleinplay(
            name="", options={"name": "myrole"}, defined_in="/base/pb.yml", role_index=0, play_index=0, basedir="/base"
        )
        assert rip.name == "myrole"
        assert rip.defined_in == "pb.yml"

    def test_load_playbook_errors(self, tmp_path: Path) -> None:
        """Playbook file errors and bad yaml.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_playbook
        from apme_engine.engine.models import PlaybookFormatError

        with pytest.raises(ValueError, match="file not found"):
            load_playbook(path="missing.yml", basedir=str(tmp_path))
        _f = _write(tmp_path, "t.txt", "hi")
        with pytest.raises(ValueError, match="file not found"):
            load_playbook(path="t.txt", basedir="/nonexistent-base-xyz")
        # yaml_str bad with skip False raises
        with pytest.raises(PlaybookFormatError):
            load_playbook(yaml_str="{{{ bad", skip_playbook_format_error=False)
        # file bad yaml skipped
        _bf = _write(tmp_path, "bad.yml", "{{{ bad")
        pb = load_playbook(path="bad.yml", basedir=str(tmp_path))
        assert pb is not None
        with pytest.raises(PlaybookFormatError):
            load_playbook(path="bad.yml", basedir=str(tmp_path), skip_playbook_format_error=False)
        with pytest.raises(PlaybookFormatError):
            load_playbook(yaml_str="key: value\n", skip_playbook_format_error=False)

    def test_load_module_branches(self, tmp_path: Path) -> None:
        """Module loading with docs, plugins path, errors.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_module

        with pytest.raises(ValueError, match="require module"):
            load_module("", basedir=str(tmp_path))
        with pytest.raises(ValueError, match="not found"):
            load_module("missing.py", basedir=str(tmp_path))
        mod = tmp_path / "mymod.py"
        mod.write_text(
            'DOCUMENTATION = """---\noptions:\n  src:\n    type: str\n    required: true\n    description: x\n"""\n'
        )
        m = load_module(str(mod), collection_name="ns.col", basedir="", use_ansible_doc=False)
        assert m.fqcn == "ns.col.mymod"
        assert any(a.name == "src" for a in m.arguments)
        plug = tmp_path / "plugins" / "modules" / "sub" / "deep.py"
        plug.parent.mkdir(parents=True)
        plug.write_text('DOCUMENTATION = """---\noptions: {}\n"""\n')
        m2 = load_module(str(plug), collection_name="ns.col", basedir=str(tmp_path), use_ansible_doc=False)
        assert "deep" in m2.name
        m3 = load_module(str(mod), role_name="myrole", basedir="", use_ansible_doc=False)
        assert m3.role == "myrole"
        # ansible-doc specs path
        m4 = load_module(
            str(mod),
            collection_name="ns.col",
            basedir="",
            use_ansible_doc=True,
            module_specs={"ns.col.mymod": {"doc": "---\noptions:\n  p:\n    type: int\n", "examples": "ex"}},
        )
        assert m4.examples == "ex"
        m5 = load_module(
            str(mod),
            collection_name="ns.col",
            basedir="",
            use_ansible_doc=True,
            module_specs=cast(dict[str, dict[str, object]], {"ns.col.mymod": "bad"}),
        )
        assert m5.documentation == ""

    def test_load_builtin_and_modules(self, tmp_path: Path) -> None:
        """Builtin cache and module discovery.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_builtin_modules, load_modules

        b1 = load_builtin_modules()
        b2 = load_builtin_modules()
        assert b1 is b2
        assert load_modules("", basedir="") == []
        assert load_modules(str(tmp_path / "missing")) == []
        lib = tmp_path / "library"
        lib.mkdir()
        (lib / "m.py").write_text('DOCUMENTATION = "x"\n')
        assert load_modules(str(tmp_path), basedir=str(tmp_path), use_ansible_doc=False)
        assert load_modules(str(tmp_path), basedir=str(tmp_path), use_ansible_doc=False, load_children=False)

    def test_load_task_string_opts(self) -> None:
        """String module options parsed into dict; role/taskfile refs."""
        from apme_engine.engine.model_loader import load_task

        t = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "u", "ansible.builtin.ufw": "port=80 proto=tcp"},
            yaml_lines="- name: u\n  ansible.builtin.ufw: port=80 proto=tcp\n",
        )
        assert isinstance(t.module_options, dict)
        t_quoted = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "q", "ansible.builtin.debug": "var='play_hosts'"},
            yaml_lines="- name: q\n  ansible.builtin.debug: var='play_hosts'\n",
        )
        assert t_quoted.module_options == {"var": "play_hosts"}
        t_mapping = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "q", "ansible.builtin.debug": {"var": "'play_hosts'"}},
            yaml_lines="- name: q\n  ansible.builtin.debug:\n    var: \"'play_hosts'\"\n",
        )
        assert t_mapping.module_options == {"var": "'play_hosts'"}
        t2 = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"ansible.builtin.import_role": {"name": "myrole"}},
            yaml_lines="- ansible.builtin.import_role:\n    name: myrole\n",
        )
        assert t2.executable == "myrole"
        t3 = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"ansible.builtin.include_tasks": {"file": "inc.yml"}},
            yaml_lines="- ansible.builtin.include_tasks:\n    file: inc.yml\n",
        )
        assert t3.executable == "inc.yml"
        t4 = load_task(
            path="t.yml",
            index=0,
            task_block_dict={
                "name": "s",
                "ansible.builtin.set_fact": {"k": "v"},
                "register": "r",
                "loop": ["a"],
                "vars": {"x": 1},
                "module_defaults": {"m": 1},
            },
            yaml_lines="- name: s\n  ansible.builtin.set_fact:\n    k: v\n",
        )
        assert t4.set_facts == {"k": "v"}
        assert "r" in t4.registered_variables
        with pytest.raises(ValueError, match="task block dict is required"):
            load_task(
                path="t.yml",
                index=0,
                task_block_dict=None,  # type: ignore[arg-type]
                yaml_lines="- name: x\n  ansible.builtin.debug:\n    msg: hi\n",
            )
        with pytest.raises(Exception, match="not a dict"):
            load_task(
                path="t.yml",
                index=0,
                task_block_dict=["x"],  # type: ignore[arg-type]
                yaml_lines="- name: x\n  ansible.builtin.debug:\n    msg: hi\n",
            )

    def test_load_task_string_opts_quoted_spaces(self) -> None:
        """String module options keep quoted values containing spaces whole."""
        from apme_engine.engine.model_loader import load_task

        t = load_task(
            path="t.yml",
            index=0,
            task_block_dict={
                "name": "a",
                "ansible.builtin.assert": "that='inventory_hostname in play_hosts'",
            },
            yaml_lines="- name: a\n  ansible.builtin.assert: that='inventory_hostname in play_hosts'\n",
        )
        assert t.module_options == {"that": "inventory_hostname in play_hosts"}
        t_debug = load_task(
            path="t.yml",
            index=0,
            task_block_dict={
                "name": "d",
                "ansible.builtin.debug": "var='inventory_hostname in play_hosts'",
            },
            yaml_lines="- name: d\n  ansible.builtin.debug: var='inventory_hostname in play_hosts'\n",
        )
        assert t_debug.module_options == {"var": "inventory_hostname in play_hosts"}
        t_unspaced = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "u", "ansible.builtin.debug": "var='play_hosts'"},
            yaml_lines="- name: u\n  ansible.builtin.debug: var='play_hosts'\n",
        )
        assert t_unspaced.module_options == {"var": "play_hosts"}

    def test_load_task_string_opts_nested_jinja_and_trailing_text(self) -> None:
        """String options keep nested-brace Jinja and trailing free-form text.

        Returns:
            None
        """
        from apme_engine.engine.model_loader import load_task

        expr = "{{ {'outer': {}} | combine({'hosts': play_hosts}) }}"
        t_braces = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "b", "ansible.builtin.debug": f"msg={expr} verbosity=1"},
            yaml_lines=f"- name: b\n  ansible.builtin.debug: 'msg={expr} verbosity=1'\n",
        )
        assert t_braces.module_options == {"msg": expr, "verbosity": "1"}

        statement = "{% set m = {'outer': {}} %}{{ play_hosts }}"
        t_statement = load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "s", "ansible.builtin.debug": f"msg={statement} verbosity=1"},
            yaml_lines=f"- name: s\n  ansible.builtin.debug: 'msg={statement} verbosity=1'\n",
        )
        assert t_statement.module_options == {"msg": statement, "verbosity": "1"}

        t_trailing = load_task(
            path="t.yml",
            index=0,
            task_block_dict={
                "name": "c",
                "ansible.builtin.command": "chdir=/tmp echo {{ play_hosts }}",
            },
            yaml_lines="- name: c\n  ansible.builtin.command: chdir=/tmp echo {{ play_hosts }}\n",
        )
        assert t_trailing.module_options == {
            "chdir": "/tmp",
            "_raw_params": "echo {{ play_hosts }}",
        }

        t_script = load_task(
            path="t.yml",
            index=0,
            task_block_dict={
                "name": "sh",
                "ansible.builtin.shell": "count=0\necho {{ play_hosts }}\n",
            },
            yaml_lines="- name: sh\n  ansible.builtin.shell: |\n    count=0\n    echo {{ play_hosts }}\n",
        )
        assert t_script.module_options == {
            "count": "0",
            "_raw_params": "echo {{ play_hosts }}",
        }

    def test_load_taskfile_errors(self, tmp_path: Path) -> None:
        """Taskfile missing/ext and TaskFormat skip/raise.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_taskfile
        from apme_engine.engine.models import TaskFormatError

        with pytest.raises(ValueError, match="file not found"):
            load_taskfile(path="missing.yml", basedir=str(tmp_path))
        f = _write(tmp_path, "x.txt", "hi")
        assert f
        with pytest.raises(ValueError, match=".yml"):
            load_taskfile(path="x.txt", basedir=str(tmp_path))
        tf = load_taskfile(path="t.yml", yaml_str="---\n{{{ bad")
        assert tf is not None
        with pytest.raises(TaskFormatError):
            load_taskfile(path="t.yml", yaml_str="---\n- just_a_string\n", skip_task_format_error=False)

    def test_load_taskfiles_and_roles_helpers(self, tmp_path: Path) -> None:
        """Taskfiles/roles/requirements/installed helpers.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import (
            find_playbook_role_module,
            load_installed_collections,
            load_installed_roles,
            load_requirements,
            load_roles,
            load_taskfiles,
        )

        assert load_taskfiles(str(tmp_path / "missing")) == []
        assert load_roles("") == []
        assert load_requirements(str(tmp_path)) == {}
        _write(tmp_path, "requirements.yml", "---\ncollections: []\n")
        assert isinstance(load_requirements(str(tmp_path)), dict)
        _write(tmp_path, "requirements.yml", "{{{ bad")
        assert isinstance(load_requirements(str(tmp_path)), dict)
        assert load_installed_collections("") == []
        assert load_installed_roles("") == []
        assert load_roles(str(tmp_path)) == []
        _write(tmp_path, "site.yml", PLAYBOOK_YAML)
        assert find_playbook_role_module(str(tmp_path), use_ansible_doc=False)

    def test_load_role_and_collection_errors(self, tmp_path: Path) -> None:
        """Role/collection validation and files fallbacks.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_collection, load_object, load_role
        from apme_engine.engine.models import Load as _Load

        with pytest.raises(ValueError, match="directory not found"):
            load_role("missing", basedir=str(tmp_path))
        with pytest.raises(ValueError, match="directory not found"):
            load_collection("missing-dir-xyz", basedir=str(tmp_path))
        with pytest.raises(ValueError, match="directory not found"):
            load_collection("", basedir="")
        # load_object each type with mocked children
        ld = _Load(target_type="collection", path=str(tmp_path))
        with patch("apme_engine.engine.model_loader.load_collection", return_value=Collection(name="c")):
            load_object(ld)
        ld2 = _Load(target_type="role", path=str(tmp_path))
        with patch("apme_engine.engine.model_loader.load_role", return_value=Role(name="r", defined_in="r")):
            load_object(ld2)
            assert ld2.roles == ["r"]
        ld3 = _Load(target_type="project", path=str(tmp_path))
        with patch("apme_engine.engine.model_loader.load_repository", return_value=Role(name="r")):
            load_object(ld3)
        assert ld3.timestamp

    def test_load_object_playbook_taskfile(self, tmp_path: Path) -> None:
        """load_object playbook/taskfile only and repo variants.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.model_loader import load_object
        from apme_engine.engine.models import Load as _Load
        from apme_engine.engine.models import Playbook as _PB
        from apme_engine.engine.models import TaskFile as _TF

        ld = _Load(target_type="playbook", path="p.yml", playbook_yaml=PLAYBOOK_YAML, playbook_only=True)
        with patch("apme_engine.engine.model_loader.load_playbook", return_value=_PB(name="p", defined_in="p.yml")):
            load_object(ld)
            assert ld.playbooks == ["p.yml"]
        ld2 = _Load(target_type="playbook", path="/b/p.yml", base_dir="/b")
        with patch("apme_engine.engine.model_loader.load_repository", return_value=Collection(name="c")):
            load_object(ld2)
        ld3 = _Load(target_type="taskfile", path="t.yml", taskfile_yaml=TASKFILE_YAML, taskfile_only=True)
        with patch("apme_engine.engine.model_loader.load_taskfile", return_value=_TF(name="t", defined_in="t.yml")):
            load_object(ld3)
            assert ld3.taskfiles == ["t.yml"]
        ld4 = _Load(target_type="taskfile", path="/b/t.yml", base_dir="/b")
        with patch("apme_engine.engine.model_loader.load_repository", return_value=Collection(name="c")):
            load_object(ld4)
