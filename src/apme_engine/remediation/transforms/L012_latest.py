"""L012: Replace state: latest with state: present only when versions are pinned."""

from __future__ import annotations

import re

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.remediation.transforms._helpers import get_module_key

_PINNED_VERSION_RE = re.compile(r"^[^=<>!~\s]+={1,2}(?!=)(\S+)$")
_NOT_PINNED_VALUES = frozenset({"", "*", "latest", "present", "absent"})
_JINJA_MARKERS = ("{{", "}}", "{%", "%}", "{#", "#}")
_PACKAGE_NAME_KEYS: dict[str, tuple[str, ...]] = {
    "apt": ("name", "package", "pkg"),
    "dnf": ("name", "pkg"),
    "yum": ("name", "pkg"),
    "package": ("name",),
}


def _contains_jinja(value: str) -> bool:
    """Return True when a package expression contains unresolved Jinja.

    Args:
        value: Package name expression from module arguments.

    Returns:
        True if a Jinja delimiter is present.
    """
    return any(marker in value for marker in _JINJA_MARKERS)


def _is_concrete_pin(value: str) -> bool:
    """Return True when one package name has an exact concrete version pin.

    Args:
        value: Single package name expression without comma separators.

    Returns:
        True if it has a non-empty, non-wildcard, non-pseudo ``=``/``==`` pin.
    """
    stripped = value.strip()
    if not stripped or _contains_jinja(stripped):
        return False
    match = _PINNED_VERSION_RE.fullmatch(stripped)
    if match is None:
        return False
    version = match.group(1)
    if version.lower() in _NOT_PINNED_VALUES:
        return False
    return not any(ch in version for ch in "*?!=<>")


def _split_package_names(value: str) -> list[str] | None:
    """Split a module ``name`` string into package expressions.

    Args:
        value: Package name string from module arguments.

    Returns:
        Package expressions, or ``None`` when templated or malformed.
    """
    stripped = value.strip()
    if not stripped or _contains_jinja(stripped):
        return None
    parts = [part.strip() for part in stripped.split(",")]
    if any(not part or _contains_jinja(part) for part in parts):
        return None
    return parts


def _package_names(module_args: dict[object, object], module_key: str) -> list[object] | None:
    """Extract package spec values from a module's declared alias keys.

    Args:
        module_args: Module argument mapping.
        module_key: Task module key (e.g. ``ansible.builtin.apt``).

    Returns:
        Package values, or ``None`` when absent, ambiguous, or malformed.
    """
    aliases = _PACKAGE_NAME_KEYS.get(module_key.rsplit(".", 1)[-1], ("name",))
    present = [key for key in aliases if key in module_args]
    if len(present) != 1:
        return None
    value = module_args[present[0]]
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple) and value:
        return list(value)
    return None


def _has_pinned_versions(module_args: dict[object, object], module_key: str) -> bool:
    """Return True when every package name explicitly pins a version.

    Args:
        module_args: Module argument mapping.
        module_key: Task module key used to resolve package-name aliases.

    Returns:
        True when at least one package is named and all are pinned.
    """
    names = _package_names(module_args, module_key)
    if names is None:
        return False
    for item in names:
        if not isinstance(item, str):
            return False
        parts = _split_package_names(item)
        if parts is None or not all(_is_concrete_pin(part) for part in parts):
            return False
    return True


_UPDATE_ONLY_UNSET = object()


def _local_update_only(module_args: dict[object, object], task_args: dict[object, object] | None) -> object:
    """Return the explicit task-local update_only value when one is present.

    Args:
        module_args: Module argument mapping.
        task_args: Task ``args`` mapping, or ``None`` when absent.

    Returns:
        ``True`` when a local value may enable update_only, ``False`` when
        every local value explicitly disables it, or ``_UPDATE_ONLY_UNSET``
        when neither scope supplies the option.
    """
    values: list[object] = []
    if "update_only" in module_args:
        values.append(module_args["update_only"])
    if task_args is not None and "update_only" in task_args:
        values.append(task_args["update_only"])
    if not values:
        return _UPDATE_ONLY_UNSET
    return not all(value is False for value in values)


def fix_latest(task: CommentedMap, violation: ViolationDict) -> bool:
    """Replace ``state: latest`` with ``state: present`` when every package is pinned.

    Without a pinned version, replacing ``latest`` with ``present`` stops an
    intentional package upgrade. Mixed lists containing an unpinned package
    are also skipped because the rewrite would change that package's behavior.
    Tasks using ``update_only`` (including ``args.update_only``) are skipped
    because ``present`` would stop honoring that guard and could install
    previously excluded packages. Inherited ``module_defaults`` that may enable
    ``update_only`` also block the rewrite unless a task-local
    ``update_only: false`` overrides them. Tasks whose ``args`` cannot be
    inspected because they are templated are also skipped.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line and optional inherited
            module_defaults context (``_module_defaults_update_only``).

    Returns:
        True if a change was applied.
    """
    module_key = get_module_key(task)
    if module_key is None:
        return False

    module_args = task.get(module_key)
    if not isinstance(module_args, dict):
        return False
    if module_args.get("state") != "latest":
        return False
    task_args = task.get("args")
    if task_args is not None and not isinstance(task_args, dict):
        return False
    local_update_only = _local_update_only(module_args, task_args if isinstance(task_args, dict) else None)
    if local_update_only is True:
        return False
    if local_update_only is _UPDATE_ONLY_UNSET and violation.get("_module_defaults_update_only"):
        return False
    if not _has_pinned_versions(module_args, module_key):
        return False

    module_args["state"] = "present"
    return True
