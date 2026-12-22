"""Engine FixSession protocol mixin: stream, upload, and scan process."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path

import grpc
import grpc.aio

from apme.v1.common_pb2 import (
    File,
    GalaxyServerDef,
    ProgressUpdate,
)
from apme.v1.engine_pb2 import (
    AWAITING_APPROVAL,
    COMPLETE,
    ExpirationWarning,
    FixReport,
    ProposalsReady,
    ScanChunk,
    SessionClosed,
    SessionCommand,
    SessionCreated,
    SessionError,
    SessionEvent,
    Tier1Summary,
)
from apme_engine.daemon import engine_upload
from apme_engine.daemon.deadline import (
    check_operation_deadline,
    is_task_linked_progress,
)
from apme_engine.daemon.engine_scan import (
    CollectionDependencyError,
    RequiredValidatorDependencyError,
)
from apme_engine.daemon.engine_server_helpers import (
    _EXPIRED_SESSION_COMMAND_GRACE_S as _EXPIRED_SESSION_COMMAND_GRACE_S,
)
from apme_engine.daemon.engine_server_helpers import _INFRASTRUCTURE_RULES as _INFRASTRUCTURE_RULES
from apme_engine.daemon.engine_server_helpers import _ansible_context_files as _ansible_context_files
from apme_engine.daemon.engine_server_helpers import _classify_collections as _classify_collections
from apme_engine.daemon.engine_server_helpers import _ExecutorResult as _ExecutorResult
from apme_engine.daemon.engine_server_helpers import _file_proto_from_path as _file_proto_from_path
from apme_engine.daemon.engine_server_helpers import (
    _finish_pending_file_reassessment as _finish_pending_file_reassessment,
)
from apme_engine.daemon.engine_server_helpers import _is_dep_health_finding as _is_dep_health_finding
from apme_engine.daemon.engine_server_helpers import _load_yaml_originals as _load_yaml_originals
from apme_engine.daemon.engine_server_helpers import (
    _merge_session_infrastructure_violations as _merge_session_infrastructure_violations,
)
from apme_engine.daemon.engine_server_helpers import (
    _refresh_session_file_violations as _refresh_session_file_violations,
)
from apme_engine.daemon.engine_server_helpers import _scan_rule_audit_inputs as _scan_rule_audit_inputs
from apme_engine.daemon.engine_server_helpers import _write_session_galaxy_cfg as _write_session_galaxy_cfg
from apme_engine.daemon.engine_server_helpers import logger as logger
from apme_engine.daemon.engine_server_state import EngineServicerState
from apme_engine.daemon.fs_utils import write_chunked_fs as _write_chunked_fs
from apme_engine.daemon.session import (
    ResourceExhaustedError,
    SessionState,
    SessionStore,
)
from apme_engine.daemon.session_approval import (
    SessionApproval,
    _current_approval_token,
)
from apme_engine.engine.models import ViolationDict
from apme_engine.venv_manager.session import (
    get_dependency_tree,
    list_collection_repositories,
    list_installed_collections,
    list_installed_packages,
)


class SessionProtocolMixin(EngineServicerState):
    """FixSession stream, upload, and scan process methods."""

    async def FixSession(
        self,
        request_stream: AsyncIterator[SessionCommand],
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> AsyncGenerator[SessionEvent, None]:
        """Bidirectional stream: upload -> process -> approve -> result.

        Args:
            request_stream: Async iterator of SessionCommand messages.
            context: gRPC servicer context.

        Yields:
            SessionEvent: Events streamed to the client.

        Raises:
            asyncio.CancelledError: Re-raised after cleaning up upload-created
                sessions on client disconnect.
            ValueError: Aborts INVALID_ARGUMENT on bad uploads (escaping
                paths, over-cap streams, post-seal protocol violations);
                sealed sessions survive for approve/resume.
            Exception: Propagates unexpected errors after logging.

        Note:
            ``CollectionDependencyError`` is caught and mapped to gRPC
            ``FAILED_PRECONDITION`` so clients receive an actionable status
            instead of ``UNKNOWN``.
        """
        store = self._get_session_store()
        session: SessionState | None = None
        upload_created_session_id: str | None = None
        scan_id = ""

        def _drop_unsealed_created() -> None:
            """Remove upload-created sessions that never completed processing."""
            if upload_created_session_id:
                created = store.get(upload_created_session_id)
                if created is None or not created.upload_sealed:
                    store.remove(upload_created_session_id)

        commands = aiter(request_stream)
        pending_command: asyncio.Future[SessionCommand | None] | None = None
        warned_activity = None
        try:
            while True:
                if session is not None and session.upload_sealed:
                    if pending_command is None:
                        pending_command = asyncio.ensure_future(anext(commands, None))

                    remaining = session.seconds_until_expiration
                    from apme_engine.daemon import engine_server

                    timeout = remaining or engine_server._EXPIRED_SESSION_COMMAND_GRACE_S
                    if remaining and session.last_activity_at != warned_activity:
                        timeout = min(timeout, session.seconds_until_idle_warning)
                    done, _ = await asyncio.wait((pending_command,), timeout=timeout)
                    if not done:
                        if remaining == 0:
                            await context.abort(grpc.StatusCode.NOT_FOUND, "Session expired")
                            return
                        if session.last_activity_at != warned_activity and session.expiring_soon:
                            warned_activity = session.last_activity_at
                            yield SessionEvent(expiring=ExpirationWarning(ttl_seconds=session.ttl_seconds))
                        continue

                cmd = await (pending_command if pending_command is not None else anext(commands, None))
                pending_command = None
                if cmd is None:
                    break

                oneof = cmd.WhichOneof("command")
                if session is not None and session.expired and oneof not in {"resume", "close"}:
                    await context.abort(grpc.StatusCode.NOT_FOUND, "Session expired")
                    return
                if (
                    session is not None
                    and session.approval_in_flight
                    and oneof in {"approve", "begin_remediate", "ai_escalate", "upload", "close"}
                ):
                    yield SessionEvent(
                        error=SessionError(
                            code="approval_in_progress",
                            recoverable=True,
                            message="An approval is already in progress; retry after it finishes",
                        )
                    )
                    continue

                if oneof == "upload":
                    chunk: ScanChunk = cmd.upload
                    if session is None:
                        # First upload chunk — start accumulating
                        session, scan_id = await self._session_upload_start(
                            store,
                            chunk,
                        )
                        upload_created_session_id = session.session_id
                        yield SessionEvent(
                            created=SessionCreated(
                                session_id=session.session_id,
                                ttl_seconds=session.ttl_seconds,
                                operation_budget_seconds=session.operation_budget_s,
                            ),
                        )

                    if chunk.last and session.upload_sealed:
                        if engine_upload._hash_upload_chunk(chunk) == session.upload_sealed_chunk_hash:
                            logger.warning(
                                "FixSession: duplicate terminal upload chunk ignored (session_id=%s, scan_id=%s)",
                                session.session_id,
                                scan_id,
                            )
                            async for event in self._session_replay_state(session):
                                yield event
                            continue
                        raise ValueError(
                            "Retried terminal upload chunk carries different file bytes than the "
                            "sealed upload — replaying it would silently drop the corrected files. "
                            "Start a new session for corrected files; the sealed session is kept "
                            "for approve/resume."
                        )

                    engine_upload._session_upload_append(session, chunk)

                    if chunk.last:
                        assert session is not None
                        async for event in self._session_seal_and_process(session, scan_id, chunk, context):
                            yield event

                elif oneof == "approve":
                    if session is None:
                        continue
                    session.touch()
                    approved = set(cmd.approve.approved_ids)
                    async for event in self._session_handle_approval(
                        session, approved, approval_token=cmd.approve.approval_token
                    ):
                        yield event

                elif oneof == "begin_remediate":
                    if session is None:
                        continue
                    session.touch()
                    async for event in self._session_begin_remediate(session):
                        yield event

                elif oneof == "ai_escalate":
                    if session is None:
                        continue
                    session.touch()
                    targets = [(t.path, frozenset(r for r in t.rule_ids if r)) for t in cmd.ai_escalate.targets]
                    async for event in self._session_handle_ai_escalate(session, targets):
                        yield event

                elif oneof == "extend":
                    if session:
                        session.touch()
                        yield SessionEvent(
                            created=SessionCreated(
                                session_id=session.session_id,
                                ttl_seconds=session.ttl_seconds,
                                operation_budget_seconds=session.operation_budget_s,
                            ),
                        )

                elif oneof == "resume":
                    sid = cmd.resume.session_id
                    session = store.get(sid)
                    if session is None:
                        await context.abort(
                            grpc.StatusCode.NOT_FOUND,
                            f"Session {sid} not found or expired",
                        )
                        return
                    session.touch()
                    scan_id = session.session_id
                    session.reanchor_lifetime_deadline()
                    yield SessionEvent(
                        created=SessionCreated(
                            session_id=session.session_id,
                            ttl_seconds=session.ttl_seconds,
                            operation_budget_seconds=session.operation_budget_s,
                        ),
                    )
                    async for event in self._session_replay_state(session):
                        yield event

                elif oneof == "close":
                    if session:
                        store.remove(session.session_id)
                    if upload_created_session_id and (
                        session is None or upload_created_session_id != session.session_id
                    ):
                        store.remove(upload_created_session_id)
                    upload_created_session_id = None
                    yield SessionEvent(closed=SessionClosed())
                    return

        except asyncio.CancelledError:
            # Discard incomplete uploads/processing, but retain sealed approval
            # continuations and stable gates so resume cannot lose committed work
            # or race cleanup against an owned writer still finishing its phase.
            if upload_created_session_id:
                created = store.get(upload_created_session_id)
                resumable = (
                    created is not None
                    and created.upload_sealed
                    and (created.approval_in_flight or created.status in {1, 3, 4})
                )
                if not resumable:
                    store.remove(upload_created_session_id)
            raise
        except ResourceExhaustedError as e:
            _drop_unsealed_created()
            await context.abort(grpc.StatusCode.RESOURCE_EXHAUSTED, str(e))
        except CollectionDependencyError as e:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, str(e))
        except RequiredValidatorDependencyError as e:
            _drop_unsealed_created()
            await context.abort(grpc.StatusCode.UNAVAILABLE, str(e))
        except ValueError as ve:
            # The stream is dead: drop sessions this stream created so a
            # rejected upload cannot squat a slot until TTL reap (PE-35 caps
            # stop RAM blowup; this stops session-table exhaustion).
            # A sealed (already processed, approval-capable) session survives:
            # the client can resume/approve it on a fresh stream instead of
            # losing it to a stray post-seal chunk.
            _drop_unsealed_created()
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(ve))
        except Exception as e:
            logger.exception("FixSession failed (session=%s): %s", scan_id, e)
            raise
        finally:
            if pending_command is not None:
                pending_command.cancel()
                await asyncio.gather(pending_command, return_exceptions=True)

    async def _session_upload_start(
        self,
        store: SessionStore,
        first_chunk: ScanChunk,
    ) -> tuple[SessionState, str]:
        session = store.create()
        scan_id = first_chunk.scan_id or session.session_id
        if first_chunk.HasField("fix_options"):
            session.fix_options = first_chunk.fix_options
        if first_chunk.HasField("options"):
            session.scan_options = first_chunk.options
        session.scan_id = scan_id
        session.project_root = first_chunk.project_root or ""
        return session, scan_id

    async def _session_seal_and_process(
        self,
        session: SessionState,
        scan_id: str,
        chunk: ScanChunk,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> AsyncIterator[SessionEvent]:
        """Seal the upload, then run processing; unseal if processing fails.

        Args:
            session: Active session state.
            scan_id: Request ID for correlation.
            chunk: Terminal upload chunk sealing the session.
            context: gRPC servicer context for the request.

        Yields:
            SessionEvent: Events streamed from processing.

        Raises:
            Exception: Whatever processing raises; the session is unsealed
                first so a retried terminal chunk re-runs cleanly.
        """
        session.upload_sealed = True
        session.upload_sealed_hash = engine_upload._hash_upload_files(session.original_files)
        session.upload_sealed_chunk_hash = engine_upload._hash_upload_chunk(chunk)
        peer = context.peer()
        logger.info(
            "FixSession: processing %d file(s) (session_id=%s, scan_id=%s, peer=%s)",
            len(session.original_files),
            session.session_id,
            scan_id,
            peer,
        )

        def _unseal_after_failure(_s: SessionState = session) -> None:
            _s.upload_sealed = False
            _s.upload_sealed_hash = ""
            _s.upload_sealed_chunk_hash = ""
            _s.reset_partial_run_state()

        process_failed = False
        try:
            async for event in self._session_process(session, scan_id):
                if event.WhichOneof("event") == "error":
                    process_failed = True
                yield event
        except Exception:
            # Processing failed: unseal so a retried terminal chunk re-runs
            # instead of replaying partial state. (Cancellation takes the
            # disconnect-cleanup path, which removes the session outright.)
            _unseal_after_failure()
            raise
        if process_failed:
            _unseal_after_failure()

    def _build_async_scan_fn(
        self,
        *,
        session: SessionState,
        temp_dir: Path,
        formatted_files: list[File],
        scan_id: str,
        ansible_core_version: str,
        collection_specs: list[str],
        fix_session_id: str,
        scan_rule_configs: list[object] | None,
        scan_rule_configs_complete: bool,
        skip_validators: set[str],
        captured_graph: list[object | None],
        progress_callback: Callable[[str, str, float, int], None],
        rescan_deps: bool = False,
    ) -> Callable[[list[str]], Awaitable[list[ViolationDict]]]:
        """Build the scan callback used during graph remediation.

        Args:
            session: Active session state.
            temp_dir: Working directory containing materialized files.
            formatted_files: Files after the formatting pass.
            scan_id: Scan identifier for log correlation.
            ansible_core_version: Target ansible-core version.
            collection_specs: Collection specifiers to install.
            fix_session_id: Session id used for venv reuse.
            scan_rule_configs: Per-rule overrides for scans.
            scan_rule_configs_complete: Whether overrides cover the full catalog.
            skip_validators: Validator names to exclude.
            captured_graph: Single-element holder for the captured graph.
            progress_callback: Callback forwarding progress updates.
            rescan_deps: Bust the collection health findings cache (ADR-051).

        Returns:
            Async callable that scans the supplied file paths.
        """
        manifest_captured = False

        async def async_scan_fn(file_paths: list[str]) -> list[ViolationDict]:
            nonlocal manifest_captured
            loop = asyncio.get_running_loop()
            rel_files = list(
                await asyncio.gather(
                    *[loop.run_in_executor(None, _file_proto_from_path, fp, temp_dir) for fp in file_paths]
                )
            )
            supplied_paths = {file.path for file in rel_files}
            rel_files.extend(file for file in formatted_files if file.path not in supplied_paths)
            outcome = await self._scan_pipeline(
                temp_dir,
                rel_files,
                scan_id,
                dependency_files=session.dependency_files,
                ansible_context_files=_ansible_context_files(session.working_files),
                ansible_core_version=ansible_core_version,
                collection_specs=collection_specs,
                session_id=fix_session_id,
                progress_callback=progress_callback,
                galaxy_cfg_path=session.galaxy_cfg_path,
                rule_configs=scan_rule_configs or None,
                rule_configs_complete=scan_rule_configs_complete,
                skip_validators=frozenset(skip_validators),
                rescan_deps=rescan_deps,
            )

            # First full-project pass owns the aggregate diagnostics surfaced on
            # SessionResult / FixCompletedEvent (issue #512); later convergence
            # passes only re-scan mutated files.
            if session.scan_diagnostics is None and outcome.diagnostics is not None:
                session.scan_diagnostics = outcome.diagnostics

            for batch in outcome.validator_logs:
                session.progress_logs.extend(batch)

            if outcome.content_graph is not None:
                captured_graph[0] = outcome.content_graph

            venv_sess = outcome.venv
            if venv_sess is not None and not session.venv_path:
                session.venv_path = str(venv_sess.venv_root)

            if not manifest_captured and venv_sess is not None:
                manifest_captured = True
                av, cols, pkgs, tree, reqs, repositories = await loop.run_in_executor(
                    None,
                    lambda: (
                        venv_sess.ansible_version,
                        _classify_collections(
                            list_installed_collections(venv_sess.venv_root),
                            outcome.specified_fqcns,
                            outcome.learned_fqcns,
                        ),
                        list_installed_packages(venv_sess.venv_root),
                        get_dependency_tree(venv_sess.venv_root),
                        outcome.requirements_files,
                        list_collection_repositories(venv_sess.venv_root),
                    ),
                )
                session.ansible_core_version = av
                session.installed_collections = cols
                session.collection_repositories = repositories
                session.installed_packages = pkgs
                session.dependency_tree = tree
                session.requirements_files = reqs

            return outcome.violations

        return async_scan_fn

    async def _session_process(
        self,
        session: SessionState,
        scan_id: str,
    ) -> AsyncIterator[SessionEvent]:
        """Run format -> Tier 1 -> (optionally Tier 2) on the session.

        Args:
            session: Active session with uploaded files.
            scan_id: Scan identifier for log correlation.

        Yields:
            SessionEvent: Progress, tier1 summary, proposals, and/or result events.
        """
        from apme_engine.formatter import format_content
        from apme_engine.remediation.transforms import build_default_registry

        # Same normalization as _session_upload_append so materialized files
        # always match original_files keys.
        all_files = [
            File(path=engine_upload._normalize_upload_path(p), content=c) for p, c in session.working_files.items()
        ]

        fix_opts = session.fix_options
        scan_opts = session.scan_options

        ansible_core_version = ""
        collection_specs: list[str] = []
        max_passes = 5
        fix_session_id = ""
        galaxy_servers: Sequence[GalaxyServerDef] = ()
        if fix_opts:
            ansible_core_version = fix_opts.ansible_core_version
            collection_specs = list(fix_opts.collection_specs)
            fix_session_id = fix_opts.session_id
            if fix_opts.max_passes > 0:
                max_passes = fix_opts.max_passes
            galaxy_servers = fix_opts.galaxy_servers
        elif scan_opts:
            ansible_core_version = scan_opts.ansible_core_version
            collection_specs = list(scan_opts.collection_specs)
            fix_session_id = scan_opts.session_id
            galaxy_servers = scan_opts.galaxy_servers

        scan_rule_configs, scan_rule_configs_complete = _scan_rule_audit_inputs(scan_opts)

        skip_validators: set[str] = set()
        rescan_deps = False
        if scan_opts:
            if scan_opts.skip_collection_health:
                skip_validators.add("collection_health")
            if scan_opts.skip_dep_audit:
                skip_validators.add("dep_audit")
            rescan_deps = bool(scan_opts.rescan_deps)

        if galaxy_servers:
            # Retry after reset_partial_run_state() may still hold the prior
            # config path; remove it so token-bearing temp dirs are not orphaned.
            session._cleanup_galaxy_cfg()
            session.galaxy_cfg_path = _write_session_galaxy_cfg(galaxy_servers)
            if session.galaxy_cfg_path:
                logger.info(
                    "Session %s: wrote Galaxy config with %d server(s) at %s",
                    session.session_id,
                    len(galaxy_servers),
                    session.galaxy_cfg_path,
                )

        if not all_files:
            self._begin_non_ai_operation_budget(session, violation_count=0)
            yield SessionEvent(
                created=SessionCreated(
                    session_id=session.session_id,
                    ttl_seconds=session.ttl_seconds,
                    operation_budget_seconds=session.operation_budget_s,
                ),
            )
            session.idempotency_ok = True
            session.report = FixReport()
            session.status = COMPLETE
            yield SessionEvent(
                tier1_complete=Tier1Summary(
                    idempotency_ok=True,
                    report=session.report,
                ),
            )
            async for event in self._session_build_result(session):
                yield event
            return

        self._begin_non_ai_operation_budget(session, violation_count=0)
        yield SessionEvent(
            created=SessionCreated(
                session_id=session.session_id,
                ttl_seconds=session.ttl_seconds,
                operation_budget_seconds=session.operation_budget_s,
            ),
        )

        # Phase 1: Format
        _fmt_start = ProgressUpdate(
            message=f"Formatting {len(all_files)} file(s)...",
            phase="format",
            level=2,  # INFO
        )
        session.record_progress(task_linked=is_task_linked_progress(_fmt_start.phase))
        self._stamp_progress_update(_fmt_start, session)
        session.progress_logs.append(_fmt_start)
        yield SessionEvent(progress=_fmt_start)
        format_result = await self._supervise_executor(
            session,
            self._format_files,
            list(all_files),
        )
        if isinstance(format_result, SessionEvent):
            yield format_result
            return
        format_batch = format_result
        format_diffs = format_batch.diffs
        session.format_diffs = list(format_diffs)

        if format_batch.skipped:
            _fmt_skip = ProgressUpdate(
                message=(
                    f"Skipped formatting {len(format_batch.skipped)} file(s): "
                    + "; ".join(f"{p} ({r})" for p, r in format_batch.skipped[:5])
                    + ("…" if len(format_batch.skipped) > 5 else "")
                ),
                phase="format",
                level=3,  # WARNING
            )
            session.record_progress(task_linked=is_task_linked_progress(_fmt_skip.phase))
            self._stamp_progress_update(_fmt_skip, session)
            session.progress_logs.append(_fmt_skip)
            yield SessionEvent(progress=_fmt_skip)

        formatted_files: list[File] = list(all_files)
        format_map: dict[str, bytes] = {d.path: d.formatted for d in format_diffs}
        format_skipped_paths = {p for p, _ in format_batch.skipped}

        temp_dir_result = await self._supervise_executor(
            session,
            _write_chunked_fs,
            list(all_files),
        )
        if isinstance(temp_dir_result, SessionEvent):
            yield temp_dir_result
            return
        temp_dir = temp_dir_result
        session.temp_dir = temp_dir

        if format_map:
            formatted_files = []
            for f in all_files:
                if f.path in format_map:
                    new_content = format_map[f.path]
                    (temp_dir / f.path).write_bytes(new_content)
                    session.working_files[f.path] = new_content
                    formatted_files.append(File(path=f.path, content=new_content))
                else:
                    formatted_files.append(f)

        if format_diffs:
            _fmt_done = ProgressUpdate(
                message=f"Formatted {len(format_diffs)} file(s)",
                phase="format",
                level=2,
            )
            session.record_progress(task_linked=is_task_linked_progress(_fmt_done.phase))
            self._stamp_progress_update(_fmt_done, session)
            session.progress_logs.append(_fmt_done)
            yield SessionEvent(progress=_fmt_done)

        if (deadline_event := self._check_deadline_event(session)) is not None:
            yield deadline_event
            return

        # Phase 2: Idempotency check (exclude files skipped on the first pass —
        # they were never reformatted, so a second-pass skip is not an
        # idempotency failure; report them separately below).
        idem_inputs = [f for f in formatted_files if f.path not in format_skipped_paths]
        idem_result = await self._supervise_executor(
            session,
            self._format_files,
            idem_inputs,
        )
        if isinstance(idem_result, SessionEvent):
            yield idem_result
            return
        idem_batch = idem_result
        idem_diffs = idem_batch.diffs
        session.idempotency_ok = len(idem_diffs) == 0 and not idem_batch.skipped
        if not session.idempotency_ok:
            _idem_parts = []
            if idem_diffs:
                _idem_parts.append("Formatter is not idempotent on this input")
            if idem_batch.skipped:
                _idem_parts.append(
                    f"Idempotency check skipped {len(idem_batch.skipped)} file(s) that formatted on the first pass"
                )
            _idem_warn = ProgressUpdate(
                message="; ".join(_idem_parts),
                phase="format",
                level=3,  # WARNING
            )
            session.record_progress(task_linked=is_task_linked_progress(_idem_warn.phase))
            self._stamp_progress_update(_idem_warn, session)
            session.progress_logs.append(_idem_warn)
            yield SessionEvent(progress=_idem_warn)

        if (deadline_event := self._check_deadline_event(session)) is not None:
            yield deadline_event
            return

        # Phase 3+4: Scan + Remediate via convergence loop
        _t1_start = ProgressUpdate(
            message="Running Tier 1 remediation...",
            phase="tier1",
            level=2,
        )
        session.record_progress(task_linked=is_task_linked_progress(_t1_start.phase))
        self._stamp_progress_update(_t1_start, session)
        session.progress_logs.append(_t1_start)
        yield SessionEvent(progress=_t1_start)

        loop = asyncio.get_event_loop()

        _HEARTBEAT_INTERVAL = 15
        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        def _progress_callback(
            phase: str,
            message: str,
            fraction: float = 0.0,
            level: int = 2,
            *,
            ai_completed: int = 0,
            ai_total: int = 0,
        ) -> None:
            update = ProgressUpdate(
                message=message,
                phase=phase,
                progress=fraction,
                level=level,
                ai_completed=ai_completed,
                ai_total=ai_total,
            )
            SessionProtocolMixin._stamp_progress_update(update, session)
            loop.call_soon_threadsafe(progress_queue.put_nowait, update)

        captured_graph: list[object | None] = [None]

        registry = build_default_registry()

        yaml_paths = [str(temp_dir / f.path) for f in formatted_files if f.path.endswith((".yml", ".yaml"))]

        async def _heartbeat() -> None:
            """Send periodic heartbeats while remediation is running."""
            while True:
                await asyncio.sleep(_HEARTBEAT_INTERVAL)
                progress_queue.put_nowait(ProgressUpdate(message="Processing...", phase="heartbeat", level=1))

        async_scan_fn = self._build_async_scan_fn(
            session=session,
            temp_dir=temp_dir,
            formatted_files=formatted_files,
            scan_id=scan_id,
            ansible_core_version=ansible_core_version,
            collection_specs=collection_specs,
            fix_session_id=fix_session_id,
            scan_rule_configs=scan_rule_configs,
            scan_rule_configs_complete=scan_rule_configs_complete,
            skip_validators=skip_validators,
            rescan_deps=rescan_deps,
            captured_graph=captured_graph,
            progress_callback=_progress_callback,
        )

        async for event in self._session_graph_remediate(
            session=session,
            scan_id=scan_id,
            registry=registry,
            scan_fn=async_scan_fn,
            captured_graph=captured_graph,
            yaml_paths=yaml_paths,
            temp_dir=temp_dir,
            max_passes=max_passes,
            progress_queue=progress_queue,
            progress_callback=_progress_callback,
            _heartbeat=_heartbeat,
            format_content=format_content,
            format_diffs=format_diffs,
            rule_configs=scan_rule_configs or None,
        ):
            yield event

    @staticmethod
    def _stamp_progress_update(update: ProgressUpdate, session: SessionState) -> None:
        """Attach session-scoped deadline metadata to a progress event.

        Args:
            update: Progress event to stamp in place.
            session: Active session supplying generation and budget.
        """
        update.operation_generation = session.operation_generation
        if session.operation_budget_s > 0:
            update.budget_seconds = session.operation_budget_remaining()

    @staticmethod
    def _progress_matches_phase(update: ProgressUpdate, session: SessionState) -> bool:
        """Return whether a queued progress event belongs to the active phase.

        Args:
            update: Queued progress event.
            session: Active session with current operation_generation.

        Returns:
            True when the event should be applied to the active phase.
        """
        gen = update.operation_generation
        return gen == 0 or gen == session.operation_generation

    def _check_deadline_event(self, session: SessionState) -> SessionEvent | None:
        """Return a terminal error event when deadline enforcement fires.

        Args:
            session: Active session with operation budget set.

        Returns:
            SessionEvent with SessionError when exceeded, else None.
        """
        err = check_operation_deadline(
            operation_budget_s=session.operation_budget_s,
            operation_started_at=session.operation_started_at,
            last_progress_at=session.last_progress_at,
            now=time.monotonic(),
            max_lifetime_deadline_mono=session.max_lifetime_deadline_mono,
        )
        if err is None:
            return None
        return SessionEvent(error=SessionError(code=err.code, message=str(err)))

    async def _supervise_executor(  # type: ignore[explicit-any]
        self,
        session: SessionState,
        func: Callable[..., _ExecutorResult],
        *args: object,
    ) -> _ExecutorResult | SessionEvent:
        """Run blocking work in an executor with deadline/stall supervision (ADR-068).

        ``run_in_executor`` futures cannot be cancelled once the worker thread
        has started. On deadline fire this method returns immediately and
        abandons the in-flight thread so enforcement is not blocked until the
        worker finishes.

        Args:
            session: Active session with operation budget set.
            func: Sync callable to run in the default executor.
            *args: Positional arguments for ``func``.

        Returns:
            ``func``'s return value, or a terminal ``SessionEvent`` on deadline fire.
        """
        loop = asyncio.get_event_loop()
        exec_future = loop.run_in_executor(None, func, *args)
        while not exec_future.done():
            if (err_event := self._check_deadline_event(session)) is not None:
                # run_in_executor futures are not cancellable once running;
                # abandon the future so enforcement is not blocked.
                exec_future.cancel()
                exec_future.add_done_callback(
                    lambda fut: fut.exception() if not fut.cancelled() else None,
                )
                return err_event
            try:
                await asyncio.wait_for(asyncio.shield(exec_future), timeout=1.0)
            except TimeoutError:
                continue
        return exec_future.result()

    @property
    def _approval(self) -> SessionApproval:
        """Provide an approval workflow bound to this servicer's continuations."""
        return SessionApproval(self, _finish_pending_file_reassessment)

    def _session_handle_approval(
        self,
        session: SessionState,
        approved_ids: set[str],
        *,
        approval_token: str | None = None,
    ) -> AsyncIterator[SessionEvent]:
        return self._approval.handle(session, approved_ids, approval_token=approval_token)

    def _session_replay_state(self, session: SessionState) -> AsyncIterator[SessionEvent]:
        return self._approval.replay(session)

    async def _session_begin_remediate(
        self,
        session: SessionState,
    ) -> AsyncIterator[SessionEvent]:
        """Leave ADR-064 assess pause and enter Gate 1 (or AI / COMPLETE).

        Args:
            session: Session currently in assess pause.

        Yields:
            SessionEvent: ProposalsReady (Gate 1), AI gate events, or SessionResult.
        """
        if not session.awaiting_assess:
            logger.warning(
                "BeginRemediate ignored — session %s not in assess pause",
                session.session_id,
            )
            return

        session.awaiting_assess = False
        session.touch()

        if session.awaiting_tier1_gate and session.proposals:
            session.status = AWAITING_APPROVAL
            yield SessionEvent(
                proposals=ProposalsReady(
                    approval_token=_current_approval_token(session),
                    proposals=list(session.proposals.values()),
                    tier=1,
                    status=session.status,
                ),
            )
            return

        # assess_pause + interactive=false: auto-apply deferred Tier 1, then AI/COMPLETE.
        t1_ids = {pid for pid in session.proposals if pid.startswith("t1-")}
        if t1_ids:
            session.awaiting_tier1_gate = True
            async for event in self._session_handle_approval(session, t1_ids):
                yield event
            return

        if session.fix_options and session.fix_options.enable_ai:
            async for event in self._session_enter_ai_phase(session):
                yield event
            return

        session.status = COMPLETE
        async for event in self._session_build_result(session):
            yield event
