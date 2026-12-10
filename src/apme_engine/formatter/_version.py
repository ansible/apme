from __future__ import annotations

from ruamel.yaml.comments import CommentedMap

from ._common import (
    _MIN_ANSIBLE_VERSION_STR,
    _MIN_ANSIBLE_VERSION_TUPLE,
)


def _parse_loose_version(raw: object) -> tuple[int, ...] | None:
    """Parse a version string or float into a comparable tuple.

    Handles ``"2.14.0"``, ``"2.5"``, and bare floats like ``2.5``.

    Args:
        raw: Version value (string, float, or int).

    Returns:
        Tuple of ints for comparison, or None if not parseable.
    """
    try:
        parts = [int(p) for p in str(raw).split(".")]
    except (ValueError, AttributeError):
        return None
    return tuple(parts)


def _normalize_min_ansible_version(data: CommentedMap) -> None:
    """Ensure ``galaxy_info.min_ansible_version`` is at least 2.14.0.

    Role meta files targeting AAP 2.5+ should declare a minimum Ansible
    version that is actually supported.  This bumps any value below 2.14.0
    and coerces bare floats (e.g. ``2.5``) to proper semver strings.

    Args:
        data: Top-level CommentedMap (role meta/main.yml content).
    """
    galaxy_info = data.get("galaxy_info")
    if not isinstance(galaxy_info, CommentedMap):
        return
    raw = galaxy_info.get("min_ansible_version")
    if raw is None:
        return
    current = _parse_loose_version(raw)
    if current is None:
        return
    if current < _MIN_ANSIBLE_VERSION_TUPLE:
        galaxy_info["min_ansible_version"] = _MIN_ANSIBLE_VERSION_STR
    elif not isinstance(raw, str):
        galaxy_info["min_ansible_version"] = ".".join(str(p) for p in current)
