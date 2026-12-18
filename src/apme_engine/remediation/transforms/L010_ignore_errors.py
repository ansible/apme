"""L010: Conservatively remove redundant ``ignore_errors: true``."""

from __future__ import annotations

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict


def fix_ignore_errors(task: CommentedMap, violation: ViolationDict) -> bool:
    """Remove ``ignore_errors: true`` only when ``failed_when: false`` already exists.

    Replacing ``ignore_errors`` with ``failed_when: false`` is not
    semantically identical: ``ignore_errors`` preserves the registered
    failure status while ``failed_when: false`` reports success. Removing
    ``ignore_errors`` when a real ``failed_when`` condition exists can also
    make a previously-continuing play stop. The only safe case is an
    existing explicit ``failed_when: false``, where the task already cannot
    fail and ``ignore_errors`` is redundant.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.

    Returns:
        True if a change was applied.
    """
    if "ignore_errors" not in task:
        return False

    ignore_val = task["ignore_errors"]
    if ignore_val is not True:
        return False

    # Guard against changing failure semantics we cannot verify: without an
    # explicit failed_when: false, dropping ignore_errors changes whether the
    # play continues and/or the task's reported result.
    if "failed_when" not in task or task["failed_when"] is not False:
        return False

    del task["ignore_errors"]
    return True
