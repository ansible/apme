"""Unit and integration tests for Phase 2J+K GraphRules.

Covers L056, R401, R402, R404, collection metadata rules (L087, L088,
L096, L103-L105), and plugin/schema rules (L089, L090, L095).
"""

from __future__ import annotations

import pytest

from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rules.L089_plugin_type_hints_graph import PluginTypeHintsGraphRule
from apme_engine.graph.rules.L090_plugin_file_size_graph import PluginFileSizeGraphRule
from apme_engine.graph.rules.L103_galaxy_changelog_graph import GalaxyChangelogGraphRule
from apme_engine.graph.rules.L104_galaxy_runtime_graph import GalaxyRuntimeGraphRule
from apme_engine.graph.rules.L105_galaxy_repository_graph import GalaxyRepositoryGraphRule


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


def _make_module(
    *,
    path: str = "plugins/modules/my_module.py",
    file_path: str = "plugins/modules/my_module.py",
    name: str = "ns.col.my_module",
    module_line_count: int = 100,
    module_functions_without_return_type: list[str] | None = None,
) -> tuple[ContentGraph, str]:
    """Build a graph with a single owned MODULE node.

    Args:
        path: Node identity path.
        file_path: Source file path.
        name: Module FQCN.
        module_line_count: Line count of the plugin file.
        module_functions_without_return_type: Functions missing return types.

    Returns:
        Tuple of ``(graph, module_node_id)``.
    """
    g = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.MODULE),
        file_path=file_path,
        name=name,
        module_line_count=module_line_count,
        module_functions_without_return_type=list(module_functions_without_return_type or []),
        scope=NodeScope.OWNED,
    )
    g.add_node(node)
    return g, node.node_id


class TestGalaxyChangelogGraphRule:
    """Tests for L103 GalaxyChangelogGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> GalaxyChangelogGraphRule:
        """Create a rule instance.

        Returns:
            A GalaxyChangelogGraphRule.
        """
        return GalaxyChangelogGraphRule()

    def test_violation_without_changelog(self, rule: GalaxyChangelogGraphRule) -> None:
        """No CHANGELOG* → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["galaxy.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_pass_with_changelog(self, rule: GalaxyChangelogGraphRule) -> None:
        """Root-level CHANGELOG.rst passes.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["CHANGELOG.rst"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_nested_changelog_does_not_satisfy(self, rule: GalaxyChangelogGraphRule) -> None:
        """``docs/CHANGELOG.md`` should not satisfy the root-level requirement.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["docs/CHANGELOG.md", "galaxy.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True


class TestGalaxyRuntimeGraphRule:
    """Tests for L104 GalaxyRuntimeGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> GalaxyRuntimeGraphRule:
        """Create a rule instance.

        Returns:
            A GalaxyRuntimeGraphRule.
        """
        return GalaxyRuntimeGraphRule()

    def test_pass_meta_runtime_yml_path(self, rule: GalaxyRuntimeGraphRule) -> None:
        """Listed ``meta/runtime.yml`` passes.

        Args:
            rule: Rule instance under test.
        """
        for entry in ("meta/runtime.yml", "meta/runtime.yaml", r"meta\runtime.yml"):
            g, nid = _make_collection(collection_files=[entry])
            result = rule.process(g, nid)
            assert result is not None
            assert result.verdict is False, entry

    def test_nested_meta_runtime_does_not_satisfy(self, rule: GalaxyRuntimeGraphRule) -> None:
        """Nested ``vendor/ns/col/meta/runtime.yml`` is not the collection's own.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["vendor/ns/col/meta/runtime.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_violation_missing_runtime(self, rule: GalaxyRuntimeGraphRule) -> None:
        """No runtime file → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["galaxy.yml", "plugins/modules/x.py"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True


class TestGalaxyRepositoryGraphRule:
    """Tests for L105 GalaxyRepositoryGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> GalaxyRepositoryGraphRule:
        """Create a rule instance.

        Returns:
            A GalaxyRepositoryGraphRule.
        """
        return GalaxyRepositoryGraphRule()

    def test_match_requires_metadata(self, rule: GalaxyRepositoryGraphRule) -> None:
        """Match when ``collection_metadata`` is non-empty.

        Args:
            rule: Rule instance under test.
        """
        g0, n0 = _make_collection(collection_metadata={})
        assert not rule.match(g0, n0)
        g1, n1 = _make_collection(collection_metadata={"namespace": "x"})
        assert rule.match(g1, n1)

    def test_violation_missing_repository(self, rule: GalaxyRepositoryGraphRule) -> None:
        """No repository key → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_metadata={"namespace": "ns", "name": "n"})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_violation_empty_repository(self, rule: GalaxyRepositoryGraphRule) -> None:
        """Empty string repository → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_metadata={"repository": "  "})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_pass_with_repository(self, rule: GalaxyRepositoryGraphRule) -> None:
        """Non-empty repository (flat galaxy.yml) → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={"repository": "https://github.com/org/repo"},
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_pass_manifest_json_repository(self, rule: GalaxyRepositoryGraphRule) -> None:
        """Non-empty repository inside MANIFEST.json ``collection_info`` → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={
                "collection_info": {
                    "namespace": "ns",
                    "name": "col",
                    "repository": "https://github.com/ns/col",
                },
            },
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_violation_manifest_json_missing_repository(self, rule: GalaxyRepositoryGraphRule) -> None:
        """MANIFEST.json ``collection_info`` without ``repository`` → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(
            collection_metadata={
                "collection_info": {"namespace": "ns", "name": "col"},
            },
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True


class TestPluginTypeHintsGraphRule:
    """Tests for L089 PluginTypeHintsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> PluginTypeHintsGraphRule:
        """Create a rule instance.

        Returns:
            A PluginTypeHintsGraphRule.
        """
        return PluginTypeHintsGraphRule()

    def test_match_requires_module_with_missing_hints(self, rule: PluginTypeHintsGraphRule) -> None:
        """Match only MODULE nodes with functions missing return types.

        Args:
            rule: Rule instance under test.
        """
        g_ok, nid_ok = _make_module(module_functions_without_return_type=[])
        assert not rule.match(g_ok, nid_ok)

        g_bad, nid_bad = _make_module(module_functions_without_return_type=["run"])
        assert rule.match(g_bad, nid_bad)

    def test_task_not_matched(self, rule: PluginTypeHintsGraphRule) -> None:
        """TASK nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert not rule.match(g, nid)

    def test_violation_missing_hints(self, rule: PluginTypeHintsGraphRule) -> None:
        """Functions without return type hints → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_module(module_functions_without_return_type=["run", "execute"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        funcs = result.detail["functions"]
        assert isinstance(funcs, list)
        assert "run" in funcs
        assert "execute" in funcs

    def test_pass_all_hints_present(self, rule: PluginTypeHintsGraphRule) -> None:
        """All functions have return type hints → pass (verdict False).

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_module(module_functions_without_return_type=[])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False


class TestPluginFileSizeGraphRule:
    """Tests for L090 PluginFileSizeGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> PluginFileSizeGraphRule:
        """Create a rule instance.

        Returns:
            A PluginFileSizeGraphRule.
        """
        return PluginFileSizeGraphRule()

    def test_match_requires_module_with_lines(self, rule: PluginFileSizeGraphRule) -> None:
        """Match only MODULE nodes with positive line count.

        Args:
            rule: Rule instance under test.
        """
        g0, nid0 = _make_module(module_line_count=0)
        assert not rule.match(g0, nid0)

        g1, nid1 = _make_module(module_line_count=100)
        assert rule.match(g1, nid1)

    def test_violation_large_file(self, rule: PluginFileSizeGraphRule) -> None:
        """File exceeding 500 lines → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_module(module_line_count=750)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["line_count"] == 750

    def test_pass_small_file(self, rule: PluginFileSizeGraphRule) -> None:
        """File under 500 lines → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_module(module_line_count=200)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_pass_at_threshold(self, rule: PluginFileSizeGraphRule) -> None:
        """File at exactly 500 lines → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_module(module_line_count=500)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_task_not_matched(self, rule: PluginFileSizeGraphRule) -> None:
        """TASK nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert not rule.match(g, nid)
