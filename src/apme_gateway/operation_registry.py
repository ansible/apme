"""In-memory registry for project operation state (ADR-052).

The ``OperationRegistry`` is the Gateway's authoritative source of truth
for in-flight project operations.  It holds one ``OperationState`` per
project, broadcasts delta events to SSE subscribers, and runs a TTL
reaper to evict terminal states.

Thread-safety is achieved via the GIL + single-threaded asyncio event loop
(all access is from the same loop).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from typing import Any

from apme_gateway.operation_types import (
    TERMINAL_STATUSES,
    ApprovalGate,
    OperationResult,
    OperationState,
    OperationStatus,
    ProgressEntry,
    Proposal,
    SSEEventType,
    is_must_deliver,
)
from apme_gateway.time_utils import now_iso

logger = logging.getLogger(__name__)

_now_iso = now_iso

_DEFAULT_TERMINAL_TTL = 600.0  # 10 minutes

# FindingsReady only advances/refreshes assess-pause; never regress later gates.
_FINDINGS_ALLOWED_STATUSES: frozenset[OperationStatus] = frozenset(
    {
        OperationStatus.QUEUED,
        OperationStatus.CLONING,
        OperationStatus.SCANNING,
        OperationStatus.ASSESSED,
    }
)

# AiTriageReady before / during AI escalation pause (not after Gate 2).
_AI_TRIAGE_ALLOWED_STATUSES: frozenset[OperationStatus] = frozenset(
    {
        OperationStatus.QUEUED,
        OperationStatus.CLONING,
        OperationStatus.SCANNING,
        OperationStatus.ASSESSED,
        OperationStatus.APPLYING,
        OperationStatus.AWAITING_AI_TRIAGE,
    }
)


class OperationRegistry:
    """In-memory store for active project operations.

    At most one non-terminal operation is allowed per project.
    """

    def __init__(self, terminal_ttl: float = _DEFAULT_TERMINAL_TTL) -> None:
        """Initialise the registry.

        Args:
            terminal_ttl: Seconds to retain terminal operations before reaping.
        """
        self._ops: dict[str, OperationState] = {}
        self._by_project: dict[str, str] = {}
        self._terminal_times: dict[str, float] = {}
        self._terminal_ttl = terminal_ttl
        self._reaper_task: asyncio.Task[None] | None = None
        self._project_locks: dict[str, asyncio.Lock] = {}
        self._project_lock_users: dict[str, int] = {}

    @contextlib.asynccontextmanager
    async def project_lock(self, project_id: str) -> AsyncIterator[None]:
        """Serialize project lifecycle work and reclaim idle lock entries.

        Args:
            project_id: Project UUID.

        Yields:
            None: Control while holding the per-project lock.
        """
        lock = self._project_locks.get(project_id)
        if lock is None:
            lock = asyncio.Lock()
            self._project_locks[project_id] = lock
        self._project_lock_users[project_id] = self._project_lock_users.get(project_id, 0) + 1
        acquired = False
        try:
            await lock.acquire()
            acquired = True
            yield
        finally:
            if acquired:
                lock.release()
            users = self._project_lock_users.get(project_id, 0)
            if users <= 1:
                self._project_lock_users.pop(project_id, None)
                if self._project_locks.get(project_id) is lock and not lock.locked():
                    self._project_locks.pop(project_id, None)
            else:
                self._project_lock_users[project_id] = users - 1

    # ── lifecycle ──────────────────────────────────────────────────────

    def start_reaper(self) -> None:
        """Start the background TTL reaper task."""
        if self._reaper_task is None or self._reaper_task.done():
            self._reaper_task = asyncio.create_task(self._reap_loop())

    async def shutdown(self) -> None:
        """Cancel the reaper and clean up all operations."""
        if self._reaper_task and not self._reaper_task.done():
            self._reaper_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reaper_task
        tasks: list[asyncio.Task[Any]] = []
        for op in list(self._ops.values()):
            if op.grpc_task and not op.grpc_task.done():
                op.grpc_task.cancel()
                tasks.append(op.grpc_task)
            for q in op.sse_subscribers:
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait({"_close": True})
            op.sse_subscribers.clear()
        self._ops.clear()
        self._by_project.clear()
        self._terminal_times.clear()
        self._project_locks.clear()
        self._project_lock_users.clear()
        # Await cancelled operation tasks so their cleanup (closing DB sessions,
        # releasing row/table locks) completes before callers dispose the engine.
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    # ── CRUD ──────────────────────────────────────────────────────────

    def create(
        self,
        *,
        operation_id: str,
        project_id: str,
        scan_id: str,
        scan_type: str,
        start_request_id: str | None = None,
    ) -> OperationState:
        """Create a new operation in QUEUED state.

        Args:
            operation_id: Unique operation identifier.
            project_id: Owning project UUID.
            scan_id: Engine scan identifier.
            scan_type: ``check`` or ``remediate``.
            start_request_id: Client request identifier for matching the accepted operation.

        Returns:
            The newly created ``OperationState``.

        Raises:
            ValueError: If the project already has a non-terminal operation.
        """
        existing_op_id = self._by_project.get(project_id)
        if existing_op_id and existing_op_id in self._ops:
            existing = self._ops[existing_op_id]
            if existing.status not in TERMINAL_STATUSES:
                msg = f"Project {project_id} already has an active operation {existing_op_id}"
                raise ValueError(msg)
            self._remove(existing_op_id)

        state = OperationState(
            operation_id=operation_id,
            project_id=project_id,
            scan_id=scan_id,
            status=OperationStatus.QUEUED,
            scan_type=scan_type,
            start_request_id=start_request_id,
        )
        self._ops[operation_id] = state
        self._by_project[project_id] = operation_id
        return state

    def get(self, operation_id: str) -> OperationState | None:
        """Look up an operation by ID.

        Args:
            operation_id: The operation identifier.

        Returns:
            The ``OperationState``, or ``None`` if not found.
        """
        return self._ops.get(operation_id)

    def get_by_project(self, project_id: str) -> OperationState | None:
        """Look up the current operation for a project.

        Args:
            project_id: The project UUID.

        Returns:
            The ``OperationState``, or ``None`` if no operation exists.
        """
        op_id = self._by_project.get(project_id)
        if op_id is None:
            return None
        return self._ops.get(op_id)

    def remove_project(self, project_id: str) -> None:
        """Remove a terminal operation snapshot after its project is deleted.

        Args:
            project_id: Deleted project UUID.

        Raises:
            ValueError: If the project still has a non-terminal operation.
        """
        operation = self.get_by_project(project_id)
        if operation is None:
            return
        if operation.status not in TERMINAL_STATUSES:
            raise ValueError("Cannot remove a project with an active operation")
        self._remove(operation.operation_id)

    def list_active(self) -> list[OperationState]:
        """Return all non-terminal operations.

        Returns:
            List of active ``OperationState`` objects.
        """
        return [op for op in self._ops.values() if op.status not in TERMINAL_STATUSES]

    def _remove(self, operation_id: str) -> None:
        """Remove an operation from the registry.

        Args:
            operation_id: The operation to remove.
        """
        op = self._ops.pop(operation_id, None)
        if op is None:
            return
        if op.grpc_task and not op.grpc_task.done():
            op.grpc_task.cancel()
        self._terminal_times.pop(operation_id, None)
        if self._by_project.get(op.project_id) == operation_id:
            del self._by_project[op.project_id]
        op.notify_changed()
        for q in op.sse_subscribers:
            with contextlib.suppress(asyncio.QueueFull):
                q.put_nowait({"_close": True})
        op.sse_subscribers.clear()

    # ── state transitions ─────────────────────────────────────────────

    def transition(
        self,
        operation_id: str,
        new_status: OperationStatus,
        *,
        error: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Move an operation to a new status and broadcast the change.

        Args:
            operation_id: The operation to transition.
            new_status: Target status.
            error: Optional failure message stored on the state.
            error_code: Optional machine-readable failure code.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        old_status = op.status
        op.status = new_status
        op.notify_changed()
        payload: dict[str, Any] = {
            "status": new_status.value,
            "previous": old_status.value,
        }
        if error is not None:
            op.error = error
            payload["error"] = error
        if error_code is not None:
            op.error_code = error_code
            payload["error_code"] = error_code
        if new_status in TERMINAL_STATUSES:
            self._terminal_times[operation_id] = time.monotonic()
        logger.info(
            "Operation %s: %s → %s (project %s)",
            operation_id[:12],
            old_status.value,
            new_status.value,
            op.project_id[:12],
        )
        self._broadcast(op, SSEEventType.STATUS_CHANGED, payload)

    def set_operation_budget(self, operation_id: str, budget_seconds: int) -> None:
        """Store creation-time operation budget and broadcast to SSE clients (ADR-068).

        Args:
            operation_id: The operation to update.
            budget_seconds: Total operation budget from ``SessionCreated``.
        """
        op = self._ops.get(operation_id)
        if op is None or budget_seconds <= 0:
            return
        op.operation_budget_seconds = budget_seconds
        op.notify_changed()
        self._broadcast(
            op,
            SSEEventType.STATUS_CHANGED,
            {
                "status": op.status.value,
                "previous": op.status.value,
                "operation_budget_seconds": budget_seconds,
            },
        )

    def add_progress(self, operation_id: str, entry: ProgressEntry) -> None:
        """Append a progress entry and broadcast it.

        Args:
            operation_id: The operation to update.
            entry: The progress log entry.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        op.progress.append(entry)
        op.notify_changed()
        self._broadcast(
            op,
            SSEEventType.PROGRESS,
            {
                "phase": entry.phase,
                "message": entry.message,
                "timestamp": entry.timestamp,
                "progress": entry.progress,
                "level": entry.level,
                "budget_seconds": entry.budget_seconds,
                "ai_completed": entry.ai_completed,
                "ai_total": entry.ai_total,
            },
        )

    def set_findings(self, operation_id: str, findings: Sequence[Mapping[str, object]]) -> None:
        """Store assessment findings and transition to ASSESSED (ADR-064).

        Creates ``begin_remediate_future`` resolved by ``POST /begin-remediate``.
        Ignores FindingsReady once the operation has left the assess-pause
        window (e.g. ``AWAITING_APPROVAL`` / ``APPLYING``) so a replay cannot
        regress the live state machine.

        Args:
            operation_id: The operation to update.
            findings: Serialised violation dicts from FindingsReady.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        # Terminal or past assess-pause: ignore out-of-order / replayed findings.
        if op.status not in _FINDINGS_ALLOWED_STATUSES:
            return
        op.findings = [dict(finding) for finding in findings]
        # Resume may re-emit FindingsReady; do not replace a future the bridge
        # is already awaiting (would leave begin-remediate resolving a dead future).
        if op.begin_remediate_future is None:
            loop = asyncio.get_running_loop()
            op.begin_remediate_future = loop.create_future()
        self.transition(operation_id, OperationStatus.ASSESSED)
        self._broadcast(op, SSEEventType.FINDINGS, {"findings": op.findings})

    def set_ai_triage(self, operation_id: str, candidates: Sequence[Mapping[str, object]]) -> None:
        """Store AI escalation candidates and transition to AWAITING_AI_TRIAGE.

        Creates ``escalate_ai_future`` resolved by ``POST /escalate-ai``.

        Args:
            operation_id: The operation to update.
            candidates: Serialised AI-candidate violation dicts.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        if op.status not in _AI_TRIAGE_ALLOWED_STATUSES:
            return
        # After escalate-ai, status is APPLYING while the bridge may still hold
        # a done future (cleared only after drain). Ignore late/replayed
        # AiTriageReady in that window so we do not regress to triage.
        if op.status == OperationStatus.APPLYING and op.ai_triage_candidates is not None:
            fut = op.escalate_ai_future
            if fut is None or fut.done():
                return
        if op.begin_remediate_future is not None and not op.begin_remediate_future.done():
            op.begin_remediate_future.set_result(None)
        op.ai_triage_candidates = [dict(candidate) for candidate in candidates]
        if op.escalate_ai_future is None:
            loop = asyncio.get_running_loop()
            op.escalate_ai_future = loop.create_future()
        self.transition(operation_id, OperationStatus.AWAITING_AI_TRIAGE)
        self._broadcast(
            op,
            SSEEventType.AI_TRIAGE,
            {"candidates": op.ai_triage_candidates},
        )

    async def set_proposals(
        self,
        operation_id: str,
        proposals: list[Proposal],
        *,
        prompt_generation: int | None = None,
    ) -> None:
        """Store proposals and transition to AWAITING_APPROVAL.

        Also creates an immutable ``approval_gate`` that ``POST /approve`` resolves.

        Args:
            operation_id: The operation to update.
            proposals: List of AI proposals.
            prompt_generation: Driver prompt generation for this approval gate.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        loop = asyncio.get_running_loop()
        async with op.approval_gate_lock:
            if op.begin_remediate_future is not None and not op.begin_remediate_future.done():
                op.begin_remediate_future.set_result(None)
            if op.escalate_ai_future is not None and not op.escalate_ai_future.done():
                op.escalate_ai_future.set_result([])
            op.proposals = proposals
            old_gate = op.approval_gate
            if old_gate is not None and not old_gate.future.done():
                old_gate.future.set_result([])
            op.approval_gate = ApprovalGate(
                future=loop.create_future(),
                prompt_generation=prompt_generation,
            )
        self.transition(operation_id, OperationStatus.AWAITING_APPROVAL)
        gate = op.approval_gate
        gate_id = gate.gate_id if gate is not None else None
        # Compute openness at broadcast time: /approve can resolve the fresh
        # gate between lock release and this broadcast.
        gate_open = gate is not None and not gate.future.done()
        self._broadcast(
            op,
            SSEEventType.PROPOSALS,
            {
                "proposals": [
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
                    for p in proposals
                ],
                **({"approval_gate_id": gate_id, "approval_gate_open": gate_open} if gate_id is not None else {}),
            },
        )

    def broadcast_proposal_updated(self, operation_id: str, proposals: list[dict[str, Any]]) -> None:
        """Broadcast optimistic draft updates (ADR-062 Phase 2).

        Args:
            operation_id: The operation to notify.
            proposals: Updated proposal detail dicts.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        self._broadcast(op, SSEEventType.PROPOSAL_UPDATED, {"proposals": proposals})

    def set_result(self, operation_id: str, result: OperationResult) -> None:
        """Store the operation result and broadcast it to SSE subscribers.

        Does not transition to ``COMPLETED``; callers finalize persistence first.

        Args:
            operation_id: The operation to update.
            result: Aggregated operation result.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        op.result = result
        op.notify_changed()
        self._broadcast(
            op,
            SSEEventType.RESULT,
            {
                "total_violations": result.total_violations,
                "fixable": result.fixable,
                "ai_proposed": result.ai_proposed,
                "ai_declined": result.ai_declined,
                "ai_accepted": result.ai_accepted,
                "manual_review": result.manual_review,
                "remediated_count": result.remediated_count,
                "fixed_violations": result.fixed_violations,
                "patches": result.patches,
            },
        )

    def set_pr_url(self, operation_id: str, pr_url: str) -> None:
        """Store the PR URL and transition to PR_SUBMITTED.

        Clears any error retained from an earlier submit attempt so a
        successful retry does not expose a stale failure next to the URL.

        Args:
            operation_id: The operation to update.
            pr_url: URL of the created pull request.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        op.pr_url = pr_url
        op.error = None
        op.error_code = None
        self.transition(operation_id, OperationStatus.PR_SUBMITTED)
        self._broadcast(op, SSEEventType.PR_CREATED, {"pr_url": pr_url})

    # ── SSE subscriber management ─────────────────────────────────────

    def subscribe(self, operation_id: str) -> asyncio.Queue[dict[str, Any]] | None:
        """Add an SSE subscriber queue for an operation.

        Args:
            operation_id: The operation to subscribe to.

        Returns:
            An asyncio.Queue that will receive delta events,
            or ``None`` if the operation does not exist.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return None
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        op.sse_subscribers.append(q)
        return q

    def unsubscribe(self, operation_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove an SSE subscriber queue.

        Args:
            operation_id: The operation the queue belongs to.
            queue: The queue to remove.
        """
        op = self._ops.get(operation_id)
        if op is None:
            return
        with contextlib.suppress(ValueError):
            op.sse_subscribers.remove(queue)

    # ── internal helpers ──────────────────────────────────────────────

    def _broadcast(self, op: OperationState, event_type: SSEEventType, data: dict[str, Any]) -> None:
        """Push an event to all SSE subscriber queues for an operation.

        Terminal broadcasts (``result`` / ``pr_created`` / terminal
        ``status_changed``) are must-deliver: when a slow subscriber's
        queue is full, the oldest non-terminal delta is dropped to make
        room instead of evicting the subscriber and losing the terminal
        message. A queued terminal is evicted only when the queue holds
        nothing else.

        Args:
            op: The operation state.
            event_type: SSE event type identifier.
            data: Event payload.
        """
        msg = {"event": event_type.value, "data": data}
        must_deliver = is_must_deliver(msg)
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in op.sse_subscribers:
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                if not must_deliver:
                    dead.append(q)
                    logger.warning("Dropping slow SSE subscriber for operation %s", op.operation_id[:12])
                    continue
                # Must-deliver terminal: drop oldest non-terminals first so
                # a queued result (with patches) survives a trailing bare
                # status. Drain synchronously with no await between get and
                # put, so the re-queue below cannot raise QueueFull.
                buffered: list[dict[str, Any]] = []
                with contextlib.suppress(asyncio.QueueEmpty):
                    while True:
                        buffered.append(q.get_nowait())
                while q.maxsize > 0 and len(buffered) >= q.maxsize:
                    for index, item in enumerate(buffered):
                        if not is_must_deliver(item):
                            del buffered[index]
                            break
                    else:
                        del buffered[0]
                for item in buffered:
                    q.put_nowait(item)
                q.put_nowait(msg)
        for q in dead:
            with contextlib.suppress(ValueError):
                op.sse_subscribers.remove(q)

    async def _reap_loop(self) -> None:
        """Periodically evict terminal operations past their TTL."""
        while True:
            await asyncio.sleep(30)
            now = time.monotonic()
            expired = [op_id for op_id, ts in self._terminal_times.items() if (now - ts) >= self._terminal_ttl]
            for op_id in expired:
                logger.debug("Reaping terminal operation %s", op_id[:12])
                self._remove(op_id)


_registry: OperationRegistry | None = None


def get_operation_registry() -> OperationRegistry:
    """Return the global singleton ``OperationRegistry``.

    Creates one on first call.

    Returns:
        The global registry instance.
    """
    global _registry  # noqa: PLW0603
    if _registry is None:
        _registry = OperationRegistry()
    return _registry
