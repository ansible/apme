"""Tests for the remediation engine: registry, partition, transforms."""

import textwrap
from collections.abc import Callable
from typing import NamedTuple

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.remediation.transforms._helpers import (
    find_task_at_line,
    find_task_by_index,
    violation_line_to_int,
    violation_task_index,
)
from apme_engine.remediation.transforms.M009_with_to_loop import fix_with_to_loop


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


class TestM009WithToLoop:
    """Tests for fix_with_to_loop M009 transform."""

    def test_with_items_to_loop(self) -> None:
        """Verifies with_items replaced with loop."""
        content = textwrap.dedent("""\
        - name: Install packages
          ansible.builtin.yum:
            name: "{{ item }}"
            state: present
          with_items:
            - httpd
            - nginx
        """)
        result = _apply_node(fix_with_to_loop, content, {"rule_id": "M009", "line": 1, "with_key": "with_items"})
        assert result.applied is True
        assert "loop:" in result.content
        assert "with_items" not in result.content

    def test_no_change_for_loop(self) -> None:
        """Verifies no change when already using loop."""
        content = textwrap.dedent("""\
        - name: Install packages
          ansible.builtin.yum:
            name: "{{ item }}"
            state: present
          loop:
            - httpd
            - nginx
        """)
        result = _apply_node(fix_with_to_loop, content, {"rule_id": "M009", "line": 1, "with_key": "with_items"})
        assert result.applied is False

    def test_with_dict_not_handled(self) -> None:
        """Verifies with_dict not converted (not supported)."""
        content = textwrap.dedent("""\
        - name: Create users
          ansible.builtin.user:
            name: "{{ item.key }}"
          with_dict: "{{ users }}"
        """)
        result = _apply_node(fix_with_to_loop, content, {"rule_id": "M009", "line": 1, "with_key": "with_dict"})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Install
          ansible.builtin.yum:
            name: "{{ item }}"
          with_items:
            - httpd
        """)
        r1 = _apply_node(fix_with_to_loop, content, {"rule_id": "M009", "line": 1, "with_key": "with_items"})
        r2 = _apply_node(fix_with_to_loop, r1.content, {"rule_id": "M009", "line": 1, "with_key": "with_items"})
        assert r2.applied is False


class TestViolationTaskIndex:
    """Tests for violation_task_index()."""

    def test_extracts_index_from_path(self) -> None:
        """Extracts task index from a native validator path field."""
        v: ViolationDict = {"rule_id": "L007", "path": "task:playbook.yml#task:[2]"}
        assert violation_task_index(v) == 2

    def test_returns_none_without_path(self) -> None:
        """Returns None when violation has no path field."""
        v: ViolationDict = {"rule_id": "L007"}
        assert violation_task_index(v) is None

    def test_returns_none_for_non_task_path(self) -> None:
        """Returns None when path does not contain task:[N]."""
        v: ViolationDict = {"rule_id": "L007", "path": "playbook.yml"}
        assert violation_task_index(v) is None

    def test_returns_none_for_non_string_path(self) -> None:
        """Returns None when path is not a string."""
        v: ViolationDict = {"rule_id": "L007", "path": 42}
        assert violation_task_index(v) is None


class TestFindTaskByIndex:
    """Tests for find_task_by_index()."""

    @staticmethod
    def _load(content: str) -> CommentedMap:
        yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
        return yaml.load(content)

    def test_finds_task_in_seq(self) -> None:
        """Finds a task by index in a bare CommentedSeq."""
        data = self._load(
            textwrap.dedent("""\
        - name: First
          ansible.builtin.debug:
            msg: one
        - name: Second
          ansible.builtin.debug:
            msg: two
        """)
        )
        task = find_task_by_index(data, 1)
        assert task is not None
        assert task["name"] == "Second"

    def test_finds_task_in_play_tasks(self) -> None:
        """Finds a task by index in a play's tasks list."""
        data = self._load(
            textwrap.dedent("""\
        tasks:
          - name: First
            ansible.builtin.debug:
              msg: one
          - name: Second
            ansible.builtin.debug:
              msg: two
        """)
        )
        task = find_task_by_index(data, 0)
        assert task is not None
        assert task["name"] == "First"

    def test_returns_none_for_out_of_range(self) -> None:
        """Returns None when index is out of range."""
        data = self._load(
            textwrap.dedent("""\
        - name: Only task
          ansible.builtin.debug:
            msg: hi
        """)
        )
        assert find_task_by_index(data, 5) is None

    def test_finds_task_in_handlers(self) -> None:
        """Finds a task by index in a play's handlers list."""
        data = self._load(
            textwrap.dedent("""\
        handlers:
          - name: Restart service
            ansible.builtin.service:
              name: httpd
              state: restarted
        """)
        )
        task = find_task_by_index(data, 0)
        assert task is not None
        assert task["name"] == "Restart service"
