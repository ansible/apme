"""Tests for session management and FixSession bidirectional stream (ADR-028)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    FixReport,
    SessionEvent,
)
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.engine.models import ViolationDict
from tests.support.session_helpers import (
    _noop_format,
    _noop_heartbeat,
)


class TestSessionGraphRemediate:
    """Tests for _session_graph_remediate (graph engine remediation path).

    Exercises ``GraphRemediationEngine`` in-memory convergence, splicing
    results to disk, and graph-authoritative reporting of remaining violations.
    """

    @pytest.mark.parametrize("splice_conflict", [False, True])  # type: ignore[untyped-decorator]
    async def test_happy_path_produces_patches_and_events(self, tmp_path: Path, splice_conflict: bool) -> None:
        """Graph engine fixes violations, splices files, and emits correct events.

        Args:
            tmp_path: Pytest temporary directory fixture.
            splice_conflict: Whether source assembly reports conflicting edits.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
        from apme_engine.remediation.graph_engine import FilePatch as EngineFilePatch
        from apme_engine.remediation.graph_engine import GraphFixReport, SpliceConflictError

        servicer = EngineServicer.__new__(EngineServicer)

        yaml_content = "- name: Install\n  apt:\n    name: nginx\n    state: present\n"
        patched_content = "- name: Install\n  ansible.builtin.apt:\n    name: nginx\n    state: present\n"
        play_file = tmp_path / "play.yml"
        play_file.write_text(yaml_content)

        graph = ContentGraph()
        graph.add_node(
            ContentNode(
                identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
                file_path=str(play_file),
                yaml_lines=yaml_content,
            )
        )

        session = SessionState(session_id="test-graph-happy")
        session.working_files = {"play.yml": yaml_content.encode()}
        session.original_files = dict(session.working_files)

        call_count = [0]

        async def scan_fn(paths: list[str]) -> list[ViolationDict]:
            call_count[0] += 1
            if call_count[0] == 1:
                return [{"rule_id": "L001", "message": "Use FQCN", "file": "play.yml", "line": 2}]
            return []

        mock_report = GraphFixReport(
            passes=1,
            fixed=1,
            nodes_modified=1,
            fixed_violations=[{"rule_id": "L001", "message": "Use FQCN", "file": "play.yml", "line": 2}],
        )
        mock_patches = [
            EngineFilePatch(
                path=str(play_file),
                original=yaml_content,
                patched=patched_content,
                diff="",
                rule_ids=["L001"],
            )
        ]

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch(
                "apme_engine.remediation.graph_engine.splice_modifications",
                return_value=mock_patches,
                side_effect=SpliceConflictError("conflicting graph edits") if splice_conflict else None,
            ),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
            patch(
                "apme_engine.daemon.engine_server._refresh_session_file_violations", new_callable=AsyncMock
            ) as refresh,
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=mock_report)

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-graph-1",
                registry=MagicMock(),
                scan_fn=scan_fn,
                captured_graph=[graph],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a, **kwargs: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        if splice_conflict:
            refresh.assert_not_awaited()
        else:
            refresh.assert_awaited_once_with(session)
        assert call_count[0] == 1, f"scan_fn should be called once (initial only, no final scan), got {call_count[0]}"

        # Verify the validator bridge (rescan_fn) was wired into the engine
        _, gre_kwargs = MockGRE.call_args
        assert "rescan_fn" in gre_kwargs, "rescan_fn must be passed to GraphRemediationEngine"
        assert callable(gre_kwargs["rescan_fn"])

        event_types = [e.WhichOneof("event") for e in events]
        if splice_conflict:
            assert event_types[-1] == "error"
            assert "tier1_complete" not in event_types
            assert "result" not in event_types
            assert events[-1].error.code == "remediation_failed"
            assert events[-1].error.message == "conflicting graph edits"
            assert session.working_files["play.yml"] == yaml_content.encode()
            assert play_file.read_text() == yaml_content
            assert session.status != 3
            return
        assert "progress" in event_types
        assert "tier1_complete" in event_types
        assert "result" in event_types

        progress_msgs = [e.progress.message for e in events if e.HasField("progress")]
        assert any("Graph Tier 1 converged" in m for m in progress_msgs)
        assert any("1 pass(es)" in m for m in progress_msgs)
        assert any("1 nodes modified" in m for m in progress_msgs)

        t1 = next(e for e in events if e.HasField("tier1_complete"))
        assert len(t1.tier1_complete.applied_patches) == 1
        assert t1.tier1_complete.applied_patches[0].path == "play.yml"
        assert t1.tier1_complete.applied_patches[0].applied_rules == ["L001"]
        report = t1.tier1_complete.report
        assert report is not None
        assert report.passes == 1
        assert report.fixed == 1

        assert session.status == 3  # COMPLETE
        assert len(session.tier1_patches) == 1
        assert session.working_files["play.yml"] == patched_content.encode()

        assert play_file.read_text() == patched_content

    async def test_no_violations_yields_clean_report(self, tmp_path: Path) -> None:
        """No violations → no patches, clean report with passes=1, fixed=0.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        play_file = tmp_path / "play.yml"
        play_file.write_text("- name: OK\n  ansible.builtin.debug:\n    msg: hi\n")

        session = SessionState(session_id="test-graph-clean")
        session.working_files = {"play.yml": play_file.read_bytes()}
        session.original_files = dict(session.working_files)

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        async def async_scan_fn(_paths: list[str]) -> list[ViolationDict]:
            return []

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=GraphFixReport(passes=1, fixed=0))

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-clean",
                registry=MagicMock(),
                scan_fn=async_scan_fn,
                captured_graph=[ContentGraph()],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a, **kwargs: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        assert session.status == 3
        assert session.tier1_patches == []
        assert session.report is not None
        assert session.report.passes == 1
        assert session.report.fixed == 0

    async def test_fallback_on_missing_graph(self, tmp_path: Path) -> None:
        """When captured_graph has None, falls back to empty ContentGraph.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        play_file = tmp_path / "play.yml"
        play_file.write_text("- name: Test\n  debug:\n    msg: hi\n")

        session = SessionState(session_id="test-graph-none")
        session.working_files = {"play.yml": play_file.read_bytes()}
        session.original_files = dict(session.working_files)

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        async def async_scan_fn_none(_paths: list[str]) -> list[ViolationDict]:
            return []

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=GraphFixReport(passes=1, fixed=0))

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-none",
                registry=MagicMock(),
                scan_fn=async_scan_fn_none,
                captured_graph=[None],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a, **kwargs: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        assert session.status == 3
        MockGRE.assert_called_once()

    async def test_remaining_violations_from_graph(self, tmp_path: Path) -> None:
        """Remaining violations come from graph_report, not a final scan.

        All remaining violations are stored in session.remaining_ai.
        Classification counts come from count_by_remediation_class.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        play_file = tmp_path / "play.yml"
        play_file.write_text("- name: Test\n  debug:\n    msg: hi\n")

        session = SessionState(session_id="test-graph-part")
        session.working_files = {"play.yml": play_file.read_bytes()}
        session.original_files = dict(session.working_files)

        remaining: list[ViolationDict] = [
            {"rule_id": "L042", "message": "Complex fix needed", "file": "play.yml", "line": 1},
            {"rule_id": "L099", "message": "Manual review needed", "file": "play.yml", "line": 1},
        ]

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        async def async_scan_fn_part(_paths: list[str]) -> list[ViolationDict]:
            return remaining

        mock_report = GraphFixReport(
            passes=1,
            fixed=0,
            remaining_violations=remaining,
        )

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=mock_report)

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-part",
                registry=MagicMock(),
                scan_fn=async_scan_fn_part,
                captured_graph=[ContentGraph()],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a, **kwargs: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        assert session.remaining_ai == remaining
        assert session.remaining_manual == []
        assert session.report is not None
        assert session.report.remaining_ai == 2
        assert session.report.remaining_manual == 0

    def test_reconcile_after_approval_preserves_dependency_health_violations(self) -> None:
        """Post-approval reconciliation keeps dependency-health findings.

        These violations are not stored in the graph ledger, so they must be
        carried in session state across the approval boundary.
        """
        from apme_engine.daemon.session_approval import _reconcile_after_approval
        from apme_engine.engine.models import RemediationClass
        from apme_engine.graph.content_graph import ContentGraph

        session = SessionState(session_id="dep-health-preserve")
        session.dep_health_violations = [
            {
                "rule_id": "P001",
                "message": "Certified collection health issue",
                "file": "",
                "source": "collection_health",
                "remediation_class": RemediationClass.MANUAL_REVIEW,
            }
        ]
        session.report = FixReport(passes=1, fixed=0, remaining_manual=1)

        _reconcile_after_approval(session, ContentGraph(), set())

        assert session.remaining_ai == []
        assert len(session.remaining_manual) == 1
        assert session.remaining_manual[0]["source"] == "collection_health"
        assert session.report is not None
        assert session.report.remaining_ai == 0
        assert session.report.remaining_manual == 1

    async def test_skips_tier2_ai(self, tmp_path: Path) -> None:
        """Graph path goes directly to COMPLETE — no Tier 2 proposals.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from unittest.mock import MagicMock

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph
        from apme_engine.remediation.graph_engine import GraphFixReport

        servicer = EngineServicer.__new__(EngineServicer)

        play_file = tmp_path / "play.yml"
        play_file.write_text("- name: Test\n  debug:\n    msg: hi\n")

        session = SessionState(session_id="test-graph-no-t2")
        session.working_files = {"play.yml": play_file.read_bytes()}
        session.original_files = dict(session.working_files)

        progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

        async def async_scan_fn_no_t2(_paths: list[str]) -> list[ViolationDict]:
            return []

        with (
            patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
            patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as MockGRE,
            patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
            patch("apme_engine.remediation.partition.add_classification_to_violations"),
        ):
            MockGRE.return_value.remediate = AsyncMock(return_value=GraphFixReport(passes=1, fixed=0))

            events: list[SessionEvent] = []
            async for event in servicer._session_graph_remediate(
                session=session,
                scan_id="scan-no-t2",
                registry=MagicMock(),
                scan_fn=async_scan_fn_no_t2,
                captured_graph=[ContentGraph()],
                yaml_paths=[str(play_file)],
                temp_dir=tmp_path,
                max_passes=5,
                progress_queue=progress_queue,
                progress_callback=lambda *a, **kwargs: None,
                _heartbeat=_noop_heartbeat,
                format_content=_noop_format,
                format_diffs=[],
            ):
                events.append(event)

        event_types = [e.WhichOneof("event") for e in events]
        assert "proposals" not in event_types
        assert "result" in event_types
        assert session.status == 3  # COMPLETE
