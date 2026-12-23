"""Gateway router: router_common."""

from __future__ import annotations

import json
import logging
from typing import cast

from fastapi import APIRouter, HTTPException

from apme_engine.graph.audit_metadata import sanitize_audit_metadata_value
from apme_engine.graph.severity import severity_from_proto, severity_to_label
from apme_gateway.api.schemas import (
    ActivitySummary,
    GalaxyServerSchema,
    ProposalDetail,
    RuleDetailOut,
    RuleListItem,
    RuleOverrideOut,
    ViolationDetail,
)
from apme_gateway.db.models import (
    GalaxyServer,
    Rule,
    RuleOverride,
    Scan,
    ScanManifest,
)
from apme_gateway.db.models import (
    Violation as ViolationRow,
)

logger = logging.getLogger(__name__)

try:
    from importlib.metadata import version as _pkg_version  # noqa: PLC0415

    _TOOLS_VERSION = _pkg_version("apme")
except Exception:  # noqa: BLE001
    _TOOLS_VERSION = "0.1.0"

_ALLOWED_SCM_PROVIDERS = frozenset({"github", "gitlab", "bitbucket"})

router = APIRouter()


def _normalize_scm_provider(value: str | None) -> str | None:
    """Strip whitespace and lowercase an SCM provider identifier.

    Args:
        value: Raw provider string from user input, or None.

    Returns:
        Lowercased, trimmed provider name, or None if blank/absent.

    Raises:
        HTTPException: 400 if a non-empty value is not a known provider.
    """
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if cleaned not in _ALLOWED_SCM_PROVIDERS:
        allowed = ", ".join(sorted(_ALLOWED_SCM_PROVIDERS))
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported scm_provider '{cleaned}'. Allowed: {allowed}",
        )
    return cleaned


def _require_scm_provider_for_repo(repo_url: str, scm_provider: str | None) -> None:
    """Reject self-hosted repos that omit an explicit scm_provider.

    Args:
        repo_url: HTTPS clone URL.
        scm_provider: Explicit provider, or None for auto-detect.

    Raises:
        HTTPException: 400 when the host is not a known SaaS forge and
            *scm_provider* is unset.
    """
    from apme_gateway.scm.base import detect_provider
    from apme_gateway.scm.urls import is_cloud_scm_host

    detected_provider = detect_provider(repo_url)
    if scm_provider:
        if detected_provider and scm_provider != detected_provider:
            raise HTTPException(
                status_code=400,
                detail=f"scm_provider '{scm_provider}' does not match repository URL",
            )
        return
    if detected_provider or is_cloud_scm_host(repo_url):
        return
    raise HTTPException(
        status_code=400,
        detail=(
            "Self-hosted repository URLs require scm_provider "
            "(github, gitlab, or bitbucket). Also set APME_GITLAB_API_URL or "
            "APME_BITBUCKET_API_URL for non-cloud forges."
        ),
    )


def _to_galaxy_schema(gs: GalaxyServer) -> GalaxyServerSchema:
    """Convert a GalaxyServer ORM row to the API response schema.

    The token value is never exposed; only ``has_token`` is reported.

    Args:
        gs: GalaxyServer ORM instance.

    Returns:
        Pydantic GalaxyServerSchema.
    """
    return GalaxyServerSchema(
        id=gs.id,
        name=gs.name,
        url=gs.url,
        auth_url=gs.auth_url,
        has_token=bool(gs.token),
        validate_certs=gs.validate_certs,
        created_at=gs.created_at,
        updated_at=gs.updated_at,
    )


def _trend_label(latest: int, previous: int) -> str:
    """Classify a violation-count trend from two run totals.

    Args:
        latest: Violation count of the newest scan.
        previous: Violation count of the preceding scan.

    Returns:
        ``"improving"`` when the latest run has fewer violations, ``"declining"``
        when it has more, or ``"stable"`` when unchanged.
    """
    if latest < previous:
        return "improving"
    if latest > previous:
        return "declining"
    return "stable"


def _compute_violation_trend_from_points(points: list[tuple[str, int]]) -> str:
    """Derive a trend direction from newest-first scan points.

    Args:
        points: Newest-first ``(created_at, total_violations)`` pairs.

    Returns:
        Trend label as described in :func:`_trend_label`.
    """
    if len(points) < 2:
        return "stable"
    return _trend_label(points[0][1], points[1][1])


def _compute_violation_trend(scans: list[Scan]) -> str:
    """Derive a trend direction from the latest and previous run counts.

    Args:
        scans: Recent Scan ORM rows ordered newest-first (desc).

    Returns:
        ``"improving"`` when the latest run has fewer violations than the
        previous run, ``"declining"`` when it has more, or ``"stable"``.
    """
    if len(scans) < 2:
        return "stable"
    return _trend_label(scans[0].total_violations, scans[1].total_violations)


def _parse_requirements_files(manifest: ScanManifest | None) -> list[str]:
    """Extract requirements_files from a ScanManifest.

    Args:
        manifest: ScanManifest ORM instance or None.

    Returns:
        List of requirement file paths.
    """
    if manifest is None:
        return []
    import json as _json  # noqa: PLC0415

    try:
        return list(_json.loads(manifest.requirements_files_json))
    except (TypeError, ValueError):
        return []


def _violation_fingerprint(rule_id: str, original_yaml: str, mode: str = "full", module_fqcn: str = "") -> str:
    """Compute the canonical SHA-256 fingerprint for a violation (ADR-055).

    Delegates to the shared ``apme_engine.fingerprint`` module so that the
    CLI and Gateway always produce identical hashes.  The UI does not compute
    fingerprints client-side — it sends ``rule_id`` + ``original_yaml`` to
    the server, which computes the fingerprint here.

    Args:
        rule_id: Rule identifier (may carry a legacy prefix).
        original_yaml: Raw node YAML from the violation row.
        mode: Fingerprint mode (``full`` or ``rule_only``).
        module_fqcn: Module FQCN (reserved for future use).

    Returns:
        SHA-256 hex digest.
    """
    from apme_engine.fingerprint import compute_fingerprint  # noqa: PLC0415

    return compute_fingerprint(rule_id, original_yaml or "", mode=mode, module_fqcn=module_fqcn)


def _to_violation_detail(
    v: ViolationRow,
    suppressed_hashes: set[str],
    rule_only_hashes: set[str] | None = None,
) -> ViolationDetail:
    """Build a ViolationDetail from an ORM Violation row.

    Computes a content fingerprint and checks it against known
    suppression hashes so the ``suppressed`` flag is authoritative.
    Checks full-mode and rule_only-mode hashes. Note: ``rule_module``
    matching is not applied here because ``Violation.path`` stores a
    YAML path, not a resolved module FQCN (see ADR-055).

    Args:
        v: Violation ORM instance.
        suppressed_hashes: Full-mode fingerprint hex digests that are suppressed.
        rule_only_hashes: Rule-only fingerprint hex digests that are suppressed.

    Returns:
        Populated ViolationDetail schema.
    """
    suppressed = False
    if suppressed_hashes:
        fp = _violation_fingerprint(v.rule_id, v.original_yaml)
        suppressed = fp in suppressed_hashes
    if not suppressed and rule_only_hashes:
        fp_rule = _violation_fingerprint(v.rule_id, "", mode="rule_only")
        suppressed = fp_rule in rule_only_hashes
    audit_metadata: dict[str, object] | None = None
    raw_audit = getattr(v, "audit_metadata", "") or ""
    if raw_audit:
        try:
            parsed_audit = json.loads(raw_audit)
            if isinstance(parsed_audit, dict):
                audit_metadata = {key: sanitize_audit_metadata_value(key, value) for key, value in parsed_audit.items()}
        except json.JSONDecodeError:
            logger.warning(
                "Failed to parse audit_metadata JSON for violation id=%s rule_id=%s",
                getattr(v, "id", None),
                getattr(v, "rule_id", None),
            )
            audit_metadata = None
    return ViolationDetail(
        id=v.id,
        scan_id=getattr(v, "scan_id", "") or "",
        rule_id=v.rule_id,
        level=v.level,
        message=v.message,
        file=v.file,
        line=v.line,
        path=v.path,
        remediation_class=v.remediation_class,
        remediation_resolution=v.remediation_resolution,
        scope=v.scope,
        validator_source=v.validator_source,
        original_yaml=v.original_yaml,
        fixed_yaml=v.fixed_yaml,
        co_fixes=[r for r in v.co_fixes.split(",") if r],
        node_line_start=v.node_line_start,
        node_type=getattr(v, "node_type", "") or "",
        ai_reason=v.ai_reason,
        ai_suggestion=v.ai_suggestion,
        audit_metadata=audit_metadata,
        suppressed=suppressed,
        review_status=getattr(v, "review_status", None),
    )


def _proposals_for_activity(scan: object) -> list[ProposalDetail]:
    """Return persisted proposals or rebuild from violations (ADR-062).

    Args:
        scan: Scan ORM with ``proposals`` and ``violations`` loaded.

    Returns:
        ProposalDetail list for the activity response.
    """
    from apme_gateway.proposals.flush import proposal_to_detail_dict  # noqa: PLC0415
    from apme_gateway.proposals.grouping import group_violations  # noqa: PLC0415

    stored = list(getattr(scan, "proposals", []) or [])
    if stored:
        return [ProposalDetail(**proposal_to_detail_dict(p)) for p in stored]

    violations = list(getattr(scan, "violations", []) or [])
    if not violations:
        return []
    rebuilt = group_violations(violations, include_diff=True)
    return [ProposalDetail(**proposal_to_detail_dict(p)) for p in rebuilt]


def _to_activity_summary(scan: Scan) -> ActivitySummary:
    """Convert an ORM Scan row to an ActivitySummary response model.

    Args:
        scan: ORM Scan instance.

    Returns:
        Pydantic ActivitySummary.
    """
    display_path = scan.project_path
    if scan.project is not None:
        display_path = scan.project.name
    return ActivitySummary(
        scan_id=scan.scan_id,
        session_id=scan.session_id,
        project_path=display_path,
        project_id=scan.project_id,
        source=scan.source,
        created_at=scan.created_at,
        scan_type=scan.scan_type,
        total_violations=scan.total_violations,
        fixable=scan.auto_fixable,
        ai_candidate=scan.ai_candidate,
        ai_proposed=scan.ai_proposed,
        ai_declined=scan.ai_declined,
        ai_accepted=scan.ai_accepted,
        manual_review=scan.manual_review,
        remediated_count=scan.fixed_count if scan.scan_type == "remediate" else 0,
        pr_url=scan.pr_url,
        branch_name=scan.branch_name,
        commit_sha=scan.commit_sha,
    )


def _primary_override(rule: Rule) -> RuleOverride | None:
    """Return the single override row for a rule, if any.

    Args:
        rule: Rule ORM instance with overrides eagerly loaded.

    Returns:
        First override or None.
    """
    return rule.overrides[0] if rule.overrides else None


def _severity_label_from_int(value: int) -> str:
    """Map stored proto severity int to API label.

    Args:
        value: Proto Severity enum as int.

    Returns:
        Lowercase severity label string.
    """
    return severity_to_label(severity_from_proto(value))


def _resolved_severity(rule: Rule) -> int:
    """Effective severity (override or catalog default).

    Args:
        rule: Rule ORM instance.

    Returns:
        Resolved severity as proto enum int.
    """
    ov = _primary_override(rule)
    if ov is not None and ov.severity_override is not None:
        return cast(int, ov.severity_override)
    return cast(int, rule.default_severity)


def _resolved_enabled(rule: Rule) -> bool:
    """Effective enabled flag (override or catalog default).

    Args:
        rule: Rule ORM instance.

    Returns:
        True if the rule is enabled after overrides.
    """
    ov = _primary_override(rule)
    if ov is not None and ov.enabled_override is not None:
        return cast(bool, ov.enabled_override)
    return cast(bool, rule.enabled)


def _override_out(ov: RuleOverride | None) -> RuleOverrideOut | None:
    """Build API override payload from ORM row.

    Args:
        ov: Override row or None.

    Returns:
        Serialized override or None.
    """
    if ov is None:
        return None
    return RuleOverrideOut(
        severity_override=ov.severity_override,
        enabled_override=ov.enabled_override,
        enforced=ov.enforced,
        updated_at=ov.updated_at,
    )


def _to_rule_list_item(rule: Rule) -> RuleListItem:
    rs = _resolved_severity(rule)
    return RuleListItem(
        rule_id=rule.rule_id,
        category=rule.category,
        source=rule.source,
        description=rule.description,
        scope=rule.scope,
        default_severity=rule.default_severity,
        default_severity_label=_severity_label_from_int(rule.default_severity),
        resolved_severity=rs,
        resolved_severity_label=_severity_label_from_int(rs),
        enabled=rule.enabled,
        ansible_core_version=rule.ansible_core_version,
        resolved_enabled=_resolved_enabled(rule),
        registered_at=rule.registered_at,
        override=_override_out(_primary_override(rule)),
    )


def _to_rule_detail(rule: Rule) -> RuleDetailOut:
    rs = _resolved_severity(rule)
    return RuleDetailOut(
        rule_id=rule.rule_id,
        category=rule.category,
        source=rule.source,
        description=rule.description,
        scope=rule.scope,
        default_severity=rule.default_severity,
        default_severity_label=_severity_label_from_int(rule.default_severity),
        resolved_severity=rs,
        resolved_severity_label=_severity_label_from_int(rs),
        enabled=rule.enabled,
        ansible_core_version=rule.ansible_core_version,
        resolved_enabled=_resolved_enabled(rule),
        registered_at=rule.registered_at,
        override=_override_out(_primary_override(rule)),
    )
