"""Regression tests for graph rules on tasks shared by multiple plays."""

from __future__ import annotations

from typing import cast

import pytest

from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rules.L047_no_log_password_graph import NoLogPasswordGraphRule
from apme_engine.graph.rules.L110_debug_sensitive_vars_graph import DebugSensitiveVarsGraphRule
from apme_engine.graph.rules.R404_show_variables_graph import ShowVariablesGraphRule
from apme_engine.graph.types import YAMLDict


def _shared_include_graph(
    *,
    play_vars: tuple[YAMLDict, YAMLDict] = ({}, {}),
    play_no_logs: tuple[bool | None, bool | None] = (None, None),
    task_module: str = "ansible.builtin.debug",
    task_module_options: YAMLDict | None = None,
    task_variables: YAMLDict | None = None,
    task_set_facts: YAMLDict | None = None,
) -> tuple[ContentGraph, tuple[str, str], str, tuple[str, str]]:
    """Build two plays that include the same task node.

    Args:
        play_vars: Variable mappings defined by each play.
        play_no_logs: Explicit no_log values for the two plays.
        task_module: Module assigned to the shared task.
        task_module_options: Module arguments for the shared task.
        task_variables: Task-local variable definitions.
        task_set_facts: Variables set by the shared task.

    Returns:
        Tuple containing the graph, play IDs, shared task ID, and include-task IDs.
    """
    graph = ContentGraph()
    play_ids: list[str] = []
    include_ids: list[str] = []
    for index, (variables, no_log) in enumerate(zip(play_vars, play_no_logs, strict=True)):
        play = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[{index}]", node_type=NodeType.PLAY),
            file_path="site.yml",
            variables=variables,
            no_log=no_log,
            scope=NodeScope.OWNED,
        )
        include = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[{index}]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            scope=NodeScope.OWNED,
        )
        graph.add_node(play)
        graph.add_node(include)
        graph.add_edge(play.node_id, include.node_id, EdgeType.CONTAINS, position=1)
        play_ids.append(play.node_id)
        include_ids.append(include.node_id)

    shared_task = ContentNode(
        identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="shared.yml",
        line_start=4,
        module=task_module,
        module_options=task_module_options or {},
        variables=task_variables or {},
        set_facts=task_set_facts or {},
        scope=NodeScope.OWNED,
    )
    graph.add_node(shared_task)
    for include_id in include_ids:
        graph.add_edge(include_id, shared_task.node_id, EdgeType.INCLUDE, position=1)

    return graph, (play_ids[0], play_ids[1]), shared_task.node_id, (include_ids[0], include_ids[1])


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("unscoped_no_log", "expected_violation"),
    [(None, True), (True, False)],
)
def test_l047_checks_unscoped_paths_alongside_play_paths(
    unscoped_no_log: bool | None,
    expected_violation: bool,
) -> None:
    """Check unscoped executions when a shared task also has a play path.

    Args:
        unscoped_no_log: no_log value on the unscoped include path.
        expected_violation: Whether the unprotected path should be reported.
    """
    graph = ContentGraph()
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        no_log=True,
        scope=NodeScope.OWNED,
    )
    play_include = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        module="ansible.builtin.include_tasks",
        no_log=None,
        scope=NodeScope.OWNED,
    )
    unscoped_include = ContentNode(
        identity=NodeIdentity(path="standalone.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="standalone.yml",
        module="ansible.builtin.include_tasks",
        no_log=unscoped_no_log,
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="shared.yml",
        module="ansible.builtin.user",
        module_options={"password": "secret"},
        scope=NodeScope.OWNED,
    )
    for node in (play, play_include, unscoped_include, task):
        graph.add_node(node)
    graph.add_edge(play.node_id, play_include.node_id, EdgeType.CONTAINS, position=0)
    graph.add_edge(play_include.node_id, task.node_id, EdgeType.INCLUDE, position=0)
    graph.add_edge(unscoped_include.node_id, task.node_id, EdgeType.INCLUDE, position=0)

    result = NoLogPasswordGraphRule().process(graph, task.node_id)

    assert result is not None
    assert result.verdict is expected_violation


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("parent_no_logs", "expected_violation"),
    [((True, True), False), ((True, None), True)],
)
def test_l047_requires_no_log_on_every_unscoped_include_path(
    parent_no_logs: tuple[bool | None, bool | None],
    expected_violation: bool,
) -> None:
    """Require no_log protection on every unscoped include path.

    Args:
        parent_no_logs: no_log settings for each include parent.
        expected_violation: Whether the rule should report an unprotected path.
    """
    graph = ContentGraph()
    parents = [
        ContentNode(
            identity=NodeIdentity(path=f"shared-parent-{index}", node_type=NodeType.TASK),
            file_path=f"shared-parent-{index}.yml",
            module="ansible.builtin.include_tasks",
            no_log=no_log,
            scope=NodeScope.OWNED,
        )
        for index, no_log in enumerate(parent_no_logs)
    ]
    task = ContentNode(
        identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="shared.yml",
        module="ansible.builtin.user",
        module_options={"password": "secret"},
        scope=NodeScope.OWNED,
    )
    graph.add_node(task)
    for parent in parents:
        graph.add_node(parent)
        graph.add_edge(parent.node_id, task.node_id, EdgeType.INCLUDE)

    result = NoLogPasswordGraphRule().process(graph, task.node_id)

    assert result is not None
    assert result.verdict is expected_violation


def test_l110_requires_no_log_on_every_unscoped_include_path() -> None:
    """Require debug-task protection on every unscoped include path."""
    graph = ContentGraph()
    parents = [
        ContentNode(
            identity=NodeIdentity(path=f"shared-parent-{index}", node_type=NodeType.TASK),
            file_path=f"shared-parent-{index}.yml",
            module="ansible.builtin.include_tasks",
            no_log=no_log,
            scope=NodeScope.OWNED,
        )
        for index, no_log in enumerate((True, None))
    ]
    task = ContentNode(
        identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="shared.yml",
        module="ansible.builtin.debug",
        module_options={"msg": "{{ db_password }}"},
        scope=NodeScope.OWNED,
    )
    graph.add_node(task)
    for parent in parents:
        graph.add_node(parent)
        graph.add_edge(parent.node_id, task.node_id, EdgeType.INCLUDE)

    result = DebugSensitiveVarsGraphRule().process(graph, task.node_id)

    assert result is not None
    assert result.verdict is True


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("unscoped_no_log", "expected_violation"),
    [(None, True), (True, False)],
)
def test_l110_checks_unscoped_paths_alongside_play_paths(
    unscoped_no_log: bool | None,
    expected_violation: bool,
) -> None:
    """Check unscoped executions when a debug task also has a play path.

    Args:
        unscoped_no_log: no_log value on the unscoped include path.
        expected_violation: Whether the unprotected path should be reported.
    """
    graph = ContentGraph()
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        no_log=True,
        scope=NodeScope.OWNED,
    )
    play_include = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        module="ansible.builtin.include_tasks",
        scope=NodeScope.OWNED,
    )
    unscoped_include = ContentNode(
        identity=NodeIdentity(path="standalone.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="standalone.yml",
        module="ansible.builtin.include_tasks",
        no_log=unscoped_no_log,
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="shared.yml",
        module="ansible.builtin.debug",
        module_options={"msg": "{{ db_password }}"},
        scope=NodeScope.OWNED,
    )
    for node in (play, play_include, unscoped_include, task):
        graph.add_node(node)
    graph.add_edge(play.node_id, play_include.node_id, EdgeType.CONTAINS, position=0)
    graph.add_edge(play_include.node_id, task.node_id, EdgeType.INCLUDE, position=0)
    graph.add_edge(unscoped_include.node_id, task.node_id, EdgeType.INCLUDE, position=0)

    result = DebugSensitiveVarsGraphRule().process(graph, task.node_id)

    assert result is not None
    assert result.verdict is expected_violation


def test_r404_reports_each_shared_play_variable_scope() -> None:
    """Report variables from each enclosing play for a shared task."""
    graph, _play_ids, task_id, _include_ids = _shared_include_graph(
        play_vars=({"first_only": "one"}, {"second_only": "two"}),
    )
    rule = ShowVariablesGraphRule()
    result = rule.process(graph, task_id)

    assert result is not None
    assert result.detail is not None
    variables = cast(list[YAMLDict], result.detail["variable_set"])
    assert {(item["name"], item["play"]) for item in variables} == {
        ("first_only", "site.yml/plays[0]"),
        ("second_only", "site.yml/plays[1]"),
    }


def test_r404_reports_separate_scope_for_each_include_path() -> None:
    """Report variable provenance separately for each include path."""
    graph, play_ids, task_id, _include_ids = _shared_include_graph()
    left_include = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[left]", node_type=NodeType.TASK),
        file_path="site.yml",
        module="ansible.builtin.include_tasks",
        module_options={"file": "shared.yml"},
        variables={"left_only": "left"},
        scope=NodeScope.OWNED,
    )
    right_include = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[right]", node_type=NodeType.TASK),
        file_path="site.yml",
        module="ansible.builtin.include_tasks",
        module_options={"file": "shared.yml"},
        variables={"right_only": "right"},
        scope=NodeScope.OWNED,
    )
    graph.add_node(left_include)
    graph.add_node(right_include)
    graph.add_edge(play_ids[0], left_include.node_id, EdgeType.CONTAINS)
    graph.add_edge(play_ids[0], right_include.node_id, EdgeType.CONTAINS)
    graph.add_edge(left_include.node_id, task_id, EdgeType.INCLUDE)
    graph.add_edge(right_include.node_id, task_id, EdgeType.INCLUDE)

    result = ShowVariablesGraphRule().process(graph, task_id)

    assert result is not None
    assert result.detail is not None
    variables = cast(list[YAMLDict], result.detail["variable_set"])
    scopes = {
        (item["name"], cast(list[str], item["execution_path"])[-2])
        for item in variables
        if item["name"] in {"left_only", "right_only"}
    }
    assert scopes == {
        ("left_only", "site.yml/plays[0]/tasks[left]"),
        ("right_only", "site.yml/plays[0]/tasks[right]"),
    }


def test_r404_retains_later_play_after_an_earlier_play_reaches_its_path_limit() -> None:
    """Reserve a context for each play before using the shared path budget."""
    graph, play_ids, task_id, _include_ids = _shared_include_graph(
        play_vars=({}, {"later_play_value": "visible"}),
    )
    for index in range(64):
        include = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[0]/tasks[branch-{index:03}]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            scope=NodeScope.OWNED,
        )
        graph.add_node(include)
        graph.add_edge(play_ids[0], include.node_id, EdgeType.CONTAINS, position=index + 2)
        graph.add_edge(include.node_id, task_id, EdgeType.INCLUDE, position=1)

    result = ShowVariablesGraphRule().process(graph, task_id)

    assert result is not None
    assert result.verdict is True
    assert result.detail is not None
    variables = cast(list[YAMLDict], result.detail["variable_set"])
    assert any(entry["name"] == "later_play_value" and entry.get("play") == "site.yml/plays[1]" for entry in variables)
    assert result.detail["execution_paths_truncated"] is True


def test_r404_reports_truncation_when_only_omitted_paths_have_variables() -> None:
    """Do not return a clean result when every retained scope is empty."""
    graph, play_ids, task_id, _include_ids = _shared_include_graph()
    for index in range(63):
        include = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[0]/tasks[branch-{index:03}]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            scope=NodeScope.OWNED,
        )
        graph.add_node(include)
        graph.add_edge(play_ids[0], include.node_id, EdgeType.CONTAINS, position=index + 2)
        graph.add_edge(include.node_id, task_id, EdgeType.INCLUDE, position=1)
    last_include = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[zzzz]", node_type=NodeType.TASK),
        file_path="site.yml",
        module="ansible.builtin.include_tasks",
        module_options={"file": "shared.yml"},
        variables={"omitted_path_value": "visible"},
        scope=NodeScope.OWNED,
    )
    graph.add_node(last_include)
    graph.add_edge(play_ids[0], last_include.node_id, EdgeType.CONTAINS, position=100)
    graph.add_edge(last_include.node_id, task_id, EdgeType.INCLUDE, position=1)

    result = ShowVariablesGraphRule().process(graph, task_id)

    assert result is not None
    assert result.verdict is True
    assert result.detail is not None
    assert result.detail["variable_set"] == []
    assert result.detail["execution_paths_truncated"] is True
