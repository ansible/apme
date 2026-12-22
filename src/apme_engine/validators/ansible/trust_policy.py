"""Shared trust-policy checks for Ansible validator rules."""

from __future__ import annotations

import os

_TRUST_PROJECT_CODE_ENV = "APME_ANSIBLE_TRUST_PROJECT_CODE"


def trusts_project_code(env_extra: dict[str, str] | None) -> bool:
    """Return whether the administrator explicitly trusts project plugins.

    Args:
        env_extra: Optional trusted validator environment overrides.

    Returns:
        True when project-controlled Ansible config and plugin paths are enabled.
    """
    value = os.environ.get(_TRUST_PROJECT_CODE_ENV, "")
    if env_extra is not None and _TRUST_PROJECT_CODE_ENV in env_extra:
        value = env_extra[_TRUST_PROJECT_CODE_ENV]
    return value.strip().lower() in {"1", "true", "yes"}
