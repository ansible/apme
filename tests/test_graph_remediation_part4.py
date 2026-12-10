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
from apme_engine.graph.types import RuleScope
from apme_engine.remediation.graph_engine import (
    splice_modifications,
)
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


class TestAnsibleNodeLookup:
    """Tests for ``build_node_lookup`` and ``resolve_file_line_to_node``."""

    def test_build_lookup_from_graph_data(self) -> None:
        """Lookup table is built correctly from serialized ContentGraph."""
        import json

        from apme_engine.validators.ansible import build_node_lookup

        graph_data = json.dumps(
            {
                "version": 1,
                "nodes": [
                    {
                        "id": "play.yml/tasks[0]",
                        "data": {"file_path": "play.yml", "line_start": 4, "line_end": 7},
                    },
                    {
                        "id": "play.yml/tasks[1]",
                        "data": {"file_path": "play.yml", "line_start": 8, "line_end": 12},
                    },
                ],
                "edges": [],
            }
        ).encode()

        lookup = build_node_lookup(graph_data)
        assert "play.yml" in lookup
        assert len(lookup["play.yml"]) == 2

    def test_resolve_exact_match(self) -> None:
        """Line within a node range resolves to that node."""
        from apme_engine.validators.ansible import resolve_file_line_to_node

        lookup = {"play.yml": [(4, 7, "node-A"), (8, 12, "node-B")]}
        assert resolve_file_line_to_node(lookup, "play.yml", 5) == "node-A"
        assert resolve_file_line_to_node(lookup, "play.yml", 10) == "node-B"

    def test_resolve_narrowest_wins(self) -> None:
        """Overlapping ranges resolve to the narrower node."""
        from apme_engine.validators.ansible import resolve_file_line_to_node

        lookup = {"play.yml": [(1, 20, "outer"), (5, 8, "inner")]}
        assert resolve_file_line_to_node(lookup, "play.yml", 6) == "inner"

    def test_resolve_no_match(self) -> None:
        """Line outside all ranges returns empty string."""
        from apme_engine.validators.ansible import resolve_file_line_to_node

        lookup = {"play.yml": [(4, 7, "node-A")]}
        assert resolve_file_line_to_node(lookup, "play.yml", 99) == ""

    def test_resolve_wrong_file(self) -> None:
        """Missing file returns empty string."""
        from apme_engine.validators.ansible import resolve_file_line_to_node

        lookup = {"play.yml": [(4, 7, "node-A")]}
        assert resolve_file_line_to_node(lookup, "other.yml", 5) == ""

    def test_empty_graph_data(self) -> None:
        """Empty input produces empty lookup."""
        from apme_engine.validators.ansible import build_node_lookup

        assert build_node_lookup(b"") == {}
        assert build_node_lookup(b"{}") == {}


def test_splicing_retains_early_fixes_after_progression_rollover() -> None:
    """Bounded snapshots retain the source baseline and all approved edits."""
    original = "- name: original\n  debug:\n    msg: hello\n"
    graph = ContentGraph()
    node = _make_node(yaml_lines=original, file_path="tasks.yml", line_start=1, line_end=3)
    graph.add_node(node)
    baseline = node.record_state(0, "scanned")
    node.update_from_yaml(original.replace("original", "Original"))
    node.record_state(1, "transformed", source="deterministic")
    for pass_number in range(2, node.MAX_PROGRESSION + 3):
        node.record_state(pass_number, "scanned")
    node.update_from_yaml(node.yaml_lines.replace("debug:", "ansible.builtin.debug:"))
    node.record_state(node.MAX_PROGRESSION + 3, "transformed", source="deterministic")
    graph.approve_pending()

    assert len(node.progression) == node.MAX_PROGRESSION
    assert node.progression[0].id == baseline.id
    assert node.progression[0].yaml_lines == original
    patches = splice_modifications(graph, {"tasks.yml": original})
    assert len(patches) == 1
    assert patches[0].patched == original.replace("original", "Original").replace("debug:", "ansible.builtin.debug:")


def test_splicing_retains_last_approved_snapshot_amid_pending_rollover() -> None:
    """Pending history cannot evict an approved fix or leak unapproved bytes."""
    original = "- name: original\n  debug: {}\n"
    graph = ContentGraph()
    node = _make_node(yaml_lines=original, file_path="tasks.yml", line_start=1, line_end=2)
    graph.add_node(node)
    node.record_state(0, "scanned")
    approved_text = original.replace("original", "Original")
    node.update_from_yaml(approved_text)
    node.record_state(1, "transformed", source="deterministic")
    graph.approve_pending()
    baseline, approved = node.progression
    for pass_number in range(2, node.MAX_PROGRESSION * 3):
        node.update_from_yaml(approved_text.replace("debug:", f"pending_{pass_number}:"))
        node.record_state(pass_number, "transformed", source="ai")

    assert len(node.progression) == node.MAX_PROGRESSION
    assert node.progression[0] is baseline
    assert any(entry is approved for entry in node.progression)
    patches = splice_modifications(graph, {"tasks.yml": original})
    assert len(patches) == 1
    assert patches[0].patched == approved_text
    graph.reject_node(node.node_id)
    assert node.yaml_lines == approved_text
