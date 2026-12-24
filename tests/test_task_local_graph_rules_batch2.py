"""Unit tests for task-local graph rules batch 2 (L037, L038, L080, L085, L100–L102, M027)."""

from __future__ import annotations

from pathlib import Path

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.model_loader import load_playbook, load_repository, load_role
from apme_engine.engine.models import ObjectList, YAMLDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeIdentity, NodeScope, NodeType
from apme_engine.graph.rule_base import GraphRule
from apme_engine.graph.rules.L037_unresolved_module_graph import UnresolvedModuleGraphRule
from apme_engine.graph.rules.L038_unresolved_role_graph import UnresolvedRoleGraphRule
from apme_engine.graph.rules.L080_internal_var_prefix_graph import InternalVarPrefixGraphRule
from apme_engine.graph.rules.L085_role_path_include_graph import RolePathIncludeGraphRule
from apme_engine.graph.rules.L100_var_naming_keyword_graph import VarNamingKeywordGraphRule
from apme_engine.graph.rules.L101_var_naming_reserved_graph import VarNamingReservedGraphRule
from apme_engine.graph.rules.L102_var_naming_read_only_graph import VarNamingReadOnlyGraphRule
from apme_engine.graph.rules.M027_legacy_kv_merged_with_args_graph import (
    LegacyKvMergedWithArgsGraphRule,
    _inline_kv_from_yaml,
)
from apme_engine.graph.scanner import graph_report_to_violations, scan
from apme_engine.graph.types import RuleScope
from apme_engine.runner import run_scan
from apme_engine.violation_identity import deduplicate_violations
from tests.support.content_graph_helpers import _parse_role_defaults_graph


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    set_facts: YAMLDict | None = None,
    options: YAMLDict | None = None,
    register: str | None = None,
    name: str | None = None,
    yaml_lines: str | None = None,
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        set_facts: Extracted set_fact key mapping.
        options: Task options dict.
        register: Register variable name.
        name: Optional task name.
        yaml_lines: Raw YAML lines for the task.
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
        set_facts=set_facts or {},
        options=options or {},
        register=register,
        yaml_lines=yaml_lines or "",
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


def _build_role_project(root: Path, tasks_yaml: str) -> ContentGraph:
    """Build a ContentGraph from an on-disk role project.

    Uses the repository loader and graph builder so module options have the
    same normalized shape as a production scan.

    Args:
        root: Temporary project root.
        tasks_yaml: Body of ``roles/fixture_role/tasks/main.yml``.

    Returns:
        ContentGraph built through the production parsing pipeline.
    """
    role = root / "roles" / "fixture_role"
    (role / "tasks").mkdir(parents=True)
    (role / "meta").mkdir()
    (root / "playbook.yml").write_text(
        "---\n"
        "- name: Check role fixture\n"
        "  hosts: localhost\n"
        "  gather_facts: false\n"
        "  roles:\n"
        "    - role: fixture_role\n"
    )
    (role / "meta" / "main.yml").write_text("---\ndependencies: []\n")
    (role / "tasks" / "helper.yml").write_text("---\n- name: Helper\n  ansible.builtin.debug:\n    msg: fixture\n")
    (role / "tasks" / "main.yml").write_text("---\n" + tasks_yaml)
    repository = load_repository(str(root), use_ansible_doc=False, load_children=True)
    definitions = {"playbooks": repository.playbooks, "taskfiles": repository.taskfiles, "roles": repository.roles}
    return GraphBuilder({"root": {"definitions": definitions}}, {}).build()


# ---------------------------------------------------------------------------
# L037 — UnresolvedModule
# ---------------------------------------------------------------------------


class TestL037UnresolvedModuleGraphRule:
    """Tests for L037 UnresolvedModuleGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> UnresolvedModuleGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return UnresolvedModuleGraphRule()

    def test_violation_unresolved(self, rule: UnresolvedModuleGraphRule) -> None:
        """Module with no resolution is flagged.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="custom_module")
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["module"] == "custom_module"

    def test_no_violation_resolved(self, rule: UnresolvedModuleGraphRule) -> None:
        """Module with resolved FQCN passes.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.file")
        assert not rule.match(g, tid)

    def test_skip_include_tasks(self, rule: UnresolvedModuleGraphRule) -> None:
        """Include/import actions are excluded from matching.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="include_tasks")
        assert not rule.match(g, tid)

    def test_skip_import_role(self, rule: UnresolvedModuleGraphRule) -> None:
        """Import_role actions are excluded from matching.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="import_role")
        assert not rule.match(g, tid)

    def test_skip_bare_include(self, rule: UnresolvedModuleGraphRule) -> None:
        """Legacy bare ``include`` action is excluded from matching.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="include")
        assert not rule.match(g, tid)

    def test_skip_empty_module(self, rule: UnresolvedModuleGraphRule) -> None:
        """Tasks with no module string do not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="")
        assert not rule.match(g, tid)


# ---------------------------------------------------------------------------
# L038 — UnresolvedRole
# ---------------------------------------------------------------------------


class TestL038UnresolvedRoleGraphRule:
    """Tests for L038 UnresolvedRoleGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> UnresolvedRoleGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return UnresolvedRoleGraphRule()

    def test_violation_no_edge(self, rule: UnresolvedRoleGraphRule) -> None:
        """Include_role with no outgoing role edge is a violation.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"name": "missing_role"}
        g, tid = _make_task(module="ansible.builtin.include_role", module_options=mo)
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["role"] == "missing_role"

    def test_no_violation_with_edge(self, rule: UnresolvedRoleGraphRule) -> None:
        """Include_role with an outgoing INCLUDE edge passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"name": "webserver"}
        g, tid = _make_task(module="ansible.builtin.include_role", module_options=mo)
        role_node = ContentNode(
            identity=NodeIdentity(path="roles/webserver", node_type=NodeType.ROLE),
            file_path="roles/webserver/tasks/main.yml",
            scope=NodeScope.OWNED,
        )
        g.add_node(role_node)
        g.add_edge(tid, role_node.node_id, EdgeType.INCLUDE)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_skip_non_role_module(self, rule: UnresolvedRoleGraphRule) -> None:
        """Non-role modules do not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug")
        assert not rule.match(g, tid)

    def test_play_unresolved_role_reported_at_source_line(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """Unresolved play-level role is reported on its own line; known role stays clean.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        playbook = (
            "---\n"
            "- name: Check role fixture\n"
            "  hosts: apme_fixture_hosts\n"
            "  gather_facts: false\n"
            "  roles:\n"
            "    - role: zz_apme_missing_role\n"
            "    - role: known_fixture_role\n"
        )
        graph = _parse_role_defaults_graph(
            tmp_path,
            {
                "known_fixture_role/meta/main.yml": "dependencies: []\n",
                "known_fixture_role/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n",
            },
            playbook,
        )
        play = next(graph.nodes(NodeType.PLAY))
        expected_ref = {
            "name": "zz_apme_missing_role",
            "line": 6,
            "role_index": 0,
            "yaml": "    - role: zz_apme_missing_role",
        }
        assert play.unresolved_role_refs == [expected_ref]
        assert rule.rule_id == "L038"
        assert rule.scope == RuleScope.ROLE
        assert rule.match(graph, play.node_id)
        result = rule.process(graph, play.node_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["violations"] == [
            {
                "file": "site.yml",
                "line": 6,
                "role": "zz_apme_missing_role",
                "role_index": 0,
                "message": "Role 'zz_apme_missing_role' could not be resolved",
                "original_yaml": "    - role: zz_apme_missing_role",
            }
        ]

        restored = ContentGraph.from_dict(graph.to_dict(slim=True))
        restored_play = restored.get_node(play.node_id)
        assert restored_play is not None
        assert restored_play.unresolved_role_refs == [expected_ref]

    def test_play_external_role_resolves_after_build(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """A role supplied only by external definitions is not reported missing.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        role_dir = tmp_path / "roles" / "demo"
        (role_dir / "tasks").mkdir(parents=True)
        (role_dir / "tasks" / "main.yml").write_text("- ansible.builtin.debug:\n    msg: ok\n")
        role = load_role(str(role_dir), basedir=str(tmp_path), use_ansible_doc=False)
        playbook = load_playbook(path="site.yml", yaml_str="---\n- hosts: all\n  roles:\n    - demo\n")
        graph = GraphBuilder(
            {"definitions": {"playbooks": ObjectList(items=[playbook])}, "mappings": None},
            {"definitions": {"roles": ObjectList(items=[role])}, "mappings": None},
        ).build()
        play = next(graph.nodes(NodeType.PLAY))
        assert play.unresolved_role_refs == []
        assert not rule.match(graph, play.node_id)

    def test_play_entry_noqa_scoped_to_one_role(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """A noqa on one roles entry does not hide its unresolved siblings.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            "---\n- hosts: all\n  roles:\n    - role: zz_one  # noqa: L038\n    - role: zz_two\n",
        )
        violations = graph_report_to_violations(scan(graph, [rule]))
        reported = [v for v in violations if v["rule_id"] == "L038"]
        assert [v["role"] for v in reported] == ["zz_two"]

    def test_play_entry_noqa_after_tasks_section(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """A roles entry after tasks still honors its inline noqa comment.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        playbook = (
            "---\n"
            "- hosts: all\n"
            "  tasks:\n"
            "    - ansible.builtin.debug:\n"
            "        msg: hi\n"
            "  roles:\n"
            "    - role: zz_one  # noqa: L038\n"
            "    - role: zz_two\n"
        )
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            playbook,
        )
        violations = graph_report_to_violations(scan(graph, [rule]))
        reported = [v for v in violations if v["rule_id"] == "L038"]
        assert [v["role"] for v in reported] == ["zz_two"]
        assert [v["line"] for v in reported] == [8]

    def test_play_unindented_roles_keep_per_entry_spans(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """Entries at the roles indent keep their own line and noqa scope.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        playbook = "---\n- hosts: all\n  roles:\n  - role: zz_one\n  - role: zz_two  # noqa: L038\n  - role: zz_three\n"
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            playbook,
        )
        play = next(graph.nodes(NodeType.PLAY))
        assert [(ref["name"], ref["line"]) for ref in play.unresolved_role_refs] == [
            ("zz_one", 4),
            ("zz_two", 5),
            ("zz_three", 6),
        ]
        violations = graph_report_to_violations(scan(graph, [rule]))
        reported = [v for v in violations if v["rule_id"] == "L038"]
        assert [(v["role"], v["line"]) for v in reported] == [("zz_one", 4), ("zz_three", 6)]

    def test_play_leading_marker_roles_keep_per_entry_spans(
        self, rule: UnresolvedRoleGraphRule, tmp_path: Path
    ) -> None:
        """A play starting with ``- roles:`` keeps per-entry lines and noqa.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        playbook = "---\n- roles:\n    - role: zz_one\n    - role: zz_two  # noqa: L038\n  hosts: all\n"
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            playbook,
        )
        play = next(graph.nodes(NodeType.PLAY))
        assert [(ref["name"], ref["line"]) for ref in play.unresolved_role_refs] == [
            ("zz_one", 3),
            ("zz_two", 4),
        ]
        violations = graph_report_to_violations(scan(graph, [rule]))
        reported = [v for v in violations if v["rule_id"] == "L038"]
        assert [(v["role"], v["line"]) for v in reported] == [("zz_one", 3)]

    def test_play_all_entries_suppressed_emits_no_finding(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """A fully suppressed roles block emits no fallback play-level finding.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        playbook = (
            "---\n"
            "- hosts: all\n"
            "  tasks:\n"
            "    - ansible.builtin.debug:\n"
            "        msg: hi\n"
            "  roles:\n"
            "    - role: zz_one  # noqa: L038\n"
        )
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            playbook,
        )
        violations = graph_report_to_violations(scan(graph, [rule]))
        assert [v for v in violations if v["rule_id"] == "L038"] == []

    def test_plays_sharing_a_line_keep_distinct_findings(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """Two plays on one line referencing the same role are not deduplicated.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            "---\n[{hosts: all, roles: [zz_missing]}, {hosts: all, roles: [zz_missing]}]\n",
        )
        violations = [v for v in graph_report_to_violations(scan(graph, [rule])) if v["rule_id"] == "L038"]
        assert len(violations) == 2
        assert len({v["path"] for v in violations}) == 2
        assert len(deduplicate_violations(violations)) == 2

    def test_play_flow_roles_reported_at_roles_line(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """Flow-style roles are attributed to the roles declaration line.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            "---\n- name: Flow roles\n  hosts: all\n  gather_facts: false\n  roles: [zz_one, zz_two]\n",
        )
        play = next(graph.nodes(NodeType.PLAY))
        assert [(ref["name"], ref["line"]) for ref in play.unresolved_role_refs] == [
            ("zz_one", 5),
            ("zz_two", 5),
        ]

    def test_play_unresolved_roles_keep_distinct_ledger_keys(
        self, rule: UnresolvedRoleGraphRule, tmp_path: Path
    ) -> None:
        """Roles sharing a source line still get one ledger record each.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"known/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            "---\n- hosts: all\n  roles: [zz_a, zz_b]\n",
        )
        violations = graph_report_to_violations(scan(graph, [rule]))
        play = next(graph.nodes(NodeType.PLAY))
        graph.register_violations(violations, pass_number=1)
        assert len(play.violation_ledger) == 2
        assert all(key[1] == "L038" for key in play.violation_ledger)

    def test_play_all_roles_resolved_no_match(self, rule: UnresolvedRoleGraphRule, tmp_path: Path) -> None:
        """A play whose roles all resolve has no unresolved refs and does not match.

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _parse_role_defaults_graph(
            tmp_path,
            {"demo/tasks/main.yml": "- ansible.builtin.debug:\n    msg: ok\n"},
            "- hosts: all\n  roles:\n    - demo\n",
        )
        play = next(graph.nodes(NodeType.PLAY))
        assert play.unresolved_role_refs == []
        assert not rule.match(graph, play.node_id)


# ---------------------------------------------------------------------------
# L080 — InternalVarPrefix
# ---------------------------------------------------------------------------


class TestL080InternalVarPrefixGraphRule:
    """Tests for L080 InternalVarPrefixGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> InternalVarPrefixGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return InternalVarPrefixGraphRule()

    def test_violation_in_role(self, rule: InternalVarPrefixGraphRule) -> None:
        """Set_fact in role without __ prefix violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"my_var": "hello", "cacheable": False}
        g, tid = _make_task(
            module="ansible.builtin.set_fact",
            module_options=mo,
            file_path="project/roles/myrole/tasks/main.yml",
        )
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_prefixed(self, rule: InternalVarPrefixGraphRule) -> None:
        """Set_fact with __ prefix passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"__internal_var": "hello"}
        g, tid = _make_task(
            module="ansible.builtin.set_fact",
            module_options=mo,
            file_path="project/roles/myrole/tasks/main.yml",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_relative_role_path(self, rule: InternalVarPrefixGraphRule) -> None:
        """Set_fact under relative ``roles/`` path also matches.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"my_var": "hello"}
        g, tid = _make_task(
            module="ansible.builtin.set_fact",
            module_options=mo,
            file_path="roles/myrole/tasks/main.yml",
        )
        assert rule.match(g, tid)

    def test_skip_outside_role(self, rule: InternalVarPrefixGraphRule) -> None:
        """Set_fact outside /roles/ does not match.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"my_var": "hello"}
        g, tid = _make_task(
            module="ansible.builtin.set_fact",
            module_options=mo,
            file_path="playbooks/site.yml",
        )
        assert not rule.match(g, tid)


# ---------------------------------------------------------------------------
# L085 — RolePathInclude
# ---------------------------------------------------------------------------


class TestL085RolePathIncludeGraphRule:
    """Tests for L085 RolePathIncludeGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> RolePathIncludeGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return RolePathIncludeGraphRule()

    def test_violation_no_role_path(self, rule: RolePathIncludeGraphRule) -> None:
        """Include with Jinja path but no role_path violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"file": "{{ task_file }}"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="project/roles/web/tasks/main.yml",
        )
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_freeform_raw(self, rule: RolePathIncludeGraphRule) -> None:
        """Free-form include path stored under ``_raw`` violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw": "{{ task_file }}"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="project/roles/web/tasks/main.yml",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_raw_params(self, rule: RolePathIncludeGraphRule) -> None:
        """Free-form include path stored under ``_raw_params`` violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw_params": "{{ task_file }}"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="project/roles/web/tasks/main.yml",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_with_role_path(self, rule: RolePathIncludeGraphRule) -> None:
        """Include with role_path prefix passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"file": "{{ role_path }}/tasks/setup.yml"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="project/roles/web/tasks/main.yml",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_skip_static_path(self, rule: RolePathIncludeGraphRule) -> None:
        """Static include path (no Jinja) passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"file": "tasks/setup.yml"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="project/roles/web/tasks/main.yml",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_relative_role_path(self, rule: RolePathIncludeGraphRule) -> None:
        """Include under relative ``roles/`` path also matches.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"file": "{{ task_file }}"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="roles/web/tasks/main.yml",
        )
        assert rule.match(g, tid)

    def test_skip_outside_role(self, rule: RolePathIncludeGraphRule) -> None:
        """Include outside /roles/ does not match.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"file": "{{ task_file }}"}
        g, tid = _make_task(
            module="ansible.builtin.include_tasks",
            module_options=mo,
            file_path="playbooks/site.yml",
        )
        assert not rule.match(g, tid)

    def test_pipeline_freeform_include_reports_source_line(
        self, rule: RolePathIncludeGraphRule, tmp_path: Path
    ) -> None:
        """A free-form templated include in a role is reported at its task line.

        The graph stores free-form module arguments under ``_raw``. The explicit
        ``role_path`` and static controls on the following lines stay clean.
        Verified against ansible-core 2.21.2 (the project requires >= 2.20.7).

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary project root.
        """
        graph = _build_role_project(
            tmp_path,
            "- name: L085 trigger\n"
            '  ansible.builtin.include_tasks: "{{ platform }}/helper.yml"\n'
            "- name: L085 control\n"
            '  ansible.builtin.include_tasks: "{{ role_path }}/tasks/helper.yml"\n'
            "- name: L085 static control\n"
            "  ansible.builtin.include_tasks: helper.yml\n",
        )
        violations = graph_report_to_violations(scan(graph, [rule]))
        l085 = [v for v in violations if v["rule_id"] == "L085"]
        assert len(l085) == 1
        assert str(l085[0]["file"]).endswith("roles/fixture_role/tasks/main.yml")
        assert l085[0]["line"] == 2


# ---------------------------------------------------------------------------
# L100 — VarNamingKeyword
# ---------------------------------------------------------------------------


class TestL100VarNamingKeywordGraphRule:
    """Tests for L100 VarNamingKeywordGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> VarNamingKeywordGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return VarNamingKeywordGraphRule()

    def test_violation_set_fact_keyword(self, rule: VarNamingKeywordGraphRule) -> None:
        """Set_fact with Python keyword name violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"True": "yes", "cacheable": False}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_register_keyword(self, rule: VarNamingKeywordGraphRule) -> None:
        """Register variable with Ansible keyword name violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug", register="tags")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_normal_names(self, rule: VarNamingKeywordGraphRule) -> None:
        """Normal variable names pass.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"my_fact": "value"}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_include_vars_name(self, rule: VarNamingKeywordGraphRule) -> None:
        """Include_vars with keyword ``name`` param violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"name": "register", "file": "vars.yml"}
        g, tid = _make_task(module="ansible.builtin.include_vars", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True


# ---------------------------------------------------------------------------
# L101 — VarNamingReserved
# ---------------------------------------------------------------------------


class TestL101VarNamingReservedGraphRule:
    """Tests for L101 VarNamingReservedGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> VarNamingReservedGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return VarNamingReservedGraphRule()

    def test_violation_set_fact_reserved(self, rule: VarNamingReservedGraphRule) -> None:
        """Set_fact with reserved name violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"ansible_host": "10.0.0.1"}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_register_reserved(self, rule: VarNamingReservedGraphRule) -> None:
        """Register with reserved name violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug", register="ansible_facts")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_normal(self, rule: VarNamingReservedGraphRule) -> None:
        """Normal names pass.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"app_version": "1.0"}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


# ---------------------------------------------------------------------------
# L102 — VarNamingReadOnly
# ---------------------------------------------------------------------------


class TestL102VarNamingReadOnlyGraphRule:
    """Tests for L102 VarNamingReadOnlyGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> VarNamingReadOnlyGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return VarNamingReadOnlyGraphRule()

    def test_violation_set_fact_read_only(self, rule: VarNamingReadOnlyGraphRule) -> None:
        """Set_fact overwriting read-only var violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"inventory_hostname": "override"}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_violation_register_read_only(self, rule: VarNamingReadOnlyGraphRule) -> None:
        """Register with read-only var name violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.command", register="groups")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_normal(self, rule: VarNamingReadOnlyGraphRule) -> None:
        """Normal names pass.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"my_result": "data"}
        g, tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


# ---------------------------------------------------------------------------
# M027 — LegacyKvMergedWithArgs
# ---------------------------------------------------------------------------


class TestM027LegacyKvMergedWithArgsGraphRule:
    """Tests for M027 LegacyKvMergedWithArgsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> LegacyKvMergedWithArgsGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return LegacyKvMergedWithArgsGraphRule()

    def test_violation_mixed(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Inline k=v plus args: mapping violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw_params": "src=/tmp/a dest=/tmp/b"}
        opts: YAMLDict = {"args": {"mode": "0644"}}
        g, tid = _make_task(module="ansible.builtin.copy", module_options=mo, options=opts)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_args_only(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Only args: mapping without inline k=v passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"src": "/tmp/a", "dest": "/tmp/b"}
        opts: YAMLDict = {"args": {"mode": "0644"}}
        g, tid = _make_task(module="ansible.builtin.copy", module_options=mo, options=opts)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_violation_no_args_key(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Inline k=v without args: key passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw_params": "src=/tmp/a dest=/tmp/b"}
        g, tid = _make_task(module="ansible.builtin.copy", module_options=mo)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_inline_kv_normalized_with_args(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Inline k=v normalized into module options still violates with args:.

        The project loader expands ``copy: content=... dest=...`` into
        ``module_options`` keys, so the authored YAML is what distinguishes an
        inline invocation from a structured mapping.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"content": "fixture", "dest": "/tmp/apme-fixture/sample"}
        opts: YAMLDict = {"args": {"mode": "0644"}}
        yaml_lines = (
            "- name: M027 trigger 1\n"
            "  ansible.builtin.copy: content=fixture dest=/tmp/apme-fixture/sample\n"
            "  args:\n"
            "    mode: '0644'\n"
        )
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=6,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 6)

    def test_no_violation_structured_mapping_with_args(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """A structured module mapping with args: passes.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"content": "fixture", "dest": "/tmp/apme-fixture/sample", "mode": "0644"}
        opts: YAMLDict = {"args": {"mode": "0644"}}
        yaml_lines = (
            "- name: M027 control 2\n"
            "  ansible.builtin.copy:\n"
            "    content: fixture\n"
            "    dest: /tmp/apme-fixture/sample\n"
            "    mode: '0644'\n"
            "  args:\n"
            "    mode: '0644'\n"
        )
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=12,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_violation_command_operand_equals(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """An equals sign in a command operand is not an inline module option.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw": "/usr/bin/printf 'x=y'"}
        opts: YAMLDict = {"args": {"chdir": "/tmp"}}
        yaml_lines = (
            "- name: M027 control 3\n"
            "  ansible.builtin.command: /usr/bin/printf 'x=y'\n"
            "  args:\n"
            "    chdir: /tmp\n"
            "  changed_when: false\n"
        )
        g, tid = _make_task(
            module="ansible.builtin.command",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=17,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_violation_command_operand_equals_without_yaml(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Fallback parsing keeps command operands out of inline options.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw_params": "/usr/bin/printf 'x=y'"}
        opts: YAMLDict = {"args": {"chdir": "/tmp"}}
        g, tid = _make_task(module="ansible.builtin.command", module_options=mo, options=opts)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_command_inline_option_with_args(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """A true inline command option still violates when args: is present.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw": "echo hi creates=/tmp/out"}
        opts: YAMLDict = {"args": {"chdir": "/tmp"}}
        yaml_lines = (
            "- name: command inline option\n"
            "  ansible.builtin.command: echo hi creates=/tmp/out\n"
            "  args:\n"
            "    chdir: /tmp\n"
        )
        g, tid = _make_task(
            module="ansible.builtin.command",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=20,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 20)

    def test_violation_custom_command_module_inline_option(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """A collection module named command is not a free-form action.

        Ansible decides free-form parsing by exact action name, so ``x=y`` on
        ``acme.tools.command`` is an inline module option and mixing it with
        ``args:`` violates.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw_params": "x=y"}
        opts: YAMLDict = {"args": {"chdir": "/tmp"}}
        yaml_lines = "- name: custom command module\n  acme.tools.command: x=y\n  args:\n    chdir: /tmp\n"
        g, tid = _make_task(
            module="acme.tools.command",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=24,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 24)

    def test_violation_local_action_inline_option(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """Inline options embedded in local_action still violate with args:.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"path": "/etc/x", "line": "A=B"}
        opts: YAMLDict = {"args": {"mode": "0644"}}
        yaml_lines = (
            "- name: local action inline option\n"
            "  local_action: lineinfile path=/etc/x line=A=B\n"
            "  args:\n"
            "    mode: '0644'\n"
        )
        g, tid = _make_task(
            module="lineinfile",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=27,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 27)

    def test_no_violation_local_action_command_operand(self, rule: LegacyKvMergedWithArgsGraphRule) -> None:
        """A command operand in local_action is not an inline module option.

        Args:
            rule: Rule instance under test.
        """
        mo: YAMLDict = {"_raw": "/usr/bin/printf 'x=y'"}
        opts: YAMLDict = {"args": {"chdir": "/tmp"}}
        yaml_lines = (
            "- name: local action command operand\n"
            "  local_action: command /usr/bin/printf 'x=y'\n"
            "  args:\n"
            "    chdir: /tmp\n"
            "  changed_when: false\n"
        )
        g, tid = _make_task(
            module="command",
            module_options=mo,
            options=opts,
            yaml_lines=yaml_lines,
            file_path="playbook.yml",
            line_start=32,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False
        node = g.get_node(tid)
        assert node is not None
        # Positive control: the local_action branch ran and classified the
        # embedded command as having no inline options. None would mean the
        # authored key was never matched, which the verdict alone cannot show.
        assert _inline_kv_from_yaml(node) is False

    def test_fixture_playbook_matches_contract(self, rule: LegacyKvMergedWithArgsGraphRule, tmp_path: Path) -> None:
        """Scan the M027 fixture playbook and assert every expected verdict.

        The inline ``copy`` invocation is normalized into module options by the
        project loader, while the command operand keeps its free-form value.
        Expectations mirror the pinned fixture's ``cases.json``:

        * line 6 (``M027 trigger 1``): hit -- inline ``k=v`` mixed with
          ``args:``; missing it after loader normalization was a rule defect,
          now fixed.
        * line 10 (``M027 control 1``): clean -- inline-only invocation with no
          ``args:`` mapping, so argument styles are not mixed.
        * line 12 (``M027 control 2``): clean -- structured module mapping with
          no inline ``k=v``.
        * line 17 (``M027 control 3``): clean -- ``x=y`` stays in the command
          operand (``_raw_params``) and is not an inline module option; this
          was the reported false positive.

        The saved finding at ``playbook.yml:25`` from the original Gateway scan
        is not reproducible: the pinned fixture is 21 lines long and has no
        task at line 25, so it is a stale fixture-contract observation rather
        than a rule defect. Parser behavior is ansible-core versioned; these
        expectations were verified against ansible-core 2.21.2 (``uv.lock``;
        ``pyproject.toml`` supports >= 2.20.7).

        Args:
            rule: Rule instance under test.
            tmp_path: Temporary directory for the fixture playbook.
        """
        playbook = tmp_path / "playbook.yml"
        playbook.write_text(
            "---\n"
            "- name: Check M027 intent\n"
            "  hosts: apme_fixture_hosts\n"
            "  gather_facts: false\n"
            "  tasks:\n"
            "    - name: M027 trigger 1\n"
            "      ansible.builtin.copy: content=fixture dest=/tmp/apme-fixture/sample\n"
            "      args:\n"
            "        mode: '0644'\n"
            "    - name: M027 control 1\n"
            "      ansible.builtin.copy: content=fixture dest=/tmp/apme-fixture/sample mode=0644\n"
            "    - name: M027 control 2\n"
            "      ansible.builtin.copy:\n"
            '        content: "fixture"\n'
            '        dest: "/tmp/apme-fixture/sample"\n'
            '        mode: "0644"\n'
            "    - name: M027 control 3\n"
            "      ansible.builtin.command: /usr/bin/printf 'x=y'\n"
            "      args:\n"
            "        chdir: /tmp\n"
            "      changed_when: false\n"
        )
        context = run_scan(str(playbook), str(tmp_path), include_scandata=True)
        graph = getattr(context.scandata, "content_graph", None)
        assert graph is not None

        verdicts: dict[int, bool] = {}
        for node in graph.nodes(NodeType.TASK):
            result = rule.process(graph, node.node_id)
            assert result is not None
            verdicts[node.line_start] = result.verdict

        assert verdicts == {6: True, 10: False, 12: False, 17: False}


# ---------------------------------------------------------------------------
# Scanner integration
# ---------------------------------------------------------------------------


class TestBatch2ScannerIntegration:
    """Scanner integration tests for batch 2 rules."""

    def test_scan_unresolved_module(self) -> None:
        """Scanner picks up L037 violations."""
        g, _tid = _make_task(module="unknown_module")
        rules: list[GraphRule] = [UnresolvedModuleGraphRule(enabled=True)]
        report = scan(g, rules)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) == 1
        assert violations[0].rule is not None
        assert violations[0].rule.rule_id == "L037"

    def test_scan_var_naming_keyword(self) -> None:
        """Scanner picks up L100 violations."""
        mo: YAMLDict = {"True": "yes"}
        g, _tid = _make_task(module="ansible.builtin.set_fact", module_options=mo)
        rules: list[GraphRule] = [VarNamingKeywordGraphRule()]
        report = scan(g, rules)
        violations = [rr for nr in report.node_results for rr in nr.rule_results if rr.verdict]
        assert len(violations) >= 1
        assert any(v.rule is not None and v.rule.rule_id == "L100" for v in violations)
