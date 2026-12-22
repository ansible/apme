"""Tests for graph_opa_payload (ADR-044 Phase 1)."""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from apme_engine.engine.graph_opa_payload import (
    OpaPayloadSerializationError,
    build_hierarchy_from_graph,
    content_node_to_opa_dict,
)
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeType,
)
from apme_engine.graph.types import YAMLDict, YAMLValue


def _make_minimal_graph() -> ContentGraph:
    """Build a small graph: playbook -> play -> 2 tasks.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    pb = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
        name="site",
    )
    g.add_node(pb)

    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        line_start=1,
        line_end=25,
        name="Install web",
        become={"become": True, "become_user": "root"},
    )
    g.add_node(play)
    g.add_edge("site.yml", "site.yml/plays[0]", EdgeType.CONTAINS)

    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=5,
        line_end=10,
        name="Install nginx",
        module="ansible.builtin.package",
        module_options={"name": "nginx", "state": "present"},
        options={"when": "ansible_os_family == 'Debian'"},
    )
    g.add_node(task)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)

    return g


def _defaults_node(graph: ContentGraph, name: str, node_type: NodeType, defaults: YAMLValue = None) -> ContentNode:
    """Add a scope node for defaults transport tests.

    Args:
        graph: Graph to extend.
        name: Stable node ID.
        node_type: Scope or task type.
        defaults: Raw local defaults layer, if supplied.

    Returns:
        The added node.
    """
    node = ContentNode(
        identity=NodeIdentity(path=name, node_type=node_type),
        module="ansible.builtin.file" if node_type in {NodeType.TASK, NodeType.HANDLER} else "",
        options={"module_defaults": defaults} if defaults is not None else {},
    )
    graph.add_node(node)
    return node


def test_hierarchy_budget_bounds_repeated_defaults_across_tasks() -> None:
    """A shared defaults layer cannot expand without bound across many tasks."""
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    root = _defaults_node(graph, "site.yml", NodeType.PLAYBOOK)
    play = _defaults_node(graph, "site.yml/play", NodeType.PLAY, {"file": {"owner": "x" * 400}})
    graph.add_edge(root.node_id, play.node_id, EdgeType.CONTAINS)
    tasks = []
    for index in range(5):
        task = _defaults_node(graph, f"site.yml/task-{index}", NodeType.TASK)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        tasks.append(task)
    with patch.object(graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 1024):
        batch = graph_opa_payload.content_nodes_to_opa_dicts(tasks, graph)
        hierarchy = build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    trees = hierarchy["hierarchy"]
    assert isinstance(trees, list) and isinstance(trees[0], dict)
    tree_nodes = trees[0]["nodes"]
    assert isinstance(tree_nodes, list)
    for nodes in (batch, tree_nodes):
        serialized = [node for node in nodes if isinstance(node, dict) and node["type"] == "taskcall"]
        assert len(serialized) == 5
        assert any(node.get("module_defaults_incomplete") for node in serialized)
        assert any(not node.get("module_defaults_incomplete") for node in serialized)


@pytest.mark.parametrize("mode", ["batch", "hierarchy"])  # type: ignore[untyped-decorator]
def test_zero_defaults_budget_preserves_empty_and_inactive_contexts(mode: str) -> None:
    """Empty execution context and inactive inventory need no defaults allowance.

    Args:
        mode: Incremental node batch or full hierarchy serialization.
    """
    from pathlib import Path

    from apme_engine.engine import graph_opa_payload
    from apme_engine.validators.ansible.module_defaults import resolve_module_defaults

    graph = ContentGraph()
    role = _defaults_node(graph, "role", NodeType.ROLE)
    tasks = []
    for name in ("main.yml", "unused.yml"):
        taskfile = _defaults_node(graph, name, NodeType.TASKFILE)
        graph.add_edge(role.node_id, taskfile.node_id, EdgeType.CONTAINS)
        graph.g[role.node_id][taskfile.node_id][0].update(role_section="tasks", role_file=name)
        task = _defaults_node(graph, f"{name}/task", NodeType.TASK)
        task.module_options = {"path": "/tmp/example"}
        graph.add_edge(taskfile.node_id, task.node_id, EdgeType.CONTAINS)
        tasks.append(task)
    cycle = _defaults_node(graph, "cycle", NodeType.BLOCK)
    cyclic_task = _defaults_node(graph, "cyclic-task", NodeType.TASK)
    graph.add_edge(role.node_id, cycle.node_id, EdgeType.CONTAINS)
    graph.add_edge(cycle.node_id, cyclic_task.node_id, EdgeType.CONTAINS)
    graph.add_edge(cyclic_task.node_id, cycle.node_id, EdgeType.CONTAINS)
    tasks.append(cyclic_task)

    with patch.object(graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 0):
        if mode == "batch":
            payloads = graph_opa_payload.content_nodes_to_opa_dicts(tasks, graph)
        else:
            hierarchy = build_hierarchy_from_graph(graph, scan_type="role", scan_name="example")
            trees = hierarchy["hierarchy"]
            assert isinstance(trees, list) and isinstance(trees[0], dict)
            nodes = trees[0]["nodes"]
            assert isinstance(nodes, list)
            payloads = [node for node in nodes if isinstance(node, dict) and node["type"] == "taskcall"]
    by_key = {node["key"]: node for node in payloads}
    active, inactive = (by_key[task.node_id] for task in tasks[:2])
    assert active["module_defaults_contexts"] == [[]]
    assert "module_defaults_incomplete" not in active
    assert "args_serialization_incomplete" not in active
    assert active["module_options"] == {"path": "/tmp/example"}
    assert inactive["module_defaults_contexts"] == []
    assert inactive["module_defaults_inactive"] is True
    assert "module_defaults_incomplete" not in inactive
    incomplete = by_key[cyclic_task.node_id]
    assert incomplete["module_defaults_incomplete"] is True
    assert "module_defaults_inactive" not in incomplete
    with patch("apme_engine.validators.ansible.module_defaults._resolve", side_effect=AssertionError):
        result = resolve_module_defaults([dict(active), dict(inactive), dict(incomplete)], Path("/unused-runtime"))
    assert result.tasks == [active]
    assert len(result.violations) == 1
    assert "context is incomplete" in str(result.violations[0]["message"])


@pytest.mark.parametrize("mode", ["batch", "hierarchy"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("limit", ["nodes", "bytes"])  # type: ignore[untyped-decorator]
def test_shared_include_arguments_use_batch_work_budget(mode: str, limit: str) -> None:
    """Repeated apply defaults cannot bypass the aggregate conversion allowance.

    Args:
        mode: Incremental batch or two hierarchy roots sharing tasks.
        limit: The work allowance exhausted by repeated argument conversion.
    """
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    roots = [_defaults_node(graph, name, NodeType.PLAYBOOK) for name in ("first.yml", "second.yml")]
    target = _defaults_node(graph, "inner.yml", NodeType.TASKFILE)
    arguments: YAMLDict = {"file": "inner.yml", "apply": {"module_defaults": {"file": {"owner": "x" * 400}}}}
    tasks = []
    for index in range(100):
        task = _defaults_node(graph, f"task-{index:03}", NodeType.TASK)
        task.module = "ansible.builtin.include_tasks"
        task.module_options = arguments
        graph.add_edge(task.node_id, target.node_id, EdgeType.INCLUDE)
        for root in roots:
            graph.add_edge(root.node_id, task.node_id, EdgeType.CONTAINS, position=index)
        tasks.append(task)
    empty = _defaults_node(graph, "z-empty", NodeType.TASK)
    for root in roots:
        graph.add_edge(root.node_id, empty.node_id, EdgeType.CONTAINS, position=101)
    tasks.append(empty)
    original = graph_opa_payload.json_safe
    allowances = []
    before = []

    def convert(value: YAMLValue, *, _budget: list[int] | None = None) -> YAMLValue:
        """Observe each argument conversion's remaining shared work allowance.

        Args:
            value: Authored arguments or defaults context sent to the converter.
            _budget: Shared conversion work allowance.

        Returns:
            The real converter's result.
        """
        if isinstance(value, dict) and "apply" in value:
            assert _budget is not None
            allowances.append(_budget)
            before.append(tuple(_budget))
        return original(value, _budget=_budget)

    node_limit = 30 if limit == "nodes" else 200_000
    byte_limit = 2048 if limit == "bytes" else 32 * 1024 * 1024
    with (
        patch.object(graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 0),
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_NODE_LIMIT", node_limit),
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", byte_limit),
        patch.object(graph_opa_payload, "json_safe", side_effect=convert),
        pytest.raises(OpaPayloadSerializationError, match="module_options on task-"),
    ):
        if mode == "batch":
            graph_opa_payload.content_nodes_to_opa_dicts(tasks, graph)
        else:
            build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    assert 1 < len(allowances) <= 6
    assert all(allowance is allowances[0] for allowance in allowances)
    assert before[0] == (node_limit, byte_limit)
    assert before[-1][0 if limit == "nodes" else 1] < before[0][0 if limit == "nodes" else 1]
    assert all(0 <= allowance[0] <= node_limit and 0 <= allowance[1] <= byte_limit for allowance in before)
    assert all(task.module_options is arguments for task in tasks[:-1])
    assert arguments == {"file": "inner.yml", "apply": {"module_defaults": {"file": {"owner": "x" * 400}}}}


@pytest.mark.parametrize("mode", ["batch", "hierarchy"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("limit", ["nodes", "bytes"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "scope",
    ["local_action", "vars", "loop", "environment", "with_items", "play-vars", "play-environment", "play-become"],
)
def test_policy_options_share_aggregate_work_budget(mode: str, limit: str, scope: str) -> None:
    """Repeated aliases in options must fail assessment before unbounded copying.

    Args:
        mode: Incremental batch or full hierarchy serialization.
        limit: Node or byte allowance exhausted by repeated option conversions.
        scope: Task or play policy field retaining the shared alias.
    """
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    root = _defaults_node(graph, "site.yml", NodeType.PLAYBOOK)
    shared: YAMLDict = {"aliased": ["private-source-value" * 10] * 4}
    nodes = []
    for index in range(100):
        node = _defaults_node(graph, f"node-{index:03}", NodeType.PLAY if scope.startswith("play-") else NodeType.TASK)
        if scope == "play-vars":
            node.variables = shared
        elif scope == "play-become":
            node.become = {"become_user": shared}
        else:
            node.options = {scope.removeprefix("play-"): shared}
        graph.add_edge(root.node_id, node.node_id, EdgeType.CONTAINS, position=index)
        nodes.append(node)
    original = graph_opa_payload.json_safe
    allowances: list[list[int]] = []
    copied = 0

    def convert(value: YAMLValue, *, _budget: list[int] | None = None) -> YAMLValue:
        """Observe conversion of the aliased field across distinct nodes.

        Args:
            value: Policy field or defaults context being copied.
            _budget: Shared conversion allowance.

        Returns:
            The bounded converter's result.
        """
        nonlocal copied
        if value is shared:
            assert _budget is not None
            allowances.append(_budget)
            result = original(value, _budget=_budget)
            copied += 1
            return result
        return original(value, _budget=_budget)

    field_name = "become_user" if scope == "play-become" else scope.removeprefix("play-")
    with (
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_NODE_LIMIT", 20 if limit == "nodes" else 200_000),
        patch.object(
            graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", 2048 if limit == "bytes" else 32 * 1024 * 1024
        ),
        patch.object(graph_opa_payload, "json_safe", side_effect=convert),
        pytest.raises(OpaPayloadSerializationError, match=rf"options\.{field_name} on node-") as error,
    ):
        if mode == "batch":
            graph_opa_payload.content_nodes_to_opa_dicts(nodes, graph)
        else:
            build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    assert 0 < copied < 5
    assert len(allowances) == copied + 1
    assert all(allowance is allowances[0] for allowance in allowances)
    assert "private-source-value" not in str(error.value)
    assert shared == {"aliased": ["private-source-value" * 10] * 4}


@pytest.mark.parametrize("mode", ["batch", "hierarchy"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("limit", ["nodes", "bytes"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "detail", ["plain", "command", "pkg", "version", "src", "dest", "path", "exec_files"]
)
def test_annotations_and_locations_share_aggregate_work_budget(mode: str, limit: str, detail: str) -> None:
    """Annotation helpers cannot reset the shared policy conversion allowance.

    Args:
        mode: Incremental batch or full hierarchy serialization.
        limit: Node or byte allowance exhausted by repeated annotation conversion.
        detail: Annotation value converted through a nested helper.
    """
    from apme_engine.engine import graph_opa_payload
    from apme_engine.engine.models import (
        Arguments,
        Location,
    )
    from apme_engine.engine.risk_models import (
        Annotation,
        RiskAnnotation,
    )

    graph = ContentGraph()
    root = _defaults_node(graph, "site.yml", NodeType.PLAYBOOK)
    raw = "private-source-value" * 20
    annotation: Annotation
    if detail == "plain":
        annotation = Annotation(key=raw)
    else:
        risk = RiskAnnotation(risk_type="cmd_exec")
        if detail == "command":
            risk.command = Arguments(raw=[raw] * 4)
        elif detail in {"src", "dest", "path", "exec_files"}:
            location = Location(type="file", value=raw)
            setattr(risk, detail, [location] * 4 if detail == "exec_files" else location)
        else:
            setattr(risk, detail, [raw] * 4)
        annotation = risk
    nodes = []
    for index in range(100):
        node = _defaults_node(graph, f"task-{index:03}", NodeType.TASK)
        node.annotations = [annotation]
        graph.add_edge(root.node_id, node.node_id, EdgeType.CONTAINS, position=index)
        nodes.append(node)
    original = graph_opa_payload.json_safe
    allowances: list[list[int]] = []

    def convert(value: YAMLValue, *, _budget: list[int] | None = None) -> YAMLValue:
        """Track work charged by annotation and location helper calls.

        Args:
            value: Policy field or defaults context being copied.
            _budget: Shared conversion allowance.

        Returns:
            The bounded converter's result.
        """
        if not isinstance(value, list):
            assert _budget is not None
        if _budget is not None:
            allowances.append(_budget)
        return original(value, _budget=_budget)

    with (
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_NODE_LIMIT", 30 if limit == "nodes" else 200_000),
        patch.object(
            graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", 2048 if limit == "bytes" else 32 * 1024 * 1024
        ),
        patch.object(graph_opa_payload, "json_safe", side_effect=convert),
        pytest.raises(OpaPayloadSerializationError, match="annotations on task-") as error,
    ):
        if mode == "batch":
            graph_opa_payload.content_nodes_to_opa_dicts(nodes, graph)
        else:
            build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    assert 1 < len(allowances) < 50
    assert all(allowance is allowances[0] for allowance in allowances)
    assert "private-source-value" not in str(error.value)
    assert all(node.annotations[0] is annotation for node in nodes)


def test_policy_work_budget_is_shared_across_fields_nodes_and_hierarchy_roots() -> None:
    """Neither a different field nor another hierarchy root resets the allowance."""
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    task = _defaults_node(graph, "shared-task", NodeType.TASK)
    task.module_options = {"path": "x" * 100}
    task.options = {"environment": {"VALUE": "x" * 100}}
    play = _defaults_node(graph, "shared-play", NodeType.PLAY)
    play.variables = {"value": "x" * 100}
    graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    for name in ("first.yml", "second.yml"):
        root = _defaults_node(graph, name, NodeType.PLAYBOOK)
        graph.add_edge(root.node_id, play.node_id, EdgeType.CONTAINS)
    original = graph_opa_payload.content_node_to_opa_dict
    visited: list[str] = []

    def serialize(node: ContentNode, **kwargs: object) -> YAMLDict:
        """Record root traversal while preserving the real serializer.

        Args:
            node: The current hierarchy node.
            **kwargs: Private context and allowance arguments.

        Returns:
            Serialized node if it fits the shared work allowance.
        """
        visited.append(node.node_id)
        return original(node, **kwargs)  # type: ignore[arg-type]

    with (
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", 500),
        patch.object(graph_opa_payload, "content_node_to_opa_dict", side_effect=serialize),
        pytest.raises(OpaPayloadSerializationError, match="shared-task"),
    ):
        build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    assert visited.count("shared-task") == 2
    assert visited.index("second.yml") > visited.index("shared-task")


def test_inferred_annotation_conversion_cannot_bypass_remaining_work_budget() -> None:
    """The inferred copy is charged in addition to its authored arguments."""
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    task = _defaults_node(graph, "download", NodeType.TASK)
    task.module = "ansible.builtin.get_url"
    task.module_options = {"url": "https://example.test/" + "x" * 300, "dest": "/tmp/example"}
    with (
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", 500),
        pytest.raises(OpaPayloadSerializationError, match="annotations.inbound_transfer on download"),
    ):
        graph_opa_payload.content_nodes_to_opa_dicts([task], graph)


def test_empty_policy_input_needs_no_conversion_work_budget() -> None:
    """A task with no arguments, options, or annotations remains assessable."""
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    task = _defaults_node(graph, "empty-task", NodeType.TASK)
    with (
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_NODE_LIMIT", 0),
        patch.object(graph_opa_payload, "_HIERARCHY_ARGUMENT_BYTE_LIMIT", 0),
        patch.object(graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 0),
    ):
        assert graph_opa_payload.content_nodes_to_opa_dicts([task], graph) == [content_node_to_opa_dict(task, graph)]


@pytest.mark.parametrize("mode", ["batch", "hierarchy"])  # type: ignore[untyped-decorator]
def test_exhausted_defaults_budget_skips_copies_and_caches_shared_sizes(mode: str) -> None:
    """Rejected inherited contexts cannot repeatedly copy a large shared layer.

    Args:
        mode: Incremental node batch or a hierarchy with two shared roots.
    """
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    play = _defaults_node(graph, "play", NodeType.PLAY, {"file": {"owner": "x" * 400}})
    for name in ("first.yml", "second.yml"):
        root = _defaults_node(graph, name, NodeType.PLAYBOOK)
        graph.add_edge(root.node_id, play.node_id, EdgeType.CONTAINS)
    tasks = []
    for index in range(100):
        task = _defaults_node(graph, f"task-{index:03}", NodeType.TASK)
        task.module_options = {"path": "/tmp/example"}
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS, position=index)
        tasks.append(task)
    small = _defaults_node(graph, "small", NodeType.TASK, {"file": {"owner": "small"}})
    for name in ("first.yml", "second.yml"):
        graph.add_edge(name, small.node_id, EdgeType.CONTAINS, position=101)
    tasks.append(small)
    # Capture only context-copy attempts, excluding raw cache construction and
    # unrelated authored arguments serialized by the same json_safe helper.
    context_copies = 0
    original = graph_opa_payload.json_safe

    def convert(value: YAMLValue, *, _budget: list[int] | None = None) -> YAMLValue:
        """Count task-context copying without changing JSON conversion.

        Args:
            value: Value passed to the real converter.
            _budget: Optional cache construction allowance.

        Returns:
            The original converter's result.
        """
        nonlocal context_copies
        if isinstance(value, list) and value and isinstance(value[0], list):
            context_copies += 1
        return original(value, _budget=_budget)

    with (
        patch.object(graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 1024),
        patch.object(graph_opa_payload, "json_safe", side_effect=convert),
        patch.object(
            graph_opa_payload, "_measure_defaults_layer", wraps=graph_opa_payload._measure_defaults_layer
        ) as measure,
    ):
        if mode == "batch":
            payloads = graph_opa_payload.content_nodes_to_opa_dicts(tasks, graph)
        else:
            hierarchy = build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
            trees = hierarchy["hierarchy"]
            assert isinstance(trees, list)
            payloads = []
            for tree in trees:
                assert isinstance(tree, dict) and isinstance(tree["nodes"], list)
                payloads.extend(node for node in tree["nodes"] if isinstance(node, dict) and node["type"] == "taskcall")
    retained = [node for node in payloads if not node.get("module_defaults_incomplete")]
    rejected = [node for node in payloads if node.get("module_defaults_incomplete")]
    assert len(rejected) >= 98
    assert context_copies == len(retained)
    assert measure.call_count == 2  # shared large layer and independent small layer
    assert sum(len(json.dumps(node["module_defaults_contexts"])) for node in retained) <= 1024
    assert any(node["key"] == small.node_id for node in retained)
    assert all(node["module_defaults_contexts"] == [] for node in rejected)
    assert all(node["module_options"] == {"path": "/tmp/example"} for node in rejected)


@pytest.mark.parametrize("difference", [0, -1])  # type: ignore[untyped-decorator]
def test_defaults_preflight_matches_serialized_unicode_budget(difference: int) -> None:
    """JSON escapes and separators are accounted for before conversion.

    Args:
        difference: Exact-fit allowance or one byte less than the serialized size.
    """
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    layer: YAMLDict = {"file": {"é🐍": ['quote"\\\n', True, None, 3.25], "mode": "0644"}}
    task = _defaults_node(graph, "task", NodeType.TASK, layer)
    contexts = graph_opa_payload._build_module_defaults_contexts(graph)
    size = len(json.dumps([[layer]]))
    remaining = [size + difference]
    budget = graph_opa_payload._DefaultsPayloadBudget(remaining)
    original = graph_opa_payload.json_safe
    copies = 0

    def convert(value: YAMLValue, *, _budget: list[int] | None = None) -> YAMLValue:
        """Reject unexpected context allocation when the output cannot fit.

        Args:
            value: Value supplied for conversion.
            _budget: Optional construction budget.

        Returns:
            JSON-compatible converted value.
        """
        nonlocal copies
        if isinstance(value, list):
            copies += 1
            assert difference == 0, "A rejected context must not be copied"
        return original(value, _budget=_budget)

    with patch.object(graph_opa_payload, "json_safe", side_effect=convert):
        payload = content_node_to_opa_dict(
            task, graph, _module_defaults_contexts=contexts, _defaults_payload_budget=budget
        )
    graph_opa_payload._limit_defaults_payload(payload, remaining)
    if difference == 0:
        assert payload["module_defaults_contexts"] == [[layer]]
        assert "module_defaults_incomplete" not in payload
        assert remaining == [0]
        assert copies == 1
    else:
        assert payload["module_defaults_contexts"] == []
        assert payload["module_defaults_incomplete"] is True
        assert remaining == [size - 1]
        assert copies == 0


def test_overexpanded_context_sizes_are_cached_without_conversion() -> None:
    """A shared context exceeding per-task limits is measured only once."""
    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    layer: YAMLDict = {"file": {"owner": ["root"] * 10}}
    play = _defaults_node(graph, "play", NodeType.PLAY, layer)
    block = _defaults_node(graph, "block", NodeType.BLOCK, layer)
    graph.add_edge(play.node_id, block.node_id, EdgeType.CONTAINS)
    tasks = []
    for index in range(20):
        task = _defaults_node(graph, f"task-{index:02}", NodeType.TASK)
        graph.add_edge(block.node_id, task.node_id, EdgeType.CONTAINS)
        tasks.append(task)
    contexts = graph_opa_payload._build_module_defaults_contexts(graph)
    with (
        patch.object(graph_opa_payload, "_JSON_SAFE_NODE_LIMIT", 20),
        patch.object(graph_opa_payload, "_build_module_defaults_contexts", return_value=contexts),
        patch.object(
            graph_opa_payload, "_measure_defaults_layer", wraps=graph_opa_payload._measure_defaults_layer
        ) as measure,
        patch.object(graph_opa_payload, "json_safe", wraps=graph_opa_payload.json_safe) as convert,
    ):
        payloads = graph_opa_payload.content_nodes_to_opa_dicts(tasks, graph)
    assert measure.call_count == 1
    assert all(not isinstance(call.args[0], list) for call in convert.call_args_list)
    assert all(node["module_defaults_incomplete"] is True for node in payloads)
    assert all(node["module_defaults_contexts"] == [] for node in payloads)


def test_incomplete_context_takes_precedence_over_inactive_inventory() -> None:
    """Conflicting markers must report incomplete coverage instead of skipping it."""
    from pathlib import Path

    from apme_engine.validators.ansible.module_defaults import resolve_module_defaults

    task: dict[str, object] = {
        "module": "file",
        "module_options": {},
        "module_defaults_contexts": [],
        "module_defaults_incomplete": True,
        "module_defaults_inactive": True,
    }
    with patch("apme_engine.validators.ansible.module_defaults._resolve", side_effect=AssertionError):
        result = resolve_module_defaults([task], Path("/unused-runtime"))
    assert result.tasks == []
    assert len(result.violations) == 1
    assert "incomplete" in str(result.violations[0]["message"])


def test_full_hierarchy_reuses_one_defaults_context_cache() -> None:
    """All roots share one positional DP pass and agree with standalone graph calls."""
    from apme_engine.engine import graph_opa_payload

    graph = _make_minimal_graph()
    second_root = _defaults_node(graph, "other.yml", NodeType.PLAYBOOK)
    task = graph.get_node("site.yml/plays[0]/tasks[0]")
    assert task is not None
    graph.add_edge(second_root.node_id, task.node_id, EdgeType.IMPORT)
    expected = content_node_to_opa_dict(task, graph)
    with (
        patch.object(
            graph_opa_payload,
            "_build_module_defaults_contexts",
            wraps=graph_opa_payload._build_module_defaults_contexts,
        ) as build,
        patch.object(graph, "positional_ancestors", side_effect=AssertionError("No repeated ancestry walks")),
    ):
        payload = build_hierarchy_from_graph(graph, scan_type="project", scan_name="example")
    assert build.call_count == 1
    with patch.object(
        graph_opa_payload,
        "_build_module_defaults_contexts",
        wraps=graph_opa_payload._build_module_defaults_contexts,
    ) as batch_build:
        batch = graph_opa_payload.content_nodes_to_opa_dicts([task, second_root], graph)
    assert batch_build.call_count == 1
    assert batch[0] == expected
    hierarchy = payload["hierarchy"]
    assert isinstance(hierarchy, list) and len(hierarchy) == 2
    for tree in hierarchy:
        assert isinstance(tree, dict) and isinstance(tree["nodes"], list)
        tasks = [node for node in tree["nodes"] if isinstance(node, dict) and node.get("key") == task.node_id]
        assert tasks == [expected]


def test_defaults_context_cache_limits_retained_references() -> None:
    """An aggregate bound marks later inherited contexts incomplete."""
    from unittest.mock import patch

    from apme_engine.engine import graph_opa_payload

    graph = ContentGraph()
    play = _defaults_node(graph, "budget-play", NodeType.PLAY, {"file": {"owner": "root"}})
    first = _defaults_node(graph, "budget-first", NodeType.TASK)
    second = _defaults_node(graph, "budget-second", NodeType.TASK)
    graph.add_edge(play.node_id, first.node_id, EdgeType.CONTAINS)
    graph.add_edge(play.node_id, second.node_id, EdgeType.CONTAINS)
    with patch.object(graph_opa_payload, "_DEFAULTS_CONTEXT_REFERENCE_LIMIT", 4):
        contexts = graph_opa_payload._build_module_defaults_contexts(graph)
    assert contexts[first.node_id].incomplete is False
    assert contexts[second.node_id].incomplete is True
