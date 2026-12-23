"""Unit and integration tests for Phase 2J+K GraphRules.

Covers L056, R401, R402, R404, collection metadata rules (L087, L088,
L096, L103-L105), and plugin/schema rules (L089, L090, L095).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apme_engine.engine.graph_builder import GraphBuilder, _find_play_key_line, _find_play_lines
from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rules.L056_sanity_graph import SanityGraphRule
from apme_engine.graph.rules.L074_no_dashes_in_role_name_graph import NoDashesInRoleNameGraphRule
from apme_engine.graph.rules.L087_collection_license_graph import CollectionLicenseGraphRule
from apme_engine.graph.rules.L088_collection_readme_graph import CollectionReadmeGraphRule
from apme_engine.graph.rules.L095_schema_validation_graph import SchemaValidationGraphRule
from apme_engine.graph.rules.L103_galaxy_changelog_graph import GalaxyChangelogGraphRule
from apme_engine.graph.rules.L105_galaxy_repository_graph import GalaxyRepositoryGraphRule
from apme_engine.graph.rules.R401_list_all_inbound_src_graph import ListAllInboundSrcGraphRule
from apme_engine.graph.scanner import graph_report_to_violations, scan
from apme_engine.violation_identity import deduplicate_violations


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        file_path: Source file path.
        line_start: Starting line number.
        path: YAML path identity.

    Returns:
        Tuple of ``(graph, task_node_id)``.
    """
    g = ContentGraph()
    pb = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.TASK),
        file_path=file_path,
        line_start=line_start,
        module=module,
        module_options=module_options or {},
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


def _make_collection(
    *,
    path: str = "mycollection/galaxy.yml",
    file_path: str = "mycollection/galaxy.yml",
    line_start: int = 1,
    collection_files: list[str] | None = None,
    collection_metadata: YAMLDict | None = None,
    collection_meta_runtime: YAMLDict | None = None,
) -> tuple[ContentGraph, str]:
    """Build a graph with a single owned COLLECTION node.

    Args:
        path: Node identity path.
        file_path: galaxy.yml path for location metadata.
        line_start: Starting line in ``file_path``.
        collection_files: Relative paths inside the collection.
        collection_metadata: Parsed galaxy.yml mapping.
        collection_meta_runtime: Parsed meta/runtime.yml mapping.

    Returns:
        Tuple of ``(graph, collection_node_id)``.
    """
    g = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.COLLECTION),
        file_path=file_path,
        line_start=line_start,
        collection_files=list(collection_files or []),
        collection_metadata=dict(collection_metadata or {}),
        collection_meta_runtime=dict(collection_meta_runtime or {}),
        scope=NodeScope.OWNED,
    )
    g.add_node(node)
    return g, node.node_id


def _make_play(
    *,
    options: YAMLDict | None = None,
    schema_errors: list[YAMLDict] | None = None,
    file_path: str = "site.yml",
    line_start: int = 1,
) -> tuple[ContentGraph, str]:
    """Build a graph with a PLAYBOOK → PLAY, returning the play node id.

    Args:
        options: Play options dict.
        schema_errors: Structural loading errors preserved on the play.
        file_path: Source file path.
        line_start: Starting line number.

    Returns:
        Tuple of ``(graph, play_node_id)``.
    """
    g = ContentGraph()
    pb = ContentNode(
        identity=NodeIdentity(path=file_path, node_type=NodeType.PLAYBOOK),
        file_path=file_path,
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path=f"{file_path}/plays[0]", node_type=NodeType.PLAY),
        file_path=file_path,
        line_start=line_start,
        options=dict(options or {}),
        schema_errors=list(schema_errors or []),
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    return g, play.node_id


def _build_graph_from_collection(col_root: Path) -> ContentGraph:
    """Load a collection via model_loader and build a ContentGraph.

    Args:
        col_root: Path to the collection root on disk.

    Returns:
        ContentGraph with the collection node populated from disk.
    """
    from apme_engine.engine.model_loader import load_collection

    coll = load_collection(str(col_root), basedir=str(col_root.parent.parent), load_children=False)
    defs: dict[str, object] = {
        "root": {
            "definitions": {
                "collections": [coll],
            },
        },
    }
    builder = GraphBuilder(defs, {})
    return builder.build()


def _build_graph_from_playbook(playbook_yaml: str) -> ContentGraph:
    """Load playbook YAML via model_loader and build a ContentGraph.

    Args:
        playbook_yaml: Raw playbook YAML text.

    Returns:
        ContentGraph built from the loaded playbook.
    """
    from apme_engine.engine.model_loader import load_playbook
    from apme_engine.engine.models import ObjectList

    pb = load_playbook(path="playbook.yml", yaml_str=playbook_yaml)
    definitions: dict[str, object] = {"playbooks": ObjectList(items=[pb])}
    return GraphBuilder({"definitions": definitions, "mappings": None}, {}).build()


def _make_source_collection(tmp_path: Path, *, with_license: bool = True, with_changelog: bool = True) -> Path:
    """Create a minimal source-tree collection layout.

    Args:
        tmp_path: Pytest temporary directory fixture.
        with_license: Whether to include a LICENSE file.
        with_changelog: Whether to include a CHANGELOG file.

    Returns:
        Path to the collection root directory.
    """
    col_root = tmp_path / "testns" / "testcol"
    col_root.mkdir(parents=True)
    (col_root / "galaxy.yml").write_text(
        "namespace: testns\nname: testcol\nversion: 1.0.0\nrepository: https://github.com/example/testcol\n"
    )
    (col_root / "README.md").write_text("# Test Collection\n")
    if with_license:
        (col_root / "LICENSE").write_text("MIT\n")
    if with_changelog:
        (col_root / "CHANGELOG.md").write_text("# Changelog\n")
    (col_root / "meta").mkdir()
    (col_root / "meta" / "runtime.yml").write_text("requires_ansible: '>=2.14'\n")
    return col_root


def _make_role(
    *,
    name: str = "my_role",
    role_fqcn: str = "",
    file_path: str = "roles/my_role",
) -> tuple[ContentGraph, str]:
    """Build a graph with a single ROLE node.

    Args:
        name: Role display name.
        role_fqcn: Fully-qualified collection name for the role.
        file_path: File path for location metadata.

    Returns:
        Tuple of ``(graph, role_node_id)``.
    """
    g = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path=file_path, node_type=NodeType.ROLE),
        file_path=file_path,
        name=name,
        role_fqcn=role_fqcn,
        scope=NodeScope.OWNED,
    )
    g.add_node(node)
    return g, node.node_id


class TestSchemaValidationGraphRule:
    """Tests for L095 SchemaValidationGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> SchemaValidationGraphRule:
        """Create a rule instance.

        Returns:
            A SchemaValidationGraphRule.
        """
        return SchemaValidationGraphRule()

    def test_match_play_with_options(self, rule: SchemaValidationGraphRule) -> None:
        """Match PLAY nodes with non-empty options.

        Args:
            rule: Rule instance under test.
        """
        g0, nid0 = _make_play(options={})
        assert not rule.match(g0, nid0)

        g1, nid1 = _make_play(options={"hosts": "all"})
        assert rule.match(g1, nid1)

    def test_match_collection_with_metadata(self, rule: SchemaValidationGraphRule) -> None:
        """Match COLLECTION nodes with non-empty metadata.

        Args:
            rule: Rule instance under test.
        """
        g0, nid0 = _make_collection(collection_metadata={})
        assert not rule.match(g0, nid0)

        g1, nid1 = _make_collection(collection_metadata={"namespace": "ns"})
        assert rule.match(g1, nid1)

    def test_task_not_matched(self, rule: SchemaValidationGraphRule) -> None:
        """TASK nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert not rule.match(g, nid)

    def test_play_pass_known_keywords(self, rule: SchemaValidationGraphRule) -> None:
        """All recognized play keywords → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(options={"hosts": "all", "gather_facts": False, "serial": 1})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_play_violation_unknown_key(self, rule: SchemaValidationGraphRule) -> None:
        """Unknown play keyword → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(options={"hosts": "all", "bogus_key": True})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        unknown = result.detail["unknown_keys"]
        assert isinstance(unknown, list)
        assert "bogus_key" in unknown

    def test_match_play_with_schema_errors(self, rule: SchemaValidationGraphRule) -> None:
        """Match PLAY nodes carrying preserved schema errors even without options.

        Args:
            rule: Rule instance under test.
        """
        g0, nid0 = _make_play(options={}, schema_errors=[])
        assert not rule.match(g0, nid0)

        g1, nid1 = _make_play(
            options={},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4}],
        )
        assert rule.match(g1, nid1)

    def test_play_pass_no_schema_errors(self, rule: SchemaValidationGraphRule) -> None:
        """Valid play structure with no schema errors → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(options={"hosts": "all"})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_play_violation_schema_error(self, rule: SchemaValidationGraphRule) -> None:
        """Structural task-section error → violation at the section line.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(
            options={"hosts": "all"},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4}],
            line_start=2,
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        violations = result.detail["violations"]
        assert isinstance(violations, list)
        assert len(violations) == 1
        assert isinstance(violations[0], dict)
        assert violations[0]["message"] == "tasks must be a sequence, got mapping"
        assert violations[0]["file"] == "site.yml"
        assert violations[0]["line"] == 4
        assert violations[0]["section"] == "tasks"

    def test_play_violation_schema_error_without_line_uses_play_line(
        self,
        rule: SchemaValidationGraphRule,
    ) -> None:
        """Schema error without a source line falls back to the play's start line.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(
            options={},
            schema_errors=[{"section": "handlers", "message": "handlers must be a sequence, got string"}],
            line_start=7,
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        violations = result.detail["violations"]
        assert isinstance(violations, list)
        assert isinstance(violations[0], dict)
        assert violations[0]["line"] == 7

    def test_play_violation_schema_and_unknown_key(self, rule: SchemaValidationGraphRule) -> None:
        """Schema errors and unknown keys are reported together.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(
            options={"hosts": "all", "bogus_key": True},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4}],
            line_start=2,
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["unknown_keys"] == ["bogus_key"]
        violations = result.detail["violations"]
        assert isinstance(violations, list)
        assert len(violations) == 2
        assert isinstance(violations[0], dict)
        assert isinstance(violations[1], dict)
        assert violations[0]["section"] == "tasks"
        assert violations[1]["line"] == 2

    def test_play_schema_error_flattens_with_play_scope(self, rule: SchemaValidationGraphRule) -> None:
        """Structural play findings flatten with play scope, not task scope.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_play(
            options={"hosts": "all"},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4}],
            line_start=2,
        )
        report = scan(g, [rule])
        violations = graph_report_to_violations(report)
        assert len(violations) == 1
        assert violations[0]["scope"] == "play"

    def test_unknown_play_key_flattens_with_play_scope(self, rule: SchemaValidationGraphRule) -> None:
        """An unknown play keyword keeps play scope instead of the task default.

        Args:
            rule: Rule instance under test.
        """
        g, _nid = _make_play(options={"hosts": "all", "bogus_key": True})
        report = scan(g, [rule])
        violations = graph_report_to_violations(report)
        assert len(violations) == 1
        assert violations[0]["scope"] == "play"

    def test_same_line_play_findings_survive_dedup_and_ledger(self, rule: SchemaValidationGraphRule) -> None:
        """A schema error and an unknown key on one line keep distinct identities.

        Args:
            rule: Rule instance under test.
        """
        g, _nid = _make_play(
            options={"hosts": "all", "bogus_key": True},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 2}],
            line_start=2,
        )
        report = scan(g, [rule])
        violations = graph_report_to_violations(report)
        assert len(violations) == 2
        assert len(deduplicate_violations(violations)) == 2
        g.register_violations(violations, pass_number=0)
        assert len(g.query_violations(status="open")) == 2

    def test_collection_pass_all_required(self, rule: SchemaValidationGraphRule) -> None:
        """galaxy.yml with all required keys → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={"namespace": "ns", "name": "col", "version": "1.0.0"},
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_collection_violation_missing_namespace(self, rule: SchemaValidationGraphRule) -> None:
        """galaxy.yml missing namespace → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={"name": "col", "version": "1.0.0"},
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        missing = result.detail["missing_keys"]
        assert isinstance(missing, list)
        assert "namespace" in missing

    def test_collection_manifest_json(self, rule: SchemaValidationGraphRule) -> None:
        """MANIFEST.json with all required keys under collection_info → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={
                "collection_info": {"namespace": "ns", "name": "col", "version": "1.0.0"},
            },
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False


_INVALID_TASK_SECTION_PLAYBOOK = """\
---
- name: Supply an invalid task sequence
  hosts: apme_fixture_hosts
  tasks:
    ansible.builtin.debug:
      msg: fixture

- name: Named clean fixture play
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: Show fixture label
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
"""

_CLEAN_PLAYBOOK = """\
---
- name: Named clean fixture play
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: Show fixture label
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
"""


class TestL095PlaybookSchemaIntegration:
    """End-to-end L095 coverage for malformed play task sections."""

    def test_invalid_task_section_preserved_and_reported(self) -> None:
        """A mapping task section is preserved by the loader and reported at its line."""
        graph = _build_graph_from_playbook(_INVALID_TASK_SECTION_PLAYBOOK)
        play_nodes = sorted(graph.nodes(NodeType.PLAY), key=lambda node: node.line_start)
        assert len(play_nodes) == 2
        assert play_nodes[0].schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4},
        ]
        assert play_nodes[1].schema_errors == []

        report = scan(graph, [SchemaValidationGraphRule()])
        results = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(results) == 1
        detail = results[0].detail
        assert detail is not None
        violations = detail["violations"]
        assert isinstance(violations, list)
        assert len(violations) == 1
        assert isinstance(violations[0], dict)
        assert violations[0]["message"] == "tasks must be a sequence, got mapping"
        assert violations[0]["file"] == "playbook.yml"
        assert violations[0]["line"] == 4

    def test_clean_playbook_not_reported(self) -> None:
        """The clean control play produces no L095 finding."""
        graph = _build_graph_from_playbook(_CLEAN_PLAYBOOK)
        report = scan(graph, [SchemaValidationGraphRule()])
        results = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert results == []

    def test_skipped_earlier_play_keeps_later_line_attribution(self) -> None:
        """A skipped malformed play does not shift the next play's section line."""
        playbook = (
            "---\n"
            "- not_a_play: true\n"
            "- name: Real play\n"
            "  hosts: localhost\n"
            "  tasks:\n"
            "    ansible.builtin.debug:\n"
            "      msg: fixture\n"
        )
        graph = _build_graph_from_playbook(playbook)
        play_nodes = list(graph.nodes(NodeType.PLAY))
        assert len(play_nodes) == 1
        assert play_nodes[0].schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 5},
        ]

    def test_indented_root_playbook_reports_section_line(self) -> None:
        """An indented root play sequence still yields the section's line."""
        playbook = (
            "---\n"
            "  - name: Indented play\n"
            "    hosts: localhost\n"
            "    tasks:\n"
            "      ansible.builtin.debug:\n"
            "        msg: fixture\n"
        )
        graph = _build_graph_from_playbook(playbook)
        play_nodes = list(graph.nodes(NodeType.PLAY))
        assert len(play_nodes) == 1
        assert play_nodes[0].schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4},
        ]

    def test_quoted_task_key_reports_section_line(self) -> None:
        """A quoted task-section key is located instead of falling back to play start."""
        playbook = (
            '---\n- name: Quoted key\n  hosts: localhost\n  "tasks":\n    ansible.builtin.debug:\n      msg: fixture\n'
        )
        graph = _build_graph_from_playbook(playbook)
        play_nodes = list(graph.nodes(NodeType.PLAY))
        assert len(play_nodes) == 1
        assert play_nodes[0].schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4},
        ]

    def test_wide_play_dash_reports_section_line(self) -> None:
        """Extra spaces after the play dash do not point the finding at the play start."""
        playbook = (
            "---\n"
            "-   name: Wide dash\n"
            "    hosts: localhost\n"
            "    tasks:\n"
            "      ansible.builtin.debug:\n"
            "        msg: fixture\n"
        )
        graph = _build_graph_from_playbook(playbook)
        play_nodes = list(graph.nodes(NodeType.PLAY))
        assert len(play_nodes) == 1
        assert play_nodes[0].schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4},
        ]

    def test_apply_yaml_clears_corrected_schema_error(self) -> None:
        """Correcting a malformed section through apply_yaml removes the stale error."""
        graph = _build_graph_from_playbook(_INVALID_TASK_SECTION_PLAYBOOK)
        play = next(node for node in graph.nodes(NodeType.PLAY) if node.schema_errors)
        fixed = "- name: Supply an invalid task sequence\n  hosts: apme_fixture_hosts\n  tasks: []\n"
        assert graph.apply_yaml(play.node_id, fixed)
        assert play.schema_errors == []
        report = scan(graph, [SchemaValidationGraphRule()])
        results = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert results == []

    def test_apply_yaml_clears_removed_schema_section(self) -> None:
        """Removing a malformed section from a full-play edit clears its error."""
        graph = _build_graph_from_playbook(_INVALID_TASK_SECTION_PLAYBOOK)
        play = next(node for node in graph.nodes(NodeType.PLAY) if node.schema_errors)
        removed = "- name: Supply an invalid task sequence\n  hosts: apme_fixture_hosts\n"
        assert graph.apply_yaml(play.node_id, removed)
        assert play.schema_errors == []

    def test_apply_yaml_keeps_error_when_section_stays_malformed(self) -> None:
        """A full-play edit to another field does not hide a still-malformed section."""
        graph = _build_graph_from_playbook(_INVALID_TASK_SECTION_PLAYBOOK)
        play = next(node for node in graph.nodes(NodeType.PLAY) if node.schema_errors)
        still_bad = (
            "- name: Renamed invalid task sequence\n"
            "  hosts: apme_fixture_hosts\n"
            "  tasks:\n"
            "    ansible.builtin.debug:\n"
            "      msg: fixture\n"
        )
        assert graph.apply_yaml(play.node_id, still_bad)
        assert play.schema_errors == [
            {"section": "tasks", "message": "tasks must be a sequence, got mapping", "line": 4},
        ]
        report = scan(graph, [SchemaValidationGraphRule()])
        results = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(results) == 1

    def test_header_edit_preserves_section_error_outside_fragment(self) -> None:
        """A header-only edit cannot clear a section it never contained."""
        graph, nid = _make_play(
            options={"hosts": "all"},
            schema_errors=[{"section": "tasks", "message": "tasks must be a sequence, got mapping"}],
        )
        play = graph.get_node(nid)
        assert play is not None
        play.yaml_lines = "- name: Header only\n  hosts: all\n"
        assert play.update_from_yaml("- name: Header only\n  hosts: localhost\n  become: true\n")
        assert play.schema_errors == [{"section": "tasks", "message": "tasks must be a sequence, got mapping"}]

    def test_external_alias_placeholder_is_not_a_shape_error(self) -> None:
        """A sanitized external alias keeps its resolved shape instead of erroring."""
        graph, nid = _make_play(options={"hosts": "all"})
        play = graph.get_node(nid)
        assert play is not None
        original = "- name: Alias play\n  hosts: all\n  tasks: *common\n"
        play.yaml_lines = original
        assert play.update_from_yaml("- name: Alias play\n  hosts: localhost\n  tasks: *common\n")
        assert play.schema_errors == []


class TestPlayLineHelpers:
    """Source-line helpers used by L095 schema diagnostics."""

    def test_find_play_lines_ignores_nested_sequences(self) -> None:
        """Nested task list items are not mistaken for plays."""
        content = "---\n- name: one\n  tasks:\n    - name: nested\n- name: two\n"
        assert _find_play_lines(content, 0) == (2, 4)
        assert _find_play_lines(content, 1) == (5, 5)

    def test_find_play_lines_handles_indented_root_sequence(self) -> None:
        """A root play sequence indented as a whole is still located."""
        content = "---\n  - name: one\n    hosts: localhost\n  - name: two\n    hosts: localhost\n"
        assert _find_play_lines(content, 0) == (2, 3)
        assert _find_play_lines(content, 1) == (4, 5)

    def test_find_play_lines_out_of_range(self) -> None:
        """An unknown play index returns the documented sentinel."""
        assert _find_play_lines("- name: one\n", 1) == (0, 0)

    def test_find_play_key_line_matches_quoted_keys(self) -> None:
        """Single- and double-quoted section keys are located."""
        content = "- name: play\n  hosts: localhost\n  'tasks':\n    debug: {}\n"
        assert _find_play_key_line(content, 1, 4, "tasks") == 3
        assert _find_play_key_line(content.replace("'tasks'", '"tasks"'), 1, 4, "tasks") == 3

    def test_find_play_key_line_keeps_key_column_after_wide_dash(self) -> None:
        """Extra spaces after the play dash do not hide sibling section keys."""
        content = "---\n-   hosts: localhost\n    gather_facts: false\n    tasks:\n      debug: {}\n"
        assert _find_play_key_line(content, 2, 5, "tasks") == 4


class TestPhase2JKScanner:
    """Integration tests for L056 and R401 through the graph scanner."""

    def test_l056_via_scanner(self) -> None:
        """L056 fires for ``.git/`` path through scanner."""
        g, _ = _make_task(file_path="project/.git/config")
        report = scan(g, [SanityGraphRule()])
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) == 1

    def test_r401_via_scanner(self) -> None:
        """R401 fires for playbook with inbound tasks."""
        g, _ = _make_task(
            module="ansible.builtin.get_url",
            module_options={"url": "https://example.com/x", "dest": "/tmp/"},
        )
        report = scan(g, [ListAllInboundSrcGraphRule()])
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) == 1


class TestSourceTreeCollectionRules:
    """Verify collection rules fire on graphs built from source-tree collections."""

    def test_l087_fires_without_license(self, tmp_path: Path) -> None:
        """L087 fires when LICENSE is missing from a source-tree collection.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path, with_license=False)
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [CollectionLicenseGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations, "L087 should fire when LICENSE is missing"

    def test_l087_passes_with_license(self, tmp_path: Path) -> None:
        """L087 passes when LICENSE exists in a source-tree collection.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path, with_license=True)
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [CollectionLicenseGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert not violations, "L087 should pass when LICENSE is present"

    def test_l088_fires_without_readme(self, tmp_path: Path) -> None:
        """L088 fires when README is missing from a source-tree collection.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path)
        (col_root / "README.md").unlink()
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [CollectionReadmeGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations, "L088 should fire when README is missing"

    def test_l103_fires_without_changelog(self, tmp_path: Path) -> None:
        """L103 fires when CHANGELOG is missing from a source-tree collection.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path, with_changelog=False)
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [GalaxyChangelogGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations, "L103 should fire when CHANGELOG is missing"

    def test_l103_passes_with_changelog(self, tmp_path: Path) -> None:
        """L103 passes when CHANGELOG exists in a source-tree collection.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path, with_changelog=True)
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [GalaxyChangelogGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert not violations, "L103 should pass when CHANGELOG is present"

    def test_l105_passes_with_repository(self, tmp_path: Path) -> None:
        """L105 passes when galaxy.yml has a repository key.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path)
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [GalaxyRepositoryGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert not violations, "L105 should pass when repository key is present"

    def test_l105_fires_without_repository(self, tmp_path: Path) -> None:
        """L105 fires when galaxy.yml lacks a repository key.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path)
        (col_root / "galaxy.yml").write_text("namespace: testns\nname: testcol\nversion: 1.0.0\n")
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [GalaxyRepositoryGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations, "L105 should fire when repository key is missing"

    def test_l095_collection_schema(self, tmp_path: Path) -> None:
        """L095 validates required galaxy.yml keys from source-tree metadata.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        col_root = _make_source_collection(tmp_path)
        (col_root / "galaxy.yml").write_text("name: testcol\nversion: 1.0.0\n")
        graph = _build_graph_from_collection(col_root)
        report = scan(graph, [SchemaValidationGraphRule()], owned_only=False)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations, "L095 should fire when namespace is missing from galaxy.yml"


class TestNoDashesInRoleNameGraphRule:
    """Tests for L074 NoDashesInRoleNameGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NoDashesInRoleNameGraphRule:
        """Create a rule instance.

        Returns:
            A NoDashesInRoleNameGraphRule.
        """
        return NoDashesInRoleNameGraphRule()

    def test_violation_dash_in_name(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """Role name with dashes triggers violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_role(name="my-web-role")
        assert rule.match(g, nid)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["role_name"] == "my-web-role"

    def test_violation_dash_in_fqcn(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """Role FQCN with dashes triggers violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_role(role_fqcn="ns.col.my-role")
        assert rule.match(g, nid)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_pass_underscore_name(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """Role name with underscores passes.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_role(name="my_web_role")
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_task_not_matched(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """TASK nodes are not matched by this rule.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert not rule.match(g, nid)
