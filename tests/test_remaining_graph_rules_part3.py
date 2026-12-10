"""Unit and integration tests for Phase 2J+K GraphRules.

Covers L056, R401, R402, R404, collection metadata rules (L087, L088,
L096, L103-L105), and plugin/schema rules (L089, L090, L095).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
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
from apme_engine.graph.scanner import scan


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
    file_path: str = "site.yml",
    line_start: int = 1,
) -> tuple[ContentGraph, str]:
    """Build a graph with a PLAYBOOK → PLAY, returning the play node id.

    Args:
        options: Play options dict.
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
