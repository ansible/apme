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

    def test_static_src_triggers(self, rule: DownloadExecGraphRule) -> None:
        """Inbound with a literal src triggers when its dest is executed.

        Executing downloaded content is the risk; a literal URL does not
        make the artifact trusted.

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
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["executed_file"] == "/tmp/script.sh"

    def test_similarly_named_dest_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """A longer path with the dest as a prefix is not the same artifact.

        Executing ``/tmp/script.sh.bak`` must not be attributed to a
        download of ``/tmp/script.sh``.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/script.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/script.sh.bak"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_dest_embedded_in_longer_path_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """A dest that is only a suffix of the executed path does not trigger.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "script.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/myscript.sh"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "script.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash sub/script.sh"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_dest_executed_with_arguments_triggers(self, rule: DownloadExecGraphRule) -> None:
        """The dest is still executed when the command passes arguments.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/install.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash /tmp/install.sh --force"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    def test_quoted_dest_triggers(self, rule: DownloadExecGraphRule) -> None:
        """A shell-quoted destination still names the same artifact.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/install.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash '/tmp/install.sh'"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    def test_directory_dest_requires_file_reference(self, rule: DownloadExecGraphRule) -> None:
        """A directory dest only triggers when a file inside it is executed.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/downloads/"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash /tmp/downloads/install.sh"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/downloads/"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "ls /tmp/downloads/"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_suffix_characters_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """Suffixed names with ``+``, ``@`` or non-ASCII are not the artifact.

        Filename characters outside an ASCII allowlist still continue a
        path, so ``script.sh+backup`` is not the downloaded ``script.sh``.

        Args:
            rule: Rule instance under test.
        """
        for executed in ("/tmp/script.sh+backup", "/tmp/script.sh@old", "/tmp/script.shé"):
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.get_url",
                task1_options={"url": "{{ url }}", "dest": "/tmp/script.sh"},
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": executed},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is False, executed

    def test_relative_dest_with_dot_slash_triggers(self, rule: DownloadExecGraphRule) -> None:
        """``./script.sh`` names the relatively downloaded ``script.sh``.

        Args:
            rule: Rule instance under test.
        """
        for executed in ("./script.sh", "bash ./script.sh"):
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.get_url",
                task1_options={"url": "{{ url }}", "dest": "script.sh"},
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": executed},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is True, executed

    def test_directory_module_dest_without_separator_triggers(self, rule: DownloadExecGraphRule) -> None:
        """A checkout dest is a directory even without a trailing slash.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.git",
            task1_options={"repo": "https://example.invalid/repo.git", "dest": "/tmp/checkout"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/checkout/bin/run"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("remote_src", "expected"),
        [
            (None, False),
            (False, False),
            ("no", False),
            (True, True),
            ("yes", True),
            (1, True),
            ("{{ download_remote }}", True),
        ],
    )
    def test_unarchive_requires_remote_src(
        self,
        rule: DownloadExecGraphRule,
        remote_src: object,
        expected: bool,
    ) -> None:
        """A controller-local archive is not a download of its destination.

        Args:
            rule: Rule instance under test.
            remote_src: Raw ``remote_src`` option value.
            expected: Whether R103 must report the executed destination.
        """
        options: YAMLDict = {"src": "https://example.invalid/bundle.tar.gz", "dest": "/tmp/app"}
        if remote_src is not None:
            options["remote_src"] = remote_src  # type: ignore[assignment]
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.unarchive",
            task1_options=options,
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "/tmp/app/bin/run"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is expected

    def test_file_dest_child_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """A child path of a file destination is not the downloaded file.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/script.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash /tmp/script.sh/child"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is False

    def test_read_only_operand_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """Reading a downloaded file is not executing it.

        Args:
            rule: Rule instance under test.
        """
        for command in ("sha256sum /tmp/file", "cat /tmp/file", 'bash -c "cat /tmp/file"'):
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.get_url",
                task1_options={"url": "https://example.invalid/file", "dest": "/tmp/file"},
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": command},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is False, command

        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "https://example.invalid/file", "dest": "/tmp/file"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "bash /tmp/file"},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("command", "expected"),
        [
            # A separator inside quotes is text, not a second command.
            ('echo "status; /tmp/run.sh"', False),
            # Shell control words and grouping still expose the command.
            ("if test -x /tmp/run.sh; then /tmp/run.sh; fi", True),
            ("for i in 1; do /tmp/run.sh; done", True),
            ("{ /tmp/run.sh; }", True),
            ("! /tmp/run.sh", True),
            ("(/tmp/run.sh)", True),
            ("out=$(/tmp/run.sh)", True),
            # A shell fed the script on stdin executes it.
            ("bash < /tmp/run.sh", True),
            # A script argument is data for the script, not a nested command.
            ("bash /opt/show-args.sh '/tmp/run.sh --help'", False),
            ("bash /opt/show-args.sh -c '/tmp/run.sh --help'", False),
            # Interpreter options that take a value do not hide the script.
            ("bash -o pipefail /tmp/run.sh", True),
            ("bash -euo pipefail /tmp/run.sh", True),
            ("bash -o pipefail -c '/tmp/run.sh'", True),
            ("python -W ignore /tmp/run.sh", True),
            # Versioned Python and templated interpreter names are interpreters.
            ("python3.11 /tmp/run.sh", True),
            ("{{ ansible_python_interpreter }} /tmp/run.sh", True),
            # Command strings are commands even when they contain no space.
            ("bash -c '/tmp/run.sh;echo'", True),
            # Command substitutions execute their body.
            ("echo $(/tmp/run.sh)", True),
            ('echo "$(/tmp/run.sh)"', True),
            ("echo `/tmp/run.sh`", True),
            ("echo $(cat /tmp/run.sh)", False),
            # eval assembles all of its arguments into one command.
            ('eval "sh" "-c" "/tmp/run.sh"', True),
            ('eval "echo" " /tmp/run.sh --help"', False),
            # case subjects and patterns are compared, not executed.
            ("case /tmp/run.sh in *) echo no;; esac", False),
            ("case x in /tmp/run.sh) echo no;; esac", False),
            ("case x in a) /tmp/run.sh;; esac", True),
            # Here-document bodies are data unless an interpreter runs them.
            ("cat <<'EOF'\n/tmp/run.sh\nEOF", False),
            ("tee /tmp/log <<EOF\n/tmp/run.sh\nEOF", False),
            ("bash <<'EOF'\n/tmp/run.sh\nEOF", True),
            ("sudo sh -s <<EOF\n/tmp/run.sh\nEOF", True),
            ("bash <<-EOF\n\t/tmp/run.sh\n\tEOF", True),
            ("cat <<EOF\n/tmp/run.sh\nEOF\n/tmp/run.sh", True),
            # Each here-document body is classified by its own consumer.
            ("cat <<'DATA'; bash <<'SCRIPT'\n/tmp/run.sh\nDATA\necho safe\nSCRIPT", False),
            ("cat <<'DATA'; bash <<'SCRIPT'\necho safe\nDATA\n/tmp/run.sh\nSCRIPT", True),
            # A redirection before the command does not hide the command.
            (">/dev/null /tmp/run.sh", True),
            ("bash 0</tmp/run.sh", True),
            ("bash 0< /tmp/run.sh", True),
            # Shell comments are not commands; a quoted or embedded # is text.
            ("echo ok # do not run; /tmp/run.sh", False),
            ('echo "#; /tmp/run.sh"', False),
            ("echo ok#notacomment; /tmp/run.sh", True),
            # Process substitutions execute their body; quoted text does not.
            ("cat <(/tmp/run.sh)", True),
            ("cat >(/tmp/run.sh)", True),
            ("echo '<(/tmp/run.sh)'", False),
            ('echo "<(/tmp/run.sh)"', False),
            # Wrapper command-string and lookup forms.
            ("env -S 'bash /tmp/run.sh'", True),
            ("env --split-string='bash /tmp/run.sh'", True),
            ("env -S 'cat /tmp/run.sh'", False),
            ("command /tmp/run.sh", True),
            ("command -v /tmp/run.sh", False),
            ("command -V /tmp/run.sh", False),
            # Wrapper long options with separate values do not hide the command.
            ("sudo --user root /tmp/run.sh", True),
            ("sudo --group root /tmp/run.sh", True),
            ("env --unset NAME /tmp/run.sh", True),
            ("env --chdir /tmp /tmp/run.sh", True),
            ("timeout --signal TERM 10 /tmp/run.sh", True),
            ("timeout --kill-after 5 10 /tmp/run.sh", True),
            # Launchers run their operand; read-only forms do not.
            ("java -jar /tmp/run.sh", True),
            ("java -cp lib -jar /tmp/run.sh", True),
            ("java -cp /tmp/run.sh Main", False),
            ("setsid /tmp/run.sh", True),
            ("setsid -f /tmp/run.sh", True),
            ("su -c /tmp/run.sh", True),
            ("su -c 'bash /tmp/run.sh --flag'", True),
            ("su -c 'cat /tmp/run.sh'", False),
            ("runuser -u root -c '/tmp/run.sh --flag'", True),
            # find -exec vectors run through the interpreter and wrapper logic.
            ("find /work -exec sh /tmp/run.sh \\;", True),
            ("find /work -exec /tmp/run.sh \\;", True),
            ("find /work -execdir /tmp/run.sh +", True),
            ("find /work -exec cat /tmp/run.sh \\;", False),
            ("echo -exec /tmp/run.sh", False),
            # Command-string operands, not script options or later arguments.
            ("bash -c '-x' /tmp/run.sh", False),
            ("bash -c '/tmp/run.sh'", True),
            # Shell and PowerShell strings are commands.
            ("sh -c '/tmp/run.sh'", True),
            ("pwsh -Command '/tmp/run.sh'", True),
            # Non-shell literals are not parsed as shell command words.
            ("python -c \"'/tmp/run.sh'\"", False),
            ("node -e 'console.log(\"/tmp/run.sh\")'", False),
            ("node -e 'console.log(`/tmp/run.sh`)'", False),
            ("ruby -e 'puts \"/tmp/run.sh\"'", False),
            ("php -r 'echo \"/tmp/run.sh\";'", False),
            ("lua -e 'print(\"/tmp/run.sh\")'", False),
            # Python and Perl launch calls execute the downloaded path.
            ("python -c 'import os; os.system(\"/tmp/run.sh\")'", True),
            ('python -c \'import subprocess; subprocess.run(["/tmp/run.sh", "--flag"])\'', True),
            ('python -c \'import subprocess; subprocess.run(["bash", "/tmp/run.sh"])\'', True),
            ("python -c 'import subprocess; subprocess.run(\"/tmp/run.sh\", shell=True)'", True),
            ('python -c \'import os; os.execv("/tmp/run.sh", ["/tmp/run.sh"])\'', True),
            ("python -c 'open(\"/tmp/run.sh\").read()'", False),
            ("python -c 'import os; os.system(\"cat /tmp/run.sh\")'", False),
            ("perl -e 'system(\"/tmp/run.sh\")'", True),
            ('perl -e \'system("bash", "/tmp/run.sh")\'', True),
            ("perl -e 'exec(\"/tmp/run.sh\")'", True),
            ('perl -e \'open(my $fh, "<", "/tmp/run.sh"); print <$fh>\'', False),
            ("perl -e 'system(\"cat /tmp/run.sh\")'", False),
            # Backticks execute only in interpreters that run them.
            ("perl -e '`/tmp/run.sh`'", True),
            ("ruby -e '`/tmp/run.sh`'", True),
            ("php -r '`/tmp/run.sh`;'", True),
            # Here-documents piped into an interpreter execute their body.
            ("cat <<EOF | sh\n/tmp/run.sh\nEOF", True),
            ("cat <<'EOF' | sudo sh -s\n/tmp/run.sh\nEOF", True),
            ("cat <<EOF | grep x\n/tmp/run.sh\nEOF", False),
            ("cat <<EOF | bash /opt/other.sh\n/tmp/run.sh\nEOF", False),
            # Here-doc bodies whose interpreter does not read stdin are data.
            ("sh -c 'cat' <<'EOF'\n/tmp/run.sh\nEOF", False),
            ("bash /opt/other.sh <<'EOF'\n/tmp/run.sh\nEOF", False),
            ('bash -s -- "$VERSION" <<EOF\n/tmp/run.sh\nEOF', True),
            ("<<'EOF' bash\n/tmp/run.sh\nEOF", True),
            # Unquoted here-document data still expands command substitutions.
            ("cat <<EOF\n$(/tmp/run.sh)\nEOF", True),
            ("cat <<'EOF'\n$(/tmp/run.sh)\nEOF", False),
            # Unclosed data here-documents do not turn their body into commands.
            ("cat <<EOF\n/tmp/run.sh", False),
            # Piped download content executed by a stdin-reading interpreter.
            ("cat /tmp/run.sh | sudo bash", True),
            ("cat /tmp/run.sh | sh -s -- --flag", True),
            ("cat /tmp/run.sh | sh", True),
            ("echo /tmp/run.sh | sh", True),
            ("printf '%s\\n' /tmp/run.sh | sh", True),
            ("ls /tmp/run.sh | sh", True),
            ("cat /tmp/run.sh | grep x", False),
            ("cat /tmp/run.sh | bash /opt/other.sh", False),
            ("cat /tmp/run.sh && bash", False),
            ("cat /tmp/run.sh; sh", False),
            # A path printed after another word does not start a command line.
            ("printf 'echo %s\\n' /tmp/run.sh | sh", False),
            ("echo x /tmp/run.sh | sh", False),
            ("sha256sum /tmp/run.sh | sh", False),
        ],
    )
    def test_command_forms(self, rule: DownloadExecGraphRule, command: str, expected: bool) -> None:
        """Execution positions are recognised through shell syntax.

        Args:
            rule: Rule instance under test.
            command: Command executed after the download.
            expected: Whether R103 must report the downloaded artifact.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "https://example.invalid/run.sh", "dest": "/tmp/run.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": command},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is expected, command

    def test_deeply_nested_command_substitutions(self, rule: DownloadExecGraphRule) -> None:
        """Deep nesting is segmented iteratively instead of hitting recursion limits.

        Args:
            rule: Rule instance under test.
        """
        depth = 1500
        command = "$(" * depth + "/tmp/run.sh" + ")" * depth
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "https://example.invalid/run.sh", "dest": "/tmp/run.sh"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": command},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    def test_argv_list_triggers(self, rule: DownloadExecGraphRule) -> None:
        """List-valued ``argv`` words still identify the executed artifact.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/run.sh"},
            task1_line=5,
            task2_module="ansible.builtin.command",
            task2_options={"argv": ["/tmp/run.sh"]},
            task2_line=15,
        )
        result = rule.process(g, exec_id)
        assert result is not None
        assert result.verdict is True

    def test_wrapper_named_explicit_path_triggers(self, rule: DownloadExecGraphRule) -> None:
        """An explicit path to a wrapper-named binary is still executed.

        Args:
            rule: Rule instance under test.
        """
        for command, expected in (
            ("/tmp/env", True),
            ("/tmp/time --version", True),
            ("/usr/bin/sudo /tmp/run.sh", True),
            ("/tmp/env bash /tmp/run.sh", True),
        ):
            dest = command.split()[0]
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.get_url",
                task1_options={"url": "https://example.invalid/tool", "dest": dest},
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": command},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is expected, command

    def test_templated_dest_requires_execution_position(self, rule: DownloadExecGraphRule) -> None:
        """Inspecting a templated destination is not executing it.

        Args:
            rule: Rule instance under test.
        """
        for command, expected in (
            ('cat "{{ download_dir }}/run.sh"', False),
            ('bash "{{ download_dir }}/run.sh"', True),
        ):
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.get_url",
                task1_options={
                    "url": "https://example.invalid/run.sh",
                    "dest": "{{ download_dir }}/run.sh",
                },
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": command},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is expected, command

    def test_templated_directory_dest_boundary(self, rule: DownloadExecGraphRule) -> None:
        """A templated directory matches children, not similarly named siblings.

        Args:
            rule: Rule instance under test.
        """
        for command, expected in (
            ("bash {{ checkout }}/bin/run", True),
            ("bash {{ checkout }}.bak/bin/run", False),
        ):
            g, _, exec_id = _make_two_tasks(
                task1_module="ansible.builtin.git",
                task1_options={
                    "repo": "https://example.invalid/repo.git",
                    "dest": "{{ checkout }}",
                },
                task1_line=5,
                task2_module="ansible.builtin.shell",
                task2_options={"_raw_params": command},
                task2_line=15,
            )
            result = rule.process(g, exec_id)
            assert result is not None
            assert result.verdict is expected, command

    def test_directory_listing_no_trigger(self, rule: DownloadExecGraphRule) -> None:
        """Listing a directory does not name a file inside it.

        Args:
            rule: Rule instance under test.
        """
        g, _, exec_id = _make_two_tasks(
            task1_module="ansible.builtin.get_url",
            task1_options={"url": "{{ url }}", "dest": "/tmp/downloads/"},
            task1_line=5,
            task2_module="ansible.builtin.shell",
            task2_options={"_raw_params": "ls /tmp/downloads/; echo done"},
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
