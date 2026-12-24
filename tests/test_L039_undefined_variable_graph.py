"""Unit tests for GraphRule L039: undefined variable references."""

from __future__ import annotations

from typing import cast

from apme_engine.engine.models import YAMLDict, YAMLValue
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rule_base import GraphRuleResult
from apme_engine.graph.rules.L039_undefined_variable_graph import (
    UndefinedVariableGraphRule,
)
from apme_engine.graph.scanner import scan


def _make_graph(
    *,
    play_vars: YAMLDict | None = None,
    task_module: str = "ansible.builtin.debug",
    task_module_options: YAMLDict | None = None,
    task_when: str | list[str] | None = None,
    task_name: str | None = None,
    task_register: str | None = None,
    task_changed_when: str | None = None,
    task_failed_when: str | None = None,
    task_environment: YAMLDict | None = None,
    task_variables: YAMLDict | None = None,
    task_loop: YAMLValue | None = None,
    task_loop_control: YAMLDict | None = None,
) -> tuple[ContentGraph, str]:
    """Build a playbook > play > task graph for L039 testing.

    Args:
        play_vars: Play-level variables.
        task_module: Module name on the task.
        task_module_options: Module arguments.
        task_when: When expression(s).
        task_name: Task name.
        task_register: Register name.
        task_changed_when: changed_when expression.
        task_failed_when: failed_when expression.
        task_environment: Environment dict.
        task_variables: Task-level vars.
        task_loop: Loop expression or iterable.
        task_loop_control: Loop control options dict.

    Returns:
        Tuple of (graph, task_node_id).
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
        line_start=1,
        variables=play_vars or {},
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=10,
        module=task_module,
        module_options=task_module_options or {},
        when_expr=task_when,
        name=task_name,
        register=task_register,
        changed_when=task_changed_when,
        failed_when=task_failed_when,
        environment=task_environment,
        variables=task_variables or {},
        loop=task_loop,
        loop_control=task_loop_control,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


def _make_two_tasks(
    *,
    play_vars: YAMLDict | None = None,
    t1_module: str = "ansible.builtin.command",
    t1_register: str | None = None,
    t1_set_facts: YAMLDict | None = None,
    t2_module_options: YAMLDict | None = None,
    t2_when: str | None = None,
) -> tuple[ContentGraph, str]:
    """Build a graph with two sequential tasks for data-flow testing.

    Args:
        play_vars: Play-level variables.
        t1_module: Module for task 1.
        t1_register: Register name on task 1.
        t1_set_facts: set_facts on task 1.
        t2_module_options: Module options on task 2.
        t2_when: When expression on task 2.

    Returns:
        Tuple of (graph, task2_node_id).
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
        variables=play_vars or {},
        scope=NodeScope.OWNED,
    )
    t1 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=5,
        module=t1_module,
        register=t1_register,
        set_facts=t1_set_facts or {},
        scope=NodeScope.OWNED,
    )
    t2 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=10,
        module="ansible.builtin.debug",
        module_options=t2_module_options or {},
        when_expr=t2_when,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(t1)
    g.add_node(t2)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, t1.node_id, EdgeType.CONTAINS, position=0)
    g.add_edge(play.node_id, t2.node_id, EdgeType.CONTAINS, position=1)
    g.add_edge(t1.node_id, t2.node_id, EdgeType.DATA_FLOW)
    return g, t2.node_id


def _run(graph: ContentGraph) -> list[dict[str, object]]:
    """Run L039 against a graph and return violation details.

    Args:
        graph: ContentGraph to scan.

    Returns:
        List of result detail dicts for L039 violations.
    """
    rule = UndefinedVariableGraphRule()
    assert rule.rule_id == "L039"
    report = scan(graph, [rule], owned_only=False)
    results: list[dict[str, object]] = []
    for nr in report.node_results:
        for rr in nr.rule_results:
            if rr.verdict and rr.detail:
                results.append(dict(rr.detail))
    return results


def _undef_vars(results: list[dict[str, object]], idx: int = 0) -> list[str]:
    """Extract the undefined_vars list from the result at the given index.

    Args:
        results: Violation result list.
        idx: Index into the list.

    Returns:
        List of undefined variable names.
    """
    return cast(list[str], results[idx]["undefined_vars"])


def _run_rule_results(graph: ContentGraph) -> list[GraphRuleResult]:
    """Run L039 against a graph and return its violation results.

    Args:
        graph: ContentGraph to scan.

    Returns:
        List of failing GraphRuleResult objects with rule metadata attached.
    """
    rule = UndefinedVariableGraphRule()
    report = scan(graph, [rule], owned_only=False)
    return [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]


# ---- Undefined variable detection ----


class TestUndefined:
    """L039 fires when a Jinja reference has no visible definition."""

    def test_undefined_in_module_options(self) -> None:
        """Task referencing an undefined variable in module_options triggers L039.

        Tests:
            ``never_defined_var_xyz`` has no definition in scope.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ never_defined_var_xyz }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert "never_defined_var_xyz" in _undef_vars(results)

    def test_undefined_in_when(self) -> None:
        """Task referencing an undefined variable in when triggers L039.

        Tests:
            ``some_flag`` has no definition in scope.
        """
        g, _ = _make_graph(task_when="some_flag | bool")
        results = _run(g)
        assert len(results) == 1
        assert "some_flag" in _undef_vars(results)

    def test_undefined_in_name(self) -> None:
        """Task name containing an undefined Jinja reference triggers L039.

        Tests:
            ``target_host`` has no definition in scope.
        """
        g, _ = _make_graph(task_name="Deploy to {{ target_host }}")
        results = _run(g)
        assert len(results) == 1
        assert "target_host" in _undef_vars(results)


# ---- Defined variable (should NOT fire) ----


class TestDefined:
    """L039 should not fire when variables are resolvable in scope."""

    def test_play_var_defined(self) -> None:
        """Task referencing a play-level variable does not trigger L039.

        Tests:
            ``my_var`` is defined in play vars.
        """
        g, _ = _make_graph(
            play_vars={"my_var": "value"},
            task_module_options={"msg": "{{ my_var }}"},
        )
        results = _run(g)
        assert results == []

    def test_task_var_defined(self) -> None:
        """Task referencing its own task-level variable does not trigger L039.

        Tests:
            ``local_var`` is in the task's ``variables``.
        """
        g, _ = _make_graph(
            task_variables={"local_var": "x"},
            task_module_options={"msg": "{{ local_var }}"},
        )
        results = _run(g)
        assert results == []

    def test_registered_var(self) -> None:
        """Task referencing a registered variable from a prior task passes.

        Tests:
            ``cmd_result`` is registered by task 1, referenced in task 2's when.
        """
        g, _ = _make_two_tasks(
            t1_register="cmd_result",
            t2_when="cmd_result.rc == 0",
        )
        results = _run(g)
        assert results == []

    def test_set_fact_var(self) -> None:
        """Task referencing a set_fact from a prior task passes.

        Tests:
            ``computed_value`` is set by task 1, referenced in task 2's msg.
        """
        g, _ = _make_two_tasks(
            t1_set_facts={"computed_value": "42"},
            t2_module_options={"msg": "{{ computed_value }}"},
        )
        results = _run(g)
        assert results == []


# ---- Explicit defaults ----


class TestDefaultFilter:
    """L039 treats an explicit Jinja ``default`` as a definition for that use."""

    def test_optional_var_with_default_not_flagged(self) -> None:
        """An undefined variable read through ``default`` is optional.

        Tests:
            ``fixture_optional`` is only read through ``default('blue')``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional | default('blue') }}"},
        )
        assert _run(g) == []

    def test_intermediate_filter_not_guarded(self) -> None:
        """A filter between the value and ``default`` evaluates it first.

        Tests:
            ``fixture_optional`` is consumed by ``upper`` before ``default``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional | upper | default('BLUE') }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_intermediate_filter_argument_not_guarded(self) -> None:
        """Arguments of a filter running before ``default`` stay exposed.

        Tests:
            ``pattern_var`` is an argument to ``regex_search``, which evaluates
            before ``default``; ``fixture_optional`` is its input.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional | regex_search(pattern_var) | default('x') }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional", "pattern_var"]

    def test_default_alias_not_flagged(self) -> None:
        """The ``d`` alias of ``default`` protects the same way.

        Tests:
            ``fixture_optional`` is read through ``d('blue')``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional | d('blue') }}"},
        )
        assert _run(g) == []

    def test_default_in_when_not_flagged(self) -> None:
        """Bare ``when`` expressions get the same default protection.

        Tests:
            ``optional_flag`` is read through ``default(false)``.
        """
        g, _ = _make_graph(task_when="optional_flag | default(false)")
        assert _run(g) == []

    def test_default_argument_still_flagged(self) -> None:
        """The fallback expression is evaluated, so it must be defined.

        Tests:
            ``fallback_var`` is an argument to ``default`` and has no definition.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional | default(fallback_var) }}"},
        )
        results = _run_rule_results(g)
        assert len(results) == 1
        result = results[0]
        assert result.rule is not None
        assert result.rule.rule_id == "L039"
        assert result.file == ("site.yml", 10)
        assert result.detail is not None
        assert result.detail["undefined_vars"] == ["fallback_var"]

    def test_attribute_access_with_default_not_flagged(self) -> None:
        """Ansible's undefined self-propagates through attribute access.

        Tests:
            ``fixture_optional`` is read via ``.color`` inside ``default``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional.color | default('blue') }}"},
        )
        assert _run(g) == []

    def test_item_access_with_default_not_flagged(self) -> None:
        """Ansible's undefined self-propagates through item access.

        Tests:
            ``fixture_optional`` is read via ``['color']`` inside ``default``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional['color'] | default('blue') }}"},
        )
        assert _run(g) == []

    def test_unguarded_attribute_access_still_flagged(self) -> None:
        """Attribute access without a fallback stays eligible.

        Tests:
            ``fixture_optional`` is read via ``.color`` with no ``default``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ fixture_optional.color }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_attribute_access_in_default_argument_still_flagged(self) -> None:
        """Attribute access in the fallback expression is evaluated eagerly.

        Tests:
            ``fixture_optional`` is read via ``.color`` as an argument to
            ``default``.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ other_var | default(fixture_optional.color) }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_mixed_bare_condition_not_guarded(self) -> None:
        """An unguarded use outside a ``{{ }}`` block is still checked.

        Tests:
            ``when`` uses ``optional_flag`` through ``default`` in a block and
            bare after ``and``.
        """
        g, _ = _make_graph(task_when="{{ optional_flag | default(false) }} and optional_flag")
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["optional_flag"]

    def test_malformed_expression_not_guarded(self) -> None:
        """A malformed use stays eligible even if another use is guarded.

        Tests:
            The second ``fixture_optional`` expression cannot be parsed.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{{ fixture_optional | default('blue') }}",
                "other": "{{ fixture_optional + }}",
            },
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_template_text_outside_block_is_literal(self) -> None:
        """Only ``{{ }}`` blocks are Jinja in module arguments.

        Tests:
            ``fixture_optional`` is guarded inside the block; surrounding text
            is literal and does not expose it.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "prefix {{ fixture_optional | default('blue') }} suffix"},
        )
        assert _run(g) == []

    def test_unprotected_statement_use_not_guarded(self) -> None:
        """A ``{% %}`` statement use is not excused by a guarded block use.

        Tests:
            ``fixture_optional`` is tested unguarded in ``{% if %}`` while a
            later ``{{ ... | default(...) }}`` block guards the same name.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{% if fixture_optional %}on{% else %}off{% endif %} {{ fixture_optional | default('off') }}",
            },
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_protected_statement_use_stays_guarded(self) -> None:
        """A default-protected statement use keeps the name guarded.

        Tests:
            Both the ``{% if %}`` test and the output block read
            ``fixture_optional`` through ``default``.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{% if fixture_optional | default(false) %}{{ fixture_optional | default('off') }}{% endif %}",
            },
        )
        assert _run(g) == []

    def test_loop_variable_is_not_treated_as_exposed(self) -> None:
        """A ``{% for %}`` target binds a local name rather than reading it.

        Tests:
            ``fixture_item`` is the loop target and its block use is guarded,
            so no unprotected reference remains.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{% for fixture_item in fixtures %}{{ fixture_item | default('x') }}{% endfor %}",
            },
        )
        assert _run(g) == []

    def test_malformed_template_not_guarded(self) -> None:
        """A malformed template exposes its legacy references.

        Tests:
            The unterminated ``{% if %}`` makes the template unparseable, so
            the guarded block use cannot silence ``fixture_optional``.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{{ fixture_optional | default('blue') }} {% if fixture_optional %}",
            },
        )
        results = _run(g)
        assert len(results) == 1
        assert _undef_vars(results) == ["fixture_optional"]

    def test_unprotected_use_of_defaulted_var_still_flagged(self) -> None:
        """A defaulted use does not excuse an unprotected use of the same variable.

        Tests:
            ``fixture_optional`` appears both with and without a fallback.
        """
        g, _ = _make_graph(
            task_module_options={
                "msg": "{{ fixture_optional | default('blue') }}",
                "other": "{{ fixture_optional }}",
            },
        )
        results = _run(g)
        assert len(results) == 1
        assert "fixture_optional" in _undef_vars(results)


# ---- Magic / special variables ----


class TestMagicVars:
    """L039 should not fire on Ansible magic/special variables."""

    def test_inventory_hostname(self) -> None:
        """Magic variable ``inventory_hostname`` is never flagged.

        Tests:
            ``inventory_hostname`` is in the built-in allowlist.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ inventory_hostname }}"},
        )
        results = _run(g)
        assert results == []

    def test_ansible_prefixed_fact(self) -> None:
        """Any ``ansible_*`` variable is treated as a potential fact.

        Tests:
            ``ansible_os_family`` and other ``ansible_*`` are allowlisted.
        """
        g, _ = _make_graph(
            task_when="ansible_os_family == 'RedHat'",
        )
        results = _run(g)
        assert results == []

    def test_item_in_loop_context(self) -> None:
        """Loop variable ``item`` is a magic variable.

        Tests:
            ``item`` is allowlisted regardless of loop presence.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ item }}"},
        )
        results = _run(g)
        assert results == []


# ---- changed_when / environment ----


class TestExtraFields:
    """L039 scans changed_when and environment fields."""

    def test_undefined_in_changed_when(self) -> None:
        """Undefined variable in changed_when triggers L039.

        Tests:
            ``deploy_status`` is not defined anywhere.
        """
        g, _ = _make_graph(task_changed_when="{{ deploy_status }} == 0")
        results = _run(g)
        assert len(results) == 1
        assert "deploy_status" in _undef_vars(results)

    def test_register_in_changed_when_same_task(self) -> None:
        """Task's own register variable in changed_when should not trigger L039.

        Regression test: register creates a variable available in changed_when
        and failed_when because those are evaluated post-task execution.

        Tests:
            ``cmd_result`` is registered on the same task that uses it in
            ``changed_when`` — this is valid Ansible and should not be flagged.
        """
        g, _ = _make_graph(
            task_module="ansible.builtin.shell",
            task_module_options={"cmd": "ufw --force default deny"},
            task_register="cmd_result",
            task_changed_when="'changed' in cmd_result.stdout",
        )
        results = _run(g)
        assert results == []

    def test_register_in_failed_when_same_task(self) -> None:
        """Task's own register variable in failed_when should not trigger L039.

        Regression test: same as changed_when — failed_when is also evaluated
        post-task, so the register variable is available.

        Tests:
            ``cmd_result`` is registered on the same task that uses it in
            ``failed_when`` — this is valid Ansible and should not be flagged.
        """
        g, _ = _make_graph(
            task_module="ansible.builtin.shell",
            task_module_options={"cmd": "ufw --force default deny"},
            task_register="cmd_result",
            task_failed_when="cmd_result.rc != 0",
        )
        results = _run(g)
        assert results == []

    def test_register_in_module_options_same_task(self) -> None:
        """Same-task register in module_options should still trigger L039.

        Module arguments are evaluated before the task runs, so the register
        variable does not exist yet.
        """
        g, _ = _make_graph(
            task_register="cmd_result",
            task_module_options={"msg": "{{ cmd_result.stdout }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert "cmd_result" in _undef_vars(results)

    def test_register_in_when_same_task(self) -> None:
        """Same-task register in when should still trigger L039."""
        g, _ = _make_graph(
            task_register="cmd_result",
            task_when="cmd_result.rc == 0",
        )
        results = _run(g)
        assert len(results) == 1
        assert "cmd_result" in _undef_vars(results)

    def test_register_in_name_same_task(self) -> None:
        """Same-task register in task name should still trigger L039."""
        g, _ = _make_graph(
            task_register="cmd_result",
            task_name="Deploy {{ cmd_result }}",
        )
        results = _run(g)
        assert len(results) == 1
        assert "cmd_result" in _undef_vars(results)

    def test_register_in_environment_same_task(self) -> None:
        """Same-task register in environment should still trigger L039."""
        g, _ = _make_graph(
            task_register="cmd_result",
            task_environment={"RESULT": "{{ cmd_result.stdout }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert "cmd_result" in _undef_vars(results)

    def test_undefined_in_environment(self) -> None:
        """Undefined variable in environment triggers L039.

        Tests:
            ``api_key`` is not defined anywhere.
        """
        g, _ = _make_graph(
            task_environment={"API_KEY": "{{ api_key }}"},
        )
        results = _run(g)
        assert len(results) == 1
        assert "api_key" in _undef_vars(results)


# ---- No Jinja ----


class TestNoJinja:
    """Tasks with no Jinja references should not trigger L039."""

    def test_plain_task(self) -> None:
        """Task with no Jinja expressions produces no violation.

        Tests:
            Static strings have no references to check.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "hello world"},
        )
        results = _run(g)
        assert results == []


# ---- Loop control variables ----


class TestLoopControlVars:
    """L039 should recognize custom loop variables from loop_control."""

    def test_custom_loop_var_not_flagged(self) -> None:
        """Custom loop_var defined via loop_control should not be flagged.

        Tests:
            ``item_site`` is defined by loop_control.loop_var, not undefined.
        """
        g, _ = _make_graph(
            task_module_options={"dest": "/etc/nginx/{{ item_site['key'] }}"},
            task_loop="{{ sites | dict2items }}",
            task_loop_control={"loop_var": "item_site"},
        )
        results = _run(g)
        assert results == []

    def test_custom_index_var_not_flagged(self) -> None:
        """Custom index_var defined via loop_control should not be flagged.

        Tests:
            ``my_idx`` is defined by loop_control.index_var.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "Item {{ my_idx }}: {{ item }}"},
            task_loop=["a", "b", "c"],
            task_loop_control={"index_var": "my_idx"},
        )
        results = _run(g)
        assert results == []

    def test_default_item_with_loop(self) -> None:
        """Default loop var ``item`` is recognized when task has a loop.

        Tests:
            ``item`` from a loop is valid even without explicit loop_var.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ item }}"},
            task_loop=["x", "y"],
        )
        results = _run(g)
        assert results == []

    def test_undefined_var_with_loop_still_flagged(self) -> None:
        """Undefined variables are still flagged even when task has a loop.

        Tests:
            ``some_undefined`` is not the loop var and should be flagged.
        """
        g, _ = _make_graph(
            task_module_options={"msg": "{{ some_undefined }}"},
            task_loop=["a", "b"],
            task_loop_control={"loop_var": "my_item"},
        )
        results = _run(g)
        assert len(results) == 1
        assert "some_undefined" in _undef_vars(results)

    def test_loop_var_shadows_play_var(self) -> None:
        """Loop variable shadows same-named variable from outer scope.

        Tests:
            ``item_site`` is defined at play level but loop_var takes precedence.
        """
        g, _ = _make_graph(
            play_vars={"item_site": "should_be_shadowed"},
            task_module_options={"dest": "/etc/{{ item_site['key'] }}"},
            task_loop="{{ sites | dict2items }}",
            task_loop_control={"loop_var": "item_site"},
        )
        results = _run(g)
        assert results == []
