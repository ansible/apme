"""REST + SSE endpoints for project operations (ADR-052).

Provides ``POST``, ``GET``, ``POST /approve``, ``POST /begin-remediate``,
``POST /escalate-ai``, ``POST /cancel``, ``POST /submit``, and
``GET /events`` under ``/api/v1/projects/{project_id}/operation``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from apme.v1.common_pb2 import Violation
from apme.v1.engine_pb2 import SessionEvent
from apme_engine.graph.severity import severity_from_proto, severity_to_label
from apme_gateway.api.schemas import SubmitRequest, SubmitResponse
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import PatchedFile, Scan
from apme_gateway.operation_registry import get_operation_registry
from apme_gateway.operation_types import (
    TERMINAL_STATUSES,
    ApprovalGate,
    OperationFinding,
    OperationResult,
    OperationState,
    OperationStatus,
    ProgressEntry,
    Proposal,
    is_must_deliver,
    is_terminal,
)
from apme_gateway.scm.repo_url import normalize_repo_url
from apme_gateway.time_utils import now_iso

if TYPE_CHECKING:
    from apme_gateway.scan.operator_queue import OperatorAnswerQueue

logger = logging.getLogger(__name__)

operation_router = APIRouter(prefix="/api/v1/projects/{project_id}/operation")
project_scan_router = APIRouter(prefix="/api/v1/projects/{project_id}")


async def _retire_approval_gate_on_timeout(
    state: OperationState,
    gate: ApprovalGate,
    project_id: str,
) -> None:
    """Gate-commit decline-all and resolve the gate on operator timeout.

    Args:
        state: Operation awaiting approval.
        gate: Immutable approval gate for the current prompt.
        project_id: Project identifier for persistence.
    """
    from apme_gateway.proposals.draft import commit_gate_decisions  # noqa: PLC0415

    offered = [p.id for p in (state.proposals or [])]
    try:
        async with get_session() as db:
            await commit_gate_decisions(
                db,
                scan_id=state.scan_id,
                project_id=project_id,
                approved_engine_ids=[],
                offered_engine_ids=offered,
            )
            await db.commit()
    except Exception:
        logger.exception("Decline-all gate commit failed for project %s", project_id[:12])
    finally:
        if not gate.future.done():
            gate.future.set_result([])


async def _forward_approval_gate_result(
    op: OperationState,
    approval_queue: OperatorAnswerQueue[list[str]] | None,
) -> bool:
    """Forward one resolved approval gate to the driver queue (bridge step).

    Single-step form of the ``_approval_bridge`` approve arm, extracted so
    tests drive the production path instead of reimplementing it: waits for
    the operation's current gate future, enqueues the approved ids tagged
    with the gate's prompt generation, and clears the gate when it has not
    been superseded meanwhile.

    Args:
        op: Registry operation state holding the approval gate.
        approval_queue: Driver answer queue, if the run uses operator approval.

    Returns:
        True when a gate was forwarded; False when there was no gate.

    Raises:
        asyncio.CancelledError: Propagates bridge-task cancellation (the
            caller breaks its loop, as before).
    """  # noqa: DOC502 -- CancelledError propagates from `await gate.future`
    gate = op.approval_gate
    if gate is None:
        return False
    ids = await gate.future
    if approval_queue is not None:
        await approval_queue.put(
            ids,
            for_generation=gate.prompt_generation,
        )
    if op.approval_gate is gate:
        op.approval_gate = None
    return True


# ── Request / Response schemas ────────────────────────────────────────


class OperateRequest(BaseModel):  # type: ignore[misc]
    """Body for ``POST /operate``.

    Attributes:
        action: ``check`` or ``remediate``.
        options: Additional operation options.
        start_request_id: Client-generated correlation ID for recovering an ambiguous start.
        scm_token: Request-scoped credential for the project clone.
        scm_token_repo_url: Required clone identity when a request credential is supplied.
        scm_token_fallback: Use the request credential after configured credentials when True.
        abandon_working_set: When True, allow a new remediate to flush an
            interactive draft working set (ADR-062 Phase 2).
    """

    action: str = Field(..., pattern="^(check|remediate)$")
    options: dict[str, Any] = Field(default_factory=dict)
    start_request_id: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    scm_token: SecretStr | None = None
    scm_token_repo_url: str | None = None
    scm_token_fallback: bool = False
    abandon_working_set: bool = False


class OperateResponse(BaseModel):  # type: ignore[misc]
    """Response for ``POST /operate``.

    Attributes:
        operation_id: The new operation's unique identifier.
    """

    operation_id: str


class ProjectScanAccepted(OperateResponse):
    """Identifiers for an asynchronously accepted project check.

    Attributes:
        scan_id: Identifier used to retrieve persisted scan results.
    """

    scan_id: str


class ApproveRequest(BaseModel):  # type: ignore[misc]
    """Body for ``POST /approve``.

    Attributes:
        approved_ids: List of proposal IDs the user accepted.
        approval_gate_id: Gate identifier from the proposals snapshot/SSE event.
        strict_unknown_ids: Opt in to stale-selection protection: reject with
            409 when every named id is unknown to the current round. Defaults
            to False, preserving the v1 contract (ADR-060) where unknown ids
            are ignored and a fully-unknown decision set commits decline-all.
    """

    approved_ids: list[str] = Field(default_factory=list)
    approval_gate_id: str | None = None
    strict_unknown_ids: bool = False


class DraftProposalUpdate(BaseModel):  # type: ignore[misc]
    """One optimistic checkbox update (ADR-062 Phase 2).

    Attributes:
        proposal_id: Gateway ``proposal_id`` or live ``engine_proposal_id``.
        status: pending, approved, or declined (``proposed``/``rejected``
            accepted as synonyms and normalized in ``apply_draft_updates``).
    """

    proposal_id: str
    status: str = Field(..., pattern="^(pending|approved|declined|proposed|rejected)$")


class DraftProposalsRequest(BaseModel):  # type: ignore[misc]
    """Body for ``PATCH /proposals``.

    Attributes:
        updates: Status updates for working-set proposals.
    """

    updates: list[DraftProposalUpdate] = Field(default_factory=list)


class AiEscalateTargetBody(BaseModel):  # type: ignore[misc]
    """One AI escalation target (path + optional rule_ids).

    Attributes:
        path: Content-graph location path (empty rule_ids = entire path).
        rule_ids: Optional rule filter; omit or empty for the whole path.
    """

    path: str
    rule_ids: list[str] = Field(default_factory=list)


class EscalateAiRequest(BaseModel):  # type: ignore[misc]
    """Body for ``POST /escalate-ai``.

    Attributes:
        targets: Locations (and optional rules) to send to AI. Empty list
            skips AI (session completes without Gate 2 proposals).
    """

    targets: list[AiEscalateTargetBody] = Field(default_factory=list)


# ── REST endpoints ────────────────────────────────────────────────────


@operation_router.post("", status_code=201)  # type: ignore[untyped-decorator]
async def initiate_operation(project_id: str, body: OperateRequest) -> OperateResponse:
    """Initiate a new check or remediate operation for a project.

    Rejects with 409 if the project already has an active operation, or if
    a remediate would wipe an interactive draft working set without
    ``abandon_working_set=true`` (ADR-062 Phase 2).

    Args:
        project_id: Target project UUID.
        body: Action and options payload.

    Returns:
        The new operation identifier.
    """
    state = await _start_project_operation(project_id, body)
    return OperateResponse(operation_id=state.operation_id)


@project_scan_router.post(  # type: ignore[untyped-decorator]
    "/scans",
    status_code=202,
    responses={
        202: {"headers": {"Location": {"description": "Operation status URL", "schema": {"type": "string"}}}},
        404: {"description": "Project not found"},
        409: {"description": "Project already has an active operation"},
    },
)
async def trigger_project_scan(project_id: str, response: Response) -> ProjectScanAccepted:
    """Start an asynchronous check of the project's configured repository and branch.

    Args:
        project_id: Target project UUID.
        response: HTTP response that receives the status URL.

    Returns:
        Operation and scan identifiers. Poll the Location header for status.
    """
    state = await _start_project_operation(project_id, OperateRequest(action="check"))
    response.headers["Location"] = f"/api/v1/projects/{state.project_id}/operation"
    return ProjectScanAccepted(operation_id=state.operation_id, scan_id=state.scan_id)


async def _start_project_operation(project_id: str, body: OperateRequest) -> OperationState:
    """Reserve and start an operation using the project's current configuration.

    Args:
        project_id: Target project UUID.
        body: Action and options payload.

    Returns:
        The newly registered operation state.

    Raises:
        HTTPException: Project missing, active operation, or working set conflict.
    """
    from apme_gateway.config import load_config
    from apme_gateway.scm.tokens import select_usable_scm_token

    async with get_session() as db:
        proj = await q.resolve_project(db, project_id)
    if not proj:
        raise HTTPException(status_code=404, detail="Project not found")

    cfg = load_config()
    registry = get_operation_registry()
    operation_id = uuid.uuid4().hex
    scan_id = uuid.uuid4().hex
    scan_type = body.action

    # Hold the per-project lock across active-check → abandon → create so a
    # concurrent remediate cannot interleave and wipe another op's drafts.
    async with registry.project_lock(proj.id):
        # Deletion uses the same lock. Re-resolve after acquiring it so an
        # operation request that waited behind deletion cannot create work for
        # a project that no longer exists.
        async with get_session() as db:
            proj = await q.resolve_project(db, proj.id)
        if proj is None:
            raise HTTPException(status_code=404, detail="Project not found")
        if body.scm_token:
            if not body.scm_token_repo_url:
                raise HTTPException(status_code=422, detail="A repository URL is required to scope the SCM credential")
            if normalize_repo_url(body.scm_token_repo_url) != normalize_repo_url(proj.repo_url):
                raise HTTPException(
                    status_code=409, detail="Project repository does not match the SCM credential scope"
                )
        prior_op = registry.get_by_project(proj.id)
        if prior_op is not None and prior_op.status not in TERMINAL_STATUSES:
            raise HTTPException(
                status_code=409,
                detail=f"Project already has an active operation {prior_op.operation_id}",
            )
        extra_scan_ids = [prior_op.scan_id] if prior_op is not None else []

        if body.action == "remediate":
            from apme_gateway.proposals.draft import (  # noqa: PLC0415
                abandon_project_drafts,
                project_has_draft_proposals,
            )

            async with get_session() as db:
                has_draft = await project_has_draft_proposals(db, proj.id, extra_scan_ids=extra_scan_ids)
                if has_draft and not body.abandon_working_set:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "working_set_in_progress",
                            "message": "Project has an interactive draft working set; "
                            "retry with abandon_working_set=true to discard it.",
                        },
                    )
                if has_draft and body.abandon_working_set:
                    await abandon_project_drafts(db, proj.id, extra_scan_ids=extra_scan_ids)
                    await db.commit()

        try:
            state = registry.create(
                operation_id=operation_id,
                project_id=proj.id,
                scan_id=scan_id,
                scan_type=scan_type,
                start_request_id=body.start_request_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    request_token = body.scm_token.get_secret_value() if body.scm_token else None

    # A queued operation can be cancelled as soon as it is visible. Assign
    # the task without yielding so cancellation always has a task to stop.
    state.grpc_task = asyncio.create_task(
        _drive_operation(
            operation_id=operation_id,
            project_id=proj.id,
            repo_url=proj.repo_url,
            branch=proj.branch,
            engine_address=cfg.engine_address,
            remediate=scan_type == "remediate",
            options=body.options,
            scan_id=scan_id,
            scm_token=select_usable_scm_token(
                request_token if not body.scm_token_fallback else None,
                proj.scm_token,
                cfg.scm_token,
                request_token if body.scm_token_fallback else None,
            ),
            scm_provider=proj.scm_provider,
        )
    )
    registry.start_reaper()

    return state


@operation_router.get("")  # type: ignore[untyped-decorator]
async def get_operation_state(project_id: str) -> dict[str, Any]:
    """Return the current operation state snapshot for a project.

    Args:
        project_id: Target project UUID.

    Returns:
        Full serialised ``OperationState``.

    Raises:
        HTTPException: 404 if no operation exists for this project.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    return state.to_snapshot()


@operation_router.post("/approve")  # type: ignore[untyped-decorator]
async def approve_proposals(project_id: str, body: ApproveRequest) -> dict[str, str]:
    """Submit approval decisions for live proposals (engine ids).

    Gate-commits Gateway working-set rows (omit = decline) and rolls
    analytics when claimable, then resolves the operation's
    ``approval_gate`` so the background gRPC task can send the approval
    to Engine. ``review_status`` is stamped when violation ids are already
    linked; otherwise FixCompleted stamps after the id bridge. Request /
    response shape is unchanged (ADR-060).

    Args:
        project_id: Target project UUID.
        body: Approved **engine** proposal IDs.

    Returns:
        Confirmation message.

    Raises:
        HTTPException: 404 if no operation, 409 if not in awaiting_approval,
            if the decision was already submitted, or if the approval
            references a superseded proposal round (stale gate id, or —
            only when ``strict_unknown_ids`` is set — every named
            proposal id is from another round).
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    if state.status != OperationStatus.AWAITING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=f"Operation is in '{state.status.value}', not 'awaiting_approval'",
        )
    gate = state.approval_gate
    if gate is None or gate.future.done():
        raise HTTPException(status_code=409, detail="Approval already submitted")

    async with state.approval_gate_lock:
        if gate.future.done():
            raise HTTPException(status_code=409, detail="Approval already submitted")
        if state.approval_gate is not gate:
            raise HTTPException(
                status_code=409,
                detail="Approval superseded by newer proposals",
            )
        if body.approval_gate_id is not None and body.approval_gate_id != gate.gate_id:
            raise HTTPException(
                status_code=409,
                detail="Approval superseded by newer proposals",
            )

        # Gate commit: mirror omit=reject + analytics before waking Engine.
        # review_status often waits until FixCompleted (stubs lack violation_ids).
        # Scope to this round's offered ids so a later gate does not rewrite prior
        # decisions on the same scan.
        from apme_gateway.proposals.draft import commit_gate_decisions  # noqa: PLC0415

        offered = [p.id for p in (state.proposals or [])]
        offered_set = set(offered)
        approved_set = {str(i) for i in body.approved_ids}
        unknown = sorted(approved_set - offered_set)
        # ADR-060: do not harden /approve into a 400 for unknown ids — prior
        # behavior ignored extras. Log and proceed with the offered intersection.
        if unknown:
            logger.warning(
                "Ignoring %s unknown approve id(s) for project %s (not in offered set)",
                len(unknown),
                project_id[:12],
            )
        # Preserve offered order; only ids that were actually presented this round.
        approved = [pid for pid in offered if pid in approved_set]
        if approved_set and not approved and body.strict_unknown_ids:
            # Opt-in stale-selection protection (the MCP client sets it): a
            # fully-unknown decision set is acting on a superseded round and
            # would otherwise silently decline the currently-open one. v1
            # callers keep the legacy contract — unknown ids are ignored and
            # decline-all commits (ADR-060 forbids changing that 200 to a 409).
            raise HTTPException(
                status_code=409,
                detail="Approval superseded by newer proposals",
            )

        async with get_session() as db:
            await commit_gate_decisions(
                db,
                scan_id=state.scan_id,
                project_id=project_id,
                approved_engine_ids=approved,
                offered_engine_ids=offered,
            )
            await db.commit()

        gate.future.set_result(approved)

    return {"status": "approved"}


@operation_router.post("/begin-remediate")  # type: ignore[untyped-decorator]
async def begin_remediate(project_id: str) -> dict[str, str]:
    """Leave ADR-064 assess pause and enter Gate 1 on the held session.

    Args:
        project_id: Target project UUID.

    Returns:
        Confirmation message.

    Raises:
        HTTPException: 404 if no operation; 409 ``invalid_status`` when not
            ``assessed``; 409 ``session_expired`` when the begin future is
            missing and remediation has not started (client may start a fresh
            remediate). Idempotent: once begun (including after the bridge
            clears the future while still ``ASSESSED``), repeated calls succeed.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    if state.status != OperationStatus.ASSESSED:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "invalid_status",
                "message": f"Operation is in '{state.status.value}', not 'assessed'",
            },
        )
    # Bridge clears begin_remediate_future after wake while status may still be
    # ASSESSED — treat scan_type==remediate as already-begun (idempotent retry).
    if state.begin_remediate_future is None:
        if state.scan_type == "remediate":
            return {"status": "begin_remediate"}
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_expired",
                "message": "Assess session is no longer waiting for begin-remediate; start a new remediate operation.",
            },
        )
    # Idempotent: first click resolves the future; duplicates must not look like expiry.
    if not state.begin_remediate_future.done():
        state.scan_type = "remediate"
        state.begin_remediate_future.set_result(None)
    # Stay ASSESSED until ProposalsReady → AWAITING_APPROVAL (bridge must still
    # observe ASSESSED while awaiting the future). SPA disables Next via loading.
    return {"status": "begin_remediate"}


@operation_router.post("/escalate-ai")  # type: ignore[untyped-decorator]
async def escalate_ai(project_id: str, body: EscalateAiRequest) -> dict[str, str]:
    """Leave AI escalation triage and run AI on the selected targets.

    Args:
        project_id: Target project UUID.
        body: Paths (and optional rule_ids) to escalate; empty skips AI.

    Returns:
        Confirmation message.

    Raises:
        HTTPException: 404 if no operation; 409 ``invalid_status`` when not
            ``awaiting_ai_triage``; 409 ``session_expired`` when the escalate
            future is missing.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    if state.status != OperationStatus.AWAITING_AI_TRIAGE:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "invalid_status",
                "message": (f"Operation is in '{state.status.value}', not 'awaiting_ai_triage'"),
            },
        )
    if state.escalate_ai_future is None:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "session_expired",
                "message": ("AI triage session is no longer waiting for escalate-ai; start a new remediate operation."),
            },
        )
    if not state.escalate_ai_future.done():
        targets = [{"path": t.path, "rule_ids": list(t.rule_ids)} for t in body.targets]
        state.escalate_ai_future.set_result(targets)
    # Leave triage immediately so the SPA shows applying/progress while AI runs
    # (same pattern as approval_ack → APPLYING). Empty targets still APPLYING
    # briefly until SessionResult arrives.
    registry.transition(state.operation_id, OperationStatus.APPLYING)
    return {"status": "escalate_ai"}


@operation_router.patch("/proposals")  # type: ignore[untyped-decorator]
async def patch_draft_proposals(project_id: str, body: DraftProposalsRequest) -> dict[str, Any]:
    """Optimistic draft checkbox updates (ADR-062 Phase 2).

    Updates Gateway ``proposals.status`` and sets ``draft=1``. Does not
    stamp ``review_status``, write analytics, or resolve ``approval_future``.

    Args:
        project_id: Target project UUID.
        body: Draft status updates (gateway or engine proposal ids).

    Returns:
        Updated proposal summaries.

    Raises:
        HTTPException: 404/409 on missing operation or bad state; 400 on bad ids.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    if state.status != OperationStatus.AWAITING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=f"Operation is in '{state.status.value}', not 'awaiting_approval'",
        )

    from apme_gateway.proposals.draft import apply_draft_updates  # noqa: PLC0415
    from apme_gateway.proposals.flush import proposal_to_detail_dict  # noqa: PLC0415

    updates = [{"proposal_id": u.proposal_id, "status": u.status} for u in body.updates]
    try:
        async with get_session() as db:
            rows = await apply_draft_updates(db, scan_id=state.scan_id, updates=updates)
            await db.commit()
            payloads = [proposal_to_detail_dict(r) for r in rows]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # Mirror onto in-memory registry proposals when engine ids match.
    if state.proposals:
        by_engine = {p.id: p for p in state.proposals}
        for item in payloads:
            eng = str(item.get("engine_proposal_id") or "")
            if eng and eng in by_engine:
                by_engine[eng].status = str(item.get("status") or by_engine[eng].status)

    registry.broadcast_proposal_updated(state.operation_id, payloads)
    return {"updated": payloads}


@operation_router.post("/cancel")  # type: ignore[untyped-decorator]
async def cancel_operation(project_id: str) -> dict[str, str]:
    """Cancel an in-flight operation.

    Args:
        project_id: Target project UUID.

    Returns:
        Confirmation message.

    Raises:
        HTTPException: 404 if no operation, 409 if already terminal.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")
    if state.status in TERMINAL_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Operation already in terminal state '{state.status.value}'",
        )
    # Mark cancelled first so the approval bridge will not enqueue BeginRemediate
    # after waking on a cancelled begin future.
    registry.transition(state.operation_id, OperationStatus.CANCELLED)
    if state.grpc_task and not state.grpc_task.done():
        state.grpc_task.cancel()
    if state.approval_gate is not None and not state.approval_gate.future.done():
        async with state.approval_gate_lock:
            if state.approval_gate is not None and not state.approval_gate.future.done():
                state.approval_gate.future.set_result([])
    if state.begin_remediate_future and not state.begin_remediate_future.done():
        state.begin_remediate_future.cancel()
    if state.escalate_ai_future and not state.escalate_ai_future.done():
        state.escalate_ai_future.cancel()
    return {"status": "cancelled"}


async def _renew_scm_publish_claim(scan_id: str, claim_token: str) -> None:
    """Keep an SCM publish claim alive while its submit is still running.

    The claim TTL only expires an abandoned publisher because this heartbeat
    refreshes the timestamp every third of the TTL until cancelled. A
    transient renewal error is logged and retried on the next interval;
    renewal stops only when the claim was lost (renewed is False) or the
    task is cancelled.

    Args:
        scan_id: Scan (activity) whose claim is held.
        claim_token: Token identifying this submit's claim.

    Raises:
        asyncio.CancelledError: When the submit finishes and cancels the heartbeat.
    """
    interval = max(1, q.SCM_CLAIM_TTL_SECONDS // 3)
    while True:
        await asyncio.sleep(interval)
        try:
            async with get_session() as db:
                renewed = await q.renew_scan_scm_publish(db, scan_id, claim_token=claim_token)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Failed to renew SCM publish claim for scan %s; retrying", scan_id)
            continue
        if not renewed:
            logger.warning("Lost SCM publish claim for scan %s; stopping renewal", scan_id)
            return


def _complete_live_operation_for_submit(
    state: OperationState | None,
    *,
    error: str | None = None,
) -> None:
    """Return a live operation to COMPLETED after a submit attempt.

    Args:
        state: Live operation state, if submitting a live activity.
        error: Optional failure detail to retain on the operation.
    """
    if state is None:
        return
    get_operation_registry().transition(state.operation_id, OperationStatus.COMPLETED, error=error)


async def _finalize_live_operation_from_publish(
    state: OperationState | None,
    scan_id: str,
    *,
    claim_token: str,
    fallback_error: str,
) -> str | None:
    """Finalize a live operation from the stored SCM publish state.

    Used when a submit cannot finish normally (SCM error, persistence error,
    or a claim reclaimed by a newer submit). A live operation must never
    stay in ``SUBMITTING_PR``, and it must not report a failure when the
    publish actually completed: a stored PR URL wins and moves the
    operation to ``PR_SUBMITTED``. When a newer submit still owns an
    in-flight claim, the operation returns to ``COMPLETED`` with an
    in-progress error (the newer owner may have no live state to finalize
    it), and only otherwise is *fallback_error* kept.

    Args:
        state: Live operation state, or None for a historical activity.
        scan_id: Scan (activity) whose publish state is read.
        claim_token: Claim token held by this submit.
        fallback_error: Error to keep when no newer publish result exists.

    Returns:
        The stored PR URL when one exists, else None.
    """
    try:
        async with get_session() as db:
            scan = await q.get_scan(db, scan_id)
    except Exception:
        logger.exception("Failed to read SCM publish state for scan %s", scan_id)
        if state is not None:
            _complete_live_operation_for_submit(state, error=fallback_error)
        return None

    pr_url: str | None = scan.pr_url if scan is not None else None
    if state is None:
        return pr_url

    registry = get_operation_registry()
    if pr_url:
        registry.set_pr_url(state.operation_id, pr_url)
        return pr_url
    if scan is None:
        _complete_live_operation_for_submit(state, error="Activity not found")
        return None
    if scan.scm_publish_claim_token not in (None, claim_token):
        registry.transition(
            state.operation_id,
            OperationStatus.COMPLETED,
            error="SCM publish is in progress under a newer submit",
            error_code="scm_publish_in_progress",
        )
        return None
    _complete_live_operation_for_submit(state, error=fallback_error)
    return None


@operation_router.post("/submit")  # type: ignore[untyped-decorator]
async def submit_operation(
    project_id: str,
    body: SubmitRequest | None = None,
) -> SubmitResponse:
    """Push patched files to a branch and optionally open a PR (ADR-050).

    This is the unified SCM submit endpoint that replaces the former
    ``/activity/{id}/pull-request`` and ``/operation/create-pr`` endpoints.

    Two modes:

    - **Live operation** (no ``activity_id``): uses the in-memory
      ``OperationRegistry`` for the project — requires a completed
      remediation operation.
    - **Historical activity** (``activity_id`` provided): loads patched
      files from the database — works for any past remediation that still
      has stored patches.

    Args:
        project_id: Target project UUID.
        body: Optional submit options (branch name, create_pr flag, etc.).

    Returns:
        Branch, commit SHA, optional PR URL, and provider.

    Raises:
        HTTPException: 404/409/422/502 depending on state.
    """
    from apme_gateway.config import load_config
    from apme_gateway.scm import detect_provider, get_provider
    from apme_gateway.scm.tokens import select_usable_scm_token

    if body is None:
        body = SubmitRequest()

    cfg = load_config()

    if body.activity_id:
        scan_id, state = body.activity_id, None
    else:
        scan_id, state = _resolve_live_operation(project_id)

    async with get_session() as db:
        scan = await q.get_scan(db, scan_id)
        if scan is None:
            _complete_live_operation_for_submit(state)
            raise HTTPException(status_code=404, detail="Activity not found")

        if body.activity_id and scan.project_id != project_id:
            raise HTTPException(
                status_code=404,
                detail="Activity does not belong to this project",
            )

        if body.activity_id and scan.scan_type != "remediate":
            raise HTTPException(
                status_code=409,
                detail="Submit requires a remediate activity",
            )

        if scan.pr_url:
            if state:
                get_operation_registry().set_pr_url(state.operation_id, scan.pr_url)
            raise HTTPException(
                status_code=409,
                detail=f"PR already created for this activity: {scan.pr_url}",
            )

        project = await q.get_project(db, project_id)
        if project is None:
            _complete_live_operation_for_submit(state)
            raise HTTPException(status_code=404, detail="Project not found")

        patched = await q.get_patched_files(db, scan_id)
        if not patched:
            _complete_live_operation_for_submit(state)
            raise HTTPException(status_code=404, detail="No patched files found")

    inline_token = body.scm_token.strip() if body.scm_token else None
    token = select_usable_scm_token(inline_token, project.scm_token, cfg.scm_token)
    if not token:
        _complete_live_operation_for_submit(state)
        raise HTTPException(status_code=422, detail="No SCM token configured")

    provider_type = project.scm_provider or detect_provider(project.repo_url)
    if not provider_type:
        _complete_live_operation_for_submit(state)
        raise HTTPException(
            status_code=422,
            detail=f"Cannot detect SCM provider from URL: {project.repo_url}",
        )

    api_base: str | None = None
    from apme_gateway.scm.urls import (
        resolve_bitbucket_api_url,
        resolve_gitlab_api_url,
    )

    api_base_resolvers: dict[str, tuple[str, Any]] = {
        "github": (cfg.github_api_url, _resolve_github_api_base),
        "gitlab": (cfg.gitlab_api_url, resolve_gitlab_api_url),
        "bitbucket": (cfg.bitbucket_api_url, resolve_bitbucket_api_url),
    }
    resolver_entry = api_base_resolvers.get(provider_type)
    if resolver_entry is not None:
        configured, resolve = resolver_entry
        try:
            api_base = resolve(configured, project.repo_url)
        except ValueError as exc:
            _complete_live_operation_for_submit(state)
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        provider = get_provider(provider_type, api_base_url=api_base)
    except ValueError as exc:
        _complete_live_operation_for_submit(state)
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Atomic claim before any SCM side effect so concurrent submits cannot
    # both reach create_branch / push_files / create_pull_request (issue #617).
    # All validation above this point can fail without leaving a claim behind.
    async with get_session() as db:
        claim = await q.claim_scan_for_scm_publish(db, scan_id)
    if not claim.claimed:
        if claim.reason == "pr_exists":
            # Surface the stored URL in the error only: a losing submit must
            # not mutate the shared operation (the winner owns its state).
            raise HTTPException(
                status_code=409,
                detail=f"PR already created for this activity: {claim.pr_url}",
            )
        if claim.reason == "not_found":
            _complete_live_operation_for_submit(state, error="Activity not found")
            raise HTTPException(status_code=404, detail="Activity not found")
        # A concurrent submit holds the claim; leave the live operation to
        # the winner instead of completing it out from under them.
        raise HTTPException(
            status_code=409,
            detail="SCM publish already in progress for this activity",
        )

    claim_token = claim.claim_token
    if claim_token is None:  # pragma: no cover - a won claim always has a token
        raise HTTPException(status_code=500, detail="Failed to acquire SCM publish claim")

    if state:
        get_operation_registry().transition(
            state.operation_id,
            OperationStatus.SUBMITTING_PR,
        )

    claim_heartbeat = asyncio.create_task(_renew_scm_publish_claim(scan_id, claim_token))
    try:
        short_id = scan_id[:8]
        branch_name = body.branch_name or f"apme/remediate-{short_id}"
        commit_title = body.title or f"fix: APME remediation — {scan.fixed_count} findings resolved"

        try:
            existing_head: str | None = None
            branch_head_sha = getattr(provider, "branch_head_sha", None)
            if callable(branch_head_sha):
                head = await branch_head_sha(project.repo_url, branch_name, token)
                if isinstance(head, str) and head:
                    existing_head = head

            files = {pf.path: pf.content for pf in patched}
            # Always push patched files when the branch already exists. Skipping
            # push on create_pr=true caused empty PRs after a failed first attempt
            # where create_branch succeeded but push_files did not.
            if existing_head is None:
                parent_sha = await provider.create_branch(project.repo_url, project.branch, branch_name, token)
                commit_sha = await provider.push_files(
                    project.repo_url,
                    branch_name,
                    files,
                    commit_title,
                    token,
                    parent_commit_sha=parent_sha,
                )
            else:
                commit_sha = await provider.push_files(
                    project.repo_url,
                    branch_name,
                    files,
                    commit_title,
                    token,
                    parent_commit_sha=existing_head,
                )

            pr_url: str | None = None
            if body.create_pr:
                pr_body = body.body or _build_pr_body(scan, patched)
                pr_result = await provider.create_pull_request(
                    project.repo_url,
                    project.branch,
                    branch_name,
                    commit_title,
                    pr_body,
                    token,
                )
                pr_url = pr_result.pr_url
        except Exception as exc:
            # Do not log raw httpx response bodies (may echo tokens / internal hosts).
            logger.error(
                "SCM provider error for project %s: %s: %s",
                project_id,
                type(exc).__name__,
                _safe_scm_error(exc),
            )
            # Release this caller's claim so a retry can proceed (no PR was persisted).
            try:
                async with get_session() as db:
                    await q.release_scan_scm_publish(db, scan_id, claim_token=claim_token)
            except Exception:
                logger.exception("Failed to release SCM publish claim for scan %s", scan_id)
            stored_pr_url = await _finalize_live_operation_from_publish(
                state,
                scan_id,
                claim_token=claim_token,
                fallback_error=_safe_scm_error(exc),
            )
            if stored_pr_url:
                raise HTTPException(
                    status_code=409,
                    detail=f"PR already created for this activity: {stored_pr_url}",
                ) from exc
            raise HTTPException(status_code=502, detail="SCM provider error") from exc

        try:
            async with get_session() as db:
                record = await q.record_scan_scm_publish(
                    db,
                    scan_id,
                    branch_name=branch_name,
                    commit_sha=commit_sha,
                    pr_url=pr_url,
                    claim_token=claim_token,
                )
        except Exception:
            logger.exception("Failed to persist SCM publish metadata for scan %s", scan_id)
            stored_pr_url = await _finalize_live_operation_from_publish(
                state,
                scan_id,
                claim_token=claim_token,
                fallback_error="Failed to persist SCM publish metadata",
            )
            if stored_pr_url:
                raise HTTPException(
                    status_code=409,
                    detail=f"PR already created for this activity: {stored_pr_url}",
                ) from None
            raise HTTPException(status_code=500, detail="Failed to persist SCM publish metadata") from None
        if not record.found:
            _complete_live_operation_for_submit(state, error="Activity not found")
            raise HTTPException(status_code=404, detail="Activity not found")
        if record.claim_lost:
            # A newer submit reclaimed the claim while this one was in flight.
            # Its provider-side work may already exist, but this submit must
            # not report success or overwrite the new owner's state. Finalize
            # the live operation from what is stored so it never stays in
            # SUBMITTING_PR or reports failure for a completed publish.
            logger.warning("Lost SCM publish claim while recording metadata for scan %s", scan_id)
            stored_pr_url = await _finalize_live_operation_from_publish(
                state,
                scan_id,
                claim_token=claim_token,
                fallback_error="SCM publish claim was lost to a newer submit",
            )
            detail = "SCM publish claim was lost to a newer submit"
            if stored_pr_url:
                detail = f"{detail}; PR already created: {stored_pr_url}"
            raise HTTPException(status_code=409, detail=detail)
        pr_url = record.pr_url
        if pr_url:
            if state:
                get_operation_registry().set_pr_url(state.operation_id, pr_url)
        else:
            _complete_live_operation_for_submit(state)

        return SubmitResponse(
            branch_name=branch_name,
            commit_sha=commit_sha,
            pr_url=pr_url,
            provider=provider_type,
        )
    finally:
        claim_heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await claim_heartbeat


def _resolve_live_operation(project_id: str) -> tuple[str, OperationState]:
    """Look up the live operation for a project and validate it.

    Args:
        project_id: Target project UUID.

    Returns:
        Tuple of (scan_id, operation_state).

    Raises:
        HTTPException: 404 if no operation, 409 if wrong state.
    """
    registry = get_operation_registry()
    state: OperationState | None = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No active operation for this project")
    if state.status != OperationStatus.COMPLETED:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot submit: operation is '{state.status.value}', not 'completed'",
        )
    if state.scan_type != "remediate":
        raise HTTPException(status_code=409, detail="Submit requires a remediate operation")
    if not state.result or not state.result.patches:
        raise HTTPException(status_code=409, detail="No patches available for submission")
    return state.scan_id, state


# ── SSE endpoint ──────────────────────────────────────────────────────


@operation_router.get("/events")  # type: ignore[untyped-decorator]
async def operation_events(project_id: str, request: Request) -> StreamingResponse:
    """Server-Sent Events stream for real-time operation state.

    On connect, sends a ``snapshot`` event with the full current state.
    Then streams delta events (``status_changed``, ``progress``,
    ``proposals``, ``result``, ``pr_created``) until the operation
    reaches a terminal state or the client disconnects.

    Args:
        project_id: Target project UUID.
        request: The incoming HTTP request (for disconnect detection).

    Returns:
        SSE streaming response.

    Raises:
        HTTPException: 404 if no operation exists for this project.
    """
    registry = get_operation_registry()
    state = registry.get_by_project(project_id)
    if state is None:
        raise HTTPException(status_code=404, detail="No operation for this project")

    queue = registry.subscribe(state.operation_id)
    if queue is None:
        raise HTTPException(status_code=404, detail="Operation not found")

    async def _event_stream() -> AsyncIterator[str]:
        """Yield snapshot then delta events until terminal or disconnect.

        Yields:
            str: SSE-formatted message strings.
        """
        try:
            snapshot = state.to_snapshot()
            yield _sse_format("snapshot", snapshot)

            if state.status in TERMINAL_STATUSES:
                # The snapshot already reflects the full current state, so
                # buffered pre-snapshot deltas are stale: discard non-terminal
                # ones and forward all terminal messages in order (production
                # order is result-with-patches then bare status_changed, so
                # last-wins would drop the patches).
                terminal_msgs: list[dict[str, object]] = []
                with contextlib.suppress(asyncio.QueueEmpty):
                    while True:
                        pending = queue.get_nowait()
                        if pending.get("_close"):
                            break
                        if is_must_deliver(pending):
                            terminal_msgs.append(pending)
                for terminal_msg in terminal_msgs:
                    terminal_event = terminal_msg.get("event", "message")
                    if not isinstance(terminal_event, str):
                        terminal_event = "message"
                    terminal_data = terminal_msg.get("data") or {}
                    if not isinstance(terminal_data, dict):
                        terminal_data = {}
                    yield _sse_format(terminal_event, terminal_data)
                return

            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue

                if msg.get("_close"):
                    break

                event_type = msg.get("event", "message")
                if not isinstance(event_type, str):
                    event_type = "message"
                data = msg.get("data") or {}
                if not isinstance(data, dict):
                    data = {}
                yield _sse_format(event_type, data)

                if is_terminal(msg):
                    # A terminal status_changed may already have a trailing
                    # result/pr_created queued behind it (e.g. set_pr_url
                    # transitions before broadcasting). Drain and forward
                    # trailing terminals so patches/violations are not lost;
                    # stale non-terminal deltas are discarded.
                    with contextlib.suppress(asyncio.QueueEmpty):
                        while True:
                            trailing = queue.get_nowait()
                            if trailing.get("_close"):
                                break
                            if is_must_deliver(trailing):
                                trailing_event = trailing.get("event", "message")
                                if not isinstance(trailing_event, str):
                                    trailing_event = "message"
                                trailing_data = trailing.get("data") or {}
                                if not isinstance(trailing_data, dict):
                                    trailing_data = {}
                                yield _sse_format(trailing_event, trailing_data)
                    break
        finally:
            registry.unsubscribe(state.operation_id, queue)

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _sse_format(event: str, data: dict[str, Any]) -> str:
    """Format a single SSE message.

    Args:
        event: SSE event type.
        data: JSON-serialisable payload.

    Returns:
        Formatted SSE string with ``event:`` and ``data:`` lines.
    """
    payload = json.dumps(data, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


# ── PR body builder ───────────────────────────────────────────────────


def _resolve_github_api_base(configured: str, _repo_url: str) -> str:
    """Validate and return the configured GitHub API base URL.

    Args:
        configured: GitHub API base from gateway config.
        _repo_url: Unused; kept for resolver dispatch parity.

    Returns:
        The validated API base URL.
    """
    from apme_gateway.scm.urls import require_https_api_base

    require_https_api_base(configured, "GitHub")
    return configured


def _safe_scm_error(exc: BaseException) -> str:
    """Return a log-safe SCM error summary without response bodies or tokens.

    Args:
        exc: Exception raised by an SCM provider call.

    Returns:
        Short ``Type: message`` string with credentials redacted.
    """
    from apme_gateway.scm.redaction import redact_credentials

    raw = f"{type(exc).__name__}: {exc}"
    redacted = redact_credentials(raw)
    # Truncate to avoid dumping large httpx response payloads into logs/DB.
    return redacted if len(redacted) <= 300 else redacted[:300] + "…"


def _build_pr_body(scan: Scan, patched_files: Sequence[PatchedFile]) -> str:
    """Generate a Markdown PR body from scan data (ADR-050).

    Args:
        scan: The Scan ORM row.
        patched_files: PatchedFile rows for this activity.

    Returns:
        Markdown string.
    """
    lines: list[str] = [
        "## APME Automated Remediation",
        "",
        f"**Findings resolved:** {scan.fixed_count}",
        f"**Total violations (before):** {scan.total_violations}",
        f"**Scan type:** {scan.scan_type}",
        "",
        "### Files modified",
        "",
    ]
    for pf in patched_files:
        lines.append(f"- `{pf.path}`")
    lines.extend(
        [
            "",
            "---",
            "*This PR was auto-generated by [APME](https://github.com/ansible/apme).*",
        ]
    )
    return "\n".join(lines)


# ── Operation driver (replaces WebSocket tunnel logic) ────────────────

# Leave time for the engine's 120s reporting stream deadline plus Gateway work.
_SCAN_PERSIST_WAIT_S = 150.0
_SCAN_PERSIST_POLL_S = 0.25


async def finalize_operation_scan(
    *,
    project_id: str,
    scan_id: str,
    scan_type: str,
    clone_commit: str,
    captured_patches: list[dict[str, str]],
    ai_proposed_count: int,
    ai_declined_count: int,
    ai_accepted_count: int,
) -> None:
    """Link a completed operation to its persisted scan row and store patches.

    The engine commits the scan via ``ReportFixCompleted`` asynchronously. If
    the gateway tries to insert ``scan_patches`` before that row exists, PostgreSQL
    raises a foreign-key error. Live proposal stubs may create an early Scan
    row (ADR-062 Phase 2); wait until ``ReportFixCompleted`` has replaced the
    placeholder session id (not ``op-*``), then finalize all updates atomically.

    Args:
        project_id: Owning project UUID.
        scan_id: Engine scan identifier.
        scan_type: ``check`` or ``remediate``.
        clone_commit: Cloned repo HEAD SHA (may be empty).
        captured_patches: Per-file diffs from the session result event.
        ai_proposed_count: AI proposals offered during the operation.
        ai_declined_count: AI proposals declined by the engine.
        ai_accepted_count: AI proposals approved by the user.

    Raises:
        TimeoutError: When the reporting servicer never persisted the scan row.
    """
    from apme_gateway.db.persist_events import wait_for_scan_persisted  # noqa: PLC0415

    deadline = asyncio.get_running_loop().time() + _SCAN_PERSIST_WAIT_S

    while True:
        ready = False
        async with get_session() as db:
            scan = await q.get_scan(db, scan_id)
            # Stub rows from ProposalsReady use session_id ``op-<scan>``;
            # ReportFixCompleted rewrites session_id to the real hash.
            if scan is not None and not str(scan.session_id or "").startswith("op-"):
                await q.finalize_operation_scan(
                    db,
                    project_id=project_id,
                    scan_id=scan_id,
                    scan_type=scan_type,
                    clone_commit=clone_commit,
                    captured_patches=captured_patches,
                    ai_proposed_count=ai_proposed_count,
                    ai_declined_count=ai_declined_count,
                    ai_accepted_count=ai_accepted_count,
                )
                ready = True
        if ready:
            return

        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            break
        try:
            await wait_for_scan_persisted(scan_id, remaining)
        except TimeoutError:
            break

    raise TimeoutError(
        f"Scan {scan_id} was not persisted within {_SCAN_PERSIST_WAIT_S:.0f}s (ReportFixCompleted may have failed)"
    )


def _operation_finding(violation: Violation) -> OperationFinding:
    """Translate an engine violation for assessment and AI triage events.

    Args:
        violation: Engine finding with an optional one-based source location.

    Returns:
        Finding fields used by the Gateway's REST and SSE clients.
    """
    line = violation.line_range.start if violation.HasField("line_range") else violation.line
    return {
        "rule_id": violation.rule_id,
        "severity": severity_to_label(severity_from_proto(violation.severity)),
        "message": violation.message,
        "file": violation.file,
        "line": line if line > 0 else None,
        "path": violation.path or violation.node_id,
        "node_type": violation.node_type,
        "remediation_class": int(violation.remediation_class),
        "source": violation.source,
        "original_yaml": violation.original_yaml,
        "fixed_yaml": violation.fixed_yaml,
        "co_fixes": list(violation.co_fixes),
        "node_line_start": violation.node_line_start or None,
    }


async def _run_approval_bridge(
    registry: Any,
    operation_id: str,
    *,
    approval_queue: OperatorAnswerQueue[list[str]] | None,
    begin_remediate_queue: OperatorAnswerQueue[None] | None,
    escalate_ai_queue: OperatorAnswerQueue[list[dict[str, object]]] | None,
) -> None:
    """Bridge registry futures to the driver's operator command queues.

    Args:
        registry: Operation registry owning the operation.
        operation_id: Operation identifier to bridge.
        approval_queue: Queue receiving operator approval decisions.
        begin_remediate_queue: Queue receiving begin-remediate confirmations.
        escalate_ai_queue: Queue receiving AI escalation target selections.
    """
    while True:
        op = registry.get(operation_id)
        if op is None or op.status in TERMINAL_STATUSES:
            break
        if (
            op.status == OperationStatus.ASSESSED
            and op.begin_remediate_future is not None
            and begin_remediate_queue is not None
        ):
            try:
                await op.begin_remediate_future
            except asyncio.CancelledError:
                break
            # Re-check after wake — cancel may have raced the future.
            op = registry.get(operation_id)
            if op is None or op.status in TERMINAL_STATUSES:
                break
            await begin_remediate_queue.put(None)
            op.begin_remediate_future = None
        elif op.escalate_ai_future is not None and escalate_ai_queue is not None:
            # Drain even if POST already moved status to APPLYING
            # (race with the wait_changed branch below).
            fut = op.escalate_ai_future
            try:
                if fut.done():
                    if fut.cancelled():
                        break
                    targets = fut.result()
                elif op.status == OperationStatus.AWAITING_AI_TRIAGE:
                    targets = await fut
                else:
                    await op.wait_changed()
                    continue
                await escalate_ai_queue.put(targets)
                op.escalate_ai_future = None
            except asyncio.CancelledError:
                break
        elif op.status == OperationStatus.AWAITING_APPROVAL and op.approval_gate is not None:
            try:
                await _forward_approval_gate_result(op, approval_queue)
            except asyncio.CancelledError:
                break
        else:
            await op.wait_changed()


async def _drive_operation(
    *,
    operation_id: str,
    project_id: str,
    repo_url: str,
    branch: str,
    engine_address: str,
    remediate: bool,
    options: dict[str, Any],
    scan_id: str,
    scm_token: str | None = None,
    scm_provider: str | None = None,
) -> None:
    """Background task that clones the repo and drives Engine's FixSession.

    Updates the ``OperationRegistry`` state throughout. Runs independently
    of any browser connection.

    Args:
        operation_id: Registry operation identifier.
        project_id: Owning project UUID.
        repo_url: SCM clone URL.
        branch: Branch to clone.
        engine_address: ``host:port`` for Engine gRPC.
        remediate: Whether this is a remediation.
        options: Client-supplied options.
        scan_id: Engine scan identifier.
        scm_token: Optional SCM token for private repository access.
        scm_provider: Optional explicit SCM provider for clone auth.
    """
    from apme_gateway._galaxy_inject import load_galaxy_server_defs
    from apme_gateway.scan.driver import (
        coerce_option_bool,
        fetch_remote_head,
        run_project_operation,
    )
    from apme_gateway.scan.operator_queue import OperatorAnswerQueue

    registry = get_operation_registry()

    try:
        galaxy_servers = await load_galaxy_server_defs()
        await fetch_remote_head(repo_url, branch, scm_token=scm_token, scm_provider=scm_provider)

        registry.transition(operation_id, OperationStatus.CLONING)

        ai_proposed_count = 0
        ai_declined_count = 0
        ai_accepted_count = 0
        awaiting_ai_approval = False
        captured_patches: list[dict[str, str]] = []
        assess_pause = coerce_option_bool(options.get("assess_pause", False))

        async def _progress_cb(event: SessionEvent) -> None:
            """Translate gRPC SessionEvent into registry updates.

            Args:
                event: gRPC SessionEvent protobuf.
            """
            nonlocal ai_proposed_count, ai_declined_count, ai_accepted_count, awaiting_ai_approval

            kind = event.WhichOneof("event")

            if kind == "created":
                created = event.created
                if created.operation_budget_seconds:
                    registry.set_operation_budget(operation_id, created.operation_budget_seconds)

            elif kind == "progress":
                prog = event.progress
                entry = ProgressEntry(
                    phase=prog.phase or "processing",
                    message=prog.message or "",
                    timestamp=now_iso(),
                    progress=prog.progress if prog.progress is not None else None,
                    level=prog.level if prog.level is not None else None,
                    budget_seconds=prog.budget_seconds if prog.budget_seconds else None,
                    ai_completed=prog.ai_completed if prog.ai_total else None,
                    ai_total=prog.ai_total if prog.ai_total else None,
                )
                if registry.get(operation_id) and registry.get(operation_id).status == OperationStatus.CLONING:  # type: ignore[union-attr]
                    registry.transition(operation_id, OperationStatus.SCANNING)
                registry.add_progress(operation_id, entry)

            elif kind == "findings":
                registry.set_findings(operation_id, [_operation_finding(v) for v in event.findings.violations])

            elif kind == "ai_triage":
                registry.set_ai_triage(operation_id, [_operation_finding(v) for v in event.ai_triage.candidates])

            elif kind == "proposals":
                props = event.proposals
                items = [
                    Proposal(
                        id=p.id,
                        rule_id=p.rule_id,
                        file=p.file,
                        tier=p.tier,
                        confidence=p.confidence,
                        explanation=p.explanation,
                        diff_hunk=p.diff_hunk,
                        status=p.status or "proposed",
                        source=p.source,
                        path=p.path,
                        node_type=getattr(p, "node_type", "") or "",
                        suggestion=p.suggestion,
                        line_start=p.line_start,
                        line_end=p.line_end,
                        before_text=p.before_text or "",
                        after_text=p.after_text or "",
                    )
                    for p in props.proposals
                ]
                ai_items = [i for i in items if i.tier >= 2]
                ai_proposed_count = sum(1 for i in ai_items if i.status != "declined")
                ai_declined_count = sum(1 for i in ai_items if i.status == "declined")
                awaiting_ai_approval = bool(ai_items)
                # Driver calls approval_queue.begin_prompt() before this callback;
                # store the same generation on the gate that next_answer waits for.
                prompt_generation = approval_queue.current_generation if approval_queue is not None else None
                await registry.set_proposals(operation_id, items, prompt_generation=prompt_generation)
                # ADR-062 Phase 2: upsert Gateway stubs with engine_proposal_id.
                from apme_gateway.proposals.draft import upsert_live_proposal_stubs  # noqa: PLC0415

                stub_payloads = [
                    {
                        "id": p.id,
                        "rule_id": p.rule_id,
                        "file": p.file,
                        "tier": p.tier,
                        "confidence": p.confidence,
                        "explanation": p.explanation,
                        "diff_hunk": p.diff_hunk,
                        "status": p.status,
                        "suggestion": p.suggestion,
                        "line_start": p.line_start,
                        "line_end": p.line_end,
                        "path": p.path,
                        "node_type": getattr(p, "node_type", "") or "",
                        "source": getattr(p, "source", "") or ("ai" if p.tier >= 2 else "deterministic"),
                    }
                    for p in props.proposals
                ]
                try:
                    async with get_session() as db:
                        await upsert_live_proposal_stubs(
                            db,
                            scan_id=scan_id,
                            project_id=project_id,
                            proposals=stub_payloads,
                        )
                        await db.commit()
                except Exception:
                    logger.exception(
                        "Failed to upsert live proposal stubs for scan %s",
                        scan_id[:12],
                    )

            elif kind == "approval_ack":
                ack = event.approval_ack
                if awaiting_ai_approval:
                    ai_accepted_count = getattr(ack, "applied_count", 0)
                    awaiting_ai_approval = False
                registry.transition(operation_id, OperationStatus.APPLYING)

            elif kind == "error":
                err = event.error
                registry.transition(
                    operation_id,
                    OperationStatus.FAILED,
                    error=f"{err.code}: {err.message}",
                    error_code=err.code,
                )

            elif kind == "result":
                res = event.result
                report = getattr(res, "report", None)
                remaining = getattr(res, "remaining_violations", [])
                fixed_viols = getattr(res, "fixed_violations", [])
                fixed = report.fixed if report else 0
                total = len(remaining) + fixed

                def _extract_line(v: Violation) -> int | None:
                    if v.HasField("line"):
                        return v.line
                    if v.HasField("line_range"):
                        return v.line_range.start
                    return None

                fixed_violations_json = [
                    {
                        "rule_id": v.rule_id,
                        "severity": severity_to_label(severity_from_proto(v.severity)),
                        "message": v.message,
                        "file": v.file,
                        "line": _extract_line(v),
                        "path": v.path,
                    }
                    for v in fixed_viols
                ]

                result_patches = getattr(res, "patches", [])
                patches_json = [{"file": p.path, "diff": p.diff} for p in result_patches if p.diff]
                captured_patches.extend(patches_json)

                # ADR-064 check+assess_pause starts with remediate=False; after
                # begin-remediate the registry scan_type flips to remediate.
                op_now = registry.get(operation_id)
                is_remediate = remediate or (op_now is not None and op_now.scan_type == "remediate")
                remediated = fixed if is_remediate else 0
                remaining_count = len(remaining)

                op_result = OperationResult(
                    total_violations=total,
                    fixable=fixed,
                    ai_proposed=ai_proposed_count,
                    ai_declined=ai_declined_count,
                    ai_accepted=ai_accepted_count,
                    manual_review=remaining_count if is_remediate else (report.remaining_manual if report else 0),
                    remediated_count=remediated,
                    fixed_violations=fixed_violations_json,
                    patches=patches_json,
                )
                registry.set_result(operation_id, op_result)

        raw_specs = options.get("collection_specs", [])
        specs = [str(s) for s in raw_specs] if isinstance(raw_specs, list) else []

        approval_queue: OperatorAnswerQueue[list[str]] | None = None
        begin_remediate_queue: OperatorAnswerQueue[None] | None = None
        escalate_ai_queue: OperatorAnswerQueue[list[dict[str, object]]] | None = None
        bridge_task: asyncio.Task[None] | None = None
        enable_ai = coerce_option_bool(options.get("enable_ai", False))

        if remediate or assess_pause:
            approval_queue = OperatorAnswerQueue()
            if assess_pause:
                begin_remediate_queue = OperatorAnswerQueue()
            if enable_ai:
                escalate_ai_queue = OperatorAnswerQueue()

            bridge_task = asyncio.create_task(
                _run_approval_bridge(
                    registry,
                    operation_id,
                    approval_queue=approval_queue,
                    begin_remediate_queue=begin_remediate_queue,
                    escalate_ai_queue=escalate_ai_queue,
                )
            )

        def _on_begin_timeout() -> None:
            """Mirror POST /begin-remediate when the begin wait auto-begins.

            Idempotent: when the bridge already applied the transition,
            the future is done/cleared and this is a no-op. A late
            Begin during the assess window returns idempotent success
            (same as a duplicate click); once proposals arrive the
            status check returns 409.
            """
            state = registry.get(operation_id)
            if state is None or state.status != OperationStatus.ASSESSED:
                return
            fut = state.begin_remediate_future
            if fut is not None and not fut.done():
                state.scan_type = "remediate"
                fut.set_result(None)

        def _on_escalate_timeout() -> None:
            """Retire the escalate future on allow-all timeout fallback.

            Wakes the bridge (stale item is generation-tagged, so a
            later prompt ignores it) and clears the future so a late
            POST /escalate-ai gets 409 session_expired instead of being
            accepted and silently dropped.
            """
            state = registry.get(operation_id)
            if state is None:
                return
            fut = state.escalate_ai_future
            if fut is not None and not fut.done():
                fut.set_result([])
            state.escalate_ai_future = None

        async def _on_approve_timeout() -> None:
            """Retire the approval gate on decline-all timeout fallback.

            Gate-commits decline-all for the offered IDs (same
            omit=decline semantics as POST /approve) so Gateway rows
            match the Engine's decline, then resolves the gate: the
            bridge forwards the empty result as a stale
            generation-tagged item the driver ignores, and a late
            POST /approve gets 409 instead of committing decisions the
            Engine already declined.
            """
            state = registry.get(operation_id)
            if state is None or state.status != OperationStatus.AWAITING_APPROVAL:
                return
            gate = state.approval_gate
            if gate is None or gate.future.done():
                return
            async with state.approval_gate_lock:
                if gate.future.done() or state.approval_gate is not gate:
                    return
                await _retire_approval_gate_on_timeout(state, gate, project_id)

        _, result, clone_commit = await run_project_operation(
            project_id=project_id,
            repo_url=repo_url,
            branch=branch,
            engine_address=engine_address,
            remediate=remediate,
            ansible_version=str(options.get("ansible_version", "")),
            collection_specs=specs,
            enable_ai=enable_ai,
            ai_model=str(options.get("ai_model", "")),
            interactive=coerce_option_bool(options.get("interactive", False)),
            assess_pause=assess_pause,
            progress_callback=_progress_cb,
            approval_queue=approval_queue,
            begin_remediate_queue=begin_remediate_queue,
            escalate_ai_queue=escalate_ai_queue,
            on_begin_timeout=_on_begin_timeout,
            on_escalate_timeout=_on_escalate_timeout,
            on_approve_timeout=_on_approve_timeout,
            scan_id=scan_id,
            galaxy_servers=galaxy_servers or None,
            scm_token=scm_token,
            scm_provider=scm_provider,
        )

        if bridge_task is not None:
            bridge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await bridge_task

        op = registry.get(operation_id)
        if op is not None:
            op.clone_commit = clone_commit

        if result is not None:
            scan_type_str = "remediate" if (remediate or (op is not None and op.scan_type == "remediate")) else "check"
            await finalize_operation_scan(
                project_id=project_id,
                scan_id=scan_id,
                scan_type=scan_type_str,
                clone_commit=clone_commit,
                captured_patches=captured_patches,
                ai_proposed_count=ai_proposed_count,
                ai_declined_count=ai_declined_count,
                ai_accepted_count=ai_accepted_count,
            )

            op = registry.get(operation_id)
            if op is not None and op.status not in TERMINAL_STATUSES:
                registry.transition(operation_id, OperationStatus.COMPLETED)
        else:
            op = registry.get(operation_id)
            if op is not None and op.status not in TERMINAL_STATUSES:
                registry.transition(
                    operation_id,
                    OperationStatus.FAILED,
                    error="Session ended without a result",
                    error_code="no_result",
                )

    except asyncio.CancelledError:
        registry.transition(operation_id, OperationStatus.CANCELLED)
    except Exception as exc:
        logger.exception("Operation %s failed", operation_id[:12])
        registry.transition(operation_id, OperationStatus.FAILED, error=str(exc))
