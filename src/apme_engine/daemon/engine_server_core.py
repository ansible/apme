"""Core Engine servicer RPCs and scan/format helpers."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path

import grpc
import grpc.aio

from apme.v1.common_pb2 import (
    File,
    HealthRequest,
    HealthResponse,
    ProgressUpdate,
    ServiceHealth,
)
from apme.v1.engine_pb2 import (
    AIModelInfo,
    FileDiff,
    FixOptions,
    FormatRequest,
    FormatResponse,
    ListAIModelsRequest,
    ListAIModelsResponse,
    ScanChunk,
    ScanDiagnostics,
    ScanOptions,
)
from apme_engine.daemon import engine_health, engine_upload
from apme_engine.daemon.engine_scan import (
    REQUIRED_VALIDATORS,
    VALIDATOR_ENV_VARS,
    execute_scan,
)
from apme_engine.daemon.engine_server_helpers import _FormatBatchResult as _FormatBatchResult
from apme_engine.daemon.engine_server_helpers import logger as logger
from apme_engine.daemon.engine_server_state import EngineServicerState
from apme_engine.daemon.session import (
    SessionStore,
)
from apme_engine.engine.models import ViolationDict
from apme_engine.log_bridge import attach_collector
from apme_engine.venv_manager.session import (
    VenvSession,
    VenvSessionManager,
)


class EngineCoreMixin(EngineServicerState):
    """Core Engine servicer RPCs and scan/format helpers."""

    def _get_venv_manager(self) -> VenvSessionManager:
        """Return (or create) the singleton VenvSessionManager.

        Returns:
            The shared VenvSessionManager instance.
        """
        if self._venv_mgr is None:
            self._venv_mgr = VenvSessionManager()
        return self._venv_mgr

    def _get_galaxy_proxy_cfg_lock(self) -> asyncio.Lock:
        """Return the lock guarding temporary ``ANSIBLE_CONFIG`` overrides.

        The local daemon runs Engine and Galaxy Proxy in the same process.
        When a scan provides session-scoped Galaxy credentials, Engine
        temporarily exposes that config via ``ANSIBLE_CONFIG`` so the in-process
        proxy can use it during venv acquisition. The lock serializes that
        process-wide override.

        Returns:
            Lock protecting process-wide Galaxy proxy config activation.
        """
        if self._galaxy_proxy_cfg_lock is None:
            self._galaxy_proxy_cfg_lock = asyncio.Lock()
        return self._galaxy_proxy_cfg_lock

    @contextlib.asynccontextmanager
    async def _activate_galaxy_proxy_config(self, galaxy_cfg_path: Path | None) -> AsyncIterator[None]:
        """Temporarily expose a session-scoped Galaxy config to the proxy.

        This only affects local daemon mode where Engine and Galaxy Proxy share
        a process. Pod deployments use the Gateway's proxy config sync instead.

        Args:
            galaxy_cfg_path: Session-scoped ``ansible.cfg`` path, if any.

        Yields:
            None: Control while the temporary ``ANSIBLE_CONFIG`` override is active.
        """
        if galaxy_cfg_path is None:
            yield
            return

        async with self._get_galaxy_proxy_cfg_lock():
            previous = os.environ.get("ANSIBLE_CONFIG")
            os.environ["ANSIBLE_CONFIG"] = str(galaxy_cfg_path)
            try:
                yield
            finally:
                if previous is None:
                    os.environ.pop("ANSIBLE_CONFIG", None)
                else:
                    os.environ["ANSIBLE_CONFIG"] = previous

    async def _scan_pipeline(
        self,
        temp_dir: Path,
        files: list[File],
        scan_id: str,
        *,
        dependency_files: Mapping[str, bytes] | None = None,
        ansible_context_files: Sequence[File] = (),
        ansible_core_version: str = "",
        collection_specs: list[str] | None = None,
        include_scandata: bool = True,
        session_id: str = "",
        progress_callback: Callable[[str, str, float, int], None] | None = None,
        galaxy_cfg_path: Path | None = None,
        rule_configs: list[object] | None = None,
        rule_configs_complete: bool = False,
        skip_validators: frozenset[str] = frozenset(),
    ) -> tuple[
        list[ViolationDict],
        ScanDiagnostics | None,
        str,
        list[list[ProgressUpdate]],
        Mapping[str, object] | None,
        VenvSession | None,
        list[str],
        set[str],
        set[str],
        object | None,
    ]:
        """Core scan pipeline: engine → collection discovery → venv → validators.

        Reused by FixSession (as scan_fn for remediation).

        Every scan gets a session-scoped venv.  The flow is:

        1. **Project load** — if a warm session venv exists its
           ``site-packages`` is passed as ``dependency_dir`` so the
           loader can resolve pre-installed collections.
        2. **Collection discovery** — FQCNs from files + hierarchy payload.
        3. **Venv acquire** — ``VenvSessionManager.acquire()`` creates the
           venv (cold start) or incrementally installs new collections
           (warm hit).  A transient ``session_id`` is generated when the
           client does not provide one.
        4. **Validator fan-out** — all validators receive ``venv_path``.

        Args:
            temp_dir: Directory containing the materialized files.
            files: Original File protos (for ValidateRequest).
            scan_id: Request ID for correlation.
            dependency_files: Gateway-fetched Git dependency snapshot.
            ansible_context_files: Project config and local plugin files for Ansible.
            ansible_core_version: Ansible core version constraint.
            collection_specs: Collection specifiers (may be extended by discovery).
            include_scandata: Whether to include scandata in engine call.
            session_id: Client-provided session ID for venv reuse.
            progress_callback: Optional callback ``(phase, message, fraction)``
                for streaming per-validator progress to callers.
            galaxy_cfg_path: Session-scoped ``ansible.cfg`` for Galaxy auth
                (ADR-045). In daemon mode this is temporarily exposed to the
                in-process Galaxy Proxy during venv acquisition.
            rule_configs: Per-rule overrides from ``ScanOptions`` (ADR-041).
                When provided, disabled rules are filtered and severity is
                overridden after validator fan-out.
            rule_configs_complete: When ``True`` the incoming ``rule_configs``
                represents the full catalog (Gateway path).  The Engine
                performs bidirectional audit and hard-fails on unknown **or**
                missing rule IDs.  When ``False`` (CLI path), unknown IDs
                produce a warning only.
            skip_validators: Validator names to exclude from fan-out
                (e.g. ``{"collection_health", "dep_audit"}``).  Allows
                request-scoped control over optional validators (ADR-051).

        Raises:
            Exception: Pipeline failures (including ``ValueError`` from
                bidirectional rule-catalog audit when complete). Failures are
                recorded as ``status=error`` metrics before re-raise.

        Returns:
            Tuple of (violations, ScanDiagnostics or None, resolved session_id,
            merged pipeline logs, hierarchy_payload Mapping or None,
            VenvSession or None, requirements file paths found,
            specified collection FQCNs, learned collection FQCNs,
            ContentGraph or None).
        """
        from apme_engine.daemon.engine_server import _validate_rule_configs

        scan_t0 = time.monotonic()
        try:
            return await execute_scan(
                self._get_venv_manager,
                self._activate_galaxy_proxy_config,
                _validate_rule_configs,
                temp_dir,
                files,
                scan_id,
                dependency_files=dependency_files,
                ansible_context_files=ansible_context_files,
                ansible_core_version=ansible_core_version,
                collection_specs=collection_specs,
                include_scandata=include_scandata,
                session_id=session_id,
                progress_callback=progress_callback,
                galaxy_cfg_path=galaxy_cfg_path,
                rule_configs=rule_configs,
                rule_configs_complete=rule_configs_complete,
                skip_validators=skip_validators,
            )
        except Exception:
            try:
                from apme_engine.observability import record_scan_diagnostics

                record_scan_diagnostics(
                    ScanDiagnostics(total_ms=(time.monotonic() - scan_t0) * 1000.0),
                    status="error",
                )
            except Exception:  # noqa: BLE001 — metrics must never mask scan failures
                logger.debug("Failed to record scan error metrics", exc_info=True)
            raise

    @staticmethod
    def _format_files(files: list[File]) -> _FormatBatchResult:
        """Format YAML files and return diffs plus per-file skip diagnostics.

        Per-file failures are skipped so one unformattable file cannot abort
        the FixSession format phase. Callers must surface ``skipped`` so
        dump/load failures are not presented as "already formatted."

        Args:
            files: File protos to format.

        Returns:
            ``_FormatBatchResult`` with changed-file diffs and skipped paths.
        """
        from apme_engine.engine.finder import role_roots_from_paths, taskfile_source_context
        from apme_engine.formatter import format_content

        diffs: list[FileDiff] = []
        skipped: list[tuple[str, str]] = []
        role_roots = role_roots_from_paths([file.path for file in files])
        for f in files:
            if not f.path.endswith((".yml", ".yaml")):
                continue
            try:
                text = f.content.decode("utf-8")
            except UnicodeDecodeError:
                logger.warning("Skipping format for %s: not valid UTF-8", f.path)
                skipped.append((f.path, "not valid UTF-8"))
                continue
            try:
                context = taskfile_source_context(f.path, role_roots=role_roots)
                result = format_content(text, filename=f.path, source_context=context)
            except Exception as exc:
                # Defense in depth: one unformattable file must not abort the scan.
                reason = f"unexpected error: {exc}"
                logger.warning("Skipping format for %s: %s", f.path, reason, exc_info=True)
                skipped.append((f.path, reason))
                continue
            if result.error:
                logger.warning("Skipping format for %s: %s", f.path, result.error)
                skipped.append((f.path, result.error))
                continue
            if result.changed:
                diffs.append(
                    FileDiff(
                        path=f.path,
                        original=f.content,
                        formatted=result.formatted.encode("utf-8"),
                        diff=result.diff,
                    )
                )
        return _FormatBatchResult(diffs=diffs, skipped=skipped)

    @staticmethod
    async def _accumulate_chunks(
        request_stream: AsyncIterator[ScanChunk],
    ) -> tuple[list[File], str, str, ScanOptions | None, FixOptions | None]:
        """Drain a ScanChunk stream into accumulated state.

        File paths use the same :func:`_normalize_upload_path` canonicalizer
        as FixSession uploads, so one payload is accepted-or-rejected
        identically on every ingress path (a path escaping the session root
        raises ``ValueError`` here exactly as on upload).

        Args:
            request_stream: Async iterator of ScanChunk messages.

        Returns:
            Tuple of (files, scan_id, project_root, scan_options, fix_options).

        Raises:
            ValueError: If a file path escapes the session root, or if the
                per-session aggregate upload caps
                (``APME_SESSION_MAX_UPLOAD_BYTES`` /
                ``APME_SESSION_MAX_UPLOAD_FILES``) would be exceeded — the
                same admission policy as FixSession uploads.
        """  # noqa: DOC502 -- the raise lives in _normalize_upload_path
        all_files: list[File] = []
        total_bytes = 0
        max_files = engine_upload._SESSION_MAX_UPLOAD_FILES
        max_bytes = engine_upload._SESSION_MAX_UPLOAD_BYTES
        scan_id = ""
        project_root = "project"
        opts: ScanOptions | None = None
        fix_opts: FixOptions | None = None
        async for chunk in request_stream:
            if chunk.scan_id:
                scan_id = chunk.scan_id
            if chunk.project_root:
                project_root = chunk.project_root
            if chunk.HasField("options"):
                opts = chunk.options
            if chunk.HasField("fix_options"):
                fix_opts = chunk.fix_options
            # One chunk may repeat a path (e.g. `a.yml` + `./a.yml` normalize
            # alike): last copy wins, accounted once — the same normalize
            # +last-wins dedup as FixSession `_session_upload_append`, so one
            # payload is accepted-or-rejected identically on every ingress.
            staged: dict[str, File] = {}
            for f in chunk.files:
                normalized_path = engine_upload._normalize_upload_path(f.path)  # type: ignore[attr-defined]
                staged[normalized_path] = File(path=normalized_path, content=f.content)  # type: ignore[attr-defined]
            for normalized in staged.values():
                existing = next(
                    (i for i, ef in enumerate(all_files) if ef.path == normalized.path),
                    None,
                )
                if existing is None:
                    all_files.append(normalized)
                    total_bytes += len(normalized.content)
                else:
                    total_bytes += len(normalized.content) - len(all_files[existing].content)
                    all_files[existing] = normalized
                if len(all_files) > max_files:
                    raise ValueError(f"Upload file limit exceeded: {len(all_files)} files (max {max_files})")
                if total_bytes > max_bytes:
                    raise ValueError(f"Upload size limit exceeded: {total_bytes} bytes (max {max_bytes} bytes)")
            if chunk.last:
                break
        return all_files, scan_id or str(uuid.uuid4()), project_root, opts, fix_opts

    async def Format(self, request: FormatRequest, context: grpc.aio.ServicerContext) -> FormatResponse:  # type: ignore[type-arg]
        """Handle unary Format RPC: return diffs for files needing reformatting.

        Args:
            request: Format request containing files.
            context: gRPC servicer context.

        Returns:
            FormatResponse with file diffs.
        """
        with attach_collector() as sink:
            logger.info("Format: start (%d files)", len(request.files))
            t0 = time.monotonic()
            # Same path canonicalizer as every other ingress: one payload is
            # accepted-or-rejected identically on all RPCs. Escaping paths
            # abort INVALID_ARGUMENT exactly as on FixSession uploads.
            try:
                normalized = [
                    File(path=engine_upload._normalize_upload_path(f.path), content=f.content)  # type: ignore[attr-defined]
                    for f in request.files
                ]
            except ValueError as ve:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(ve))
            ctx = contextvars.copy_context()
            batch = await asyncio.get_event_loop().run_in_executor(
                None,
                ctx.run,
                lambda: self._format_files(normalized),
            )
            dur = (time.monotonic() - t0) * 1000
            logger.info(
                "Format: done (%.0fms, %d files changed, %d skipped)",
                dur,
                len(batch.diffs),
                len(batch.skipped),
            )
            return FormatResponse(diffs=batch.diffs, logs=sink.entries)

    async def FormatStream(
        self,
        request_stream: AsyncIterator[ScanChunk],
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> FormatResponse:
        """Handle streaming Format RPC: accumulate chunked files then reformat.

        Args:
            request_stream: Async iterator of ScanChunk messages.
            context: gRPC servicer context.

        Returns:
            FormatResponse with file diffs.
        """
        try:
            all_files, scan_id, *_ = await self._accumulate_chunks(request_stream)
        except ValueError as ve:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(ve))
        with attach_collector() as sink:
            logger.info("FormatStream: start (%d files, req=%s)", len(all_files), scan_id)
            t0 = time.monotonic()
            ctx = contextvars.copy_context()
            batch = await asyncio.get_event_loop().run_in_executor(
                None,
                ctx.run,
                lambda: self._format_files(all_files),
            )
            dur = (time.monotonic() - t0) * 1000
            logger.info(
                "FormatStream: done (%.0fms, %d files changed, %d skipped, req=%s)",
                dur,
                len(batch.diffs),
                len(batch.skipped),
                scan_id,
            )
            return FormatResponse(diffs=batch.diffs, logs=sink.entries)

    def _get_session_store(self) -> SessionStore:
        if self._session_store is None:
            self._session_store = SessionStore()
            self._session_store.start_reaper()
        return self._session_store

    async def ListAIModels(
        self,
        request: ListAIModelsRequest,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> ListAIModelsResponse:
        """Return models available from the Abbenay daemon.

        Gracefully returns an empty list when Abbenay is unreachable
        or the ``abbenay_grpc`` client is not installed.

        Args:
            request: ListAIModels request (unused).
            context: gRPC servicer context.

        Returns:
            ListAIModelsResponse with available models.
        """
        addr = os.environ.get("APME_ABBENAY_ADDR", "").strip()
        if not addr:
            return ListAIModelsResponse(models=[])

        try:
            from apme_engine.remediation.abbenay_provider import (  # noqa: PLC0415
                make_abbenay_client,
            )

            client = make_abbenay_client(addr)
            await client.connect()  # type: ignore[attr-defined]
            try:
                raw_models = await client.list_models()  # type: ignore[attr-defined]
            finally:
                await client.disconnect()  # type: ignore[attr-defined]

            models = [AIModelInfo(id=m.id, provider=m.provider, name=m.name) for m in raw_models]
            return ListAIModelsResponse(models=models)
        except ImportError:
            logger.debug("abbenay_grpc not installed — returning empty model list")
            return ListAIModelsResponse(models=[])
        except Exception:
            logger.warning("Failed to list AI models from Abbenay at %s", addr, exc_info=True)
            return ListAIModelsResponse(models=[])

    async def Health(
        self,
        request: HealthRequest,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> HealthResponse:
        """Aggregate health including required validators and Galaxy Proxy.

        Engine is ok only when required validators and Galaxy Proxy are
        configured and healthy.

        Required validators (native, OPA, Ansible) missing from the environment
        yield an unhealthy aggregate status so probes fail before scan setup.
        Galaxy Proxy (``APME_GALAXY_PROXY_URL``) must respond ``ok`` on
        ``/health`` — it is a core service, not optional.

        Probes fan out via ``asyncio.gather`` under an overall deadline so one
        slow validator cannot stall the response past caller deadlines; slow
        or failing probes are recorded as degraded per-service entries.

        Args:
            request: Health request (unused).
            context: gRPC servicer context.

        Returns:
            HealthResponse with aggregate status and downstream service health.
        """
        downstream: list[ServiceHealth] = []
        unhealthy = False

        metas: list[tuple[str, str, bool]] = []
        coros: list[Awaitable[tuple[bool, ServiceHealth | None]]] = []

        # Probe validators
        for name, env_var in VALIDATOR_ENV_VARS.items():
            addr = os.environ.get(env_var)
            required = name in REQUIRED_VALIDATORS
            if not addr:
                metas.append((name, "", required))
                coros.append(engine_health._missing_validator_health(name, env_var, required=required))
                continue
            metas.append((name, addr, required))
            coros.append(engine_health._probe_validator_health(name, addr, required=required))

        # Galaxy Proxy is required (HTTP /health) — sole collection install path.
        proxy_url = os.environ.get("APME_GALAXY_PROXY_URL", "").strip()
        metas.append(("galaxy_proxy", proxy_url, True))
        coros.append(engine_health._probe_galaxy_proxy_health(proxy_url))

        outcomes = await engine_health.collect_health_probe_outcomes(coros, metas)
        for (pname, paddr, prequired), outcome in zip(metas, outcomes, strict=True):
            if isinstance(outcome, tuple):
                bad, entry = outcome
            elif isinstance(outcome, asyncio.CancelledError):
                bad = prequired
                entry = ServiceHealth(name=pname, status="error: health probe timed out", address=paddr)
            elif isinstance(outcome, BaseException):
                bad = prequired
                entry = ServiceHealth(name=pname, status=f"error: {outcome}", address=paddr)
            else:  # pragma: no cover - defensive; probes only return tuples or raise
                bad = prequired
                entry = ServiceHealth(name=pname, status=f"error: unexpected probe result: {outcome!r}", address=paddr)
            if bad:
                unhealthy = True
            if entry is not None:
                downstream.append(entry)

        return HealthResponse(
            status="unhealthy" if unhealthy else "ok",
            downstream=downstream,
        )
