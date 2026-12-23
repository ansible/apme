"""Tests for session management and FixSession bidirectional stream (ADR-028)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    FixOptions,
    FixReport,
    Proposal,
    SessionEvent,
    SessionResult,
)
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.daemon.session_approval import SessionApproval
from apme_engine.engine.models import ViolationDict


class TestSessionApprovalGatesPart3:
    """Unit tests for multi-gate approval sequencing and proposal isolation."""

    @pytest.fixture(autouse=True)  # type: ignore[untyped-decorator]
    def _mock_native_for_upstream_transaction_tests(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Isolate approval transaction tests from the Native RPC.

        Args:
            request: Current test identity.
            monkeypatch: Installs the isolated RPC mock.
        """
        isolated = {
            "test_legacy_ids_may_include_offered_declined_rows",
            "test_reporting_does_not_hold_close_or_disconnect",
            "test_failed_approval_persistence_is_retryable",
            "test_disconnect_during_persistence_finishes_ai_transition",
            "test_gates_format_the_same_role_include_patch",
            "test_resumed_approvals_do_not_race_preview",
            "test_conflicting_approval_emits_session_error",
            "test_failed_legacy_rollback_keeps_proposal_pending",
        }
        if request.node.name.split("[", 1)[0] in isolated:
            from apme_engine.daemon import engine_server

            monkeypatch.setattr(engine_server, "_refresh_session_file_violations", AsyncMock())

    def test_partial_graph_tier1_approval_reverts_declined_nodes(self) -> None:
        """Approving 1 of 2 Tier 1 proposals keeps only that node's edits.

        Interactive Gate 1 stages transforms on many nodes; partial approval
        must reject the rest so splice does not write declined fixes.
        """
        from dataclasses import replace

        from apme.v1.engine_pb2 import Proposal
        from apme_engine.daemon.session_approval import _apply_graph_approvals
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
        from apme_engine.remediation.graph_engine import Tier1NodeProposal

        original = "- name: t\n  apt:\n    name: x\n"
        fixed = "- name: t\n  ansible.builtin.apt:\n    name: x\n"

        def _node(path: str, file_path: str) -> ContentNode:
            node = ContentNode(
                identity=NodeIdentity(path=path, node_type=NodeType.TASK),
                file_path=file_path,
                line_start=1,
                line_end=3,
                module="apt",
                yaml_lines=original,
            )
            node.record_state(0, "scanned")
            node.update_from_yaml(fixed)
            node.record_state(1, "transformed", source="deterministic")
            # Mark the scan baseline approved so reject keeps the first snapshot
            # when no later progression entry is approved (source="" scan row).
            node.progression[0] = replace(node.progression[0], approved=True)
            return node

        graph = ContentGraph()
        n0 = _node("a.yml/tasks[0]", "a.yml")
        n1 = _node("b.yml/tasks[0]", "b.yml")
        graph.add_node(n0)
        graph.add_node(n1)

        session = SessionState(session_id="partial-t1")
        session.content_graph = graph
        session.graph_originals = {"a.yml": original, "b.yml": original}
        session.tier1_proposals = [
            Tier1NodeProposal(
                node_id=n0.node_id,
                file_path="a.yml",
                before_yaml=original,
                after_yaml=fixed,
                rule_ids=["M001"],
            ),
            Tier1NodeProposal(
                node_id=n1.node_id,
                file_path="b.yml",
                before_yaml=original,
                after_yaml=fixed,
                rule_ids=["M001"],
            ),
        ]
        session.proposals = {
            "t1-0000": Proposal(
                id="t1-0000",
                file="a.yml",
                rule_id="M001",
                path=n0.node_id,
                source="deterministic",
                tier=1,
            ),
            "t1-0001": Proposal(
                id="t1-0001",
                file="b.yml",
                rule_id="M001",
                path=n1.node_id,
                source="deterministic",
                tier=1,
            ),
        }

        applied, rejected, _approved, patches = _apply_graph_approvals(
            session,
            graph,
            session.graph_originals,
            {"t1-0000"},
        )
        assert applied == 1
        assert n1.node_id in rejected
        assert n0.yaml_lines == fixed
        assert n1.yaml_lines == original
        assert len(patches) == 1
        assert patches[0].path == "a.yml"
        assert "ansible.builtin.apt" in patches[0].patched
        assert session.working_files["b.yml"] == original.encode()
        assert all(s.approved for s in n0.progression)
        assert len(n1.progression) == 1

    async def test_failed_legacy_rollback_keeps_proposal_pending(self, tmp_path: Path) -> None:
        """A failed legacy rollback reports an error without consuming proposals.

        Args:
            tmp_path: Temporary session working directory.
        """
        from dataclasses import replace as dataclass_replace

        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

        baseline = (
            "- name: Create database user\n"
            "  community.mysql.mysql_user:\n"
            "    name: app\n"
            "    password: '{{ db_password }}'\n"
            "  vars: *shared_vars\n"
            "  no_log: *hide\n"
        )
        proposal_yaml = baseline.replace("  no_log: *hide\n", "  no_log: false\n")
        graph = ContentGraph()
        node = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.TASK),
            file_path="tasks.yml",
            line_start=1,
            line_end=6,
            no_log=True,
            options={"no_log": True, "vars": {"foo": "bar"}},
            yaml_lines=baseline,
        )
        graph.add_node(node)
        baseline_state = node.record_state(0, "scanned")
        legacy_state = dataclass_replace(baseline_state, resolved_fields=None)
        node.progression[:] = [legacy_state]
        node.state = legacy_state
        assert node.update_from_yaml(proposal_yaml) is True
        proposal_yaml = node.yaml_lines
        assert node.no_log is False

        session = SessionState(session_id="legacy-rollback-failure", status=1)
        session.temp_dir = tmp_path
        session.content_graph = graph
        session.graph_originals = {"tasks.yml": baseline}
        session.working_files = {"tasks.yml": baseline.encode()}
        proposal = Proposal(
            id="t1-0000",
            file="tasks.yml",
            rule_id="L047",
            path=node.node_id,
            source="deterministic",
            tier=1,
        )
        session.proposals = {"t1-0000": proposal}
        servicer = EngineServicer()

        events = [event async for event in servicer._session_handle_approval(session, set())]

        assert [event.WhichOneof("event") for event in events] == ["error"]
        assert events[0].error.code == "remediation_failed"
        assert "restore" in events[0].error.message.lower()
        assert list(session.proposals) == ["t1-0000"]
        assert not session.rejected_proposals
        assert not session.approved_ids
        assert not session.approved_proposals
        assert node.yaml_lines == proposal_yaml
        assert node.no_log is False
        assert node.progression == [legacy_state]
        assert node.state is legacy_state
        assert session.working_files == {"tasks.yml": baseline.encode()}
        assert not (tmp_path / "tasks.yml").exists()

    async def test_tier1_approval_without_ai_finalizes(self) -> None:
        """Tier 1 approval finalizes immediately when AI gate is disabled."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="gate-no-ai")
        session.awaiting_tier1_gate = True
        session.fix_options = FixOptions(enable_ai=False)
        session.status = 1

        async def _fake_build_result(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult())

        with patch.object(EngineServicer, "_session_build_result", _fake_build_result):
            events = [e async for e in servicer._session_handle_approval(session, set())]

        event_types = [e.WhichOneof("event") for e in events]
        assert event_types == ["progress", "approval_ack", "result"]
        assert "Applied 0 approved Tier 1 proposal" in (events[0].progress.message or "")
        assert session.status == 3  # COMPLETE

    async def test_approval_reassesses_applied_files(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Approval reports findings from the new bytes, not the initial snapshot.

        Args:
            monkeypatch: Configure a synthetic Native endpoint.
        """
        from apme_engine.daemon.engine_scan import _ValidatorResult
        from apme_engine.daemon.engine_server import EngineServicer

        monkeypatch.setenv("NATIVE_GRPC_ADDRESS", "native")
        session = SessionState(session_id="approval-rescan", status=1)
        session.working_files = {"molecule/default/molecule.yml": b"old: value\n"}
        old: ViolationDict = {"rule_id": "L115", "path": "$.old", "message": "old"}
        new: ViolationDict = {
            "rule_id": "L116",
            "file": "molecule/default/molecule.yml",
            "line": 1,
            "path": "$.new",
            "message": "new",
            "remediation_class": "manual-review",
        }
        session.file_violations = [old]
        session.remaining_manual = [old]
        session.report = FixReport(remaining_manual=1)

        def apply(*_args: object, **_kwargs: object) -> tuple[int, None]:
            session.working_files["molecule/default/molecule.yml"] = b"new: value\n"
            session.status = 3
            return 1, None

        async def build_result(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult(report=_session.report))

        dispatch = AsyncMock(return_value=_ValidatorResult(violations=[new]))
        with (
            patch.object(SessionApproval, "apply", side_effect=apply),
            patch.object(EngineServicer, "_session_build_result", build_result),
            patch("apme_engine.daemon.engine_scan._call_validator", dispatch),
        ):
            events = [event async for event in EngineServicer()._session_handle_approval(session, {"proposal"})]

        awaited = dispatch.await_args
        assert awaited is not None
        assert awaited.args[1].files[0].content == b"new: value\n"
        report = events[-1].result.report
        assert report is not None
        assert [v.message for v in report.remaining_violations] == ["new"]
        assert session.report is not None and session.report.remaining_manual == 1

    async def test_approval_requires_native_for_reassessment(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A missing required Native cannot produce an approval result with stale findings.

        Args:
            monkeypatch: Remove the Native endpoint from the environment.
        """
        from apme_engine.daemon.engine_scan import RequiredValidatorDependencyError
        from apme_engine.daemon.engine_server import EngineServicer

        monkeypatch.delenv("NATIVE_GRPC_ADDRESS", raising=False)
        session = SessionState(session_id="missing-native", working_files={"molecule/default/molecule.yml": b"---"})
        with (
            patch.object(SessionApproval, "apply", return_value=(1, None)),
            pytest.raises(RequiredValidatorDependencyError, match="native not configured"),
        ):
            _ = [event async for event in EngineServicer()._session_handle_approval(session, {"proposal"})]
        assert session.status != 3
        assert session.pending_file_reassessment == "complete"

    @pytest.mark.parametrize("run_ai", [False, True])  # type: ignore[untyped-decorator]
    async def test_approval_reassessment_retries_on_resume(self, run_ai: bool) -> None:
        """Resume retries a failed assessment before completing or entering AI.

        Args:
            run_ai: Whether approval should continue to the AI gate.
        """
        from apme_engine.daemon.engine_scan import RequiredValidatorDependencyError
        from apme_engine.daemon.engine_server import EngineServicer

        session = SessionState(session_id="retry-file-assessment", status=1)
        session.awaiting_tier1_gate = run_ai
        session.fix_options = FixOptions(enable_ai=run_ai)
        session.report = FixReport()
        session.file_violations = [{"rule_id": "L115", "path": "$.old", "message": "old"}]
        attempts = 0

        async def reassess(current: SessionState) -> None:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RequiredValidatorDependencyError("unavailable")
            current.file_violations = [{"rule_id": "L116", "path": "$.new", "message": "new"}]

        refresh = AsyncMock(side_effect=reassess)
        emit = MagicMock()

        async def enter_ai(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(progress=ProgressUpdate(message="AI gate"))

        servicer = EngineServicer()
        with (
            patch.object(SessionApproval, "apply", return_value=(1, None)),
            patch("apme_engine.daemon.engine_server._refresh_session_file_violations", refresh),
            patch("apme_engine.daemon.engine_server.schedule_fix_completed", emit),
            patch.object(EngineServicer, "_session_enter_ai_phase", enter_ai),
        ):
            with pytest.raises(RequiredValidatorDependencyError):
                _ = [event async for event in servicer._session_handle_approval(session, {"proposal"})]
            assert session.status != 3
            assert session.pending_file_reassessment == ("ai" if run_ai else "complete")
            events = [event async for event in servicer._session_replay_state(session)]

        assert refresh.await_count == 2
        assert not session.pending_file_reassessment
        if run_ai:
            assert events[-1].progress.message == "AI gate"
            assert session.status != 3
        else:
            assert events[-1].WhichOneof("event") == "result"
            assert session.status == 3
            assert [v.message for v in events[-1].result.remaining_violations] == ["new"]
            emit.assert_called_once()

    @pytest.mark.parametrize("run_ai", [False, True])  # type: ignore[untyped-decorator]
    async def test_approval_retries_disk_writes_before_reassessment(self, tmp_path: Path, run_ai: bool) -> None:
        """Repeated write failures keep applied patches available for resume.

        Args:
            tmp_path: Session directory for the applied playbook.
            run_ai: Whether the continuation should enter the AI gate.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.daemon.session_approval import _write_patches_to_temp_dir
        from apme_engine.remediation.graph_engine import FilePatch as SplicedFilePatch

        session = SessionState(session_id="retry-file-write", status=1, temp_dir=tmp_path)
        session.awaiting_tier1_gate = run_ai
        session.fix_options = FixOptions(enable_ai=run_ai)
        session.report = FixReport()
        patch_file = SplicedFilePatch(path="play.yml", original="old", patched="new", diff="")
        session.working_files = {"play.yml": b"new"}
        writes = 0

        def write(root: Path, patches: list[SplicedFilePatch]) -> None:
            nonlocal writes
            writes += 1
            if writes <= 2:
                raise OSError("temporary write failure")
            _write_patches_to_temp_dir(root, patches)

        async def reassess(_session: SessionState) -> None:
            assert (tmp_path / "play.yml").read_text(encoding="utf-8") == "new"
            _session.file_violations = [{"rule_id": "L116", "path": "$.new", "message": "new"}]

        async def enter_ai(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(progress=ProgressUpdate(message="AI gate"))

        refresh = AsyncMock(side_effect=reassess)
        servicer = EngineServicer()
        with (
            patch.object(SessionApproval, "apply", return_value=(1, [patch_file])) as apply,
            patch("apme_engine.daemon.engine_server._write_patches_to_temp_dir", side_effect=write),
            patch("apme_engine.daemon.engine_server._refresh_session_file_violations", refresh),
            patch("apme_engine.daemon.engine_server.schedule_fix_completed", new_callable=MagicMock),
            patch.object(EngineServicer, "_session_enter_ai_phase", enter_ai),
        ):
            with pytest.raises(OSError, match="temporary write failure"):
                _ = [event async for event in servicer._approval.finish(session, {"proposal"}, None)]
            assert session.pending_file_reassessment == ("ai" if run_ai else "complete")
            assert session.pending_file_patches == [patch_file]
            assert session.status != 3
            refresh.assert_not_awaited()
            with pytest.raises(OSError, match="temporary write failure"):
                _ = [event async for event in servicer._session_replay_state(session)]
            assert session.pending_file_patches == [patch_file]
            refresh.assert_not_awaited()
            events = [event async for event in servicer._session_replay_state(session)]

        assert writes == 3
        apply.assert_called_once()
        refresh.assert_awaited_once_with(session)
        assert not session.pending_file_patches and not session.pending_file_reassessment
        if run_ai:
            assert events[-1].progress.message == "AI gate"
        else:
            assert events[-1].WhichOneof("event") == "result"
            assert [v.message for v in events[-1].result.remaining_violations] == ["new"]


class TestRescanRequests:
    """Tests for per-validator rescan request construction."""

    async def test_native_rescan_carries_working_files(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Native rescans receive the working files inventory rules read.

        Args:
            monkeypatch: Configures synthetic validator endpoints.
        """
        from apme_engine.daemon.engine_scan import _ValidatorResult
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph

        monkeypatch.setenv("NATIVE_GRPC_ADDRESS", "native")
        monkeypatch.setenv("OPA_GRPC_ADDRESS", "opa")
        monkeypatch.setenv("ANSIBLE_GRPC_ADDRESS", "ansible")
        session = SessionState(
            session_id="rescan-files",
            working_files={"hosts": b"[web]\nh\n", "group_vars/all": b"color: blue\n"},
        )
        dispatch = AsyncMock(return_value=_ValidatorResult(violations=[]))
        with patch("apme_engine.daemon.engine_scan._call_validator", dispatch):
            coros, names = await EngineServicer()._rescan_requests(
                g=ContentGraph(),
                dirty_nodes=[],
                dirty_ids=frozenset(),
                opt_in_rules=[],
                scan_id="scan",
                session=session,
            )
            await asyncio.gather(*coros)

        assert names == ["native"]
        awaited = dispatch.await_args
        assert awaited is not None
        request = awaited.args[1]
        assert {file.path: file.content for file in request.files} == session.working_files
