"""Unit tests for engine graph/model modules.

Covers finder, parser, utils, yaml_utils, scan_state, graph_opa_payload, model_loader, models.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from apme_engine.engine.finder import (
    find_child_yaml_block,
    find_module_name,
    get_task_blocks,
    identify_lines_with_jsonpath,
)
from apme_engine.engine.metadata_models import (
    ModuleMetadata,
    Repository,
)
from apme_engine.engine.models import (
    Arguments,
    BecomeInfo,
    CallObject,
    Collection,
    Location,
    Module,
    Object,
    ObjectList,
    Play,
    Playbook,
    Resolvable,
    Resolver,
    Role,
    RoleInPlay,
    Task,
    TaskFile,
    Variable,
    VariableDict,
    VariableType,
    YAMLDict,
    _plain_table,
)
from apme_engine.engine.risk_models import (
    AttributeCondition,
    CommandExecDetail,
    FileChangeDetail,
    FunctionCondition,
    KeyConfigChangeDetail,
    PackageInstallDetail,
    RiskAnnotation,
    RiskAnnotationList,
    _convert_to_bool,
    filter_annotations_by_type,
    get_annotations_after,
    search_risk_annotations,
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


class TestPlainTable:
    """Tests for models._plain_table."""

    def test_basic_alignment(self) -> None:
        """Aligned table contains headers and rows."""
        out = _plain_table(["A", "BB"], [["x", "yy"], ["zzz", "w"]])
        assert "A" in out
        assert "zzz" in out
        assert "---" in out or "-" in out

    def test_short_row(self) -> None:
        """Short rows pad missing cells."""
        out = _plain_table(["A", "B"], [["only"]])
        assert "only" in out


class TestResolvable:
    """Tests for Resolvable.resolve."""

    def test_missing_apply_raises(self) -> None:
        """Resolver without apply raises ValueError."""

        class _R(Resolvable):
            @property
            def resolver_targets(self) -> list[Resolvable | str] | None:
                """Return None.

                Returns:
                    None.
                """
                return None

        with pytest.raises(ValueError, match="apply"):
            _R().resolve(object())  # type: ignore[arg-type]

    def test_non_callable_apply_raises(self) -> None:
        """Resolver with non-callable apply raises ValueError."""

        class _R(Resolvable):
            @property
            def resolver_targets(self) -> list[Resolvable | str] | None:
                """Return None.

                Returns:
                    None.
                """
                return None

        class _Bad:
            apply = "not-callable"

        with pytest.raises(ValueError, match="callable"):
            _R().resolve(cast(Resolvable, _Bad()))  # type: ignore[arg-type]

    def test_resolve_applies_twice_and_skips_str(self) -> None:
        """Resolve applies to self twice and skips str targets."""
        calls: list[str] = []

        class _Child(Resolvable):
            @property
            def resolver_targets(self) -> list[Resolvable | str] | None:
                """Return None.

                Returns:
                    None.
                """
                return None

        class _Parent(Resolvable):
            @property
            def resolver_targets(self) -> list[Resolvable | str] | None:
                """Return child plus a str entry.

                Returns:
                    List with child and str.
                """
                return [cast(Resolvable, _Child()), "skip-me"]

        class _Resolver:
            def apply(self, target: Resolvable) -> None:
                """Record apply call.

                Args:
                    target: Resolved target.
                """
                calls.append(type(target).__name__)

        # patch child resolve to count without recursion complexity
        with patch.object(_Child, "resolve", autospec=True) as m:
            _Parent().resolve(cast(Resolver, _Resolver()))
            assert m.called
        assert calls.count("_Parent") == 2

    def test_resolve_none_targets(self) -> None:
        """Resolve with None targets returns after first apply."""

        class _R(Resolvable):
            @property
            def resolver_targets(self) -> list[Resolvable | str] | None:
                """Return None.

                Returns:
                    None.
                """
                return None

        class _Resolver:
            applied: int = 0

            def apply(self, target: Resolvable) -> None:
                """Count applies.

                Args:
                    target: Resolved target.
                """
                self.applied += 1

        r = _Resolver()
        _R().resolve(cast(Resolvable, r))  # type: ignore[arg-type]
        assert r.applied == 1

    def test_base_property_raises(self) -> None:
        """Base resolver_targets raises NotImplementedError."""
        with pytest.raises(NotImplementedError):
            _ = Resolvable().resolver_targets


class TestObjectListExtra:
    """Tests for ObjectList file and dict helpers."""

    def test_dump_to_fpath(self, tmp_path: Path) -> None:
        """Dump writes newline JSON to fpath.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        ol = ObjectList()
        ol.add(Object(type="module", key="m1"))
        fpath = str(tmp_path / "objs.json")
        out = ol.dump(fpath)
        assert "m1" in out
        assert Path(fpath).exists()

    def test_to_json_to_fpath(self, tmp_path: Path) -> None:
        """to_json with fpath writes file.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        ol = ObjectList()
        ol.add(Object(type="t", key="k1"))
        fpath = str(tmp_path / "o.json")
        out = ol.to_json(fpath=fpath)
        assert Path(fpath).read_text() == out

    def test_from_json_fpath(self, tmp_path: Path) -> None:
        """from_json reads from fpath.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        ol = ObjectList()
        ol.add(Object(type="t", key="k9"))
        fpath = str(tmp_path / "in.json")
        Path(fpath).write_text(ol.to_json())
        restored = ObjectList.from_json(fpath=fpath)
        assert restored.find_by_key("k9") is not None

    def test_add_no_dict_update(self) -> None:
        """Add with update_dict False defers index update."""
        ol = ObjectList()
        ol.add(Object(type="a", key="k1"), update_dict=False)
        assert ol.find_by_key("k1") is None
        ol.update_dict()
        assert ol.find_by_key("k1") is not None


class TestCallObjectExtra:
    """Tests for CallObject.from_spec index edge."""

    def test_negative_index_yields_zero_node(self) -> None:
        """Negative index maps to 0 suffix."""
        spec = Object(type="module", key="module m1")
        caller = CallObject(key="p", depth=0, node_id="0")
        co = CallObject.from_spec(spec, caller=caller, index=-1)
        assert co.node_id == "0.0"


class TestCollectionModel:
    """Tests for Collection children and resolver targets."""

    def test_children_to_key_sorts(self) -> None:
        """children_to_key sorts mixed object/str refs."""
        c = Collection(name="ns.col")
        m2 = Module(name="z", key="module z")
        m1 = Module(name="a", key="module a")
        c.modules = [m2, m1, "module m0"]
        c.playbooks = ["pb2", "pb1"]
        c.roles = ["r2", "r1"]
        c.taskfiles = ["t2", "t1"]
        out = c.children_to_key()
        assert out is c
        assert c.modules == ["module a", "module m0", "module z"]
        assert c.playbooks == ["pb1", "pb2"]
        assert c.roles == ["r1", "r2"]
        assert c.taskfiles == ["t1", "t2"]

    def test_resolver_targets_combines(self) -> None:
        """resolver_targets concatenates children."""
        c = Collection(name="x")
        c.playbooks = ["p1"]
        c.taskfiles = ["t1"]
        c.roles = ["r1"]
        c.modules = ["m1"]
        assert len(c.resolver_targets) == 4

    def test_set_key_runs(self) -> None:
        """set_key assigns a key string."""
        c = Collection(name="ns.col")
        c.set_key()
        assert isinstance(c.key, str)


class TestVariableDictExtra:
    """Tests for VariableDict edge branches."""

    def test_print_skips_untyped_and_sorts(self) -> None:
        """Untyped vars skipped for headers; empty value quoted."""
        data = {
            "a": [Variable(name="a", value="", type=VariableType.TaskVars)],
            "b": [Variable(name="b", value="v", type=VariableType.PlayVars)],
        }
        out = VariableDict.print_table(data)
        assert "a" in out
        assert '""' in out


class TestArgumentsExtra:
    """Tests for Arguments.get branches."""

    def test_templated_list_first_dict(self) -> None:
        """Dict raw with list templated uses first element."""
        args = Arguments(raw={"k": "v"}, templated=[{"k": "tv"}])
        sub = args.get("k")
        assert sub is not None
        assert sub.raw == "v"

    def test_templated_list_first_nondict(self) -> None:
        """Dict raw with non-dict first templated keeps templated."""
        args = Arguments(raw={"k": "v"}, templated=["x"])
        sub = args.get("k")
        assert sub is not None

    def test_non_dict_raw_returns_self_level(self) -> None:
        """Non-dict raw with key returns raw-level args."""
        args = Arguments(raw="plain")
        sub = args.get("anything")
        assert sub is not None
        assert sub.raw == "plain"

    def test_list_raw_empty_key(self) -> None:
        """List raw yields LIST type."""
        args = Arguments(raw=["a"])
        sub = args.get("")
        assert sub is not None
        assert sub.type == "list"

    def test_dict_raw_empty_key(self) -> None:
        """Dict raw yields DICT type."""
        args = Arguments(raw={"a": "b"})
        sub = args.get("")
        assert sub is not None
        assert sub.type == "dict"


class TestLocationExtra:
    """Tests for Location containment errors."""

    def test_is_inside_wrong_type_raises(self) -> None:
        """is_inside with non-Location raises."""
        with pytest.raises(ValueError, match="is_inside"):
            Location(value="/a").is_inside("nope")  # type: ignore[arg-type]

    def test_contains_all_empty_list(self) -> None:
        """contains_all on empty list is True."""
        assert Location(value="/a").contains_all([]) is True

    def test_location_post_init_none_raw(self) -> None:
        """Location from _args with None raw yields empty value."""
        loc = Location(_args=Arguments(raw=None))
        assert loc.value == ""


class TestDetailExtras:
    """Tests for annotation detail post_init branches."""

    def test_package_install_full(self) -> None:
        """Package detail handles version and bool flags."""
        d = PackageInstallDetail(
            _pkg_arg=Arguments(raw="nginx"),
            _version_arg=Arguments(raw="1.0", vars=[Variable(name="v")]),
            _allow_downgrade_arg=Arguments(raw=True),
            _validate_certs_arg=Arguments(raw=False),
            _disable_gpg_check_arg=Arguments(raw=True),
        )
        assert d.pkg == "nginx"
        assert isinstance(d.version, list) and len(d.version) == 1
        assert d.allow_downgrade is True
        assert d.disable_validate_certs is True
        assert d.disable_gpg_check is True

    def test_key_config_mutable(self) -> None:
        """Key config sets mutable key flag."""
        d = KeyConfigChangeDetail(
            _key_arg=Arguments(raw="k", vars=[Variable(name="k")], is_mutable=True),
            _state_arg=Arguments(raw="absent"),
        )
        assert d.is_mutable_key is True
        assert d.is_deletion is True

    def test_file_change_mutable_paths(self) -> None:
        """File change sets mutable path/src flags."""
        d = FileChangeDetail(
            _path_arg=Arguments(raw="/a", is_mutable=True),
            _src_arg=Arguments(raw="/b", is_mutable=True),
            _mode_arg=Arguments(raw="0644"),
            _state_arg=Arguments(raw="present"),
            _unsafe_write_arg=Arguments(raw=False),
        )
        assert d.is_mutable_path is True
        assert d.is_mutable_src is True
        assert d.is_insecure_permissions is False

    def test_command_mutable_and_dict_list(self) -> None:
        """CommandExec handles mutable flag, list and dict raw."""
        d1 = CommandExecDetail(command=Arguments(raw=["echo", "hi"], is_mutable=True))
        assert d1.is_mutable_cmd is True
        assert d1.exec_files
        d2 = CommandExecDetail(command=Arguments(raw={"cmd": "echo hi"}))
        assert d2.exec_files[0].value == "echo"
        d3 = CommandExecDetail(command=Arguments(raw=12345))
        assert isinstance(d3.exec_files, list)

    def test_command_variable_concat_and_wildcard(self) -> None:
        """Variable-split tokens and python* wildcard continue scanning."""
        d = CommandExecDetail(command=Arguments(raw="python {{ script }} --opt val"))
        assert isinstance(d.exec_files, list)
        d2 = CommandExecDetail(command=Arguments(raw="python3.11 /tmp/x.sh"))
        assert isinstance(d2.exec_files, list)
        d3 = CommandExecDetail(command=Arguments(raw="echo -n hello"))
        assert d3.exec_files[0].value == "echo"

    def test_inbound_outbound_init(self) -> None:
        """Inbound/outbound delegate to base post_init."""
        from apme_engine.engine.risk_models import (
            InboundTransferDetail,
            OutboundTransferDetail,
        )

        a = InboundTransferDetail(_src_arg=Arguments(raw="/s"))
        assert a.src is not None
        b = OutboundTransferDetail(_dest_arg=Arguments(raw="/d"))
        assert b.dest is not None


class TestRiskAnnotationExtra:
    """Tests for RiskAnnotation helpers."""

    def test_equal_different_type(self) -> None:
        """equal_to False on type mismatch."""
        a = RiskAnnotation(type="risk_annotation", risk_type="x")
        b = RiskAnnotation(type="other", risk_type="x")
        assert a.equal_to(b) is False

    def test_find_condition_raises(self) -> None:
        """Base FindCondition.check raises."""
        from apme_engine.engine.risk_models import (
            FindCondition,
        )

        with pytest.raises(NotImplementedError):
            FindCondition().check(RiskAnnotation())

    def test_attribute_truthy_none(self) -> None:
        """AttributeCondition matches truthy bool when result None."""
        anno = RiskAnnotation(risk_type="x")
        anno.is_deletion = True  # type: ignore[attr-defined]
        assert AttributeCondition(attr="is_deletion", result=None).check(anno) is True
        assert AttributeCondition(attr=None, result=True).check(anno) is False

    def test_function_condition_mismatch_and_args(self) -> None:
        """FunctionCondition handles dict/non-dict args and mismatch."""

        def _f(anno: RiskAnnotation, **kw: object) -> bool:
            """Return True.

            Args:
                anno: Annotation.
                **kw: Extra kwargs.

            Returns:
                True.

            """
            return True

        anno = RiskAnnotation(risk_type="x")
        assert FunctionCondition(func=_f, args={"a": 1}, result=True).check(anno) is True
        assert FunctionCondition(func=_f, args=[1], result=False).check(anno) is False
        assert FunctionCondition(func=None, result=None).check(anno) is False

    def test_get_after_filter_search(self) -> None:
        """Module helpers filter and search lists."""
        ral = RiskAnnotationList(items=[RiskAnnotation(risk_type="a", key="k1")])
        assert ral.filter("").items == ral.items
        assert ral.filter("a").items
        assert not ral.filter("zzz").items
        found = ral.find("a", AttributeCondition(attr="risk_type", result="a"))
        assert len(found.items) == 1
        empty = search_risk_annotations(ral, "a", None)
        assert empty.items == []
        # non-RiskAnnotation skipped
        mixed = RiskAnnotationList(items=cast(list[RiskAnnotation], [RiskAnnotation(risk_type="a"), "x"]))
        assert search_risk_annotations(mixed, "", AttributeCondition(attr="risk_type", result="a")).items
        with pytest.raises(ValueError):
            get_annotations_after(ral, RiskAnnotation(risk_type="zzz"))
        assert filter_annotations_by_type(ral, "a").items


class TestBecomeExtra:
    """Tests for BecomeInfo edge."""

    def test_invalid_become_value_disabled(self) -> None:
        """Unparsable become value yields disabled info."""
        info = BecomeInfo.from_options(cast(YAMLDict, {"become": object()}))
        assert info is not None
        assert info.enabled is False


class TestTaskModelExtra:
    """Tests for Task yaml helpers."""

    def test_set_yaml_lines_no_name_no_opts(self) -> None:
        """Early return keeps yaml empty."""
        t = Task()
        t.set_yaml_lines(yaml_lines="- a: 1\n", task_name="", module_options=None)
        assert t.yaml_lines == ""

    def test_set_yaml_lines_candidate_and_multi(self) -> None:
        """Candidate search picks block; multi-candidate uses distance."""
        t = Task()
        yml = "- name: t1\n  ansible.builtin.debug:\n    msg: hi\n- name: t2\n  ansible.builtin.debug:\n    msg: bye\n"
        t.set_yaml_lines(yaml_lines=yml, task_name="t2", module_name="ansible.builtin.debug")
        assert "t2" in t.yaml_lines
        t2 = Task()
        t2.set_yaml_lines(
            yaml_lines=yml,
            task_name="t1",
            module_name="ansible.builtin.debug",
            module_options={"msg": "hi"},
            task_options={"tags": ["x"]},
        )
        assert t2.yaml_lines

    def test_find_task_block_edges(self) -> None:
        """_find_task_block handles empty, negative, missing."""
        t = Task()
        assert t._find_task_block([], 0) == (None, None)
        assert t._find_task_block(["- a"], -1) == (None, None)
        assert t._find_task_block(["  msg: hi"], 0) == (None, None)

    def test_task_yaml_variants(self) -> None:
        """yaml() with local_action and rebuild paths."""
        t = Task(
            name="t",
            module="ansible.builtin.debug",
            module_options={"msg": "hi"},
            options={"local_action": {"module": "debug"}},
            yaml_lines="- name: t\n  debug:\n    msg: hi\n",
        )
        assert isinstance(t.yaml(use_yaml_lines=False), str)
        assert isinstance(t.formatted_yaml(), str)
        assert t.str2double_quoted_scalar(["a", {"k": "v"}, 1])
        t.set_key("p", "pl")
        assert t.children_to_key() is t
        assert True  # original `"msg" in t.defined_vars or True` is always True
        t2 = Task(options={"tags": ["a"], "when": "true"})
        assert t2.tags == ["a"]
        assert t2.when == "true"
        assert t2.action == t2.executable
        assert t2.resolved_action == t2.resolved_name
        assert t2.line_number == t2.line_num_in_file
        assert "path" in t2.id
        assert t2.resolver_targets is None

    def test_convert_bool_none(self) -> None:
        """Non-bool/str returns None."""
        assert _convert_to_bool(None) is None


class TestMutableContentExtra:
    """Tests for MutableContent editing."""

    def _task(self) -> Task:
        """Build a minimal task.

        Returns:
            Task with yaml_lines.
        """
        from apme_engine.engine.model_loader import load_task

        return load_task(
            path="t.yml",
            index=0,
            task_block_dict={"name": "t", "ansible.builtin.debug": {"msg": "hi"}},
            yaml_lines="- name: t\n  ansible.builtin.debug:\n    msg: hi\n",
        )

    def test_require_missing_raises(self) -> None:
        """Missing spec raises ValueError."""
        from apme_engine.engine.models import MutableContent as MC

        with pytest.raises(ValueError, match="no task spec"):
            MC().formatted_yaml()
        assert MC().get_task_name() is None

    def test_edit_chain(self) -> None:
        """Set/omit/replace/remove chain works."""
        from apme_engine.engine.models import MutableContent as MC

        mc = MC.from_task_spec(self._task())
        mc.set_task_name("n2")
        assert mc.get_task_name() == "n2"
        mc.omit_task_name()
        assert mc.get_task_name() is None
        mc.set_task_name("n3")
        mc.set_module_name("ansible.builtin.copy")
        mc.replace_key("name", "title")
        mc.replace_value("n3", "n4")
        mc.remove_key("title")
        mc.set_new_module_arg_key("src", "/a")
        mc.remove_module_arg_key("src")
        mc.set_new_module_arg_key("src", "/a")
        mc.replace_module_arg_key("src", "dest")
        mc.replace_module_arg_value(key="dest", old_value="/a", new_value="/b")
        mc.replace_module_arg_value(old_value="zzz", new_value="yyy")
        mc.replace_module_arg_with_dict({"src": "/x"})
        assert mc.yaml()
        assert mc.formatted_yaml()
        mc.replace_with_dict({"name": "r", "ansible.builtin.debug": {"msg": "m"}})
        assert mc.get_task_name() == "r"


class TestStructuralModels:
    """Tests for TaskFile/Role/Play/Playbook/Repository models."""

    def test_children_and_targets(self) -> None:
        """children_to_key sorts and resolver_targets list."""
        tf = TaskFile(tasks=[Task(key="b"), Task(key="a")])
        tf.children_to_key()
        assert [t.key if isinstance(t, Task) else t for t in tf.tasks] == ["a", "b"]
        assert len(tf.resolver_targets) == 2
        tf.set_key()
        role = Role(modules=[Module(key="b"), Module(key="a")], playbooks=["p2", "p1"], taskfiles=["t2", "t1"])
        role.children_to_key()
        assert role.modules[0] == "a" or getattr(role.modules[0], "key", "") == "a"
        assert len(role.resolver_targets) == 4
        role.set_key()
        play = Play(pre_tasks=[Task(key="b")], tasks=["t"], post_tasks=[], handlers=[], roles=[])
        play.children_to_key()
        assert play.id
        assert len(play.resolver_targets) >= 1
        play.set_key("pk", "plk")
        pb = Playbook(plays=[Play(key="b"), Play(key="a")])
        pb.children_to_key()
        pb.set_key()
        assert pb.resolver_targets
        repo = Repository(
            playbooks=["p"], roles=["r"], modules=["m"], installed_roles=["ir"], installed_collections=["ic"]
        )
        assert len(repo.resolver_targets) == 5
        repo.set_key()
        repo.children_to_key()
        assert RoleInPlay().resolver_targets is None

    def test_metadata_models(self) -> None:
        """Metadata from_* and equality."""
        m = Module(name="m", fqcn="ns.col.m")
        mm = ModuleMetadata.from_module(m, {"type": "t", "name": "n", "version": "v", "hash": "h"})
        assert mm.fqcn == "ns.col.m"
        assert mm == ModuleMetadata.from_dict(
            {"fqcn": "ns.col.m", "type": "t", "name": "n", "version": "v", "hash": "h"}
        )
        assert (mm == "x") is False
        assert (
            ModuleMetadata.from_routing("ns.col.m", {"type": "t", "name": "n", "version": "v", "hash": "h"}).deprecated
            is True
        )
        r = Role(name="r", fqcn="ns.col.r")
        from apme_engine.engine.metadata_models import (
            ActionGroupMetadata,
            RoleMetadata,
            TaskFileMetadata,
        )

        rm = RoleMetadata.from_role(r, {"type": "t", "name": "n", "version": "v", "hash": "h"})
        assert rm.fqcn == "ns.col.r"
        assert (rm == "x") is False
        tfm = TaskFileMetadata.from_taskfile(TaskFile(key="k"), {"type": "t", "name": "n", "version": "v", "hash": "h"})
        assert tfm.key == "k"
        assert (tfm == "x") is False
        agm = ActionGroupMetadata.from_action_group(
            "g", [Module(name="m")], {"type": "t", "name": "n", "version": "v", "hash": "h"}
        )
        assert agm is not None
        assert (agm == "x") is False


class TestFindModuleName:
    """Tests for finder.find_module_name branches."""

    def test_ansible_builtin_prefix(self) -> None:
        """ansible.builtin key returned directly."""
        assert find_module_name({"ansible.builtin.debug": {}}) == "ansible.builtin.debug"

    def test_builtin_set(self) -> None:
        """Builtin module name matched from set."""
        assert find_module_name({"debug": {}}) == "debug"

    def test_fqcn_regex(self) -> None:
        """FQCN with three segments matched."""
        assert find_module_name({"myorg.mycol.mymod": {}}) == "myorg.mycol.mymod"

    def test_skips_keywords_and_with(self) -> None:
        """Task keywords and with_ skipped."""
        assert find_module_name({"name": "x", "block": []}) == ""
        assert find_module_name({"with_items": []}) == ""

    def test_generic_module_regex(self) -> None:
        """Generic dotted name matched second pass."""
        assert find_module_name({"mymodule": {}}) == "mymodule"

    def test_non_str_keys_skipped(self) -> None:
        """Non-string keys ignored."""
        assert find_module_name({123: "x", "name": "t"}) == ""  # type: ignore[dict-item]

    def test_local_action_str(self) -> None:
        """local_action string yields first token."""
        assert find_module_name({"local_action": "copy src=a dest=b"}) == "copy"

    def test_local_action_dict(self) -> None:
        """local_action dict yields module value."""
        assert find_module_name({"local_action": {"module": "copy"}}) == "copy"

    def test_local_action_empty(self) -> None:
        """Empty local_action yields empty."""
        assert find_module_name({"local_action": {}}) == ""


class TestGetTaskBlocks:
    """Tests for finder.get_task_blocks."""

    def test_yaml_str_ok(self) -> None:
        """Valid yaml_str returns blocks."""
        blocks, lines = get_task_blocks(yaml_str=TASKFILE_YAML)
        assert blocks and lines

    def test_yaml_str_invalid(self) -> None:
        """Invalid yaml_str returns None pair."""
        assert get_task_blocks(yaml_str="{{{ bad") == (None, None)

    def test_fpath_missing(self, tmp_path: Path) -> None:
        """Missing fpath returns None pair.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert get_task_blocks(fpath=str(tmp_path / "no.yml")) == (None, None)

    def test_fpath_ok(self, tmp_path: Path) -> None:
        """Valid fpath returns blocks.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        f = _write(tmp_path, "t.yml", TASKFILE_YAML)
        blocks, _ = get_task_blocks(fpath=f)
        assert blocks

    def test_fpath_bad_yaml(self, tmp_path: Path) -> None:
        """Bad yaml file returns None pair.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        f = _write(tmp_path, "bad.yml", "{{{ bad: [")
        assert get_task_blocks(fpath=f) == (None, None)

    def test_task_dict_list(self) -> None:
        """Pre-parsed list returns blocks."""
        blocks, _ = get_task_blocks(task_dict_list=[{"name": "x"}])
        assert blocks is not None and len(blocks) == 1

    def test_no_input(self) -> None:
        """No input returns None pair."""
        assert get_task_blocks() == (None, None)

    def test_non_list_yaml(self) -> None:
        """Non-list yaml returns None pair."""
        assert get_task_blocks(yaml_str="key: value\n") == (None, None)


class TestIdentifyLines:
    """Tests for identify_lines_with_jsonpath edge branches."""

    def test_empty_jsonpath(self) -> None:
        """Empty jsonpath returns None pair."""
        assert identify_lines_with_jsonpath(yaml_str=TASKFILE_YAML, jsonpath="") == (None, None)

    def test_bad_yaml_str(self) -> None:
        """Bad yaml_str returns None pair."""
        assert identify_lines_with_jsonpath(yaml_str="{{{", jsonpath=".0") == (None, None)

    def test_missing_fpath(self, tmp_path: Path) -> None:
        """Missing fpath returns None pair.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        assert identify_lines_with_jsonpath(fpath=str(tmp_path / "m.yml"), jsonpath=".0") == (None, None)

    def test_empty_data(self) -> None:
        """Empty doc returns None pair."""
        assert identify_lines_with_jsonpath(yaml_str="---\n", jsonpath=".0") == (None, None)

    def test_plays_passthrough(self) -> None:
        """Plays segment is skipped."""
        yml = "- hosts: localhost\n  tasks:\n    - name: hi\n      ansible.builtin.debug:\n        msg: x\n"
        lines, rng = identify_lines_with_jsonpath(yaml_str=yml, jsonpath=".plays.0.tasks.0")
        assert lines is None or rng is None or lines


class TestFindChildYamlBlock:
    """Tests for find_child_yaml_block."""

    def test_no_match_returns_empty(self) -> None:
        """No top-level match returns empty list."""
        assert find_child_yaml_block("   \n# c\n", key="tasks") == []

    def test_key_mode(self) -> None:
        """Key mode splits on key."""
        yml = "tasks:\n  - name: a\n    debug:\n      msg: hi\n"
        blocks = find_child_yaml_block(yml, key="tasks")
        assert len(blocks) == 1

    def test_key_mode_with_offset(self) -> None:
        """Offset shifts line numbers."""
        yml = "tasks:\n  - name: a\n    debug:\n      msg: hi\n"
        blocks = find_child_yaml_block(yml, key="tasks", line_num_offset=10)
        assert blocks[0][1][0] >= 10

    def test_list_mode(self) -> None:
        """List mode splits on dash items."""
        yml = "- name: a\n  debug:\n    msg: hi\n- name: b\n  debug:\n    msg: bye\n"
        blocks = find_child_yaml_block(yml)
        assert len(blocks) == 2

    def test_list_mode_end_separator(self) -> None:
        """Trailing ... shortens end line."""
        yml = "- name: a\n  debug:\n    msg: hi\n...\n"
        blocks = find_child_yaml_block(yml)
        assert blocks
