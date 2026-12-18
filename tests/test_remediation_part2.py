"""Tests for the remediation engine: registry, partition, transforms."""

import textwrap
from collections.abc import Callable
from typing import NamedTuple, cast

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.remediation.transforms._helpers import (
    find_task_at_line,
    find_task_by_index,
    violation_line_to_int,
    violation_task_index,
)
from apme_engine.remediation.transforms.L008_local_action import fix_local_action
from apme_engine.remediation.transforms.L009_empty_string import fix_empty_string
from apme_engine.remediation.transforms.L011_literal_bool import fix_literal_bool
from apme_engine.remediation.transforms.L012_latest import fix_latest
from apme_engine.remediation.transforms.L013_changed_when import fix_changed_when
from apme_engine.remediation.transforms.L015_jinja_when import fix_jinja_when
from apme_engine.remediation.transforms.L018_become import fix_become
from apme_engine.remediation.transforms.L020_octal_mode import fix_octal_mode
from apme_engine.remediation.transforms.L022_pipefail import configures_pipefail, fix_pipefail
from apme_engine.remediation.transforms.L025_name_casing import fix_name_casing
from apme_engine.remediation.transforms.L043_bare_vars import fix_bare_vars
from apme_engine.remediation.transforms.L046_no_free_form import fix_free_form
from apme_engine.remediation.transforms.L047_no_log import fix_no_log
from apme_engine.remediation.transforms.L084_subtask_prefix import fix_subtask_prefix
from apme_engine.remediation.transforms.M006_become_unreachable import fix_become_unreachable
from apme_engine.remediation.transforms.M008_bare_include import fix_bare_include


class _ApplyResult(NamedTuple):
    """Result of applying a transform in tests.

    Attributes:
        content: File content (possibly modified).
        applied: True if the transform made a change.
    """

    content: str
    applied: bool


def _apply_node(
    fn: Callable[[CommentedMap, ViolationDict], bool],
    content: str,
    violation: ViolationDict,
) -> _ApplyResult:
    """Adapter: parse YAML, find task, call node transform, serialize.

    Args:
        fn: Node transform function.
        content: YAML file content string.
        violation: Violation dict.

    Returns:
        _ApplyResult with serialized content and applied flag.
    """
    yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
    try:
        data = yaml.load(content)
    except Exception:  # noqa: BLE001
        return _ApplyResult(content, False)

    line = violation_line_to_int(violation)
    task = find_task_at_line(data, line) if line > 0 else None
    if task is None:
        idx = violation_task_index(violation)
        if idx is not None:
            task = find_task_by_index(data, idx)
    if task is None:
        return _ApplyResult(content, False)

    applied = fn(task, violation)
    return _ApplyResult(yaml.dumps(data) if applied else content, applied)


class TestL008LocalAction:
    """Tests for fix_local_action L008 transform."""

    def test_string_form(self) -> None:
        """Verifies local_action string form converted to delegate_to + module."""
        content = textwrap.dedent("""\
        - name: Run locally
          local_action: command echo hello
        """)
        result = _apply_node(fix_local_action, content, {"rule_id": "L008", "line": 1})
        assert result.applied is True
        assert "local_action" not in result.content
        assert "delegate_to: localhost" in result.content
        assert "command:" in result.content or "ansible.builtin.command:" in result.content

    def test_dict_form(self) -> None:
        """Verifies local_action dict form converted to delegate_to + module."""
        content = textwrap.dedent("""\
        - name: Run locally
          local_action:
            module: ansible.builtin.debug
            msg: hi
        """)
        result = _apply_node(fix_local_action, content, {"rule_id": "L008", "line": 1})
        assert result.applied is True
        assert "local_action" not in result.content
        assert "delegate_to: localhost" in result.content
        assert "ansible.builtin.debug" in result.content

    def test_no_change_without_local_action(self) -> None:
        """Verifies no change when task has no local_action."""
        content = textwrap.dedent("""\
        - name: Normal task
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_local_action, content, {"rule_id": "L008", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Run locally
          local_action: command whoami
        """)
        r1 = _apply_node(fix_local_action, content, {"rule_id": "L008", "line": 1})
        assert r1.applied is True
        r2 = _apply_node(fix_local_action, r1.content, {"rule_id": "L008", "line": 1})
        assert r2.applied is False


class TestL009EmptyString:
    """Tests for fix_empty_string L009 transform."""

    def test_double_quote_equality(self) -> None:
        """Verifies == '' replaced with | length == 0."""
        content = textwrap.dedent("""\
        - name: Check var
          ansible.builtin.debug:
            msg: empty
          when: myvar == ""
        """)
        result = _apply_node(fix_empty_string, content, {"rule_id": "L009", "line": 1})
        assert result.applied is True
        assert "myvar | length == 0" in result.content

    def test_single_quote_inequality(self) -> None:
        """Verifies != '' replaced with | length > 0."""
        content = textwrap.dedent("""\
        - name: Check var
          ansible.builtin.debug:
            msg: not empty
          when: myvar != ''
        """)
        result = _apply_node(fix_empty_string, content, {"rule_id": "L009", "line": 1})
        assert result.applied is True
        assert "myvar | length > 0" in result.content

    def test_no_change_without_pattern(self) -> None:
        """Verifies no change when when clause has no empty string comparison."""
        content = textwrap.dedent("""\
        - name: Check var
          ansible.builtin.debug:
            msg: ok
          when: myvar is defined
        """)
        result = _apply_node(fix_empty_string, content, {"rule_id": "L009", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: empty
          when: myvar == ""
        """)
        r1 = _apply_node(fix_empty_string, content, {"rule_id": "L009", "line": 1})
        r2 = _apply_node(fix_empty_string, r1.content, {"rule_id": "L009", "line": 1})
        assert r2.applied is False


class TestL011LiteralBool:
    """Tests for fix_literal_bool L011 transform."""

    def test_eq_true(self) -> None:
        """Verifies == true replaced with bare variable."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: enabled == true
        """)
        result = _apply_node(fix_literal_bool, content, {"rule_id": "L011", "line": 1})
        assert result.applied is True
        assert "enabled" in result.content
        assert "== true" not in result.content

    def test_eq_false(self) -> None:
        """Verifies == false replaced with not variable."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: enabled == false
        """)
        result = _apply_node(fix_literal_bool, content, {"rule_id": "L011", "line": 1})
        assert result.applied is True
        assert "not enabled" in result.content

    def test_is_true(self) -> None:
        """Verifies is true replaced with bare variable."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: enabled is true
        """)
        result = _apply_node(fix_literal_bool, content, {"rule_id": "L011", "line": 1})
        assert result.applied is True
        assert "is true" not in result.content

    def test_python_True(self) -> None:
        """Verifies == True (Python) replaced with bare variable."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: enabled == True
        """)
        result = _apply_node(fix_literal_bool, content, {"rule_id": "L011", "line": 1})
        assert result.applied is True

    def test_no_change_without_pattern(self) -> None:
        """Verifies no change when when clause has no literal bool comparison."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: enabled
        """)
        result = _apply_node(fix_literal_bool, content, {"rule_id": "L011", "line": 1})
        assert result.applied is False


class TestL015JinjaWhen:
    """Tests for fix_jinja_when L015 transform."""

    def test_strips_jinja_delimiters(self) -> None:
        """Verifies {{ }} stripped from when clause."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: "{{ my_var }}"
        """)
        result = _apply_node(fix_jinja_when, content, {"rule_id": "L015", "line": 1})
        assert result.applied is True
        assert "{{" not in result.content
        assert "}}" not in result.content
        assert "my_var" in result.content

    def test_no_change_without_jinja(self) -> None:
        """Verifies no change when when clause has no Jinja delimiters."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: my_var is defined
        """)
        result = _apply_node(fix_jinja_when, content, {"rule_id": "L015", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.debug:
            msg: hi
          when: "{{ some_flag }}"
        """)
        r1 = _apply_node(fix_jinja_when, content, {"rule_id": "L015", "line": 1})
        r2 = _apply_node(fix_jinja_when, r1.content, {"rule_id": "L015", "line": 1})
        assert r2.applied is False


class TestL020OctalMode:
    """Tests for fix_octal_mode L020 node transform."""

    @staticmethod
    def _parse_task(yaml_str: str) -> CommentedMap:
        """Parse YAML and return the first task CommentedMap.

        Args:
            yaml_str: Indented YAML task list string.

        Returns:
            First task CommentedMap from the parsed list.
        """
        yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
        data = yaml.load(textwrap.dedent(yaml_str))
        return cast(CommentedMap, data[0])  # type: ignore[index]

    def test_octal_literal_to_string(self) -> None:
        """YAML 1.1 parses 0644 as octal int 420; should become '0644'."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: 0644
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is True
        assert task["ansible.builtin.file"]["mode"] == "0644"

    def test_decimal_int_to_octal_string(self) -> None:
        """Bare 644 is decimal in YAML; digits are all valid octal, treated as intended octal."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: 644
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is True
        assert task["ansible.builtin.file"]["mode"] == "0644"

    def test_no_change_when_already_string(self) -> None:
        """Verifies no change when mode already quoted string."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: "0644"
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is False

    def test_string_without_leading_zero(self) -> None:
        """Verifies string 644 converted to 0644."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: "644"
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is True
        assert task["ansible.builtin.file"]["mode"] == "0644"

    def test_octal_0755(self) -> None:
        """0755 → int 493 → should become '0755'."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: 0755
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is True
        assert task["ansible.builtin.file"]["mode"] == "0755"

    def test_bare_755(self) -> None:
        """Bare 755, all digits valid octal → '0755'."""
        task = self._parse_task("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: 755
        """)
        assert fix_octal_mode(task, {"rule_id": "L020", "line": 1}) is True
        assert task["ansible.builtin.file"]["mode"] == "0755"


class TestL025NameCasing:
    """Tests for fix_name_casing L025 transform."""

    def test_uncased_prefix_does_not_report_a_change(self) -> None:
        """Numbers, punctuation and templates cannot be fixed by uppercasing."""
        for name in ("123 configure", "! configure", "role | 123 configure", "{{ label }}"):
            task = CommentedMap({"name": name})
            assert not fix_name_casing(task, {})
            assert task["name"] == name

    def test_trailing_pipe_matches_policy_fallback(self) -> None:
        """An empty pipe suffix capitalizes the full name as L025 expects."""
        task = CommentedMap({"name": "file | "})
        assert fix_name_casing(task, {})
        assert task["name"] == "File | "

    def test_capitalizes_task_name(self) -> None:
        """Verifies task name capitalized (first letter uppercase)."""
        content = textwrap.dedent("""\
        - name: install packages
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_name_casing, content, {"rule_id": "L025", "line": 1})
        assert result.applied is True
        assert "Install packages" in result.content

    def test_no_change_when_already_uppercase(self) -> None:
        """Verifies no change when name already capitalized."""
        content = textwrap.dedent("""\
        - name: Install packages
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_name_casing, content, {"rule_id": "L025", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: setup network
          ansible.builtin.debug:
            msg: hi
        """)
        r1 = _apply_node(fix_name_casing, content, {"rule_id": "L025", "line": 1})
        r2 = _apply_node(fix_name_casing, r1.content, {"rule_id": "L025", "line": 1})
        assert r2.applied is False


class TestL046FreeForm:
    """Tests for fix_free_form L046 transform."""

    @staticmethod
    def _parse_task(yaml_str: str) -> CommentedMap:
        """Parse YAML and return the first task CommentedMap.

        Args:
            yaml_str: Indented YAML task list string.

        Returns:
            First task CommentedMap from the parsed list.
        """
        yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
        data = yaml.load(textwrap.dedent(yaml_str))
        return cast(CommentedMap, data[0])  # type: ignore[index]

    def test_converts_string_to_dict(self) -> None:
        """Verifies free-form string converted to cmd: dict form."""
        content = textwrap.dedent("""\
        - name: Run it
          ansible.builtin.command: echo hello
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        assert "cmd:" in result.content
        assert "echo hello" in result.content

    def test_no_change_when_already_dict(self) -> None:
        """Verifies no change when command already uses dict form."""
        content = textwrap.dedent("""\
        - name: Run it
          ansible.builtin.command:
            cmd: echo hello
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is False

    def test_no_change_for_non_command_module(self) -> None:
        """Verifies no change for non-command/shell modules."""
        content = textwrap.dedent("""\
        - name: Debug
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is False

    def test_shell_module(self) -> None:
        """Verifies shell module free-form converted to cmd dict."""
        content = textwrap.dedent("""\
        - name: Run shell
          ansible.builtin.shell: cat /etc/hosts | grep localhost
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        assert "cmd:" in result.content

    def test_raw_with_executable(self) -> None:
        """Verifies raw executable= is extracted into nested args for all raw aliases."""
        for module_key in ("raw", "ansible.builtin.raw", "ansible.legacy.raw"):
            content = textwrap.dedent(f"""\
            - name: Run raw
              {module_key}: /script.sh executable=/bin/bash
            """)
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is True
            task = self._parse_task(result.content)
            module_args = task[module_key]
            assert module_args["cmd"] == "/script.sh"
            assert module_args["args"]["executable"] == "/bin/bash"
            assert "args" not in task

    def test_raw_inline_executable(self) -> None:
        """Verifies inline executable= token is removed from the command."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: executable=/bin/bash /script.sh --flag
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh --flag"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_without_executable(self) -> None:
        """Verifies raw free-form without executable= keeps cmd-only shape."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: /script.sh
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh"
        assert "args" not in module_args
        assert "args" not in task

    def test_raw_without_executable_preserves_other_tokens(self) -> None:
        """Verifies non-executable tokens stay in cmd when executable= is absent."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: /script.sh stdin=hello
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh stdin=hello"
        assert "args" not in module_args

    def test_raw_quoted_executable_path(self) -> None:
        """Verifies quoted executable paths are unquoted and backslashes preserved."""
        cases = (
            ('executable="/opt/my tools/bash"', "/opt/my tools/bash"),
            ("executable='/opt/my tools/bash'", "/opt/my tools/bash"),
            ("executable=/opt/my\\ tools/bash", "/opt/my tools/bash"),
            ("executable='C:\\tools\\bash.exe'", "C:\\tools\\bash.exe"),
            ('executable="C:\\tools\\bash.exe"', "C:\\tools\\bash.exe"),
            ('executable="/bin/a\\$b"', "/bin/a\\$b"),
        )
        for token, expected in cases:
            content = textwrap.dedent(f"""\
            - name: Run raw
              ansible.builtin.raw: /script.sh {token}
            """)
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is True
            task = self._parse_task(result.content)
            module_args = task["ansible.builtin.raw"]
            assert module_args["cmd"] == "/script.sh"
            assert module_args["args"]["executable"] == expected

    def test_raw_executable_yaml_unsafe_command(self) -> None:
        """Verifies unsafe command characters remain double-quoted after extraction."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: /script.sh | tee /tmp/out executable=/bin/bash
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        assert 'cmd: "/script.sh | tee /tmp/out"' in result.content
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh | tee /tmp/out"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_quoted_command_executable_not_extracted(self) -> None:
        """Verifies executable= inside a quoted shell argument stays in cmd."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: echo "executable=/bin/bash"
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == 'echo "executable=/bin/bash"'
        assert "args" not in module_args
        assert "args" not in task

    def test_raw_multiline_executable_preserves_newlines(self) -> None:
        """Verifies multiline raw commands keep line separation after extraction."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: |
            echo before
            executable=/bin/bash
            echo after
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo before\necho after\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_inline_executable_after_previous_line_keeps_inline_space(self) -> None:
        """Verifies a prior newline does not turn an inline token separator into a newline."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: |
            echo first
            /script.sh executable=/bin/bash --flag
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo first\n/script.sh --flag\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_trailing_executable_preserves_terminal_newline(self) -> None:
        """Verifies executable on the final block-scalar line keeps trailing newline."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: |
            echo before
            executable=/bin/bash
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo before\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_duplicate_and_empty_executable(self) -> None:
        """Verifies last duplicate token wins and empty executable is extracted."""
        cases = (
            (
                "ansible.builtin.raw: /script.sh executable=/bin/sh executable=/bin/bash",
                "/script.sh",
                "/bin/bash",
            ),
            ("ansible.builtin.raw: echo executable=", "echo", ""),
        )
        for declaration, expected_cmd, expected_executable in cases:
            content = f"- name: Run raw\n  {declaration}\n"
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is True
            task = self._parse_task(result.content)
            module_args = task["ansible.builtin.raw"]
            assert module_args["cmd"] == expected_cmd
            assert module_args["args"]["executable"] == expected_executable

    def test_raw_jinja_executable_not_extracted(self) -> None:
        """Verifies executable= inside Jinja expressions stays in cmd."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: "{% set executable='/bin/bash' %} echo hi"
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "{% set executable='/bin/bash' %} echo hi"
        assert "args" not in module_args
        assert "args" not in task

    def test_raw_templated_executable_value(self) -> None:
        """Verifies Jinja executable values keep their expression intact."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: "executable={{ shell | default('/bin/bash') }} /script.sh"
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh"
        assert module_args["args"]["executable"] == "{{ shell | default('/bin/bash') }}"

    def test_raw_single_quoted_backslash_before_quote(self) -> None:
        """Verifies shell single quotes terminate at the next quote despite backslash."""
        content = "- name: Run raw\n  ansible.builtin.raw: echo 'a\\' executable=/bin/bash\n"
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo 'a\\'"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_executable_adjacent_shell_operator_not_extracted(self) -> None:
        """Verifies operator-adjacent executable= expressions are left in the command."""
        content = "- name: Run raw\n  ansible.builtin.raw: executable=/bin/bash&&echo hi\n"
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "executable=/bin/bash&&echo hi"
        assert "args" not in module_args

    def test_raw_line_continuation_before_executable(self) -> None:
        """Verifies backslash-newline before executable is treated as separation."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: |
            echo foo \\
            executable=/bin/bash
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo foo\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_non_executable_options_stay_in_command(self) -> None:
        """Verifies non-executable option tokens remain part of the command."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: /script.sh warn=false executable=/bin/bash
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh warn=false"
        assert module_args["args"] == {"executable": "/bin/bash"}

    def test_raw_escaped_space_before_executable_preserved(self) -> None:
        """Verifies separator stripping keeps an escaped space before executable=."""
        cases = (
            (
                "- name: Run raw\n  ansible.builtin.raw: printf '%s\\n' foo\\  executable=/bin/bash bar\n",
                "printf '%s\\n' foo\\  bar",
            ),
            (
                "- name: Run raw\n  ansible.builtin.raw: printf '%s\\n' foo\\  executable=/bin/bash\n",
                "printf '%s\\n' foo\\ ",
            ),
        )
        for content, expected_cmd in cases:
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is True
            task = self._parse_task(result.content)
            module_args = task["ansible.builtin.raw"]
            assert module_args["cmd"] == expected_cmd
            assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_escaped_space_before_continuation_preserved(self) -> None:
        """Verifies continuation removal keeps an escaped space in the prefix."""
        content = "- name: Run raw\n  ansible.builtin.raw: |\n    echo foo\\  \\\n    executable=/bin/bash bar\n"
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo foo\\  bar\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_escaped_backslash_before_newline_not_continuation(self) -> None:
        """Verifies an escaped backslash before newline is not a continuation."""
        content = "- name: Run raw\n  ansible.builtin.raw: |\n    echo one\\\\\n    executable=/bin/bash echo two\n"
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo one\\\\\necho two\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_malformed_executable_not_extracted(self) -> None:
        """Verifies malformed executable values leave the task unchanged."""
        cases = (
            "- name: Run raw\n  ansible.builtin.raw: '/script.sh executable=\"/bin/bash'\n",
            '- name: Run raw\n  ansible.builtin.raw: "/script.sh executable=\'/bin/bash"\n',
            '- name: Run raw\n  ansible.builtin.raw: "/script.sh executable={{ shell"\n',
        )
        for content in cases:
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is False
            assert result.content == content

    def test_raw_jinja_dict_braces_in_executable_value(self) -> None:
        """Verifies adjacent dict-closing braces do not end a Jinja expression early."""
        expression = "{{ {'linux': {'path': '/bin/bash'}}['linux']['path'] }}"
        content = f'- name: Run raw\n  ansible.builtin.raw: "executable={expression} /script.sh"\n'
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh"
        assert module_args["args"]["executable"] == expression

    def test_raw_duplicate_executable_with_line_continuation(self) -> None:
        """Verifies duplicate removal re-tokenizes spans after continuation trimming."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: |
            echo executable=/bin/sh\\
             executable=/bin/bash tail
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "echo tail\n"
        assert module_args["args"]["executable"] == "/bin/bash"

    def test_raw_quoted_jinja_executable_preserves_expression(self) -> None:
        """Verifies Jinja inside shell quotes is preserved while quotes are removed."""
        expression = "{{ shell | default('/bin/bash') }}"
        cases = (
            ("executable='" + expression + "'", expression),
            ('executable="' + expression + '"', expression),
        )
        for token, expected in cases:
            content = textwrap.dedent(f"""\
            - name: Run raw
              ansible.builtin.raw: |
                /script.sh {token}
            """)
            result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
            assert result.applied is True
            task = self._parse_task(result.content)
            module_args = task["ansible.builtin.raw"]
            assert module_args["cmd"] == "/script.sh\n"
            assert module_args["args"]["executable"] == expected

    def test_raw_preserves_existing_task_args(self) -> None:
        """Verifies existing task-level args are kept when adding nested executable."""
        content = textwrap.dedent("""\
        - name: Run raw
          ansible.builtin.raw: /script.sh executable=/bin/bash
          args:
            chdir: /tmp
            executable: /bin/sh
        """)
        result = _apply_node(fix_free_form, content, {"rule_id": "L046", "line": 1})
        assert result.applied is True
        task = self._parse_task(result.content)
        module_args = task["ansible.builtin.raw"]
        assert module_args["cmd"] == "/script.sh"
        assert module_args["args"]["executable"] == "/bin/bash"
        assert task["args"]["chdir"] == "/tmp"
        assert task["args"]["executable"] == "/bin/sh"


class TestL043BareVars:
    """Tests for fix_bare_vars L043 transform."""

    def test_wraps_bare_var_in_with_items(self) -> None:
        """Verifies bare var in with_items wrapped in {{ }}."""
        content = textwrap.dedent("""\
        - name: Loop
          ansible.builtin.debug:
            msg: "{{ item }}"
          with_items: packages
        """)
        result = _apply_node(fix_bare_vars, content, {"rule_id": "L043", "line": 1})
        assert result.applied is True
        assert "{{ packages }}" in result.content

    def test_no_change_when_already_jinja(self) -> None:
        """Verifies no change when with_items already uses Jinja."""
        content = textwrap.dedent("""\
        - name: Loop
          ansible.builtin.debug:
            msg: "{{ item }}"
          with_items: "{{ packages }}"
        """)
        result = _apply_node(fix_bare_vars, content, {"rule_id": "L043", "line": 1})
        assert result.applied is False

    def test_no_change_without_loop(self) -> None:
        """Verifies no change when task has no loop."""
        content = textwrap.dedent("""\
        - name: Simple
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_bare_vars, content, {"rule_id": "L043", "line": 1})
        assert result.applied is False


class TestL084SubtaskPrefix:
    """Tests for fix_subtask_prefix L084 transform."""

    def test_adds_filename_prefix(self) -> None:
        """Verifies filename stem is prepended as prefix."""
        content = textwrap.dedent("""\
        - name: Validate SSL certificate credentials
          ansible.builtin.assert:
            that:
              - ssl_cert_content is defined
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "ansible/roles/nginx_multisite/tasks/validate_credentials.yml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is True
        assert "validate_credentials | Validate SSL certificate credentials" in result.content

    def test_no_change_when_already_prefixed(self) -> None:
        """Verifies no change when name already has a pipe prefix."""
        content = textwrap.dedent("""\
        - name: validate_credentials | Validate SSL certificate credentials
          ansible.builtin.assert:
            that:
              - ssl_cert_content is defined
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "ansible/roles/nginx_multisite/tasks/validate_credentials.yml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is False

    def test_no_change_without_file(self) -> None:
        """Verifies no change when violation has no file path."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx
        """)
        violation: ViolationDict = {"rule_id": "L084", "line": 1, "file": ""}
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is False

    def test_no_change_for_main_yml(self) -> None:
        """Verifies no change when file is main.yml."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "ansible/roles/web/tasks/main.yml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "project/roles/web/tasks/install.yml",
        }
        r1 = _apply_node(fix_subtask_prefix, content, violation)
        assert r1.applied is True
        assert "install | Install nginx" in r1.content
        r2 = _apply_node(fix_subtask_prefix, r1.content, violation)
        assert r2.applied is False

    def test_replaces_wrong_prefix(self) -> None:
        """Legacy 'sub | ...' name gets the prefix replaced, not stacked."""
        content = textwrap.dedent("""\
        - name: sub | Install nginx
          ansible.builtin.apt:
            name: nginx
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "project/roles/web/tasks/install.yml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is True
        assert "install | Install nginx" in result.content
        assert "sub" not in result.content

    def test_replaces_wrong_prefix_preserves_description(self) -> None:
        """Wrong prefix is replaced while full description is preserved."""
        content = textwrap.dedent("""\
        - name: setup | Configure app for production
          ansible.builtin.template:
            src: app.conf.j2
            dest: /etc/app.conf
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "project/roles/myapp/tasks/configure.yml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is True
        assert "configure | Configure app for production" in result.content

    def test_no_change_for_main_yaml(self) -> None:
        """Verifies no change when file is main.yaml (not just main.yml)."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx
        """)
        violation: ViolationDict = {
            "rule_id": "L084",
            "line": 1,
            "file": "ansible/roles/web/tasks/main.yaml",
        }
        result = _apply_node(fix_subtask_prefix, content, violation)
        assert result.applied is False


class TestL013ChangedWhen:
    """Tests for fix_changed_when L013 transform."""

    def test_adds_changed_when(self) -> None:
        """Verifies changed_when added to command without creates."""
        content = textwrap.dedent("""\
        - name: Check version
          ansible.builtin.command: python --version
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is True
        assert "changed_when:" in result.content

    def test_no_change_when_creates_present(self) -> None:
        """Verifies no change when command has creates parameter."""
        content = textwrap.dedent("""\
        - name: Create file
          ansible.builtin.command:
            cmd: touch /tmp/foo
            creates: /tmp/foo
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is False

    def test_no_change_when_already_set(self) -> None:
        """Verifies no change when changed_when already present."""
        content = textwrap.dedent("""\
        - name: Check
          ansible.builtin.command: echo test
          changed_when: false
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is False

    def test_no_change_for_non_command_module(self) -> None:
        """Verifies no change for non-command modules."""
        content = textwrap.dedent("""\
        - name: Debug
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is False

    def test_no_change_when_notify_present(self) -> None:
        """Verifies handler-notifying tasks are not forced to changed_when: false."""
        content = textwrap.dedent("""\
        - name: Update config
          ansible.builtin.command: /usr/local/bin/update-config
          notify: restart service
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is False
        assert "changed_when" not in result.content

    async def test_no_change_when_enclosing_block_notifies(self) -> None:
        """Verifies inherited block-level notify blocks changed_when: false."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        block = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.BLOCK),
            notify=["restart service"],
            yaml_lines="- name: Block\n  block: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]/block[0]", node_type=NodeType.TASK),
            yaml_lines="- name: Check\n  ansible.builtin.command: echo test\n",
        )
        graph.add_node(block)
        graph.add_node(task)
        graph.add_edge(block.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_changed_when, {"rule_id": "L013", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "changed_when" not in task.yaml_lines

    def test_no_change_when_freeform_creates_present(self) -> None:
        """Verifies free-form creates is recognized by the guard."""
        content = textwrap.dedent("""\
        - name: Create once
          ansible.builtin.command: touch /tmp/foo creates=/tmp/foo
        """)
        result = _apply_node(fix_changed_when, content, {"rule_id": "L013", "line": 1})
        assert result.applied is False

    async def test_no_change_when_imported_task_inherits_block_notify(self) -> None:
        """Verifies inherited notify crosses import_tasks into imported files."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        block = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.BLOCK),
            notify=["restart service"],
            yaml_lines="- name: Block\n  block: []\n",
        )
        import_task = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]/block[0]", node_type=NodeType.TASK),
            module="ansible.builtin.import_tasks",
            yaml_lines="- name: Import\n  ansible.builtin.import_tasks: imported.yml\n",
        )
        imported_file = ContentNode(
            identity=NodeIdentity(path="tasks.yml/imported.yml", node_type=NodeType.TASKFILE),
            yaml_lines="- name: Check\n  ansible.builtin.command: echo test\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="tasks.yml/imported.yml/tasks[0]", node_type=NodeType.TASK),
            yaml_lines="- name: Check\n  ansible.builtin.command: echo test\n",
        )
        graph.add_node(block)
        graph.add_node(import_task)
        graph.add_node(imported_file)
        graph.add_node(task)
        graph.add_edge(block.node_id, import_task.node_id, EdgeType.CONTAINS)
        graph.add_edge(import_task.node_id, imported_file.node_id, EdgeType.IMPORT)
        graph.add_edge(imported_file.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_changed_when, {"rule_id": "L013", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "changed_when" not in task.yaml_lines


class TestL018Become:
    """Tests for fix_become L018 transform."""

    def test_adds_become(self) -> None:
        """Verifies become: true added when become_user present without become."""
        content = textwrap.dedent("""\
        - name: Switch user
          ansible.builtin.command: whoami
          become_user: postgres
        """)
        result = _apply_node(fix_become, content, {"rule_id": "L018", "line": 1})
        assert result.applied is True
        assert "become: true" in result.content or "become: True" in result.content

    def test_no_change_when_become_present(self) -> None:
        """Verifies no change when become already set."""
        content = textwrap.dedent("""\
        - name: Switch user
          ansible.builtin.command: whoami
          become: true
          become_user: postgres
        """)
        result = _apply_node(fix_become, content, {"rule_id": "L018", "line": 1})
        assert result.applied is False

    def test_no_change_without_become_user(self) -> None:
        """Verifies no change when become_user not present."""
        content = textwrap.dedent("""\
        - name: Normal
          ansible.builtin.debug:
            msg: hi
        """)
        result = _apply_node(fix_become, content, {"rule_id": "L018", "line": 1})
        assert result.applied is False

    def test_become_inserted_after_become_user(self) -> None:
        """Verifies become inserted immediately after become_user line."""
        content = textwrap.dedent("""\
        - name: Switch user
          ansible.builtin.command: whoami
          become_user: postgres
        """)
        result = _apply_node(fix_become, content, {"rule_id": "L018", "line": 1})
        assert result.applied is True
        lines = result.content.splitlines()
        bu_line = next(i for i, line in enumerate(lines) if "become_user" in line)
        b_line = next(i for i, line in enumerate(lines) if line.strip().startswith("become:"))
        assert b_line == bu_line + 1


class TestL047NoLog:
    """Tests for fix_no_log L047 transform."""

    def test_adds_no_log_to_task_with_password(self) -> None:
        """Verifies no_log: true added to task with a password-like parameter."""
        content = textwrap.dedent("""\
        - name: Create database user
          community.mysql.mysql_user:
            name: app
            password: "{{ db_password }}"
        """)
        result = _apply_node(fix_no_log, content, {"rule_id": "L047", "line": 1})
        assert result.applied is True
        assert "no_log: true" in result.content or "no_log: True" in result.content
        lines = result.content.splitlines()
        password_line = next(i for i, line in enumerate(lines) if "password:" in line)
        no_log_line = next(i for i, line in enumerate(lines) if "no_log:" in line)
        assert no_log_line > password_line

    def test_adds_no_log_to_handler(self) -> None:
        """Verifies no_log: true added to a handler with a password-like parameter."""
        content = textwrap.dedent("""\
        - name: Configure app
          hosts: all
          handlers:
            - name: Create user
              ansible.builtin.user:
                name: app
                password: "{{ user_password }}"
        """)
        result = _apply_node(fix_no_log, content, {"rule_id": "L047", "line": 4})
        assert result.applied is True
        assert "no_log: true" in result.content or "no_log: True" in result.content

    def test_idempotent(self) -> None:
        """Verifies second run is a no-op when no_log is already true."""
        content = textwrap.dedent("""\
        - name: Create database user
          community.mysql.mysql_user:
            name: app
            password: "{{ db_password }}"
        """)
        first = _apply_node(fix_no_log, content, {"rule_id": "L047", "line": 1})
        assert first.applied is True
        second = _apply_node(fix_no_log, first.content, {"rule_id": "L047", "line": 1})
        assert second.applied is False
        assert second.content == first.content

    def test_replaces_no_log_false(self) -> None:
        """Verifies existing no_log: false is changed to true."""
        content = textwrap.dedent("""\
        - name: Create database user
          community.mysql.mysql_user:
            name: app
            password: "{{ db_password }}"
          no_log: false
        """)
        result = _apply_node(fix_no_log, content, {"rule_id": "L047", "line": 1})
        assert result.applied is True
        assert "no_log: true" in result.content or "no_log: True" in result.content

    def test_replaces_non_boolean_no_log(self) -> None:
        """Verifies non-literal no_log values are replaced with true."""
        content = textwrap.dedent("""\
        - name: Create database user
          community.mysql.mysql_user:
            name: app
            password: "{{ db_password }}"
          no_log: "{{ hide_logs }}"
        """)
        result = _apply_node(fix_no_log, content, {"rule_id": "L047", "line": 1})
        assert result.applied is True
        assert "no_log: true" in result.content or "no_log: True" in result.content


class TestL022Pipefail:
    """Tests for fix_pipefail L022 transform."""

    def test_prepends_pipefail_string_form(self) -> None:
        """Verifies set -o pipefail && prepended to string form shell cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: cat /var/log/syslog | grep error
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.shell: set -o pipefail && cat /var/log/syslog | grep error" in result.content

    def test_prepends_pipefail_dict_form(self) -> None:
        """Verifies set -o pipefail && prepended to dict form shell cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell:
            cmd: cat /var/log/syslog | grep error
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "cmd: set -o pipefail && cat /var/log/syslog | grep error" in result.content

    def test_no_change_without_pipe(self) -> None:
        """Verifies no change when shell command has no pipe."""
        content = textwrap.dedent("""\
        - name: Simple
          ansible.builtin.shell: echo hello
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_already_set(self) -> None:
        """Verifies no change when pipefail already in cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: set -o pipefail && cat /var/log/syslog | grep error
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_pipe_is_quoted(self) -> None:
        """Verifies pipes inside quoted strings are not treated as pipelines."""
        content = textwrap.dedent("""\
        - name: Quote pipe
          ansible.builtin.shell: echo "a | b" && grep 'foo|bar' file
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_logical_or(self) -> None:
        """Verifies shell || is not treated as a pipeline operator."""
        content = textwrap.dedent("""\
        - name: Fallback
          ansible.builtin.shell: test -f a || echo missing
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_jinja_filter_pipe(self) -> None:
        """Verifies Jinja filter pipes are not treated as shell pipelines."""
        content = textwrap.dedent("""\
        - name: Render value
          ansible.builtin.shell: 'echo {{ value | quote }}'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_pipefail_only_mentioned(self) -> None:
        """Verifies a mere mention of pipefail does not mean it is configured."""
        content = textwrap.dedent("""\
        - name: Mention pipefail
          ansible.builtin.shell: echo pipefail | cat
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_quoted_pipefail_mention_has_real_pipe(self) -> None:
        """Verifies quoted pipefail mention does not count as configured."""
        content = textwrap.dedent("""\
        - name: Quiet mention
          ansible.builtin.shell: echo "set -o pipefail" | cat
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail && echo" in result.content

    def test_no_change_when_combined_set_pipefail_present(self) -> None:
        """Verifies combined shell option forms are recognized as configured."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: set -euo pipefail; cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_valid_executable_and_cmd_set_pipefail(self) -> None:
        """Verifies a runnable absolute shell path with command-level pipefail."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell:
            cmd: set -o pipefail; cat log | grep err
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "cmd: set -o pipefail; cat log | grep err" in result.content

    def test_no_change_without_compatible_executable(self) -> None:
        """Verifies transform skips when shell compatibility is unknown."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: cat log | grep err
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_unsupported_executable(self) -> None:
        """Verifies transform skips shells without pipefail support."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell:
            cmd: cat log | grep err
            executable: /bin/sh
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_double_quoted_command_substitution(self) -> None:
        """Verifies pipelines inside double-quoted command substitution count."""
        content = textwrap.dedent("""\
        - name: Subshell pipe
          ansible.builtin.shell: echo "$(cat log | grep err)"
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_escaped_pipe_or_comment_pipe(self) -> None:
        """Verifies escaped pipes and pipes in comments are ignored."""
        content = textwrap.dedent("""\
        - name: Literal pipe
          ansible.builtin.shell: echo foo \\| bar # not a | pipeline
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_multiline_jinja_block(self) -> None:
        """Verifies multiline Jinja blocks are stripped before pipe detection."""
        content = textwrap.dedent("""\
        - name: Jinja block
          ansible.builtin.shell: |
            echo {{ value
              | quote }}
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_multiple_set_options(self) -> None:
        """Verifies forms like set -o errexit -o pipefail are recognized."""
        content = textwrap.dedent("""\
        - name: Multiple options
          ansible.builtin.shell: set -o errexit -o pipefail; cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_pipefail_inside_conditional(self) -> None:
        """Verifies a conditional set is not assumed to protect a later pipeline."""
        content = textwrap.dedent("""\
        - name: Conditional pipefail
          ansible.builtin.shell: if true; then set -o pipefail; fi; cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_comes_after_pipeline(self) -> None:
        """Verifies ordering: a later set does not protect an earlier pipeline."""
        content = textwrap.dedent("""\
        - name: Late pipefail
          ansible.builtin.shell: cat log | grep err; set -o pipefail
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_is_conditionally_executed(self) -> None:
        """Verifies a set behind && does not count as configured."""
        content = textwrap.dedent("""\
        - name: Conditional set
          ansible.builtin.shell: false && set -o pipefail; cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_is_only_in_subshell(self) -> None:
        """Verifies a subshell-local set does not protect an outer pipeline."""
        content = textwrap.dedent("""\
        - name: Subshell set
          ansible.builtin.shell: (set -o pipefail; true); cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_subshell_sets_pipefail_for_its_pipeline(self) -> None:
        """Verifies a subshell-local set protects its own pipeline."""
        content = textwrap.dedent("""\
        - name: Protected subshell
          ansible.builtin.shell: (set -o pipefail; cat log | grep err)
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_substitution_precedes_late_pipefail(self) -> None:
        """Verifies a late set does not retroactively protect a substitution."""
        content = textwrap.dedent("""\
        - name: Late set after substitution
          ansible.builtin.shell: 'echo "$(cat log | grep err)"; set -o pipefail'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_early_pipefail_protects_substitution(self) -> None:
        """Verifies an earlier outer set is inherited by substitutions."""
        content = textwrap.dedent("""\
        - name: Early set before substitution
          ansible.builtin.shell: 'set -o pipefail; echo "$(cat log | grep err)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_apostrophe_is_inside_double_quotes(self) -> None:
        """Verifies an apostrophe does not mask a real pipeline."""
        content = textwrap.dedent("""\
        - name: Apostrophe in quotes
          ansible.builtin.shell: 'echo "don''t" | grep x'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_comment_contains_apostrophe(self) -> None:
        """Verifies an apostrophe in a comment does not hide the next line."""
        content = textwrap.dedent("""\
        - name: Comment apostrophe
          ansible.builtin.shell: |
            # don't fail
            cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_quoted_paren_substitution(self) -> None:
        """Verifies a quoted close paren does not split a substitution."""
        content = textwrap.dedent("""\
        - name: Quoted paren
          ansible.builtin.shell: 'echo $(echo ") | cat")'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_hash_follows_escaped_space(self) -> None:
        """Verifies an escaped space does not turn a literal hash into a comment."""
        content = textwrap.dedent("""\
        - name: Escaped space hash
          ansible.builtin.shell: 'echo a\\ # b | cat'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_extglob_pipe(self) -> None:
        """Verifies an extglob alternation is not treated as a pipeline."""
        content = textwrap.dedent("""\
        - name: Extglob pattern
          ansible.builtin.shell: 'echo ${var//@(a|b)/x}'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_parens_inside_quotes(self) -> None:
        """Verifies quoted parentheses do not open a subshell scope."""
        content = textwrap.dedent("""\
        - name: Quoted parens
          ansible.builtin.shell: 'echo "(a | b)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_nested_substitution_in_quotes(self) -> None:
        """Verifies nested substitutions keep the enclosing pipeline visible."""
        content = textwrap.dedent("""\
        - name: Nested substitution
          ansible.builtin.shell: 'echo "$(cat $(printf f) | grep x)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_protected_nested_substitution(self) -> None:
        """Verifies enclosing substitution pipefail protects nested pipelines."""
        content = textwrap.dedent("""\
        - name: Protected nested substitution
          ansible.builtin.shell: 'echo "$(set -o pipefail; echo $(a | b))"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_set_is_part_of_same_pipeline(self) -> None:
        """Verifies a set command feeding the pipeline does not protect it."""
        content = textwrap.dedent("""\
        - name: Set in pipeline
          ansible.builtin.shell: 'set -o pipefail | cat f'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_later_set_is_part_of_same_pipeline(self) -> None:
        """Verifies a set in a pipeline after another command does not protect it."""
        content = textwrap.dedent("""\
        - name: Set in later pipeline
          ansible.builtin.shell: 'true; set -o pipefail | cat f'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_comment_follows_escaped_newline(self) -> None:
        """Verifies line continuation does not turn a literal hash into a comment."""
        content = textwrap.dedent("""\
        - name: Escaped newline comment
          ansible.builtin.shell: |
            echo a\\
            # b | cat
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_is_only_in_function_definition(self) -> None:
        """Verifies a function body does not protect a later pipeline."""
        content = textwrap.dedent("""\
        - name: Function definition
          ansible.builtin.shell: 'f() { set -o pipefail; }; cat f | grep x'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_is_only_in_case_branch(self) -> None:
        """Verifies a case branch does not protect a later pipeline."""
        content = textwrap.dedent("""\
        - name: Case branch
          ansible.builtin.shell: 'case $x in a) echo hi; set -o pipefail;; esac; cat f | grep x'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_nested_arithmetic_or(self) -> None:
        """Verifies nested arithmetic parentheses are masked."""
        content = textwrap.dedent("""\
        - name: Nested arithmetic
          ansible.builtin.shell: 'echo $(( ((a|b)) ))'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_multiline_conditional_pipefail(self) -> None:
        """Verifies multi-line if blocks do not protect later pipelines."""
        content = textwrap.dedent("""\
        - name: Multiline conditional
          ansible.builtin.shell: |
            if false; then
              echo skip
              set -o pipefail
            fi
            cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_for_multiline_case_branch_pipefail(self) -> None:
        """Verifies multi-line case branches do not protect later pipelines."""
        content = textwrap.dedent("""\
        - name: Multiline case
          ansible.builtin.shell: |
            case "$x" in
              a)
                set -o pipefail
                ;;
            esac
            cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_arithmetic_in_double_quotes(self) -> None:
        """Verifies arithmetic inside double quotes is not a substitution pipeline."""
        content = textwrap.dedent("""\
        - name: Quoted arithmetic
          ansible.builtin.shell: 'echo "$(( 1 | 2 ))"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_escaped_substitution_in_double_quotes(self) -> None:
        """Verifies escaped substitutions inside double quotes stay literal."""
        content = textwrap.dedent("""\
        - name: Escaped substitution
          ansible.builtin.shell: 'echo "\\$(cat log | grep err)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_escaped_backticks_in_double_quotes(self) -> None:
        """Verifies escaped backticks inside double quotes stay literal."""
        content = textwrap.dedent("""\
        - name: Escaped backticks
          ansible.builtin.shell: 'echo "\\`cat log | grep err\\`"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_comment_line_ends_with_backslash(self) -> None:
        """Verifies a trailing backslash comment ends at the newline."""
        content = textwrap.dedent("""\
        - name: Comment trailing slash
          ansible.builtin.shell: |
            # note \\
            cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_escaped_arithmetic(self) -> None:
        """Verifies escaped arithmetic expansion stays literal."""
        content = textwrap.dedent("""\
        - name: Escaped arithmetic
          ansible.builtin.shell: 'echo "\\$((a|b))"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_jinja_conditional_pipeline(self) -> None:
        """Verifies Jinja control flow skips the automatic shell prefix rewrite."""
        content = textwrap.dedent("""\
        - name: Conditional render
          ansible.builtin.shell: '{% if enabled %}false | true{% else %}# skip{% endif %}'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_pipeline_after_pipefail_disable(self) -> None:
        """Verifies a prefix-only fix is skipped when set +o can disable it."""
        content = textwrap.dedent("""\
        - name: Disabled pipefail
          ansible.builtin.shell: set -o pipefail; true | cat; set +o pipefail; false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_dict_pipeline_after_pipefail_disable(self) -> None:
        """Verifies dict rewrites also skip when set +o can disable the prefix."""
        content = textwrap.dedent("""\
        - name: Disabled pipefail dict
          ansible.builtin.shell:
            cmd: set -o pipefail; true | cat; set +o pipefail; false | true
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_set_follows_continued_and(self) -> None:
        """Verifies a set after a continued && does not count as unconditional."""
        content = textwrap.dedent("""\
        - name: Continued conditional
          ansible.builtin.shell: |
            false &&
            set -o pipefail;
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_pipefail_disabled_in_substitution(self) -> None:
        """Verifies a disable inside a substitution blocks prefix-only fixes."""
        content = textwrap.dedent("""\
        - name: Disabled in substitution
          ansible.builtin.shell: 'set -o pipefail; echo "$(set +o pipefail; cat log | grep err)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_quoted_pipefail_disable(self) -> None:
        """Verifies a quoted pipefail disable still blocks the rewrite."""
        content = textwrap.dedent("""\
        - name: Quoted disable
          ansible.builtin.shell: 'set +o "pipefail"; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_quoted_pipefail_enable(self) -> None:
        """Verifies a quoted pipefail enable still counts as configured."""
        content = textwrap.dedent("""\
        - name: Quoted enable
          ansible.builtin.shell: 'set -o "pipefail"; cat log | grep err'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_after_set_end_of_options_marker(self) -> None:
        """Verifies -- stops option recognition before -o pipefail."""
        content = textwrap.dedent("""\
        - name: End of options
          ansible.builtin.shell: 'set -- -o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail && set -- -o pipefail; false | true" in result.content

    def test_prepends_when_heredoc_body_sets_pipefail(self) -> None:
        """Verifies here-document bodies cannot authorize pipefail protection."""
        content = textwrap.dedent("""\
        - name: Heredoc set
          ansible.builtin.shell: |
            cat <<'EOF'
            set -o pipefail
            EOF
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_pipeline_inside_heredoc_body(self) -> None:
        """Verifies literal pipeline text inside a here-document body is ignored."""
        content = textwrap.dedent("""\
        - name: Heredoc pipe
          ansible.builtin.shell: |
            cat <<'EOF'
            false | true
            EOF
            echo ok
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_jinja_branch_pipefail_enable(self) -> None:
        """Verifies a conditional Jinja enable cannot protect a pipeline."""
        content = textwrap.dedent("""\
        - name: Jinja branch enable
          ansible.builtin.shell: '{% if enable_pipefail %}set -o pipefail;{% endif %} false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_background_pipeline(self) -> None:
        """Verifies a prefix-only rewrite is skipped with a background operator."""
        content = textwrap.dedent("""\
        - name: Background pipeline
          ansible.builtin.shell: 'true | cat & wait; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert configures_pipefail("set -o pipefail & wait; false | true") is False
        assert configures_pipefail("set -o pipefail; false | true") is True

    def test_no_change_for_here_string(self) -> None:
        """Verifies <<< is not misparsed as the start of a here-document."""
        content = textwrap.dedent("""\
        - name: Here string
          ansible.builtin.shell: |
            cat <<<EOF
            false | true
            true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_jinja_interpolation_command(self) -> None:
        """Verifies shell-producing Jinja interpolation skips automatic rewrite."""
        content = textwrap.dedent("""\
        - name: Jinja interpolation
          ansible.builtin.shell: '{{ preamble }} false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_conditional_pipefail_disable(self) -> None:
        """Verifies a reachable conditional disable skips prefix-only rewrite."""
        content = textwrap.dedent("""\
        - name: Conditional disable
          ansible.builtin.shell: 'set -o pipefail; true && set +o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_mixed_quoted_pipefail_disable(self) -> None:
        """Verifies mixed quoted option words are resolved before guard checks."""
        content = textwrap.dedent("""\
        - name: Mixed quoted disable
          ansible.builtin.shell: 'set -o pipefail; set +o pipe"fail"; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_conditional_pipefail_enable(self) -> None:
        """Verifies a conditional enable is not credited as guaranteed protection."""
        content = textwrap.dedent("""\
        - name: Conditional enable
          ansible.builtin.shell: 'test -f /tmp/enable-pipefail && set -o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_pipefail_enable_follows_logical_or(self) -> None:
        """Verifies a skipped enable after || does not protect a later pipeline."""
        content = textwrap.dedent("""\
        - name: Logical or enable
          ansible.builtin.shell: |
            true ||
            set -o pipefail;
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_eval_pipefail_disable(self) -> None:
        """Verifies an eval that may disable pipefail blocks the string rewrite."""
        content = textwrap.dedent("""\
        - name: Eval disable
          ansible.builtin.shell: |
            eval 'set +o pipefail'
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_no_change_for_dict_eval_pipefail_disable(self) -> None:
        """Verifies an eval that may disable pipefail blocks the mapping rewrite."""
        content = textwrap.dedent("""\
        - name: Eval disable dict
          ansible.builtin.shell:
            cmd: |
              eval 'set +o pipefail'
              false | true
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_no_change_for_pipefail_disable_in_branch(self) -> None:
        """Verifies a branch disable invalidates an earlier enable."""
        content = textwrap.dedent("""\
        - name: Branch disable
          ansible.builtin.shell: 'set -o pipefail; if true; then set +o pipefail; fi; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_jinja_only_command(self) -> None:
        """Verifies uninspectable Jinja-only shell commands are left unchanged.

        The interpolation plus literal-pipeline case is a positive control that
        would have been rewritten before the Jinja guard was added.
        """
        for command in ("{{ pipeline_cmd }}", "{{ preamble }} false | true"):
            content = textwrap.dedent(f"""\
            - name: Rendered command
              ansible.builtin.shell: '{command}'
              args:
                executable: /bin/bash
            """)
            result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
            assert result.applied is False

    def test_no_change_when_substitution_sets_local_pipefail(self) -> None:
        """Verifies scope-local pipefail protects the substitution pipeline."""
        content = textwrap.dedent("""\
        - name: Protected subshell
          ansible.builtin.shell: 'echo "$(set -o pipefail; cat log | grep err)"'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_inner_pipefail_does_not_protect_outer_pipe(self) -> None:
        """Verifies local substitution pipefail does not cover an outer pipeline."""
        content = textwrap.dedent("""\
        - name: Mixed scopes
          ansible.builtin.shell: 'echo "$(set -o pipefail; cat log | grep err)" | wc -l'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_substitution_logical_or(self) -> None:
        """Verifies || inside a substitution is not treated as a pipeline."""
        content = textwrap.dedent("""\
        - name: Subshell logical or
          ansible.builtin.shell: 'x=$(foo || true)'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_commented_substitution(self) -> None:
        """Verifies substitutions inside shell comments are ignored."""
        content = textwrap.dedent("""\
        - name: Commented pipe
          ansible.builtin.shell: 'echo ok # $(a | b)'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_arithmetic_or(self) -> None:
        """Verifies arithmetic bitwise-or is not treated as a pipeline."""
        content = textwrap.dedent("""\
        - name: Arithmetic or
          ansible.builtin.shell: 'echo $((a|b))'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_after_parameter_length_expansion(self) -> None:
        """Verifies ${#var} length expansions do not start a comment."""
        content = textwrap.dedent("""\
        - name: Array length
          ansible.builtin.shell: 'echo ${#arr[@]} | wc -l'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_hash_is_inside_quotes(self) -> None:
        """Verifies a quoted hash does not hide a following real pipeline."""
        content = textwrap.dedent("""\
        - name: Quoted hash
          ansible.builtin.shell: 'echo "a # b" | cat'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_for_backtick_pipeline(self) -> None:
        """Verifies pipelines inside backticks are inspected."""
        content = textwrap.dedent("""\
        - name: Backtick pipe
          ansible.builtin.shell: 'echo `cat log | grep err`'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_backtick_sets_local_pipefail(self) -> None:
        """Verifies scope-local pipefail protects a backtick pipeline."""
        content = textwrap.dedent("""\
        - name: Protected backticks
          ansible.builtin.shell: 'echo `set -o pipefail; cat log | grep err`'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Grep
          ansible.builtin.shell: cat log | grep err
          args:
            executable: /bin/bash
        """)
        r1 = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        r2 = _apply_node(fix_pipefail, r1.content, {"rule_id": "L022", "line": 1})
        assert r1.applied is True
        assert "ansible.builtin.shell: set -o pipefail && cat log | grep err" in r1.content
        assert r2.applied is False

    def test_prepends_when_executable_has_pipefail_flag(self) -> None:
        """Verifies executable options do not count as configured pipefail."""
        content = textwrap.dedent("""\
        - name: Executable flag
          ansible.builtin.shell:
            cmd: cat log | grep err
            executable: /bin/bash -o pipefail
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail && cat log | grep err" in result.content

    def test_prepends_for_unquoted_heredoc_substitution_pipeline(self) -> None:
        """Verifies executable substitutions in unquoted heredocs are inspected."""
        content = textwrap.dedent("""\
        - name: Unquoted heredoc substitution
          ansible.builtin.shell: |
            cat <<EOF
            $(false | true)
            EOF
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_quoted_heredoc_substitution_text(self) -> None:
        """Verifies quoted heredoc bodies keep substitutions literal."""
        content = textwrap.dedent("""\
        - name: Quoted heredoc substitution
          ansible.builtin.shell: |
            cat <<'EOF'
            $(false | true)
            EOF
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_enabling_function_is_called(self) -> None:
        """Verifies an invoked function that sets pipefail protects the pipeline."""
        content = textwrap.dedent("""\
        - name: Called enable function
          ansible.builtin.shell: 'f() { set -o pipefail; }; f; cat f | grep x'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_brace_group_enable(self) -> None:
        """Verifies a brace group enabling pipefail applies to the current shell."""
        content = textwrap.dedent("""\
        - name: Brace group enable
          ansible.builtin.shell: '{ set -o pipefail; }; cat f | grep x'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_for_pipe_in_parameter_expansion(self) -> None:
        """Verifies a pipe inside parameter expansion is not a shell pipeline."""
        content = textwrap.dedent("""\
        - name: Parameter expansion pattern
          ansible.builtin.shell: 'echo ${x//a|b/x}'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_real_pipeline_after_parameter_expansion(self) -> None:
        """Verifies a genuine pipeline after parameter expansion is still fixed."""
        content = textwrap.dedent("""\
        - name: Parameter expansion then pipe
          ansible.builtin.shell: 'echo ${x//a|b/x} | cat'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_quoted_punctuated_heredoc(self) -> None:
        """Verifies punctuation in heredoc delimiters is matched literally."""
        content = textwrap.dedent("""\
        - name: Punctuated heredoc
          ansible.builtin.shell: |
            cat <<'EOF.FOO'
            false | true
            EOF.FOO
            echo ok
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_after_punctuated_heredoc_body(self) -> None:
        """Verifies a punctuated heredoc body cannot authorize pipefail."""
        content = textwrap.dedent("""\
        - name: Punctuated heredoc set
          ansible.builtin.shell: |
            cat <<EOF.FOO
            set -o pipefail
            EOF.FOO
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_source_can_disable_pipefail(self) -> None:
        """Verifies sourced shell code blocks string-form rewrites."""
        content = textwrap.dedent("""\
        - name: Source disable
          ansible.builtin.shell: |
            source /dev/stdin <<'EOF'
            set +o pipefail
            EOF
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_no_change_when_dict_source_can_disable_pipefail(self) -> None:
        """Verifies sourced shell code blocks mapping-form rewrites."""
        content = textwrap.dedent("""\
        - name: Source disable dict
          ansible.builtin.shell:
            cmd: |
              . /tmp/disable-pipefail.sh
              false | true
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_no_change_when_inline_executable_overrides_args(self) -> None:
        """Verifies free-form inline executable takes precedence over args."""
        content = textwrap.dedent("""\
        - name: Conflicting shell
          ansible.builtin.shell: false | true executable=/bin/dash
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_inline_executable_is_compatible(self) -> None:
        """Verifies inline executable supports pipefail despite args default."""
        content = textwrap.dedent("""\
        - name: Inline bash
          ansible.builtin.shell: false | true executable=/bin/bash
          args:
            executable: /bin/dash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_case_pattern_alternation(self) -> None:
        """Verifies case pattern pipes are not treated as pipelines."""
        content = textwrap.dedent("""\
        - name: Case alternation
          ansible.builtin.shell: |
            case x in x|y) printf '%s\\n' "$SHELLOPTS";; esac
          args:
            executable: /bin/bash
        """)
        yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
        parsed = yaml.load(content)
        assert find_task_at_line(parsed, 1) is not None
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "printf '%s\\n' \"$SHELLOPTS\";; esac" in result.content

    def test_prepends_for_pipeline_inside_case_branch(self) -> None:
        """Verifies real pipelines inside case branches remain detectable."""
        content = textwrap.dedent("""\
        - name: Case branch pipe
          ansible.builtin.shell: |
            case x in x) false | true;; y|z) echo ok;; esac
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_brace_group_is_pipeline_stage(self) -> None:
        """Verifies stage-local pipefail does not protect pipelines."""
        content = textwrap.dedent("""\
        - name: Stage brace group
          ansible.builtin.shell: '{ set -o pipefail; :; } | cat; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_set_option_follows_positional_argument(self) -> None:
        """Verifies set stops parsing options at positional arguments."""
        content = textwrap.dedent("""\
        - name: Positional set
          ansible.builtin.shell: 'set example -o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_heredoc_line_resembles_terminator(self) -> None:
        """Verifies indented heredoc data does not end a << here-document."""
        content = textwrap.dedent("""\
        - name: Indented heredoc data
          ansible.builtin.shell: |
            cat <<EOF
             EOF
            set -o pipefail
            EOF
            false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_after_arithmetic_shift(self) -> None:
        """Verifies arithmetic shift is not mistaken for a heredoc opener."""
        content = textwrap.dedent("""\
        - name: Arithmetic shift then pipeline
          ansible.builtin.shell: 'echo $((1 << 2)); false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_function_enable_can_be_skipped(self) -> None:
        """Verifies short-circuited function enable does not protect a pipeline."""
        content = textwrap.dedent("""\
        - name: Conditional function enable
          ansible.builtin.shell: 'f() { false && set -o pipefail; }; f; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_uncalled_or_called_function_disable(self) -> None:
        """Verifies disabling definitions conservatively block prefix rewrites."""
        for command in (
            "set -o pipefail; f() { set +o pipefail; }; false | true",
            "set -o pipefail; f() { set +o pipefail; }; f; false | true",
        ):
            content = textwrap.dedent(f"""\
            - name: Disabling function
              ansible.builtin.shell: '{command}'
              args:
                executable: /bin/bash
            """)
            result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
            assert result.applied is False

    def test_no_change_for_disabling_function_called_after_enable(self) -> None:
        """Verifies a called disabling function cancels a later enable in analysis."""
        content = textwrap.dedent("""\
        - name: Later disable call
          ansible.builtin.shell: 'f() { set +o pipefail; }; set -o pipefail; f; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_function_is_redefined(self) -> None:
        """Verifies later function definitions invalidate earlier enables."""
        content = textwrap.dedent("""\
        - name: Redefined function
          ansible.builtin.shell: 'f() { set -o pipefail; }; f() { :; }; f; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_function_is_called_before_definition(self) -> None:
        """Verifies a call before the enabling definition is not protected."""
        content = textwrap.dedent("""\
        - name: Early function call
          ansible.builtin.shell: 'f; f() { set -o pipefail; }; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_enable_has_redirection(self) -> None:
        """Verifies a redirected enable is not guaranteed to run."""
        content = textwrap.dedent("""\
        - name: Redirected enable
          ansible.builtin.shell: 'set -o pipefail >/dev/null; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_for_substitution_in_enabling_command(self) -> None:
        """Verifies a substitution runs before the command that enables pipefail."""
        content = textwrap.dedent("""\
        - name: Same-command substitution
          ansible.builtin.shell: 'set -o pipefail $(false | true)'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_earlier_command_protects_substitution(self) -> None:
        """Verifies an earlier command still protects a later substitution."""
        content = textwrap.dedent("""\
        - name: Earlier enable protects substitution
          ansible.builtin.shell: 'set -o pipefail; x=$(false | true)'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_for_guarded_brace_group_enable(self) -> None:
        """Verifies a guarded brace group enable is not treated as unconditional."""
        content = textwrap.dedent("""\
        - name: Guarded brace group
          ansible.builtin.shell: 'false && { :; set -o pipefail; }; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_enable_is_only_in_branch_prefix(self) -> None:
        """Verifies an enable inside a branch that can be skipped is not credited."""
        content = textwrap.dedent("""\
        - name: Branch enable before pipe
          ansible.builtin.shell: 'if true; then set -o pipefail; false | true; fi'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_heredoc_header_sets_pipefail(self) -> None:
        """Verifies heredoc expansion runs before its own command's set."""
        content = textwrap.dedent("""\
        - name: Heredoc header enable
          ansible.builtin.shell: |
            set -o pipefail <<EOF
            $(false | true)
            EOF
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_earlier_command_protects_heredoc_child(self) -> None:
        """Verifies an earlier enable still protects heredoc substitutions."""
        content = textwrap.dedent("""\
        - name: Heredoc child with earlier enable
          ansible.builtin.shell: |
            set -o pipefail; cat <<EOF
            $(false | true)
            EOF
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_brace_stage_follows_newline(self) -> None:
        """Verifies a newline starts a command before a brace pipeline stage."""
        content = textwrap.dedent("""\
        - name: Brace stage after newline
          ansible.builtin.shell: |
            :
            { set -o pipefail; :; } | cat; false | true
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_standalone_brace_after_newline_enables(self) -> None:
        """Verifies a standalone brace group still runs in the parent shell."""
        content = textwrap.dedent("""\
        - name: Standalone brace after newline
          ansible.builtin.shell: |
            :
            { set -o pipefail; :; }
            cat log | grep err
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_prepends_when_function_definition_is_skipped(self) -> None:
        """Verifies a conditional function definition does not protect pipelines."""
        content = textwrap.dedent("""\
        - name: Skipped function definition
          ansible.builtin.shell: 'false && f() { set -o pipefail; }; f; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_fi_is_an_argument(self) -> None:
        """Verifies only a real closing fi ends an if block."""
        content = textwrap.dedent("""\
        - name: Fi argument in branch
          ansible.builtin.shell: 'if false; then echo fi; set -o pipefail; fi; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_enable_follows_real_fi(self) -> None:
        """Verifies an enable after the actual fi is unconditional."""
        content = textwrap.dedent("""\
        - name: Enable after fi
          ansible.builtin.shell: 'if false; then echo fi; fi; set -o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_disable_precedes_positional_arguments(self) -> None:
        """Verifies an option before -- is parsed and prevents an unsafe rewrite."""
        content = textwrap.dedent("""\
        - name: Disable before end of options
          ansible.builtin.shell: 'set -o pipefail; set +o pipefail -- example; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert configures_pipefail("set -o pipefail -- example") is True
        assert configures_pipefail("set -- +o pipefail") is False

    def test_prepends_when_option_is_after_end_marker(self) -> None:
        """Verifies tokens after -- are not parsed as pipefail options."""
        content = textwrap.dedent("""\
        - name: Option after end marker
          ansible.builtin.shell: 'set -- +o pipefail; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_when_enable_precedes_end_marker(self) -> None:
        """Verifies an enable before -- still sets pipefail."""
        content = textwrap.dedent("""\
        - name: Enable before end marker
          ansible.builtin.shell: 'set -o pipefail -- example; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_disable_is_in_guarded_brace_group(self) -> None:
        """Verifies a possible disable in a guarded brace group prevents rewrite."""
        content = textwrap.dedent("""\
        - name: Guarded brace disable
          ansible.builtin.shell: 'set -o pipefail; true && { :; set +o pipefail; }; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_no_change_when_logical_or_brace_disables_pipefail(self) -> None:
        """Verifies || brace-group disable prevents an unsafe prefix rewrite."""
        content = textwrap.dedent("""\
        - name: Logical or brace disable
          ansible.builtin.shell: 'set -o pipefail; false || { set +o pipefail; }; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False
        assert "set -o pipefail &&" not in result.content

    def test_prepends_when_redirection_target_cannot_be_opened(self) -> None:
        """Verifies a failed redirection prevents set from running."""
        content = textwrap.dedent("""\
        - name: Unopenable redirect
          ansible.builtin.shell: 'set -o pipefail >/missing-dir/log; false | true'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_when_apostrophe_in_double_quotes_hides_pipe(self) -> None:
        """Verifies an apostrophe in double quotes cannot mask a later pipeline."""
        content = textwrap.dedent("""\
        - name: Apostrophe in double quoted string
          ansible.builtin.shell: 'echo "it''s $HOME"; false | true; echo ''done'''
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_for_deeply_nested_substitutions(self) -> None:
        """Verifies nesting beyond the analysis bound fails closed."""
        nested = "false | true"
        for _ in range(120):
            nested = f"$(echo {nested})"
        content = textwrap.dedent(f"""\
        - name: Deeply nested substitution
          ansible.builtin.shell: 'echo {nested}'
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False


class TestL012Latest:
    """Tests for fix_latest L012 transform."""

    def test_no_change_without_pinned_version(self) -> None:
        """Verifies state: latest is preserved when no version is pinned."""
        content = textwrap.dedent("""\
        - name: Install httpd
          ansible.builtin.yum:
            name: httpd
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False
        assert "state: latest" in result.content

    def test_replaces_latest_with_present_when_name_pins_version(self) -> None:
        """Verifies state: latest replaced when the package name pins a version."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            name: nginx=1.2.3
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content
        assert "state: latest" not in result.content

    def test_no_change_for_mixed_pinned_and_unpinned_names(self) -> None:
        """Verifies mixed package lists are not rewritten for unpinned entries."""
        content = textwrap.dedent("""\
        - name: Install packages
          ansible.builtin.apt:
            name:
              - nginx=1.2.3
              - curl
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False
        assert "state: latest" in result.content

    def test_no_change_for_wildcard_pin(self) -> None:
        """Verifies wildcard/latest-looking values do not count as pinned."""
        content = textwrap.dedent("""\
        - name: Install package
          ansible.builtin.apt:
            name: nginx=1.*
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_no_change_for_jinja_pin_expression(self) -> None:
        """Verifies unresolved Jinja names are never treated as pinned."""
        content = textwrap.dedent("""\
        - name: Install templated package
          ansible.builtin.apt:
            name: "{{ package_name | default('nginx=1.2.3') }}"
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False
        assert "state: latest" in result.content

    def test_no_change_for_comma_separated_mixed_pins(self) -> None:
        """Verifies one pinned component does not pin the whole package string."""
        content = textwrap.dedent("""\
        - name: Install mixed packages
          ansible.builtin.apt:
            name: nginx=1.2.3,curl
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False
        assert "state: latest" in result.content

    def test_replaces_when_all_comma_separated_packages_are_pinned(self) -> None:
        """Verifies every comma-separated package has a concrete pin."""
        content = textwrap.dedent("""\
        - name: Install pinned packages
          ansible.builtin.apt:
            name: nginx=1.2.3,curl=8.0.1
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content

    def test_no_change_for_pseudo_or_range_pins(self) -> None:
        """Verifies latest-like, compatible-release, and empty pins are rejected."""
        for package_name in ("nginx=latest", "nginx=present", "pkg~=1.0", "pkg="):
            content = textwrap.dedent(f"""\
            - name: Install package
              ansible.builtin.apt:
                name: {package_name}
                state: latest
            """)
            result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
            assert result.applied is False, package_name
            assert "state: latest" in result.content, package_name

    def test_replaces_latest_for_apt_package_alias(self) -> None:
        """Verifies apt's package alias is recognized as a pinned package key."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            package: nginx=1.2.3
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content

    def test_replaces_latest_for_apt_pkg_alias(self) -> None:
        """Verifies apt's pkg alias is recognized as a pinned package key."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            pkg: nginx=1.2.3
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content

    def test_replaces_latest_for_dnf_pkg_alias(self) -> None:
        """Verifies dnf's pkg alias is recognized as a pinned package key."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.dnf:
            pkg: nginx=1.2.3
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content

    def test_no_change_for_unpinned_apt_package_alias(self) -> None:
        """Verifies unpinned package alias values remain unchanged."""
        content = textwrap.dedent("""\
        - name: Install nginx
          ansible.builtin.apt:
            package: nginx
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_no_change_for_mixed_apt_pkg_alias(self) -> None:
        """Verifies mixed pinned and unpinned alias values remain unchanged."""
        content = textwrap.dedent("""\
        - name: Install packages
          ansible.builtin.apt:
            pkg: nginx=1.2.3,curl
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_no_change_when_update_only_is_set(self) -> None:
        """Verifies update_only guards prevent rewriting latest to present."""
        content = textwrap.dedent("""\
        - name: Update only pinned package
          ansible.builtin.dnf:
            name: nginx=1.2.3
            state: latest
            update_only: true
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_no_change_when_update_only_is_in_task_args(self) -> None:
        """Verifies task-level args update_only also blocks the rewrite."""
        content = textwrap.dedent("""\
        - name: Update only pinned package via args
          ansible.builtin.dnf:
            name: nginx=1.2.3
            state: latest
          args:
            update_only: true
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_replaces_latest_when_task_args_disable_update_only(self) -> None:
        """Verifies accepted pins rewrite when task-level update_only is false."""
        content = textwrap.dedent("""\
        - name: Update pinned package via args
          ansible.builtin.dnf:
            name: nginx=1.2.3
            state: latest
          args:
            update_only: false
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content

    def test_no_change_when_task_args_are_templated(self) -> None:
        """Verifies unresolved task args cannot bypass the update_only guard."""
        content = textwrap.dedent("""\
        - name: Update pinned package with templated args
          ansible.builtin.dnf:
            name: nginx=1.2.3
            state: latest
          args: "{{ dnf_extra_args }}"
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False
        assert "state: latest" in result.content

    async def test_no_change_when_inherited_module_defaults_enable_update_only(self) -> None:
        """Verifies inherited dnf update_only blocks latest-to-present rewrites."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.dnf": {"update_only": True}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "state: latest" in task.yaml_lines

    async def test_task_local_update_only_false_overrides_module_defaults(self) -> None:
        """Verifies a task-local false update_only permits the pinned rewrite."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.dnf": {"update_only": True}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
                update_only: false
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is True
        assert task.yaml_lines is not None
        assert "state: present" in task.yaml_lines

    async def test_inherited_false_update_only_allows_rewrite(self) -> None:
        """Verifies an inherited false update_only does not block the rewrite."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.dnf": {"update_only": False}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is True
        assert task.yaml_lines is not None
        assert "state: present" in task.yaml_lines

    async def test_list_form_module_defaults_update_only_blocks_rewrite(self) -> None:
        """Verifies ordered-list play defaults reach the update_only guard."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": [{"ansible.builtin.dnf": {"update_only": True}}]},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "state: latest" in task.yaml_lines

    async def test_shared_include_false_update_only_does_not_clear_true(self) -> None:
        """Verifies sibling includes evaluate update_only precedence independently."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        include_true = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.include_tasks",
            module_options={"apply": {"module_defaults": {"ansible.builtin.dnf": {"update_only": True}}}},
        )
        include_false = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            module="ansible.builtin.include_tasks",
            module_options={"apply": {"module_defaults": {"ansible.builtin.dnf": {"update_only": False}}}},
        )
        taskfile = ContentNode(
            identity=NodeIdentity(path="shared.yml", node_type=NodeType.TASKFILE),
        )
        task = ContentNode(
            identity=NodeIdentity(path="shared.yml/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        for node in (include_true, include_false, taskfile, task):
            graph.add_node(node)
        graph.add_edge(include_true.node_id, taskfile.node_id, EdgeType.INCLUDE)
        graph.add_edge(include_false.node_id, taskfile.node_id, EdgeType.INCLUDE)
        graph.add_edge(taskfile.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "state: latest" in task.yaml_lines

    async def test_inner_false_update_only_overrides_outer_true(self) -> None:
        """Verifies nearer defaults layers override more distant layers."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.dnf": {"update_only": True}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        block = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/block[0]", node_type=NodeType.BLOCK),
            options={"module_defaults": {"ansible.builtin.dnf": {"update_only": False}}},
            yaml_lines="",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/block[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        graph.add_node(play)
        graph.add_node(block)
        graph.add_node(task)
        graph.add_edge(play.node_id, block.node_id, EdgeType.CONTAINS)
        graph.add_edge(block.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is True
        assert task.yaml_lines is not None
        assert "state: present" in task.yaml_lines

    async def test_unrelated_group_defaults_do_not_block_rewrite(self) -> None:
        """Verifies group/aws defaults do not match a built-in package task."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"group/aws": {"update_only": True}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.dnf",
            yaml_lines=textwrap.dedent("""\
            - name: Update pinned package
              ansible.builtin.dnf:
                name: nginx=1.2.3
                state: latest
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_latest, {"rule_id": "L012", "line": 1})
        assert applied is True
        assert task.yaml_lines is not None
        assert "state: present" in task.yaml_lines

    def test_no_change_when_present(self) -> None:
        """Verifies no change when state already present."""
        content = textwrap.dedent("""\
        - name: Install httpd
          ansible.builtin.yum:
            name: httpd
            state: present
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_no_change_for_absent(self) -> None:
        """Verifies no change when state is absent."""
        content = textwrap.dedent("""\
        - name: Remove httpd
          ansible.builtin.yum:
            name: httpd
            state: absent
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Install
          ansible.builtin.apt:
            name: nginx=1.2.3
            state: latest
        """)
        r1 = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        r2 = _apply_node(fix_latest, r1.content, {"rule_id": "L012", "line": 1})
        assert r1.applied is True
        assert r2.applied is False


class TestM006BecomeUnreachable:
    """Tests for fix_become_unreachable M006 transform."""

    def test_adds_ignore_unreachable(self) -> None:
        """Verifies ignore_unreachable added when become and ignore_errors present."""
        content = textwrap.dedent("""\
        - name: Risky task
          ansible.builtin.command: whoami
          become: true
          ignore_errors: true
        """)
        result = _apply_node(fix_become_unreachable, content, {"rule_id": "M006", "line": 1})
        assert result.applied is True
        assert "ignore_unreachable: true" in result.content or "ignore_unreachable: True" in result.content

    def test_no_change_when_already_set(self) -> None:
        """Verifies no change when ignore_unreachable already present."""
        content = textwrap.dedent("""\
        - name: Safe task
          ansible.builtin.command: whoami
          become: true
          ignore_errors: true
          ignore_unreachable: true
        """)
        result = _apply_node(fix_become_unreachable, content, {"rule_id": "M006", "line": 1})
        assert result.applied is False

    def test_no_change_without_become(self) -> None:
        """Verifies no change when become not present."""
        content = textwrap.dedent("""\
        - name: Normal task
          ansible.builtin.command: whoami
          ignore_errors: true
        """)
        result = _apply_node(fix_become_unreachable, content, {"rule_id": "M006", "line": 1})
        assert result.applied is False

    def test_inserted_after_ignore_errors(self) -> None:
        """Verifies ignore_unreachable inserted after ignore_errors line."""
        content = textwrap.dedent("""\
        - name: Risky task
          ansible.builtin.command: whoami
          become: true
          ignore_errors: true
        """)
        result = _apply_node(fix_become_unreachable, content, {"rule_id": "M006", "line": 1})
        lines = result.content.splitlines()
        ie_line = next(i for i, line in enumerate(lines) if "ignore_errors" in line)
        iu_line = next(i for i, line in enumerate(lines) if "ignore_unreachable" in line)
        assert iu_line == ie_line + 1


class TestM008BareInclude:
    """Tests for fix_bare_include M008 transform."""

    def test_replaces_include(self) -> None:
        """Verifies include replaced with ansible.builtin.include_tasks."""
        content = textwrap.dedent("""\
        - include: tasks/setup.yml
        """)
        result = _apply_node(fix_bare_include, content, {"rule_id": "M008", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.include_tasks" in result.content
        assert "\n- include:" not in result.content

    def test_no_change_for_include_tasks(self) -> None:
        """Verifies no change when already using include_tasks."""
        content = textwrap.dedent("""\
        - ansible.builtin.include_tasks: tasks/setup.yml
        """)
        result = _apply_node(fix_bare_include, content, {"rule_id": "M008", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - include: tasks/setup.yml
        """)
        r1 = _apply_node(fix_bare_include, content, {"rule_id": "M008", "line": 1})
        r2 = _apply_node(fix_bare_include, r1.content, {"rule_id": "M008", "line": 1})
        assert r2.applied is False
