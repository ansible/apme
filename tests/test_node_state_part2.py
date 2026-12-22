"""Tests for NodeState, ContentNode.record_state, and ContentNode.update_from_yaml (ADR-044 Phase 3)."""

from __future__ import annotations

import pytest

from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    NodeIdentity,
    NodeType,
)
from apme_engine.graph.content_model import (
    _detect_indent,
    _reindent,
    _violation_key,
)
from apme_engine.graph.node_codec import (
    _node_from_dict,
    _node_to_dict,
)

_TASK_YAML = """\
- name: Install nginx
  ansible.builtin.apt:
    name: nginx
    state: present
  when: ansible_os_family == "Debian"
  register: install_result
  become: true
  tags:
    - packages
"""
_TASK_YAML_FQCN_FIXED = """\
- name: Install nginx
  ansible.builtin.package:
    name: nginx
    state: present
  when: ansible_os_family == "Debian"
  register: install_result
  become: true
  tags:
    - packages
"""
_TASK_YAML_WITH_COMMENT = """\
- name: Install nginx
  apt:  # TODO: use FQCN
    name: nginx
    state: present
"""


def _make_task(yaml_lines: str = _TASK_YAML) -> ContentNode:
    identity = NodeIdentity(
        path="site.yml/plays[0]/tasks[0]",
        node_type=NodeType.TASK,
    )
    return ContentNode(
        identity=identity,
        file_path="site.yml",
        line_start=5,
        line_end=13,
        name="Install nginx",
        module="ansible.builtin.apt",
        module_options={"name": "nginx", "state": "present"},
        when_expr='ansible_os_family == "Debian"',
        register="install_result",
        become={"become": True},
        tags=["packages"],
        yaml_lines=yaml_lines,
    )


_TASK_YAML_SHORT = """\
- name: Install nginx
  apt:
    name: nginx
    state: present
"""
_INDENT0 = """\
- name: Install nginx
  ansible.builtin.apt:
    name: nginx
"""
_INDENT4 = """\
    - name: Install nginx
      ansible.builtin.apt:
        name: nginx
"""
_INDENT8 = """\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx
"""


class TestCollectViolations:
    """Tests for ``ContentGraph.collect_violations`` (via violation ledger)."""

    def test_empty_graph(self) -> None:
        """Empty graph returns no violations."""
        graph = ContentGraph()
        assert graph.collect_violations() == []

    def test_no_violations_registered(self) -> None:
        """Nodes without registered violations contribute nothing."""
        graph = ContentGraph()
        graph.add_node(_make_task())
        assert graph.collect_violations() == []

    def test_collects_open_violations(self) -> None:
        """Open violations are returned by collect_violations."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id, "message": "Use FQCN"}
        graph.register_violations([v], 0)

        result = graph.collect_violations()
        assert len(result) == 1
        assert result[0]["rule_id"] == "M001"

    def test_collects_across_nodes(self) -> None:
        """Violations from multiple nodes are combined."""
        graph = ContentGraph()
        node1 = _make_task()
        graph.add_node(node1)
        node2 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=14,
            line_end=18,
            yaml_lines="- name: Task2\n  ansible.builtin.debug:\n    msg: hi\n",
        )
        graph.add_node(node2)

        v1: ViolationDict = {"rule_id": "M001", "path": node1.node_id}
        v2: ViolationDict = {"rule_id": "L005", "path": node2.node_id}
        graph.register_violations([v1, v2], 0)

        result = graph.collect_violations()
        assert len(result) == 2
        rule_ids = {v["rule_id"] for v in result}
        assert rule_ids == {"M001", "L005"}

    def test_fixed_not_in_collect(self) -> None:
        """Fixed violations are excluded from collect_violations."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="deterministic", pass_number=1)

        assert graph.collect_violations() == []

    def test_query_fixed(self) -> None:
        """query_violations(status='fixed') returns fixed violations."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="deterministic", pass_number=1)

        fixed = graph.query_violations(status="fixed")
        assert len(fixed) == 1
        assert fixed[0]["rule_id"] == "M001"

    def test_query_by_fixed_by(self) -> None:
        """query_violations filters by fixed_by attribution."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v1: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        v2: ViolationDict = {"rule_id": "L005", "path": node.node_id}
        graph.register_violations([v1, v2], 0)
        graph.resolve_violations(node.node_id, {"L005"}, fixed_by="deterministic", pass_number=1)

        det = graph.query_violations(status="fixed", fixed_by="deterministic")
        assert len(det) == 1
        assert det[0]["rule_id"] == "M001"

    def test_proposed_state(self) -> None:
        """Proposed violations are neither in collect nor in fixed queries."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="ai", pass_number=1, status="proposed")

        assert graph.collect_violations() == []
        assert graph.query_violations(status="fixed") == []
        proposed = graph.query_violations(status="proposed")
        assert len(proposed) == 1

    def test_approve_proposed(self) -> None:
        """approve_proposed transitions proposed to fixed."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="ai", pass_number=1, status="proposed")

        count = graph.approve_proposed(node.node_id)
        assert count == 1

        fixed = graph.query_violations(status="fixed")
        assert len(fixed) == 1
        assert fixed[0]["rule_id"] == "M001"

    def test_decline_proposed(self) -> None:
        """decline_proposed transitions proposed to declined."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="ai", pass_number=1, status="proposed")

        count = graph.decline_proposed(node.node_id)
        assert count == 1

        declined = graph.query_violations(status="declined")
        assert len(declined) == 1
        key = _violation_key(v)
        rec = node.violation_ledger[key]
        assert rec.fixed_by is None
        assert rec.fixed_in_pass is None

    def test_reopen_regression(self) -> None:
        """A fixed violation that reappears is reopened."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "M001", "path": node.node_id}
        graph.register_violations([v], 0)
        graph.resolve_violations(node.node_id, set(), fixed_by="deterministic", pass_number=1)
        assert graph.collect_violations() == []

        graph.register_violations([v], 2)
        assert len(graph.collect_violations()) == 1

    def test_declined_sticky_across_rescan(self) -> None:
        """User-declined Gate 1/2 violations must not reopen on rescan."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)

        v: ViolationDict = {"rule_id": "L003", "path": node.node_id, "message": "needs name"}
        graph.register_violations([v], 0)
        graph.resolve_violations(
            node.node_id,
            set(),
            fixed_by="deterministic",
            pass_number=1,
            status="pending_review",
        )
        assert graph.decline_pending_review(node.node_id) == 1
        assert graph.query_violations(status="declined")
        assert graph.collect_violations() == []

        # Same finding still present after reject/revert — must stay declined.
        graph.register_violations([v], 2)
        assert graph.collect_violations() == []
        declined = graph.query_violations(status="declined")
        assert len(declined) == 1
        assert declined[0]["rule_id"] == "L003"


class TestCollectStepDiffs:
    """Tests for ``ContentGraph.collect_step_diffs``."""

    def test_empty_graph(self) -> None:
        """Empty graph returns no step diffs."""
        graph = ContentGraph()
        assert graph.collect_step_diffs() == []

    def test_same_content_no_diff(self) -> None:
        """No diff produced when content_hash is unchanged between entries."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.record_state(1, "scanned")
        assert graph.collect_step_diffs() == []

    def test_content_change_produces_diff(self) -> None:
        """A content change between progression entries produces a diff record."""
        graph = ContentGraph()
        node = _make_task()
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.update_from_yaml(_TASK_YAML_FQCN_FIXED)
        node.record_state(1, "transformed", source="deterministic")

        diffs = graph.collect_step_diffs()
        assert len(diffs) == 1
        d = diffs[0]
        assert d["node_id"] == node.node_id
        assert d["phase"] == "transformed"
        assert d["source"] == "deterministic"
        assert isinstance(d["diff"], str)
        assert len(d["diff"]) > 0


class TestDetectIndent:
    """Tests for _detect_indent."""

    def test_zero_indent(self) -> None:
        """Detects zero indent on root-level YAML."""
        assert _detect_indent(_INDENT0) == 0

    def test_four_indent(self) -> None:
        """Detects four-space indent on play-level tasks."""
        assert _detect_indent(_INDENT4) == 4

    def test_eight_indent(self) -> None:
        """Detects eight-space indent on block children."""
        assert _detect_indent(_INDENT8) == 8

    def test_empty_string(self) -> None:
        """Returns 0 for empty input."""
        assert _detect_indent("") == 0

    def test_blank_lines_skipped(self) -> None:
        """Skips leading blank lines when detecting indent."""
        assert _detect_indent("\n\n    - name: test\n") == 4


class TestReindent:
    """Tests for _reindent."""

    def test_add_indent(self) -> None:
        """Adds 4-space indent to root-level content."""
        result = _reindent(_INDENT0, 4)
        assert _detect_indent(result) == 4
        assert "    - name: Install nginx\n" in result
        assert "      ansible.builtin.apt:\n" in result

    def test_remove_indent(self) -> None:
        """Removes indent from 4-space content to root level."""
        result = _reindent(_INDENT4, 0)
        assert _detect_indent(result) == 0
        assert "- name: Install nginx\n" in result

    def test_noop_when_matching(self) -> None:
        """Returns input unchanged when indent already matches."""
        result = _reindent(_INDENT4, 4)
        assert result == _INDENT4

    def test_blank_lines_preserved(self) -> None:
        """Blank lines pass through without modification."""
        text = "\n    - name: test\n\n    - name: test2\n"
        result = _reindent(text, 0)
        assert result.startswith("\n- name: test\n")

    def test_shift_deeper(self) -> None:
        """Shifts 4-space content to 8-space depth."""
        result = _reindent(_INDENT4, 8)
        assert _detect_indent(result) == 8


class TestIndentPreservation:
    """Verify apply_transform preserves file-level indent."""

    @pytest.mark.asyncio  # type: ignore[untyped-decorator]
    async def test_transform_preserves_indent(self) -> None:
        """A node at indent 4 stays at indent 4 after a transform."""
        from ruamel.yaml.comments import CommentedMap

        graph = ContentGraph()
        yaml_text = "    - name: install nginx\n      apt:\n        name: nginx\n"
        node = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            line_end=12,
            yaml_lines=yaml_text,
            indent_depth=4,
            module="apt",
        )
        graph.add_node(node)

        def rename_module(task_map: CommentedMap, _violation: ViolationDict) -> bool:
            task_map["ansible.builtin.apt"] = task_map.pop("apt")
            return True

        violation: ViolationDict = {"rule_id": "L042", "path": node.node_id}

        applied = await graph.apply_transform(node.node_id, rename_module, violation)
        assert applied

        assert _detect_indent(node.yaml_lines) == 4
        for line in node.yaml_lines.splitlines():
            if line.strip():
                assert line.startswith("    "), f"Line not at indent 4: {line!r}"

    @pytest.mark.asyncio  # type: ignore[untyped-decorator]
    async def test_zero_indent_unchanged(self) -> None:
        """A node at indent 0 stays at indent 0 (standalone task file)."""
        from ruamel.yaml.comments import CommentedMap

        graph = ContentGraph()
        yaml_text = "- name: install nginx\n  apt:\n    name: nginx\n"
        node = ContentNode(
            identity=NodeIdentity(path="tasks/install.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="tasks/install.yml",
            line_start=1,
            line_end=3,
            yaml_lines=yaml_text,
            indent_depth=0,
            module="apt",
        )
        graph.add_node(node)

        def rename_module(task_map: CommentedMap, _violation: ViolationDict) -> bool:
            task_map["ansible.builtin.apt"] = task_map.pop("apt")
            return True

        violation: ViolationDict = {"rule_id": "L042", "path": node.node_id}

        applied = await graph.apply_transform(node.node_id, rename_module, violation)
        assert applied
        assert _detect_indent(node.yaml_lines) == 0

    def test_serialization_round_trip_preserves_indent(self) -> None:
        """indent_depth survives node serialization and deserialization."""
        node = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            yaml_lines="    - name: test\n",
            indent_depth=4,
        )
        d = _node_to_dict(node)
        assert d["indent_depth"] == 4

        restored = _node_from_dict(d)
        assert restored.indent_depth == 4


class TestApplyYaml:
    """Tests for ContentGraph.apply_yaml public API."""

    def test_nonexistent_node_returns_false(self) -> None:
        """apply_yaml returns False for a node that doesn't exist."""
        graph = ContentGraph()
        assert graph.apply_yaml("no-such-node", "- name: test\n") is False

    def test_noop_returns_false(self) -> None:
        """apply_yaml returns False when content is identical (no dirty mark)."""
        graph = ContentGraph()
        node = _make_task(yaml_lines="- name: test\n")
        node.indent_depth = 0
        graph.add_node(node)

        result = graph.apply_yaml(node.node_id, "- name: test\n")
        assert result is False
        assert node.node_id not in graph.dirty_nodes

    def test_content_change_returns_true(self) -> None:
        """apply_yaml returns True and marks dirty when content changes."""
        graph = ContentGraph()
        node = _make_task(yaml_lines="- name: old\n")
        node.indent_depth = 0
        graph.add_node(node)

        result = graph.apply_yaml(node.node_id, "- name: new\n")
        assert result is True
        assert node.node_id in graph.dirty_nodes
        assert "new" in node.yaml_lines

    def test_indent_correction_at_zero(self) -> None:
        """apply_yaml corrects indentation even when indent_depth is 0."""
        graph = ContentGraph()
        node = _make_task(yaml_lines="- name: test\n")
        node.indent_depth = 0
        graph.add_node(node)

        result = graph.apply_yaml(node.node_id, "  - name: changed\n")
        assert result is True
        assert _detect_indent(node.yaml_lines) == 0

    def test_indent_correction_at_depth(self) -> None:
        """apply_yaml reindents to match node's indent_depth."""
        graph = ContentGraph()
        node = _make_task(yaml_lines="    - name: test\n")
        node.indent_depth = 4
        graph.add_node(node)

        result = graph.apply_yaml(node.node_id, "- name: changed\n")
        assert result is True
        assert _detect_indent(node.yaml_lines) == 4
