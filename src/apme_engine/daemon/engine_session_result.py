"""Engine session serialization and reporting helpers."""

from __future__ import annotations

import difflib
import json
from collections.abc import AsyncIterator, Sequence

from apme.v1.common_pb2 import (
    ScanSummary,
)
from apme.v1.engine_pb2 import (
    FilePatch,
    FixReport,
    SessionEvent,
    SessionResult,
)
from apme.v1.reporting_pb2 import (
    FixCompletedEvent,
    ProposalOutcome,
)
from apme_engine.daemon.engine_server_helpers import _build_manifest as _build_manifest
from apme_engine.daemon.engine_server_helpers import logger as logger
from apme_engine.daemon.engine_server_state import EngineServicerState
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.daemon.violation_convert import violation_dict_to_proto


class EngineSessionResultMixin(EngineServicerState):
    """Engine session serialization and reporting helpers."""

    async def _session_serialize_result(
        self,
        session: SessionState,
    ) -> AsyncIterator[SessionEvent]:
        """Build and yield the final SessionResult event without side effects.

        Args:
            session: Completed session with working files to diff.

        Yields:
            SessionEvent: Event containing the SessionResult.
        """
        patches: list[FilePatch] = []
        for path, patched in session.working_files.items():
            original = session.original_files.get(path, b"")
            if patched != original:
                diff = "".join(
                    difflib.unified_diff(
                        original.decode("utf-8", errors="replace").splitlines(keepends=True),
                        patched.decode("utf-8", errors="replace").splitlines(keepends=True),
                        fromfile=f"a/{path}",
                        tofile=f"b/{path}",
                    ),
                )
                patches.append(
                    FilePatch(
                        path=path,
                        original=original,
                        patched=patched,
                        diff=diff,
                    )
                )

        remaining_violations = [violation_dict_to_proto(v) for v in session.remaining_ai + session.remaining_manual]

        report = session.report or FixReport()

        session_event = SessionEvent(
            result=SessionResult(
                patches=patches,
                report=report,
                remaining_violations=remaining_violations,
                fixed_violations=list(report.fixed_violations),
                # Aggregate scan diagnostics for direct clients (issue #512);
                # same source the reporting path emits via
                # FixCompletedEvent.diagnostics. None leaves the field unset.
                diagnostics=session.scan_diagnostics,
            ),
        )
        yield session_event

    async def _session_build_result(
        self,
        session: SessionState,
    ) -> AsyncIterator[SessionEvent]:
        """Build and yield the final SessionResult event.

        Args:
            session: Completed session with working files to diff.

        Yields:
            SessionEvent: Event containing the SessionResult.
        """
        result: SessionResult | None = None
        async for event in self._session_serialize_result(session):
            yield event
            if event.HasField("result"):
                result = event.result
        if result is not None:
            await self._session_report_result(session, result)

    async def _session_report_result(self, session: SessionState, result: SessionResult) -> None:
        """Schedule completion reporting after delivering the client's result.

        The emission is fire-and-forget (issue #537): session streams must
        terminate without waiting on reporting-sink RPCs.  The tracked
        background task is drained with a bounded grace at engine shutdown
        (``event_emitter.stop_sinks``).

        Args:
            session: Completed session supplying reporting metadata.
            result: Delivered result with final patches and findings.
        """
        # The gateway derives scan_type from operation intent (ADR-039).
        from apme_engine.daemon import engine_server

        engine_server.schedule_fix_completed(
            self._build_fix_event(
                session,
                list(result.remaining_violations),
                list(result.fixed_violations),
                list(result.patches),
            )
        )

    @staticmethod
    def _build_fix_event(
        session: SessionState,
        remaining_violations: Sequence[object],
        fixed_violations: Sequence[object] | None = None,
        patches: Sequence[object] | None = None,
    ) -> FixCompletedEvent:
        """Build a FixCompletedEvent from completed session state.

        Args:
            session: Completed session.
            remaining_violations: Proto violations still open.
            fixed_violations: Proto violations that Tier 1 would fix.
            patches: FilePatch objects with per-file diffs.

        Returns:
            FixCompletedEvent ready for emission.
        """
        proposal_outcomes: list[ProposalOutcome] = []
        for meta in session.approved_proposals:
            tier_val = meta.get("tier", 0)
            conf_val = meta.get("confidence", 0.0)
            proposal_outcomes.append(
                ProposalOutcome(
                    proposal_id=str(meta.get("proposal_id", "")),
                    rule_id=str(meta.get("rule_id", "")),
                    file=str(meta.get("file", "")),
                    tier=int(tier_val) if isinstance(tier_val, (int, float, str)) else 0,
                    confidence=float(conf_val) if isinstance(conf_val, (int, float, str)) else 0.0,
                    status="approved",
                )
            )
        for meta in session.rejected_proposals.values():
            tier_val = meta.get("tier", 0)
            conf_val = meta.get("confidence", 0.0)
            proposal_outcomes.append(
                ProposalOutcome(
                    proposal_id=str(meta.get("proposal_id", "")),
                    rule_id=str(meta.get("rule_id", "")),
                    file=str(meta.get("file", "")),
                    tier=int(tier_val) if isinstance(tier_val, (int, float, str)) else 0,
                    confidence=float(conf_val) if isinstance(conf_val, (int, float, str)) else 0.0,
                    status="rejected",
                )
            )
        for pid, p in session.proposals.items():
            if pid in session.rejected_proposals:
                continue
            proposal_outcomes.append(
                ProposalOutcome(
                    proposal_id=pid,
                    rule_id=p.rule_id,
                    file=p.file,
                    tier=p.tier,
                    confidence=p.confidence,
                    status="rejected",
                )
            )

        from apme_engine.remediation.partition import count_by_remediation_class

        all_remaining = list(session.remaining_ai) + list(session.remaining_manual)
        report = session.report or FixReport()
        rem_counts = count_by_remediation_class(all_remaining)
        summary = ScanSummary(
            total=len(all_remaining) + report.fixed,
            auto_fixable=report.fixed,
            ai_candidate=rem_counts.get("ai-candidate", 0),
            manual_review=rem_counts.get("manual-review", 0),
        )

        manifest = _build_manifest(session)

        graph_json = ""
        if session.content_graph is not None:
            try:
                graph_json = json.dumps(
                    session.content_graph.to_dict(),  # type: ignore[attr-defined]
                    default=str,
                )
            except Exception:
                logger.warning("Failed to serialize ContentGraph for event", exc_info=True)

        return FixCompletedEvent(
            scan_id=session.scan_id or session.session_id,
            session_id=session.session_id,
            project_path=session.project_root,
            source="cli",
            remaining_violations=remaining_violations,  # type: ignore[arg-type]
            fixed_violations=fixed_violations or [],  # type: ignore[arg-type]
            summary=summary,
            report=report,
            proposals=proposal_outcomes,
            logs=session.progress_logs,
            patches=patches or [],  # type: ignore[arg-type]
            manifest=manifest,
            content_graph_json=graph_json,
            diagnostics=session.scan_diagnostics,  # issue #512: same source as SessionResult
        )
