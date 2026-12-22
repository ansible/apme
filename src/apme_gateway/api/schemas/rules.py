"""Rule catalog API schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class RuleOverrideOut(BaseModel):  # type: ignore[misc]
    """Serialized rule override for REST responses.

    Attributes:
        severity_override: Overridden severity enum int, or None if not overridden.
        enabled_override: Overridden enabled flag, or None if not overridden.
        enforced: When True, inline apme:ignore is bypassed.
        updated_at: ISO 8601 timestamp of the last override change.
    """

    severity_override: int | None
    enabled_override: bool | None
    enforced: bool
    updated_at: str


class RuleListItem(BaseModel):  # type: ignore[misc]
    """One rule with default and resolved severity / enabled state.

    Attributes:
        rule_id: Rule identifier.
        category: Rule category (lint, modernize, risk, policy, secrets).
        source: Validator source name.
        description: Human-readable description.
        scope: RuleScope enum value from registration.
        default_severity: Catalog default severity (proto enum int).
        default_severity_label: Label for default_severity.
        resolved_severity: Effective severity after override.
        resolved_severity_label: Label for resolved_severity.
        enabled: Catalog default enabled flag.
        ansible_core_version: PEP 440 specifier for applicable ansible-core versions.
        resolved_enabled: Effective enabled state after override.
        registered_at: ISO 8601 registration timestamp.
        override: Active override row, if any.
    """

    rule_id: str
    category: str
    source: str
    description: str
    scope: int
    default_severity: int
    default_severity_label: str
    resolved_severity: int
    resolved_severity_label: str
    enabled: bool
    ansible_core_version: str = ""
    resolved_enabled: bool
    registered_at: str
    override: RuleOverrideOut | None


class RuleDetailOut(BaseModel):  # type: ignore[misc]
    """Single rule with full override information.

    Attributes:
        rule_id: Rule identifier.
        category: Rule category (lint, modernize, risk, policy, secrets).
        source: Validator source name.
        description: Human-readable description.
        scope: RuleScope enum value from registration.
        default_severity: Catalog default severity (proto enum int).
        default_severity_label: Label for default_severity.
        resolved_severity: Effective severity after override.
        resolved_severity_label: Label for resolved_severity.
        enabled: Catalog default enabled flag.
        ansible_core_version: PEP 440 specifier for applicable ansible-core versions.
        resolved_enabled: Effective enabled state after override.
        registered_at: ISO 8601 registration timestamp.
        override: Active override row, if any.
    """

    rule_id: str
    category: str
    source: str
    description: str
    scope: int
    default_severity: int
    default_severity_label: str
    resolved_severity: int
    resolved_severity_label: str
    enabled: bool
    ansible_core_version: str = ""
    resolved_enabled: bool
    registered_at: str
    override: RuleOverrideOut | None


class RuleStatsOut(BaseModel):  # type: ignore[misc]
    """Aggregate statistics for the registered rule catalog.

    Attributes:
        total: Number of registered rules.
        by_category: Counts keyed by category.
        by_source: Counts keyed by validator source.
        override_count: Number of rules that have at least one override row.
    """

    total: int
    by_category: dict[str, int]
    by_source: dict[str, int]
    override_count: int


class RuleConfigPutBody(BaseModel):  # type: ignore[misc]
    """Payload for creating or partially updating a rule override.

    Omitted fields are left unchanged on an existing override.

    Attributes:
        severity_override: Severity enum int (0-6), or None to clear severity override.
        enabled_override: New enabled flag, or None to clear enabled override.
        enforced: Whether to enforce despite inline ignores; omit to leave unchanged.
    """

    severity_override: int | None = Field(default=None, ge=0, le=6)
    enabled_override: bool | None = None
    enforced: bool | None = None
