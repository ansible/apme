"""Unit tests for engine graph/model modules.

Covers finder, parser, utils, yaml_utils, scan_state, graph_opa_payload, model_loader, models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

import pytest

from apme_engine.engine import finder as finder_mod
from apme_engine.engine.finder import (
    could_be_playbook_detail,
    could_be_taskfile,
    count_top_level_element,
    find_all_files,
    find_all_ymls,
    find_best_repo_root_path,
    find_collection_name_of_repo,
    find_module_dirs,
    get_project_info_for_file,
    get_role_info_from_path,
    get_yml_label,
    get_yml_list,
    is_meta_yml,
    is_vars_yml,
    label_empty_file_by_path,
    label_yml_file,
    list_scan_target,
    search_inventory_files,
    search_module_files,
    search_taskfiles_for_playbooks,
)
from apme_engine.engine.metadata_models import (
    Repository,
)
from apme_engine.engine.models import (
    File,
    Load,
    LoadType,
    Object,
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


class TestSearchHelpers:
    """Tests for search/list helpers."""

    def test_search_module_files(self, tmp_path: Path) -> None:
        """Module files with DOCUMENTATION found; others skipped.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        lib = tmp_path / "library"
        lib.mkdir()
        (lib / "good.py").write_text('DOCUMENTATION = "x"\n')
        (lib / "nodoc.py").write_text("x = 1\n")
        (lib / "__init__.py").write_text('DOCUMENTATION = "x"\n')
        (lib / "notes.txt").write_text("hi")
        found = search_module_files(str(tmp_path))
        assert any("good.py" in f for f in found)
        assert not any("nodoc.py" in f for f in found)
        assert not any("__init__.py" in f for f in found)

    def test_find_module_dirs(self, tmp_path: Path) -> None:
        """Existing module dirs returned.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "library").mkdir()
        dirs = find_module_dirs(str(tmp_path))
        assert len(dirs) == 1
        assert find_module_dirs(str(tmp_path / "missing-parent-zzz")) == []

    def test_search_taskfiles(self, tmp_path: Path) -> None:
        """Task-looking yamls found; playbooks skipped.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        tasks = tmp_path / "tasks"
        tasks.mkdir()
        (tasks / "main.yml").write_text(TASKFILE_YAML)
        (tmp_path / "playbooks").mkdir()
        (tmp_path / "playbooks" / "site.yml").write_text(PLAYBOOK_YAML)
        (tmp_path / "playbooks" / "bad.yml").write_text("{{{ bad")
        (tmp_path / "playbooks" / "vars.yml").write_text("key: value\n")
        found = search_taskfiles_for_playbooks(str(tmp_path))
        assert any("main.yml" in f for f in found)

    def test_search_inventory(self, tmp_path: Path) -> None:
        """group_vars/host_vars discovered.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        gv = tmp_path / "group_vars"
        gv.mkdir()
        (gv / "all.yml").write_text("a: 1\n")
        assert search_inventory_files(str(tmp_path))

    def test_find_best_repo_root_galaxy(self, tmp_path: Path) -> None:
        """galaxy.yml short-circuits to base path.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "galaxy.yml").write_text("namespace: a\nname: b\n")
        assert find_best_repo_root_path(str(tmp_path)) == str(tmp_path)

    def test_find_best_repo_root_playbook(self, tmp_path: Path) -> None:
        """Playbook dir infers repo root.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        pbdir = tmp_path / "playbooks"
        pbdir.mkdir()
        (pbdir / "site.yml").write_text(PLAYBOOK_YAML)
        root = find_best_repo_root_path(str(tmp_path))
        assert root

    def test_find_best_repo_root_none_raises(self, tmp_path: Path) -> None:
        """No playbooks raises ValueError.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        with pytest.raises(ValueError, match="no playbook"):
            find_best_repo_root_path(str(tmp_path))

    def test_find_collection_name_galaxy(self, tmp_path: Path) -> None:
        """galaxy.yml namespace.name returned.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "galaxy.yml").write_text("namespace: myns\nname: mycol\n")
        assert find_collection_name_of_repo(str(tmp_path)) == "myns.mycol"

    def test_find_collection_name_manifest(self, tmp_path: Path) -> None:
        """MANIFEST.json collection_info returned.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "MANIFEST.json").write_text(json.dumps({"collection_info": {"namespace": "a", "name": "b"}}))
        assert find_collection_name_of_repo(str(tmp_path)) == "a.b"

    def test_find_collection_name_none(self, tmp_path: Path) -> None:
        """No metadata returns empty.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert find_collection_name_of_repo(str(tmp_path)) == ""

    def test_find_collection_name_bad_yaml(self, tmp_path: Path) -> None:
        """Bad galaxy.yml returns empty.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        (tmp_path / "galaxy.yml").write_text("{{{ bad")
        assert find_collection_name_of_repo(str(tmp_path)) == ""

    def test_find_all(self, tmp_path: Path) -> None:
        """find_all_ymls/files glob.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        _write(tmp_path, "a.yml", "a: 1\n")
        _write(tmp_path, "b.txt", "hi")
        assert find_all_ymls(str(tmp_path))
        assert find_all_files(str(tmp_path))


class TestCouldBe:
    """Tests for could_be_* and label helpers."""

    def test_playbook_detail_true_false(self, tmp_path: Path) -> None:
        """Playbook detection true for hosts; false otherwise.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert could_be_playbook_detail(body=PLAYBOOK_YAML, data=[{"hosts": "all"}]) is True
        assert could_be_playbook_detail(body="", data=None) is False
        assert could_be_playbook_detail(body="x", data="s") is False
        assert could_be_playbook_detail(body="x", data=[]) is False
        assert could_be_playbook_detail(body="x", data=["s"]) is False
        assert could_be_playbook_detail(body=PLAYBOOK_YAML, data=[{"import_playbook": "x"}]) is True
        f = _write(tmp_path, "pb.yml", PLAYBOOK_YAML)
        assert could_be_playbook_detail(fpath=f) is True
        assert could_be_playbook_detail(fpath=str(tmp_path / "missing.yml")) is False

    def test_could_be_taskfile(self) -> None:
        """Taskfile detection branches."""
        assert could_be_taskfile(body="", data=None) is False
        assert could_be_taskfile(body="x", data=None) is False
        assert could_be_taskfile(body="x", data="s") is False
        assert could_be_taskfile(body=TASKFILE_YAML, data=[{"name": "x"}]) is False
        assert could_be_taskfile(body=TASKFILE_YAML, data=[{"ansible.builtin.debug": {}}]) is True
        assert could_be_taskfile(body=PLAYBOOK_YAML, data=[{"import_playbook": "x.yml"}]) is False
        assert could_be_taskfile(body="x", data=["s"]) is False

    def test_eda_detail(self, tmp_path: Path) -> None:
        """EDA path shortcut and body checks.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert finder_mod.could_be_eda_rulebook_detail(fpath="rulebooks/rulebook.yml") is True
        assert finder_mod.could_be_eda_rulebook_detail(body="", data=None) is False
        assert finder_mod.could_be_eda_rulebook_detail(body="x", data="s") is False
        assert finder_mod.could_be_eda_rulebook_detail(body="x", data=[]) is False

    def test_label_empty_by_path(self) -> None:
        """Empty file labels by path substring."""
        assert label_empty_file_by_path("rulebooks/rulebook.yml") == "rulebook"
        assert label_empty_file_by_path("/a/tasks/main.yml") == "taskfile"
        assert label_empty_file_by_path("/a/handlers/main.yml") == "taskfile"
        assert label_empty_file_by_path("/a/playbooks/site.yml") == "playbook"
        assert label_empty_file_by_path("/a/other.yml") == ""

    def test_role_info(self) -> None:
        """Role name/path extracted from roles path."""
        name, path = get_role_info_from_path("/repo/roles/myrole/tasks/main.yml")
        assert name == "myrole"
        assert "myrole" in path
        assert get_role_info_from_path("/repo/playbooks/site.yml") == ("", "")

    def test_project_info(self) -> None:
        """Project name is basename of root."""
        assert get_project_info_for_file("/r/site.yml", "/r") == ("r", "/r")

    def test_is_meta_vars(self) -> None:
        """meta/vars path checks."""
        assert is_meta_yml("a/meta/main.yml") is True
        assert is_meta_yml("a.yml") is False
        assert is_vars_yml("a/vars/main.yml") is True
        assert is_vars_yml("a/defaults/main.yml") is True
        assert is_vars_yml("a/tasks/main.yml") is False

    def test_count_top_level(self) -> None:
        """Top-level element counting with comments."""
        assert count_top_level_element("") == -1
        assert count_top_level_element("# c\n\n") == -1
        assert count_top_level_element("- a: 1\n- b: 2\n") == 2

    def test_label_yml_file(self, tmp_path: Path) -> None:
        """Label classifies playbook/taskfile/others and errors.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        label, _, err = label_yml_file(yml_body=PLAYBOOK_YAML)
        assert label == "playbook" and err is None
        label2, _, _ = label_yml_file(yml_body=TASKFILE_YAML)
        assert label2 == "taskfile"
        label3, _, _ = label_yml_file(yml_body="key: value\n")
        assert label3 == "others"
        label4, _, err4 = label_yml_file(yml_body="- name: x\n" * 60, task_num_thresh=5)
        assert label4 == "others" and err4 is not None
        label5, _, err5 = label_yml_file(yml_body="{{{ bad")
        assert label5 == "others" and err5 is not None
        label6, _, err6 = label_yml_file(yml_path=str(tmp_path / "missing.yml"))
        assert label6 == "others" and err6 is not None
        f = _write(tmp_path, "empty-tasks.yml", "")
        # empty body falls back to path label (tasks dir => taskfile) or others
        _write(tmp_path, "tasks/empty.yml", "")
        l7, _, _ = label_yml_file(yml_path=str(tmp_path / "tasks" / "empty.yml"))
        assert l7 in ("taskfile", "others")
        assert f

    def test_get_yml_helpers(self, tmp_path: Path) -> None:
        """get_yml_label/list/scan_target enumerate files.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        _write(tmp_path, "site.yml", PLAYBOOK_YAML)
        _write(tmp_path, "tasks/main.yml", TASKFILE_YAML)
        label, role_info, proj_info = get_yml_label(str(tmp_path / "site.yml"), str(tmp_path))
        assert label
        assert proj_info
        assert role_info is None or isinstance(role_info, dict)
        lst = get_yml_list(str(tmp_path))
        assert lst
        targets = list_scan_target(str(tmp_path))
        assert isinstance(targets, list)

    def test_yaml_line_helpers(self, tmp_path: Path) -> None:
        """Diff/line helpers manipulate lists without error.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.finder import (
            check_and_add_diff_lines,
            check_diff_and_copy_olddata_to_newdata,
            populate_new_data_list,
            update_and_append_new_line,
            update_line_with_space,
            update_the_yaml_target,
        )

        assert update_line_with_space("hi", "  old", 0) == "  hi"
        assert update_line_with_space("hi", "old", 4) == "    hi"
        data = "l1\nl2\nl3\n"
        assert populate_new_data_list(data, ["L2-3"]) == ["l1\n"]
        buf: list[str] = []
        check_and_add_diff_lines(1, 3, ["a\n", "b\n", "c\n"], buf)
        assert buf
        out = check_diff_and_copy_olddata_to_newdata(["L1-1"], ["a\n", "b\n"], ["a\n"])
        assert "b\n" in out
        assert check_diff_and_copy_olddata_to_newdata([], ["a"], ["a"]) == ["a"]
        buf2: list[str] = []
        assert update_and_append_new_line("k: v", "  old: x", 0, buf2) == ""
        assert buf2
        f = _write(tmp_path, "u.yml", "- name: a\n  hosts: localhost\n  tasks: []\n")
        update_the_yaml_target(f, ["L1-2"], ["- name: b\n  hosts: localhost\n"])
        updated = Path(f).read_text()
        assert updated.startswith("---\n- name: b\n")
        assert "- name: a" not in updated


class TestParserExtra:
    """Tests for Parser.run branches with mocked loaders."""

    def test_load_json_path_ok(self, tmp_path: Path) -> None:
        """load_json_path loads Load and empty defs.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.parser import Parser

        ld = Load(target_type="unsupported-will-override", target_name="x", path="p")
        # write a valid Load json with unsupported type to trigger ValueError path via file
        p = tmp_path / "load-x.json"
        p.write_text(ld.dump())
        with pytest.raises(ValueError, match="unsupported type"):
            Parser().run(load_json_path=str(p))

    def test_collection_playbook_format_skip(self) -> None:
        """Collection PlaybookFormatError skipped returns empty defs."""
        from apme_engine.engine.models import PlaybookFormatError
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.COLLECTION, target_name="ns.col", path="/tmp/x")
        with patch("apme_engine.engine.parser.load_collection", side_effect=PlaybookFormatError("bad")):
            res = Parser().run(load_data=ld)
            assert res is not None

    def test_collection_playbook_format_raise(self) -> None:
        """Collection PlaybookFormatError re-raised when not skipped."""
        from apme_engine.engine.models import PlaybookFormatError
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.COLLECTION, target_name="ns.col", path="/tmp/x")
        with (
            patch("apme_engine.engine.parser.load_collection", side_effect=PlaybookFormatError("bad")),
            pytest.raises(PlaybookFormatError),
        ):
            Parser(skip_playbook_format_error=False).run(load_data=ld)

    def test_collection_task_format(self) -> None:
        """Collection TaskFormatError skip vs raise."""
        from apme_engine.engine.models import TaskFormatError
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.COLLECTION, target_name="ns.col", path="/tmp/x")
        with patch("apme_engine.engine.parser.load_collection", side_effect=TaskFormatError("bad")):
            assert Parser().run(load_data=ld) is not None
            with pytest.raises(TaskFormatError):
                Parser(skip_task_format_error=False).run(load_data=ld)

    def test_role_generic_exception_none(self) -> None:
        """Role generic exception returns None."""
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.ROLE, target_name="r", path="/tmp/x")
        with patch("apme_engine.engine.parser.load_role", side_effect=RuntimeError("boom")):
            assert Parser().run(load_data=ld) is None

    def test_project_collection_name_override(self) -> None:
        """Project uses collection_name_of_project when repo has none."""
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.PROJECT, target_name="proj", path="/tmp/x")
        repo = Repository(name="proj")
        with patch("apme_engine.engine.parser.load_repository", return_value=repo):
            res = Parser(use_ansible_doc=False).run(load_data=ld, collection_name_of_project="ns.col")
            assert res is not None

    def test_project_format_errors(self) -> None:
        """Project format errors skip vs raise."""
        from apme_engine.engine.models import PlaybookFormatError, TaskFormatError
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.PROJECT, target_name="p", path="/tmp/x")
        with patch("apme_engine.engine.parser.load_repository", side_effect=PlaybookFormatError("b")):
            assert Parser().run(load_data=ld) is not None
            with pytest.raises(PlaybookFormatError):
                Parser(skip_playbook_format_error=False).run(load_data=ld)
        with patch("apme_engine.engine.parser.load_repository", side_effect=TaskFormatError("b")):
            assert Parser().run(load_data=ld) is not None

    def test_playbook_repo_path_branches(self) -> None:
        """Playbook non-only uses repository; base_dir variants covered."""
        from apme_engine.engine.parser import Parser

        ld = Load(target_type=LoadType.PLAYBOOK, target_name="pb", path="/base/playbooks/site.yml", base_dir="/base")
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld) is not None
        ld2 = Load(target_type=LoadType.PLAYBOOK, target_name="pb", path="/base/site.yml")
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld2) is not None
        ld3 = Load(
            target_type=LoadType.PLAYBOOK,
            target_name="pb",
            path="/x.yml",
            playbook_yaml=PLAYBOOK_YAML,
            playbook_only=False,
        )
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld3) is not None

    def test_playbook_only_exception_none(self) -> None:
        """Playbook generic exception returns None."""
        from apme_engine.engine.parser import Parser

        ld = Load(
            target_type=LoadType.PLAYBOOK,
            target_name="pb",
            path="/x.yml",
            playbook_yaml=PLAYBOOK_YAML,
            playbook_only=True,
        )
        with patch("apme_engine.engine.parser.load_playbook", side_effect=RuntimeError("boom")):
            assert Parser().run(load_data=ld) is None

    def test_taskfile_branches(self) -> None:
        """Taskfile only/repo and error branches."""
        from apme_engine.engine.models import TaskFormatError
        from apme_engine.engine.parser import Parser

        ld = Load(
            target_type=LoadType.TASKFILE, target_name="tf", path="/base/roles/r/tasks/main.yml", base_dir="/base"
        )
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld) is not None
        ld2 = Load(target_type=LoadType.TASKFILE, target_name="tf", path="/base/main.yml")
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld2) is not None
        ld3 = Load(
            target_type=LoadType.TASKFILE,
            target_name="tf",
            path="/x.yml",
            taskfile_yaml=TASKFILE_YAML,
            taskfile_only=False,
        )
        with patch("apme_engine.engine.parser.load_repository", return_value=Repository(name="r")):
            assert Parser(use_ansible_doc=False).run(load_data=ld3) is not None
        ld4 = Load(
            target_type=LoadType.TASKFILE,
            target_name="tf",
            path="/x.yml",
            taskfile_yaml=TASKFILE_YAML,
            taskfile_only=True,
        )
        with patch("apme_engine.engine.parser.load_taskfile", side_effect=TaskFormatError("bad")):
            assert Parser().run(load_data=ld4) is not None
            with pytest.raises(TaskFormatError):
                Parser(skip_task_format_error=False).run(load_data=ld4)

    def test_roles_taskfiles_playbooks_modules_files_loops(self, tmp_path: Path) -> None:
        """Parser loops handle roles/taskfiles/playbooks/modules/files.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.models import Playbook as PB
        from apme_engine.engine.models import Role as R
        from apme_engine.engine.models import TaskFile as TF
        from apme_engine.engine.parser import Parser

        ld = Load(
            target_type=LoadType.PLAYBOOK,
            target_name="t",
            path="p.yml",
            playbook_yaml=PLAYBOOK_YAML,
            playbook_only=True,
            base_dir="",
        )
        ld.roles = ["somerole"]
        ld.taskfiles = ["tf.yml"]
        ld.playbooks = ["pb.yml"]
        ld.modules = ["mod.py"]
        ld.files = ["f.yml"]
        ld.yaml_label_list = cast(list[str], [["f.yml", "others"]])
        role = R(name="somerole", fqcn="somerole", defined_in="somerole")
        with (
            patch("apme_engine.engine.parser.load_role", return_value=role),
            patch("apme_engine.engine.parser.load_taskfile", return_value=TF(name="tf", defined_in="tf.yml")),
            patch("apme_engine.engine.parser.load_playbook", return_value=PB(name="pb", defined_in="pb.yml")),
            patch("apme_engine.engine.parser.load_module", side_effect=RuntimeError("no-mod")),
            patch("apme_engine.engine.parser.load_file", return_value=File(name="f.yml", defined_in="f.yml")),
        ):
            res = Parser(use_ansible_doc=False).run(load_data=ld)
            assert res is not None
            defs, _ = res
            assert "roles" in defs

    def test_dump_helpers(self, tmp_path: Path) -> None:
        """_dump/_load object list helpers round-trip.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.parser import _dump_object_list, _load_object_list

        objs = [Object(type="a", key="k1")]
        out = str(tmp_path / "o.json")
        _dump_object_list(objs, out)
        assert Path(out).exists()
        assert _load_object_list(Object, str(tmp_path / "missing.json")) == []
        assert len(_load_object_list(Object, out)) == 1


class TestUtilsExtra:
    """Tests for utils uncovered branches."""

    def test_remove_lock_non_filelock(self) -> None:
        """Non-FileLock ignored."""
        from apme_engine.engine.utils import remove_lock_file

        remove_lock_file("x")

    def test_remove_lock_missing_file(self, tmp_path: Path) -> None:
        """Missing lockfile returns silently.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from filelock import FileLock

        from apme_engine.engine.utils import remove_lock_file

        lk = FileLock(str(tmp_path / "gone.lock"))
        remove_lock_file(lk)

    def test_split_taskfile_empty(self) -> None:
        """Taskfile split with empty remainder."""
        from apme_engine.engine.utils import split_target_taskfile_fullpath

        b, t = split_target_taskfile_fullpath("/a")
        assert b and isinstance(t, str)

    def test_is_local_path_missing_no_slash(self) -> None:
        """Missing file without slash is not local path."""
        from apme_engine.engine.utils import is_local_path

        assert is_local_path("definitely-missing-xyz-123") is False

    def test_report_only_playbooks(self) -> None:
        """Report with only playbooks omits 'and'."""
        from apme_engine.engine.utils import report_to_display

        out = report_to_display({"summary": {"playbooks": {"total": 1}, "roles": {"total": 0}}, "details": []})
        assert "1 playbooks found" in out

    def test_report_skips_bad_details(self) -> None:
        """Non-dict details and empty outputs skipped."""
        from apme_engine.engine.utils import report_to_display

        out = report_to_display(
            {
                "summary": {"playbooks": {"total": 1}, "roles": {"total": 0}},
                "details": ["bad", {"results": [{"output": ""}]}, {"results": [{"output": "hit"}]}],
            }
        )
        assert "hit" in out

    def test_report_non_list_details(self) -> None:
        """Non-list details handled."""
        from apme_engine.engine.utils import report_to_display

        assert isinstance(report_to_display({"summary": {}, "details": {}}), str)

    def test_summarize_findings_data(self) -> None:
        """Summary covers deps, failures, suggestions."""
        from apme_engine.engine.utils import summarize_findings_data

        out = summarize_findings_data(
            {"name": "proj"},
            [{"metadata": {"name": "dep1", "version": "1", "hash": "h"}}],
            {"summary": {"playbooks": {"total": 1}, "roles": {"total": 0}}, "details": []},
            {"module": {"m1": 2}, "role": {"r1": 1}, "taskfile": {"t1": 1}},
            [
                {"type": "module", "name": "dep1.m1", "used_in": "t1", "defined_in": {"name": "dep1", "version": "1"}},
                {"type": "role", "name": "dep1.r1", "used_in": "p1", "defined_in": {"name": "dep1", "version": "1"}},
                {"type": "other", "name": "x", "defined_in": {"name": "dep1"}},
                {"type": "module", "name": "m", "defined_in": {}},
                {"type": "module", "name": "proj.m", "defined_in": {"name": "proj"}},
            ],
            False,
        )
        assert "External Dependencies" in out
        assert "Failed to resolve" in out
        assert "Unresolved modules" in out

    def test_summarize_truncation(self) -> None:
        """Long unresolved/suggestion lists truncate."""
        from apme_engine.engine.utils import summarize_findings_data

        reqs = [
            {"type": "module", "name": f"dep.m{i}", "used_in": "u", "defined_in": {"name": "dep", "version": "1"}}
            for i in range(6)
        ] + [
            {"type": "role", "name": f"dep.r{i}", "used_in": "u", "defined_in": {"name": "dep", "version": "1"}}
            for i in range(6)
        ]
        out = summarize_findings_data(
            {"name": "x"}, [], {"summary": {}}, {}, cast(list[dict[str, object]], reqs), False
        )
        assert "other modules" in out or "Unresolved" in out

    def test_get_module_specs_empty(self) -> None:
        """Empty module files returns empty dict."""
        from apme_engine.engine.utils import get_module_specs_by_ansible_doc

        assert get_module_specs_by_ansible_doc([], "ns", "/tmp") == {}
        assert get_module_specs_by_ansible_doc("__init__.py", "ns", "/tmp") == {}

    def test_get_module_specs_str_and_prefix(self) -> None:
        """String input and prefix stripping covered with mocked subprocess."""
        from apme_engine.engine.utils import get_module_specs_by_ansible_doc

        proc = MagicMock()
        proc.stderr = ""
        proc.stdout = json.dumps({"ns.m": {"doc": {"options": {}}, "examples": "ex"}})
        with patch("apme_engine.engine.utils.subprocess.run", return_value=proc):
            out = get_module_specs_by_ansible_doc("m.py", "ns", "/x/ns/col")
            assert "ns.m" in out

    def test_get_module_specs_stderr_no_stdout(self) -> None:
        """Stderr without stdout returns empty."""
        from apme_engine.engine.utils import get_module_specs_by_ansible_doc

        proc = MagicMock()
        proc.stderr = "err"
        proc.stdout = ""
        with patch("apme_engine.engine.utils.subprocess.run", return_value=proc):
            assert get_module_specs_by_ansible_doc(["m.py"], "ns", "/tmp") == {}

    def test_doc_single_quotes(self, tmp_path: Path) -> None:
        """Single-quote DOCUMENTATION block parsed.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.utils import get_documentation_in_module_file

        p = tmp_path / "m.py"
        p.write_text("DOCUMENTATION = '''\nmodule: m\n'''\n")
        assert "module: m" in get_documentation_in_module_file(str(p))
        p2 = tmp_path / "m2.py"
        p2.write_text('DOCUMENTATION = """\nmodule: m2\n"""\n trailing')
        assert "module: m2" in get_documentation_in_module_file(str(p2))

    def test_load_classes_in_dir(self, tmp_path: Path) -> None:
        """Class discovery loads subclasses and records errors.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.graph._loader import load_classes_in_dir

        (tmp_path / "good.py").write_text(
            "from apme_engine.engine.models import RuleMetadata\nclass R1(RuleMetadata):\n"
            " rule_id='X'\n description='d'\n"
        )
        (tmp_path / "bad.py").write_text("raise RuntimeError('boom')\n")
        (tmp_path / "skip_test.py").write_text("x=1\n")
        from apme_engine.engine.models import RuleMetadata as _Rule

        classes, errors = load_classes_in_dir(str(tmp_path), _Rule)
        assert any(c.__name__ == "R1" for c in classes)
        assert errors
        with pytest.raises(ValueError, match="not found"):
            load_classes_in_dir(str(tmp_path / "missing"), _Rule)
        with pytest.raises(ValueError, match="failed to load"):
            load_classes_in_dir(str(tmp_path), _Rule, fail_on_error=True)
        # base_dir fallback: dir relative to the directory of base_dir file
        sub = tmp_path / "sub"
        sub.mkdir()
        cls_dir = sub / "classes"
        cls_dir.mkdir()
        (cls_dir / "r2.py").write_text(
            "from apme_engine.engine.models import RuleMetadata\nclass R2(RuleMetadata):\n"
            " rule_id='Y'\n description='d'\n"
        )
        dummy = sub / "dummy.py"
        dummy.write_text("x=1\n")
        classes2, _ = load_classes_in_dir("classes", _Rule, base_dir=str(dummy))
        assert any(c.__name__ == "R2" for c in classes2)

    def test_parse_bool_invalid_type(self) -> None:
        """Unparsable type raises TypeError."""
        from apme_engine.engine.utils import parse_bool

        with pytest.raises(TypeError):
            parse_bool(object())

    def test_get_collection_role_metadata_missing(self, tmp_path: Path) -> None:
        """Existing dir without manifest returns None.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.utils import get_collection_metadata, get_role_metadata

        assert get_collection_metadata(str(tmp_path)) is None
        assert get_role_metadata(str(tmp_path)) is None
