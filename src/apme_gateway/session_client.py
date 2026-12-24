"""Gateway session client — WebSocket-to-FixSession gRPC bridge.

Replaces the SSE-based scan_client with a bidirectional WebSocket
transport that maps onto Engine's FixSession gRPC stream (ADR-028/029).
Supports both scan-only (enable_ai=false) and interactive fix sessions
with AI proposal approval.

Protocol (browser -> gateway, JSON over WS)::

    {"type": "start",      "options": {...}}
    {"type": "file",       "path": "...", "content": "<base64>"}
    {"type": "files_done"}
    {"type": "approve",    "approved_ids": ["id1", ...], "approval_token": "..."}
    {"type": "escalate_ai", "targets": [{"path": "...", "rule_ids": []}]}
    {"type": "extend"}
    {"type": "close"}

Protocol (gateway -> browser, JSON over WS)::

    {"type": "session_created", "session_id": "...", "ttl_seconds": N}
    {"type": "progress",        "phase": "...", "message": "...", "level": N}
    {"type": "tier1_complete",   ...}
    {"type": "ai_triage",        "candidates": [...], "status": "...", "ttl_seconds": N}
    {"type": "proposals",        "proposals": [...], "tier": N, "approval_token": "..."}
    {"type": "approval_ack",     "applied_count": N, "status": "..."}
    {"type": "result",           ...}
    {"type": "error",            "message": "...", "recoverable": false}
    {"type": "closed"}
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import shutil
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path, PurePosixPath
from typing import Any, cast

import grpc
import grpc.aio
from fastapi import WebSocket, WebSocketDisconnect
from google.protobuf.json_format import MessageToDict

from apme.v1 import engine_pb2_grpc
from apme.v1.common_pb2 import GalaxyServerDef
from apme.v1.engine_pb2 import (
    AiEscalateRequest,
    AiEscalateTarget,
    ApprovalRequest,
    CloseRequest,
    ExtendRequest,
    FixOptions,
    ResumeRequest,
    RuleConfig,
    ScanChunk,
    SessionCommand,
)
from apme_engine.daemon.chunked_fs import yield_scan_chunks
from apme_engine.daemon.engine_upload import session_max_upload_bytes, session_max_upload_files
from apme_engine.daemon.grpc_tls import aio_engine_channel
from apme_engine.graph.severity import severity_from_proto, severity_to_label
from apme_engine.rule_ids import normalize_rule_id
from apme_gateway.db import get_session
from apme_gateway.db.queries import list_rules_with_resolved_config
from apme_gateway.scan.driver import coerce_option_bool

logger = logging.getLogger(__name__)

# PE-26: same 50 MiB send/receive limits as scan/driver.py (_GRPC_MAX_MSG).
_GRPC_MAX_MSG = 50 * 1024 * 1024  # 50 MiB — matches Engine

_STATUS_NAMES: dict[int, str] = {
    0: "SESSION_STATUS_UNSPECIFIED",
    1: "AWAITING_APPROVAL",
    2: "PROCESSING",
    3: "COMPLETE",
    4: "AWAITING_AI_TRIAGE",
}


def _sanitize_path(relative_path: str) -> str:
    """Sanitize a user-provided relative path to prevent directory traversal.

    Args:
        relative_path: Raw path from the upload filename.

    Returns:
        Sanitized relative path string.

    Raises:
        ValueError: If the path contains ``..`` components or resolves to
            an empty / directory-only path (e.g. ``"."``).
    """
    cleaned = PurePosixPath(relative_path.replace("\\", "/"))
    parts = [p for p in cleaned.parts if p not in ("/", "\\", ".")]
    if ".." in parts:
        raise ValueError(f"Path traversal detected: {relative_path!r}")
    if not parts:
        raise ValueError(f"Invalid file path: {relative_path!r}")
    return str(PurePosixPath(*parts))


def _status_name(status: int) -> str:
    """Convert SessionStatus enum int to its proto name.

    Args:
        status: Integer value of the SessionStatus enum.

    Returns:
        Human-readable status name.
    """
    return _STATUS_NAMES.get(status, "UNKNOWN")


async def _load_scan_rule_configs() -> list[RuleConfig]:
    """Load resolved rule configs from the gateway DB for Engine ``ScanOptions``.

    Best-effort: returns an empty list if the DB is unavailable, the query
    fails, or no rules are registered yet.

    Rule IDs are canonicalized to bare form at the source so the Engine
    never receives ``native:``-prefixed twins of the same rule.  Rows that
    collapse onto one bare ID with conflicting flags fail the session
    fast with the conflicting IDs named: omitting them while sending
    ``rule_configs_complete=True`` would trip the Engine's bidirectional
    audit with a misleading "catalog out of sync" error, and silently
    picking a winner would guess operator intent.

    Returns:
        ``RuleConfig`` messages suitable for ``ScanOptions.rule_configs``.

    Raises:
        ValueError: When any canonical rule ID has conflicting
            configuration flags across duplicate rows.
    """
    try:
        async with get_session() as db:
            rows = await list_rules_with_resolved_config(db)
    except Exception:
        logger.warning("Failed to load rule_configs for scan — proceeding without overrides", exc_info=True)
        return []
    conflicts: set[str] = set()
    by_id: dict[str, dict[str, object]] = {}
    for row in rows:
        bare = normalize_rule_id(str(row["rule_id"]))
        if bare in conflicts:
            continue
        flags = (row["severity"], row["enabled"], row["enforced"])
        if bare in by_id:
            prior = by_id[bare]
            prior_flags = (prior["severity"], prior["enabled"], prior["enforced"])
            if prior_flags != flags:
                logger.error(
                    "Conflicting gateway rule rows normalize to %r — omitting from scan config",
                    bare,
                )
                conflicts.add(bare)
                del by_id[bare]
                continue
        by_id[bare] = {"severity": row["severity"], "enabled": row["enabled"], "enforced": row["enforced"]}
    if conflicts:
        raise ValueError(
            f"Gateway rule configuration has conflicting rows for {sorted(conflicts)}; "
            "resolve the duplicate rule rows before scanning"
        )
    return [
        RuleConfig(
            rule_id=bare,
            severity=cast(int, entry["severity"]),
            enabled=bool(entry["enabled"]),
            enforced=bool(entry["enforced"]),
        )
        for bare, entry in by_id.items()
    ]


def _base64_decoded_size(encoded: str) -> int:
    """Return the decoded byte size for a padded base64 string.

    Callers reject strings whose length is not a multiple of four before
    calling this helper, so oversized well-formed payloads can be rejected
    before decoding without letting malformed lengths bypass the size cap.

    Args:
        encoded: Base64 content string with length divisible by four.

    Returns:
        Decoded byte count.
    """
    padding = 0
    if encoded.endswith("=="):
        padding = 2
    elif encoded.endswith("="):
        padding = 1
    return (len(encoded) // 4) * 3 - padding


async def _collect_uploads(ws: WebSocket, temp_dir: Path) -> dict[str, Any]:
    """Read start/file/files_done messages and write files to *temp_dir*.

    Mirrors the Engine's per-session aggregate caps
    (``APME_SESSION_MAX_UPLOAD_BYTES`` / ``APME_SESSION_MAX_UPLOAD_FILES``)
    before any file is written. Replacements of an existing path subtract the
    old byte size and do not consume an extra file slot, matching the Engine's
    upload accounting.

    Args:
        ws: Active WebSocket connection.
        temp_dir: Directory to write uploaded files into.

    Returns:
        Options dict from the ``start`` message.

    Raises:
        ValueError: If no files were received before ``files_done``, a path is
            invalid, or an upload would exceed the aggregate file or byte cap.
    """
    options: dict[str, Any] = {}
    max_files = session_max_upload_files()
    max_bytes = session_max_upload_bytes()
    uploaded_sizes: dict[str, int] = {}
    total_bytes = 0

    while True:
        msg = await ws.receive_json()
        if not isinstance(msg, dict):
            await ws.send_json({"type": "error", "message": "Invalid upload message: expected an object"})
            continue
        msg_type = msg.get("type")

        if msg_type == "start":
            raw_options = msg.get("options") or {}
            if not isinstance(raw_options, dict):
                await ws.send_json({"type": "error", "message": "Invalid 'options' value: expected an object"})
                raw_options = {}
            options = raw_options

        elif msg_type == "file":
            raw_path = msg.get("path")
            if not isinstance(raw_path, str):
                await ws.send_json({"type": "error", "message": "Invalid 'file' message: 'path' must be a string"})
                continue
            safe = _sanitize_path(raw_path)
            raw_content = msg.get("content")
            if not isinstance(raw_content, str):
                await ws.send_json({"type": "error", "message": f"Invalid content for {safe}"})
                continue

            if len(raw_content) % 4 != 0:
                await ws.send_json({"type": "error", "message": f"Invalid base64 content for {safe}"})
                continue

            existing_size = uploaded_sizes.get(safe, 0)
            if safe not in uploaded_sizes and len(uploaded_sizes) + 1 > max_files:
                raise ValueError(
                    f"Session upload file limit exceeded: {len(uploaded_sizes) + 1} files (max {max_files})"
                )
            allowed_bytes = max_bytes - (total_bytes - existing_size)
            estimated_size = _base64_decoded_size(raw_content)
            if estimated_size > allowed_bytes:
                raise ValueError(
                    f"Session upload size limit exceeded: "
                    f"{total_bytes - existing_size + estimated_size} bytes (max {max_bytes} bytes)"
                )

            try:
                content = base64.b64decode(raw_content, validate=True)
            except Exception:
                await ws.send_json({"type": "error", "message": f"Invalid base64 content for {safe}"})
                continue

            new_total = total_bytes - existing_size + len(content)
            if new_total > max_bytes:
                raise ValueError(f"Session upload size limit exceeded: {new_total} bytes (max {max_bytes} bytes)")
            dest = temp_dir / safe
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            uploaded_sizes[safe] = len(content)
            total_bytes = new_total

        elif msg_type == "files_done":
            break

        else:
            await ws.send_json({"type": "error", "message": f"Unexpected message during upload: {msg_type}"})

    if not uploaded_sizes:
        raise ValueError("No files received")

    return options


async def _ws_command_reader(
    ws: WebSocket,
    queue: asyncio.Queue[SessionCommand | None],
    done: asyncio.Event,
) -> None:
    """Read interactive commands from the WebSocket and enqueue for gRPC.

    Keeps the command stream alive until ``done`` is set so a browser
    disconnect during scan processing does not prematurely terminate the
    gRPC FixSession stream.

    Args:
        ws: Active WebSocket connection.
        queue: Queue feeding the gRPC command stream.
        done: Event signalling the session is finished.
    """
    ws_alive = True
    try:
        while not done.is_set():
            if not ws_alive:
                await asyncio.sleep(0.5)
                continue
            try:
                msg = await ws.receive_json()
            except WebSocketDisconnect:
                ws_alive = False
                logger.info("WebSocket disconnected; keeping gRPC stream alive until session completes")
                continue

            msg_type = msg.get("type")

            if msg_type == "approve":
                ids = msg.get("approved_ids", [])
                if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
                    logger.warning("Invalid approved_ids: expected list of strings, got %r", type(ids).__name__)
                    continue
                logger.info("Received approval for %d proposal(s): %s", len(ids), ids)
                token = msg.get("approval_token", "")
                if not isinstance(token, str):
                    logger.warning("Invalid approval_token: expected a string")
                    continue
                await queue.put(SessionCommand(approve=ApprovalRequest(approved_ids=ids, approval_token=token)))
            elif msg_type == "escalate_ai":
                raw_targets = msg.get("targets", [])
                if not isinstance(raw_targets, list):
                    logger.warning("Invalid escalate_ai targets: expected list, got %r", type(raw_targets).__name__)
                    continue
                targets: list[AiEscalateTarget] = []
                for t in raw_targets:
                    if not isinstance(t, dict):
                        continue
                    path = str(t.get("path") or "")
                    if not path:
                        continue
                    raw_rules = t.get("rule_ids") or []
                    rule_ids = [str(r) for r in raw_rules] if isinstance(raw_rules, list) else []
                    targets.append(AiEscalateTarget(path=path, rule_ids=rule_ids))
                await queue.put(
                    SessionCommand(ai_escalate=AiEscalateRequest(targets=targets)),
                )
            elif msg_type == "extend":
                await queue.put(SessionCommand(extend=ExtendRequest()))
            elif msg_type == "close":
                await queue.put(SessionCommand(close=CloseRequest()))
                break
            else:
                logger.warning("Ignoring unknown WS command: %s", msg_type)
    except Exception:
        logger.debug("WS reader stopped", exc_info=True)
    finally:
        await queue.put(None)


async def _command_stream(
    chunks: Iterator[ScanChunk],
    queue: asyncio.Queue[SessionCommand | None],
) -> AsyncIterator[SessionCommand]:
    """Yield upload chunks then queued interactive commands.

    Args:
        chunks: ScanChunk upload messages (consumed lazily).
        queue: Queue of interactive commands from the WebSocket reader.

    Yields:
        SessionCommand: Messages for the gRPC FixSession stream.
    """
    for chunk in chunks:
        yield SessionCommand(upload=chunk)

    while True:
        cmd = await queue.get()
        if cmd is None:
            break
        yield cmd


async def _resume_stream(
    session_id: str,
    queue: asyncio.Queue[SessionCommand | None],
) -> AsyncIterator[SessionCommand]:
    """Yield a resume command then queued interactive commands.

    Args:
        session_id: ID of the session to resume.
        queue: Queue of interactive commands from the WebSocket reader.

    Yields:
        SessionCommand: Messages for the gRPC FixSession stream.
    """
    yield SessionCommand(resume=ResumeRequest(session_id=session_id))

    while True:
        cmd = await queue.get()
        if cmd is None:
            break
        yield cmd


async def _safe_send(ws: WebSocket, data: dict[str, Any]) -> bool:
    """Send JSON to the WebSocket, returning False on disconnect.

    Args:
        ws: WebSocket connection.
        data: JSON-serialisable dict.

    Returns:
        True if the message was sent, False if the socket is closed.
    """
    try:
        await ws.send_json(data)
        return True
    except (WebSocketDisconnect, RuntimeError):
        return False


async def _forward_events(
    response_stream: Any,
    ws: WebSocket,
    scan_id: str,
    done: asyncio.Event,
) -> None:
    """Read SessionEvents from gRPC and forward as JSON to the WebSocket.

    Tolerates a closed WebSocket: continues draining gRPC events so the
    Engine finishes normally and the Gateway can persist the streamed result.

    Args:
        response_stream: Async iterator of gRPC SessionEvent messages.
        ws: Active WebSocket connection.
        scan_id: Scan UUID for inclusion in result messages.
        done: Event to set when the session closes.
    """
    async for event in response_stream:
        oneof = event.WhichOneof("event")

        if oneof == "created":
            payload: dict[str, object] = {
                "type": "session_created",
                "session_id": event.created.session_id,
                "scan_id": scan_id,
                "ttl_seconds": event.created.ttl_seconds,
            }
            if event.created.operation_budget_seconds:
                payload["operation_budget_seconds"] = event.created.operation_budget_seconds
            await _safe_send(ws, payload)

        elif oneof == "progress":
            p = event.progress
            progress_payload: dict[str, object] = {
                "type": "progress",
                "phase": p.phase,
                "message": p.message,
                "level": p.level,
            }
            if p.budget_seconds:
                progress_payload["budget_seconds"] = p.budget_seconds
            if p.ai_total:
                progress_payload["ai_completed"] = p.ai_completed
                progress_payload["ai_total"] = p.ai_total
            await _safe_send(ws, progress_payload)

        elif oneof == "error":
            err = event.error
            await _safe_send(
                ws,
                {
                    "type": "error",
                    "code": err.code,
                    "message": err.message,
                    "recoverable": err.recoverable is True,
                },
            )
            if err.recoverable is not True:
                done.set()
                return

        elif oneof == "tier1_complete":
            t1 = event.tier1_complete
            await _safe_send(
                ws,
                {
                    "type": "tier1_complete",
                    "idempotency_ok": t1.idempotency_ok,
                    "patches": [
                        {
                            "file": p.path,
                            "diff": p.diff,
                            "applied_rules": list(p.applied_rules),
                            "patched": base64.b64encode(p.patched).decode() if p.patched else None,
                        }
                        for p in t1.applied_patches
                    ],
                    "format_diffs": [{"file": d.path, "diff": d.diff} for d in t1.format_diffs],
                    "report": MessageToDict(t1.report) if t1.HasField("report") else None,
                },
            )

        elif oneof == "proposals":
            pr = event.proposals
            await _safe_send(
                ws,
                {
                    "type": "proposals",
                    "tier": pr.tier,
                    "approval_token": pr.approval_token,
                    "status": _status_name(pr.status),
                    "proposals": [
                        {
                            "id": p.id,
                            "file": p.file,
                            "rule_id": p.rule_id,
                            "line_start": p.line_start,
                            "line_end": p.line_end,
                            "before_text": p.before_text,
                            "after_text": p.after_text,
                            "diff_hunk": p.diff_hunk,
                            "confidence": p.confidence,
                            "explanation": p.explanation,
                            "tier": p.tier,
                            "status": p.status,
                            "source": p.source,
                            "suggestion": p.suggestion,
                            "path": p.path,
                            "node_type": getattr(p, "node_type", "") or "",
                        }
                        for p in pr.proposals
                    ],
                },
            )

        elif oneof == "ai_triage":
            triage = event.ai_triage
            await _safe_send(
                ws,
                {
                    "type": "ai_triage",
                    "status": _status_name(triage.status),
                    "ttl_seconds": triage.ttl_seconds,
                    "candidates": [
                        {
                            "rule_id": v.rule_id,
                            "severity": severity_to_label(severity_from_proto(v.severity)),
                            "message": v.message,
                            "file": v.file,
                            "path": v.path or "",
                            "node_type": getattr(v, "node_type", "") or "",
                            "remediation_class": (int(v.remediation_class) if v.remediation_class else 0),
                            "source": v.source or "",
                            "original_yaml": v.original_yaml or "",
                            "fixed_yaml": v.fixed_yaml or "",
                            "co_fixes": list(v.co_fixes) if v.co_fixes else [],
                            "node_line_start": (int(getattr(v, "node_line_start", 0) or 0) or None),
                        }
                        for v in triage.candidates
                    ],
                },
            )

        elif oneof == "approval_ack":
            ack = event.approval_ack
            await _safe_send(
                ws,
                {
                    "type": "approval_ack",
                    "applied_count": ack.applied_count,
                    "status": _status_name(ack.status),
                    "ttl_seconds": ack.ttl_seconds,
                },
            )

        elif oneof == "result":
            r = event.result
            await _safe_send(
                ws,
                {
                    "type": "result",
                    "scan_id": scan_id,
                    "patches": [
                        {
                            "file": p.path,
                            "diff": p.diff,
                            "applied_rules": list(p.applied_rules),
                            "patched": base64.b64encode(p.patched).decode() if p.patched else None,
                        }
                        for p in r.patches
                    ],
                    "report": MessageToDict(r.report) if r.HasField("report") else None,
                    "remaining_violations": [
                        {
                            "rule_id": v.rule_id,
                            "severity": severity_to_label(severity_from_proto(v.severity)),
                            "message": v.message,
                            "file": v.file,
                            # Off-graph findings (e.g. Gitleaks secrets in vars
                            # files) carry their location in path/line with an
                            # empty file, so the live result must forward both.
                            "path": v.path,
                            "line": (
                                v.line
                                if v.HasField("line")
                                else (v.line_range.start if v.HasField("line_range") else None)
                            ),
                        }
                        for v in r.remaining_violations
                    ],
                },
            )
            await _safe_send(ws, {"type": "closed"})
            done.set()
            break

        elif oneof == "expiring":
            await _safe_send(
                ws,
                {
                    "type": "expiring",
                    "ttl_seconds": event.expiring.ttl_seconds,
                },
            )

        elif oneof == "closed":
            await _safe_send(ws, {"type": "closed"})
            done.set()
            break


async def handle_session(
    ws: WebSocket,
    engine_address: str,
    *,
    resume_session_id: str | None = None,
    resume_scan_id: str | None = None,
) -> None:
    """Bridge a WebSocket connection to an Engine FixSession gRPC stream.

    Orchestrates the full lifecycle: file upload collection, gRPC
    FixSession initiation, bidirectional event forwarding, and cleanup.

    When *resume_session_id* is provided, skips file uploads and sends a
    ``ResumeRequest`` to reconnect to an existing server-side session.
    The Engine replays tier1/proposal state so the UI can pick up where
    it left off.

    No client-side gRPC deadline is applied.  Session lifetime is managed
    by the Engine's session store (``APME_SESSION_TTL``, default 1800s).

    Args:
        ws: Accepted FastAPI WebSocket.
        engine_address: gRPC address of the Engine orchestrator.
        resume_session_id: If set, resume this existing session instead
            of starting a new upload.
        resume_scan_id: Original scan_id for the session being resumed,
            so event forwarding preserves scan-based links.
    """
    from apme_gateway._galaxy_inject import load_galaxy_server_defs  # noqa: PLC0415

    temp_dir: Path | None = None
    galaxy_servers: list[GalaxyServerDef] = []
    try:
        if resume_session_id:
            scan_id = resume_scan_id or resume_session_id
            logger.info("Resuming session %s (scan_id=%s)", resume_session_id, scan_id)
        else:
            galaxy_servers = await load_galaxy_server_defs()
            temp_dir = Path(tempfile.mkdtemp(prefix="apme-gw-session-"))
            options = await _collect_uploads(ws, temp_dir)

            ansible_version: str = options.get("ansible_version", "")
            collections: list[str] = options.get("collections", [])
            enable_ai: bool = coerce_option_bool(options.get("enable_ai", False))
            ai_model: str = options.get("ai_model", "")
            interactive: bool = coerce_option_bool(options.get("interactive", False))
            # PE-40: forward validator-skip flags into ScanOptions. These are
            # the actual engine.proto ScanOptions fields
            # (skip_collection_health, skip_dep_audit — ADR-051); there are no
            # skip_gitleaks/skip_validators fields. Defaults preserved when absent.
            skip_collection_health: bool = coerce_option_bool(options.get("skip_collection_health", False))
            skip_dep_audit: bool = coerce_option_bool(options.get("skip_dep_audit", False))
            # ADR-051: request-scoped collection-health cache bust.
            rescan_deps: bool = coerce_option_bool(options.get("rescan_deps", False))
            for _opt_key in options:
                if _opt_key.startswith("skip_") and _opt_key not in (
                    "skip_collection_health",
                    "skip_dep_audit",
                ):
                    logger.warning(
                        "Unknown validator-skip option %r ignored (supported: skip_collection_health, skip_dep_audit)",
                        _opt_key,
                    )

            scan_id = str(uuid.uuid4())
            scan_rule_configs = await _load_scan_rule_configs()

        command_queue: asyncio.Queue[SessionCommand | None] = asyncio.Queue()
        done = asyncio.Event()

        channel = await aio_engine_channel(
            engine_address,
            options=[
                ("grpc.max_send_message_length", _GRPC_MAX_MSG),
                ("grpc.max_receive_message_length", _GRPC_MAX_MSG),
            ],
        )
        try:
            stub = engine_pb2_grpc.EngineStub(channel)  # type: ignore[no-untyped-call]

            if resume_session_id:

                async def _cmd_iter() -> AsyncIterator[SessionCommand]:
                    async for cmd in _resume_stream(resume_session_id, command_queue):
                        yield cmd

            else:

                def _chunks_with_fix_options() -> Iterator[ScanChunk]:
                    assert temp_dir is not None  # noqa: S101
                    chunk_iter = yield_scan_chunks(
                        temp_dir,
                        scan_id=scan_id,
                        project_root_name="upload",
                        ansible_core_version=ansible_version or None,
                        collection_specs=collections or None,
                        galaxy_servers=galaxy_servers or None,
                        skip_collection_health=skip_collection_health,
                        skip_dep_audit=skip_dep_audit,
                        rescan_deps=rescan_deps,
                    )
                    first_chunk = next(chunk_iter, None)
                    if first_chunk is None:
                        return
                    fix_opts = FixOptions(
                        ansible_core_version=ansible_version,
                        collection_specs=collections or [],
                        enable_ai=enable_ai,
                        ai_model=ai_model,
                        galaxy_servers=galaxy_servers or [],
                        interactive=interactive,
                    )
                    first_chunk.fix_options.CopyFrom(fix_opts)  # type: ignore[union-attr]
                    assert first_chunk.options is not None  # noqa: S101 — set by yield_scan_chunks
                    first_chunk.options.rule_configs.extend(scan_rule_configs)
                    if scan_rule_configs:
                        first_chunk.options.rule_configs_complete = True
                    yield first_chunk
                    yield from chunk_iter

                async def _cmd_iter() -> AsyncIterator[SessionCommand]:
                    async for cmd in _command_stream(_chunks_with_fix_options(), command_queue):
                        yield cmd

            response_stream = stub.FixSession(_cmd_iter())

            reader_task = asyncio.create_task(_ws_command_reader(ws, command_queue, done))

            try:
                await _forward_events(response_stream, ws, scan_id, done)
            except grpc.aio.AioRpcError as e:
                logger.warning("gRPC FixSession error (scan_id=%s): %s", scan_id, e.details())
                await _safe_send(
                    ws,
                    {
                        "type": "error",
                        "message": f"Engine error: {e.details()}",
                    },
                )
                done.set()
            finally:
                if not done.is_set():
                    logger.warning(
                        "gRPC stream ended without result/closed (scan_id=%s)",
                        scan_id,
                    )
                    await _safe_send(
                        ws,
                        {
                            "type": "error",
                            "message": "Session ended unexpectedly — the engine connection was lost",
                        },
                    )
                done.set()
                reader_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await reader_task
        finally:
            await channel.close(grace=None)

    except WebSocketDisconnect:
        logger.info("WebSocket disconnected during session")
    except ValueError as exc:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "message": str(exc)})
    except Exception as exc:
        logger.exception("Session failed: %s", exc)
        with contextlib.suppress(Exception):
            await ws.send_json(
                {
                    "type": "error",
                    "message": f"Operation failed ({type(exc).__name__})",
                }
            )
    finally:
        if temp_dir:
            shutil.rmtree(temp_dir, ignore_errors=True)
