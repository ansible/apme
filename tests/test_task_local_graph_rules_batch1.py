"""Unit tests for task-local graph rules (L026, L036, L044, L048, L074, L081–L084, L092)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeIdentity, NodeScope, NodeType
from apme_engine.graph.rule_base import GraphRule
from apme_engine.graph.rules.L026_non_fqcn_use_graph import NonFQCNUseGraphRule
from apme_engine.graph.rules.L036_unnecessary_include_vars_graph import UnnecessaryIncludeVarsGraphRule
from apme_engine.graph.rules.L044_avoid_implicit_graph import AvoidImplicitGraphRule
from apme_engine.graph.rules.L048_no_same_owner_graph import NoSameOwnerGraphRule
from apme_engine.graph.rules.L074_no_dashes_in_role_name_graph import NoDashesInRoleNameGraphRule
from apme_engine.graph.rules.L081_numbered_names_graph import NumberedNamesGraphRule
from apme_engine.graph.rules.L082_template_j2_ext_graph import TemplateJ2ExtGraphRule
from apme_engine.graph.rules.L084_subtask_prefix_graph import SubtaskPrefixGraphRule
from apme_engine.graph.rules.L092_loop_var_in_name_graph import LoopVarInNameGraphRule
from apme_engine.graph.scanner import rescan_dirty, scan


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    name: str | None = None,
    file_path: str = "site.yml",
    line_start: int = 10,
    tags: list[str] | None = None,
    when_expr: str | None = None,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook→play→task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        name: Optional task name.
        file_path: Source file path for the task.
        line_start: Starting line number.
        tags: Task tags list.
        when_expr: When condition string.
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
        tags=tags or [],
        when_expr=when_expr,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


def _make_role_graph(
    *,
    name: str | None = "myrole",
    role_fqcn: str = "",
    file_path: str = "roles/myrole/tasks/main.yml",
    path: str = "site.yml/plays[0]/roles[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook→play→role graph.

    Args:
        name: Role display name.
        role_fqcn: Role FQCN string.
        file_path: File path stored on the role node.
        path: YAML path identity for the role node.

    Returns:
        Tuple of ``(graph, role_node_id)``.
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
    role = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.ROLE),
        file_path=file_path,
        line_start=1,
        name=name,
        role_fqcn=role_fqcn,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(role)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, role.node_id, EdgeType.CONTAINS)
    return g, role.node_id


def _make_included_taskfile_graph(
    *,
    task_name: str | None,
    taskfile_path: str = "tasks/configure.yml",
    edge_type: EdgeType = EdgeType.IMPORT,
    include: bool = True,
) -> tuple[ContentGraph, str]:
    """Build a playbook→play→include task→taskfile→task graph.

    Args:
        task_name: Name of the task inside the task file.
        taskfile_path: Source path of the included task file.
        edge_type: Include edge type (``IMPORT`` or ``INCLUDE``).
        include: Whether to wire the task-file include edge.

    Returns:
        Tuple of ``(graph, task_node_id)``.
    """
    g = ContentGraph()
    pb = ContentNode(
        identity=NodeIdentity(path="playbook.yml", node_type=NodeType.PLAYBOOK),
        file_path="playbook.yml",
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path="playbook.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="playbook.yml",
        scope=NodeScope.OWNED,
    )
    include_task = ContentNode(
        identity=NodeIdentity(path="playbook.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="playbook.yml",
        line_start=5,
        name="Import configure tasks",
        module="ansible.builtin.import_tasks",
        module_options={"file": taskfile_path},
        scope=NodeScope.OWNED,
    )
    taskfile = ContentNode(
        identity=NodeIdentity(path=taskfile_path, node_type=NodeType.TASKFILE),
        file_path=taskfile_path,
        name=taskfile_path.rsplit("/", 1)[-1],
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path=f"{taskfile_path}/tasks[0]", node_type=NodeType.TASK),
        file_path=taskfile_path,
        line_start=2,
        name=task_name,
        module="ansible.builtin.debug",
        module_options={"msg": "fixture"},
        scope=NodeScope.OWNED,
    )
    for node in (pb, play, include_task, taskfile, task):
        g.add_node(node)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, include_task.node_id, EdgeType.CONTAINS)
    if include:
        g.add_edge(include_task.node_id, taskfile.node_id, edge_type)
    g.add_edge(taskfile.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


class TestL026NonFQCNUseGraphRule:
    """Tests for ``NonFQCNUseGraphRule`` (L026)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NonFQCNUseGraphRule:
        """Provide a fresh L026 rule instance.

        Returns:
            A new ``NonFQCNUseGraphRule``.
        """
        return NonFQCNUseGraphRule()

    def test_match_short_module_resolves_to_collection(self, rule: NonFQCNUseGraphRule) -> None:
        """Short module name (no dot) matches.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="copy")
        assert rule.match(g, tid)

    def test_no_match_builtin_resolved(self, rule: NonFQCNUseGraphRule) -> None:
        """Declared FQCN (builtin) does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug")
        assert not rule.match(g, tid)

    def test_no_match_already_fqcn(self, rule: NonFQCNUseGraphRule) -> None:
        """Declared FQCN form does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.copy")
        assert not rule.match(g, tid)

    def test_violation_detail(self, rule: NonFQCNUseGraphRule) -> None:
        """Violation includes module in detail.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="copy")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        d: YAMLDict = result.detail
        assert d["module"] == "copy"


class TestL036UnnecessaryIncludeVarsGraphRule:
    """Tests for ``UnnecessaryIncludeVarsGraphRule`` (L036)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> UnnecessaryIncludeVarsGraphRule:
        """Provide a fresh L036 rule instance.

        Returns:
            A new ``UnnecessaryIncludeVarsGraphRule``.
        """
        return UnnecessaryIncludeVarsGraphRule()

    def test_match_include_vars(self, rule: UnnecessaryIncludeVarsGraphRule) -> None:
        """Resolved include_vars matches.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.include_vars")
        assert rule.match(g, tid)

    def test_no_match_debug(self, rule: UnnecessaryIncludeVarsGraphRule) -> None:
        """Non-include_vars module does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug")
        assert not rule.match(g, tid)

    def test_violation_no_tags_no_when(self, rule: UnnecessaryIncludeVarsGraphRule) -> None:
        """include_vars without tags or when is a violation.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.include_vars")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_with_tags(self, rule: UnnecessaryIncludeVarsGraphRule) -> None:
        """Tags provide a condition — no violation.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.include_vars", tags=["setup"])
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_violation_with_when(self, rule: UnnecessaryIncludeVarsGraphRule) -> None:
        """When expression provides a condition — no violation.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.include_vars", when_expr="condition")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL044AvoidImplicitGraphRule:
    """Tests for ``AvoidImplicitGraphRule`` (L044)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> AvoidImplicitGraphRule:
        """Provide a fresh L044 rule instance.

        Returns:
            A new ``AvoidImplicitGraphRule``.
        """
        return AvoidImplicitGraphRule()

    def test_violation_file_without_state(self, rule: AvoidImplicitGraphRule) -> None:
        """File module without state violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.file", module_options={})
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        d: YAMLDict = result.detail
        assert d["module"] == "ansible.builtin.file"
        assert "state" in str(d.get("message", "")).lower()

    def test_no_violation_file_with_state(self, rule: AvoidImplicitGraphRule) -> None:
        """Explicit state clears the violation.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.file",
            module_options={"state": "present"},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_match_debug_not_in_set(self, rule: AvoidImplicitGraphRule) -> None:
        """Modules not requiring explicit state do not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.debug")
        assert not rule.match(g, tid)

    def test_no_match_copy_without_state(self, rule: AvoidImplicitGraphRule) -> None:
        """Copy module has no state parameter and must not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options={"src": "a", "dest": "b"},
        )
        assert not rule.match(g, tid)

    def test_no_match_template_without_state(self, rule: AvoidImplicitGraphRule) -> None:
        """Template module has no state parameter and must not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            module_options={"src": "a.j2", "dest": "b"},
        )
        assert not rule.match(g, tid)


class TestL048NoSameOwnerGraphRule:
    """Tests for ``NoSameOwnerGraphRule`` (L048)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NoSameOwnerGraphRule:
        """Provide a fresh L048 rule instance.

        Returns:
            A new ``NoSameOwnerGraphRule``.
        """
        return NoSameOwnerGraphRule()

    def test_match_copy_remote_src(self, rule: NoSameOwnerGraphRule) -> None:
        """Copy with truthy remote_src matches.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options={"remote_src": True},
        )
        assert rule.match(g, tid)

    def test_no_match_copy_without_remote_src(self, rule: NoSameOwnerGraphRule) -> None:
        """Copy without remote_src does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(module="ansible.builtin.copy", module_options={})
        assert not rule.match(g, tid)

    def test_violation_no_owner(self, rule: NoSameOwnerGraphRule) -> None:
        """remote_src without owner violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options={"remote_src": True},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_with_owner(self, rule: NoSameOwnerGraphRule) -> None:
        """Owner set avoids violation.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.copy",
            module_options={"remote_src": True, "owner": "root"},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL074NoDashesInRoleNameGraphRule:
    """Tests for ``NoDashesInRoleNameGraphRule`` (L074)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NoDashesInRoleNameGraphRule:
        """Provide a fresh L074 rule instance.

        Returns:
            A new ``NoDashesInRoleNameGraphRule``.
        """
        return NoDashesInRoleNameGraphRule()

    def test_match_role_node(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """ROLE nodes match.

        Args:
            rule: Rule instance under test.
        """
        g, rid = _make_role_graph(name="my-role")
        assert rule.match(g, rid)

    def test_no_match_task(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """TASK nodes do not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task()
        assert not rule.match(g, tid)

    def test_no_violation_role_name_without_dash(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """Role name without hyphen passes.

        Args:
            rule: Rule instance under test.
        """
        g, rid = _make_role_graph(name="myrole", role_fqcn="")
        result = rule.process(g, rid)
        assert result is not None
        assert result.verdict is False

    def test_violation_role_fqcn_with_dash(self, rule: NoDashesInRoleNameGraphRule) -> None:
        """Dashes in role FQCN violate with role_name detail.

        Args:
            rule: Rule instance under test.
        """
        g, rid = _make_role_graph(name="", role_fqcn="ns.my-role")
        result = rule.process(g, rid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        d: YAMLDict = result.detail
        assert d["role_name"] == "ns.my-role"


class TestL081NumberedNamesGraphRule:
    """Tests for ``NumberedNamesGraphRule`` (L081)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NumberedNamesGraphRule:
        """Provide a fresh L081 rule instance.

        Returns:
            A new ``NumberedNamesGraphRule``.
        """
        return NumberedNamesGraphRule()

    def test_violation_numbered_basename(self, rule: NumberedNamesGraphRule) -> None:
        """Basename like 01_setup.yml violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(file_path="playbooks/01_setup.yml")
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_plain_name(self, rule: NumberedNamesGraphRule) -> None:
        """Non-numbered basename passes.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(file_path="setup.yml")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL082TemplateJ2ExtGraphRule:
    """Tests for ``TemplateJ2ExtGraphRule`` (L082)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> TemplateJ2ExtGraphRule:
        """Provide a fresh L082 rule instance.

        Returns:
            A new ``TemplateJ2ExtGraphRule``.
        """
        return TemplateJ2ExtGraphRule()

    def test_violation_src_without_j2(self, rule: TemplateJ2ExtGraphRule) -> None:
        """Literal src without .j2 extension violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            module_options={"src": "config.cfg"},
        )
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_src_j2(self, rule: TemplateJ2ExtGraphRule) -> None:
        """Src ending in .j2 passes.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            module_options={"src": "config.j2"},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_violation_src_jinja_expression(self, rule: TemplateJ2ExtGraphRule) -> None:
        """Templated src is skipped.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            module="ansible.builtin.template",
            module_options={"src": "{{ var }}"},
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL084SubtaskPrefixGraphRule:
    """Tests for ``SubtaskPrefixGraphRule`` (L084)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> SubtaskPrefixGraphRule:
        """Provide a fresh L084 rule instance.

        Returns:
            A new ``SubtaskPrefixGraphRule``.
        """
        return SubtaskPrefixGraphRule()

    def _role_subtask_path(self) -> str:
        """Return a file path under roles/ that satisfies L084 path rules.

        Returns:
            Relative path containing ``/roles/``.
        """
        return "project/roles/web/tasks/install.yml"

    def test_violation_unprefixed_name(self, rule: SubtaskPrefixGraphRule) -> None:
        """Named task in non-main role file without pipe violates.

        Args:
            rule: Rule instance under test.
        """
        fp = self._role_subtask_path()
        g, tid = _make_task(name="Install nginx", file_path=fp)
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_prefixed_name(self, rule: SubtaskPrefixGraphRule) -> None:
        """Prefix with pipe avoids violation.

        Args:
            rule: Rule instance under test.
        """
        fp = self._role_subtask_path()
        g, tid = _make_task(name="install | Install nginx", file_path=fp)
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_message_uses_filename(self, rule: SubtaskPrefixGraphRule) -> None:
        """Violation message suggests the actual filename stem as prefix.

        Args:
            rule: Rule instance under test.
        """
        fp = self._role_subtask_path()
        g, tid = _make_task(name="Install nginx", file_path=fp)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "install | Description" in str(result.detail.get("message", ""))

    def test_no_match_main_yml(self, rule: SubtaskPrefixGraphRule) -> None:
        """main.yml under roles is excluded.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            name="Install nginx",
            file_path="project/roles/web/tasks/main.yml",
        )
        assert not rule.match(g, tid)

    def test_no_match_play_task(self, rule: SubtaskPrefixGraphRule) -> None:
        """A task directly under a play is not part of an included task file.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(name="Install nginx", file_path="site.yml")
        assert not rule.match(g, tid)

    def test_match_imported_taskfile_outside_roles(self, rule: SubtaskPrefixGraphRule) -> None:
        """A task in a standalone imported task file matches.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(task_name="Display without prefix")
        assert rule.match(g, tid)

    def test_match_included_taskfile_outside_roles(self, rule: SubtaskPrefixGraphRule) -> None:
        """A task in a standalone dynamically included task file matches.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(
            task_name="Display without prefix",
            edge_type=EdgeType.INCLUDE,
        )
        assert rule.match(g, tid)

    def test_no_match_taskfile_without_include_edge(self, rule: SubtaskPrefixGraphRule) -> None:
        """A task file that is not included anywhere does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(task_name="Display without prefix", include=False)
        assert not rule.match(g, tid)

    def test_no_match_included_main_taskfile(self, rule: SubtaskPrefixGraphRule) -> None:
        """An included main.yml task file is an entry point and does not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(task_name="Display without prefix", taskfile_path="tasks/main.yml")
        assert not rule.match(g, tid)

    def test_violation_unprefixed_name_in_included_taskfile(self, rule: SubtaskPrefixGraphRule) -> None:
        """Unprefixed task name in an included standalone task file violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(task_name="Display without prefix")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.file == ("tasks/configure.yml", 2)
        assert result.detail is not None
        assert result.detail["file"] == "configure.yml"
        assert "configure | Description" in str(result.detail["message"])

    def test_no_violation_prefixed_name_in_included_taskfile(self, rule: SubtaskPrefixGraphRule) -> None:
        """Filename-prefixed task name in an included task file does not violate.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_included_taskfile_graph(task_name="configure | Display with prefix")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_wrong_prefix(self, rule: SubtaskPrefixGraphRule) -> None:
        """Legacy 'sub | ...' name where prefix doesn't match filename violates.

        Args:
            rule: Rule instance under test.
        """
        fp = self._role_subtask_path()
        g, tid = _make_task(name="sub | Install nginx", file_path=fp)
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_match_main_yaml(self, rule: SubtaskPrefixGraphRule) -> None:
        """main.yaml (not just main.yml) under roles is excluded.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(
            name="Install nginx",
            file_path="project/roles/web/tasks/main.yaml",
        )
        assert not rule.match(g, tid)

    def test_case_insensitive_prefix(self, rule: SubtaskPrefixGraphRule) -> None:
        """Prefix comparison is case-insensitive.

        Args:
            rule: Rule instance under test.
        """
        fp = self._role_subtask_path()
        g, tid = _make_task(name="Install | Install nginx", file_path=fp)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_included_taskfile_fixture_hit_and_control(self, tmp_path: Path) -> None:
        """Real include wiring reports the unprefixed task and not the control.

        Mirrors the L084 fixture: a playbook imports ``tasks/configure.yml``,
        where the first task has no prefix and the second uses
        ``configure |``.

        Args:
            tmp_path: Pytest temporary directory.
        """
        from apme_engine.engine.scan_state import SingleScan
        from apme_engine.runner import run_scan

        (tmp_path / "tasks").mkdir()
        (tmp_path / "playbook.yml").write_text(
            "---\n"
            "- name: Check included task prefixes\n"
            "  hosts: localhost\n"
            "  gather_facts: false\n"
            "  tasks:\n"
            "    - name: Import configure tasks\n"
            "      ansible.builtin.import_tasks: tasks/configure.yml\n",
            encoding="utf-8",
        )
        (tmp_path / "tasks" / "configure.yml").write_text(
            "---\n"
            "- name: Display without prefix\n"
            "  ansible.builtin.debug:\n"
            "    msg: fixture\n"
            '- name: "configure | Display with prefix"\n'
            "  ansible.builtin.debug:\n"
            "    msg: fixture\n",
            encoding="utf-8",
        )
        context = run_scan(str(tmp_path / "playbook.yml"), str(tmp_path), include_scandata=True)
        assert context.scandata is not None
        scandata = cast(SingleScan, context.scandata)
        graph = GraphBuilder(
            cast(dict[str, object], scandata.root_definitions),
            cast(dict[str, object], scandata.ext_definitions),
        ).build()
        report = scan(graph, [SubtaskPrefixGraphRule()], owned_only=False)
        findings = [
            (rr.rule.rule_id, rr.file)
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.verdict and rr.rule is not None
        ]
        assert findings == [("L084", ("tasks/configure.yml", 2))]


class TestL092LoopVarInNameGraphRule:
    """Tests for ``LoopVarInNameGraphRule`` (L092)."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> LoopVarInNameGraphRule:
        """Provide a fresh L092 rule instance.

        Returns:
            A new ``LoopVarInNameGraphRule``.
        """
        return LoopVarInNameGraphRule()

    def test_violation_item_in_name(self, rule: LoopVarInNameGraphRule) -> None:
        """{{ item }} pattern in name violates.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(name="Install {{ item }}")
        assert rule.match(g, tid)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True

    def test_no_violation_plain_name(self, rule: LoopVarInNameGraphRule) -> None:
        """Name without loop var passes.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(name="Install packages")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_no_match_unnamed_task(self, rule: LoopVarInNameGraphRule) -> None:
        """Tasks without a name do not match.

        Args:
            rule: Rule instance under test.
        """
        g, tid = _make_task(name=None)
        assert not rule.match(g, tid)


class TestTaskLocalGraphScanIntegration:
    """Integration tests for ``scan`` with selected graph rules."""

    def test_scan_non_fqcn_violation(self) -> None:
        """L026 fires for short module name (not FQCN).

        Returns:
            None; asserts scan report contains an L026 violation.
        """
        g, _ = _make_task(module="copy")
        rules: list[GraphRule] = [NonFQCNUseGraphRule()]
        report = scan(g, rules)
        assert report.node_results
        found = False
        for nr in report.node_results:
            for rr in nr.rule_results:
                meta = rr.rule
                if meta is not None and meta.rule_id == "L026" and rr.verdict:
                    found = True
                    break
        assert found

    def test_scan_avoid_implicit_violation(self) -> None:
        """L044 fires for file module without state.

        Returns:
            None; asserts scan report contains an L044 violation.
        """
        g, _ = _make_task(module="ansible.builtin.file", module_options={})
        rules: list[GraphRule] = [AvoidImplicitGraphRule()]
        report = scan(g, rules)
        assert report.node_results
        found = False
        for nr in report.node_results:
            for rr in nr.rule_results:
                meta = rr.rule
                if meta is not None and meta.rule_id == "L044" and rr.verdict:
                    found = True
                    break
        assert found


class TestNoqaSuppression:
    """Tests for inline ``# noqa:`` comment suppression in the scanner."""

    def test_noqa_suppresses_specific_rule(self) -> None:
        """A ``# noqa: L026`` comment suppresses that rule for the node."""
        g, tid = _make_task(module="copy")
        node = g.get_node(tid)
        assert node is not None

        rules: list[GraphRule] = [NonFQCNUseGraphRule()]

        node.yaml_lines = "- name: Copy file\n  copy:\n    src: a\n    dest: /tmp/b\n"
        baseline = scan(g, rules)
        baseline_l026 = [
            rr
            for nr in baseline.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert baseline_l026, "Baseline scan should produce an L026 violation without noqa"

        node.yaml_lines = "- name: Copy file\n  copy:  # noqa: L026\n    src: a\n    dest: /tmp/b\n"
        report = scan(g, rules)
        suppressed_l026 = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert not suppressed_l026, "L026 should be suppressed by # noqa: L026"

    def test_noqa_does_not_suppress_other_rules(self) -> None:
        """A ``# noqa: L044`` comment does not suppress L026."""
        g, tid = _make_task(module="file")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = "- name: Copy file\n  file:  # noqa: L044\n    src: a\n    dest: /tmp/b\n"

        rules: list[GraphRule] = [NonFQCNUseGraphRule()]
        report = scan(g, rules)
        found = False
        for nr in report.node_results:
            for rr in nr.rule_results:
                meta = rr.rule
                if meta is not None and meta.rule_id == "L026" and rr.verdict:
                    found = True
                    break
        assert found

    def test_noqa_multiple_rules(self) -> None:
        """A ``# noqa: L026, L044`` comment suppresses both rules."""
        g, tid = _make_task(module="file")
        node = g.get_node(tid)
        assert node is not None

        rules: list[GraphRule] = [NonFQCNUseGraphRule(), AvoidImplicitGraphRule()]

        node.yaml_lines = "- name: Copy file\n  file:\n    src: a\n    dest: /tmp/b\n"
        baseline = scan(g, rules)
        baseline_hits = [
            rr
            for nr in baseline.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id in ("L026", "L044") and rr.verdict
        ]
        assert baseline_hits, "Baseline scan should produce L026 and/or L044 violations without noqa"

        node.yaml_lines = "- name: Copy file  # noqa: L026, L044\n  file:\n    src: a\n    dest: /tmp/b\n"
        report = scan(g, rules)
        suppressed_hits = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id in ("L026", "L044") and rr.verdict
        ]
        assert not suppressed_hits, "Both L026 and L044 should be suppressed by # noqa: L026, L044"

    def test_enforced_rule_bypasses_noqa_in_scan(self) -> None:
        """Enforced graph rules keep findings despite ``# noqa: L026``."""
        g, tid = _make_task(module="copy")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = "- name: Copy file  # noqa: L026\n  copy:\n    src: a\n    dest: /tmp/b\n"

        report = scan(g, [NonFQCNUseGraphRule()], enforced_rule_ids=["L026"])
        hits = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert hits

    def test_non_enforced_rule_still_honors_noqa_in_scan(self) -> None:
        """Explicitly non-enforced graph rules still suppress noqa'd findings."""
        g, tid = _make_task(module="copy")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = "- name: Copy file  # noqa: L026\n  copy:\n    src: a\n    dest: /tmp/b\n"

        report = scan(g, [NonFQCNUseGraphRule()], enforced_rule_ids=["L044"])
        hits = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert not hits

    def test_enforced_rule_bypasses_noqa_in_rescan_dirty(self) -> None:
        """Incremental rescan preserves enforced findings suppressed by noqa."""
        g, tid = _make_task(module="copy")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = "- name: Copy file  # noqa: L026\n  copy:\n    src: a\n    dest: /tmp/b\n"

        report = rescan_dirty(g, [NonFQCNUseGraphRule()], frozenset({tid}), enforced_rule_ids=["L026"])
        hits = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert hits

    def test_non_enforced_rule_still_honors_noqa_in_rescan_dirty(self) -> None:
        """Incremental rescan suppresses non-enforced noqa'd findings."""
        g, tid = _make_task(module="copy")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = "- name: Copy file  # noqa: L026\n  copy:\n    src: a\n    dest: /tmp/b\n"

        report = rescan_dirty(g, [NonFQCNUseGraphRule()], frozenset({tid}))
        hits = [
            rr
            for nr in report.node_results
            for rr in nr.rule_results
            if rr.rule and rr.rule.rule_id == "L026" and rr.verdict
        ]
        assert not hits

    def test_parse_noqa_empty(self) -> None:
        """No noqa comment yields empty set."""
        from apme_engine.graph.scanner import parse_noqa

        assert parse_noqa("- name: Install\n  ansible.builtin.yum:\n") == frozenset()

    def test_parse_noqa_single(self) -> None:
        """Single rule noqa is parsed correctly."""
        from apme_engine.graph.scanner import parse_noqa

        assert parse_noqa("- name: Run cmd  # noqa: R108\n") == frozenset({"R108"})

    def test_parse_noqa_multi(self) -> None:
        """Multiple rules in one noqa comment are all captured."""
        from apme_engine.graph.scanner import parse_noqa

        result = parse_noqa("  become: true  # noqa: R108, R103\n")
        assert result == frozenset({"R108", "R103"})

    def test_parse_noqa_ignores_trailing_justification(self) -> None:
        """Trailing words after a rule ID are not part of the ID.

        Regression for reporter content like ``# noqa: L068 lola`` and the
        documented ``# noqa: R114 - why trusted`` justification form.
        """
        from apme_engine.graph.scanner import parse_noqa

        assert parse_noqa("- name: X  # noqa: L068 lola\n") == frozenset({"L068"})
        assert parse_noqa("- name: X  #noqa: L068 lola\n") == frozenset({"L068"})
        assert parse_noqa("- name: X  # noqa: R114 - why trusted\n") == frozenset({"R114"})
        assert parse_noqa("- name: X  # noqa: L068, R108 intentional\n") == frozenset({"L068", "R108"})

    def test_filter_noqa_violations_drops_opa_l068(self) -> None:
        """Engine-side filter drops OPA L068 when the task has ``# noqa: L068``."""
        from apme_engine.graph.scanner import filter_noqa_violations
        from apme_engine.graph.types import ViolationDict

        g, tid = _make_task(module="ansible.builtin.lineinfile")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = (
            "- name: Disable SSH root login  # noqa: L068\n"
            "  ansible.builtin.lineinfile:\n"
            "    path: /etc/ssh/sshd_config\n"
            "    regexp: ^#?PermitRootLogin\n"
            "    line: PermitRootLogin no\n"
        )

        violations: list[ViolationDict] = [
            {
                "rule_id": "L068",
                "severity": "info",
                "message": "Avoid lineinfile; prefer template, ini_file, or blockinfile",
                "file": "site.yml",
                "line": 10,
                "path": tid,
            },
            {
                "rule_id": "L026",
                "severity": "medium",
                "message": "Use FQCN",
                "file": "site.yml",
                "line": 10,
                "path": tid,
            },
        ]

        kept = filter_noqa_violations(violations, g)
        assert [v["rule_id"] for v in kept] == ["L026"]

    def test_filter_noqa_violations_keeps_enforced_opa_l068(self) -> None:
        """Resolved ``_enforced`` bypasses inline suppression for graph findings."""
        from apme_engine.graph.scanner import filter_noqa_violations
        from apme_engine.graph.types import ViolationDict

        g, tid = _make_task(module="ansible.builtin.lineinfile")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = (
            "- name: Disable SSH root login  # noqa: L068\n"
            "  ansible.builtin.lineinfile:\n"
            "    path: /etc/ssh/sshd_config\n"
            "    regexp: ^#?PermitRootLogin\n"
            "    line: PermitRootLogin no\n"
        )

        enforced: list[ViolationDict] = [
            {
                "rule_id": "L068",
                "severity": "info",
                "message": "Avoid lineinfile",
                "file": "site.yml",
                "line": 10,
                "path": tid,
                "_enforced": True,
            },
        ]
        non_enforced: list[ViolationDict] = [
            {
                "rule_id": "L068",
                "severity": "info",
                "message": "Avoid lineinfile",
                "file": "site.yml",
                "line": 10,
                "path": tid,
                "_enforced": False,
            },
        ]

        assert filter_noqa_violations(enforced, g) == enforced
        assert filter_noqa_violations(non_enforced, g) == []

    def test_filter_noqa_violations_noop_without_graph(self) -> None:
        """Without a ContentGraph, all violations are retained."""
        from apme_engine.graph.scanner import filter_noqa_violations
        from apme_engine.graph.types import ViolationDict

        violations: list[ViolationDict] = [
            {
                "rule_id": "L068",
                "severity": "info",
                "message": "Avoid lineinfile",
                "file": "site.yml",
                "line": 1,
                "path": "missing",
            },
        ]
        assert filter_noqa_violations(violations, None) == violations

    def test_filter_noqa_violations_keeps_when_no_comment(self) -> None:
        """Violations are kept when the node YAML has no matching noqa."""
        from apme_engine.graph.scanner import filter_noqa_violations
        from apme_engine.graph.types import ViolationDict

        g, tid = _make_task(module="ansible.builtin.lineinfile")
        node = g.get_node(tid)
        assert node is not None
        node.yaml_lines = (
            "- name: Disable SSH root login\n"
            "  ansible.builtin.lineinfile:\n"
            "    path: /etc/ssh/sshd_config\n"
            "    line: PermitRootLogin no\n"
        )
        violations: list[ViolationDict] = [
            {
                "rule_id": "L068",
                "severity": "info",
                "message": "Avoid lineinfile",
                "file": "site.yml",
                "line": 10,
                "path": tid,
            },
        ]
        assert filter_noqa_violations(violations, g) == violations
