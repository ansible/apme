"""L013: Add changed_when: false to command/shell/raw tasks missing it."""

from __future__ import annotations

import re

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.remediation.transforms._helpers import get_module_key

_CMD_MODULES = frozenset(
    {
        "ansible.builtin.command",
        "ansible.builtin.shell",
        "ansible.builtin.raw",
        "ansible.legacy.command",
        "ansible.legacy.shell",
        "ansible.legacy.raw",
        "command",
        "shell",
        "raw",
    }
)

_FREEFORM_CREATES_REMOVES_RE = re.compile(r"(?:^|\s)(?:creates|removes)\s*=")


def _has_creates_or_removes(task: CommentedMap, module_args: object) -> bool:
    """Return True when creates/removes is configured on the task.

    Args:
        task: Task CommentedMap.
        module_args: Module arguments value.

    Returns:
        True if creates or removes appears in effective arguments.
    """
    for container in (module_args, task.get("args")):
        if isinstance(container, dict) and ("creates" in container or "removes" in container):
            return True
    if "creates" in task or "removes" in task:
        return True
    return isinstance(module_args, str) and bool(_FREEFORM_CREATES_REMOVES_RE.search(module_args))


def fix_changed_when(task: CommentedMap, violation: ViolationDict) -> bool:
    """Add ``changed_when: false`` to command/shell/raw tasks.

    This is a conservative default — the task may actually change state,
    but the user should audit and adjust the condition. Tasks that notify a
    handler, including tasks inheriting ``notify`` from an enclosing block,
    are left untouched because forcing ``changed_when: false`` suppresses
    handler notification.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line and optional inherited block
            context (``_inherited_notify``).

    Returns:
        True if a change was applied.
    """
    module_key = get_module_key(task)
    if module_key is None or module_key not in _CMD_MODULES:
        return False

    if "changed_when" in task:
        return False
    if "notify" in task:
        return False
    if violation.get("_inherited_notify"):
        return False

    module_args = task.get(module_key)
    if _has_creates_or_removes(task, module_args):
        return False

    task["changed_when"] = False
    return True
