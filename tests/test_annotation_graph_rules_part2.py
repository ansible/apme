"""Unit and integration tests for annotation-based GraphRules (Phase 2I).

Covers R101, R103, R104, R105, R106, R107, R109, R113, R114, R115.
"""

from __future__ import annotations

import pytest

from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.rules.R101_command_exec_graph import (
    CommandExecGraphRule,
)
from apme_engine.graph.rules.R103_download_exec_graph import (
    DownloadExecGraphRule,
)
from apme_engine.graph.rules.R104_unauthorized_download_src_graph import (
    InvalidDownloadSourceGraphRule,
)
from apme_engine.graph.rules.R105_outbound_transfer_graph import (
    OutboundTransferGraphRule,
)
from apme_engine.graph.rules.R106_inbound_transfer_graph import (
    InboundTransferGraphRule,
)
from apme_engine.graph.rules.R107_pkg_install_with_insecure_option_graph import (
    InsecurePkgInstallGraphRule,
)
from apme_engine.graph.rules.R109_key_config_change_graph import (
    ConfigChangeGraphRule,
)
from apme_engine.graph.rules.R113_parameterized_pkg_install_graph import (
    PkgInstallGraphRule,
)
from apme_engine.graph.rules.R114_file_change_graph import (
    FileChangeGraphRule,
)
from apme_engine.graph.rules.R115_file_deletion_graph import (
    FileDeletionGraphRule,
)
from apme_engine.graph.scanner import scan


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    name: str | None = None,
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        name: Optional task name.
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
    task1_module: str,
    task1_options: YAMLDict | None = None,
    task1_line: int = 5,
    task2_module: str,
    task2_options: YAMLDict | None = None,
    task2_line: int = 15,
) -> tuple[ContentGraph, str, str]:
    """Build a graph with two sibling tasks under the same play.

    Args:
        task1_module: Module name for the first task (as authored).
        task1_options: Module options for the first task.
        task1_line: Starting line for the first task.
        task2_module: Module name for the second task (as authored).
        task2_options: Module options for the second task.
        task2_line: Starting line for the second task.

    Returns:
        Tuple of ``(graph, task1_node_id, task2_node_id)``.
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
    t1 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=task1_line,
        module=task1_module,
        module_options=task1_options or {},
        scope=NodeScope.OWNED,
    )
    t2 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=task2_line,
        module=task2_module,
        module_options=task2_options or {},
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(t1)
    g.add_node(t2)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, t1.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, t2.node_id, EdgeType.CONTAINS)
    return g, t1.node_id, t2.node_id


class TestR103DownloadExecGraphRule:
    """Tests for R103 DownloadExecGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> DownloadExecGraphRule:
        """Create a rule instance.

        Returns:
            A DownloadExecGraphRule.
        """
        return DownloadExecGraphRule()

    def test_download_then_exec(self, rule: DownloadExecGraphRule) -> None:
        """Preceding get_url with templated src + dest in command triggers.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ malicious_url }}", "dest": "/tmp/install.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/install.sh"},
            task2_line=15,
        )
        assert rule.match(g, exec_id)
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["src"] == "{{ malicious_url }}"
        assert result.detail["executed_file"] == "/tmp/install.sh"

    def test_download_then_exec_redacts_url_in_destination(self, rule: DownloadExecGraphRule) -> None:
        """Do not expose URL credentials embedded in the executed destination.

        Args:
            rule: Rule instance under test.
        """
        dest = "/tmp/{{ 'https://user:secret@host/file' | hash('sha256') }}"
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ malicious_url }}", "dest": dest},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": dest},
            task2_line=15,
        )

        result = rule.process(g, exec_id)

        assert result is not None and result.verdict and result.detail is not None
        assert "user:secret@" not in str(result.detail["executed_file"])

    def test_no_preceding_inbound(self, rule: DownloadExecGraphRule) -> None:
        """Command without prior inbound does not trigger.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(
            module="ansible.builtin.shell",
            module_options={"_raw_params": "/tmp/install.sh"},
        )
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_dest_not_in_command(self, rule: DownloadExecGraphRule) -> None:
        """Inbound dest not referenced in command does not trigger.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/downloaded"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/opt/other_script.sh"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_static_src_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """Inbound with static src does not trigger even if dest matches.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "https://safe.com/script.sh", "dest": "/tmp/script.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/script.sh"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_later_inbound_ignored(self, rule: DownloadExecGraphRule) -> None:
        """Inbound task AFTER the command is ignored.

        Args:
            rule: Rule instance under test.
        """
        g, dl_id, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.shell",
            task1_options={"_raw_params": "/tmp/install.sh"},
            task1_line=5,
            task2_module="ansible.builtin.get_url",
            task2_options={"url": "{{ url }}", "dest": "/tmp/install.sh"},
            task2_line=15,
        )
        assert rule.match(g, dl_id)
        result = rule.process(g, dl_id)
        assert result is not None
        assert result.verdict is False

    def test_block_nested_download_exec(self, rule: DownloadExecGraphRule) -> None:
        """Download and exec inside the same block triggers violation.

        Tasks inside a ``block:`` are CONTAINS children of the BLOCK node,
        not direct children of the PLAY.  R103 must walk descendants, not
        just direct children.

        Args:
            rule: Rule instance under test.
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
        block = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.BLOCK),
            file_path="site.yml",
            line_start=3,
            scope=NodeScope.OWNED,
        )
        dl_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]/block[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            module="ansible.builtin.get_url",
            module_options={"url": "{{ evil_url }}", "dest": "/tmp/run.sh"},
            scope=NodeScope.OWNED,
        )
        exec_task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]/block[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module="ansible.builtin.shell",
            module_options={"_raw_params": "/tmp/run.sh"},
            scope=NodeScope.OWNED,
        )
        g.add_node(pb)
        g.add_node(play)
        g.add_node(block)
        g.add_node(dl_task)
        g.add_node(exec_task)
        g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, block.node_id, EdgeType.CONTAINS)
        g.add_edge(block.node_id, dl_task.node_id, EdgeType.CONTAINS)
        g.add_edge(block.node_id, exec_task.node_id, EdgeType.CONTAINS)

        assert rule.match(g, exec_task.node_id)
        result = rule.process(g, exec_task.node_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["executed_file"] == "/tmp/run.sh"


class TestAnnotationRulesScanner:
    """Integration tests running rules through the graph scanner."""

    @staticmethod
    def _violations_from(report: object) -> list[GraphRuleResult]:
        """Extract violations from a GraphScanReport.

        Args:
            report: GraphScanReport returned by ``scan()``.

        Returns:
            List of GraphRuleResult instances with ``verdict=True``.
        """
        results: list[GraphRuleResult] = []
        for nr in report.node_results:  # type: ignore[attr-defined]
            for rr in nr.rule_results:
                if rr.verdict:
                    results.append(rr)
        return results

    def _scan_with(
        self,
        rules: list[GraphRule],
        module: str,
        options: YAMLDict,
    ) -> list[GraphRuleResult]:
        """Run rules through scanner and return violations.

        Args:
            rules: List of GraphRule instances.
            module: Module FQCN on the task node (e.g. ``ansible.builtin.shell``).
            options: Module options dict.

        Returns:
            List of failed GraphRuleResults.
        """
        g, _ = _make_task(
            module=module,
            module_options=options,
        )
        report = scan(g, rules)
        return self._violations_from(report)

    def test_r101_via_scanner(self) -> None:
        """R101 fires through scanner."""
        violations = self._scan_with(
            [CommandExecGraphRule()],
            "ansible.builtin.shell",
            {"_raw_params": "{{ cmd }}"},
        )
        assert len(violations) == 1

    def test_r107_via_scanner(self) -> None:
        """R107 fires through scanner."""
        violations = self._scan_with(
            [InsecurePkgInstallGraphRule()],
            "ansible.builtin.yum",
            {"name": "httpd", "validate_certs": False},
        )
        assert len(violations) == 1

    def test_r113_via_scanner(self) -> None:
        """R113 fires through scanner."""
        violations = self._scan_with(
            [PkgInstallGraphRule()],
            "ansible.builtin.dnf",
            {"name": "{{ pkg }}"},
        )
        assert len(violations) == 1

    def test_r113_removal_via_scanner(self) -> None:
        """R113 does not fire for package removal through the scanner."""
        violations = self._scan_with(
            [PkgInstallGraphRule()],
            "ansible.builtin.apt",
            {"name": "{{ pkg }}", "state": "absent"},
        )
        assert violations == []

    def test_r113_install_via_scanner_reports_rule_and_location(self) -> None:
        """R113 reports a parameterized install with its rule ID and line."""
        violations = self._scan_with(
            [PkgInstallGraphRule()],
            "ansible.builtin.dnf",
            {"name": "{{ pkg }}", "state": "present"},
        )
        assert len(violations) == 1
        violation = violations[0]
        assert violation.rule is not None
        assert violation.rule.rule_id == "R113"
        assert violation.file == ("site.yml", 10)

    def test_r104_via_scanner(self) -> None:
        """R104 fires through scanner for HTTP URL."""
        violations = self._scan_with(
            [InvalidDownloadSourceGraphRule()],
            "ansible.builtin.get_url",
            {"url": "http://bad.com/x", "dest": "/tmp/"},
        )
        assert len(violations) == 1

    def test_r106_via_scanner(self) -> None:
        """R106 fires through scanner."""
        violations = self._scan_with(
            [InboundTransferGraphRule()],
            "ansible.builtin.get_url",
            {"url": "{{ dl_url }}", "dest": "/tmp/"},
        )
        assert len(violations) == 1

    def test_r105_via_scanner(self) -> None:
        """R105 fires through scanner for POST with templated URL."""
        violations = self._scan_with(
            [OutboundTransferGraphRule()],
            "ansible.builtin.uri",
            {"url": "{{ api }}", "method": "POST"},
        )
        assert len(violations) == 1

    def test_r114_via_scanner(self) -> None:
        """R114 fires through scanner."""
        violations = self._scan_with(
            [FileChangeGraphRule()],
            "ansible.builtin.file",
            {"path": "{{ p }}", "state": "file"},
        )
        assert len(violations) == 1

    def test_r115_via_scanner(self) -> None:
        """R115 fires through scanner for deletion with templated path."""
        violations = self._scan_with(
            [FileDeletionGraphRule()],
            "ansible.builtin.file",
            {"path": "{{ p }}", "state": "absent"},
        )
        assert len(violations) == 1

    def test_r109_via_scanner(self) -> None:
        """R109 fires through scanner."""
        violations = self._scan_with(
            [ConfigChangeGraphRule()],
            "ansible.builtin.rpm_key",
            {"key": "{{ key }}", "state": "present"},
        )
        assert len(violations) == 1

    def test_r103_via_scanner(self) -> None:
        """R103 fires through scanner for download-then-execute."""
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/run.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/run.sh"},
            task2_line=15,
        )
        report = scan(g, [DownloadExecGraphRule()])
        violations = self._violations_from(report)
        assert len(violations) == 1
