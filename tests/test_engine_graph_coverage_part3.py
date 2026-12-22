"""Unit tests for engine graph/model modules.

Covers finder, parser, utils, yaml_utils, scan_state, graph_opa_payload, model_loader, models.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

import pytest

from apme_engine.engine.models import (
    Arguments,
    Load,
    LoadType,
    Location,
    Playbook,
    YAMLDict,
    YAMLValue,
)
from apme_engine.engine.risk_models import (
    Annotation,
    RiskAnnotation,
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


class TestYamlUtilsExtra:
    """Tests for yaml_utils branches."""

    def test_nested_items(self) -> None:
        """Nested walk yields dict/list entries; others stop."""
        from apme_engine.engine.yaml_utils import _nested_items_path

        assert list(_nested_items_path(None)) == []  # type: ignore[arg-type]
        assert list(_nested_items_path("str")) == []  # type: ignore[arg-type]
        data: dict[object, object] = {"a": {"b": 1}, "l": [1, {"x": 2}]}
        items = list(_nested_items_path(data))
        assert len(items) >= 4

    def test_octal_new_and_represent(self) -> None:
        """Octal int construction and representation."""
        from apme_engine.engine.yaml_utils import OctalIntYAML11

        v = OctalIntYAML11(8)
        assert int(v) == 8
        rep = OctalIntYAML11.represent_octal(MagicMock(), OctalIntYAML11(8))
        assert rep is not None

    def test_custom_constructor(self) -> None:
        """Constructor preserves octal/hex in 1.1."""
        from apme_engine.engine.yaml_utils import CustomConstructor, FormattedYAML

        y = FormattedYAML(version=(1, 1))
        assert y.load("a: 0\n") is not None
        assert y.load("a: 0755\n") is not None
        assert y.load("a: 0x10\n") is not None
        # zero stays int
        c = CustomConstructor()
        assert c is not None

    def test_emitter_prefs(self) -> None:
        """Emitter setters and scalar style branches."""
        from apme_engine.engine.yaml_utils import FormattedEmitter, FormattedYAML

        y = FormattedYAML()
        y.Emitter = FormattedEmitter
        e = FormattedEmitter.__new__(FormattedEmitter)
        e._sequence_indent = 4
        e._sequence_dash_offset = 2
        e._root_is_sequence = True
        e.column = 0
        assert e._is_root_level_sequence is True
        assert e.best_sequence_indent == 2
        e.best_sequence_indent = 6
        assert e._sequence_indent == 6
        assert e.sequence_dash_offset == 0
        e.sequence_dash_offset = 3
        assert e._sequence_dash_offset == 3
        assert FormattedEmitter.add_octothorpe_protection("a#b") != "a#b"
        assert FormattedEmitter.drop_octothorpe_protection(FormattedEmitter.add_octothorpe_protection("a#b")) == "a#b"
        assert FormattedEmitter.add_octothorpe_protection(cast(str, 123)) == cast(str, 123)

    def test_formatted_yaml_versions(self) -> None:
        """Version string parsing and property fallback."""
        from apme_engine.engine.yaml_utils import FormattedYAML

        y = FormattedYAML(version=cast(tuple[int, int] | None, "1.1"))
        assert y.version == (1, 1)
        y.version = None
        assert y.version == (1, 1)
        y2 = FormattedYAML(
            config={
                "explicit_start": True,
                "explicit_end": False,
                "width": 80,
                "indent_sequences": False,
                "preferred_quote": "'",
                "min_spaces_inside": 0,
                "max_spaces_inside": 1,
            }
        )
        assert y2.sequence_indent == 2
        # version unset object
        y3 = FormattedYAML.__new__(FormattedYAML)
        assert y3.version is None
        y3.version = None

    def test_load_errors(self) -> None:
        """Load handles bad yaml, non-str, composer fallback."""
        from apme_engine.engine.yaml_utils import FormattedYAML

        y = FormattedYAML()
        with pytest.raises(NotImplementedError):
            y.load(Path("x"))
        assert y.load("{{{ bad: [") is None
        assert y.load("") is None
        # preamble comment preserved
        data = y.load("# header\n---\na: 1\n")
        assert data is not None

    def test_dumps_and_postprocess(self) -> None:
        """Dumps round-trips; postprocess cleans comments."""
        from apme_engine.engine.yaml_utils import FormattedYAML

        y = FormattedYAML()
        data = y.load("- name: hi\n  ansible.builtin.debug:\n    msg: hello # inline\n")
        assert data is not None
        out = y.dumps(data)
        assert "name" in out
        pp = FormattedYAML._post_process_yaml(
            "%YAML 1.1\n---\na: 1\n", strip_version_directive=True, strip_explicit_start=False
        )
        assert "%YAML" not in pp
        pp2 = FormattedYAML._post_process_yaml("---\na: 1\n", strip_explicit_start=True)
        assert pp2.strip()
        # whitespace-only lines removed in preprocess
        text, _ = y._pre_process_yaml("a: 1\n   \nb: 2\n")
        assert "   \n" not in text
        # predict indent
        assert y._predict_indent_length(["k"], "sub") > 0
        assert y._predict_indent_length([0], 1) >= 0
        # prevent wrapping flow style no-op on scalar
        y._prevent_wrapping_flow_style("scalar")

    def test_analyze_and_comment(self) -> None:
        """analyze_scalar empty path and write paths run."""
        from io import StringIO

        from apme_engine.engine.yaml_utils import FormattedYAML

        y = FormattedYAML()
        y.load("a: 1\n")
        stream = StringIO()
        y.dump({"a": 1}, stream)
        assert stream.getvalue()
        y2 = FormattedYAML()
        y2.version = (1, 1)
        s = StringIO()
        y2.dump({"mode": "0755"}, s)
        assert s.getvalue()


class TestScanStateExtra:
    """Tests for SingleScan branches."""

    def test_collection_local_path(self, tmp_path: Path) -> None:
        """Local collection path escaped in mappings.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.COLLECTION, name="/tmp/my col", root_dir=str(tmp_path))
        assert "__" in str(s._path_mappings.get("root_definitions", ""))
        assert s.get_src_root()

    def test_playbook_base_dir(self, tmp_path: Path) -> None:
        """Playbook with base_dir derives target name.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.PLAYBOOK, name="/base/site.yml", base_dir="/base", root_dir=str(tmp_path))
        assert s.target_playbook_name == "site.yml"

    def test_playbook_fullpath(self, tmp_path: Path) -> None:
        """Playbook without base_dir splits fullpath.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.PLAYBOOK, name="/base/playbooks/site.yml", root_dir=str(tmp_path))
        assert s.target_playbook_name

    def test_taskfile_branches(self, tmp_path: Path) -> None:
        """Taskfile yaml/base_dir/fullpath branches.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s1 = SingleScan(type=LoadType.TASKFILE, name="inline", taskfile_yaml=TASKFILE_YAML, root_dir=str(tmp_path))
        assert s1.taskfile_only is True
        s2 = SingleScan(
            type=LoadType.TASKFILE, name="/base/roles/r/tasks/main.yml", base_dir="/base", root_dir=str(tmp_path)
        )
        assert s2.target_taskfile_name == "roles/r/tasks/main.yml"
        s3 = SingleScan(type=LoadType.TASKFILE, name="/base/main.yml", root_dir=str(tmp_path))
        assert s3.target_taskfile_name

    def test_in_memory_names(self, tmp_path: Path) -> None:
        """Empty name with inline yaml becomes __in_memory__.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.PLAYBOOK, name="", playbook_yaml=PLAYBOOK_YAML, root_dir=str(tmp_path))
        assert s.name == "__in_memory__"
        s2 = SingleScan(type=LoadType.TASKFILE, name="", taskfile_yaml=TASKFILE_YAML, root_dir=str(tmp_path))
        assert s2.name == "__in_memory__"

    def test_unsupported_type(self, tmp_path: Path) -> None:
        """Unsupported scan type raises.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        with pytest.raises(ValueError, match="Unsupported"):
            SingleScan(type="bad", name="x", root_dir=str(tmp_path))

    def test_src_installed(self, tmp_path: Path) -> None:
        """is_src_installed checks index file.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        assert s.is_src_installed() is False
        idx = s._path_mappings.get("index")
        assert isinstance(idx, str)
        Path(idx).parent.mkdir(parents=True, exist_ok=True)
        Path(idx).write_text("{}")
        assert s.is_src_installed() is True
        s2 = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        s2._path_mappings = {}
        assert s2.get_src_root() == ""
        assert s2.is_src_installed() is False

    def test_create_load_missing_raises(self, tmp_path: Path) -> None:
        """Missing target path without yaml raises.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path), silent=True)
        with pytest.raises(ValueError, match="No such file"):
            s.create_load_file(LoadType.ROLE, "r", str(tmp_path / "missing"))

    def test_create_load_ok(self, tmp_path: Path) -> None:
        """create_load_file populates Load via mocked loader.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path), silent=True)
        with patch("apme_engine.engine.scan_state.load_object", return_value=None):
            ld = s.create_load_file(LoadType.ROLE, "r", str(tmp_path))
            assert ld.target_name == "r"

    def test_definition_path_and_source(self, tmp_path: Path) -> None:
        """Definition/source path delegates work.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        assert isinstance(s.get_definition_path("role", "r"), str)
        assert isinstance(s.get_source_path("role", "r"), str)
        assert isinstance(s.make_target_path("role", "r"), str)

    def test_load_definition_ext_cache(self, tmp_path: Path) -> None:
        """Cached mappings path restores without parser.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.models import Load as _Load
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path), silent=True)
        outdir = tmp_path / "defs"
        outdir.mkdir()
        ld = _Load(target_name="r", target_type="role", path=str(tmp_path))
        (outdir / "mappings.json").write_text(ld.dump())
        with (
            patch("apme_engine.engine.scan_state.load_object", return_value=None),
            patch.object(type(s), "get_definition_path", return_value=str(outdir)),
        ):
            s.load_definition_ext("role", "r", str(tmp_path))
            assert "role-r" in s.ext_definitions

    def test_load_definition_ext_no_parser(self, tmp_path: Path) -> None:
        """Missing parser raises ValueError.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        with (
            patch("apme_engine.engine.scan_state.load_object", return_value=None),
            patch.object(type(s), "get_definition_path", return_value=str(tmp_path / "nocache-xyz")),
            pytest.raises(ValueError, match="Parser not initialized"),
        ):
            s.load_definition_ext("role", "r", str(tmp_path))

    def test_load_definition_ext_parser_fail(self, tmp_path: Path) -> None:
        """Parser returning None raises.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.parser import Parser
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        s._parser = Parser()
        with (
            patch("apme_engine.engine.scan_state.load_object", return_value=None),
            patch.object(type(s), "get_definition_path", return_value=str(tmp_path / "nocache2")),
            patch.object(Parser, "run", return_value=None),
            pytest.raises(ValueError, match="Parser run failed"),
        ):
            s.load_definition_ext("role", "r", str(tmp_path))

    def test_set_load_root_and_definitions(self, tmp_path: Path) -> None:
        """Root load and definitions via mocked parser.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.parser import Parser
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.PROJECT, name="proj", root_dir=str(tmp_path))
        with patch("apme_engine.engine.scan_state.load_object", return_value=None):
            assert s._set_load_root(str(tmp_path)) is not None
        s2 = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        s2._parser = Parser()
        with (
            patch("apme_engine.engine.scan_state.load_object", return_value=None),
            patch.object(Parser, "run", return_value=({"definitions": {}}, Load())),
        ):
            s2.load_definitions_root(str(tmp_path))
            assert "definitions" in s2.root_definitions
        s3 = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        with (
            pytest.raises(ValueError, match="Parser not initialized"),
            patch("apme_engine.engine.scan_state.load_object", return_value=None),
        ):
            # need root load ok but no parser
            s3._set_load_root(str(tmp_path))
            s3.load_definitions_root(str(tmp_path))

    def test_target_object_and_graph(self, tmp_path: Path) -> None:
        """set_target_object picks single/matching; graph builds.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.engine.scan_state import SingleScan

        s = SingleScan(type=LoadType.PROJECT, name="proj", root_dir=str(tmp_path))
        s.root_definitions = {}
        s.set_target_object()
        pb = Playbook(key="k1", defined_in="site.yml")
        s.root_definitions = cast(YAMLDict, {"definitions": {"projects": [pb]}})
        s.type = "project"
        s.set_target_object()
        assert s.target_object is pb
        s.root_definitions = {"definitions": {}}
        s.build_content_graph()
        assert s.content_graph is not None
        with pytest.raises(ValueError, match="ContentGraph must be built"):
            SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path)).build_hierarchy_payload()
        payload = s.build_hierarchy_payload(scan_id="s1")
        assert payload["scan_id"] == "s1"
        s.apply_rules()
        assert s.findings is not None
        s.add_time_records({"a": 1})
        assert s.findings.metadata["time_records"] == {"a": 1}
        s2 = SingleScan(type=LoadType.ROLE, name="r", root_dir=str(tmp_path))
        s2.add_time_records({"a": 1})
        dep, ext, root = s.count_definitions()
        assert isinstance(dep, int)
        s.set_metadata({"version": "1", "hash": "h", "download_url": "u"}, [])
        assert s.version == "1"
        s.set_metadata_findings()
        assert s.findings is not None
        idx = tmp_path / "idx.json"
        idx.write_text("{}")
        s._path_mappings["index"] = str(idx)
        s.load_index()
        assert s.index == {}
        s._path_mappings["index"] = ""
        s.load_index()


class TestGraphOpaExtra:
    """Tests for graph_opa_payload uncovered branches."""

    def test_json_safe(self) -> None:
        """json_safe coerces nested and exotic values."""
        from apme_engine.engine.graph_opa_payload import json_safe

        assert json_safe(None) is None
        assert json_safe("a") == "a"
        assert json_safe(cast(YAMLValue, [1, {"k": (2, 3)}]))
        assert json_safe({"a": 1}) == {"a": 1}
        assert isinstance(json_safe(cast(YAMLValue, object())), str)

    def test_location_to_dict(self) -> None:
        """None/empty yield None; valid yields dict."""
        from apme_engine.engine.graph_opa_payload import _location_to_dict

        assert _location_to_dict(None) is None
        assert _location_to_dict(Location()) is None
        d = _location_to_dict(Location(type="file", value="/a"))
        assert d is not None and d["value"] == "/a"

    def test_annotation_plain(self) -> None:
        """Non-risk annotation yields empty risk_type."""
        from apme_engine.engine.graph_opa_payload import annotation_to_dict

        d = annotation_to_dict(Annotation(key="k", type="t"))
        assert d["risk_type"] == ""

    def test_annotation_risk_full(self) -> None:
        """Risk annotation serializes detail fields."""
        from apme_engine.engine.graph_opa_payload import annotation_to_dict

        anno = RiskAnnotation(risk_type="cmd_exec", key="k")
        anno.command = Arguments(raw="echo hi")
        anno.exec_files = [Location(type="file", value="/bin/echo")]
        anno.src = Location(type="file", value="/s")
        anno.dest = Location(type="file", value="/d")
        anno.is_mutable_src = True
        anno.pkg = "nginx"  # type: ignore[attr-defined]
        anno.version = "1.0"  # type: ignore[attr-defined]
        anno.path = Location(type="file", value="/p")  # type: ignore[attr-defined]
        anno.is_mutable_key = True  # type: ignore[attr-defined]
        d = annotation_to_dict(anno)
        assert d["risk_type"] == "cmd_exec"
        assert d["command"] == "echo hi"
        assert d["pkg"] == "nginx"

    def test_content_node_unknown(self) -> None:
        """Unknown node type yields empty dict."""
        from apme_engine.engine.graph_opa_payload import content_node_to_opa_dict
        from apme_engine.graph.content_graph import ContentNode, NodeIdentity, NodeType

        n = ContentNode(identity=NodeIdentity(path="v.yml", node_type=NodeType.VARS_FILE))
        assert content_node_to_opa_dict(n) == {}

    def test_play_fallback_line(self) -> None:
        """Play without line uses index option."""
        from apme_engine.engine.graph_opa_payload import content_node_to_opa_dict
        from apme_engine.graph.content_graph import ContentNode, NodeIdentity, NodeType

        n = ContentNode(
            identity=NodeIdentity(path="s.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="s.yml",
            name="p",
            options={"index": 2},
        )
        d = content_node_to_opa_dict(n)
        assert d["line"] == [3, 3]

    def test_task_annotations_and_raw(self) -> None:
        """Task annotations guarded; _raw aliased."""
        from apme_engine.engine.graph_opa_payload import content_node_to_opa_dict
        from apme_engine.graph.content_graph import ContentNode, NodeIdentity, NodeType

        n = ContentNode(
            identity=NodeIdentity(path="s.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="s.yml",
            module="ansible.builtin.meta",
            module_options={"_raw": "flush_handlers"},
            options={"when": "x", "bogus": 1},
            annotations=[Annotation(key="k")],
        )
        d = content_node_to_opa_dict(n)
        assert cast(YAMLDict, d["module_options"])["_raw_params"] == "flush_handlers"
        assert "bogus" not in cast(YAMLDict, d["options"])

    def test_hierarchy_auto_scan_id(self) -> None:
        """Empty scan_id autogenerated."""
        from apme_engine.engine.graph_opa_payload import _extract_collections, build_hierarchy_from_graph
        from apme_engine.graph.content_graph import ContentGraph

        p = build_hierarchy_from_graph(ContentGraph(), scan_type="role", scan_name="r")
        assert p["scan_id"]
        assert _extract_collections([{"nodes": "bad"}]) == []
        assert (
            _extract_collections([{"nodes": [{"type": "taskcall", "module": "bad mod", "original_module": 1}]}]) == []
        )
        assert _extract_collections([{"nodes": [{"type": "taskcall", "module": "ansible.builtin.debug"}]}]) == []
        assert _extract_collections([{"nodes": [{"type": "taskcall", "module": "community.general.x"}]}]) == [
            "community.general"
        ]
