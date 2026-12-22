"""Unit tests for graph-native rules L047, L045, M022, and M026 (inherited properties).

These rules use ``ContentGraph``, ``CONTAINS`` edges, and scope walks for
``no_log``, ``environment``, callback detection, and identifier validation.
"""

from __future__ import annotations

import textwrap
from dataclasses import replace
from pathlib import Path

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.model_loader import load_repository
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rule_base import GraphRule
from apme_engine.graph.rules.L045_inline_env_var_graph import InlineEnvVarGraphRule
from apme_engine.graph.rules.L047_no_log_password_graph import NoLogPasswordGraphRule
from apme_engine.graph.rules.M022_tree___oneline_callback_plugins_graph import (
    TreeOnelineCallbackPluginsGraphRule,
)
from apme_engine.graph.rules.M026_invalid_inventory_variable_names_graph import (
    InvalidInventoryVariableNamesGraphRule,
)
from apme_engine.graph.scanner import graph_report_to_violations, scan
from apme_engine.graph.yaml_sanitize import _patch_top_level_scalars
from apme_engine.remediation.graph_engine import GraphRemediationEngine, splice_modifications
from apme_engine.remediation.transforms import build_default_registry
from apme_engine.remediation.transforms.L018_become import fix_become
from apme_engine.remediation.transforms.L047_no_log import fix_no_log


def _add_playbook_play_task_chain(
    play: ContentNode,
    task: ContentNode,
) -> ContentGraph:
    """Attach a playbook root and wire CONTAINS edges: playbook to play to task.

    Args:
        play: Play node (must already carry a unique ``NodeIdentity.path``).
        task: Task node under that play.

    Returns:
        Graph containing playbook, play, and task with hierarchy edges.
    """
    pb_path = play.identity.path.rsplit("/", 1)[0] if "/" in play.identity.path else "site.yml"
    pb = ContentNode(
        identity=NodeIdentity(path=pb_path, node_type=NodeType.PLAYBOOK),
        file_path=play.file_path or pb_path,
        scope=NodeScope.OWNED,
    )
    g = ContentGraph()
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g


class TestL047GraphRule:
    """Tests for ``NoLogPasswordGraphRule`` (L047).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NoLogPasswordGraphRule:
        """Provide a fresh L047 rule instance.

        Returns:
            A new ``NoLogPasswordGraphRule``.
        """
        return NoLogPasswordGraphRule()

    def test_match_task_with_password_param(self, rule: NoLogPasswordGraphRule) -> None:
        """Task exposing a password-like module key matches.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"password": "secret_val"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        assert rule.match(g, task.node_id) is True

    def test_no_match_task_without_password(self, rule: NoLogPasswordGraphRule) -> None:
        """Task without password-like keys does not match.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"user": "alice"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        assert rule.match(g, task.node_id) is False

    def test_no_match_play_node(self, rule: NoLogPasswordGraphRule) -> None:
        """Play nodes are not evaluated for password-like module keys.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            module_options={"password": "x"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(play)
        assert rule.match(g, play.node_id) is False

    def test_violation_no_no_log(self, rule: NoLogPasswordGraphRule) -> None:
        """Password-like parameter without ``no_log`` anywhere yields a violation.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"password": "secret_val"},
            no_log=None,
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert "message" in r.detail

    def test_no_violation_local_no_log(self, rule: NoLogPasswordGraphRule) -> None:
        """``no_log: true`` on the task clears the finding.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"password": "secret_val"},
            no_log=True,
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is False

    def test_no_violation_inherited_no_log(self, rule: NoLogPasswordGraphRule) -> None:
        """``no_log: true`` on an ancestor play satisfies the rule for the task.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            no_log=True,
            scope=NodeScope.OWNED,
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"password": "secret_val"},
            no_log=None,
            scope=NodeScope.OWNED,
        )
        g = _add_playbook_play_task_chain(play, task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is False

    def test_handler_with_password_param(self, rule: NoLogPasswordGraphRule) -> None:
        """Handlers with password-like options match like tasks.

        Args:
            rule: Rule instance under test.
        """
        handler = ContentNode(
            identity=NodeIdentity(path="handlers/main.yml/handlers[0]", node_type=NodeType.HANDLER),
            file_path="handlers/main.yml",
            line_start=2,
            module_options={"password": "x"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(handler)
        assert rule.match(g, handler.node_id) is True

    def test_scan_integration(self, rule: NoLogPasswordGraphRule) -> None:
        """L047 participates in the graph scanner pipeline.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"api_key": "k"},
            scope=NodeScope.OWNED,
        )
        g = _add_playbook_play_task_chain(play, task)
        report = scan(g, [rule])
        task_results = [nr for nr in report.node_results if nr.node_id == task.node_id]
        assert task_results
        assert any(rr.verdict is True for nr in task_results for rr in nr.rule_results)

    async def test_l047_remediation_clears_task_and_handler_no_log_extracted(self, tmp_path: Path) -> None:
        """L047 transform converges for tasks and handlers and preserves handler no_log.

        Args:
            tmp_path: Temporary project root.
        """
        (tmp_path / "site.yml").write_text(
            textwrap.dedent("""\
            - name: Configure app
              hosts: all
              tasks:
                - name: Create database user
                  community.mysql.mysql_user:
                    name: app
                    password: "{{ db_password }}"
              handlers:
                - name: Create handler user
                  ansible.builtin.user:
                    name: app
                    password: "{{ handler_password }}"
                  no_log: true
                - name: Create unprotected handler user
                  ansible.builtin.user:
                    name: app
                    password: "{{ handler_password }}"
            """)
        )
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        handlers = [node for node in graph.nodes() if node.node_type == NodeType.HANDLER]
        protected_handler = next(node for node in handlers if node.no_log is True)
        unprotected_handler = next(node for node in handlers if node.no_log is not True)
        assert protected_handler.no_log is True

        violations = graph_report_to_violations(scan(graph, rules))
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert {v["rule_id"] for v in violations} == {"L047"}
        assert {v["path"] for v in violations} == {task_node.node_id, unprotected_handler.node_id}

        engine = GraphRemediationEngine(build_default_registry(), graph, rules)
        report = await engine.remediate(initial_violations=violations)
        assert not report.remaining_violations
        assert report.fixed == 2
        assert "no_log: true" in task_node.yaml_lines
        assert "no_log: true" in unprotected_handler.yaml_lines
        assert unprotected_handler.no_log is True
        assert graph_report_to_violations(scan(graph, rules)) == []

    async def test_l047_remediation_preserves_external_anchor_reference(self, tmp_path: Path) -> None:
        """L047 transform adds no_log without expanding merge keys from external anchors.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module_options == {"name": "app", "password": "{{ db_password }}"}
        assert "<<: *db_credentials" in task_node.yaml_lines

        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        engine = GraphRemediationEngine(build_default_registry(), graph, rules)
        report = await engine.remediate(initial_violations=violations)
        assert not report.remaining_violations
        assert report.fixed == 1
        assert "<<: *db_credentials" in task_node.yaml_lines
        assert "no_log: true" in task_node.yaml_lines
        assert task_node.module_options == {"name": "app", "password": "{{ db_password }}"}
        assert graph_report_to_violations(scan(graph, rules)) == []

        patches = splice_modifications(graph, {"site.yml": original})
        assert len(patches) == 1
        assert "<<: *db_credentials" in patches[0].patched
        assert "no_log: true" in patches[0].patched
        assert 'password: "{{ db_password }}"' in patches[0].patched

    async def test_l047_remediation_refuses_flow_style_external_anchor_task(self, tmp_path: Path) -> None:
        """Flow-style task with an external anchor is rejected, not patched invalidly.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - {name: Create database user, community.mysql.mysql_user: *db_credentials}
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}
        original_yaml = task_node.yaml_lines

        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is False
        assert task_node.yaml_lines == original_yaml
        assert task_node.no_log is not True

    async def test_l047_remediation_uses_actual_mapping_indentation(self, tmp_path: Path) -> None:
        """External-anchor task with widened key indentation gets a valid no_log line.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            -   name: Create database user
                community.mysql.mysql_user:
                    <<: *db_credentials
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        engine = GraphRemediationEngine(build_default_registry(), graph, rules)
        report = await engine.remediate(initial_violations=violations)
        assert not report.remaining_violations
        assert report.fixed == 1
        no_log_line = next(line for line in task_node.yaml_lines.splitlines() if "no_log:" in line)
        assert no_log_line == "        no_log: true"
        assert "<<: *db_credentials" in task_node.yaml_lines
        assert graph_report_to_violations(scan(graph, rules)) == []

    async def test_l047_remediation_refuses_anchor_bearing_no_log_replacement(self, tmp_path: Path) -> None:
        """Existing anchored no_log scalar is left intact rather than dropping its anchor.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
              no_log: &logging false
            - name: Later task
              ansible.builtin.debug:
                msg: hi
              when: *logging
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK and node.no_log is False)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}
        original_yaml = task_node.yaml_lines

        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is False
        assert task_node.yaml_lines == original_yaml
        assert "no_log: &logging false" in task_node.yaml_lines
        assert task_node.no_log is False

    async def test_l047_remediation_refuses_multiline_scalar_no_log_replacement(self, tmp_path: Path) -> None:
        """Existing multiline no_log scalar is left intact instead of leaving continuation lines.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
              no_log: >-
                false
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}
        original_yaml = task_node.yaml_lines

        frag_config = dict(FormattedYAML.default_config)
        frag_config["explicit_start"] = False
        fragment_yaml = FormattedYAML(
            typ="rt",
            pure=True,
            version=(1, 1),
            config=frag_config,  # type: ignore[arg-type]
        )
        # Exercise the single-line guard directly: this fragment has an
        # external alias, so returning None here proves the multiline value
        # itself is refused rather than an earlier parse failure.
        assert _patch_top_level_scalars(original_yaml, {"no_log": True}, fragment_yaml) is None
        single_line_fragment = textwrap.dedent("""\
        - name: Create database user
          community.mysql.mysql_user:
            <<: *db_credentials
          no_log: false
        """)
        patched = _patch_top_level_scalars(single_line_fragment, {"no_log": True}, fragment_yaml)
        assert patched is not None
        assert "no_log: true" in patched

        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is False
        assert task_node.yaml_lines == original_yaml
        assert "no_log: >-" in task_node.yaml_lines
        assert task_node.no_log is not True

    async def test_reject_node_preserves_no_log_inherited_via_external_merge_alias(
        self,
        tmp_path: Path,
    ) -> None:
        """Rejecting a remediation preserves no_log resolved through an external merge alias.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            protected_defaults: &protected_defaults
              no_log: true
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              become_user: root
              <<: *protected_defaults
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True
        assert graph_report_to_violations(scan(graph, rules)) == []

        baseline_yaml = task_node.yaml_lines
        baseline_module_options = dict(task_node.module_options)
        baseline_resolved_options = dict(task_node.resolved_module_options)
        task_node.update_from_yaml(baseline_yaml.replace("Create database user", "Renamed user"))
        assert task_node.name == "Renamed user"
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True
        assert task_node.module_options == baseline_module_options
        task_node.update_from_yaml(baseline_yaml)
        assert task_node.name == "Create database user"
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True
        task_node.record_state(0, "scanned")
        applied = await graph.apply_transform(
            task_node.node_id,
            fix_become,
            {"rule_id": "L018", "line": task_node.line_start},
        )
        assert applied is True
        assert task_node.become is not None
        assert task_node.become.get("become") is True
        task_node.record_state(1, "transformed", source="deterministic")

        assert graph.reject_node(task_node.node_id) is True
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True
        assert task_node.module_options == baseline_module_options
        assert task_node.resolved_module_options == baseline_resolved_options
        assert graph_report_to_violations(scan(graph, rules)) == []

    async def test_l047_remediation_ignores_flow_nested_key_at_task_column(self, tmp_path: Path) -> None:
        """Flow-nested keys aligned with task keys are not mistaken for task-level keys.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user: *db_credentials
              vars: {
              no_log: false
              }
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        engine = GraphRemediationEngine(build_default_registry(), graph, rules)
        report = await engine.remediate(initial_violations=violations)
        assert not report.remaining_violations
        assert report.fixed == 1
        assert "no_log: false" in task_node.yaml_lines
        assert task_node.yaml_lines.rstrip().endswith("no_log: true")
        assert task_node.no_log is True
        assert graph_report_to_violations(scan(graph, rules)) == []

    async def test_reject_node_restores_external_anchor_baseline_fields(self, tmp_path: Path) -> None:
        """Rejecting a fallback transform restores typed baseline fields safely.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        baseline_yaml = task_node.yaml_lines
        baseline_module_options = dict(task_node.module_options)
        baseline_resolved_options = dict(task_node.resolved_module_options)
        task_node.record_state(0, "scanned")
        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is True
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True
        task_node.record_state(1, "transformed", source="deterministic")

        assert graph.reject_node(task_node.node_id) is True
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.no_log is None
        assert "no_log" not in task_node.options
        assert task_node.module_options == baseline_module_options
        assert task_node.resolved_module_options == baseline_resolved_options
        assert {v["rule_id"] for v in graph_report_to_violations(scan(graph, rules))} == {"L047"}

    async def test_l047_remediation_refuses_anchored_no_log_replacement_standalone(self, tmp_path: Path) -> None:
        """Standalone-parseable anchored no_log is not replaced and loses its anchor.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              no_log: &logging false
            - name: Later task
              ansible.builtin.debug:
                msg: hi
              when: *logging
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK and node.no_log is False)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}
        original_yaml = task_node.yaml_lines

        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is False
        assert task_node.yaml_lines == original_yaml
        assert "no_log: &logging false" in task_node.yaml_lines
        assert task_node.no_log is False

    async def test_l047_remediation_replaces_numeric_no_log_on_fallback(self, tmp_path: Path) -> None:
        """Numeric no_log: 1 is replaced with literal true on the anchor fallback path.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              name: app
              password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
              no_log: 1
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        engine = GraphRemediationEngine(build_default_registry(), graph, rules)
        report = await engine.remediate(initial_violations=violations)
        assert not report.remaining_violations
        assert report.fixed == 1
        assert "no_log: true" in task_node.yaml_lines
        assert "no_log: 1" not in task_node.yaml_lines
        assert task_node.no_log is True
        assert graph_report_to_violations(scan(graph, rules)) == []

    def test_update_from_yaml_preserves_external_merge_vars_and_clears_explicit_empty(self, tmp_path: Path) -> None:
        """External merge entries survive unrelated edits while explicit empty vars clear.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            defaults: &defaults
              foo: bar
            shared_env: &shared_env
              FOO: bar
          tasks:
            - name: Task with merged vars
              ansible.builtin.debug:
                msg: hi
              vars: {<<: *defaults}
              environment: *shared_env
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.variables == {"foo": "bar"}
        assert task_node.environment == {"FOO": "bar"}

        task_node.update_from_yaml(task_node.yaml_lines.replace("Task with merged vars", "Renamed task"))
        assert task_node.name == "Renamed task"
        assert task_node.variables == {"foo": "bar"}
        assert task_node.options.get("vars") == {"foo": "bar"}
        assert task_node.environment == {"FOO": "bar"}

        task_node.update_from_yaml(task_node.yaml_lines.replace("vars: {<<: *defaults}", "vars: {}"))
        assert task_node.variables == {}
        assert task_node.options.get("vars") == {}
        assert task_node.environment == {"FOO": "bar"}

    def test_update_from_yaml_applies_explicit_module_edit_with_external_alias_elsewhere(
        self,
        tmp_path: Path,
    ) -> None:
        """Explicit module edits apply when only another field has an external alias.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Install package
              ansible.builtin.package:
                name: nginx
              vars: *shared_vars
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module == "ansible.builtin.package"
        assert task_node.module_options == {"name": "nginx"}
        assert task_node.variables == {"foo": "bar"}
        task_node.resolved_module_options = {"stale": True}

        task_node.update_from_yaml(task_node.yaml_lines.replace("name: nginx", "name: curl"))
        assert task_node.module == "ansible.builtin.package"
        assert task_node.module_options == {"name": "curl"}
        assert task_node.resolved_module_options == {}
        assert task_node.variables == {"foo": "bar"}

    def test_update_from_yaml_invalidates_set_facts_when_module_changes(self, tmp_path: Path) -> None:
        """Changing the module away from set_fact clears derived facts.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Set value
              ansible.builtin.set_fact:
                old_fact: 1
              vars: *shared_vars
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.set_facts == {"old_fact": 1}

        lines = task_node.yaml_lines.splitlines()
        module_idx = next(i for i, line in enumerate(lines) if "ansible.builtin.set_fact:" in line)
        module_indent = lines[module_idx][: len(lines[module_idx]) - len(lines[module_idx].lstrip())]
        option_indent = lines[module_idx + 1][: len(lines[module_idx + 1]) - len(lines[module_idx + 1].lstrip())]
        lines[module_idx] = f"{module_indent}ansible.builtin.debug:"
        lines[module_idx + 1] = f"{option_indent}msg: hi"
        task_node.update_from_yaml("\n".join(lines) + "\n")
        assert task_node.module == "ansible.builtin.debug"
        assert task_node.module_options == {"msg": "hi"}
        assert task_node.set_facts == {}
        assert task_node.variables == {"foo": "bar"}

    def test_update_from_yaml_clears_removed_explicit_no_log_with_external_alias(self, tmp_path: Path) -> None:
        """Removing explicit no_log clears protection when no task merge can supply it.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              vars: *shared_vars
              no_log: true
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True
        assert task_node.variables == {"foo": "bar"}
        assert graph_report_to_violations(scan(graph, rules)) == []

        updated = "\n".join(line for line in task_node.yaml_lines.splitlines() if "no_log:" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert task_node.no_log is None
        assert "no_log" not in task_node.options
        assert task_node.variables == {"foo": "bar"}
        assert {v["rule_id"] for v in graph_report_to_violations(scan(graph, rules))} == {"L047"}

    def test_update_from_yaml_declines_ambiguous_explicit_no_log_removal_with_task_merge(
        self,
        tmp_path: Path,
    ) -> None:
        """Removing explicit no_log with an unresolved task merge declines the update.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            defaults: &defaults
              ignore_errors: true
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              <<: *defaults
              no_log: true
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        original_yaml = task_node.yaml_lines
        assert task_node.no_log is True

        updated = "\n".join(line for line in original_yaml.splitlines() if "no_log:" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, updated) is False
        assert task_node.yaml_lines == original_yaml
        assert task_node.no_log is True

    async def test_l047_remediation_preserves_nested_named_anchor_on_serialization(self, tmp_path: Path) -> None:
        """Dumping a transformed task keeps nested anchors referenced elsewhere.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          tasks:
            - name: Create user
              ansible.builtin.user:
                name: app
                password: "{{ user_password }}"
                args: &credentials
                  key: value
            - name: Use credentials
              ansible.builtin.debug:
                msg: "{{ credentials }}"
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(
            node for node in graph.nodes() if node.node_type == NodeType.TASK and node.name == "Create user"
        )
        violations = graph_report_to_violations(scan(graph, rules))
        assert {v["rule_id"] for v in violations} == {"L047"}

        applied = await graph.apply_transform(task_node.node_id, fix_no_log, violations[0])
        assert applied is True
        assert task_node.no_log is True
        assert "&credentials" in task_node.yaml_lines
        assert "key: value" in task_node.yaml_lines

    def test_update_from_yaml_preserves_module_edit_with_external_alias(self, tmp_path: Path) -> None:
        """Known module edits apply while unresolved alias entries stay resolved.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            username: &username app
          tasks:
            - name: Create database user
              ansible.builtin.user:
                name: *username
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module_options == {"name": "app"}

        updated = task_node.yaml_lines.replace(
            "name: *username",
            'name: *username\n        password: "***REDACTED_SECRET_ASSIGNMENT***"',
        )
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert task_node.module_options == {
            "name": "app",
            "password": "***REDACTED_SECRET_ASSIGNMENT***",
        }
        assert "*username" in task_node.yaml_lines
        assert {v["rule_id"] for v in graph_report_to_violations(scan(graph, [NoLogPasswordGraphRule()]))} == {"L047"}

    def test_update_from_yaml_declines_replaced_no_log_external_alias(self, tmp_path: Path) -> None:
        """Replacing no_log with a different external alias is declined.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            hide: &hide true
            show: &show false
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              no_log: *hide
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True

        renamed = task_node.yaml_lines.replace("Create database user", "Renamed user")
        assert graph.apply_yaml(task_node.node_id, renamed) is True
        assert task_node.name == "Renamed user"
        assert task_node.no_log is True
        previous_yaml = task_node.yaml_lines

        replaced = task_node.yaml_lines.replace("*hide", "*show")
        assert graph.apply_yaml(task_node.node_id, replaced) is False
        assert task_node.yaml_lines == previous_yaml
        assert task_node.no_log is True

    def test_update_from_yaml_preserves_and_clears_become_alias_member(self, tmp_path: Path) -> None:
        """Become group keeps unchanged alias members and drops cleared ones.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            service_user: &service_user app
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Do thing
              ansible.builtin.command: echo hi
              vars: *shared_vars
              become_user: *service_user
              become: false
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.options.get("become_user") == "app"

        updated = task_node.yaml_lines.replace("become: false", "become: true")
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert task_node.become == {"become": True, "become_user": "app"}
        assert task_node.options.get("become_user") == "app"
        assert task_node.variables == {"foo": "bar"}

        cleared = "\n".join(line for line in task_node.yaml_lines.splitlines() if "become_user" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, cleared) is True
        assert task_node.become == {"become": True}
        assert "become_user" not in task_node.options
        assert "*shared_vars" in task_node.yaml_lines

    def test_update_from_yaml_declines_removed_vars_override_under_external_merge(self, tmp_path: Path) -> None:
        """Deleting a vars override cannot reuse the stale override as the merged value.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            defaults: &defaults
              color: blue
              size: large
          tasks:
            - name: Task with merged vars
              ansible.builtin.debug:
                msg: hi
              vars:
                <<: *defaults
                color: red
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.variables == {"color": "red", "size": "large"}

        renamed = task_node.yaml_lines.replace("Task with merged vars", "Renamed task")
        assert graph.apply_yaml(task_node.node_id, renamed) is True
        assert task_node.name == "Renamed task"
        assert task_node.variables == {"color": "red", "size": "large"}
        current_yaml = task_node.yaml_lines

        removed_override = "\n".join(line for line in current_yaml.splitlines() if "color: red" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, removed_override) is False
        assert task_node.yaml_lines == current_yaml
        assert task_node.variables == {"color": "red", "size": "large"}

    def test_update_from_yaml_declines_removed_module_override_under_external_merge(self, tmp_path: Path) -> None:
        """Deleting a module override cannot reuse the stale override as the merged value.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            db_credentials: &db_credentials
              login_user: app
              login_password: "{{ db_password }}"
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                <<: *db_credentials
                name: override
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module_options == {
            "login_user": "app",
            "login_password": "{{ db_password }}",
            "name": "override",
        }

        current_yaml = task_node.yaml_lines
        removed_override = "\n".join(line for line in current_yaml.splitlines() if "name: override" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, removed_override) is False
        assert task_node.yaml_lines == current_yaml
        assert task_node.module_options == {
            "login_user": "app",
            "login_password": "{{ db_password }}",
            "name": "override",
        }

    def test_update_from_yaml_clears_no_log_supplied_by_removed_external_alias(self, tmp_path: Path) -> None:
        """Removing a no_log alias clears resolved protection.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            hide: &hide true
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              vars: *shared_vars
              no_log: *hide
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True

        updated = "\n".join(line for line in task_node.yaml_lines.splitlines() if "no_log:" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert task_node.no_log is None
        assert "no_log" not in task_node.options
        assert task_node.variables == {"foo": "bar"}
        assert {v["rule_id"] for v in graph_report_to_violations(scan(graph, rules))} == {"L047"}

    def test_update_from_yaml_clears_no_log_supplied_by_removed_task_merge(self, tmp_path: Path) -> None:
        """Removing a task merge that supplied no_log clears resolved protection.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            protected_defaults: &protected_defaults
              no_log: true
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              vars: *shared_vars
              <<: *protected_defaults
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        rules: list[GraphRule] = [NoLogPasswordGraphRule()]
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True
        assert task_node.options.get("no_log") is True

        updated = "\n".join(line for line in task_node.yaml_lines.splitlines() if "<<:" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert task_node.no_log is None
        assert "no_log" not in task_node.options
        assert task_node.variables == {"foo": "bar"}
        assert {v["rule_id"] for v in graph_report_to_violations(scan(graph, rules))} == {"L047"}

    def test_update_from_yaml_declines_removed_no_log_alias_with_remaining_task_merge(
        self,
        tmp_path: Path,
    ) -> None:
        """Removing a no_log alias with a remaining task merge declines the update.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            hide: &hide true
            defaults: &defaults
              ignore_errors: true
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              <<: *defaults
              no_log: *hide
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.no_log is True
        current_yaml = task_node.yaml_lines

        updated = "\n".join(line for line in current_yaml.splitlines() if "no_log:" not in line) + "\n"
        assert graph.apply_yaml(task_node.node_id, updated) is False
        assert task_node.yaml_lines == current_yaml
        assert task_node.no_log is True

    def test_reject_node_restores_standalone_resolved_module_options(self, tmp_path: Path) -> None:
        """Rejecting a standalone module edit restores normalized module arguments.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          tasks:
            - name: Install package
              ansible.builtin.package:
                name: nginx
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        baseline_yaml = task_node.yaml_lines
        baseline_module_options = dict(task_node.module_options)
        baseline_resolved_options = {"name": "nginx", "state": "present"}
        task_node.resolved_module_options = dict(baseline_resolved_options)
        task_node.record_state(0, "scanned")

        assert task_node.update_from_yaml(baseline_yaml.replace("name: nginx", "name: curl")) is True
        assert task_node.module_options == {"name": "curl"}
        assert task_node.resolved_module_options == {}
        task_node.record_state(1, "transformed", source="deterministic")

        assert graph.reject_node(task_node.node_id) is True
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.module_options == baseline_module_options
        assert task_node.resolved_module_options == baseline_resolved_options

    def test_reject_node_legacy_restore_failure_preserves_state(self, tmp_path: Path) -> None:
        """A declined legacy snapshot restore leaves progression and fields untouched.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            hide: &hide true
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Create database user
              community.mysql.mysql_user:
                name: app
                password: "{{ db_password }}"
              vars: *shared_vars
              no_log: *hide
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        baseline_state = task_node.record_state(0, "scanned")
        legacy_state = replace(baseline_state, resolved_fields=None)
        task_node.progression[:] = [legacy_state]
        task_node.state = legacy_state
        assert task_node.no_log is True

        updated = task_node.yaml_lines.replace("no_log: *hide", "no_log: false")
        assert graph.apply_yaml(task_node.node_id, updated) is True
        proposal_yaml = task_node.yaml_lines
        assert task_node.no_log is False

        assert graph.reject_node(task_node.node_id) is False
        assert task_node.progression == [legacy_state]
        assert task_node.state is legacy_state
        assert task_node.yaml_lines == proposal_yaml
        assert task_node.no_log is False

    def test_update_from_yaml_declines_unresolved_module_replacement(self, tmp_path: Path) -> None:
        """Module replacement with unresolved alias arguments is declined.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            username: &username app
          tasks:
            - name: Create database user
              ansible.builtin.user:
                name: *username
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module == "ansible.builtin.user"
        assert task_node.module_options == {"name": "app"}
        baseline_yaml = task_node.yaml_lines

        replacement = baseline_yaml.replace(
            "ansible.builtin.user:",
            "ansible.builtin.package:",
        ).replace(
            "        name: *username",
            '        name: *username\n        password: "{{ db_password }}"',
        )
        assert graph.apply_yaml(task_node.node_id, replacement) is False
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.module == "ansible.builtin.user"
        assert task_node.module_options == {"name": "app"}

    def test_update_from_yaml_declines_changed_nested_merge_alias(self, tmp_path: Path) -> None:
        """Changing an external merge anchor declines rather than reusing old values.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            blue: &blue
              color: blue
            red: &red
              color: red
          tasks:
            - name: Show value
              ansible.builtin.debug:
                msg: hi
              vars: {<<: *blue}
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.variables == {"color": "blue"}
        baseline_yaml = task_node.yaml_lines

        changed_merge = baseline_yaml.replace("*blue", "*red")
        assert graph.apply_yaml(task_node.node_id, changed_merge) is False
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.variables == {"color": "blue"}

    def test_update_from_yaml_declines_changed_nested_value_alias(self, tmp_path: Path) -> None:
        """Changing a nested argument alias declines rather than retaining the old value.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            old_user: &old_user app
            new_user: &new_user deploy
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Create database user
              ansible.builtin.user:
                name: *old_user
              vars: *shared_vars
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.module_options == {"name": "app"}
        assert task_node.variables == {"foo": "bar"}
        baseline_yaml = task_node.yaml_lines

        changed_alias = baseline_yaml.replace("*old_user", "*new_user")
        assert graph.apply_yaml(task_node.node_id, changed_alias) is False
        assert task_node.yaml_lines == baseline_yaml
        assert task_node.module_options == {"name": "app"}
        assert task_node.variables == {"foo": "bar"}

    def test_update_from_yaml_drops_deleted_options_while_keeping_unresolved_fields(
        self,
        tmp_path: Path,
    ) -> None:
        """Deleted task options clear while unresolved alias fields remain resolved.

        Args:
            tmp_path: Temporary project root.
        """
        original = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          vars:
            shared_vars: &shared_vars
              foo: bar
          tasks:
            - name: Echo
              ansible.builtin.command: echo hi
              args:
                chdir: /tmp
              environment:
                FOO: bar
              vars: *shared_vars
        """)
        (tmp_path / "site.yml").write_text(original)
        repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
        definitions = {
            "playbooks": repository.playbooks,
            "taskfiles": repository.taskfiles,
            "roles": repository.roles,
        }
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        task_node = next(node for node in graph.nodes() if node.node_type == NodeType.TASK)
        assert task_node.options.get("args") == {"chdir": "/tmp"}
        assert task_node.effective_module_options.get("chdir") == "/tmp"
        assert task_node.environment == {"FOO": "bar"}
        assert task_node.variables == {"foo": "bar"}

        updated = "\n".join(
            line
            for line in task_node.yaml_lines.splitlines()
            if "args:" not in line and "chdir:" not in line and "environment:" not in line and "FOO: bar" not in line
        )
        assert graph.apply_yaml(task_node.node_id, updated) is True
        assert "args" not in task_node.options
        assert task_node.effective_module_options.get("chdir") is None
        assert task_node.environment is None
        assert "environment" not in task_node.options
        assert task_node.variables == {"foo": "bar"}
        assert task_node.options.get("vars") == {"foo": "bar"}


class TestL045GraphRule:
    """Tests for ``InlineEnvVarGraphRule`` (L045) — scope-based deduplication.

    L045 fires once on the scope that defines ``environment:``.  Tasks that
    only inherit environment from an ancestor are not matched.

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> InlineEnvVarGraphRule:
        """Provide a fresh L045 rule instance.

        Returns:
            A new ``InlineEnvVarGraphRule``.
        """
        return InlineEnvVarGraphRule()

    def test_match_task_with_local_env(self, rule: InlineEnvVarGraphRule) -> None:
        """A task with a non-empty ``environment`` map matches.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            environment={"FOO": "bar"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        assert rule.match(g, task.node_id) is True

    def test_no_match_task_without_env(self, rule: InlineEnvVarGraphRule) -> None:
        """Task with no local or inherited environment does not match.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            environment=None,
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        assert rule.match(g, task.node_id) is False

    def test_no_match_inheriting_child(self, rule: InlineEnvVarGraphRule) -> None:
        """Task that only inherits environment does NOT match (dedup).

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            environment={"FOO": "from_play"},
            scope=NodeScope.OWNED,
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            environment=None,
            scope=NodeScope.OWNED,
        )
        g = _add_playbook_play_task_chain(play, task)
        assert rule.match(g, task.node_id) is False

    def test_match_play_with_env(self, rule: InlineEnvVarGraphRule) -> None:
        """Play that defines environment matches.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            environment={"X": "1"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(play)
        assert rule.match(g, play.node_id) is True

    def test_process_local_env(self, rule: InlineEnvVarGraphRule) -> None:
        """Local inline environment produces a violation with env detail.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            environment={"FOO": "bar"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert r.detail.get("environment") == {"FOO": "bar"}
        assert "affected_children" not in r.detail

    def test_process_play_affected_children(self, rule: InlineEnvVarGraphRule) -> None:
        """Play with environment reports affected_children count.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            environment={"FOO": "from_play"},
            scope=NodeScope.OWNED,
        )
        task1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module="ansible.builtin.debug",
            scope=NodeScope.OWNED,
        )
        task2 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=15,
            module="ansible.builtin.copy",
            scope=NodeScope.OWNED,
        )
        g = _add_playbook_play_task_chain(play, task1)
        g.add_node(task2)
        g.add_edge(play.node_id, task2.node_id, EdgeType.CONTAINS)
        r = rule.process(g, play.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert r.detail["affected_children"] == 2


class TestM022GraphRule:
    """Tests for ``TreeOnelineCallbackPluginsGraphRule`` (M022).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> TreeOnelineCallbackPluginsGraphRule:
        """Provide a fresh M022 rule instance.

        Returns:
            A new ``TreeOnelineCallbackPluginsGraphRule``.
        """
        return TreeOnelineCallbackPluginsGraphRule()

    def test_no_match_non_task(self, rule: TreeOnelineCallbackPluginsGraphRule) -> None:
        """Play nodes are not matched (only tasks and handlers are).

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(play)
        assert rule.match(g, play.node_id) is False

    def test_no_violation_no_callbacks(self, rule: TreeOnelineCallbackPluginsGraphRule) -> None:
        """Ordinary tasks without removed callbacks get a clean verdict.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module="ansible.builtin.debug",
            module_options={"msg": "ok"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is False

    def test_violation_env_stdout_callback(self, rule: TreeOnelineCallbackPluginsGraphRule) -> None:
        """``ANSIBLE_STDOUT_CALLBACK`` set to ``tree`` is a violation.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            environment={"ANSIBLE_STDOUT_CALLBACK": "tree"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True
        assert r.detail is not None
        assert "tree" in str(r.detail.get("removed_callbacks", ()))

    def test_violation_inherited_env(self, rule: TreeOnelineCallbackPluginsGraphRule) -> None:
        """Callback env on the play is visible when walking the scope chain.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            environment={"ANSIBLE_STDOUT_CALLBACK": "tree"},
            scope=NodeScope.OWNED,
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module="ansible.builtin.command",
            module_options={"cmd": "true"},
            environment=None,
            scope=NodeScope.OWNED,
        )
        g = _add_playbook_play_task_chain(play, task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True

    def test_violation_option_text(self, rule: TreeOnelineCallbackPluginsGraphRule) -> None:
        """Callback references embedded in string option values are detected.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"cmd": "stdout_callback=tree"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True


class TestM026GraphRule:
    """Tests for ``InvalidInventoryVariableNamesGraphRule`` (M026).

    The ``rule`` fixture yields a new rule instance for each test.
    """

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> InvalidInventoryVariableNamesGraphRule:
        """Provide a fresh M026 rule instance.

        Returns:
            A new ``InvalidInventoryVariableNamesGraphRule``.
        """
        return InvalidInventoryVariableNamesGraphRule()

    def test_no_match_non_task(self, rule: InvalidInventoryVariableNamesGraphRule) -> None:
        """Play nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(play)
        assert rule.match(g, play.node_id) is False

    def test_no_violation_valid_names(self, rule: InvalidInventoryVariableNamesGraphRule) -> None:
        """Valid Python identifiers in module options and vars pass.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"valid_name": "x"},
            variables={"good_name": 1},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is False

    def test_violation_invalid_module_option(self, rule: InvalidInventoryVariableNamesGraphRule) -> None:
        """Hyphenated module option keys are invalid identifiers.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module_options={"foo-bar": "x"},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True
        detail = r.detail
        assert detail is not None
        names = detail.get("invalid_names")
        assert isinstance(names, list)
        assert "foo-bar" in names

    def test_violation_invalid_variable(self, rule: InvalidInventoryVariableNamesGraphRule) -> None:
        """Inline task variables must be valid identifiers.

        Args:
            rule: Rule instance under test.
        """
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            variables={"bad-name": 1},
            scope=NodeScope.OWNED,
        )
        g = ContentGraph()
        g.add_node(task)
        r = rule.process(g, task.node_id)
        assert r is not None
        assert r.verdict is True
        detail = r.detail
        assert detail is not None
        names = detail.get("invalid_names")
        assert isinstance(names, list)
        assert "bad-name" in names
