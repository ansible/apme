"""Types for the project operation lifecycle (ADR-052).

Defines the ``OperationStatus`` enum, ``OperationState`` dataclass, and
SSE event type constants used by the ``OperationRegistry`` and the
REST/SSE endpoints for project operations.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any, TypedDict


def _new_approval_gate_id() -> str:
    """Return an opaque approval gate identifier unique across process lifetimes.

    Returns:
        Opaque gate id that does not reuse values after Gateway restart.
    """
    return uuid.uuid4().hex


@dataclass(slots=True)
class ApprovalGate:
    """Immutable approval gate pairing REST ``/approve`` with driver generation.

    ``OperationRegistry.set_proposals`` creates a new gate when proposals arrive.
    Superseding a pending gate resolves its future with ``[]`` so the approval
    bridge cannot remain blocked on a replaced future.

    Attributes:
        future: Resolved by ``POST /approve`` with approved proposal IDs.
        prompt_generation: Driver prompt generation when proposals were offered.
        gate_id: Opaque identifier for this approval round (REST/WS clients).
    """

    future: asyncio.Future[list[str]]
    prompt_generation: int | None = None
    gate_id: str = field(default_factory=_new_approval_gate_id)


class OperationStatus(str, Enum):
    """Lifecycle states for a project operation.

    Terminal states: ``COMPLETED``, ``PR_SUBMITTED``, ``FAILED``,
    ``EXPIRED``, ``CANCELLED``.

    Attributes:
        QUEUED: Operation is queued for execution.
        CLONING: Repository is being cloned.
        SCANNING: Engine is scanning the project.
        ASSESSED: Assessment pause (ADR-064); findings ready, awaiting begin-remediate.
        AWAITING_AI_TRIAGE: AI escalation triage; candidates ready, awaiting escalate-ai.
        AWAITING_APPROVAL: AI / Tier 1 proposals require user review.
        APPLYING: Approved fixes are being applied.
        COMPLETED: Operation finished successfully.
        SUBMITTING_PR: Pull request is being created.
        PR_SUBMITTED: Pull request was created.
        FAILED: Operation encountered an error.
        EXPIRED: Operation session expired.
        CANCELLED: Operation was cancelled by the user.
    """

    QUEUED = "queued"
    CLONING = "cloning"
    SCANNING = "scanning"
    ASSESSED = "assessed"
    AWAITING_AI_TRIAGE = "awaiting_ai_triage"
    AWAITING_APPROVAL = "awaiting_approval"
    APPLYING = "applying"
    COMPLETED = "completed"
    SUBMITTING_PR = "submitting_pr"
    PR_SUBMITTED = "pr_submitted"
    FAILED = "failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


TERMINAL_STATUSES: frozenset[OperationStatus] = frozenset(
    {
        OperationStatus.COMPLETED,
        OperationStatus.PR_SUBMITTED,
        OperationStatus.FAILED,
        OperationStatus.EXPIRED,
        OperationStatus.CANCELLED,
    }
)


@dataclass
class ProgressEntry:
    """Single progress log entry from the engine.

    Attributes:
        phase: Processing phase name (e.g. ``parsing``, ``validating``).
        message: Human-readable progress message.
        timestamp: UTC ISO-8601 timestamp.
        progress: Optional 0–100 percent.
        level: Optional severity/verbosity level.
        budget_seconds: Remaining operation budget seconds (ADR-068).
        ai_completed: AI proposals completed in current phase (ADR-068).
        ai_total: Total AI proposals in current phase (ADR-068).
    """

    phase: str
    message: str
    timestamp: str
    progress: float | None = None
    level: int | None = None
    budget_seconds: int | None = None
    ai_completed: int | None = None
    ai_total: int | None = None


@dataclass
class Proposal:
    """AI remediation proposal from Engine.

    Attributes:
        id: Unique proposal identifier.
        rule_id: Rule that triggered this proposal.
        file: Target file path.
        tier: Remediation tier (1 = deterministic, 2 = AI).
        confidence: 0.0–1.0 confidence score.
        explanation: Human-readable rationale.
        diff_hunk: Unified diff showing the proposed change.
        status: Working-set / analytics status — commonly ``proposed``,
            ``pending``, ``approved``, ``declined``, or ``rejected``
            (see draft proposal allowlist).
        source: Proposal source (e.g. ``deterministic`` or ``ai``).
        path: Stable node identity path when available.
        node_type: ContentGraph NodeType value (task, block, play, …).
        suggestion: Suggested replacement text.
        line_start: Starting line number in the file.
        line_end: Ending line number in the file (0 when unknown).
        before_text: Node YAML before the proposed change.
        after_text: Node YAML after the proposed change.
    """

    id: str
    rule_id: str
    file: str
    tier: int = 0
    confidence: float = 0.0
    explanation: str = ""
    diff_hunk: str = ""
    status: str = "proposed"
    source: str = ""
    path: str = ""
    node_type: str = ""
    suggestion: str = ""
    line_start: int = 0
    line_end: int = 0
    before_text: str = ""
    after_text: str = ""


@dataclass
class OperationResult:
    """Aggregated result of a completed operation.

    Attributes:
        total_violations: Total violations found.
        fixable: Number of auto-fixable violations.
        ai_proposed: Number of AI proposals sent.
        ai_declined: Number declined by confidence filter.
        ai_accepted: Number accepted by the user.
        manual_review: Remaining violations needing manual review.
        remediated_count: Total violations remediated.
        fixed_violations: Details of each fixed violation.
        patches: File patches produced by remediation.
    """

    total_violations: int = 0
    fixable: int = 0
    ai_proposed: int = 0
    ai_declined: int = 0
    ai_accepted: int = 0
    manual_review: int = 0
    remediated_count: int = 0
    fixed_violations: list[dict[str, Any]] = field(default_factory=list)
    patches: list[dict[str, str]] = field(default_factory=list)


class OperationFinding(TypedDict):
    """Finding fields sent to assessment and AI triage clients.

    Attributes:
        rule_id: Rule that emitted the finding.
        severity: Gateway severity label.
        message: Finding description.
        file: Repository-relative source path.
        line: One-based source line when available.
        path: Content graph path or node identity.
        node_type: Content graph node type when available.
        remediation_class: Numeric protobuf remediation class.
        source: Validator that emitted the finding.
        original_yaml: Original node source.
        fixed_yaml: Rewritten node source when available.
        co_fixes: Other rules addressed by the same change.
        node_line_start: One-based node start when available.
    """

    rule_id: str
    severity: str
    message: str
    file: str
    line: int | None
    path: str
    node_type: str
    remediation_class: int
    source: str
    original_yaml: str
    fixed_yaml: str
    co_fixes: list[str]
    node_line_start: int | None


@dataclass
class OperationState:
    """Full mutable state of a single project operation.

    Managed exclusively by the ``OperationRegistry``.  SSE clients
    receive serialised snapshots and delta events derived from this
    state.

    Attributes:
        operation_id: Unique operation identifier (UUID hex).
        project_id: Owning project UUID.
        scan_id: Engine scan identifier.
        status: Current lifecycle state.
        scan_type: ``check`` or ``remediate``.
        started_at: UTC datetime when the operation was created.
        progress: Append-only progress log.
        proposals: Set when status is ``awaiting_approval``.
        findings: Content violations at assess pause (ADR-064).
        ai_triage_candidates: AI-candidate findings for escalation triage.
        result: Set when status is ``completed``.
        pr_url: Set when status is ``pr_submitted``.
        error: Set when status is ``failed``.
        error_code: Machine-readable failure code when status is ``failed`` (ADR-068).
        operation_budget_seconds: Creation-time operation budget from ``SessionCreated`` (ADR-068).
        clone_commit: HEAD SHA of the cloned repository.
        grpc_task: The background asyncio.Task driving Engine.
        approval_gate: Immutable gate pairing ``POST /approve`` with the driver
            prompt generation active when proposals were offered.
        approval_gate_lock: Serializes gate replacement and ``/approve`` commits.
        begin_remediate_future: Resolved by ``POST /begin-remediate`` (ADR-064).
        escalate_ai_future: Resolved by ``POST /escalate-ai`` with target dicts.
        sse_subscribers: One queue per connected SSE client.
        start_request_id: Optional client request identifier for matching the accepted operation.
        changed: Event signalled on operation state changes.
    """

    operation_id: str
    project_id: str
    scan_id: str
    status: OperationStatus
    scan_type: str
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    progress: list[ProgressEntry] = field(default_factory=list)
    proposals: list[Proposal] | None = None
    findings: list[dict[str, object]] | None = None
    ai_triage_candidates: list[dict[str, object]] | None = None
    result: OperationResult | None = None
    pr_url: str | None = None
    error: str | None = None
    error_code: str | None = None
    operation_budget_seconds: int | None = None
    clone_commit: str = ""
    grpc_task: asyncio.Task[Any] | None = field(default=None, repr=False)
    approval_gate: ApprovalGate | None = field(default=None, repr=False)
    approval_gate_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    begin_remediate_future: asyncio.Future[None] | None = field(default=None, repr=False)
    escalate_ai_future: asyncio.Future[list[dict[str, Any]]] | None = field(default=None, repr=False)
    sse_subscribers: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list, repr=False)
    start_request_id: str | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)

    def notify_changed(self) -> None:
        """Wake consumers waiting for a lifecycle change on this operation."""
        self.changed.set()

    async def wait_changed(self) -> None:
        """Wait until this operation changes, then clear the notification."""
        event = self.changed
        await event.wait()
        event.clear()

    def to_snapshot(self) -> dict[str, Any]:
        """Serialise the full state for an SSE ``snapshot`` event or REST ``GET /``.

        Returns:
            JSON-serialisable dictionary.
        """
        data: dict[str, Any] = {
            "operation_id": self.operation_id,
            "project_id": self.project_id,
            "scan_id": self.scan_id,
            "status": self.status.value,
            "scan_type": self.scan_type,
            "start_request_id": self.start_request_id,
            "started_at": self.started_at.isoformat(),
            "progress": [
                {
                    "phase": p.phase,
                    "message": p.message,
                    "timestamp": p.timestamp,
                    "progress": p.progress,
                    "level": p.level,
                    "budget_seconds": p.budget_seconds,
                    "ai_completed": p.ai_completed,
                    "ai_total": p.ai_total,
                }
                for p in self.progress
            ],
        }
        if self.proposals is not None:
            data["proposals"] = [
                {
                    "id": p.id,
                    "rule_id": p.rule_id,
                    "file": p.file,
                    "tier": p.tier,
                    "confidence": p.confidence,
                    "explanation": p.explanation,
                    "diff_hunk": p.diff_hunk,
                    "status": p.status,
                    "source": p.source,
                    "path": p.path,
                    "node_type": p.node_type,
                    "suggestion": p.suggestion,
                    "line_start": p.line_start,
                    "line_end": p.line_end,
                    "before_text": p.before_text,
                    "after_text": p.after_text,
                }
                for p in self.proposals
            ]
        if self.findings is not None:
            data["findings"] = self.findings
        if self.ai_triage_candidates is not None:
            data["ai_triage_candidates"] = self.ai_triage_candidates
        if self.result is not None:
            data["result"] = {
                "total_violations": self.result.total_violations,
                "fixable": self.result.fixable,
                "ai_proposed": self.result.ai_proposed,
                "ai_declined": self.result.ai_declined,
                "ai_accepted": self.result.ai_accepted,
                "manual_review": self.result.manual_review,
                "remediated_count": self.result.remediated_count,
                "fixed_violations": self.result.fixed_violations,
                "patches": self.result.patches,
            }
        if self.pr_url is not None:
            data["pr_url"] = self.pr_url
        if self.error is not None:
            data["error"] = self.error
        if self.error_code is not None:
            data["error_code"] = self.error_code
        if self.operation_budget_seconds is not None:
            data["operation_budget_seconds"] = self.operation_budget_seconds
        if self.clone_commit:
            data["clone_commit"] = self.clone_commit
        if self.approval_gate is not None:
            # The gate id identifies the approval round even after ``POST /approve``
            # resolves it (Engine acknowledges asynchronously), so clients can
            # scope their decisions and a stale submission still 409s. Readiness
            # is reported separately by ``approval_gate_open``.
            data["approval_gate_id"] = self.approval_gate.gate_id
            data["approval_gate_open"] = not self.approval_gate.future.done()
        return data


class SSEEventType(str, Enum):
    """Server-Sent Event type identifiers.

    Attributes:
        SNAPSHOT: Full state sent on initial SSE connect.
        STATUS_CHANGED: Status transition delta.
        PROGRESS: New progress log entry.
        PROPOSALS: AI proposals delivered.
        FINDINGS: Assessment findings (ADR-064 assess pause).
        AI_TRIAGE: AI escalation candidates (pause before Gate 2).
        PROPOSAL_UPDATED: Optimistic draft status change (ADR-062 Phase 2).
        RESULT: Operation completed with results.
        APPROVAL_ACK: Approval acknowledged.
        PR_CREATED: Pull request URL available.
        ERROR: Operation failed.
    """

    SNAPSHOT = "snapshot"
    STATUS_CHANGED = "status_changed"
    PROGRESS = "progress"
    PROPOSALS = "proposals"
    FINDINGS = "findings"
    AI_TRIAGE = "ai_triage"
    PROPOSAL_UPDATED = "proposal_updated"
    RESULT = "result"
    APPROVAL_ACK = "approval_ack"
    PR_CREATED = "pr_created"
    ERROR = "error_event"


_MUST_DELIVER_EVENT_VALUES: frozenset[str] = frozenset({SSEEventType.RESULT.value, SSEEventType.PR_CREATED.value})
_TERMINAL_STATUS_VALUES: frozenset[str] = frozenset({s.value for s in TERMINAL_STATUSES})


def is_must_deliver(msg: Mapping[str, object]) -> bool:
    """Return whether an SSE message must not be dropped from subscriber queues.

    ``result`` and ``pr_created`` payloads, plus ``status_changed`` events
    carrying a terminal status, are must-deliver for broadcast eviction.
    ``result`` is not stream-closing on its own — see :func:`is_terminal`.

    Args:
        msg: SSE message with ``event`` and ``data`` keys.

    Returns:
        True when the message must be preserved during queue eviction.
    """
    event = msg.get("event")
    if isinstance(event, str) and event in _MUST_DELIVER_EVENT_VALUES:
        return True
    data = msg.get("data") or {}
    if not isinstance(data, dict):
        return False
    status = data.get("status")
    if not isinstance(status, str):
        return False
    return status in _TERMINAL_STATUS_VALUES


def is_terminal(msg: Mapping[str, object]) -> bool:
    """Return whether an SSE message closes the live stream.

    Only ``pr_created`` and ``status_changed`` with a terminal ``status``
    close the stream. ``result`` is must-deliver but non-terminal because
    production emits it before ``status_changed(completed)``.

    Args:
        msg: SSE message with ``event`` and ``data`` keys.

    Returns:
        True when the live SSE loop should close after this message.
    """
    event = msg.get("event")
    if isinstance(event, str) and event == SSEEventType.PR_CREATED.value:
        return True
    data = msg.get("data") or {}
    if not isinstance(data, dict):
        return False
    status = data.get("status")
    if not isinstance(status, str):
        return False
    return status in _TERMINAL_STATUS_VALUES
