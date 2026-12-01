"""Tests for the YAML formatter."""

import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from apme_engine.engine.finder import TaskfileSourceContext
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.formatter import (
    FormatResult,
    _block_scalar_content_lines,
    _collapse_blank_lines,
    _strip_task_internal_blanks,
    check_idempotent,
    format_content,
    format_directory,
    format_file,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _fmt(text: str, filename: str = "test.yml") -> FormatResult:
    """Format dedented text and return FormatResult.

    Args:
        text: YAML content (will be dedented).
        filename: Optional filename for the formatter.

    Returns:
        FormatResult from format_content.
    """
    return format_content(textwrap.dedent(text), filename=filename)


class TestCollapseBlankLines:
    """Verify blank-line cleanup distinguishes layout from YAML scalar data."""

    def test_comment_text_does_not_start_block_scalar(self) -> None:
        """Colons and block markers in comments do not protect blank runs."""
        text = "# example: |\n\n\nkey: value\nvalue: text # example: >\n\n\nnext: value"
        expected = "# example: |\n\nkey: value\nvalue: text # example: >\n\nnext: value"
        assert _collapse_blank_lines(text) == expected

    def test_preserves_blank_runs_inside_block_scalar(self) -> None:
        """Blank lines between scalar content lines remain data."""
        text = "message: |-\n  first\n\n\n  second\nnext: value"
        assert _collapse_blank_lines(text) == text

    def test_collapses_trailing_scalar_blanks_for_clip_chomping(self) -> None:
        """Trailing blanks in default-chomp scalars collapse with layout blanks."""
        text = "message: |\n  first\n\n\nnext: value"
        assert _collapse_blank_lines(text) == "message: |\n  first\n\nnext: value"

    def test_preserves_trailing_scalar_blanks_for_keep_chomping(self) -> None:
        """Keep-chomp scalars retain trailing blank lines as scalar data."""
        text = "message: |+\n  first\n\n\nnext: value"
        assert _collapse_blank_lines(text) == text

    def test_sequence_mapping_scalar_stops_before_sibling_key(self) -> None:
        """An empty dash-first mapping scalar does not absorb its next key."""
        text = "- key: |2\n\n\n  sibling: value"
        assert _collapse_blank_lines(text) == "- key: |2\n\n  sibling: value"
        scalar_content = _block_scalar_content_lines(text.splitlines())
        assert scalar_content == [False, True, True, False]

    def test_direct_sequence_scalar_keeps_its_explicit_indent(self) -> None:
        """Direct sequence scalars still use the dash indentation level."""
        text = "- |2\n  first\n\n\n- second"
        assert _collapse_blank_lines(text) == "- |2\n  first\n\n- second"

    def test_full_formatter_preserves_task_like_scalar_content(self) -> None:
        """Task spacing leaves embedded task YAML inside a scalar unchanged."""
        text = textwrap.dedent("""\
        tasks:
          - name: Write embedded task list
            ansible.builtin.copy:
              content: |
                tasks:
                  - name: Embedded first
                    ansible.builtin.debug:
                      msg: first
                  - name: Embedded second
                    ansible.builtin.debug:
                      msg: second
          - name: Outer second
            ansible.builtin.debug:
              msg: done
        """)
        expected_content = (
            "tasks:\n"
            "  - name: Embedded first\n"
            "    ansible.builtin.debug:\n"
            "      msg: first\n"
            "  - name: Embedded second\n"
            "    ansible.builtin.debug:\n"
            "      msg: second\n"
        )

        result = format_content(text)
        formatted_data = FormattedYAML(typ="rt", pure=True, version=(1, 1)).load(result.formatted)

        assert result.error is None
        assert isinstance(formatted_data, dict)
        formatted_tasks = formatted_data.get("tasks")
        assert isinstance(formatted_tasks, list)
        first_task = formatted_tasks[0]
        assert isinstance(first_task, dict)
        copy_task = first_task.get("ansible.builtin.copy")
        assert isinstance(copy_task, dict)
        assert copy_task.get("content") == expected_content

    def test_task_cleanup_preserves_blank_lines_inside_block_scalar(self) -> None:
        """Embedded YAML text in a task scalar is data, not task structure."""
        text = textwrap.dedent("""\
        tasks:
          - name: Write embedded YAML
            ansible.builtin.copy:
              content: |
                tasks:
                  first: one

                  second: two
        """)
        assert _strip_task_internal_blanks(text) == text

    def test_reordered_tasks_have_no_blank_lines_between_keys(self) -> None:
        """A moved name key does not carry task separation into the task body."""
        text = textwrap.dedent("""\
        tasks:
          - ansible.builtin.debug:
              msg: first

            name: First

          - ansible.builtin.debug:
              msg: second

            name: Second
        """)
        result = format_content(text)
        first_name = result.formatted.index("name: First")
        first_action = result.formatted.index("ansible.builtin.debug", first_name)
        assert "\n\n" not in result.formatted[first_name:first_action]
        first_task_end = result.formatted.index("name: Second")
        between_tasks = result.formatted[first_action:first_task_end]
        assert between_tasks.count("\n\n") == 1

    def test_large_task_list_keeps_only_task_separators(self) -> None:
        """Task layout classification handles many repeated siblings."""
        tasks = [f"  - ansible.builtin.debug:\n\n    when: task_{index}" for index in range(1000)]
        text = "tasks:\n" + "\n\n".join(tasks)
        result = _strip_task_internal_blanks(text)
        assert "ansible.builtin.debug:\n\n    when:" not in result
        assert result.count("\n\n") == 999


# ---------------------------------------------------------------------------
# Tab removal (L040)
# ---------------------------------------------------------------------------


class TestTabRemoval:
    """Tests for tab removal (L040)."""

    def test_tabs_replaced_with_spaces(self) -> None:
        """Tabs in YAML are replaced with spaces."""
        result = _fmt("- name: Test\n\tansible.builtin.debug:\n\t\tmsg: hello\n")
        assert "\t" not in result.formatted
        assert result.changed

    def test_no_tabs_unchanged(self) -> None:
        """Content without tabs is unchanged."""
        text = "- name: Test\n  ansible.builtin.debug:\n    msg: hello\n"
        result = format_content(text)
        assert "\t" not in result.formatted


# ---------------------------------------------------------------------------
# Key reorder (L041)
# ---------------------------------------------------------------------------


class TestKeyReorder:
    """Tests for key reorder (L041)."""

    def test_name_moved_before_module(self) -> None:
        """Name key is moved before module key in tasks."""
        text = textwrap.dedent("""\
        - ansible.builtin.debug:
            msg: hello
          name: Say hello
        """)
        result = format_content(text)
        lines = result.formatted.splitlines()
        name_line = next(i for i, line in enumerate(lines) if "name:" in line)
        debug_line = next(i for i, line in enumerate(lines) if "debug" in line)
        assert name_line < debug_line, "name should come before module"
        assert result.changed

    def test_already_ordered_unchanged(self) -> None:
        """Already-ordered keys remain stable."""
        text = textwrap.dedent("""\
        - name: Say hello
          ansible.builtin.debug:
            msg: hello
        """)
        result = format_content(text)
        # May still change due to other formatting; key order should be stable
        lines = result.formatted.splitlines()
        name_line = next(i for i, line in enumerate(lines) if "name:" in line)
        debug_line = next(i for i, line in enumerate(lines) if "debug" in line)
        assert name_line < debug_line

    def test_play_level_key_order(self) -> None:
        """Play-level keys are reordered correctly."""
        text = textwrap.dedent("""\
        - tasks:
            - ansible.builtin.debug:
                msg: hi
              name: Task
          name: Play
          hosts: all
        """)
        result = format_content(text)
        assert "name:" in result.formatted
        lines = result.formatted.splitlines()
        name_lines = [i for i, line in enumerate(lines) if "name:" in line]
        assert len(name_lines) >= 1


class TestNamePreservation:
    """Formatting preserves names used as identifiers, data, and labels."""

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("filename", "text"),
        [
            ("galaxy.yml", "namespace: acme\nname: my_collection\nversion: 1.0.0\n"),
            ("galaxy.yaml", "namespace: acme\nname: my_collection\nversion: 1.0.0\n"),
            ("<stdin>", "namespace: acme\nname: my_collection\nversion: 1.0.0\n"),
            ("metadata.yml", "name: my_collection\n"),
            ("group_vars/all.yml", "name: production\n"),
            ("roles/web/defaults/main.yml", "name: web_server\n"),
            ("roles/requirements.yml", "- name: geerlingguy.nginx\n  src: geerlingguy.nginx\n"),
            (".github/workflows/ci.yml", "name: ci\njobs: {}\n"),
            ("tasks/main.yml", "- name: install packages\n  ansible.builtin.package:\n    name: nginx\n"),
            ("site.yml", "- name: deploy app\n  hosts: all\n  tasks: []\n"),
        ],
    )
    def test_preserves_name_values(self, filename: str, text: str) -> None:
        """Name casing belongs to L025 remediation, independent of filename.

        Args:
            filename: Source filename supplied to the formatter.
            text: YAML with a lowercase name that must remain intact.
        """
        result = format_content(text, filename=filename)
        yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))

        assert result.error is None
        assert yaml.load(result.formatted) == yaml.load(text)
        assert check_idempotent(result)


# ---------------------------------------------------------------------------
# Jinja spacing (L051)
# ---------------------------------------------------------------------------


class TestJinjaSpacing:
    """Tests for Jinja spacing (L051)."""

    def test_no_space_gets_space(self) -> None:
        """Jinja without spaces gets normalized spacing."""
        text = '- name: Test\n  ansible.builtin.debug:\n    msg: "{{foo}}"\n'
        result = format_content(text)
        assert "{{ foo }}" in result.formatted
        assert result.changed

    def test_extra_spaces_normalized(self) -> None:
        """Extra spaces in Jinja are normalized."""
        text = '- name: Test\n  ansible.builtin.debug:\n    msg: "{{  foo  }}"\n'
        result = format_content(text)
        assert "{{ foo }}" in result.formatted

    def test_already_correct_unchanged(self) -> None:
        """Already-correct Jinja spacing is unchanged."""
        text = '- name: Test\n  ansible.builtin.debug:\n    msg: "{{ foo }}"\n'
        result = format_content(text)
        assert "{{ foo }}" in result.formatted

    def test_complex_expression(self) -> None:
        """Complex Jinja expressions are formatted correctly."""
        text = "- name: Test\n  ansible.builtin.debug:\n    msg: \"{{item.name | default('none')}}\"\n"
        result = format_content(text)
        assert "{{ item.name | default('none') }}" in result.formatted


# ---------------------------------------------------------------------------
# Indentation normalization
# ---------------------------------------------------------------------------


class TestIndentation:
    """Tests for indentation normalization."""

    def test_mixed_indent_normalized(self) -> None:
        """Mixed indentation is normalized to 2-space increments."""
        text = "- name: Test\n    ansible.builtin.debug:\n        msg: hello\n"
        result = format_content(text)
        lines = result.formatted.splitlines()
        for line in lines:
            stripped = line.lstrip()
            if stripped and not stripped.startswith("-"):
                indent = len(line) - len(stripped)
                assert indent % 2 == 0, f"Non-2-space indent: {line!r}"


# ---------------------------------------------------------------------------
# Comment preservation
# ---------------------------------------------------------------------------


class TestComments:
    """Tests for comment preservation."""

    def test_inline_comment_preserved(self) -> None:
        """Inline comments are preserved after formatting."""
        text = "- name: Test  # important\n  ansible.builtin.debug:\n    msg: hello\n"
        result = format_content(text)
        assert "# important" in result.formatted

    def test_full_line_comment_preserved(self) -> None:
        """Full-line comments are preserved."""
        text = "# This is a play\n- name: Test\n  ansible.builtin.debug:\n    msg: hello\n"
        result = format_content(text)
        assert "# This is a play" in result.formatted

    def test_preamble_comment_preserved(self) -> None:
        """Preamble comments before --- are preserved."""
        text = "# Header comment\n---\n- name: Test\n  ansible.builtin.debug:\n    msg: hello\n"
        result = format_content(text)
        assert "# Header comment" in result.formatted


# ---------------------------------------------------------------------------
# Octal preservation
# ---------------------------------------------------------------------------


class TestOctal:
    """Tests for octal mode preservation."""

    def test_octal_mode_preserved(self) -> None:
        """Octal mode strings like 0644 are preserved."""
        text = textwrap.dedent("""\
        - name: Set perms
          ansible.builtin.file:
            path: /tmp/foo
            mode: "0644"
        """)
        result = format_content(text)
        assert "0644" in result.formatted


# ---------------------------------------------------------------------------
# ansible-lint compatible output format
# ---------------------------------------------------------------------------


class TestAnsibleLintAlignment:
    """Verify formatted output matches ansible-lint's expected YAML style."""

    def test_nested_sequence_indent(self) -> None:
        """Nested sequences under mapping keys use indent=4 / dash_offset=2."""
        text = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
          - name: A task
            ansible.builtin.debug:
              msg: hello
        """)
        result = format_content(text)
        expected = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
            - name: A task
              ansible.builtin.debug:
                msg: hello
        """)
        assert result.formatted == expected

    def test_root_level_sequence_not_indented(self) -> None:
        """Root-level sequences stay at column 0 (no extra indent)."""
        text = textwrap.dedent("""\
        - name: First
          ansible.builtin.debug:
            msg: one
        - name: Second
          ansible.builtin.debug:
            msg: two
        """)
        result = format_content(text)
        lines = result.formatted.splitlines()
        dash_lines = [line for line in lines if line.lstrip().startswith("- name:")]
        for line in dash_lines:
            assert line.startswith("- "), f"Root sequence item should start at col 0: {line!r}"

    def test_deeply_nested_sequences(self) -> None:
        """Multiple levels of nested sequences each indent by 4/2."""
        text = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
            - name: Nested block
              block:
                - name: Inner task
                  ansible.builtin.debug:
                    msg: deep
        """)
        result = format_content(text)
        expected = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
            - name: Nested block
              block:
                - name: Inner task
                  ansible.builtin.debug:
                    msg: deep
        """)
        assert result.formatted == expected

    def test_explicit_start_present(self) -> None:
        """Formatted output includes explicit document start marker."""
        text = textwrap.dedent("""\
        - name: No doc start
          ansible.builtin.debug:
            msg: hi
        """)
        result = format_content(text)
        assert result.formatted.startswith("---\n")

    def test_tags_list_indented(self) -> None:
        """Lists under task keys like tags use the nested indent style."""
        text = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
            - name: Tagged task
              ansible.builtin.debug:
                msg: hi
              tags:
                - foo
                - bar
        """)
        result = format_content(text)
        expected = textwrap.dedent("""\
        ---
        - hosts: all
          tasks:
            - name: Tagged task
              ansible.builtin.debug:
                msg: hi
              tags:
                - foo
                - bar
        """)
        assert result.formatted == expected

    def test_vars_dict_indent(self) -> None:
        """Mapping values under task keys use standard 2-space map indent."""
        text = textwrap.dedent("""\
        ---
        - hosts: all
          vars:
            my_var: value
            other_var: 42
          tasks:
            - name: Use var
              ansible.builtin.debug:
                msg: "{{ my_var }}"
        """)
        result = format_content(text)
        expected = textwrap.dedent("""\
        ---
        - hosts: all
          vars:
            my_var: value
            other_var: 42
          tasks:
            - name: Use var
              ansible.builtin.debug:
                msg: "{{ my_var }}"
        """)
        assert result.formatted == expected


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Tests for edge cases."""

    def test_empty_file(self) -> None:
        """Empty file produces no changes."""
        result = format_content("")
        assert not result.changed

    def test_non_yaml_content(self) -> None:
        """Non-YAML content produces no changes."""
        result = format_content("this is not yaml: [[[invalid")
        assert not result.changed

    def test_scalar_document_returned_unchanged(self) -> None:
        """Scalar-only document is returned unchanged."""
        result = format_content("hello\n")
        assert not result.changed
        assert result.formatted == "hello\n"

    def test_empty_document_marker(self) -> None:
        """Empty document marker (---) is handled."""
        result = format_content("---\n")
        assert not result.changed or result.formatted.strip() == "---"

    def test_empty_flow_sequence_with_comment_unchanged(self) -> None:
        """Empty ``[]`` with a preceding comment must not raise (community.docker).

        ruamel.yaml raises IndexError dumping an empty CommentedSeq that still
        has comment metadata. format_content must degrade to unchanged content
        and set ``error`` so callers do not treat the file as already clean.
        """
        text = "---\n# nothing to do\n[]\n"
        result = format_content(text, filename="nothing.yml")
        assert not result.changed
        assert result.formatted == text
        assert result.error is not None
        assert "dump" in result.error.lower()

    def test_already_formatted_no_change(self) -> None:
        """Already-formatted content produces no changes on second pass."""
        text = textwrap.dedent("""\
        - name: Already clean
          ansible.builtin.debug:
            msg: "{{ foo }}"
        """)
        result = format_content(text)
        if result.changed:
            second = format_content(result.formatted)
            assert not second.changed, "Second pass should produce no changes"


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


class TestIdempotency:
    """Tests for formatter idempotency."""

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        "text,desc",
        [
            ("- name: Test\n\tansible.builtin.debug:\n\t\tmsg: hello\n", "tabs"),
            ("- ansible.builtin.debug:\n    msg: hello\n  name: Reorder\n", "key order"),
            ('- name: T\n  ansible.builtin.debug:\n    msg: "{{foo}}"\n', "jinja spacing"),
            ("- name: Test\n    ansible.builtin.debug:\n        msg: deep\n", "mixed indent"),
            ("# comment\n- name: Test\n  ansible.builtin.debug:\n    msg: hi\n", "with comment"),
        ],
    )
    def test_format_twice_no_diff(self, text: str, desc: str) -> None:
        """Formatting twice produces no diff for various inputs.

        Args:
            text: Parametrized YAML content to format.
            desc: Human-readable description of the test case.

        """
        first = format_content(text, filename=f"test_{desc}.yml")
        assert check_idempotent(first), f"Formatter is not idempotent for: {desc}"

    def test_idempotent_complex_playbook(self) -> None:
        """Complex playbook is idempotent after formatting."""
        text = textwrap.dedent("""\
        # Playbook header
        ---
        - hosts: all
          become: true
          tasks:
            - ansible.builtin.shell: echo "hello"
              name: Say hello
              when: ansible_os_family == "Debian"
              tags:
                - setup

            - name: Install packages
              ansible.builtin.yum:
                name: "{{item}}"
                state: present
              loop:
                - httpd
                - nginx

            - name: Download file
              ansible.builtin.get_url:
                url: https://example.com/file.tar.gz
                dest: /tmp/file.tar.gz
                mode: "0644"
        """)
        first = format_content(text)
        assert check_idempotent(first), "Complex playbook is not idempotent"


# ---------------------------------------------------------------------------
# format_file (filesystem)
# ---------------------------------------------------------------------------


class TestFormatFile:
    """Tests for format_file (filesystem)."""

    def test_format_file_reads_and_formats(self, tmp_path: Path) -> None:
        """format_file reads file and returns formatted result.

        Args:
            tmp_path: Pytest temporary directory fixture.

        """
        p = tmp_path / "test.yml"
        p.write_text("- ansible.builtin.debug:\n    msg: hi\n  name: Test\n")
        result = format_file(p)
        assert result.path == p
        assert result.changed
        lines = result.formatted.splitlines()
        name_line = next(i for i, line in enumerate(lines) if "name:" in line)
        debug_line = next(i for i, line in enumerate(lines) if "debug" in line)
        assert name_line < debug_line


# ---------------------------------------------------------------------------
# format_directory
# ---------------------------------------------------------------------------


class TestFormatDirectory:
    """Tests for format_directory (recursive YAML formatting)."""

    def test_discovers_yaml_files(self, tmp_path: Path) -> None:
        """format_directory discovers .yml and .yaml files.

        Args:
            tmp_path: Pytest temporary directory fixture.

        """
        (tmp_path / "a.yml").write_text("- name: A\n  ansible.builtin.debug:\n    msg: a\n")
        (tmp_path / "b.yaml").write_text("- name: B\n  ansible.builtin.debug:\n    msg: b\n")
        (tmp_path / "c.txt").write_text("not yaml")
        results = format_directory(tmp_path)
        paths = {r.path.name for r in results}
        assert "a.yml" in paths
        assert "b.yaml" in paths
        assert "c.txt" not in paths

    def test_skips_git_dir(self, tmp_path: Path) -> None:
        """format_directory skips .git directory.

        Args:
            tmp_path: Pytest temporary directory fixture.

        """
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config.yml").write_text("- name: Git\n  debug: msg=hi\n")
        (tmp_path / "play.yml").write_text("- name: Play\n  ansible.builtin.debug:\n    msg: hi\n")
        results = format_directory(tmp_path)
        paths = {r.path.name for r in results}
        assert "config.yml" not in paths
        assert "play.yml" in paths

    def test_multidepth_workspace(self, tmp_path: Path) -> None:
        """Formatter recurses into nested role/playbook directory structures.

        Args:
            tmp_path: Pytest temporary directory fixture.

        """
        (tmp_path / "site.yml").write_text("- ansible.builtin.debug:\n    msg: hi\n  name: Top\n")
        roles = tmp_path / "roles" / "web" / "tasks"
        roles.mkdir(parents=True)
        (roles / "main.yml").write_text("- ansible.builtin.shell: echo\n  name: Deep task\n")
        group_vars = tmp_path / "inventory" / "group_vars"
        group_vars.mkdir(parents=True)
        (group_vars / "all.yml").write_text('my_var: "{{foo}}"\n')

        results = format_directory(tmp_path)
        result_paths = {str(r.path.relative_to(tmp_path)) for r in results}

        assert "site.yml" in result_paths
        assert str(Path("roles/web/tasks/main.yml")) in result_paths
        assert str(Path("inventory/group_vars/all.yml")) in result_paths
        assert len(results) == 3

        changed = [r for r in results if r.changed]
        assert len(changed) >= 2, "At least site.yml and group_vars/all.yml should change"

        for r in changed:
            assert check_idempotent(r), f"Not idempotent: {r.path}"

    def test_exclude_pattern(self, tmp_path: Path) -> None:
        """exclude_patterns skips matching paths.

        Args:
            tmp_path: Pytest temporary directory fixture.

        """
        vendor = tmp_path / "vendor"
        vendor.mkdir()
        (vendor / "lib.yml").write_text("- name: Vendor\n  debug: msg=hi\n")
        (tmp_path / "main.yml").write_text("- name: Main\n  ansible.builtin.debug:\n    msg: hi\n")
        results = format_directory(tmp_path, exclude_patterns=["vendor/*"])
        paths = {r.path.name for r in results}
        assert "lib.yml" not in paths
        assert "main.yml" in paths


# ---------------------------------------------------------------------------
# FormatResult.diff content
# ---------------------------------------------------------------------------


class TestDiffOutput:
    """Tests for FormatResult.diff content."""

    def test_diff_contains_file_paths(self) -> None:
        """Diff output contains a/ and b/ file paths."""
        text = "- ansible.builtin.debug:\n    msg: hi\n  name: Test\n"
        result = format_content(text, filename="playbook.yml")
        assert result.changed
        assert "a/playbook.yml" in result.diff
        assert "b/playbook.yml" in result.diff

    def test_no_diff_when_unchanged(self) -> None:
        """Unchanged content produces empty diff."""
        text = "- name: Test\n  ansible.builtin.debug:\n    msg: hi\n"
        result = format_content(text)
        if not result.changed:
            assert result.diff == ""


# ---------------------------------------------------------------------------
# Inline key=value expansion
# ---------------------------------------------------------------------------


class TestExpandInlineKVArgs:
    """Tests for _expand_inline_kv_args via format_content."""

    def test_simple_kv_expansion(self) -> None:
        """Simple key=value pairs are expanded to a YAML mapping."""
        text = '- name: Add group\n  group: name="mygroup" gid="1000"\n'
        result = format_content(text)
        assert "name: mygroup" in result.formatted
        assert "gid: '1000'" in result.formatted or 'gid: "1000"' in result.formatted

    def test_kv_with_jinja(self) -> None:
        """Jinja expressions inside quoted values are preserved."""
        text = '- name: Add group\n  group: name="{{ item.name }}" gid="{{ item.gid }}"\n'
        result = format_content(text)
        assert "{{ item.name }}" in result.formatted
        assert "{{ item.gid }}" in result.formatted

    def test_command_module_excluded(self) -> None:
        """Command modules keep their string value unchanged."""
        text = "- name: Run cmd\n  command: echo hello world\n"
        result = format_content(text)
        assert "echo hello world" in result.formatted

    def test_shell_module_excluded(self) -> None:
        """Shell modules keep their string value unchanged."""
        text = "- name: Run shell\n  shell: ls -la /tmp\n"
        result = format_content(text)
        assert "ls -la /tmp" in result.formatted

    def test_raw_module_excluded(self) -> None:
        """Raw module keeps its string value unchanged."""
        text = "- name: Raw cmd\n  raw: yum install -y httpd\n"
        result = format_content(text)
        assert "yum install -y httpd" in result.formatted

    def test_script_module_excluded(self) -> None:
        """Script module keeps its string value unchanged."""
        text = "- name: Run script\n  script: /opt/run.sh --flag\n"
        result = format_content(text)
        assert "/opt/run.sh --flag" in result.formatted

    def test_no_kv_string_unchanged(self) -> None:
        """Strings without = are left as-is."""
        text = "- name: Debug\n  ansible.builtin.debug:\n    msg: hello world\n"
        result = format_content(text)
        assert "msg: hello world" in result.formatted

    def test_kv_expansion_idempotent(self) -> None:
        """Applying format twice produces the same output."""
        text = '- name: Add group\n  group: name="mygroup" gid="1000"\n'
        r1 = format_content(text)
        r2 = format_content(r1.formatted)
        assert r1.formatted == r2.formatted


# ---------------------------------------------------------------------------
# Tags block style
# ---------------------------------------------------------------------------


class TestForceTagsBlockStyle:
    """Task containers and tags use block style without expanding data lists."""

    def test_standalone_role_name_is_not_a_data_boundary(self, tmp_path: Path) -> None:
        """Marker-established standalone roles retain their own boundary in every batch.

        Args:
            tmp_path: Parent containing a standalone role named data.
        """
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.daemon.session_approval import _format_spliced_patches
        from apme_engine.remediation.graph_engine import FilePatch

        flow = "[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        sources = {"data/tasks/main.yml": "- ansible.builtin.debug: {}\n", "data/includes/setup.yml": flow}
        for relative, content in sources.items():
            path = tmp_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        directory = next(row for row in format_directory(tmp_path) if row.path.name == "setup.yml").formatted
        uploaded = EngineServicer._format_files(
            [File(path=path, content=text.encode()) for path, text in sources.items()]
        )
        upload = next(row.formatted.decode() for row in uploaded.diffs if row.path.endswith("setup.yml"))
        patches = [FilePatch(path="data/includes/setup.yml", original=flow, patched=flow, diff="")]
        _format_spliced_patches(patches, sources, tmp_path)
        assert directory == upload == patches[0].patched
        assert "- name: first task" in directory.splitlines()
        assert "- name: second task" in directory.splitlines()

    @pytest.mark.parametrize("directory", ["tasks", "handlers"])  # type: ignore[untyped-decorator]
    def test_selected_task_root_retains_context(self, tmp_path: Path, directory: str) -> None:
        """Selecting a task directory retains its own source-directory evidence.

        Args:
            tmp_path: Temporary project parent.
            directory: Explicit task-source directory selected for formatting.
        """
        root = tmp_path / directory
        root.mkdir()
        (root / "setup.yml").write_text(
            "[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        )
        result = format_directory(root)[0]
        assert "- name: first task" in result.formatted.splitlines()
        assert "- name: second task" in result.formatted.splitlines()

    def test_directory_batch_preserves_nested_and_standalone_role_context(self, tmp_path: Path) -> None:
        """Absolute paths retain the directory root and standalone role markers.

        Args:
            tmp_path: Temporary root for a project and a standalone role.
        """
        flow = "[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        for relative, content in {
            "tasks/setup/users.yml": flow,
            "tasks/main.yml": "- ansible.builtin.debug: {}\n",
            "includes/nested/setup.yml": flow,
            "roles/data/tasks/main.yml": "- ansible.builtin.debug: {}\n",
            "roles/data/includes/setup.yml": flow,
            "roles/tasks/tasks/main.yml": "- ansible.builtin.debug: {}\n",
            "roles/tasks/tests/data/users.yml": "---\n- { name: alice, group: staff }\n",
        }.items():
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        results = {str(row.path.relative_to(tmp_path)): row for row in format_directory(tmp_path)}
        for relative in ("tasks/setup/users.yml", "includes/nested/setup.yml", "roles/data/includes/setup.yml"):
            assert "- name: first task" in results[relative].formatted.splitlines()
            assert "- name: second task" in results[relative].formatted.splitlines()
        assert results["roles/tasks/tests/data/users.yml"].formatted == "---\n- { name: alice, group: staff }\n"

    def test_upload_batch_recognizes_standalone_role_sources(self) -> None:
        """Upload inventory supplies role provenance without filesystem probes."""
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        flow = b"[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        batch = EngineServicer._format_files(
            [
                File(path="tasks/main.yml", content=b"- ansible.builtin.debug: {}\n"),
                File(path="includes/nested/setup.yml", content=flow),
            ]
        )
        assert not batch.skipped
        result = next(row for row in batch.diffs if row.path == "includes/nested/setup.yml")
        assert b"- name: first task" in result.formatted.splitlines()
        assert b"- name: second task" in result.formatted.splitlines()

    def test_role_include_flow_tasks_have_independent_source_lines(self) -> None:
        """Custom-module siblings in role includes expand before graph construction."""
        text = "[{name: first task, custom_module: {}}, {name: second task, custom_module: {}}]\n"
        result = format_content(text, filename="roles/web/includes/nested/setup.yml")
        assert result.error is None
        lines = result.formatted.splitlines()
        assert "- name: first task" in lines
        assert "- name: second task" in lines
        assert check_idempotent(result)

    @pytest.mark.parametrize("directory", ["data", "fixtures"])  # type: ignore[untyped-decorator]
    def test_role_fixture_flow_data_keeps_its_style(self, directory: str) -> None:
        """Role test fixtures are data even when fields resemble builtin actions.

        Args:
            directory: Conventional test fixture directory.
        """
        text = "---\n- { name: alice, group: staff }\n"
        result = format_content(text, filename=f"roles/web/tests/{directory}/users.yml")
        assert result.error is None
        assert result.formatted == text
        assert check_idempotent(result)

    def test_flow_requirements_keep_their_style(self) -> None:
        """Role requirements retain flow mappings and identifier casing."""
        text = "---\n- { name: web_role, src: acme.web }\n"
        result = format_content(text, filename="roles/requirements.yml")
        assert result.error is None
        assert result.formatted == text
        assert check_idempotent(result)

    def test_qualified_imports_do_not_receive_task_spacing(self) -> None:
        """Qualified import_playbook directives retain playbook list spacing."""
        for module in ("ansible.builtin.import_playbook", "ansible.legacy.import_playbook", "acme.web.import_playbook"):
            text = f"---\n- {module}: a.yml\n- {module}: b.yml\n"
            result = format_content(text)
            assert result.error is None
            assert result.formatted == text
            assert check_idempotent(result)

    def test_flow_tags_to_block(self) -> None:
        """Flow-style tags list is converted to block style."""
        text = "- name: Test\n  ansible.builtin.debug:\n    msg: hi\n  tags: [users, groups]\n"
        result = format_content(text)
        assert "- users" in result.formatted
        assert "- groups" in result.formatted

    def test_block_tags_unchanged(self) -> None:
        """Already block-style tags are not modified."""
        text = "- name: Test\n  ansible.builtin.debug:\n    msg: hi\n  tags:\n    - users\n    - groups\n"
        result = format_content(text)
        assert "- users" in result.formatted
        assert "- groups" in result.formatted


# ---------------------------------------------------------------------------
# Free-form quoting
# ---------------------------------------------------------------------------


class TestQuoteFreeFormArgs:
    """Tests for _quote_free_form_args via format_content."""

    def test_colon_in_shell_value_quoted(self) -> None:
        """Shell args with colons are quoted to avoid YAML parse errors."""
        text = "- name: Extract users\n  ansible.builtin.shell: cat /etc/passwd | cut -d: -f1\n"
        result = format_content(text)
        assert result.formatted is not None
        assert "cut -d" in result.formatted

    def test_shell_without_colon_unchanged(self) -> None:
        """Shell args without colons are left alone."""
        text = "- name: List files\n  ansible.builtin.shell: ls -la /tmp\n"
        result = format_content(text)
        assert "ls -la /tmp" in result.formatted

    def test_already_quoted_unchanged(self) -> None:
        """Already-quoted values are not double-quoted."""
        text = '- name: Test\n  shell: "echo hello: world"\n'
        result = format_content(text)
        assert "echo hello: world" in result.formatted

    def test_list_item_form_matched(self) -> None:
        """The ``- shell: ...`` list-item form is also matched."""
        text = "- shell: cat /etc/passwd | cut -d: -f1\n"
        result = format_content(text)
        assert result.formatted is not None
        assert "cut -d" in result.formatted

    def test_free_form_quoting_idempotent(self) -> None:
        """Applying format twice produces the same output."""
        text = "- name: Extract\n  ansible.builtin.shell: cat /etc/passwd | cut -d: -f1\n"
        r1 = format_content(text)
        r2 = format_content(r1.formatted)
        assert r1.formatted == r2.formatted


class TestFormatFilesGuard:
    """Defense-in-depth: EngineServicer._format_files must not abort on one bad file."""

    def test_skips_file_when_format_content_raises(self) -> None:
        """An unexpected format_content exception skips that file and continues."""
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="bad.yml", content=b"---\n# boom\n[]\n")
        good = File(
            path="good.yml",
            content=b"- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n",
        )

        def _raise_on_bad(
            text: str, filename: str = "<stdin>", *, source_context: TaskfileSourceContext | None = None
        ) -> FormatResult:
            if filename == "bad.yml":
                raise IndexError("list index out of range")
            return format_content(text, filename=filename, source_context=source_context)

        with patch("apme_engine.formatter.format_content", side_effect=_raise_on_bad):
            batch = EngineServicer._format_files([bad, good])

        assert all(d.path != "bad.yml" for d in batch.diffs)
        assert len(batch.skipped) == 1
        assert batch.skipped[0][0] == "bad.yml"
        assert "unexpected error" in batch.skipped[0][1]
        assert "list index out of range" in batch.skipped[0][1]
        assert all(p != "good.yml" for p, _ in batch.skipped)
        good_diffs = [d for d in batch.diffs if d.path == "good.yml"]
        assert len(good_diffs) == 1
        assert good_diffs[0].formatted != good.content

    def test_records_dump_failure_as_skipped(self) -> None:
        """Dump failures from format_content appear in skipped, not as clean diffs."""
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="nothing.yml", content=b"---\n# nothing to do\n[]\n")
        batch = EngineServicer._format_files([bad])
        assert batch.diffs == []
        assert len(batch.skipped) == 1
        assert batch.skipped[0][0] == "nothing.yml"
        assert "dump" in batch.skipped[0][1].lower()

    def test_invalid_utf8_skip_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        """Invalid UTF-8 files are skipped with a WARNING the CLI can surface.

        Args:
            caplog: Pytest log-capture fixture.
        """
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="binary.yml", content=b"\xff\xfe")
        with caplog.at_level("WARNING", logger="apme.engine"):
            batch = EngineServicer._format_files([bad])
        assert batch.diffs == []
        assert batch.skipped == [("binary.yml", "not valid UTF-8")]
        assert any("Skipping format for binary.yml" in r.message for r in caplog.records)
