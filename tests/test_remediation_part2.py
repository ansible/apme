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
from apme_engine.remediation.transforms.L022_pipefail import fix_pipefail
from apme_engine.remediation.transforms.L025_name_casing import fix_name_casing
from apme_engine.remediation.transforms.L043_bare_vars import fix_bare_vars
from apme_engine.remediation.transforms.L046_no_free_form import fix_free_form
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


class TestL022Pipefail:
    """Tests for fix_pipefail L022 transform."""

    def test_prepends_pipefail_string_form(self) -> None:
        """Verifies set -o pipefail && prepended to string form shell cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: cat /var/log/syslog | grep error
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_prepends_pipefail_dict_form(self) -> None:
        """Verifies set -o pipefail && prepended to dict form shell cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell:
            cmd: cat /var/log/syslog | grep error
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is True
        assert "set -o pipefail &&" in result.content

    def test_no_change_without_pipe(self) -> None:
        """Verifies no change when shell command has no pipe."""
        content = textwrap.dedent("""\
        - name: Simple
          ansible.builtin.shell: echo hello
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_no_change_when_already_set(self) -> None:
        """Verifies no change when pipefail already in cmd."""
        content = textwrap.dedent("""\
        - name: Grep logs
          ansible.builtin.shell: set -o pipefail && cat /var/log/syslog | grep error
        """)
        result = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Grep
          ansible.builtin.shell: cat log | grep err
        """)
        r1 = _apply_node(fix_pipefail, content, {"rule_id": "L022", "line": 1})
        r2 = _apply_node(fix_pipefail, r1.content, {"rule_id": "L022", "line": 1})
        assert r2.applied is False


class TestL012Latest:
    """Tests for fix_latest L012 transform."""

    def test_replaces_latest_with_present(self) -> None:
        """Verifies state: latest replaced with state: present."""
        content = textwrap.dedent("""\
        - name: Install httpd
          ansible.builtin.yum:
            name: httpd
            state: latest
        """)
        result = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        assert result.applied is True
        assert "state: present" in result.content
        assert "state: latest" not in result.content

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
            name: nginx
            state: latest
        """)
        r1 = _apply_node(fix_latest, content, {"rule_id": "L012", "line": 1})
        r2 = _apply_node(fix_latest, r1.content, {"rule_id": "L012", "line": 1})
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
