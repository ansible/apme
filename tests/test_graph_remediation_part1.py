"""Tests for graph-aware remediation engine (ADR-044 Phase 3, PR 3).

Covers ``rescan_dirty``, ``GraphRemediationEngine``, and
``splice_modifications``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rule_base import (
    GraphRule,
    GraphRuleResult,
)
from apme_engine.graph.scanner import (
    graph_report_to_violations,
    rescan_dirty,
    scan,
)
from apme_engine.graph.types import RuleScope
from apme_engine.remediation.registry import TransformRegistry

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap
_TASK_YAML_APT = """\
- name: Install nginx
  apt:
    name: nginx
    state: present
"""
_TASK_YAML_FQCN = """\
- name: Install nginx
  ansible.builtin.apt:
    name: nginx
    state: present
"""
_TASK_YAML_COPY = """\
- name: Copy file
  copy:
    src: a.txt
    dest: /tmp/a.txt
"""


def _make_node(
    node_id: str = "site.yml/plays[0]/tasks[0]",
    *,
    module: str = "apt",
    yaml_lines: str = _TASK_YAML_APT,
    file_path: str = "/workspace/site.yml",
    line_start: int = 3,
    line_end: int = 6,
) -> ContentNode:
    identity = NodeIdentity(
        path=node_id,
        node_type=NodeType.TASK,
    )
    return ContentNode(
        identity=identity,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end,
        module=module,
        yaml_lines=yaml_lines,
    )


def _make_play_task_graph(*, task_module: str = "apt") -> tuple[ContentGraph, ContentNode, ContentNode, ContentNode]:
    """Build a playbook graph with one play containing one task.

    Args:
        task_module: Module name to assign to the task node.

    Returns:
        Tuple of ``(graph, playbook, play, task)``.
    """
    graph = ContentGraph()
    playbook = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="/workspace/site.yml",
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="/workspace/site.yml",
        line_start=1,
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="/workspace/site.yml",
        line_start=3,
        line_end=6,
        module=task_module,
        yaml_lines=_TASK_YAML_APT if task_module == "apt" else _TASK_YAML_FQCN,
        scope=NodeScope.OWNED,
    )
    graph.add_node(playbook)
    graph.add_node(play)
    graph.add_node(task)
    graph.add_edge(playbook.node_id, play.node_id, EdgeType.CONTAINS)
    graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return graph, playbook, play, task


class _FQCNRule(GraphRule):
    """Mock rule that flags non-FQCN module names."""

    def __init__(self) -> None:
        super().__init__(rule_id="M001", description="Use FQCN for modules", enabled=True, precedence=1)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        node = graph.get_node(node_id)
        if node is None or node.node_type != NodeType.TASK:
            return False
        return bool(node.module and "." not in (node.module or ""))

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        node = graph.get_node(node_id)
        if node is None:
            return None
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=True,
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={
                "message": f"Use FQCN for {node.module}",
                # Real M001 findings come from the Ansible validator with the
                # canonical target attached; FQCN remediation now refuses to
                # guess one, so the fixture has to carry it like production.
                "fqcn": f"ansible.builtin.{node.module}",
            },
        )


class _AlwaysPassRule(GraphRule):
    """Mock rule that never fires."""

    def __init__(self) -> None:
        super().__init__(rule_id="L999", description="Always passes", enabled=True, precedence=10)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        return True

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        return GraphRuleResult(verdict=False, node_id=node_id)


class _PlayAggregateRule(GraphRule):
    """Mock play-scoped rule that reflects descendant task module state."""

    def __init__(self) -> None:
        super().__init__(
            rule_id="TPLAY1",
            description="Play still contains short module names",
            enabled=True,
            precedence=5,
            scope=RuleScope.PLAY,
        )

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        node = graph.get_node(node_id)
        return node is not None and node.node_type == NodeType.PLAY

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        node = graph.get_node(node_id)
        if node is None:
            return None
        short_modules = []
        for desc_id in graph.structural_descendants(node_id):
            desc = graph.get_node(desc_id)
            if desc is None or desc.node_type != NodeType.TASK:
                continue
            if desc.module and "." not in desc.module:
                short_modules.append(desc.module)
        if not short_modules:
            return GraphRuleResult(
                rule=self.get_metadata(),
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start or 0),
            )
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=True,
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={"message": f"Play references short modules: {', '.join(sorted(short_modules))}"},
        )


def _fqcn_transform(task: CommentedMap, violation: ViolationDict) -> bool:
    """Node transform: rename short module to FQCN.

    Args:
        task: Ephemeral CommentedMap for the task.
        violation: Violation dict with rule metadata.

    Returns:
        True if the module key was renamed.
    """
    from apme_engine.remediation.transforms._helpers import get_module_key, rename_key

    mk = get_module_key(task)
    if mk and "." not in mk:
        rename_key(task, mk, f"ansible.builtin.{mk}")
        return True
    return False


def _build_registry_with_fqcn() -> TransformRegistry:
    reg = TransformRegistry()
    reg.register("M001", node=_fqcn_transform)
    return reg


class TestRescanDirty:
    """Tests for ``graph_scanner.rescan_dirty``."""

    def test_only_dirty_nodes_scanned(self) -> None:
        """Only nodes in the dirty set are evaluated."""
        graph = ContentGraph()
        n1 = _make_node("site.yml/plays[0]/tasks[0]", module="apt")
        n2 = _make_node(
            "site.yml/plays[0]/tasks[1]",
            module="copy",
            yaml_lines=_TASK_YAML_COPY,
        )
        graph.add_node(n1)
        graph.add_node(n2)

        rules: list[GraphRule] = [_FQCNRule()]

        # Full scan catches both
        full = scan(graph, rules)
        full_v = graph_report_to_violations(full)
        assert len(full_v) == 2

        # Rescan only n1
        dirty = frozenset({n1.node_id})
        partial = rescan_dirty(graph, rules, dirty)
        assert partial.nodes_scanned == 1
        partial_v = graph_report_to_violations(partial)
        assert len(partial_v) == 1
        assert partial_v[0]["path"] == n1.node_id

    def test_empty_dirty_set(self) -> None:
        """An empty dirty set produces zero results."""
        graph = ContentGraph()
        graph.add_node(_make_node())
        report = rescan_dirty(graph, [_FQCNRule()], frozenset())
        assert report.nodes_scanned == 0
        assert not report.node_results

    def test_nonexistent_node_id(self) -> None:
        """Unknown node IDs are silently skipped."""
        graph = ContentGraph()
        report = rescan_dirty(graph, [_FQCNRule()], frozenset({"bogus"}))
        assert report.nodes_scanned == 0

    def test_clean_node_no_results(self) -> None:
        """A dirty node that passes all rules yields no violation results."""
        graph = ContentGraph()
        n = _make_node(module="ansible.builtin.apt", yaml_lines=_TASK_YAML_FQCN)
        graph.add_node(n)
        report = rescan_dirty(graph, [_FQCNRule()], frozenset({n.node_id}))
        assert report.nodes_scanned == 1
        assert not graph_report_to_violations(report)

    def test_play_scoped_rules_rescan_enclosing_play(self) -> None:
        """Dirty task rescans enclosing play when a play-scoped rule is enabled."""
        graph, _playbook, play, task = _make_play_task_graph(task_module="apt")

        report = rescan_dirty(graph, [_PlayAggregateRule()], frozenset({task.node_id}))

        assert report.nodes_scanned == 2
        violations = graph_report_to_violations(report)
        assert len(violations) == 1
        assert violations[0]["rule_id"] == "TPLAY1"
        assert violations[0]["path"] == play.node_id
