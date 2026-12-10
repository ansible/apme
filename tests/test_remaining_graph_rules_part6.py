"""Unit and integration tests for Phase 2J+K GraphRules.

Covers L056, R401, R402, R404, collection metadata rules (L087, L088,
L096, L103-L105), and plugin/schema rules (L089, L090, L095).
"""

from __future__ import annotations

from typing import cast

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
from apme_engine.graph.rules.R402_list_all_used_variables_graph import ListAllUsedVariablesGraphRule
from apme_engine.graph.scanner import scan


def _make_play_with_tasks(
    *,
    play_vars: YAMLDict | None = None,
    play_no_log: bool | None = None,
    tasks: list[dict[str, object]] | None = None,
) -> tuple[ContentGraph, str]:
    """Build a playbook → play → tasks graph with play-level variables.

    Args:
        play_vars: Play-level ``vars:`` mapping.
        play_no_log: Play-level ``no_log`` setting.
        tasks: List of dicts with keys ``module``, ``module_options``,
            ``when_expr``, ``name``, ``variables``, and ``no_log``.

    Returns:
        Tuple of ``(graph, play_node_id)``.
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
        variables=dict(play_vars or {}),
        no_log=play_no_log,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)

    for i, t in enumerate(tasks or []):
        mo = t.get("module_options", {})
        task = ContentNode(
            identity=NodeIdentity(
                path=f"site.yml/plays[0]/tasks[{i}]",
                node_type=NodeType.TASK,
            ),
            file_path="site.yml",
            line_start=10 + i * 5,
            module=str(t.get("module", "debug")),
            module_options=dict(mo) if isinstance(mo, dict) else {},
            name=str(t.get("name", "")),
            when_expr=cast("str | list[str] | None", t.get("when_expr")),
            variables=(
                cast(YAMLDict, dict(cast(dict[str, object], t["variables"])))
                if isinstance(t.get("variables"), dict)
                else {}
            ),
            no_log=cast("bool | None", t.get("no_log")),
            scope=NodeScope.OWNED,
        )
        g.add_node(task)
        g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)

    return g, play.node_id


class TestR402ListAllUsedVariablesGraphRulePart2:
    """Tests for R402 ListAllUsedVariablesGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> ListAllUsedVariablesGraphRule:
        """Create a rule instance (enabled for testing).

        Returns:
            A ListAllUsedVariablesGraphRule with enabled=True.
        """
        return ListAllUsedVariablesGraphRule(enabled=True)

    def test_no_log_redacts_included_task_refs(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Play-level no_log redacts variable names in include_tasks descendants.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            no_log=True,
            scope=NodeScope.OWNED,
        )
        include_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "included.yml"},
            scope=NodeScope.OWNED,
        )
        included_task = ContentNode(
            identity=NodeIdentity(path="included.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="included.yml",
            module="ansible.builtin.debug",
            module_options={"msg": "{{ internal_name }}"},
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        g.add_node(include_task)
        g.add_node(included_task)
        g.add_edge(play.node_id, include_task.node_id, EdgeType.CONTAINS)
        g.add_edge(include_task.node_id, included_task.node_id, EdgeType.INCLUDE)

        result = rule.process(g, play.node_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        assert [v["name"] for v in var_list] == ["[REDACTED]"]

    def test_no_log_respects_play_context_for_shared_include(
        self,
        rule: ListAllUsedVariablesGraphRule,
    ) -> None:
        """Shared include_tasks files honor each play's no_log setting independently.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play_redacted = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            no_log=True,
            scope=NodeScope.OWNED,
        )
        play_visible = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="site.yml",
            no_log=False,
            scope=NodeScope.OWNED,
        )
        include_redacted = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            scope=NodeScope.OWNED,
        )
        include_visible = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            scope=NodeScope.OWNED,
        )
        shared_task = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
            module="ansible.builtin.debug",
            module_options={"msg": "{{ internal_name }}"},
            scope=NodeScope.OWNED,
        )
        for node in (play_redacted, play_visible, include_redacted, include_visible, shared_task):
            g.add_node(node)
        g.add_edge(play_redacted.node_id, include_redacted.node_id, EdgeType.CONTAINS)
        g.add_edge(play_visible.node_id, include_visible.node_id, EdgeType.CONTAINS)
        g.add_edge(include_redacted.node_id, shared_task.node_id, EdgeType.INCLUDE)
        g.add_edge(include_visible.node_id, shared_task.node_id, EdgeType.INCLUDE)

        redacted_result = rule.process(g, play_redacted.node_id)
        visible_result = rule.process(g, play_visible.node_id)
        assert redacted_result is not None and redacted_result.detail is not None
        assert visible_result is not None and visible_result.detail is not None
        redacted_names = [v["name"] for v in cast(list[dict[str, object]], redacted_result.detail["variables_used"])]
        visible_names = [v["name"] for v in cast(list[dict[str, object]], visible_result.detail["variables_used"])]
        assert redacted_names == ["[REDACTED]"]
        assert visible_names == ["internal_name"]

    def test_no_log_dual_include_same_play_redacts_shared_task(
        self,
        rule: ListAllUsedVariablesGraphRule,
    ) -> None:
        """Shared task included twice in one play redacts when any path has no_log.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        include_open = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            no_log=False,
            scope=NodeScope.OWNED,
        )
        include_redacted = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            no_log=True,
            scope=NodeScope.OWNED,
        )
        shared_task = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
            module="ansible.builtin.debug",
            module_options={"msg": "{{ internal_name }}"},
            scope=NodeScope.OWNED,
        )
        for node in (play, include_open, include_redacted, shared_task):
            g.add_node(node)
        g.add_edge(play.node_id, include_open.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, include_redacted.node_id, EdgeType.CONTAINS)
        g.add_edge(include_open.node_id, shared_task.node_id, EdgeType.INCLUDE)
        g.add_edge(include_redacted.node_id, shared_task.node_id, EdgeType.INCLUDE)

        result = rule.process(g, play.node_id)
        assert result is not None
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert names == ["[REDACTED]"]

    def test_dotted_sensitive_path_redacted(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Dotted Jinja paths with sensitive segments redact the root identifier.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"vault": {"db_password": "secret"}},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ vault.db_password }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert names == ["[REDACTED]"]

    def test_bare_when_sensitive_dotted_path_redacted(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Sensitive dotted paths in bare when expressions redact the root identifier.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"vault": {"db_password": "secret"}},
            tasks=[
                {
                    "module": "ansible.builtin.command",
                    "module_options": {"cmd": "echo ok"},
                    "when_expr": "vault.db_password is defined",
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert names == ["[REDACTED]"]

    def test_parenthesized_sensitive_jinja_redacted(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Parenthesized Jinja expressions with sensitive dotted paths are redacted.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"vault": {"db_password": "secret"}},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ (vault.db_password) }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert names == ["[REDACTED]"]

    def test_changed_when_register_source_is_runtime(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Post-task register references in changed_when resolve as runtime.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            tasks=[
                {
                    "module": "ansible.builtin.command",
                    "module_options": {"cmd": "whoami"},
                },
            ],
        )
        task = next(n for n in g.nodes(NodeType.TASK) if n.module == "ansible.builtin.command")
        task.register = "command_result"
        task.changed_when = "command_result.rc == 0"

        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        var_map = {v["name"]: v["source"] for v in var_list}
        assert var_map.get("command_result") == "runtime"

    def test_truncates_large_variable_lists(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """R402 caps reported references at 500 entries.

        Args:
            rule: Rule instance under test.
        """
        play_vars = {f"var_{i}": i for i in range(501)}
        refs = " ".join(f"{{{{ var_{i} }}}}" for i in range(501))
        g, play_id = _make_play_with_tasks(
            play_vars=cast(YAMLDict, play_vars),
            tasks=[{"module": "ansible.builtin.debug", "module_options": {"msg": refs}}],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        assert len(var_list) == 500
        assert "(truncated)" in cast(str, result.detail["message"])

    def test_includes_variables_from_include_tasks(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """R402 collects refs from tasks reached via INCLUDE edges (include_tasks).

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        include_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "included.yml"},
            scope=NodeScope.OWNED,
        )
        included_task = ContentNode(
            identity=NodeIdentity(path="included.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="included.yml",
            module="ansible.builtin.debug",
            module_options={"msg": "{{ included_var }}"},
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        g.add_node(include_task)
        g.add_node(included_task)
        g.add_edge(play.node_id, include_task.node_id, EdgeType.CONTAINS)
        g.add_edge(include_task.node_id, included_task.node_id, EdgeType.INCLUDE)

        result = rule.process(g, play.node_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        names = {v["name"] for v in var_list}
        assert "included_var" in names

    def test_via_scanner(self) -> None:
        """R402 fires through the graph scanner when enabled."""
        g, _ = _make_play_with_tasks(
            play_vars={"port": 80},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ port }}"},
                },
            ],
        )
        report = scan(g, [ListAllUsedVariablesGraphRule(enabled=True)])
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) == 1

    def test_ignores_data_flow_descendants_outside_play(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """R402 does not follow DATA_FLOW edges into other plays.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play_a = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        play_b = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        register_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.command",
            module_options={"cmd": "echo hi"},
            scope=NodeScope.OWNED,
        )
        consumer_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.debug",
            module_options={"msg": "{{ registered_var }}"},
            scope=NodeScope.OWNED,
        )
        g.add_node(play_a)
        g.add_node(play_b)
        g.add_node(register_task)
        g.add_node(consumer_task)
        g.add_edge(play_a.node_id, register_task.node_id, EdgeType.CONTAINS)
        g.add_edge(play_b.node_id, consumer_task.node_id, EdgeType.CONTAINS)
        g.add_edge(register_task.node_id, consumer_task.node_id, EdgeType.DATA_FLOW)

        result = rule.process(g, play_a.node_id)
        assert result is not None
        assert result.verdict is False
