"""Unit tests for GraphRule R501 (DependencySuggestionGraphRule) — ADR-058."""

from __future__ import annotations

import pytest

from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeIdentity, NodeScope, NodeType
from apme_engine.graph.rules import R501_dependency_suggestion_graph as r501_module
from apme_engine.graph.rules.R501_dependency_suggestion_graph import DependencySuggestionGraphRule
from apme_engine.graph.types import Severity

_FAKE_MAP = {
    "nmcli": "community.general",
    "lvg": "community.general",
    "firewalld": "ansible.posix",
    "win_copy": "ansible.windows",
}


@pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
def _fake_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use a deterministic fake map for rule tests.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setattr(r501_module, "module_collection_map", lambda: dict(_FAKE_MAP))


def _playbook_graph(task_modules: list[tuple[str, list[str]]]) -> tuple[ContentGraph, str]:
    """Build a playbook graph with one play and the given tasks.

    Args:
        task_modules: (module, collections_in_play) pairs for tasks.

    Returns:
        Tuple of the ContentGraph and the playbook node's ID.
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
    g.add_node(pb)
    g.add_node(play)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    for i, (module, collections) in enumerate(task_modules):
        task = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[0]/tasks[{i}]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5 + i * 5,
            module=module,
            collections_in_play=collections,
            scope=NodeScope.OWNED,
        )
        g.add_node(task)
        g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, pb.node_id


class TestDependencySuggestionGraphRule:
    """Tests for R501 DependencySuggestionGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> DependencySuggestionGraphRule:
        """Create a rule instance.

        Returns:
            A DependencySuggestionGraphRule.
        """
        return DependencySuggestionGraphRule()

    def test_rule_identity(self, rule: DependencySuggestionGraphRule) -> None:
        """Rule identity matches ADR-058.

        Args:
            rule: Rule instance under test.
        """
        assert rule.rule_id == "R501"
        assert rule.severity == Severity.INFO
        assert rule.enabled is True
        assert rule.version == "v0.0.1"

    def test_suggests_collection_for_unresolved_short_name(self, rule: DependencySuggestionGraphRule) -> None:
        """Short name in the map produces an INFO finding.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("nmcli", [])])
        assert rule.match(g, pb_id)
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["collections"] == {"community.general": ["nmcli"]}
        assert "community.general (nmcli)" in str(result.detail["message"])
        suggestions = result.detail["suggestions"]
        assert suggestions == [
            {"module": "nmcli", "collection": "community.general", "file": "site.yml", "line": 5},
        ]

    def test_aggregates_across_collections(self, rule: DependencySuggestionGraphRule) -> None:
        """Multiple collections are reported together, sorted.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("firewalld", []), ("nmcli", []), ("lvg", [])])
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["collections"] == {
            "ansible.posix": ["firewalld"],
            "community.general": ["lvg", "nmcli"],
        }
        message = str(result.detail["message"])
        assert "ansible.posix (firewalld)" in message
        assert "community.general (lvg, nmcli)" in message
        suggestions = result.detail["suggestions"]
        assert isinstance(suggestions, list)
        assert len(suggestions) == 3

    def test_collections_in_play_suppresses_suggestion(self, rule: DependencySuggestionGraphRule) -> None:
        """A collection on the play resolves the short name; no suggestion.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("nmcli", ["community.general"])])
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_fqcn_module_never_suggests(self, rule: DependencySuggestionGraphRule) -> None:
        """Fully-qualified modules are not suggestion candidates.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("community.general.nmcli", [])])
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_include_import_actions_ignored(self, rule: DependencySuggestionGraphRule) -> None:
        """Include/import actions are ignored even if a map entry existed.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("include_tasks", [])])
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_unknown_short_name_no_suggestion(self, rule: DependencySuggestionGraphRule) -> None:
        """Short names absent from the map produce no suggestion.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("definitely_not_a_module_xyz", [])])
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_builtin_short_name_absent_from_map(self, rule: DependencySuggestionGraphRule) -> None:
        """Builtin short names (excluded from the map) never suggest.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("command", [])])
        assert _FAKE_MAP.get("command") is None
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_only_playbook_nodes_matched(self, rule: DependencySuggestionGraphRule) -> None:
        """PLAYBOOK matches; task nodes do not.

        Args:
            rule: Rule instance under test.
        """
        g, pb_id = _playbook_graph([("nmcli", [])])
        assert rule.match(g, pb_id)
        for node in g.nodes(NodeType.TASK):
            assert not rule.match(g, node.node_id)

    def test_missing_playbook_node_returns_none(self, rule: DependencySuggestionGraphRule) -> None:
        """Unknown node ID yields None.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        assert rule.process(g, "no-such-node") is None
        assert not rule.match(g, "no-such-node")


def test_bundled_map_covers_documented_examples() -> None:
    """The checked-in map resolves the ADR-058 examples."""
    from apme_engine.graph.rules._module_collection_map import _MAP_PATH, module_collection_map

    mapping = module_collection_map()
    assert _MAP_PATH.is_file(), "module_collection_map.json must be bundled (python tools/generate_module_map.py)"
    assert mapping["nmcli"] == "community.general"
    assert mapping["lvg"] == "community.general"
    assert mapping["firewalld"] == "ansible.posix"
    # Builtin short names are excluded at generation time.
    for builtin in ("command", "shell", "git", "package", "debug"):
        assert builtin not in mapping
