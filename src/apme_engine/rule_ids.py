"""Canonical rule-ID normalization (leaf module, no graph/remediation deps).

Single home for :func:`normalize_rule_id` so ledger keys (graph), partition
routing (remediation), and catalog audit (daemon) agree without a
``graph -> remediation -> graph`` import cycle.
"""

from __future__ import annotations

from collections.abc import Mapping

# Catalog placeholder rules that stand in for a dynamic family of concrete
# findings (Gitleaks emits SEC:<id> while the catalog registers SEC:*).
FAMILY_WILDCARD_RULE_IDS = frozenset({"SEC:*"})


def normalize_rule_id(rule_id: str) -> str:
    """Strip validator-specific prefixes from a rule ID for registry lookup.

    Historically native violations were prefixed with ``native:``. That prefix
    is no longer added at the source, but this function remains for backward
    compatibility with any persisted data that still carries it.

    Args:
        rule_id: Raw rule ID, possibly prefixed (e.g. ``native:L021``).

    Returns:
        Bare rule ID suitable for registry lookup (e.g. ``L021``).
    """
    if rule_id.startswith("native:"):
        rule_id = rule_id[len("native:") :]
    return rule_id


def rule_id_matches_config(rule_id: str, config_rule_id: str) -> bool:
    """Return True when *config_rule_id* applies to *rule_id*.

    Exact IDs always match. A known catalog family placeholder such as
    ``SEC:*`` also matches concrete findings in that family (``SEC:<id>``).

    Args:
        rule_id: Concrete rule ID from a finding (e.g. ``SEC:generic-api-key``).
        config_rule_id: Rule ID from configuration (e.g. ``SEC:*``).

    Returns:
        True if the config entry applies to the finding.
    """
    bare_rule = normalize_rule_id(rule_id.strip())
    bare_config = normalize_rule_id(config_rule_id.strip())
    if bare_rule == bare_config:
        return True
    if bare_config in FAMILY_WILDCARD_RULE_IDS:
        prefix = bare_config[:-1]
        if not bare_rule.startswith(prefix):
            return False
        suffix = bare_rule[len(prefix) :]
        return bool(suffix) and "*" not in suffix and "?" not in suffix and not any(ch.isspace() for ch in suffix)
    return False


def lookup_rule_config[ConfigT](rule_id: str, configs: Mapping[str, ConfigT]) -> ConfigT | None:
    """Return the config entry applying to *rule_id* with exact-ID precedence.

    Exact normalized IDs win over known family placeholders such as
    ``SEC:*``. Configuration mapping keys must already be normalized with
    either :func:`normalize_rule_id` or
    :func:`apme_engine.fingerprint.canonicalize_rule_id`.

    Args:
        rule_id: Concrete rule ID from a finding.
        configs: Configuration mapping keyed by normalized rule ID.

    Returns:
        The matching config value, or ``None`` when no entry applies.
    """
    normalized = normalize_rule_id(rule_id.strip())
    if normalized in configs:
        return configs[normalized]
    for family_id in sorted(FAMILY_WILDCARD_RULE_IDS):
        if family_id in configs and rule_id_matches_config(normalized, family_id):
            return configs[family_id]
    return None
