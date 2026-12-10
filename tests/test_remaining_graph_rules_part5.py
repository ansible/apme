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


class TestR402ListAllUsedVariablesGraphRulePart1:
    """Tests for R402 ListAllUsedVariablesGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> ListAllUsedVariablesGraphRule:
        """Create a rule instance (enabled for testing).

        Returns:
            A ListAllUsedVariablesGraphRule with enabled=True.
        """
        return ListAllUsedVariablesGraphRule(enabled=True)

    def test_disabled_by_default(self) -> None:
        """R402 is disabled by default."""
        rule = ListAllUsedVariablesGraphRule()
        assert rule.rule_id == "R402"
        assert rule.enabled is False

    def test_match_play_node(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Matches PLAY nodes only.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks()
        assert rule.match(g, play_id)

    def test_no_match_task_node(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Does not match TASK nodes.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert not rule.match(g, nid)

    def test_no_jinja_refs_verdict_false(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Play with no Jinja references reports verdict=False.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            tasks=[{"module": "ansible.builtin.command", "module_options": {"cmd": "whoami"}}],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.verdict is False

    def test_jinja_refs_collected(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Play with Jinja variable references reports them.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"http_port": 8080},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "Port is {{ http_port }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        names = [v["name"] for v in var_list]
        assert "http_port" in names

    def test_compound_jinja_expression_refs(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Compound Jinja expressions yield each root variable reference.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ primary_host ~ ':' ~ db_port }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert "primary_host" in names
        assert "db_port" in names

    def test_jinja_default_filter_argument_refs(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Jinja filter arguments such as default(fallback) are collected.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"primary": "host-a"},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ primary | default(fallback) }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = {v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])}
        assert "primary" in names
        assert "fallback" in names

    def test_multiline_jinja_expression_refs(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Multiline Jinja expressions are parsed for variable references.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"host_a": "a", "host_b": "b"},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ host_a\n  ~ host_b }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        names = {v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])}
        assert "host_a" in names
        assert "host_b" in names

    def test_provenance_resolved(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Variable provenance is resolved (play source for play vars).

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"my_var": "val"},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ my_var }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        var_map = {v["name"]: v["source"] for v in var_list}
        assert var_map["my_var"] == "play"

    def test_external_var_source(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Variable not resolvable in scope shows ``external`` source.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ unresolvable_var }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        var_map = {v["name"]: v["source"] for v in var_list}
        assert var_map["unresolvable_var"] == "external"

    def test_bare_when_refs_extracted(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Bare ``when`` expression variable references are collected.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"should_run": True},
            tasks=[
                {
                    "module": "ansible.builtin.command",
                    "module_options": {"cmd": "echo ok"},
                    "when_expr": "should_run",
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        names = [v["name"] for v in cast(list[dict[str, object]], result.detail["variables_used"])]
        assert "should_run" in names

    def test_missing_node_returns_none(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Process on a missing node returns None.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        assert rule.process(g, "nonexistent") is None

    def test_runtime_vars_resolved_via_task(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Runtime vars (register/set_fact) are resolved via per-task provenance.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            tasks=[
                {
                    "module": "ansible.builtin.command",
                    "module_options": {"cmd": "whoami"},
                },
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ cmd_result }}"},
                },
            ],
        )
        producer = next(n for n in g.nodes(NodeType.TASK) if n.module == "ansible.builtin.command")
        producer.register = "cmd_result"
        consumer = next(n for n in g.nodes(NodeType.TASK) if n.module == "ansible.builtin.debug")
        g.add_edge(producer.node_id, consumer.node_id, EdgeType.DATA_FLOW)

        result = rule.process(g, play_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        var_map = {v["name"]: v["source"] for v in var_list}
        assert var_map.get("cmd_result") == "runtime"

    def test_provenance_per_task_not_overwritten(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Each task keeps its own provenance for the same variable name.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"shared_flag": True},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ shared_flag }}"},
                },
                {
                    "module": "ansible.builtin.set_fact",
                    "module_options": {"shared_flag": False},
                },
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ shared_flag }}"},
                },
            ],
        )
        tasks = sorted(g.nodes(NodeType.TASK), key=lambda n: n.line_start or 0)
        tasks[1].set_facts = {"shared_flag": False}
        g.add_edge(tasks[1].node_id, tasks[2].node_id, EdgeType.DATA_FLOW)

        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        entries = [(v["name"], v["source"], v["task"]) for v in var_list if v["name"] == "shared_flag"]
        assert len(entries) == 2
        sources = {src for _, src, _ in entries}
        assert "play" in sources
        assert "runtime" in sources

    def test_scope_is_play(self) -> None:
        """R402 has scope=RuleScope.PLAY."""
        from apme_engine.engine.models import RuleScope

        rule = ListAllUsedVariablesGraphRule()
        assert rule.scope == RuleScope.PLAY

    def test_sensitive_var_name_redacted(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Sensitive Jinja ref names are redacted in variables_used.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"db_password": "x"},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ db_password }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        assert any(v["name"] == "[REDACTED]" for v in var_list)

    def test_loop_and_task_vars_collected(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Loop expressions and task-level vars contribute references.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"item_name": "host"},
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ item_name }}"},
                    "variables": {"local_flag": "{{ item_name }}"},
                },
            ],
        )
        task_node = next(n for n in g.nodes(NodeType.TASK))
        task_node.loop = "{{ item_name }}"
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        names = {v["name"] for v in var_list}
        assert "item_name" in names

    def test_no_log_redacts_benign_variable_names(self, rule: ListAllUsedVariablesGraphRule) -> None:
        """Play/task no_log redacts even benign variable names in variables_used.

        Args:
            rule: Rule instance under test.
        """
        g, play_id = _make_play_with_tasks(
            play_vars={"app_name": "myapp"},
            play_no_log=True,
            tasks=[
                {
                    "module": "ansible.builtin.debug",
                    "module_options": {"msg": "{{ app_name }}"},
                },
            ],
        )
        result = rule.process(g, play_id)
        assert result is not None
        assert result.detail is not None
        var_list = cast(list[dict[str, object]], result.detail["variables_used"])
        assert [v["name"] for v in var_list] == ["[REDACTED]"]
