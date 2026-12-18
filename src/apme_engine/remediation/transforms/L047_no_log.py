"""L047: Add no_log: true to tasks with password-like parameters."""

from __future__ import annotations

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict


def fix_no_log(task: CommentedMap, violation: ViolationDict) -> bool:
    """Set ``no_log: true`` on a task with password-like parameters.

    Tasks that already use literal ``no_log: true`` are left unchanged.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.

    Returns:
        True if a change was applied.
    """
    if task.get("no_log") is True:
        return False

    task["no_log"] = True
    return True
