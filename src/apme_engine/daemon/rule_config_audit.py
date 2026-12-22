"""Rule-config auditing against the Engine's authoritative rule catalog."""

from __future__ import annotations

import logging

from apme_engine.rule_ids import FAMILY_WILDCARD_RULE_IDS, normalize_rule_id, rule_id_matches_config

logger = logging.getLogger("apme.engine")

_known_rule_ids: set[str] = set()


def set_known_rule_ids(rule_ids: set[str]) -> None:
    """Replace the Engine's known rule-ID catalog.

    Args:
        rule_ids: Authoritative rule IDs collected at startup.
    """
    global _known_rule_ids  # noqa: PLW0603
    _known_rule_ids = set(rule_ids)


def known_rule_ids() -> set[str]:
    """Return the Engine's known rule-ID catalog.

    Returns:
        Copy of the known rule-ID set.
    """
    return set(_known_rule_ids)


def validate_rule_configs(
    rule_configs: list[object],
    complete: bool = False,
) -> tuple[list[str], list[str], list[str]]:
    """Validate rule IDs in configs against this Engine's known catalog.

    Performs a forward check (unknown IDs) always.  When *complete* is
    ``True`` (Gateway path), also performs a reverse check (missing IDs)
    to detect catalog drift.

    Args:
        rule_configs: Proto RuleConfig messages.
        complete: If ``True``, treat *rule_configs* as the full catalog
            and check for missing IDs (bidirectional audit).

    Returns:
        Tuple of (unknown_ids, missing_ids, divergent_ids).  *missing_ids*
        is always empty when *complete* is ``False``.  *divergent_ids* holds
        normalized IDs configured more than once with conflicting
        enabled/severity/enforced flags — identical repeats are harmless
        (warn-only) but conflicting repeats resolve order-dependently.

    IDs are compared in normalized form (see
    :func:`~apme_engine.rule_ids.normalize_rule_id`) so a
    prefixed config ID (``native:L042``) matches its bare catalog twin.
    """
    if not _known_rule_ids:
        if complete:
            # Fail closed: an empty engine catalog with a complete Gateway
            # catalog means registration hasn't happened (restart window) —
            # scanning unchecked would flap ADR-041 across restart.
            logger.error("Rule catalog is empty with complete=True — failing closed")
            return [], ["<engine-rule-catalog-empty>"], []
        logger.warning("Rule catalog is empty — bidirectional audit skipped, unknown rule IDs flow unchecked")
        return [], [], []
    if not rule_configs:
        if complete:
            # Fail closed: Gateway claims a complete catalog but sent nothing —
            # every known ID is missing.
            return [], sorted({normalize_rule_id(r) for r in _known_rule_ids}), []
        return [], [], []
    known = {normalize_rule_id(r) for r in _known_rule_ids}
    known_families = [f for f in FAMILY_WILDCARD_RULE_IDS if f in known]

    def is_known(norm: str) -> bool:
        if norm in known:
            return True
        return any(rule_id_matches_config(norm, family_id) for family_id in known_families)

    config_ids: set[str] = set()
    seen: dict[str, str] = {}
    seen_flags: dict[str, tuple[object, object, object]] = {}
    unknown: list[str] = []
    divergent: list[str] = []
    for rc in rule_configs:
        rid: str = rc.rule_id  # type: ignore[attr-defined]
        norm = normalize_rule_id(rid)
        flags = (rc.severity, rc.enabled, rc.enforced)  # type: ignore[attr-defined]
        if norm in seen and seen[norm] != rid:
            logger.warning(
                "Duplicate normalized rule ID %r (from %r and %r) — last-wins; "
                "divergent enabled/severity flags resolve order-dependently",
                norm,
                seen[norm],
                rid,
            )
        if norm in seen_flags and seen_flags[norm] != flags and norm not in divergent:
            logger.warning(
                "Divergent config flags for normalized rule ID %r — resolves order-dependently",
                norm,
            )
            divergent.append(norm)
        seen[norm] = rid
        seen_flags[norm] = flags
        config_ids.add(norm)
        if not is_known(norm):
            unknown.append(rid)
    missing: list[str] = []
    if complete:

        def is_covered(known_id: str) -> bool:
            if known_id in config_ids:
                return True
            if known_id in FAMILY_WILDCARD_RULE_IDS:
                return False
            return any(rule_id_matches_config(known_id, config_id) for config_id in config_ids)

        missing = sorted(known_id for known_id in known if not is_covered(known_id))
    return unknown, missing, divergent
