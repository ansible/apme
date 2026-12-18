"""L021: Add explicit mode to file/copy/template tasks missing one."""

from __future__ import annotations

import re

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.remediation.transforms._helpers import get_module_key

_FILE_MODULES = frozenset(
    {
        "ansible.builtin.copy",
        "ansible.builtin.file",
        "ansible.builtin.template",
        "ansible.builtin.lineinfile",
        "ansible.builtin.replace",
        "ansible.builtin.unarchive",
        "ansible.builtin.synchronize",
        "ansible.legacy.copy",
        "ansible.legacy.file",
        "ansible.legacy.template",
        "copy",
        "file",
        "template",
        "lineinfile",
        "replace",
        "synchronize",
        "unarchive",
        "assemble",
    }
)

_FREEFORM_DIRECTORY_RE = re.compile(
    r"(?:^|\s)state\s*=\s*['\"]?(?:directory|dir)['\"]?(?:\s|$)",
    re.IGNORECASE,
)
_FREEFORM_TEMPLATED_STATE_RE = re.compile(
    r"(?:^|\s)state\s*=\s*['\"]?\S*(?:\{\{|\{%|\{#)",
    re.IGNORECASE,
)
_FREEFORM_STATE_RE = re.compile(r"(?:^|\s)state\s*=", re.IGNORECASE)
_FREEFORM_RECURSE_RE = re.compile(r"(?:^|\s)recurse(?:\s*=|\s|$)", re.IGNORECASE)
_FREEFORM_MODE_RE = re.compile(r"(?:^|\s)mode\s*=", re.IGNORECASE)


def _state_is_directory_or_unknown(state: object) -> bool:
    """Return True when state means directory or cannot be verified.

    Args:
        state: Effective ``state`` argument value.

    Returns:
        True for directory states, states whose mode may affect a link target
        or absent path, and templated/unknown states.
    """
    if not isinstance(state, str):
        return True
    lowered = state.strip().lower()
    if lowered in {"directory", "dir", "touch", "link", "hard", "absent"}:
        return True
    return "{{" in state or "{%" in state or "{#" in state


def _has_truthy_recurse(container: object) -> bool:
    """Return True when a mapping enables recursive directory management.

    Args:
        container: Candidate module/args mapping.

    Returns:
        True when ``recurse`` is present and not explicitly falsey.
    """
    if not isinstance(container, dict):
        return False
    recurse = container.get("recurse")
    if recurse is None:
        return False
    if isinstance(recurse, bool):
        return recurse
    if isinstance(recurse, str):
        return recurse.strip().lower() not in {"", "false", "no", "off", "0"}
    return bool(recurse)


def _is_directory_task(task: CommentedMap, module_args: object, module_key: str) -> bool:
    """Return True when the task may create or manage a directory.

    Args:
        task: Task CommentedMap.
        module_args: Module arguments value (mapping, string, or other).
        module_key: Task module key (used to identify ``ansible.builtin.file``).

    Returns:
        True if the effective ``state`` is directory, omitted for the generic
        ``file`` module, templated/unknown, or ``recurse`` is enabled.
    """
    has_explicit_state = False
    for container in (module_args, task.get("args"), task):
        if not isinstance(container, dict):
            continue
        if _has_truthy_recurse(container):
            return True
        if "state" in container:
            has_explicit_state = True
            if _state_is_directory_or_unknown(container.get("state")):
                return True
    if isinstance(module_args, str):
        if _FREEFORM_RECURSE_RE.search(module_args):
            return True
        if _FREEFORM_STATE_RE.search(module_args):
            has_explicit_state = True
        if _FREEFORM_DIRECTORY_RE.search(module_args):
            return True
        if _FREEFORM_TEMPLATED_STATE_RE.search(module_args):
            return True
    return not has_explicit_state and module_key.rsplit(".", 1)[-1].lower() == "file"


def _has_mode(task: CommentedMap, module_args: object) -> bool:
    """Return True when a mode is already specified in effective arguments.

    Args:
        task: Task CommentedMap.
        module_args: Module arguments value.

    Returns:
        True if mode is already configured.
    """
    if isinstance(module_args, dict) and "mode" in module_args:
        return True
    args = task.get("args")
    if isinstance(args, dict) and "mode" in args:
        return True
    if "mode" in task:
        return True
    return isinstance(module_args, str) and bool(_FREEFORM_MODE_RE.search(module_args))


def fix_missing_mode(task: CommentedMap, violation: ViolationDict) -> bool:
    """Add mode: '0644' to file-related tasks that lack an explicit mode.

    Directory tasks, ``touch``, ``null``, ``link``, ``hard``, or ``absent``
    states, tasks whose state is templated/unknown, generic ``file`` tasks
    with omitted state, tasks enabling ``recurse``, ``unarchive`` tasks (mode
    also applies to extracted directories), and ``ansible.builtin.file`` tasks
    (``state: file`` follows symlinks and would apply 0644 to their targets),
    as well as tasks inheriting a ``mode`` from ``module_defaults``, are
    skipped because 0644 removes directory execute/traversal permission or
    overrides an inherited policy in ways the finding does not establish.
    Free-form or non-mapping arguments are also skipped because a root-level
    ``mode`` key is not valid task syntax.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.

    Returns:
        True if a change was applied.
    """
    module_key = get_module_key(task)
    if module_key is None or module_key not in _FILE_MODULES:
        return False
    module_name = module_key.rsplit(".", 1)[-1].lower()
    if module_name in {"unarchive", "file"}:
        return False

    module_args = task.get(module_key)
    if (
        violation.get("_module_defaults_mode")
        or _is_directory_task(task, module_args, module_key)
        or _has_mode(task, module_args)
    ):
        return False
    if not isinstance(module_args, dict):
        return False

    module_args["mode"] = "0644"
    return True
