"""Unit tests for graph-native rules L033, M030, L049, and M010 (inherited properties).

These rules consume ``ContentGraph`` and walk ``CONTAINS`` ancestry for effective
``when``, ``loop_control``, and variable scope.
"""

from __future__ import annotations

import pytest

from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rules.L033_unconditional_override_graph import (
    UnconditionalOverrideGraphRule,
)
from apme_engine.graph.rules.L049_loop_var_prefix_graph import LoopVarPrefixGraphRule
from apme_engine.graph.rules.M010_python2_interpreter_graph import (
    Python2InterpreterGraphRule,
)
from apme_engine.graph.rules.M030_broken_conditional_expressions_graph import (
    HAS_JINJA,
    BrokenConditionalExpressionsGraphRule,
)


class TestL033GraphRule:
    """Tests for ``UnconditionalOverrideGraphRule`` (L033).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> UnconditionalOverrideGraphRule:
        """Provide a fresh L033 rule instance.

        Returns:
            A new ``UnconditionalOverrideGraphRule``.
        """
        return UnconditionalOverrideGraphRule()

    def test_no_match_no_set_facts(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Plain task with no ``set_facts`` or ``register`` does not match.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is False

    def test_match_task_with_set_facts(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Task defining facts matches the rule.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"my_var": "v"},
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is True

    def test_match_task_with_register(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Task with ``register`` matches the rule.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            register="result",
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is True

    def test_no_violation_with_when(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Local ``when`` suppresses unconditional-override findings.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"x": 1},
            when_expr="x is defined",
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_no_violation_with_inherited_when(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Ancestor ``when`` is effective; detail records inherited source.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        blk = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]", node_type=NodeType.BLOCK),
            file_path="p.yml",
            line_start=5,
            scope=NodeScope.OWNED,
            when_expr="some_condition | bool",
        )
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=12,
            scope=NodeScope.OWNED,
            set_facts={"a": 1},
        )
        g.add_node(play)
        g.add_node(blk)
        g.add_node(t)
        g.add_edge(play.node_id, blk.node_id, EdgeType.CONTAINS)
        g.add_edge(blk.node_id, t.node_id, EdgeType.CONTAINS)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False
        assert r.detail is not None
        assert r.detail.get("inherited_when_from") == blk.node_id

    def test_first_definer_is_clean_and_later_definer_violates(self, rule: UnconditionalOverrideGraphRule) -> None:
        """The first definition is not a redefinition; the later one is.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        t1 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        t2 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=20,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        g.add_node(play)
        g.add_node(t1)
        g.add_node(t2)
        g.add_edge(play.node_id, t1.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, t2.node_id, EdgeType.CONTAINS)

        first = rule.process(g, t1.node_id)
        assert first is not None
        assert rule.rule_id == "L033"
        assert first.verdict is False
        assert first.file == ("p.yml", 10)

        second = rule.process(g, t2.node_id)
        assert second is not None
        assert second.verdict is True
        assert second.file == ("p.yml", 20)
        assert second.detail is not None
        vars_detail = second.detail.get("variables")
        assert isinstance(vars_detail, list)
        names: set[str] = set()
        for entry in vars_detail:
            assert isinstance(entry, dict)
            n = entry.get("name")
            assert isinstance(n, str)
            names.add(n)
        assert "shared" in names

    def test_source_order_decides_first_definer_not_node_id(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Source position, not node-id or insertion order, identifies the first definition.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        # Lexicographically "tasks[10]" sorts before "tasks[2]", and ``late``
        # is inserted first, but ``early`` appears first in the source.
        early = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[2]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        late = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[10]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=30,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        g.add_node(play)
        g.add_node(late)
        g.add_node(early)
        g.add_edge(play.node_id, early.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, late.node_id, EdgeType.CONTAINS)

        early_result = rule.process(g, early.node_id)
        assert early_result is not None
        assert early_result.verdict is False, "first source definition is not a redefinition"

        late_result = rule.process(g, late.node_id)
        assert late_result is not None
        assert late_result.verdict is True, "later source definition overrides the earlier one"

    def test_guarded_later_definition_is_clean(self, rule: UnconditionalOverrideGraphRule) -> None:
        """A later definition gated by ``when`` is not an unconditional override.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        first = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        guarded = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=20,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
            when_expr="flag | default(false) | bool",
        )
        g.add_node(play)
        g.add_node(first)
        g.add_node(guarded)
        g.add_edge(play.node_id, first.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, guarded.node_id, EdgeType.CONTAINS)

        first_result = rule.process(g, first.node_id)
        assert first_result is not None
        assert first_result.verdict is False

        guarded_result = rule.process(g, guarded.node_id)
        assert guarded_result is not None
        assert guarded_result.verdict is False

    def test_fixture_shape_only_reports_repeated_definition(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Mirror the L033 fixture: initial clean, repeated hit, guarded clean.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="playbook.yml",
            line_start=2,
            scope=NodeScope.OWNED,
        )
        initial = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="playbook.yml",
            line_start=6,
            scope=NodeScope.OWNED,
            set_facts={"fixture_color": "blue"},
        )
        repeated = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="playbook.yml",
            line_start=9,
            scope=NodeScope.OWNED,
            set_facts={"fixture_color": "green"},
        )
        guarded = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[2]", node_type=NodeType.TASK),
            file_path="playbook.yml",
            line_start=12,
            scope=NodeScope.OWNED,
            set_facts={"fixture_color": "amber"},
            when_expr="fixture_force | default(false) | bool",
        )
        g.add_node(play)
        for task in (initial, repeated, guarded):
            g.add_node(task)
            g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)

        initial_result = rule.process(g, initial.node_id)
        assert initial_result is not None
        assert initial_result.verdict is False

        repeated_result = rule.process(g, repeated.node_id)
        assert repeated_result is not None
        assert repeated_result.verdict is True
        assert repeated_result.file == ("playbook.yml", 9)

        guarded_result = rule.process(g, guarded.node_id)
        assert guarded_result is not None
        assert guarded_result.verdict is False

    def test_play_level_var_is_prior_definition(self, rule: UnconditionalOverrideGraphRule) -> None:
        """A task redefining a play-level ``vars:`` entry is a later definition.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
            variables={"shared": "base"},
        )
        task = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": "override"},
        )
        g.add_node(play)
        g.add_node(task)
        g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)

        result = rule.process(g, task.node_id)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("p.yml", 10)

    def test_unlocated_later_definition_is_reported(self, rule: UnconditionalOverrideGraphRule) -> None:
        """A later definition without a known line is not exempted as the first.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        located = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        unlocated = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=0,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        g.add_node(located)
        g.add_node(unlocated)

        located_result = rule.process(g, located.node_id)
        assert located_result is not None
        assert located_result.verdict is False

        unlocated_result = rule.process(g, unlocated.node_id)
        assert unlocated_result is not None
        assert unlocated_result.verdict is True, "unlocated later definition must not be exempted as first"

    def test_execution_order_beats_lexical_file_order(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Imported task files are ordered by execution flow, not by file path.

        ``z_earlier.yml`` is included first and ``a_later.yml`` second, so the
        lexical path order is the reverse of execution order.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="playbook.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        include_first = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="playbook.yml",
            line_start=5,
            scope=NodeScope.OWNED,
        )
        include_second = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="playbook.yml",
            line_start=7,
            scope=NodeScope.OWNED,
        )
        first_file = ContentNode(
            identity=NodeIdentity(path="z_earlier.yml", node_type=NodeType.TASKFILE),
            file_path="z_earlier.yml",
            scope=NodeScope.OWNED,
        )
        second_file = ContentNode(
            identity=NodeIdentity(path="a_later.yml", node_type=NodeType.TASKFILE),
            file_path="a_later.yml",
            scope=NodeScope.OWNED,
        )
        first_task = ContentNode(
            identity=NodeIdentity(path="z_earlier.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="z_earlier.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        second_task = ContentNode(
            identity=NodeIdentity(path="a_later.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="a_later.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        for n in (play, include_first, include_second, first_file, second_file, first_task, second_task):
            g.add_node(n)
        g.add_edge(play.node_id, include_first.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play.node_id, include_second.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(include_first.node_id, first_file.node_id, EdgeType.INCLUDE)
        g.add_edge(include_second.node_id, second_file.node_id, EdgeType.INCLUDE)
        g.add_edge(first_file.node_id, first_task.node_id, EdgeType.CONTAINS)
        g.add_edge(second_file.node_id, second_task.node_id, EdgeType.CONTAINS)

        first_result = rule.process(g, first_task.node_id)
        assert first_result is not None
        assert first_result.verdict is False, "z_earlier.yml runs first even though it sorts last by path"

        second_result = rule.process(g, second_task.node_id)
        assert second_result is not None
        assert second_result.verdict is True, "a_later.yml runs second even though it sorts first by path"

    def test_shared_role_does_not_invert_definition_order(self, rule: UnconditionalOverrideGraphRule) -> None:
        """A role shared by two plays must not make a later definition look earlier.

        The role node is shared, so execution edges link both plays through it
        and form a cycle.  A first-visit walk over positional children visits
        each shared node once, keeping play 1's task before play 2's task.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        playbook = ContentNode(
            identity=NodeIdentity(path="p.yml", node_type=NodeType.PLAYBOOK),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        play1 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=2,
            scope=NodeScope.OWNED,
        )
        play2 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=20,
            scope=NodeScope.OWNED,
        )
        role = ContentNode(
            identity=NodeIdentity(path="roles/r/tasks/main.yml", node_type=NodeType.ROLE),
            file_path="roles/r/tasks/main.yml",
            scope=NodeScope.OWNED,
        )
        task_a = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        task_b = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[1]/pre_tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=25,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        for n in (playbook, play1, play2, role, task_a, task_b):
            g.add_node(n)
        g.add_edge(playbook.node_id, play1.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(playbook.node_id, play2.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(play1.node_id, role.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play1.node_id, task_a.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(play2.node_id, task_b.node_id, EdgeType.CONTAINS, position=0)
        g.add_edge(play2.node_id, role.node_id, EdgeType.DEPENDENCY, position=1)

        a_result = rule.process(g, task_a.node_id)
        assert a_result is not None
        assert a_result.verdict is False, "no definer runs before the first definition"

        b_result = rule.process(g, task_b.node_id)
        assert b_result is not None
        assert b_result.verdict is True, "the later definition overrides the earlier one"

    def test_role_handler_runs_after_play_tasks(self, rule: UnconditionalOverrideGraphRule) -> None:
        """A role handler is not an earlier definition than a later play task.

        Handlers run after the play's task sections, so the handler is the
        unconditional override, not the task that runs before it.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        role = ContentNode(
            identity=NodeIdentity(path="roles/r/tasks/main.yml", node_type=NodeType.ROLE),
            file_path="roles/r/tasks/main.yml",
            scope=NodeScope.OWNED,
        )
        handler = ContentNode(
            identity=NodeIdentity(path="roles/r/handlers/main.yml/handlers[0]", node_type=NodeType.HANDLER),
            file_path="roles/r/handlers/main.yml",
            line_start=5,
            scope=NodeScope.OWNED,
            set_facts={"shared": "handler"},
        )
        task_t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": "task"},
        )
        for n in (play, role, handler, task_t):
            g.add_node(n)
        g.add_edge(play.node_id, role.node_id, EdgeType.DEPENDENCY, position=0)
        g.add_edge(play.node_id, task_t.node_id, EdgeType.CONTAINS, position=1)
        g.add_edge(role.node_id, handler.node_id, EdgeType.CONTAINS, position=0)

        task_result = rule.process(g, task_t.node_id)
        assert task_result is not None
        assert task_result.verdict is False, "the handler runs after the task, so the task is the first definition"

        handler_result = rule.process(g, handler.node_id)
        assert handler_result is not None
        assert handler_result.verdict is True, "the handler overrides the task when it runs at the end of the play"

    def test_reset_scan_state_rebuilds_index_after_graph_change(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Per-scan indexes are rebuilt after ``reset_scan_state`` on a changed graph.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t1 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"shared": 1},
        )
        g.add_node(t1)
        first = rule.process(g, t1.node_id)
        assert first is not None
        assert first.verdict is False

        t2 = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=20,
            scope=NodeScope.OWNED,
            set_facts={"shared": 2},
        )
        g.add_node(t2)
        g.add_edge(t1.node_id, t2.node_id, EdgeType.CONTAINS)
        rule.reset_scan_state()

        second = rule.process(g, t2.node_id)
        assert second is not None
        assert second.verdict is True

    def test_no_violation_single_definer(self, rule: UnconditionalOverrideGraphRule) -> None:
        """Only one definer for a name does not produce a violation.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            set_facts={"only_me": 1},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False


@pytest.mark.skipif(not HAS_JINJA, reason="M030 requires Jinja2")
class TestM030GraphRule:
    """Tests for ``BrokenConditionalExpressionsGraphRule`` (M030).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> BrokenConditionalExpressionsGraphRule:
        """Provide a fresh M030 rule instance.

        Returns:
            A new ``BrokenConditionalExpressionsGraphRule``.
        """
        return BrokenConditionalExpressionsGraphRule()

    def test_match_task(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """Tasks match when Jinja2 is available.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is True

    def test_no_match_play(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """Play nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        assert rule.match(g, play.node_id) is False

    def test_no_violation_valid_when(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """Syntactically valid Jinja in ``when`` does not violate.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            when_expr="x is defined",
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_no_violation_valid_when_list(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """List of valid ``when`` strings does not violate.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            when_expr=["x is defined", "y is defined"],
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_violation_broken_when(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """Unclosed Jinja in ``when`` is reported in ``broken_conditions``.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            when_expr='broken {{ invalid"',
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        broken = r.detail.get("broken_conditions")
        assert isinstance(broken, list)
        conditions = [str(e.get("condition", "")) for e in broken if isinstance(e, dict)]
        assert any("invalid" in c for c in conditions)

    def test_violation_broken_when_in_list(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """A broken entry inside a list ``when`` is reported with ``broken_conditions``.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            when_expr=["x is defined", 'broken {{ oops"'],
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        broken = r.detail.get("broken_conditions") if r.detail else None
        assert isinstance(broken, list)
        conditions = [str(e.get("condition", "")) for e in broken if isinstance(e, dict)]
        assert any("oops" in c for c in conditions)

    def test_no_when_no_violation(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """No ``when`` on task or ancestors yields a clean result.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_ancestor_broken_when(self, rule: BrokenConditionalExpressionsGraphRule) -> None:
        """Broken ``when`` on a block is attributed via ``defined_at``.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        blk = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]", node_type=NodeType.BLOCK),
            file_path="p.yml",
            line_start=5,
            scope=NodeScope.OWNED,
            when_expr="broken {{ unclosed",
        )
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=12,
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        g.add_node(blk)
        g.add_node(t)
        g.add_edge(play.node_id, blk.node_id, EdgeType.CONTAINS)
        g.add_edge(blk.node_id, t.node_id, EdgeType.CONTAINS)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        broken = r.detail.get("broken_conditions") if r.detail else None
        assert isinstance(broken, list) and broken
        first = broken[0]
        assert isinstance(first, dict)
        assert first.get("defined_at") == blk.node_id


class TestL049GraphRule:
    """Tests for ``LoopVarPrefixGraphRule`` (L049).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> LoopVarPrefixGraphRule:
        """Provide a fresh L049 rule instance.

        Returns:
            A new ``LoopVarPrefixGraphRule``.
        """
        return LoopVarPrefixGraphRule()

    def test_no_match_no_loop(self, rule: LoopVarPrefixGraphRule) -> None:
        """Tasks without a ``loop`` do not match.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is False

    def test_match_task_with_loop(self, rule: LoopVarPrefixGraphRule) -> None:
        """Task with ``loop`` matches.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is True

    def test_no_violation_default_loop_var(self, rule: LoopVarPrefixGraphRule) -> None:
        """Implicit default ``item`` loop variable passes.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False
        assert not r.detail

    def test_no_violation_explicit_default_loop_var(self, rule: LoopVarPrefixGraphRule) -> None:
        """Explicit ``loop_var: item`` passes like the implicit default.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
            loop_control={"loop_var": "item"},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False
        assert not r.detail

    def test_no_violation_prefixed_loop_var(self, rule: LoopVarPrefixGraphRule) -> None:
        """``loop_var`` with ``item_`` prefix passes.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
            loop_control={"loop_var": "item_foo"},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_violation_unprefixed_loop_var(self, rule: LoopVarPrefixGraphRule) -> None:
        """Custom loop var without ``item_`` prefix violates.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
            loop_control={"loop_var": "my_var"},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert r.detail.get("loop_var") == "my_var"
        assert r.file == ("p.yml", 10)

    def test_violation_empty_loop_var(self, rule: LoopVarPrefixGraphRule) -> None:
        """Explicit empty ``loop_var`` is not treated as the implicit default.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
            loop_control={"loop_var": ""},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert r.detail.get("loop_var") == ""

    def test_inherited_loop_control(self, rule: LoopVarPrefixGraphRule) -> None:
        """Effective ``loop_control`` from a block sets ``inherited_loop_control_from``.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        blk = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]", node_type=NodeType.BLOCK),
            file_path="p.yml",
            line_start=5,
            scope=NodeScope.OWNED,
            loop_control={"loop_var": "my_var"},
        )
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/block[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=12,
            scope=NodeScope.OWNED,
            loop=["a", "b"],
        )
        g.add_node(play)
        g.add_node(blk)
        g.add_node(t)
        g.add_edge(play.node_id, blk.node_id, EdgeType.CONTAINS)
        g.add_edge(blk.node_id, t.node_id, EdgeType.CONTAINS)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert r.detail.get("inherited_loop_control_from") == blk.node_id
        assert r.detail.get("loop_var") == "my_var"


class TestM010GraphRule:
    """Tests for ``Python2InterpreterGraphRule`` (M010).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> Python2InterpreterGraphRule:
        """Provide a fresh M010 rule instance.

        Returns:
            A new ``Python2InterpreterGraphRule``.
        """
        return Python2InterpreterGraphRule()

    def test_match_task(self, rule: Python2InterpreterGraphRule) -> None:
        """Task nodes match M010.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        assert rule.match(g, t.node_id) is True

    def test_match_play(self, rule: Python2InterpreterGraphRule) -> None:
        """Play nodes match so play-level vars are reported at the play.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        assert rule.match(g, play.node_id) is True

    def test_violation_local_python2(self, rule: Python2InterpreterGraphRule) -> None:
        """Task-level ``ansible_python_interpreter`` pointing at Python 2 violates.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            variables={"ansible_python_interpreter": "/usr/bin/python2.7"},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert "python2" in str(r.detail.get("interpreter", "")).lower()

    def test_no_violation_python3(self, rule: Python2InterpreterGraphRule) -> None:
        """Python 3 interpreter path does not violate.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
            variables={"ansible_python_interpreter": "/usr/bin/python3"},
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False

    def test_violation_play_level_python2(self, rule: Python2InterpreterGraphRule) -> None:
        """Play-level Python 2 interpreter is reported on the play, not child tasks.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="p.yml",
            line_start=1,
            scope=NodeScope.OWNED,
            variables={"ansible_python_interpreter": "/usr/bin/python2"},
        )
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        g.add_node(t)
        g.add_edge(play.node_id, t.node_id, EdgeType.CONTAINS)

        play_result = rule.process(g, play.node_id)
        assert play_result is not None
        assert play_result.verdict is True
        assert play_result.detail is not None
        assert "python2" in str(play_result.detail.get("interpreter", "")).lower()

        task_result = rule.process(g, t.node_id)
        assert task_result is not None
        assert task_result.verdict is False, "Inherited vars should not fire on child tasks"

    def test_no_violation_no_interpreter(self, rule: Python2InterpreterGraphRule) -> None:
        """No interpreter configured means no violation.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        t = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            scope=NodeScope.OWNED,
        )
        g.add_node(t)
        r = rule.process(g, t.node_id)
        assert r is not None
        assert r.verdict is False
