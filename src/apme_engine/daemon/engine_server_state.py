"""State shared by the Engine gRPC servicer mixins."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, cast

from apme.v1.common_pb2 import File, ProgressUpdate
from apme.v1.engine_pb2 import FixOptions, Proposal, SessionEvent, SessionResult
from apme_engine.daemon.session import SessionState, SessionStore
from apme_engine.engine.models import ViolationDict
from apme_engine.venv_manager.session import VenvSessionManager

if TYPE_CHECKING:
    from apme_engine.daemon.engine_scan import ScanOutcome
    from apme_engine.daemon.engine_server_helpers import _FormatBatchResult
    from apme_engine.remediation.ai_provider import AIProvider
    from apme_engine.remediation.graph_engine import ProgressCallback


class EngineServicerState:
    """State and cross-mixin protocol for the Engine gRPC servicer mixins.

    The method declarations document the cross-mixin surface so each mixin can
    be type-checked independently without an ``Any`` getattr escape hatch.
    """

    _venv_mgr: VenvSessionManager | None = None
    _galaxy_proxy_cfg_lock: asyncio.Lock | None = None
    _session_store: SessionStore | None = None

    def _get_session_store(self) -> SessionStore:
        """Return the shared session store.

        Returns:
            Session store instance.
        """
        return cast("SessionStore", None)

    @staticmethod
    def _format_files(files: list[File]) -> _FormatBatchResult:
        """Format YAML files and return diffs plus skip diagnostics.

        Args:
            files: File protos to format.

        Returns:
            Format batch result.
        """
        return cast("_FormatBatchResult", None)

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
        rescan_deps: bool = False,
    ) -> ScanOutcome:
        """Run the scan pipeline.

        Args:
            temp_dir: Working directory with materialized files.
            files: Uploaded files.
            scan_id: Scan identifier.
            dependency_files: Git dependency snapshot.
            ansible_context_files: Ansible context files.
            ansible_core_version: Target ansible-core version.
            collection_specs: Collection specifiers.
            include_scandata: Whether to include scandata.
            session_id: Optional session id for venv reuse.
            progress_callback: Optional progress sink.
            galaxy_cfg_path: Session-scoped Galaxy config.
            rule_configs: Per-rule overrides.
            rule_configs_complete: Whether overrides cover the full catalog.
            skip_validators: Validators to skip.
            rescan_deps: Bust the collection health findings cache (ADR-051).

        Returns:
            Typed scan outcome.
        """
        return cast("ScanOutcome", None)

    @staticmethod
    def _stamp_progress_update(update: ProgressUpdate, session: SessionState) -> None:
        """Attach session-scoped deadline metadata to a progress event.

        Args:
            update: Progress event.
            session: Active session state.
        """
        return None

    @staticmethod
    def _progress_matches_phase(update: ProgressUpdate, session: SessionState) -> bool:
        """Return whether progress belongs to the active session phase.

        Args:
            update: Progress event.
            session: Active session state.

        Returns:
            True when the update matches the session phase.
        """
        return False

    def _check_deadline_event(self, session: SessionState) -> SessionEvent | None:
        """Build an error event when the operation deadline has passed.

        Args:
            session: Active session state.

        Returns:
            Error event, or None while within budget.
        """
        return None

    @staticmethod
    def _begin_non_ai_operation_budget(
        session: SessionState,
        *,
        violation_count: int = 0,
    ) -> None:
        """Start the non-AI operation budget.

        Args:
            session: Active session state.
            violation_count: Violation count for the estimate.
        """
        return None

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
        """Start or re-anchor the AI operation budget.

        Args:
            session: Active session state.
            violations: Candidate violations.
            registry: Optional transform registry.
            ai_violations: AI candidate violations.
            max_ai_attempts: Maximum AI attempts.
            concurrency: AI concurrency limit.
        """
        return None

    def _drain_remediate_task(
        self,
        session: SessionState,
        remediate_task: asyncio.Task[object],
        progress_queue: asyncio.Queue[ProgressUpdate | None],
    ) -> AsyncIterator[SessionEvent]:
        """Drain remediation progress while a task runs.

        Args:
            session: Active session state.
            remediate_task: Running remediation task.
            progress_queue: Progress queue.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)

    def _session_graph_remediate(  # type: ignore[explicit-any]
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
        """Run graph remediation for a session.

        Args:
            session: Active session state.
            scan_id: Scan identifier.
            registry: Transform registry.
            scan_fn: Async scan callback.
            captured_graph: Holder for the parsed graph.
            yaml_paths: YAML paths to remediate.
            temp_dir: Working directory.
            max_passes: Maximum convergence passes.
            progress_queue: Progress queue.
            progress_callback: Progress sink.
            _heartbeat: Heartbeat coroutine factory.
            format_content: Formatter callback.
            format_diffs: Formatter diffs.
            rule_configs: Per-rule overrides.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)

    @staticmethod
    def _resolve_ai_provider(fix_opts: FixOptions | None) -> AIProvider | None:
        """Resolve the configured AI provider.

        Args:
            fix_opts: Session fix options.

        Returns:
            Provider instance, or None.
        """
        return None

    @staticmethod
    def _build_tier1_proposals(tier1_node_proposals: Sequence[object]) -> list[Proposal]:
        """Build proposal protos from Tier-1 node proposals.

        Args:
            tier1_node_proposals: Tier-1 node proposals.

        Returns:
            Proposal protos.
        """
        return []

    @staticmethod
    def _build_graph_proposals(ai_node_proposals: Sequence[object]) -> list[Proposal]:
        """Build proposal protos from graph AI proposals.

        Args:
            ai_node_proposals: Graph AI proposals.

        Returns:
            Proposal protos.
        """
        return []

    @staticmethod
    def _build_declined_proposals(
        remaining_violations: Sequence[Mapping[str, object]],
        proposed_rule_files: set[tuple[str, str]],
        start_idx: int = 0,
    ) -> list[Proposal]:
        """Build proposal protos for declined findings.

        Args:
            remaining_violations: Remaining violation mappings.
            proposed_rule_files: Rule/file pairs already proposed.
            start_idx: Starting proposal index.

        Returns:
            Proposal protos.
        """
        return []

    def _session_enter_ai_phase(
        self,
        session: SessionState,
        *,
        report_completion: bool = True,
    ) -> AsyncIterator[SessionEvent]:
        """Enter the interactive AI proposal phase.

        Args:
            session: Active session state.
            report_completion: Whether to emit completion reporting.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)

    def _session_handle_ai_escalate(
        self,
        session: SessionState,
        targets: list[tuple[str, frozenset[str]]],
    ) -> AsyncIterator[SessionEvent]:
        """Handle an AI escalation request.

        Args:
            session: Active session state.
            targets: Requested escalation targets.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)

    async def _session_report_result(self, session: SessionState, result: SessionResult) -> None:
        """Emit completion reporting after delivering the result.

        Args:
            session: Completed session state.
            result: Delivered result payload.
        """
        return None

    def _session_serialize_result(self, session: SessionState) -> AsyncIterator[SessionEvent]:
        """Build and yield the final SessionResult event.

        Args:
            session: Completed session state.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)

    def _session_build_result(self, session: SessionState) -> AsyncIterator[SessionEvent]:
        """Build, yield, and report the final SessionResult.

        Args:
            session: Completed session state.

        Returns:
            Async iterator of session events.
        """
        return cast("AsyncIterator[SessionEvent]", None)
