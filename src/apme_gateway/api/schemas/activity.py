"""Activity API schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field


class SessionSummary(BaseModel):  # type: ignore[misc]
    """Session list item.

    Attributes:
        session_id: Deterministic project hash.
        project_path: Filesystem path of the project.
        first_seen: ISO 8601 timestamp of first event.
        last_seen: ISO 8601 timestamp of most recent event.
    """

    session_id: str
    project_path: str
    first_seen: str
    last_seen: str


class ActivitySummary(BaseModel):  # type: ignore[misc]
    """Activity list item (a persisted check or remediate run).

    Attributes:
        scan_id: UUID of the run (``scans.scan_id`` column).
        session_id: Owning session hash.
        project_path: Project root path.
        project_id: Owning project UUID when linked (None for CLI/playground).
        source: Origin of the run (cli, ci, gateway).
        created_at: ISO 8601 timestamp.
        scan_type: Either ``check`` or ``remediate`` (stored in ``scans.scan_type``).
        total_violations: Total violation count (initial, before Tier 1 fixes).
        fixable: Tier-1 auto-fixable violation count (applied or dry-run).
        ai_candidate: Count of tier-2 AI-candidate violations.
        ai_proposed: AI proposals offered to the user.
        ai_declined: Violations the AI could not fix.
        ai_accepted: AI proposals the user approved and applied.
        manual_review: Count of tier-3 manual violations.
        remediated_count: Total applied (Tier 1 + AI accepted).
        pr_url: URL of the PR created from this activity (ADR-050), if any.
        branch_name: Head branch pushed during SCM submit (ADR-050), if any.
        commit_sha: SHA of the commit pushed during SCM submit (ADR-050), if any.
    """

    scan_id: str
    session_id: str
    project_path: str
    project_id: str | None = None
    source: str
    created_at: str
    scan_type: str
    total_violations: int
    fixable: int
    ai_candidate: int
    ai_proposed: int = 0
    ai_declined: int = 0
    ai_accepted: int = 0
    manual_review: int
    remediated_count: int = 0
    pr_url: str | None = None
    branch_name: str | None = None
    commit_sha: str | None = None


class ViolationDetail(BaseModel):  # type: ignore[misc]
    """Violation row.

    Attributes:
        id: Auto-increment ID.
        scan_id: UUID of the scan (activity) that produced this row (issue #1029);
            lets paged clients detect and pin the serving run.
        rule_id: Rule identifier (e.g. L001).
        level: Severity level string.
        message: Human-readable description.
        file: Relative file path.
        line: Line number or None.
        path: YAML path within the file.
        remediation_class: Numeric remediation tier.
        remediation_resolution: Numeric remediation resolution status.
        scope: Numeric rule scope.
        validator_source: Validator that produced this (native, opa, ansible, gitleaks).
        original_yaml: Full node YAML as originally written.
        fixed_yaml: Node YAML after transforms (fixed violations only).
        co_fixes: Other rule IDs whose fixes are included in this node's diff.
        node_line_start: File line where the node starts.
        node_type: ContentGraph NodeType value (task, block, play, …).
        ai_reason: Why the AI could not fix this violation (ai_abstained only).
        ai_suggestion: Manual remediation guidance from the AI (ai_abstained only).
        audit_metadata: Parsed audit rule payloads when present.
        suppressed: True if this violation matches an active suppression (ADR-055).
        review_status: Human/gate decision (ADR-062); null if never reviewed.
    """

    id: int
    scan_id: str = ""
    rule_id: str
    level: str
    message: str
    file: str
    line: int | None
    path: str
    remediation_class: int
    remediation_resolution: int = 0
    scope: int
    validator_source: str = ""
    original_yaml: str = ""
    fixed_yaml: str = ""
    co_fixes: list[str] = Field(default_factory=list)
    node_line_start: int = 0
    node_type: str = ""
    ai_reason: str = ""
    ai_suggestion: str = ""
    audit_metadata: dict[str, object] | None = None
    suppressed: bool = False
    review_status: str | None = None


class ProposalDetail(BaseModel):  # type: ignore[misc]
    """Proposal row (ephemeral working set or historically rebuilt; ADR-062).

    Attributes:
        id: Auto-increment ID (0 when rebuilt in memory).
        proposal_id: Gateway-stable proposal id within the scan.
        rule_id: Primary rule that triggered the proposal.
        file: File the proposal targets.
        tier: Proposal tier (1 deterministic, 2+ AI).
        confidence: AI confidence score.
        status: proposed, approved, rejected, declined, or pending.
        path: Node identity path (optional additive).
        node_type: ContentGraph NodeType value (task, block, play, …).
        source: deterministic, ai, ai-candidate, or outcome (optional additive).
        gate: tier1 or ai (optional additive).
        rule_ids: All rule ids on this approval unit (optional additive).
        violation_ids: Linked violation PKs (optional additive).
        line_start: First line of the node/finding, 0 when unknown (optional additive).
        line_end: Last line of the node/finding, 0 when unknown (optional additive).
        diff_hunk: Unified diff when available (optional additive).
        explanation: AI explanation when available (optional additive).
        suggestion: Manual suggestion when available (optional additive).
        engine_proposal_id: Live engine proposal id when bridged (optional).
        draft: True while optimistic UI edits are not yet gate-committed.
    """

    id: int
    proposal_id: str
    rule_id: str
    file: str
    tier: int
    confidence: float
    status: str
    path: str = ""
    node_type: str = ""
    source: str = "outcome"
    gate: str = ""
    rule_ids: list[str] = Field(default_factory=list)
    violation_ids: list[int] = Field(default_factory=list)
    line_start: int = Field(default=0, ge=0)
    line_end: int = Field(default=0, ge=0)
    diff_hunk: str = ""
    explanation: str = ""
    suggestion: str = ""
    engine_proposal_id: str | None = None
    draft: bool = False


class LogEntry(BaseModel):  # type: ignore[misc]
    """Pipeline log entry.

    Attributes:
        id: Auto-increment ID.
        message: Log message text.
        phase: Pipeline subsystem.
        progress: Progress fraction 0.0-1.0.
        level: Numeric log level.
    """

    id: int
    message: str
    phase: str
    progress: float
    level: int


class PatchDetail(BaseModel):  # type: ignore[misc]
    """Per-file diff from a check or remediate run.

    Attributes:
        id: Auto-increment ID.
        file: Relative file path.
        diff: Unified diff text.
    """

    id: int
    file: str
    diff: str


class ActivityDetail(BaseModel):  # type: ignore[misc]
    """Full activity record with violations, proposals, logs, and patches.

    Attributes:
        scan_id: UUID of the run (``scans.scan_id`` column).
        session_id: Owning session hash.
        project_id: Owning project UUID (None for CLI/playground runs).
        project_path: Project root path.
        source: Origin of the run.
        created_at: ISO 8601 timestamp.
        scan_type: Either ``check`` or ``remediate`` (stored in ``scans.scan_type``).
        total_violations: Total violation count (initial, before Tier 1 fixes).
        fixable: Tier-1 auto-fixable violation count (applied or dry-run).
        ai_candidate: Count of tier-2 AI-candidate violations.
        ai_proposed: AI proposals offered to the user.
        ai_declined: Violations the AI could not fix.
        ai_accepted: AI proposals the user approved and applied.
        manual_review: Count of tier-3 manual violations.
        remediated_count: Total applied (Tier 1 + AI accepted).
        pr_url: URL of the PR created from this activity (ADR-050), if any.
        branch_name: Head branch pushed during SCM submit (ADR-050), if any.
        commit_sha: SHA of the commit pushed during SCM submit (ADR-050), if any.
        diagnostics_json: Raw diagnostics JSON string.
        violations: List of violation rows.
        proposals: List of proposal rows.
        logs: List of log entries.
        patches: Per-file diffs.
    """

    scan_id: str
    session_id: str
    project_id: str | None = None
    project_path: str
    source: str
    created_at: str
    scan_type: str
    total_violations: int
    fixable: int
    ai_candidate: int
    ai_proposed: int = 0
    ai_declined: int = 0
    ai_accepted: int = 0
    manual_review: int
    remediated_count: int = 0
    pr_url: str | None = None
    branch_name: str | None = None
    commit_sha: str | None = None
    diagnostics_json: str | None
    violations: list[ViolationDetail]
    proposals: list[ProposalDetail]
    logs: list[LogEntry]
    patches: list[PatchDetail] = Field(default_factory=list)


class SessionDetail(BaseModel):  # type: ignore[misc]
    """Session with its activity history.

    Attributes:
        session_id: Deterministic project hash.
        project_path: Filesystem path.
        first_seen: First event timestamp.
        last_seen: Most recent event timestamp.
        scans: List of activity rows for this session (``scans`` table).
    """

    session_id: str
    project_path: str
    first_seen: str
    last_seen: str
    scans: list[ActivitySummary]


class TopViolation(BaseModel):  # type: ignore[misc]
    """Top-violated rule.

    Attributes:
        rule_id: Rule identifier.
        count: Number of times the rule was violated.
    """

    rule_id: str
    count: int


class TrendPoint(BaseModel):  # type: ignore[misc]
    """Violation trend data point for a session.

    Attributes:
        scan_id: UUID of the run (``scans.scan_id`` column).
        created_at: ISO 8601 timestamp.
        total_violations: Total violation count.
        fixable: Tier-1 auto-fixable violation count.
        scan_type: Either ``check`` or ``remediate`` (stored in ``scans.scan_type``).
    """

    scan_id: str
    created_at: str
    total_violations: int
    fixable: int
    scan_type: str


class RemediationRateEntry(BaseModel):  # type: ignore[misc]
    """Remediation frequency for a specific rule.

    Attributes:
        rule_id: Rule identifier.
        fix_count: Number of times this rule appeared in remediate runs.
    """

    rule_id: str
    fix_count: int


class AiAcceptanceEntry(BaseModel):  # type: ignore[misc]
    """AI proposal acceptance statistics per rule.

    Attributes:
        rule_id: Rule identifier.
        approved: Count of approved proposals.
        rejected: Count of rejected proposals.
        pending: Count of pending proposals.
        avg_confidence: Average AI confidence score.
    """

    rule_id: str
    approved: int
    rejected: int
    pending: int
    avg_confidence: float


class NotificationSchema(BaseModel):  # type: ignore[misc]
    """A user-facing notification.

    Attributes:
        id: Notification primary key.
        type: Event category (scan_complete, secrets_detected, health_changed).
        title: Short headline.
        message: Descriptive body text.
        variant: PatternFly alert variant (success, danger, warning, info).
        project_id: Optional project FK.
        scan_id: Optional scan FK.
        link: Client-side route for click-through.
        created_at: ISO 8601 creation timestamp.
        read: Whether the user has marked this as read.
    """

    id: int
    type: str
    title: str
    message: str
    variant: str
    project_id: str | None = None
    scan_id: str | None = None
    link: str = ""
    created_at: str
    read: bool


class ActiveOperationSummary(BaseModel):  # type: ignore[misc]
    """Summary of an in-flight operation for a project.

    Attributes:
        operation_id: Unique operation identifier.
        status: Current lifecycle state.
        scan_type: ``check`` or ``remediate``.
        started_at: ISO-8601 start time.
    """

    operation_id: str
    status: str
    scan_type: str
    started_at: str
