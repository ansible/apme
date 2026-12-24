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
from apme_engine.graph.rules.L098_yaml_key_duplicates_graph import YamlKeyDuplicatesGraphRule
from apme_engine.graph.rules.M014_top_level_fact_variables_graph import TopLevelFactVariablesGraphRule
from apme_engine.graph.rules.M015_play_hosts_magic_variable_graph import PlayHostsMagicVariableGraphRule
from apme_engine.graph.scanner import graph_report_to_violations, scan
from tests.rule_doc_harness import run_scan_playbook_yaml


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
        """Violation when deprecated ``play_hosts`` is referenced in ``when``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"when": "host in play_hosts"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("replacement") == "ansible_play_batch"

    def test_violation_play_hosts_template(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when ``play_hosts`` is read from a Jinja template.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_loop(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when a loop consumes ``play_hosts``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "fixture"}, options={"loop": "{{ play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_bare_with_items(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a bare ``play_hosts`` value in a legacy ``with_*`` loop.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_items": "play_hosts"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_assert_that(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a bare ``play_hosts`` expression in ``assert: that``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module="ansible.builtin.assert", module_options={"that": "play_hosts | length > 0"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_debug_var(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when ``debug: var`` names ``play_hosts`` without braces.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module="ansible.builtin.debug", module_options={"var": "play_hosts"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_assert_that_from_args(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for ``assert: that`` supplied through task-level ``args``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="ansible.builtin.assert",
            options={"args": {"that": "play_hosts | length > 0"}},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_debug_var_from_args(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for ``debug: var`` supplied through task-level ``args``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="ansible.builtin.debug",
            options={"args": {"var": "play_hosts"}},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_template_in_args(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a templated value supplied through task-level ``args``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"args": {"msg": "{{ play_hosts }}"}})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_literal_play_hosts_in_args(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass for a literal ``args`` value that merely spells ``play_hosts``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"args": {"msg": "play_hosts"}})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_play_hosts_jinja_statement(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when a Jinja ``{% if %}`` statement reads ``play_hosts``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{% if play_hosts %}hosts{% endif %}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_templated_with_items_list(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a templated item inside a ``with_*`` list.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_items": ["{{ play_hosts }}"]})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_literal_with_items_list(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass for a literal ``with_*`` list item that merely spells ``play_hosts``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_items": ["play_hosts"]})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_standalone_ref_beside_attribute(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when a standalone read shares an expression with an attribute.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ item.play_hosts + play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_attribute_only(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass when ``play_hosts`` only appears as a dotted attribute.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ item.play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_quoted_closing_delimiter(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when a quoted ``}}`` precedes a ``play_hosts`` read.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": '{{ "}}" ~ play_hosts }}'})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_read_after_loop_scope(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when ``play_hosts`` is read after a loop shadows it.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{% for play_hosts in hosts %}{% endfor %}{{ play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_aliased_import_leaves_original_unbound(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when an aliased import leaves the original name unbound.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module_options={"msg": "{% from 'helpers.j2' import play_hosts as alias %}{{ play_hosts }}"}
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_literal_play_hosts_text(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass when a literal debug string merely spells ``play_hosts``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "play_hosts"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_quoted_play_hosts_in_expression(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass when ``play_hosts`` is a quoted string inside an expression.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ 'play_hosts' }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_ansible_play_hosts(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass for the non-deprecated ``ansible_play_hosts`` variable.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ ansible_play_hosts }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_no_play_hosts(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass when ``play_hosts`` is not used.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"when": "inventory_hostname in groups['all']"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_nested_dict_braces_in_template(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation when a nested mapping ``}}`` precedes a ``play_hosts`` read.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"msg": "{{ {'outer': {}} | combine({'hosts': play_hosts}) }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_after_leading_kv_argument(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a ``play_hosts`` read in trailing free-form module text.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            module="ansible.builtin.command",
            module_options={"chdir": "/tmp", "_raw_params": "echo {{ play_hosts }}"},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_play_hosts_in_nested_list_module_option(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violation for a template inside a nested list module argument.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"matrix": [["{{ play_hosts }}"]]})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_pass_literal_play_hosts_in_nested_list_module_option(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Pass for a literal string inside a nested list module argument.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(module_options={"matrix": [["play_hosts"]]})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_loaded_string_args_and_nested_lists(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """Violations survive loader parsing for string args and nested lists.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        context = run_scan_playbook_yaml(
            """---
- name: Check M015 edge cases
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: M015 command
      ansible.builtin.command: "chdir=/tmp echo {{ play_hosts }}"
    - name: M015 nested dict
      ansible.builtin.debug: "msg={{ {'outer': {}} | combine({'hosts': play_hosts}) }} verbosity=1"
    - name: M015 nested list
      ansible.builtin.set_fact:
        matrix: [["{{ play_hosts }}"]]
    - name: M015 literal control
      ansible.builtin.command: "chdir=/tmp echo play_hosts"
"""
        )
        graph = getattr(context.scandata, "content_graph", None)
        assert isinstance(graph, ContentGraph)
        report = scan(graph, [rule])
        violations = graph_report_to_violations(report)
        locations = [(v.get("file"), v.get("line")) for v in violations]
        assert locations == [("playbook.yml", 6), ("playbook.yml", 8), ("playbook.yml", 10)]
        assert {v.get("rule_id") for v in violations} == {"M015"}

    def test_fixture_playbook_reports_only_expression_references(self, rule: PlayHostsMagicVariableGraphRule) -> None:
        """The M015 intent fixture reports the two reads and neither control.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        context = run_scan_playbook_yaml(
            """---
- name: Check M015 intent
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: M015 trigger 1
      ansible.builtin.debug:
        msg: "{{ play_hosts }}"
        verbosity: 1
    - name: M015 trigger 2
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      loop: '{{ play_hosts }}'
    - name: M015 control 1
      ansible.builtin.debug:
        msg: "{{ ansible_play_batch }}"
        verbosity: 1
    - name: M015 control 2
      ansible.builtin.debug:
        msg: "play_hosts"
        verbosity: 1
"""
        )
        graph = getattr(context.scandata, "content_graph", None)
        assert isinstance(graph, ContentGraph)
        report = scan(graph, [rule])
        violations = graph_report_to_violations(report)
        locations = [(v.get("file"), v.get("line")) for v in violations]
        assert locations == [("playbook.yml", 6), ("playbook.yml", 10)]
        assert {v.get("rule_id") for v in violations} == {"M015"}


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
