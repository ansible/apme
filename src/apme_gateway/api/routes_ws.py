"""Gateway router: routes_ws."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from apme.v1.common_pb2 import Violation as ProtoViolation
from apme.v1.engine_pb2 import SessionEvent
from apme_engine.graph.severity import severity_from_proto, severity_to_label
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.models import (
    Project,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.websocket("/projects/{project_id}/ws/operate")  # type: ignore[untyped-decorator]
async def project_operate_ws(
    websocket: WebSocket,
    project_id: str,
) -> None:
    """Bidirectional WebSocket for project check/remediate operations (ADR-037, ADR-039).

    The client sends ``{"action": "check"|"remediate", "options": {...}}`` (or
    ``{"remediate": true}``) to start an operation.  The gateway clones the repo,
    drives Engine ``FixSession`` via gRPC, and streams progress back over the WebSocket.

    Args:
        websocket: Incoming WebSocket connection.
        project_id: Target project UUID.
    """
    from apme_gateway._galaxy_inject import load_galaxy_server_defs
    from apme_gateway.config import load_config
    from apme_gateway.operation_types import ApprovalGate
    from apme_gateway.scan.driver import (
        coerce_option_bool,
        fetch_remote_head,
        run_project_operation,
    )
    from apme_gateway.scan.operator_queue import OperatorAnswerQueue
    from apme_gateway.scm.tokens import select_usable_scm_token

    await websocket.accept()

    try:
        msg = await websocket.receive_json()
        is_remediate = bool(msg.get("remediate", False)) or msg.get("action") == "remediate"
        options: dict[str, object] = msg.get("options", {})

        async with get_session() as db:
            proj = await q.resolve_project(db, project_id)
        if not proj:
            await websocket.send_json({"type": "error", "message": "Project not found"})
            return

        cfg = load_config()
        scm_token = select_usable_scm_token(proj.scm_token, cfg.scm_token)
        remote_sha = await fetch_remote_head(
            proj.repo_url, proj.branch, scm_token=scm_token, scm_provider=proj.scm_provider
        )
        if remote_sha and proj.last_scanned_commit and remote_sha != proj.last_scanned_commit:
            await websocket.send_json(
                {
                    "type": "new_commits",
                    "remote_head": remote_sha[:12],
                    "last_scanned": proj.last_scanned_commit[:12],
                    "message": "New commits detected since last scan",
                }
            )

        galaxy_servers = await load_galaxy_server_defs()

        op_scan_id = uuid.uuid4().hex
        started_sent = False
        operation_budget_seconds: int | None = None
        completed_scan_id: str | None = None
        captured_patches: list[dict[str, str]] = []
        ai_proposed_count = 0
        ai_declined_count = 0
        ai_accepted_count = 0
        approval_prompt_gen = 0
        ws_approval_gate: ApprovalGate | None = None

        async def _progress_cb(event: SessionEvent) -> None:
            """Translate FixSession ``SessionEvent`` protobufs into WebSocket messages.

            Args:
                event: gRPC SessionEvent protobuf.
            """
            nonlocal \
                started_sent, \
                operation_budget_seconds, \
                ai_proposed_count, \
                ai_declined_count, \
                ai_accepted_count, \
                approval_prompt_gen, \
                ws_approval_gate

            kind = event.WhichOneof("event")

            async def _ensure_started() -> None:
                nonlocal started_sent
                if not started_sent:
                    started_sent = True
                    started_payload: dict[str, object] = {
                        "type": "started",
                        "scan_id": op_scan_id,
                    }
                    if operation_budget_seconds:
                        started_payload["operation_budget_seconds"] = operation_budget_seconds
                    await websocket.send_json(started_payload)

            if kind == "created":
                created = event.created
                if created.operation_budget_seconds:
                    operation_budget_seconds = created.operation_budget_seconds
            elif kind == "progress":
                await _ensure_started()
                prog = event.progress
                progress_payload: dict[str, object] = {
                    "type": "progress",
                    "phase": prog.phase or "processing",
                    "message": prog.message or "",
                    "progress": prog.progress,
                    "level": prog.level,
                }
                if prog.budget_seconds:
                    progress_payload["budget_seconds"] = prog.budget_seconds
                if prog.ai_total:
                    progress_payload["ai_completed"] = prog.ai_completed
                    progress_payload["ai_total"] = prog.ai_total
                await websocket.send_json(progress_payload)
            elif kind == "proposals":
                await _ensure_started()
                if is_remediate:
                    ws_approval_gate = ApprovalGate(
                        future=asyncio.get_running_loop().create_future(),
                        prompt_generation=approval_queue.current_generation,
                    )
                    approval_prompt_gen = approval_queue.current_generation
                props = event.proposals
                items = [
                    {
                        "id": p.id,
                        "rule_id": p.rule_id,
                        "file": p.file,
                        "tier": p.tier,
                        "confidence": p.confidence,
                        "explanation": p.explanation,
                        "diff_hunk": p.diff_hunk,
                        "status": p.status or "proposed",
                        "suggestion": p.suggestion,
                        "line_start": p.line_start,
                    }
                    for p in props.proposals
                ]
                ai_items = [p for p in props.proposals if p.tier >= 2]
                ai_proposed_count = sum(1 for p in ai_items if (p.status or "proposed") != "declined")
                ai_declined_count = sum(1 for p in ai_items if p.status == "declined")
                proposals_msg: dict[str, object] = {"type": "proposals", "proposals": items}
                if ws_approval_gate is not None:
                    proposals_msg["approval_gate_id"] = ws_approval_gate.gate_id
                await websocket.send_json(proposals_msg)
            elif kind == "approval_ack":
                ack = event.approval_ack
                ai_accepted_count = ack.applied_count
                await websocket.send_json(
                    {
                        "type": "approval_ack",
                        "applied_count": ai_accepted_count,
                    }
                )
            elif kind == "error":
                err = event.error
                await websocket.send_json(
                    {
                        "type": "error",
                        "code": err.code,
                        "message": err.message,
                    }
                )
            elif kind == "result":
                await _ensure_started()
                res = event.result
                report = res.report if res.HasField("report") else None
                remaining = res.remaining_violations
                fixed_viols = res.fixed_violations
                fixed = report.fixed if report else 0
                total = len(remaining) + fixed

                def _extract_line(v: ProtoViolation) -> int | None:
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

                patches_json = [{"file": p.path, "diff": p.diff} for p in res.patches if p.diff]
                captured_patches.extend(patches_json)

                remediated = fixed if is_remediate else 0
                remaining_count = len(remaining)
                await websocket.send_json(
                    {
                        "type": "result",
                        "total_violations": total,
                        "fixable": fixed,
                        "ai_proposed": ai_proposed_count,
                        "ai_declined": ai_declined_count,
                        "ai_accepted": ai_accepted_count,
                        "manual_review": remaining_count
                        if is_remediate
                        else (report.remaining_manual if report else 0),
                        "remediated_count": remediated,
                        "fixed_violations": fixed_violations_json,
                        "patches": patches_json,
                    }
                )

        raw_specs = options.get("collection_specs", [])
        specs = [str(s) for s in raw_specs] if isinstance(raw_specs, list) else []

        await websocket.send_json({"type": "cloning"})

        clone_commit = ""
        if is_remediate:
            approval_queue: OperatorAnswerQueue[list[str]] = OperatorAnswerQueue()
            op_result: tuple[str, object, str] | None = None

            async def _run_op() -> tuple[str, object, str]:
                return await run_project_operation(
                    project_id=proj.id,
                    repo_url=proj.repo_url,
                    branch=proj.branch,
                    engine_address=cfg.engine_address,
                    remediate=True,
                    ansible_version=str(options.get("ansible_version", "")),
                    collection_specs=specs,
                    enable_ai=coerce_option_bool(options.get("enable_ai", False)),
                    ai_model=str(options.get("ai_model", "")),
                    progress_callback=_progress_cb,
                    approval_queue=approval_queue,
                    scan_id=op_scan_id,
                    galaxy_servers=galaxy_servers or None,
                    scm_token=scm_token,
                    scm_provider=proj.scm_provider,
                )

            op_task = asyncio.create_task(_run_op())
            try:
                while not op_task.done():
                    try:
                        client_msg = await asyncio.wait_for(
                            websocket.receive_json(),
                            timeout=1.0,
                        )
                    except TimeoutError:
                        continue

                    msg_type = client_msg.get("type", "")
                    if msg_type == "approve":
                        ids = client_msg.get("approved_ids", [])
                        approved = [str(i) for i in ids] if isinstance(ids, list) else []
                        gate = ws_approval_gate
                        if gate is None:
                            continue
                        raw_gate_id = client_msg.get("approval_gate_id")
                        if raw_gate_id is not None and (
                            not isinstance(raw_gate_id, str) or raw_gate_id != gate.gate_id
                        ):
                            await websocket.send_json(
                                {
                                    "type": "error",
                                    "code": "stale_approval_gate",
                                    "message": "Approval gate expired; refresh proposals and retry.",
                                }
                            )
                            continue
                        await approval_queue.put(
                            approved,
                            for_generation=gate.prompt_generation,
                        )
                    elif msg_type == "cancel":
                        op_task.cancel()
                        break
            finally:
                if not op_task.done():
                    op_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    op_result = await op_task

            if op_result is not None and op_result[1] is not None:
                completed_scan_id = op_result[0]
                clone_commit = op_result[2]
        else:
            scan_id, result, clone_commit = await run_project_operation(
                project_id=proj.id,
                repo_url=proj.repo_url,
                branch=proj.branch,
                engine_address=cfg.engine_address,
                remediate=False,
                ansible_version=str(options.get("ansible_version", "")),
                collection_specs=specs,
                progress_callback=_progress_cb,
                scan_id=op_scan_id,
                galaxy_servers=galaxy_servers or None,
                scm_token=scm_token,
                scm_provider=proj.scm_provider,
            )
            if result is not None:
                completed_scan_id = scan_id

        if completed_scan_id:
            op_scan_type = "remediate" if is_remediate else "check"
            from apme_gateway.api.operation_router import finalize_operation_scan  # noqa: PLC0415

            await finalize_operation_scan(
                project_id=proj.id,
                scan_id=completed_scan_id,
                scan_type=op_scan_type,
                clone_commit=clone_commit,
                captured_patches=captured_patches,
                ai_proposed_count=ai_proposed_count,
                ai_declined_count=ai_declined_count,
                ai_accepted_count=ai_accepted_count,
            )
            async with get_session() as db:
                scan_row = await q.get_scan(db, completed_scan_id)
                proj_row = (await db.execute(select(Project).where(Project.id == proj.id))).scalar_one_or_none()
                old_hs = proj_row.health_score if proj_row else None
                if scan_row is not None:
                    new_hs = q.compute_health_score(list(scan_row.violations))
                    if proj_row is not None:
                        proj_row.health_score = new_hs

                    from apme_gateway.notifications import (  # noqa: PLC0415
                        broadcast_notifications,
                        generate_notifications,
                    )

                    notif_payloads = await generate_notifications(
                        db,
                        scan_row,
                        list(scan_row.violations),
                        old_health_score=old_hs,
                        new_health_score=new_hs,
                    )
                    await db.commit()
                    broadcast_notifications(notif_payloads)

        await websocket.send_json({"type": "closed"})
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected for project %s", project_id)
    except Exception as exc:
        logger.exception("Error during project operation for %s", project_id)
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "error", "message": f"Operation failed ({type(exc).__name__})"})
    finally:
        with contextlib.suppress(Exception):
            await websocket.close()


@router.websocket("/ws/session")  # type: ignore[untyped-decorator]
async def session_ws(
    websocket: WebSocket,
    resume: str | None = None,
    scan_id: str | None = None,
) -> None:
    """Bidirectional WebSocket bridge to Engine's FixSession gRPC stream.

    Handles the full check + remediate lifecycle: file upload, real-time progress,
    Tier 1 auto-fix results, AI proposal delivery, interactive approval,
    and final session results — all over a single connection.

    Pass ``?resume=<session_id>&scan_id=<scan_id>`` to reconnect to an
    existing session (e.g. after a dropped WebSocket during proposal review).

    Args:
        websocket: Incoming WebSocket connection.
        resume: Optional session ID to resume instead of starting fresh.
        scan_id: Original scan_id to preserve on reconnect.
    """
    from apme_gateway.config import load_config
    from apme_gateway.session_client import handle_session

    await websocket.accept()

    cfg = load_config()
    await handle_session(
        websocket,
        cfg.engine_address,
        resume_session_id=resume,
        resume_scan_id=scan_id if resume else None,
    )
