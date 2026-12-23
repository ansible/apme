"""Tests for VariableProvenanceResolver, PropertyOrigin, VariableProvenance (ADR-044)."""

from __future__ import annotations

import pytest

import apme_engine.graph.variable_provenance as variable_provenance
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeType,
)
from apme_engine.graph.types import YAMLDict
from apme_engine.graph.variable_provenance import (
    ProvenanceSource,
    VariableProvenanceResolver,
)


def _make_graph_with_vars() -> ContentGraph:
    """Graph with play -> task, play has become and vars, task has local vars.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        line_start=1,
        line_end=30,
        variables={"app_port": 8080, "app_name": "myapp"},
        become={"become": True, "become_user": "root"},
        environment={"PATH": "/usr/bin"},
    )
    g.add_node(play)

    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=10,
        line_end=15,
        variables={"local_var": "value", "app_port": 9090},
    )
    g.add_node(task)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)

    return g


def _make_graph_with_role() -> ContentGraph:
    """Graph with play -> role, role has defaults and vars.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        variables={"play_var": "pv"},
    )
    g.add_node(play)

    role = ContentNode(
        identity=NodeIdentity(path="roles/web", node_type=NodeType.ROLE),
        file_path="roles/web",
        default_variables={"nginx_port": 80},
        role_variables={"nginx_workers": 4},
    )
    g.add_node(role)
    g.add_edge("site.yml/plays[0]", "roles/web", EdgeType.DEPENDENCY)

    taskfile = ContentNode(
        identity=NodeIdentity(path="roles/web/tasks/main.yml", node_type=NodeType.TASKFILE),
        file_path="roles/web/tasks/main.yml",
    )
    g.add_node(taskfile)
    g.add_edge("roles/web", "roles/web/tasks/main.yml", EdgeType.CONTAINS)

    task = ContentNode(
        identity=NodeIdentity(path="roles/web/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
        file_path="roles/web/tasks/main.yml",
        line_start=1,
        variables={"task_var": "tv"},
    )
    g.add_node(task)
    g.add_edge("roles/web/tasks/main.yml", "roles/web/tasks/main.yml/tasks[0]", EdgeType.CONTAINS)

    return g


def _add_play_child(
    g: ContentGraph,
    play_id: str,
    child_id: str,
    position: int,
    section: str,
) -> None:
    """Add a play CONTAINS edge annotated with its play section.

    Args:
        g: Graph to extend.
        play_id: Play node ID.
        child_id: Child node ID.
        position: Sibling position.
        section: Play section name (``pre_tasks``, ``tasks``, ``handlers``, ...).
    """
    key = g.add_edge(play_id, child_id, EdgeType.CONTAINS, position=position)
    g.g[play_id][child_id][key]["play_section"] = section


def _make_graph_with_data_flow() -> ContentGraph:
    """Graph with register + set_fact data flow.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    play = ContentNode(
        identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
        file_path="site.yml",
    )
    g.add_node(play)

    producer = ContentNode(
        identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        register="cmd_result",
        set_facts={"deploy_ts": "{{ ansible_date_time.iso8601 }}"},
    )
    g.add_node(producer)
    g.add_edge("play", "play/tasks[0]", EdgeType.CONTAINS)

    consumer = ContentNode(
        identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
        file_path="site.yml",
    )
    g.add_node(consumer)
    g.add_edge("play", "play/tasks[1]", EdgeType.CONTAINS)
    g.add_edge("play/tasks[0]", "play/tasks[1]", EdgeType.DATA_FLOW)

    return g


def _make_graph_with_vars_file() -> ContentGraph:
    """Graph with play -> vars_file.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    play = ContentNode(
        identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
        file_path="site.yml",
    )
    g.add_node(play)

    vf = ContentNode(
        identity=NodeIdentity(path="vars/secrets.yml", node_type=NodeType.VARS_FILE),
        file_path="vars/secrets.yml",
        variables={"db_password": "secret123"},
    )
    g.add_node(vf)
    g.add_edge("play", "vars/secrets.yml", EdgeType.VARS_INCLUDE)

    task = ContentNode(
        identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
    )
    g.add_node(task)
    g.add_edge("play", "play/tasks[0]", EdgeType.CONTAINS)

    return g


def _make_multi_play_graph(
    plays: list[list[YAMLDict]],
) -> tuple[ContentGraph, list[str], list[list[str]]]:
    """Build a playbook with ordered set_fact tasks per play.

    Args:
        plays: One list of ``set_fact`` mappings per play, in order.

    Returns:
        Tuple of (graph, play node IDs, task node IDs per play).
    """
    g = ContentGraph()
    pb = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
    )
    g.add_node(pb)
    play_ids: list[str] = []
    tasks_by_play: list[list[str]] = []
    for play_index, fact_sets in enumerate(plays):
        play = ContentNode(
            identity=NodeIdentity(path=f"site.yml/plays[{play_index}]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1 + play_index * 20,
        )
        g.add_node(play)
        g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS, position=play_index)
        play_ids.append(play.node_id)
        task_ids: list[str] = []
        for task_index, facts in enumerate(fact_sets):
            task = ContentNode(
                identity=NodeIdentity(
                    path=f"site.yml/plays[{play_index}]/tasks[{task_index}]",
                    node_type=NodeType.TASK,
                ),
                file_path="site.yml",
                line_start=5 + play_index * 20 + task_index * 2,
                module="ansible.builtin.set_fact",
                set_facts=dict(facts),
            )
            g.add_node(task)
            g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS, position=task_index)
            task_ids.append(task.node_id)
        tasks_by_play.append(task_ids)
    return g, play_ids, tasks_by_play


# ---------------------------------------------------------------------------
# VariableProvenance
# ---------------------------------------------------------------------------


class TestVariableProvenance:
    """Tests for ``VariableProvenanceResolver.resolve_variables``."""

    def test_local_shadows_play(self) -> None:
        """Verify task vars shadow play vars and locals are tagged correctly."""
        g = _make_graph_with_vars()
        resolver = VariableProvenanceResolver(g)
        provs = resolver.resolve_variables("site.yml/plays[0]/tasks[0]")

        assert "local_var" in provs
        assert provs["local_var"].source == ProvenanceSource.LOCAL

        assert "app_port" in provs
        assert provs["app_port"].source == ProvenanceSource.LOCAL
        assert provs["app_port"].value == 9090

        assert "app_name" in provs
        assert provs["app_name"].source == ProvenanceSource.PLAY

    def test_role_vars_and_defaults(self) -> None:
        """Verify role-scoped task resolves task-local variables."""
        g = _make_graph_with_role()
        resolver = VariableProvenanceResolver(g)
        provs = resolver.resolve_variables("roles/web/tasks/main.yml/tasks[0]")

        assert "task_var" in provs
        assert provs["task_var"].source == ProvenanceSource.LOCAL

    def test_runtime_data_flow(self) -> None:
        """Verify register and set_fact flow appear as runtime provenance."""
        g = _make_graph_with_data_flow()
        resolver = VariableProvenanceResolver(g)
        provs = resolver.resolve_variables("play/tasks[1]")

        assert "cmd_result" in provs
        assert provs["cmd_result"].source == ProvenanceSource.RUNTIME
        assert provs["cmd_result"].defining_node_id == "play/tasks[0]"

        assert "deploy_ts" in provs
        assert provs["deploy_ts"].source == ProvenanceSource.RUNTIME

    def test_vars_file_variables(self) -> None:
        """Verify vars_file variables resolve with VARS_FILE source."""
        g = _make_graph_with_vars_file()
        resolver = VariableProvenanceResolver(g)
        provs = resolver.resolve_variables("play/tasks[0]")

        assert "db_password" in provs
        assert provs["db_password"].source == ProvenanceSource.VARS_FILE
        assert provs["db_password"].defining_node_id == "vars/secrets.yml"

    def test_play_context_merges_dual_include_paths(self) -> None:
        """Shared tasks resolve vars from every include path in the play."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            variables={"from_a": "a"},
        )
        include_b = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            variables={"from_b": "b"},
        )
        shared_task = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
        )
        for node in (play, include_a, include_b, shared_task):
            g.add_node(node)
        g.add_edge(play.node_id, include_a.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, include_b.node_id, EdgeType.CONTAINS)
        g.add_edge(include_a.node_id, shared_task.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b.node_id, shared_task.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        play_scope = g.play_scoped_node_ids(play.node_id)
        provs = resolver.resolve_variables(
            shared_task.node_id,
            play_context_id=play.node_id,
            play_scope=play_scope,
        )
        assert provs["from_a"].value == "a"
        assert provs["from_b"].value == "b"


class TestPrecedingRuntimeDefinitions:
    """Tests for ``VariableProvenanceResolver.preceding_runtime_definitions``."""

    def test_returns_earlier_set_fact(self) -> None:
        """An earlier assignment of the same name is returned with its value."""
        g, play_ids, tasks = _make_multi_play_graph([[{"fixture_color": "blue"}, {"fixture_color": "green"}]])
        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            tasks[0][1],
            ["fixture_color"],
            play_context_id=play_ids[0],
            play_scope=g.play_scoped_node_ids(play_ids[0]),
        )

        definitions = result["fixture_color"]
        assert [prov.defining_node_id for prov in definitions] == [tasks[0][0]]
        assert definitions[0].value == "blue"
        assert definitions[0].source == ProvenanceSource.RUNTIME

    def test_first_definition_has_no_preceding(self) -> None:
        """The earliest assignment in a play has no preceding definition."""
        g, play_ids, tasks = _make_multi_play_graph([[{"fixture_color": "blue"}]])
        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            tasks[0][0],
            ["fixture_color"],
            play_context_id=play_ids[0],
            play_scope=g.play_scoped_node_ids(play_ids[0]),
        )
        assert result == {}

    def test_later_definition_is_not_preceding(self) -> None:
        """A later assignment does not count as a preceding definition."""
        g, play_ids, tasks = _make_multi_play_graph([[{"fixture_color": "blue"}, {"fixture_color": "green"}]])
        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            tasks[0][0],
            ["fixture_color"],
            play_context_id=play_ids[0],
            play_scope=g.play_scoped_node_ids(play_ids[0]),
        )
        assert result == {}

    def test_other_play_definitions_are_excluded(self) -> None:
        """A definition in another play is not visible to this play."""
        g, play_ids, tasks = _make_multi_play_graph([[{"shared_name": 1}], [{"shared_name": 2}]])
        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            tasks[1][0],
            ["shared_name"],
            play_context_id=play_ids[1],
            play_scope=g.play_scoped_node_ids(play_ids[1]),
        )
        assert result == {}

    def test_register_redefinition(self) -> None:
        """A repeated ``register`` is reported as a preceding definition."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        first = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            register="result",
        )
        second = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            register="result",
        )
        for node in (play, first, second):
            g.add_node(node)
        g.add_edge(play.node_id, first.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play.node_id, second.node_id, EdgeType.CONTAINS, position=1)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            second.node_id,
            ["result"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )
        assert [prov.defining_node_id for prov in result["result"]] == [first.node_id]

    def test_unnotified_handler_is_not_preceding(self) -> None:
        """A handler no task notifies cannot define a variable first."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        first = ContentNode(
            identity=NodeIdentity(path="play/handlers[0]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=20,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "first"},
        )
        second = ContentNode(
            identity=NodeIdentity(path="play/handlers[1]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=25,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "second"},
        )
        for node in (play, first, second):
            g.add_node(node)
        g.add_edge(play.node_id, first.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play.node_id, second.node_id, EdgeType.CONTAINS, position=1)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            second.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )
        assert result == {}

    def test_notified_handler_is_preceding(self) -> None:
        """A handler notified by an earlier task is a preceding definition."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        notifier = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            notify=["restart service"],
        )
        first = ContentNode(
            identity=NodeIdentity(path="play/handlers[0]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=20,
            name="restart service",
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "first"},
        )
        second = ContentNode(
            identity=NodeIdentity(path="play/handlers[1]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=25,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "second"},
        )
        for node in (play, notifier, first, second):
            g.add_node(node)
        g.add_edge(play.node_id, notifier.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play.node_id, first.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(play.node_id, second.node_id, EdgeType.CONTAINS, position=2)
        g.add_edge(notifier.node_id, first.node_id, EdgeType.NOTIFY)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            second.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )
        assert [prov.defining_node_id for prov in result["shared_name"]] == [first.node_id]

    def test_repeated_include_counts_own_earlier_execution(self) -> None:
        """A task file included twice redefines its own earlier execution."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_b = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        shared = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
            line_start=3,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "value"},
        )
        for node in (play, include_a, include_b, shared):
            g.add_node(node)
        g.add_edge(play.node_id, include_a.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play.node_id, include_b.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(include_a.node_id, shared.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b.node_id, shared.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            shared.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )
        assert [prov.defining_node_id for prov in result["shared_name"]] == [shared.node_id]

    def test_pre_tasks_notified_handler_precedes_tasks(self) -> None:
        """A handler notified in pre_tasks flushes before the tasks section."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        notifier = ContentNode(
            identity=NodeIdentity(path="play/pre_tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=3,
            notify=["restart service"],
        )
        later = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=8,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "task"},
        )
        handler = ContentNode(
            identity=NodeIdentity(path="play/handlers[0]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=20,
            name="restart service",
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "handler"},
        )
        for node in (play, notifier, later, handler):
            g.add_node(node)
        _add_play_child(g, play.node_id, notifier.node_id, 0, "pre_tasks")
        _add_play_child(g, play.node_id, later.node_id, 1, "tasks")
        _add_play_child(g, play.node_id, handler.node_id, 2, "handlers")
        g.add_edge(notifier.node_id, handler.node_id, EdgeType.NOTIFY)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        result = resolver.preceding_runtime_definitions(
            later.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in result["shared_name"]] == [handler.node_id]
        assert (
            resolver.preceding_runtime_definitions(
                handler.node_id,
                ["shared_name"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )

    def test_tasks_notified_role_handler_follows_tasks(self) -> None:
        """A role handler notified from tasks runs after the tasks section."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role = ContentNode(
            identity=NodeIdentity(path="roles/web", node_type=NodeType.ROLE),
            file_path="roles/web",
        )
        handler = ContentNode(
            identity=NodeIdentity(path="roles/web/handlers[0]", node_type=NodeType.HANDLER),
            file_path="roles/web/handlers/main.yml",
            line_start=2,
            name="restart service",
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "handler"},
        )
        notifier = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=6,
            notify=["restart service"],
        )
        later = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=12,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "task"},
        )
        for node in (play, role, handler, notifier, later):
            g.add_node(node)
        g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(role.node_id, handler.node_id, EdgeType.CONTAINS, position=0)
        _add_play_child(g, play.node_id, notifier.node_id, 1, "tasks")
        _add_play_child(g, play.node_id, later.node_id, 2, "tasks")
        g.add_edge(notifier.node_id, handler.node_id, EdgeType.NOTIFY)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        assert (
            resolver.preceding_runtime_definitions(
                later.node_id,
                ["shared_name"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )
        result = resolver.preceding_runtime_definitions(
            handler.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in result["shared_name"]] == [later.node_id]

    def test_explicit_flush_handlers_moves_handler_before_later_tasks(self) -> None:
        """An explicit meta: flush_handlers flushes before later tasks."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        notifier = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=3,
            notify=["restart service"],
        )
        between = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "between"},
        )
        flush = ContentNode(
            identity=NodeIdentity(path="play/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=7,
            module="ansible.builtin.meta",
            module_options={"_raw_params": "flush_handlers"},
        )
        later = ContentNode(
            identity=NodeIdentity(path="play/tasks[3]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=9,
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "later"},
        )
        handler = ContentNode(
            identity=NodeIdentity(path="play/handlers[0]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=20,
            name="restart service",
            module="ansible.builtin.set_fact",
            set_facts={"shared_name": "handler"},
        )
        for node in (play, notifier, between, flush, later, handler):
            g.add_node(node)
        for position, task_id in enumerate((notifier, between, flush, later)):
            _add_play_child(g, play.node_id, task_id.node_id, position, "tasks")
        _add_play_child(g, play.node_id, handler.node_id, 4, "handlers")
        g.add_edge(notifier.node_id, handler.node_id, EdgeType.NOTIFY)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        assert (
            resolver.preceding_runtime_definitions(
                between.node_id,
                ["shared_name"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )
        result = resolver.preceding_runtime_definitions(
            later.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert handler.node_id in [prov.defining_node_id for prov in result["shared_name"]]

    def test_tasks_between_repeated_includes_run_once_in_order(self) -> None:
        """Play tasks between two includes of one file do not precede each other."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        first = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            set_facts={"fixture_color": "blue"},
        )
        second = ContentNode(
            identity=NodeIdentity(path="play/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
            set_facts={"fixture_color": "green"},
        )
        include_b = ContentNode(
            identity=NodeIdentity(path="play/tasks[3]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        shared = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
            set_facts={"shared_name": "value"},
        )
        g.add_node(play)
        g.add_node(shared)
        for position, node in enumerate((include_a, first, second, include_b)):
            g.add_node(node)
            g.add_edge(play.node_id, node.node_id, EdgeType.CONTAINS, position=position)
        g.add_edge(include_a.node_id, shared.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b.node_id, shared.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)

        # ``first`` runs once: neither its own later execution nor ``second``
        # (which runs after it) is an earlier definition.
        assert (
            resolver.preceding_runtime_definitions(
                first.node_id,
                ["fixture_color"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )
        later = resolver.preceding_runtime_definitions(
            second.node_id,
            ["fixture_color"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in later["fixture_color"]] == [first.node_id]

        # The shared file itself still runs twice, so its earlier run counts.
        repeated = resolver.preceding_runtime_definitions(
            shared.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in repeated["shared_name"]] == [shared.node_id]

    def test_producer_order_is_play_scoped(self) -> None:
        """Shared producers are ordered by the selected play, not the whole graph."""
        g = ContentGraph()
        playbook = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        play_0 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        play_1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a_0 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/include_a", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_b_0 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/include_b", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_b_1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/include_b", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_a_1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/include_a", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        producer_a = ContentNode(
            identity=NodeIdentity(path="shared_a.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_a.yml",
            set_facts={"fixture_color": "a"},
        )
        producer_b = ContentNode(
            identity=NodeIdentity(path="shared_b.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_b.yml",
            set_facts={"fixture_color": "b"},
        )
        middle_0 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/middle", node_type=NodeType.TASK),
            file_path="site.yml",
            set_facts={"other_name": 0},
        )
        middle_1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/middle", node_type=NodeType.TASK),
            file_path="site.yml",
            set_facts={"fixture_color": "c"},
        )
        reader = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]/reader", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.debug",
        )

        for node in (playbook, play_0, play_1):
            g.add_node(node)
        g.add_edge(playbook.node_id, play_0.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(playbook.node_id, play_1.node_id, EdgeType.CONTAINS, position=1)
        for position, node in enumerate((include_a_0, middle_0, include_b_0)):
            g.add_node(node)
            g.add_edge(play_0.node_id, node.node_id, EdgeType.CONTAINS, position=position)
        for position, node in enumerate((include_b_1, middle_1, include_a_1, reader)):
            g.add_node(node)
            g.add_edge(play_1.node_id, node.node_id, EdgeType.CONTAINS, position=position)
        g.add_node(producer_a)
        g.add_node(producer_b)
        g.add_edge(include_a_0.node_id, producer_a.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b_0.node_id, producer_b.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b_1.node_id, producer_b.node_id, EdgeType.INCLUDE)
        g.add_edge(include_a_1.node_id, producer_a.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            reader.node_id,
            ["fixture_color"],
            play_context_id=play_1.node_id,
            play_scope=g.play_scoped_node_ids(play_1.node_id),
        )

        # Play 1 runs B, middle, A: A is the last definition, not the
        # graph-wide first occurrence.
        assert [prov.defining_node_id for prov in result["fixture_color"]] == [
            producer_b.node_id,
            middle_1.node_id,
            producer_a.node_id,
        ]

    def test_repeated_include_applies_last_execution_before_reader(self) -> None:
        """A file included again after another file is the last definition."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a_0 = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_b = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_a_1 = ContentNode(
            identity=NodeIdentity(path="play/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        reader = ContentNode(
            identity=NodeIdentity(path="play/tasks[3]", node_type=NodeType.TASK),
            file_path="site.yml",
        )
        producer_a = ContentNode(
            identity=NodeIdentity(path="shared_a.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_a.yml",
            set_facts={"fixture_color": "a"},
        )
        producer_b = ContentNode(
            identity=NodeIdentity(path="shared_b.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_b.yml",
            set_facts={"fixture_color": "b"},
        )
        g.add_node(play)
        for position, node in enumerate((include_a_0, include_b, include_a_1, reader)):
            g.add_node(node)
            g.add_edge(play.node_id, node.node_id, EdgeType.CONTAINS, position=position)
        g.add_node(producer_a)
        g.add_node(producer_b)
        g.add_edge(include_a_0.node_id, producer_a.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b.node_id, producer_b.node_id, EdgeType.INCLUDE)
        g.add_edge(include_a_1.node_id, producer_a.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            reader.node_id,
            ["fixture_color"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )

        # The second include of A runs after B, so A must apply last even
        # though its first occurrence is before B.
        assert [prov.defining_node_id for prov in result["fixture_color"]] == [
            producer_b.node_id,
            producer_a.node_id,
        ]

    def test_role_order_and_repetition_are_play_scoped(self) -> None:
        """Roles listed in opposite orders keep each play's own order."""
        g = ContentGraph()
        playbook = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        play_0 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        play_1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role_1 = ContentNode(
            identity=NodeIdentity(path="roles/role_1", node_type=NodeType.ROLE),
            file_path="roles/role_1",
        )
        role_2 = ContentNode(
            identity=NodeIdentity(path="roles/role_2", node_type=NodeType.ROLE),
            file_path="roles/role_2",
        )
        task_1 = ContentNode(
            identity=NodeIdentity(path="roles/role_1/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/role_1/tasks/main.yml",
            set_facts={"shared_name": "role_1"},
        )
        task_2 = ContentNode(
            identity=NodeIdentity(path="roles/role_2/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/role_2/tasks/main.yml",
            set_facts={"shared_name": "role_2"},
        )
        include_role_2 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/include_role_2", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_role",
        )

        for node in (playbook, play_0, play_1, role_1, role_2, task_1, task_2):
            g.add_node(node)
        g.add_edge(playbook.node_id, play_0.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(playbook.node_id, play_1.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(role_1.node_id, task_1.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(role_2.node_id, task_2.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play_0.node_id, role_1.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play_0.node_id, role_2.node_id, EdgeType.DEPENDENCY, position=1)
        g.add_edge(play_1.node_id, role_2.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play_1.node_id, role_1.node_id, EdgeType.DEPENDENCY, position=1)
        # role_2 is included again in play 0, so it repeats there, not in play 1.
        g.add_node(include_role_2)
        g.add_edge(play_0.node_id, include_role_2.node_id, EdgeType.CONTAINS, position=2)
        g.add_edge(include_role_2.node_id, role_2.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play_1.node_id)

        # Play 1 runs role_2 first: it is not its own earlier definition and
        # role_1 does not precede it.
        assert (
            resolver.preceding_runtime_definitions(
                task_2.node_id,
                ["shared_name"],
                play_context_id=play_1.node_id,
                play_scope=scope,
            )
            == {}
        )
        later = resolver.preceding_runtime_definitions(
            task_1.node_id,
            ["shared_name"],
            play_context_id=play_1.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in later["shared_name"]] == [task_2.node_id]

        # role_2 is listed statically and included again in play 0, so it
        # executes twice there; play 1 runs it once.
        index = resolver._execution_order_index()
        assert index.scoped(g.play_scoped_node_ids(play_0.node_id)).executes_before_itself(task_2.node_id)
        assert not index.scoped(scope).executes_before_itself(task_2.node_id)

    def test_many_redefinitions_keep_execution_order(self) -> None:
        """A long assignment chain is returned in execution order."""
        g, play_ids, tasks = _make_multi_play_graph([[{"fixture_color": index} for index in range(30)]])
        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            tasks[0][-1],
            ["fixture_color"],
            play_context_id=play_ids[0],
            play_scope=g.play_scoped_node_ids(play_ids[0]),
        )
        assert [prov.defining_node_id for prov in result["fixture_color"]] == tasks[0][:-1]

    def test_play_scope_reachability_is_cached(self) -> None:
        """Repeated evaluations reuse one reachability closure per scope."""
        g, play_ids, tasks = _make_multi_play_graph([[{"fixture_color": index} for index in range(20)]])
        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play_ids[0])
        for task_id in tasks[0][1:]:
            resolver.preceding_runtime_definitions(
                task_id,
                ["fixture_color"],
                play_context_id=play_ids[0],
                play_scope=scope,
            )
        index = resolver._execution_order_index()
        assert len(index._reachability) == 1
        # The scope key is memoized for the scope object in use, so repeated
        # lookups during one query do not rebuild the frozenset.
        assert index._scope_key(scope) is index._scope_key(scope)

    def test_occurrence_ordering_past_materialization_cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Compressed ordering matches materialized ordering beyond the cap.

        Args:
            monkeypatch: Pytest fixture used to lower the materialization cap.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        include_a_0 = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_b = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_a_1 = ContentNode(
            identity=NodeIdentity(path="play/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        reader = ContentNode(
            identity=NodeIdentity(path="play/tasks[3]", node_type=NodeType.TASK),
            file_path="site.yml",
        )
        producer_a = ContentNode(
            identity=NodeIdentity(path="shared_a.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_a.yml",
            set_facts={"fixture_color": "a"},
        )
        producer_b = ContentNode(
            identity=NodeIdentity(path="shared_b.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_b.yml",
            set_facts={"fixture_color": "b"},
        )
        g.add_node(play)
        for position, node in enumerate((include_a_0, include_b, include_a_1, reader)):
            g.add_node(node)
            g.add_edge(play.node_id, node.node_id, EdgeType.CONTAINS, position=position)
        g.add_node(producer_a)
        g.add_node(producer_b)
        g.add_edge(include_a_0.node_id, producer_a.node_id, EdgeType.INCLUDE)
        g.add_edge(include_b.node_id, producer_b.node_id, EdgeType.INCLUDE)
        g.add_edge(include_a_1.node_id, producer_a.node_id, EdgeType.INCLUDE)
        scope = g.play_scoped_node_ids(play.node_id)

        def order() -> list[str]:
            resolver = VariableProvenanceResolver(g)
            result = resolver.preceding_runtime_definitions(
                reader.node_id,
                ["fixture_color"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            return [prov.defining_node_id for prov in result["fixture_color"]]

        expected = order()
        # The second include of A runs after B, so A applies last.
        assert expected == [producer_b.node_id, producer_a.node_id]

        monkeypatch.setattr(variable_provenance, "_MAX_OCCURRENCE_VISITS", 1)
        resolver = VariableProvenanceResolver(g)
        scoped = resolver._execution_order_index().scoped(scope)
        assert scoped._occurrences is None
        assert scoped._expansion is not None
        assert order() == expected

    def test_identical_static_role_entries_run_once(self) -> None:
        """Ansible runs identical ``roles:`` entries once, not twice.

        Behavior checked against ansible-core 2.21.2 (the version locked in
        ``uv.lock``; the project supports ``ansible-core>=2.20.7``).
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role = ContentNode(
            identity=NodeIdentity(path="roles/foo", node_type=NodeType.ROLE),
            file_path="roles/foo",
        )
        task = ContentNode(
            identity=NodeIdentity(path="roles/foo/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/foo/tasks/main.yml",
            set_facts={"shared_name": "value"},
        )
        for node in (play, role, task):
            g.add_node(node)
        for position in range(2):
            key = g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=position)
            g.g[play.node_id][role.node_id][key]["role_invocation_options"] = {}
        g.add_edge(role.node_id, task.node_id, EdgeType.CONTAINS, position=0)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        scoped = resolver._execution_order_index().scoped(scope)
        assert not scoped.is_repeated(task.node_id)
        assert not scoped.executes_before_itself(task.node_id)
        assert (
            resolver.preceding_runtime_definitions(
                task.node_id,
                ["shared_name"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )

    def test_parameterized_static_role_entries_still_repeat(self) -> None:
        """Different parameters make the role run twice, so it redefines itself."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role = ContentNode(
            identity=NodeIdentity(path="roles/foo", node_type=NodeType.ROLE),
            file_path="roles/foo",
        )
        task = ContentNode(
            identity=NodeIdentity(path="roles/foo/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/foo/tasks/main.yml",
            set_facts={"shared_name": "value"},
        )
        for node in (play, role, task):
            g.add_node(node)
        for position, options in enumerate(({"value": 1}, {"value": 2})):
            key = g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=position)
            g.g[play.node_id][role.node_id][key]["role_invocation_options"] = options
        g.add_edge(role.node_id, task.node_id, EdgeType.CONTAINS, position=0)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        assert resolver._execution_order_index().scoped(scope).executes_before_itself(task.node_id)
        result = resolver.preceding_runtime_definitions(
            task.node_id,
            ["shared_name"],
            play_context_id=play.node_id,
            play_scope=scope,
        )
        assert [prov.defining_node_id for prov in result["shared_name"]] == [task.node_id]

    def test_deduplicated_role_is_not_expanded_again(self) -> None:
        """A deduplicated ``roles:`` entry does not run in occurrence expansion."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role_a = ContentNode(
            identity=NodeIdentity(path="roles/a", node_type=NodeType.ROLE),
            file_path="roles/a",
        )
        role_b = ContentNode(
            identity=NodeIdentity(path="roles/b", node_type=NodeType.ROLE),
            file_path="roles/b",
        )
        task_a = ContentNode(
            identity=NodeIdentity(path="roles/a/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/a/tasks/main.yml",
            set_facts={"fixture_color": "a"},
        )
        task_b = ContentNode(
            identity=NodeIdentity(path="roles/b/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/b/tasks/main.yml",
            set_facts={"fixture_color": "b"},
        )
        include_c_0 = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        include_c_1 = ContentNode(
            identity=NodeIdentity(path="play/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
        )
        task_c = ContentNode(
            identity=NodeIdentity(path="shared_c.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared_c.yml",
            set_facts={"other_name": "c"},
        )
        reader = ContentNode(
            identity=NodeIdentity(path="play/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
        )
        for node in (play, role_a, role_b, task_a, task_b, include_c_0, include_c_1, task_c, reader):
            g.add_node(node)
        # A, B, A: the second A has identical options and is deduplicated.
        for position, role in enumerate((role_a, role_b, role_a)):
            key = g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=position)
            g.g[play.node_id][role.node_id][key]["role_invocation_options"] = {"value": 1}
        g.add_edge(play.node_id, include_c_0.node_id, EdgeType.CONTAINS, position=3)
        g.add_edge(play.node_id, include_c_1.node_id, EdgeType.CONTAINS, position=4)
        g.add_edge(play.node_id, reader.node_id, EdgeType.CONTAINS, position=5)
        g.add_edge(role_a.node_id, task_a.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(role_b.node_id, task_b.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(include_c_0.node_id, task_c.node_id, EdgeType.INCLUDE)
        g.add_edge(include_c_1.node_id, task_c.node_id, EdgeType.INCLUDE)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            reader.node_id,
            ["fixture_color"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )

        # C repeats, so occurrence expansion is active. A runs once (first), so
        # B is the last definition before the reader.
        assert [prov.defining_node_id for prov in result["fixture_color"]] == [
            task_a.node_id,
            task_b.node_id,
        ]

    def test_role_metadata_allow_duplicates_keeps_both_entries(self) -> None:
        """Role metadata ``allow_duplicates`` makes identical entries run twice.

        Behavior checked against ansible-core 2.21.2 (the version locked in
        ``uv.lock``; the project supports ``ansible-core>=2.20.7``).
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        role_a = ContentNode(
            identity=NodeIdentity(path="roles/a", node_type=NodeType.ROLE),
            file_path="roles/a",
            role_metadata={"allow_duplicates": True},
        )
        role_b = ContentNode(
            identity=NodeIdentity(path="roles/b", node_type=NodeType.ROLE),
            file_path="roles/b",
        )
        task_a = ContentNode(
            identity=NodeIdentity(path="roles/a/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/a/tasks/main.yml",
            set_facts={"fixture_color": "a"},
        )
        task_b = ContentNode(
            identity=NodeIdentity(path="roles/b/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/b/tasks/main.yml",
            set_facts={"fixture_color": "b"},
        )
        reader = ContentNode(
            identity=NodeIdentity(path="play/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
        )
        for node in (play, role_a, role_b, task_a, task_b, reader):
            g.add_node(node)
        for position, role in enumerate((role_a, role_b, role_a)):
            key = g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=position)
            g.g[play.node_id][role.node_id][key]["role_invocation_options"] = {"value": 1}
        g.add_edge(play.node_id, reader.node_id, EdgeType.CONTAINS, position=3)
        g.add_edge(role_a.node_id, task_a.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(role_b.node_id, task_b.node_id, EdgeType.CONTAINS, position=0)

        resolver = VariableProvenanceResolver(g)
        result = resolver.preceding_runtime_definitions(
            reader.node_id,
            ["fixture_color"],
            play_context_id=play.node_id,
            play_scope=g.play_scoped_node_ids(play.node_id),
        )

        # Both A entries run, and the second A is last before the reader.
        assert [prov.defining_node_id for prov in result["fixture_color"]] == [
            task_b.node_id,
            task_a.node_id,
        ]

    def test_shared_dependency_role_runs_once(self) -> None:
        """A role shared by two parents is not its own earlier execution."""
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        web = ContentNode(
            identity=NodeIdentity(path="roles/web", node_type=NodeType.ROLE),
            file_path="roles/web",
        )
        db = ContentNode(
            identity=NodeIdentity(path="roles/db", node_type=NodeType.ROLE),
            file_path="roles/db",
        )
        common = ContentNode(
            identity=NodeIdentity(path="roles/common", node_type=NodeType.ROLE),
            file_path="roles/common",
        )
        web_task = ContentNode(
            identity=NodeIdentity(path="roles/web/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/web/tasks/main.yml",
            set_facts={"web_name": "web"},
        )
        db_task = ContentNode(
            identity=NodeIdentity(path="roles/db/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/db/tasks/main.yml",
            set_facts={"db_name": "db"},
        )
        common_task = ContentNode(
            identity=NodeIdentity(path="roles/common/tasks/main.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="roles/common/tasks/main.yml",
            set_facts={"shared_name": "common"},
        )
        for node in (play, web, db, common, web_task, db_task, common_task):
            g.add_node(node)
        g.add_edge(play.node_id, web.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play.node_id, db.node_id, EdgeType.DEPENDENCY, position=1)
        g.add_edge(web.node_id, common.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(db.node_id, common.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(web.node_id, web_task.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(db.node_id, db_task.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(common.node_id, common_task.node_id, EdgeType.CONTAINS, position=0)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        scoped = resolver._execution_order_index().scoped(scope)

        assert not scoped.is_repeated(common.node_id)
        assert not scoped.executes_before_itself(common_task.node_id)
        assert (
            resolver.preceding_runtime_definitions(
                common_task.node_id,
                ["shared_name"],
                play_context_id=play.node_id,
                play_scope=scope,
            )
            == {}
        )

    def test_dependency_invocation_wins_over_later_play_entry(self) -> None:
        """The invocation Ansible runs is the dependency, not the later play entry.

        With ``roles: [web, common]`` and ``web`` depending on ``common``,
        Ansible runs ``common`` once as ``web``'s dependency. The play-level
        ``common`` entry is the duplicate that does not execute, so the
        execution order must keep ``web -> common``.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="play", node_type=NodeType.PLAY),
            file_path="site.yml",
        )
        web = ContentNode(
            identity=NodeIdentity(path="roles/web", node_type=NodeType.ROLE),
            file_path="roles/web",
        )
        common = ContentNode(
            identity=NodeIdentity(path="roles/common", node_type=NodeType.ROLE),
            file_path="roles/common",
        )
        for node in (play, web, common):
            g.add_node(node)
        g.add_edge(play.node_id, web.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play.node_id, common.node_id, EdgeType.DEPENDENCY, position=1)
        g.add_edge(web.node_id, common.node_id, EdgeType.DEPENDENCY, position=0)

        resolver = VariableProvenanceResolver(g)
        scope = g.play_scoped_node_ids(play.node_id)
        scoped = resolver._execution_order_index().scoped(scope)

        assert common.node_id in scoped._children.get(web.node_id, [])
        assert common.node_id not in scoped._children.get(play.node_id, [])


# ---------------------------------------------------------------------------
# PropertyOrigin
# ---------------------------------------------------------------------------


class TestPropertyOrigin:
    """Tests for ``VariableProvenanceResolver.resolve_property_origins``."""

    def test_become_origin_from_play(self) -> None:
        """Verify become is attributed to the ancestor play."""
        g = _make_graph_with_vars()
        resolver = VariableProvenanceResolver(g)
        origins = resolver.resolve_property_origins("site.yml/plays[0]/tasks[0]")

        assert "become" in origins
        assert origins["become"].defining_node_id == "site.yml/plays[0]"
        assert origins["become"].value == {"become": True, "become_user": "root"}

    def test_environment_origin_from_play(self) -> None:
        """Verify environment is attributed to the ancestor play."""
        g = _make_graph_with_vars()
        resolver = VariableProvenanceResolver(g)
        origins = resolver.resolve_property_origins("site.yml/plays[0]/tasks[0]")

        assert "environment" in origins
        assert origins["environment"].defining_node_id == "site.yml/plays[0]"

    def test_no_origin_when_not_set(self) -> None:
        """Verify become is absent when no ancestor defines it."""
        g = _make_graph_with_role()
        resolver = VariableProvenanceResolver(g)
        origins = resolver.resolve_property_origins("roles/web/tasks/main.yml/tasks[0]")

        assert "become" not in origins


class TestNoLogPlayScopedPaths:
    """Tests for play-scoped ``no_log`` path aggregation in variable_helpers."""

    def test_exponential_diamond_all_paths_protected(self) -> None:
        """Memoized all-path check stays correct on repeated include diamonds."""
        from apme_engine.graph.variable_helpers import no_log_true_in_scope

        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            no_log=True,
        )
        g.add_node(pb)
        g.add_node(play)
        g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)

        shared = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
        )
        g.add_node(shared)
        parent_ids = [play.node_id]
        for depth in range(4):
            next_parents: list[str] = []
            for idx, parent_id in enumerate(parent_ids):
                for branch in range(2):
                    inc = ContentNode(
                        identity=NodeIdentity(
                            path=f"site.yml/plays[0]/depth{depth}_t{idx}_b{branch}",
                            node_type=NodeType.TASK,
                        ),
                        file_path="site.yml",
                        module="ansible.builtin.include_tasks",
                        module_options={"file": "shared.yml"},
                    )
                    g.add_node(inc)
                    g.add_edge(parent_id, inc.node_id, EdgeType.CONTAINS)
                    g.add_edge(inc.node_id, shared.node_id, EdgeType.INCLUDE)
                    next_parents.append(inc.node_id)
            parent_ids = next_parents

        play_scope = g.play_scoped_node_ids(play.node_id)
        assert no_log_true_in_scope(
            g,
            shared.node_id,
            play_context_id=play.node_id,
            play_scope=play_scope,
            require_all_paths=True,
        )

    def test_exponential_diamond_one_unprotected_path(self) -> None:
        """Any unprotected branch makes all-path protection fail."""
        from apme_engine.graph.variable_helpers import no_log_true_in_scope

        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            no_log=True,
        )
        g.add_node(pb)
        g.add_node(play)
        g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)

        protected = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
        )
        unprotected = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="ansible.builtin.include_tasks",
            module_options={"file": "shared.yml"},
            no_log=False,
        )
        shared = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="shared.yml",
        )
        for node in (protected, unprotected, shared):
            g.add_node(node)
        g.add_edge(play.node_id, protected.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, unprotected.node_id, EdgeType.CONTAINS)
        g.add_edge(protected.node_id, shared.node_id, EdgeType.INCLUDE)
        g.add_edge(unprotected.node_id, shared.node_id, EdgeType.INCLUDE)

        play_scope = g.play_scoped_node_ids(play.node_id)
        assert not no_log_true_in_scope(
            g,
            shared.node_id,
            play_context_id=play.node_id,
            play_scope=play_scope,
            require_all_paths=True,
        )
