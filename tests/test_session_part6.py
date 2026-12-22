"""Tests for session management and FixSession bidirectional stream (ADR-028)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from apme.v1.engine_pb2 import (
    FilePatch,
    FixReport,
    Proposal,
    SessionEvent,
    SessionResult,
)
from apme_engine.daemon.session import (
    SessionState,
)


class TestSessionApprovalGatesPart5:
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
        }
        if request.node.name.split("[", 1)[0] in isolated:
            from apme_engine.daemon import engine_server

            monkeypatch.setattr(engine_server, "_refresh_session_file_violations", AsyncMock())

    async def test_declined_only_gate2_approval_completes(self) -> None:
        """Empty approve on declined-only Gate 2 marks the session complete."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="declined-approve")
        session.status = 1
        session.awaiting_tier1_gate = False
        session.review_declined_proposals = {
            "ai-declined-0000": Proposal(
                id="ai-declined-0000",
                file="play.yml",
                rule_id="L005",
                tier=2,
                status="declined",
                source="ai",
            )
        }

        async def _fake_build_result(_self: EngineServicer, _session: SessionState) -> AsyncIterator[SessionEvent]:
            yield SessionEvent(result=SessionResult())

        with patch.object(EngineServicer, "_session_build_result", _fake_build_result):
            events = [e async for e in servicer._session_handle_approval(session, set())]

        assert [e.WhichOneof("event") for e in events] == ["approval_ack", "result"]
        assert session.status == 3  # COMPLETE
        assert session.review_declined_proposals == {}
        assert events[0].approval_ack.applied_count == 0

    async def test_decline_all_restores_pre_gate2_working_files(self, tmp_path: Path) -> None:
        """Declining every Gate 2 proposal restores the pre-AI working tree.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.daemon.engine_server import EngineServicer
        from apme_engine.graph.content_graph import ContentGraph

        baseline = b"- hosts: all\n  tasks:\n    - debug: msg=keep\n"
        leaked = b"- hosts: all\n  become: true\n  tasks: []\n"
        binary = b"caf\xe9\n"
        template = "roles/web/templates/message.j2"
        session = SessionState(session_id="decline-restore", status=1)
        session.content_graph = ContentGraph()
        session.graph_originals = {"play.yml": baseline.decode()}
        session.original_files = {"play.yml": baseline, template: binary}
        session.pre_gate2_files = dict(session.original_files)
        session.working_files = {"play.yml": leaked, template: binary}
        session.temp_dir = tmp_path
        (tmp_path / "play.yml").write_bytes(leaked)
        (tmp_path / template).parent.mkdir(parents=True)
        (tmp_path / template).write_bytes(binary)
        session.proposals = {
            "ai-0000": Proposal(
                id="ai-0000",
                file="play.yml",
                path="play.yml/plays[0]",
                rule_id="L050",
                tier=2,
                source="ai",
            )
        }
        events = [event async for event in EngineServicer()._session_handle_approval(session, set())]
        assert [event.WhichOneof("event") for event in events] == ["approval_ack", "result"]
        assert events[0].approval_ack.applied_count == 0
        assert not events[1].result.patches
        assert session.status == 3
        assert session.working_files == session.pre_gate2_files
        assert not session.proposals
        for path, content in session.pre_gate2_files.items():
            assert (tmp_path / path).read_bytes() == content

    def test_build_fix_event_includes_rejected_telemetry_store(self) -> None:
        """FixCompletedEvent includes rejected outcomes from telemetry snapshots."""
        from apme_engine.daemon.engine_server import EngineServicer

        session = SessionState(session_id="fix-event")
        session.rejected_proposals = {
            "t1-0000": {
                "proposal_id": "t1-0000",
                "rule_id": "L001",
                "file": "play.yml",
                "tier": 1,
                "confidence": 0.0,
            }
        }

        event = EngineServicer._build_fix_event(session, [])
        assert len(event.proposals) == 1
        assert event.proposals[0].proposal_id == "t1-0000"
        assert event.proposals[0].status == "rejected"


class TestGalaxyProxyConfigActivation:
    """Tests for temporary Galaxy proxy config activation in daemon mode."""

    async def test_sets_and_restores_ansible_config(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """Session-scoped Galaxy config is exposed only for the wrapped operation.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest monkeypatch fixture for safe env manipulation.
        """
        from apme_engine.daemon.engine_server import EngineServicer

        cfg = tmp_path / "ansible.cfg"
        cfg.write_text("[galaxy]\nserver_list = certified\n")
        servicer = EngineServicer()
        monkeypatch.setenv("ANSIBLE_CONFIG", "/tmp/original.cfg")

        async with servicer._activate_galaxy_proxy_config(cfg):
            assert os.environ["ANSIBLE_CONFIG"] == str(cfg)

        assert os.environ["ANSIBLE_CONFIG"] == "/tmp/original.cfg"

    async def test_clears_ansible_config_when_unset_beforehand(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Temporary activation removes ``ANSIBLE_CONFIG`` afterward if it was unset.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest monkeypatch fixture for safe env manipulation.
        """
        from apme_engine.daemon.engine_server import EngineServicer

        cfg = tmp_path / "ansible.cfg"
        cfg.write_text("[galaxy]\nserver_list = certified\n")
        servicer = EngineServicer()
        monkeypatch.delenv("ANSIBLE_CONFIG", raising=False)

        async with servicer._activate_galaxy_proxy_config(cfg):
            assert os.environ["ANSIBLE_CONFIG"] == str(cfg)

        assert "ANSIBLE_CONFIG" not in os.environ


class TestSessionReplayState:
    """Unit tests for _session_replay_state (session resume)."""

    async def test_replays_tier1_summary(self) -> None:
        """Replay emits tier1_complete when tier1 patches exist."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="test")
        session.tier1_patches = [
            FilePatch(path="x.yml", original=b"o", patched=b"p"),
        ]
        session.report = FixReport(passes=1, fixed=1)
        session.status = 3

        events = [e async for e in servicer._session_replay_state(session)]
        types = [e.WhichOneof("event") for e in events]
        assert "tier1_complete" in types

    async def test_replays_pending_proposals(self) -> None:
        """Replay emits tier1_complete and proposals when awaiting approval."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="test")
        session.tier1_patches = [FilePatch(path="x.yml")]
        session.report = FixReport()
        session.proposals = {"p1": Proposal(id="p1", file="x.yml", rule_id="L001")}
        session.current_tier = 2
        session.status = 1

        events = [e async for e in servicer._session_replay_state(session)]
        types = [e.WhichOneof("event") for e in events]
        assert "tier1_complete" in types
        assert "proposals" in types

    async def test_replays_declined_only_gate2_proposals(self) -> None:
        """Declined-only Gate 2 review rows replay after reconnect."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="declined-replay")
        session.report = FixReport()
        session.review_declined_proposals = {
            "ai-declined-0000": Proposal(
                id="ai-declined-0000",
                file="play.yml",
                rule_id="M001",
                tier=2,
                status="declined",
                source="ai",
            ),
        }
        session.current_tier = 2
        session.status = 1

        events = [e async for e in servicer._session_replay_state(session)]
        proposal_events = [e for e in events if e.WhichOneof("event") == "proposals"]
        assert len(proposal_events) == 1
        assert len(proposal_events[0].proposals.proposals) == 1
        assert proposal_events[0].proposals.proposals[0].id == "ai-declined-0000"

    async def test_replays_result_when_complete(self) -> None:
        """Replay emits final result when session status is complete."""
        from apme_engine.daemon.engine_server import EngineServicer

        servicer = EngineServicer()
        session = SessionState(session_id="test")
        session.original_files = {"a.yml": b"orig"}
        session.working_files = {"a.yml": b"patched"}
        session.report = FixReport(passes=1, fixed=1)
        session.status = 3

        events = [e async for e in servicer._session_replay_state(session)]
        types = [e.WhichOneof("event") for e in events]
        assert "result" in types
