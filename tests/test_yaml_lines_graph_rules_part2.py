"""Unit tests for yaml_lines graph rules (Phase 2H)."""

from __future__ import annotations

from typing import cast

import pytest

from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeIdentity, NodeScope, NodeType
from apme_engine.graph.rule_base import GraphRule
from apme_engine.graph.rules.L040_no_tabs_graph import NoTabsGraphRule
from apme_engine.graph.rules.L041_key_order_graph import KeyOrderGraphRule
from apme_engine.graph.rules.L043_deprecated_bare_vars_graph import DeprecatedBareVarsGraphRule
from apme_engine.graph.rules.L051_jinja_graph import JinjaGraphRule
from apme_engine.graph.rules.L094_dynamic_template_date_graph import DynamicTemplateDateGraphRule
from apme_engine.graph.rules.L098_yaml_key_duplicates_graph import YamlKeyDuplicatesGraphRule
from apme_engine.graph.rules.M014_top_level_fact_variables_graph import TopLevelFactVariablesGraphRule
from apme_engine.graph.rules.M015_play_hosts_magic_variable_graph import PlayHostsMagicVariableGraphRule
from apme_engine.graph.scanner import scan


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    options: YAMLDict | None = None,
    name: str | None = None,
    yaml_lines: str = "",
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        options: Task-level options (when, etc.).
        name: Optional task name.
        yaml_lines: Raw YAML source fragment for the task node.
        file_path: Source file path for the task.
        line_start: Starting line number.
        path: YAML path identity for the task node.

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
        name=name,
        module=module,
        module_options=module_options or {},
        options=options or {},
        yaml_lines=yaml_lines,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


class TestL094DynamicTemplateDateGraphRule:
    """Tests for L094 DynamicTemplateDateGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> DynamicTemplateDateGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return DynamicTemplateDateGraphRule()

    def test_violation_dynamic_date_in_template_task(self, rule: DynamicTemplateDateGraphRule) -> None:
        """Violation when template task content references dynamic date patterns.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            yaml_lines="src: report.j2\ndest: /tmp/out\nwhen: ansible_date_time is defined\n",
        )
        assert rule.match(g, tid) is True
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None

    def test_violation_unresolved_template_module(self, rule: DynamicTemplateDateGraphRule) -> None:
        """Violation when resolved name is empty but declared module is ``template``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="template",
            yaml_lines="src: report.j2\ndest: /tmp/out\nwhen: ansible_date_time is defined\n",
        )
        assert rule.match(g, tid) is True
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_template_without_dynamic_date(self, rule: DynamicTemplateDateGraphRule) -> None:
        """Pass for template tasks without dynamic date expressions.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            yaml_lines="src: static.j2\n  dest: /tmp/out\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestM014TopLevelFactVariablesGraphRule:
    """Tests for M014 TopLevelFactVariablesGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> TopLevelFactVariablesGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return TopLevelFactVariablesGraphRule()

    def test_violation_deprecated_ansible_fact_var(self, rule: TopLevelFactVariablesGraphRule) -> None:
        """Violation for known deprecated setup-module facts (e.g. ``ansible_distribution``).

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: {{ ansible_distribution }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        m014_facts = cast(list[str], result.detail.get("found_facts") or [])
        assert "ansible_distribution" in m014_facts

    def test_pass_magic_ansible_var_allowed(self, rule: TopLevelFactVariablesGraphRule) -> None:
        """Pass when only allowed magic ``ansible_*`` variables appear.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: {{ ansible_play_name }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_user_defined_ansible_prefix(self, rule: TopLevelFactVariablesGraphRule) -> None:
        """Pass for user-defined variables that happen to start with ``ansible_``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: {{ ansible_controller_collection_installed }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestM015PlayHostsMagicVariableGraphRule:
    """Tests for M015 PlayHostsMagicVariableGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> PlayHostsMagicVariableGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return PlayHostsMagicVariableGraphRule()

    def test_violation_play_hosts_reference(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when deprecated ``play_hosts`` is referenced.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: host in play_hosts\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("replacement") == "ansible_play_batch"

    def test_pass_no_play_hosts(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass when ``play_hosts`` is not used.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: inventory_hostname in groups['all']\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestPhase2HYamlLinesScannerIntegration:
    """Scanner integration tests for Phase 2H yaml_lines graph rules."""

    def test_scan_l040_tabs(self) -> None:
        """Scanner records L040 when raw YAML contains tabs.

        Returns:
            None
        """
        g, _tid = _make_task(yaml_lines="name: x\n\tbad\n")
        rules: list[GraphRule] = [NoTabsGraphRule()]
        report = scan(g, rules)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) == 1
        assert violations[0].rule is not None
        assert violations[0].rule.rule_id == "L040"

    def test_scan_l041_and_l098_on_same_task(self) -> None:
        """Scanner runs multiple Phase 2H rules on one task node.

        Duplicate ``when`` triggers L098; ``name`` after ``debug`` triggers L041.

        Returns:
            None
        """
        yaml_text = "- debug:\n    msg: x\n  when: true\n  when: true\n  name: late\n"
        g, _tid = _make_task(module="debug", yaml_lines=yaml_text)
        rules: list[GraphRule] = [KeyOrderGraphRule(), YamlKeyDuplicatesGraphRule()]
        report = scan(g, rules)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        ids = {rr.rule.rule_id for rr in violations if rr.rule is not None}
        assert "L041" in ids
        assert "L098" in ids

    def test_scan_clean_task_no_violations(self) -> None:
        """Scanner produces no violations for conforming task YAML.

        Returns:
            None
        """
        yaml_text = "- name: OK\n  debug:\n    msg: \"{{ foo | default('') }}\"\n"
        g, _tid = _make_task(module="debug", yaml_lines=yaml_text)
        rules: list[GraphRule] = [
            NoTabsGraphRule(),
            KeyOrderGraphRule(),
            DeprecatedBareVarsGraphRule(),
            JinjaGraphRule(),
        ]
        report = scan(g, rules)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert violations == []
