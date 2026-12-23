"""Engine session remediation mixin: budgets, rescans, and graph remediation."""

from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from apme.v1.common_pb2 import (
    File,
    ProgressUpdate,
)
from apme.v1.engine_pb2 import (
    AWAITING_APPROVAL,
    COMPLETE,
    FilePatch,
    FindingsReady,
    FixReport,
    ProposalsReady,
    SessionError,
    SessionEvent,
    Tier1Summary,
)
from apme.v1.validate_pb2 import ValidateRequest
from apme_engine.daemon import engine_scan
from apme_engine.daemon.deadline import (
    FALLBACK_NON_AI_OPERATION_BUDGET,
    BudgetConfigError,
    count_ai_nodes,
    estimate_ai_budget,
    estimate_non_ai_budget,
    is_task_linked_progress,
    parse_ai_concurrency,
)
from apme_engine.daemon.engine_scan import (
    REQUIRED_VALIDATORS,
    GraphTransportError,
    RequiredValidatorDependencyError,
    _apply_rule_configs,
    _is_file_finding,
    _ValidatorResult,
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

if TYPE_CHECKING:
    from apme_engine.remediation.graph_engine import ProgressCallback
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.daemon.session_approval import (
    _current_approval_token,
    _enrich_violations_from_graph,
    _extend_with_unattached,
    _format_spliced_patches,
    _working_files_key,
)
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.engine.models import RemediationClass, ViolationDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode
from apme_engine.graph.scanner import (
    enforced_rule_ids_from_rule_configs,
    filter_noqa_violations,
    graph_rule_opt_in_from_rule_configs,
)
from apme_engine.infra_violation import (
    attach_assessment_scope,
)
from apme_engine.remediation.graph_engine import RescanResult, SpliceConflictError
from apme_engine.rule_ids import normalize_rule_id


class SessionRemediationMixin(EngineServicerState):
    """Operation budgets, rescans, and remediation methods."""

    @staticmethod
    def _begin_non_ai_operation_budget(
        session: SessionState,
        *,
        violation_count: int = 0,
    ) -> None:
        """Start non-AI phase budget at session processing entry (ADR-068).

        Args:
            session: Session receiving the budget.
            violation_count: Violation count for tier1 margin estimate.
        """
        try:
            budget = estimate_non_ai_budget(violation_count=violation_count)
        except BudgetConfigError as exc:
            logger.error("Invalid operation budget configuration: %s", exc)
            budget = FALLBACK_NON_AI_OPERATION_BUDGET
        session.begin_operation_phase(budget)

    @staticmethod
    def _begin_ai_operation_budget(
        session: SessionState,
        *,
        violations: list[ViolationDict] | None = None,
        registry: object | None = None,
        ai_violations: list[ViolationDict] | None = None,
        max_ai_attempts: int = 2,
        concurrency: int | None = None,
    ) -> None:
        """Re-anchor budget at the AI gate with AI-only estimate (ADR-068).

        Args:
            session: Session receiving the budget.
            violations: Full violation list for tier-2 partitioning.
            registry: Transform registry for tier partitioning.
            ai_violations: Pre-partitioned tier-2 violations (skips partition).
            max_ai_attempts: AI resubmission cap from graph engine.
            concurrency: Parallel AI calls (default env).

        Raises:
            BudgetConfigError: When AI budget inputs are invalid.
        """
        if ai_violations is not None:
            ai_nodes = count_ai_nodes(ai_violations)
        elif violations is not None and registry is not None:
            from apme_engine.remediation.partition import partition_violations  # noqa: PLC0415

            _, tier2, _ = partition_violations(violations, registry)  # type: ignore[arg-type]
            ai_nodes = count_ai_nodes(tier2)
        else:
            ai_nodes = 0
        try:
            budget = estimate_ai_budget(
                ai_node_count=ai_nodes,
                max_ai_attempts=max_ai_attempts,
                concurrency=concurrency,
            )
        except BudgetConfigError as exc:
            logger.error("Invalid AI budget configuration: %s", exc)
            raise
        session.begin_operation_phase(budget)

    async def _cancel_remediate_task(
        self,
        remediate_task: asyncio.Task[object],
    ) -> None:
        """Cancel remediate work and await cleanup (ADR-068).

        Args:
            remediate_task: Running graph remediation task.
        """
        remediate_task.cancel()
        try:
            await remediate_task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("remediate_task cleanup failed after deadline enforcement")

    async def _drain_remediate_task(
        self,
        session: SessionState,
        remediate_task: asyncio.Task[object],
        progress_queue: asyncio.Queue[ProgressUpdate | None],
    ) -> AsyncIterator[SessionEvent]:
        """Yield progress until remediate completes or deadline/stall fires.

        Args:
            session: Active session with operation budget set.
            remediate_task: Running ``GraphRemediationEngine.remediate`` task.
            progress_queue: Progress updates from engine and heartbeat.

        Yields:
            SessionEvent: Progress and terminal error events.
        """
        deadline_failed = False
        while not remediate_task.done():
            err_event = self._check_deadline_event(session)
            if err_event is not None:
                deadline_failed = True
                yield err_event
                break
            try:
                update = await asyncio.wait_for(progress_queue.get(), timeout=1.0)
            except TimeoutError:
                continue
            if update is not None:
                if not self._progress_matches_phase(update, session):
                    continue
                session.record_progress(task_linked=is_task_linked_progress(update.phase))
                self._stamp_progress_update(update, session)
                session.progress_logs.append(update)
                yield SessionEvent(progress=update)

        if deadline_failed:
            await self._cancel_remediate_task(remediate_task)
            return

        if remediate_task.cancelled():
            return

        if remediate_task.done() and (task_exc := remediate_task.exception()) is not None:
            code = "invalid_budget_config" if isinstance(task_exc, BudgetConfigError) else "remediation_failed"
            yield SessionEvent(error=SessionError(code=code, message=str(task_exc)))
            return

        while not progress_queue.empty():
            update = progress_queue.get_nowait()
            if update is not None:
                if not self._progress_matches_phase(update, session):
                    continue
                session.record_progress(task_linked=is_task_linked_progress(update.phase))
                self._stamp_progress_update(update, session)
                session.progress_logs.append(update)
                yield SessionEvent(progress=update)

    async def _rescan_requests(
        self,
        *,
        g: ContentGraph,
        dirty_nodes: list[ContentNode],
        dirty_ids: frozenset[str],
        opt_in_rules: list[str],
        enforced_rule_ids: list[str] | None = None,
        scan_id: str,
        session: SessionState,
    ) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Build per-validator rescan requests for the dirty node set.

        Args:
            g: ContentGraph being rescanned.
            dirty_nodes: Nodes that changed since the last pass.
            dirty_ids: IDs of the dirty nodes.
            opt_in_rules: Opt-in graph rule IDs.
            enforced_rule_ids: Enforced rule IDs that bypass inline ``# noqa``.
            scan_id: Request identifier for logging.
            session: Active session state.

        Returns:
            Coroutines for each configured validator and their names.

        Raises:
            RequiredValidatorDependencyError: If the OPA validator is not
                configured for rescan.
        """
        from apme_engine.engine.graph_opa_payload import content_nodes_to_opa_dicts
        from apme_engine.graph.content_graph import EdgeType, NodeType

        ext_coros: list[Awaitable[_ValidatorResult]] = []
        ext_names: list[str] = []

        # Native: full graph with dirty_node_ids hint (rules traverse full
        # context).  Working files are carried along so inventory-scoped rules
        # still resolve when this process cannot read the engine's scan tree.
        native_addr = os.environ.get("NATIVE_GRPC_ADDRESS")
        if not native_addr:
            raise RequiredValidatorDependencyError(
                "Required validator native not configured for rescan (NATIVE_GRPC_ADDRESS unset)"
            )
        if native_addr:
            graph_data = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: engine_scan._serialize_graph_transport(g),
            )
            ext_coros.append(
                engine_scan._call_validator(
                    native_addr,
                    ValidateRequest(
                        request_id=f"{scan_id}-rescan",
                        content_graph_data=graph_data,
                        dirty_node_ids=sorted(dirty_ids),
                        graph_rule_opt_in=opt_in_rules,
                        enforced_rule_ids=enforced_rule_ids or [],
                        files=[
                            File(path=path, content=content) for path, content in sorted(session.working_files.items())
                        ],
                    ),
                    stream_large_request=True,
                    fail_on_infra=True,
                )
            )
            ext_names.append("native")

        # Gitleaks: serialize dirty nodes as content_graph_data
        gl_addr = os.environ.get("GITLEAKS_GRPC_ADDRESS")
        if gl_addr:
            gl_nodes = [(n.node_id, n.yaml_lines) for n in dirty_nodes if n.yaml_lines]
            if gl_nodes:
                gl_graph_data = json.dumps(
                    {
                        "version": 1,
                        "nodes": [{"id": nid, "data": {"yaml_lines": yl}} for nid, yl in gl_nodes],
                        "edges": [],
                    }
                ).encode()
                ext_coros.append(
                    engine_scan._call_validator(
                        gl_addr,
                        ValidateRequest(
                            request_id=f"{scan_id}-rescan",
                            content_graph_data=gl_graph_data,
                        ),
                    )
                )
                ext_names.append("gitleaks")

        # OPA: mini hierarchy from dirty nodes + their parent plays
        opa_addr = os.environ.get("OPA_GRPC_ADDRESS")
        if not opa_addr:
            raise RequiredValidatorDependencyError(
                "Required validator opa not configured for rescan (OPA_GRPC_ADDRESS unset)"
            )
        if opa_addr:
            opa_node_ids: set[str] = {n.node_id for n in dirty_nodes}
            for n in dirty_nodes:
                for src_id, _attrs in g.edges_to(n.node_id, EdgeType.CONTAINS):
                    parent = g.get_node(src_id)
                    if parent is not None and parent.node_type == NodeType.PLAY:
                        opa_node_ids.add(src_id)
            opa_nodes = [node for nid in sorted(opa_node_ids) if (node := g.get_node(nid)) is not None]
            opa_dicts = await asyncio.get_event_loop().run_in_executor(
                None, lambda: content_nodes_to_opa_dicts(opa_nodes, g)
            )
            if opa_dicts:
                opa_payload = {
                    "scan_id": f"{scan_id}-rescan",
                    "hierarchy": [
                        {
                            "root_key": "rescan",
                            "root_type": "rescan",
                            "root_path": "",
                            "nodes": opa_dicts,
                        }
                    ],
                    "collection_set": [],
                    "metadata": {},
                }
                opa_data = await asyncio.get_event_loop().run_in_executor(
                    None, engine_scan._bounded_transport_json, opa_payload
                )
                ext_coros.append(
                    engine_scan._call_validator(
                        opa_addr,
                        ValidateRequest(
                            request_id=f"{scan_id}-rescan",
                            hierarchy_payload=opa_data,
                        ),
                    )
                )
                ext_names.append("opa")

        # Ansible: dirty task payload plus the same project config/plugins
        # used in the initial scan. dirty_node_ids skips full syntax checks.
        ans_addr = os.environ.get("ANSIBLE_GRPC_ADDRESS")
        if not ans_addr:
            raise RequiredValidatorDependencyError(
                "Required validator ansible not configured for rescan (ANSIBLE_GRPC_ADDRESS unset)"
            )
        if ans_addr and session.venv_path:
            task_dicts = [d for d in opa_dicts if d.get("type") == "taskcall" and d.get("key") in dirty_ids]
            if task_dicts:
                ans_payload = {
                    "scan_id": f"{scan_id}-rescan",
                    "hierarchy": [
                        {
                            "root_key": "rescan",
                            "root_type": "rescan",
                            "root_path": "",
                            "nodes": task_dicts,
                        }
                    ],
                    "collection_set": [],
                    "metadata": {},
                }
                ans_opts = session.fix_options or session.scan_options
                ans_data = await asyncio.get_event_loop().run_in_executor(
                    None, engine_scan._bounded_transport_json, ans_payload
                )
                ext_coros.append(
                    engine_scan._call_validator(
                        ans_addr,
                        ValidateRequest(
                            request_id=f"{scan_id}-rescan",
                            hierarchy_payload=ans_data,
                            files=_ansible_context_files(session.working_files),
                            dirty_node_ids=sorted(dirty_ids),
                            venv_path=session.venv_path,
                            session_id=ans_opts.session_id if ans_opts else "",
                            ansible_core_version=(ans_opts.ansible_core_version if ans_opts else ""),
                        ),
                        stream_large_request=True,
                    )
                )
                ext_names.append("ansible")

        return ext_coros, ext_names

    def _build_rescan_bridge(
        self,
        *,
        opt_in_rules: list[str],
        scan_id: str,
        session: SessionState,
        rule_configs: list[object] | None,
    ) -> Callable[[ContentGraph, frozenset[str]], Awaitable[RescanResult]]:
        """Build the dirty-node rescan callback used during graph remediation.

        Args:
            opt_in_rules: Opt-in graph rule IDs requested from validators.
            scan_id: Request identifier for logging.
            session: Active session state.
            rule_configs: Per-rule overrides applied to rescan results.

        Returns:
            Async callback that rescans the supplied dirty nodes.
        """
        enforced_rule_ids = enforced_rule_ids_from_rule_configs(rule_configs)

        async def _rescan_bridge(
            g: ContentGraph,
            dirty_ids: frozenset[str],
        ) -> RescanResult:
            """Rescan dirty nodes via gRPC to all configured validators.

            Native receives the full (slim) graph with ``dirty_node_ids``
            so rules can traverse context beyond the dirty set.  OPA,
            Ansible, and Gitleaks receive node-scoped payloads.  All
            return violations with ``path`` set to ``node_id``.

            Args:
                g: ContentGraph (may have been mutated by transforms).
                dirty_ids: Node IDs that changed since the last pass.

            Returns:
                Merged findings and independent assessment coverage.

            Raises:
                RequiredValidatorDependencyError: If a required validator
                    (native, opa, ansible) is not configured or its RPC fails.
                GraphTransportError: A validator's complete input cannot be transported.
                asyncio.CancelledError: If a validator task is cancelled.
                KeyboardInterrupt: If the process is interrupted during rescan.
                SystemExit: If the process is asked to exit during rescan.
            """
            from apme_engine.argspec_coverage import ARGSPEC_COVERAGE_KEY, decode_argspec_coverage

            all_violations: list[ViolationDict] = []
            infrastructure_violations: list[ViolationDict] = []
            # No response, old validators and malformed metadata cannot prove
            # argument findings fixed. Only Ansible can establish this coverage.
            unassessed = decode_argspec_coverage(None)

            dirty_nodes = [node for nid in sorted(dirty_ids) if (node := g.get_node(nid)) is not None]
            if not dirty_nodes:
                return RescanResult(violations=all_violations, unassessed=unassessed)

            ext_coros, ext_names = await self._rescan_requests(
                g=g,
                dirty_nodes=dirty_nodes,
                dirty_ids=dirty_ids,
                opt_in_rules=opt_in_rules,
                enforced_rule_ids=enforced_rule_ids,
                scan_id=scan_id,
                session=session,
            )
            gitleaks_scope = frozenset(node.node_id for node in dirty_nodes if node.yaml_lines)
            assessment_scopes: dict[str, frozenset[str] | None] = {
                name: (gitleaks_scope if name == "gitleaks" else frozenset(dirty_ids)) for name in ext_names
            }
            if ext_coros:
                results = await asyncio.gather(*ext_coros, return_exceptions=True)
                for name, result in zip(ext_names, results, strict=True):
                    if isinstance(result, BaseException):
                        if isinstance(result, asyncio.CancelledError):
                            raise asyncio.CancelledError from result
                        if isinstance(result, KeyboardInterrupt):
                            raise KeyboardInterrupt from result
                        if isinstance(result, SystemExit):
                            raise SystemExit from result
                        if isinstance(result, GraphTransportError):
                            raise GraphTransportError(str(result)) from result
                        if name in REQUIRED_VALIDATORS:
                            msg = f"Required validator {name} failed during rescan: {result}"
                            raise RequiredValidatorDependencyError(msg) from result
                        logger.warning(
                            "Rescan: optional validator %s failed",
                            name,
                            exc_info=(type(result), result, result.__traceback__),
                        )
                        infrastructure_violations.append(
                            attach_assessment_scope(
                                engine_scan._optional_validator_failure_violation(name),
                                assessment_scopes.get(name),
                            )
                        )
                        continue
                    if name in REQUIRED_VALIDATORS and result.error:
                        msg = f"Required validator {name} RPC failed during rescan: {result.error}"
                        raise RequiredValidatorDependencyError(msg)
                    if result.error:
                        logger.error("Rescan: optional validator %s RPC failed: %s", name, result.error)
                        infrastructure_violations.append(
                            attach_assessment_scope(
                                engine_scan._optional_validator_failure_violation(name),
                                assessment_scopes.get(name),
                            )
                        )
                    for violation in result.violations:
                        if normalize_rule_id(str(violation.get("rule_id", ""))) in _INFRASTRUCTURE_RULES:
                            infra = dict(violation)
                            if not infra.get("source"):
                                infra["source"] = name
                            infrastructure_violations.append(
                                attach_assessment_scope(infra, assessment_scopes.get(name))
                            )
                        else:
                            all_violations.append(violation)
                    if name == "ansible":
                        metadata = result.diagnostics.metadata if result.diagnostics is not None else {}
                        unassessed = decode_argspec_coverage(metadata.get(ARGSPEC_COVERAGE_KEY))

            all_violations = _apply_rule_configs(all_violations, rule_configs or [])
            _merge_session_infrastructure_violations(
                session,
                infrastructure_violations,
                assessed_sources=ext_names,
                assessed_scopes=assessment_scopes,
            )
            return RescanResult(
                violations=filter_noqa_violations(all_violations, g),
                unassessed=unassessed,
                infrastructure_violations=infrastructure_violations,
                assessed_sources=frozenset(ext_names),
                assessed_scopes=assessment_scopes,
            )

        return _rescan_bridge

    async def _session_graph_remediate(  # type: ignore[explicit-any]  # noqa: PLR0913
        self,
        *,
        session: SessionState,
        scan_id: str,
        registry: object,
        scan_fn: Callable[[list[str]], Awaitable[list[ViolationDict]]],
        captured_graph: list[object | None],
        yaml_paths: list[str],
        temp_dir: Path,
        max_passes: int,
        progress_queue: asyncio.Queue[ProgressUpdate | None],
        progress_callback: ProgressCallback,
        _heartbeat: Callable[[], Awaitable[None]],
        format_content: Callable[..., object],
        format_diffs: Sequence[object],
        rule_configs: list[object] | None = None,
    ) -> AsyncIterator[SessionEvent]:
        """Graph-engine remediation — in-memory convergence, graph-authoritative.

        Convergence sends dirty nodes to all validators via gRPC.
        Native receives the full graph with a ``dirty_node_ids`` hint;
        other validators receive node-scoped payloads.  No file I/O
        occurs during convergence.  The ContentGraph is
        authoritative for remaining violations — no final re-scan is
        needed.  Approved changes are spliced to disk.

        Args:
            session: Active session state (mutated in place).
            scan_id: Request identifier for logging.
            registry: Transform registry with node transforms.
            scan_fn: Async scan function that calls ``_scan_pipeline``.
            captured_graph: Single-element list holding the captured
                ``ContentGraph`` from the first ``scan_fn`` call.
            yaml_paths: Absolute YAML file paths under ``temp_dir``.
            temp_dir: Working directory with formatted files.
            max_passes: Maximum convergence passes.
            progress_queue: Queue for streaming progress events.
            progress_callback: ``(phase, msg, frac, level)`` callback.
            _heartbeat: Coroutine factory for periodic heartbeats.
            format_content: Formatter function for post-remediation pass.
            format_diffs: Accumulated format diffs from earlier step.
            rule_configs: Per-rule overrides for validator results and opt-in
                audit GraphRules, applied consistently to scans and rescans.

        Yields:
            SessionEvent: Progress, Tier1Summary, and result events.
        """
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.graph.scanner import (
            load_graph_rules,
            native_rules_dir,
        )
        from apme_engine.remediation.graph_engine import (
            GraphRemediationEngine,
            splice_modifications,
        )
        from apme_engine.remediation.partition import (
            add_classification_to_violations,
        )

        # 1. Initial full-pipeline scan to get violations + graph
        initial_violations = await scan_fn(yaml_paths)

        dep_health_violations = [v for v in initial_violations if _is_dep_health_finding(v)]
        project_violations = [v for v in initial_violations if not _is_dep_health_finding(v)]
        initial_violations = project_violations

        graph = captured_graph[0]
        if not isinstance(graph, ContentGraph):
            logger.warning(
                "No ContentGraph from scan pipeline; falling back to empty graph (scan_id=%s)",
                scan_id,
            )
            graph = ContentGraph()

        # File findings have source/YAML paths rather than graph node IDs.
        # A graph-only rescan cannot establish that they have been fixed.
        session.file_violations = [dict(v) for v in initial_violations if _is_file_finding(v)]
        initial_violations = [v for v in initial_violations if not _is_file_finding(v)]
        # Findings the graph ledger cannot hold are kept for every report:
        # run-level findings with no path, and findings whose path is not a
        # graph node (for example a validator hit in a vars file outside the
        # playbook graph). ``register_violations`` silently drops unknown node
        # IDs, and a file rescan only reproduces findings the file validators
        # can re-derive. Infrastructure failures can be reassessed by a later
        # validator rescan; other unattached findings have no other source.
        unledgered_violations: list[ViolationDict] = []
        ledgered_violations: list[ViolationDict] = []
        for violation in initial_violations:
            path = str(violation.get("path", ""))
            if path and graph.get_node(path) is not None:
                ledgered_violations.append(violation)
            else:
                unledgered_violations.append(violation)
        initial_violations = ledgered_violations
        session.unattached_violations = [
            dict(v)
            for v in unledgered_violations
            if normalize_rule_id(str(v.get("rule_id", ""))) not in _INFRASTRUCTURE_RULES
        ]
        session.infrastructure_violations = [
            dict(v)
            for v in unledgered_violations
            if normalize_rule_id(str(v.get("rule_id", ""))) in _INFRASTRUCTURE_RULES
        ]

        loop = asyncio.get_running_loop()
        originals = await loop.run_in_executor(None, _load_yaml_originals, yaml_paths, temp_dir)

        # 2. Convergence: all validators on dirty nodes via gRPC
        opt_in_rules = graph_rule_opt_in_from_rule_configs(rule_configs)
        rules, missing_opt_in = load_graph_rules(
            rules_dir=native_rules_dir(),
            opt_in_rule_ids=opt_in_rules,
        )
        if missing_opt_in:
            logger.warning(
                "Remediation: requested opt-in graph rules failed to load: %s",
                ", ".join(missing_opt_in),
            )
            _opt_in_warn = ProgressUpdate(
                message=f"Requested audit rule(s) not loaded: {', '.join(missing_opt_in)}",
                phase="graph-tier1",
                level=3,  # WARNING
            )
            session.record_progress(task_linked=is_task_linked_progress(_opt_in_warn.phase))
            self._stamp_progress_update(_opt_in_warn, session)
            session.progress_logs.append(_opt_in_warn)
            yield SessionEvent(progress=_opt_in_warn)

        _rescan_bridge = self._build_rescan_bridge(
            opt_in_rules=opt_in_rules,
            scan_id=scan_id,
            session=session,
            rule_configs=rule_configs,
        )
        ai_provider = self._resolve_ai_provider(session.fix_options)
        assess_pause = bool(session.fix_options and session.fix_options.assess_pause)
        # interactive controls Gate 1 after BeginRemediate; assess_pause only
        # defers Tier 1 splice / AI until then (ADR-064 — independent flags).
        interactive = bool(session.fix_options and session.fix_options.interactive)
        defer_tier1 = interactive or assess_pause
        # Option C: when interactive + AI, Gate 1 is Tier 1 only; AI runs after approval.
        # Assess-pause also defers AI until after BeginRemediate.
        skip_ai = defer_tier1 and bool(session.fix_options and session.fix_options.enable_ai)

        ai_concurrency = parse_ai_concurrency()

        graph_engine = GraphRemediationEngine(
            registry=registry,  # type: ignore[arg-type]
            graph=graph,
            rules=rules,
            max_passes=max_passes,
            max_ai_concurrency=ai_concurrency,
            progress_callback=progress_callback,
            rescan_fn=_rescan_bridge,
            ai_provider=ai_provider,
            ai_phase_start_cb=None,
        )
        if ai_provider and not skip_ai:

            def _on_ai_phase_start(tier2_violations: list[ViolationDict]) -> None:
                """Re-anchor budget at AI gate with AI-only estimate (ADR-068).

                Args:
                    tier2_violations: Tier-2 violations entering the AI phase.
                """
                self._begin_ai_operation_budget(
                    session,
                    ai_violations=tier2_violations,
                    max_ai_attempts=graph_engine._max_ai_attempts,  # noqa: SLF001
                    concurrency=ai_concurrency,
                )

            graph_engine._ai_phase_start_cb = _on_ai_phase_start  # noqa: SLF001
        session.graph_engine = graph_engine

        hb_task: asyncio.Task[None] = asyncio.create_task(_heartbeat())  # type: ignore[arg-type]
        remediate_task = asyncio.create_task(
            graph_engine.remediate(
                initial_violations,
                interactive=defer_tier1,
                skip_ai=skip_ai,
            ),
        )

        try:
            async for event in self._drain_remediate_task(session, remediate_task, progress_queue):
                yield event
                if event.WhichOneof("event") == "error":
                    return

            if remediate_task.cancelled():
                return
            graph_report = remediate_task.result()
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task
            if not remediate_task.done():
                remediate_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await remediate_task

        # Persist graph + originals on session for approval gate
        session.content_graph = graph
        session.graph_originals = originals

        assess_pause = bool(session.fix_options and session.fix_options.assess_pause)
        interactive = bool(session.fix_options and session.fix_options.interactive)
        defer_tier1 = interactive or assess_pause
        tier1_node_proposals = list(graph_report.tier1_proposals) if defer_tier1 else []

        # 3. Splice approved modifications and write patched files.
        # Interactive / assess-pause: defer splice until ApprovalRequest or
        # BeginRemediate auto-apply (no disk writes yet).
        try:
            patches = [] if defer_tier1 and tier1_node_proposals else splice_modifications(graph, originals)
        except SpliceConflictError as exc:
            yield SessionEvent(error=SessionError(code="remediation_failed", message=str(exc)))
            return

        _format_spliced_patches(patches, originals, temp_dir, formatter=format_content)

        for patch in patches:
            patch.diff = "".join(
                difflib.unified_diff(
                    patch.original.splitlines(keepends=True),
                    patch.patched.splitlines(keepends=True),
                    fromfile=f"a/{Path(patch.path).name}",
                    tofile=f"b/{Path(patch.path).name}",
                )
            )

        for patch in patches:
            patch_abs = Path(patch.path)
            if not patch_abs.is_absolute():
                patch_abs = temp_dir / patch_abs
            patch_abs.write_text(patch.patched, encoding="utf-8")

        if patches:
            for patch in patches:
                session.working_files[_working_files_key(temp_dir, patch.path)] = patch.patched.encode("utf-8")
            from apme_engine.daemon import engine_server

            await engine_server._refresh_session_file_violations(session)

        # 4. Remaining violations — sourced from the graph (authoritative).
        # Copy before enrichment so classification metadata does not mutate
        # the graph-owned NodeState snapshot objects.
        remaining = [dict(v) for v in graph_report.remaining_violations]
        remaining.extend(dep_health_violations)
        remaining.extend(dict(v) for v in session.file_violations)
        _extend_with_unattached(remaining, session)
        add_classification_to_violations(remaining)
        session.dep_health_violations = [dict(v) for v in remaining if _is_dep_health_finding(v)]

        from apme_engine.remediation.partition import count_by_remediation_class

        rem_counts = count_by_remediation_class(remaining)

        # 5. Build Tier 1 summary
        tier1_patches: list[FilePatch] = []
        for patch in patches:
            rel_path = _working_files_key(temp_dir, patch.path)
            orig = session.original_files.get(rel_path, patch.original.encode("utf-8"))
            proto_patch = FilePatch(
                path=rel_path,
                original=orig,
                patched=patch.patched.encode("utf-8"),
                diff=patch.diff,
                applied_rules=patch.rule_ids,
            )
            tier1_patches.append(proto_patch)
            session.working_files[rel_path] = patch.patched.encode("utf-8")

        session.tier1_patches = tier1_patches
        session.remaining_ai = [v for v in remaining if not _is_file_finding(v)]
        session.remaining_manual = [v for v in remaining if _is_file_finding(v)]

        # 6. Enrich violations with node YAML from the graph progression.
        _enrich_violations_from_graph(remaining, graph, fixed=False)
        remaining_protos = [violation_dict_to_proto(v) for v in remaining]
        for fv in graph_report.fixed_violations:
            fv["remediation_class"] = RemediationClass.AUTO_FIXABLE
        _enrich_violations_from_graph(graph_report.fixed_violations, graph, fixed=True)
        fixed_protos = [violation_dict_to_proto(v) for v in graph_report.fixed_violations]
        session.report = FixReport(
            passes=graph_report.passes,
            fixed=graph_report.fixed,
            remaining_ai=rem_counts.get("ai-candidate", 0),
            remaining_manual=rem_counts.get("manual-review", 0),
            oscillation_detected=graph_report.oscillation_detected,
            remaining_violations=remaining_protos,
            fixed_violations=fixed_protos,
        )

        # Deferred Tier 1: transforms are staged — not applied yet.
        # Saying "fixed" / "nodes modified" here misleads after a later partial approval.
        if defer_tier1 and tier1_node_proposals:
            _t1_msg = (
                f"Graph Tier 1 ready for review: {graph_report.passes} pass(es), "
                f"{len(tier1_node_proposals)} proposed fix(es) on "
                f"{graph_report.nodes_modified} node(s) (not applied until approved)"
            )
        else:
            _t1_msg = (
                f"Graph Tier 1 converged: {graph_report.passes} pass(es), "
                f"{graph_report.fixed} fixed, {graph_report.nodes_modified} nodes modified"
            )
        _t1_done = ProgressUpdate(message=_t1_msg, phase="graph-tier1", level=2)
        session.progress_logs.append(_t1_done)
        yield SessionEvent(progress=_t1_done)

        # Interactive / assess-pause: report-only Tier1Summary (patches deferred).
        yield SessionEvent(
            tier1_complete=Tier1Summary(
                applied_patches=tier1_patches,
                format_diffs=list(format_diffs),
                idempotency_ok=session.idempotency_ok,
                report=session.report,
            ),
        )

        # Stage Tier 1 proposals whenever splice was deferred (Gate 1 or
        # assess→auto-apply). Only interactive sets awaiting_tier1_gate.
        if defer_tier1 and tier1_node_proposals:
            t1_proposals = self._build_tier1_proposals(tier1_node_proposals)
            for p in t1_proposals:
                session.proposals[p.id] = p
            session.tier1_proposals = list(tier1_node_proposals)
            session.current_tier = 1
            if interactive:
                session.awaiting_tier1_gate = True

        # ADR-064: assess pause — emit findings, wait for BeginRemediate.
        if assess_pause:
            finding_protos = [
                v
                for v in list(remaining_protos) + list(fixed_protos)
                if not _is_dep_health_finding({"source": v.source, "rule_id": v.rule_id})
            ]
            session.awaiting_assess = True
            session.status = AWAITING_APPROVAL
            session.assess_findings = list(finding_protos)
            yield SessionEvent(
                findings=FindingsReady(
                    violations=finding_protos,
                    status=session.status,
                    ttl_seconds=session.ttl_seconds,
                ),
            )
            return

        # Gate 1: interactive Tier 1 proposals (Option C).
        if interactive and tier1_node_proposals:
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

        # Interactive + AI but no Tier 1 proposals: skip Gate 1, triage then AI.
        if interactive and session.fix_options and session.fix_options.enable_ai:
            async for event in self._session_enter_ai_phase(session):
                yield event
            return

        # Yield AI proposals for human approval, or complete immediately.
        # Build "declined" entries for AI-candidate violations the AI couldn't fix
        # so the user sees them in the review panel.
        proposed_proposals = self._build_graph_proposals(graph_report.ai_proposals) if graph_report.ai_proposals else []
        proposed_rule_files: set[tuple[str, str]] = set()
        for p in proposed_proposals:
            for raw_rid in p.rule_id.split(","):
                clean_rid = raw_rid.strip()
                if clean_rid:
                    proposed_rule_files.add((clean_rid, p.file))

        declined_proposals = self._build_declined_proposals(
            remaining,
            proposed_rule_files,
            start_idx=len(proposed_proposals),
        )
        all_proposals = proposed_proposals + declined_proposals

        if proposed_proposals:
            for p in proposed_proposals:
                session.proposals[p.id] = p
            session.review_declined_proposals = {p.id: p for p in declined_proposals}
            session.ai_proposals = list(graph_report.ai_proposals) if graph_report.ai_proposals else []
            session.current_tier = 2
            session.status = AWAITING_APPROVAL

            yield SessionEvent(
                proposals=ProposalsReady(
                    approval_token=_current_approval_token(session),
                    proposals=all_proposals,
                    tier=session.current_tier,
                    status=session.status,
                ),
            )
        else:
            session.status = COMPLETE
            async for event in self._session_build_result(session):
                yield event
