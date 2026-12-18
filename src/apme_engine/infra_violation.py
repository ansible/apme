"""Shared infrastructure violation helpers for validators and daemons."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence

from apme_engine.engine.models import ViolationDict

# ADR-008 Risk range reserved for validator infrastructure failures:
# R901 = missing session precondition (e.g. no venv)
# R902 = validator runtime / infrastructure failure
RULE_MISSING_VENV = "R901"
RULE_VALIDATOR_FAILURE = "R902"

INFRASTRUCTURE_RULE_IDS: frozenset[str] = frozenset({RULE_MISSING_VENV, RULE_VALIDATOR_FAILURE})

# Client-facing message — never include exception text (may leak paths/secrets).
PUBLIC_VALIDATOR_ERROR = "Validator infrastructure error; see server logs for details"

_ASSESSMENT_SCOPE_KEY = "_assessment_scope"
_FULL_ASSESSMENT_SCOPE = "*"


def infra_violation(
    message: str,
    *,
    rule_id: str = RULE_VALIDATOR_FAILURE,
    source: str = "",
) -> ViolationDict:
    """Build a validator infrastructure failure violation dict.

    Args:
        message: Human-readable error description (safe for clients).
        rule_id: Infrastructure rule id (``R901`` or ``R902``).
        source: Validator that produced the infrastructure failure.

    Returns:
        Violation dict suitable for ``violation_dict_to_proto``.
    """
    violation: ViolationDict = {
        "rule_id": rule_id,
        "severity": "error",
        "message": message,
        "file": "",
        "line": 1,
        "path": "",
        "remediation_class": "manual-review",
    }
    if source:
        violation["source"] = source
    return violation


def attach_assessment_scope(
    violation: ViolationDict,
    scope: frozenset[str] | None,
) -> ViolationDict:
    """Return a copy of a violation carrying the scope that failed or was assessed.

    Args:
        violation: Infrastructure violation mapping.
        scope: Node IDs covered by the assessment, or ``None`` for a full-project
            assessment.

    Returns:
        Copied violation with internal scope metadata attached.
    """
    result = dict(violation)
    result[_ASSESSMENT_SCOPE_KEY] = (
        _FULL_ASSESSMENT_SCOPE
        if scope is None
        else json.dumps(sorted(scope), ensure_ascii=False, separators=(",", ":"))
    )
    return result


def assessment_scope(violation: ViolationDict) -> frozenset[str] | None:
    """Read the assessment scope recorded on an infrastructure violation.

    Missing or malformed metadata is treated as a full-project assessment so
    stale failures are never cleared by a partial rescan.

    Args:
        violation: Infrastructure violation mapping.

    Returns:
        Node IDs covered by the assessment, or ``None`` for a full-project
        assessment.
    """
    raw = violation.get(_ASSESSMENT_SCOPE_KEY)
    if raw is None or raw == _FULL_ASSESSMENT_SCOPE:
        return None
    if isinstance(raw, str):
        try:
            values = json.loads(raw)
        except json.JSONDecodeError:
            return None
        if isinstance(values, list) and all(isinstance(item, str) for item in values):
            return frozenset(values)
    return None


def scope_covers(
    assessed: frozenset[str] | None,
    failed: frozenset[str] | None,
) -> bool:
    """Return whether a successful assessment covers a failed assessment scope.

    Args:
        assessed: Node IDs assessed successfully, or ``None`` for a full-project
            assessment.
        failed: Node IDs in the failed assessment, or ``None`` for a full-project
            failure.

    Returns:
        True when every failed node was assessed successfully.
    """
    if failed is None:
        return assessed is None
    if assessed is None:
        return True
    return failed <= assessed


def _union_scopes(
    left: frozenset[str] | None,
    right: frozenset[str] | None,
) -> frozenset[str] | None:
    """Combine failed assessment scopes conservatively.

    Args:
        left: Existing failed scope.
        right: New failed scope.

    Returns:
        Union of node-scoped failures, or ``None`` when either scope is the full
        project.
    """
    if left is None or right is None:
        return None
    return left | right


def merge_infrastructure_violations(
    retained: Sequence[ViolationDict],
    violations: Sequence[ViolationDict],
    *,
    assessed_sources: Iterable[str] = (),
    assessed_scopes: Mapping[str, frozenset[str] | None] | None = None,
) -> list[ViolationDict]:
    """Reconcile retained infrastructure failures with a new assessment.

    A successful assessment clears a retained failure only when it covers the
    scope that failed. Partial rescans preserve full-project or broader
    failures. Failed sources merge scopes instead of replacing an existing
    retained warning.

    Args:
        retained: Previously retained infrastructure violations.
        violations: Infrastructure violations reported by the latest assessment.
        assessed_sources: Validator names that completed an assessment.
        assessed_scopes: Per-source assessed node IDs. ``None`` for a source or
            for the mapping itself means a full-project assessment. When a
            mapping omits an assessed source, that source covers no nodes.

    Returns:
        Reconciled retained infrastructure violations.
    """
    assessed_source_set = {str(source) for source in assessed_sources}
    failed_sources = {str(violation.get("source") or "") for violation in violations}

    def _assessed_scope(source: str) -> frozenset[str] | None:
        """Return the successful assessment scope for one validator source.

        Args:
            source: Validator source name.

        Returns:
            Node IDs assessed successfully, or ``None`` for full-project scope.
        """
        if assessed_scopes is None:
            return None
        if source not in assessed_scopes:
            return frozenset()
        return assessed_scopes[source]

    merged: list[ViolationDict] = []
    for existing in retained:
        source = str(existing.get("source") or "")
        if (
            source not in failed_sources
            and source in assessed_source_set
            and scope_covers(_assessed_scope(source), assessment_scope(existing))
        ):
            continue
        merged.append(dict(existing))

    index = {
        (
            str(violation.get("rule_id", "")),
            str(violation.get("source", "")),
            str(violation.get("message", "")),
        ): position
        for position, violation in enumerate(merged)
    }
    for violation in violations:
        key = (
            str(violation.get("rule_id", "")),
            str(violation.get("source", "")),
            str(violation.get("message", "")),
        )
        position = index.get(key)
        if position is None:
            index[key] = len(merged)
            merged.append(dict(violation))
            continue
        existing = merged[position]
        combined_scope = _union_scopes(assessment_scope(existing), assessment_scope(violation))
        merged[position] = attach_assessment_scope(existing, combined_scope)
    return merged
