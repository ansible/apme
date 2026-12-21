"""Unit tests for daemon runtime modules with prior coverage gaps."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme.v1 import common_pb2, validate_pb2
from apme_engine.daemon.session import SessionState, SessionStore


def _make_fake_servers() -> tuple[MagicMock, list[MagicMock]]:
    """Build a fake engine server plus validator servers.

    Returns:
        Tuple of engine server mock and list of validator server mocks.
    """
    engine_server = MagicMock()
    engine_server.wait_for_termination = AsyncMock(return_value=None)
    others = [MagicMock() for _ in range(6)]
    return engine_server, others


def test_ansible_build_lookup_sorts_ranges() -> None:
    """Valid nodes group by file and sort by start line."""
    import json as _json

    from apme_engine.validators.ansible import build_node_lookup

    data = {
        "nodes": [
            {"id": "n2", "data": {"file_path": "a.yml", "line_start": 10, "line_end": 12}},
            {"id": "n1", "data": {"file_path": "a.yml", "line_start": 1, "line_end": 5}},
        ]
    }
    lookup = build_node_lookup(_json.dumps(data).encode())
    assert [nid for _, _, nid in lookup["a.yml"]] == ["n1", "n2"]


def test_ansible_resolve_narrowest_and_miss() -> None:
    """Narrowest containing range wins; gaps and files miss."""
    from apme_engine.validators.ansible import resolve_file_line_to_node

    assert resolve_file_line_to_node({}, "a.yml", 3) == ""
    assert resolve_file_line_to_node({"b.yml": [(1, 5, "n1")]}, "a.yml", 3) == ""
    lookup = {"a.yml": [(1, 10, "wide"), (3, 4, "narrow"), (20, 30, "later")]}
    assert resolve_file_line_to_node(lookup, "a.yml", 3) == "narrow"
    assert resolve_file_line_to_node(lookup, "a.yml", 15) == ""
    assert resolve_file_line_to_node(lookup, "a.yml", 25) == "later"


def test_ansible_run_delegates_to_timing(tmp_path: Path) -> None:
    """run() returns violations from run_with_timing.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.base import ScanContext

    validator = AnsibleValidator(venv_root=tmp_path)
    with patch.object(AnsibleValidator, "run_with_timing") as mock_timed:
        mock_timed.return_value = MagicMock(violations=[{"rule_id": "L057"}])
        out = validator.run(ScanContext(hierarchy_payload={}, root_dir=""))
    assert out == [{"rule_id": "L057"}]


def test_ansible_run_forwards_syntax_controls(tmp_path: Path) -> None:
    """Library callers keep supplied snapshot context for L057 dispatch.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.base import ScanContext

    validator = AnsibleValidator(venv_root=tmp_path)
    snapshot = {"molecule/default/converge.yml": b"- hosts: all\n  tasks: []\n"}
    with patch.object(AnsibleValidator, "run_with_timing") as mock_timed:
        mock_timed.return_value = MagicMock(violations=[])
        validator.run(
            ScanContext(hierarchy_payload={}, root_dir=str(tmp_path)),
            content_graph_data=b"graph",
            check_syntax=False,
            file_snapshot=snapshot,
        )
    assert mock_timed.call_args.kwargs == {
        "content_graph_data": b"graph",
        "check_syntax": False,
        "file_snapshot": snapshot,
    }


def test_ansible_run_timing_no_tasks_early_return(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Missing root dir and no task nodes returns empty result.

    Args:
        tmp_path: Pytest temporary directory.
        capsys: Pytest stderr capture fixture.
    """
    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.base import ScanContext

    validator = AnsibleValidator(venv_root=tmp_path)
    result = validator.run_with_timing(ScanContext(hierarchy_payload={}, root_dir=str(tmp_path / "nope")))
    assert result.violations == []
    assert result.rule_timings == []
    # Early return carries the same metadata schema as full scans.
    assert set(result.metadata) == {
        f"{prefix}cache_{store}_{kind}"
        for prefix in ("", "scan_")
        for store in ("introspect", "docspec", "mockspec")
        for kind in ("hits", "misses")
    }
    assert all(isinstance(v, int) and v >= 0 for v in result.metadata.values())
    captured = capsys.readouterr()
    assert "cache introspect=" in captured.err
    assert "(scan)" in captured.err
    assert "(total)" in captured.err


def test_ansible_run_timing_l057_with_lookup(tmp_path: Path) -> None:
    """L057 violations resolve file/line to graph node ids.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import json as _json

    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.base import ScanContext

    root = tmp_path / "proj"
    root.mkdir()
    (root / "play.yml").write_text("- hosts: all\n")
    graph = {"nodes": [{"id": "node-1", "data": {"file_path": "play.yml", "line_start": 1, "line_end": 3}}]}
    l057_viol = [{"rule_id": "L057", "file": "play.yml", "line": 2, "message": "bad"}]
    with (
        patch("apme_engine.validators.ansible.L057_syntax.run", return_value=l057_viol),
        patch("apme_engine.validators.ansible.M001_M004_introspect.run", return_value=[]),
        patch("apme_engine.validators.ansible.L058_argspec_doc.run", return_value=[]),
        patch("apme_engine.validators.ansible.L059_argspec_mock.run", return_value=[]),
    ):
        result = AnsibleValidator(venv_root=tmp_path).run_with_timing(
            ScanContext(hierarchy_payload={}, root_dir=str(root)),
            content_graph_data=_json.dumps(graph).encode(),
        )
    assert result.violations[0]["path"] == "node-1"
    assert any(t.rule_id == "L057" for t in result.rule_timings)


def test_ansible_run_timing_full_rules(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Task nodes trigger M001-M004/M048, L058, and L059 with cache stats.

    Args:
        tmp_path: Pytest temporary directory.
        capsys: Pytest stderr capture fixture.
    """
    from apme_engine.engine.models import YAMLDict
    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.ansible.cache import plugin_cache
    from apme_engine.validators.base import ScanContext

    root = tmp_path / "proj"
    root.mkdir()
    payload: YAMLDict = {"hierarchy": [{"nodes": [{"type": "taskcall", "module": "debug"}]}]}
    real_stats_since = plugin_cache.stats_since
    seen_snapshots: list[object] = []

    def _recording_stats_since(snapshot: object) -> dict[str, int]:
        seen_snapshots.append(snapshot)
        return real_stats_since(snapshot)  # type: ignore[arg-type]

    with (
        patch("apme_engine.validators.ansible.L057_syntax.run", return_value=[]),
        patch(
            "apme_engine.validators.ansible.M001_M004_introspect.run",
            return_value=[{"rule_id": "M001", "message": "m"}],
        ),
        patch("apme_engine.validators.ansible.L058_argspec_doc.run", return_value=[{"rule_id": "L058"}]),
        patch("apme_engine.validators.ansible.L059_argspec_mock.run", return_value=[{"rule_id": "L059"}]),
        patch(
            "apme_engine.validators.ansible.plugin_cache.stats_since",
            side_effect=_recording_stats_since,
            autospec=True,
        ),
    ):
        result = AnsibleValidator(venv_root=tmp_path).run_with_timing(
            ScanContext(hierarchy_payload=payload, root_dir=str(root))
        )
    assert len(result.violations) == 3
    assert {t.rule_id for t in result.rule_timings} >= {"M001-M004/M048", "L058", "L059"}
    expected_keys = {
        f"{prefix}cache_{store}_{kind}"
        for prefix in ("", "scan_")
        for store in ("introspect", "docspec", "mockspec")
        for kind in ("hits", "misses")
    }
    assert expected_keys <= set(result.metadata)
    assert all(isinstance(v, int) and v >= 0 for v in result.metadata.values())
    assert len(seen_snapshots) == 1
    assert isinstance(seen_snapshots[0], dict)
    captured = capsys.readouterr()
    assert "(scan)" in captured.err
    assert "(total)" in captured.err


def test_ansible_server_run_no_venv(tmp_path: Path) -> None:
    """Empty venv_path yields an R901 violation.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon import ansible_validator_server as mod

    target = tmp_path / "t"
    target.mkdir()
    with patch.object(mod, "write_chunked_fs", return_value=target):
        result = mod._run_ansible_validate([], "2.20", {}, "req-1", "")
    assert result.run_result.violations[0]["rule_id"] == "R901"


def test_ansible_server_run_success(tmp_path: Path) -> None:
    """Validator result passes through with the requested version.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon import ansible_validator_server as mod
    from apme_engine.validators.ansible import AnsibleRunResult

    target = tmp_path / "t"
    target.mkdir()
    fake_result = AnsibleRunResult(violations=[{"rule_id": "L057"}], rule_timings=[], metadata={})
    with (
        patch.object(mod, "write_chunked_fs", return_value=target),
        patch.object(mod, "AnsibleValidator") as cls,
    ):
        cls.return_value.run_with_timing.return_value = fake_result
        result = mod._run_ansible_validate([], "2.20", {}, "req-1", "/venv", content_graph_data=b"{}")
    assert result.ansible_core_version == "2.20"
    assert result.run_result.violations == [{"rule_id": "L057"}]


def test_ansible_server_run_exception_yields_public_error(tmp_path: Path) -> None:
    """Blocking errors degrade to the public validator message.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon import ansible_validator_server as mod
    from apme_engine.daemon.validator_errors import PUBLIC_VALIDATOR_ERROR

    with patch.object(mod, "write_chunked_fs", side_effect=RuntimeError("disk gone")):
        result = mod._run_ansible_validate([], "2.20", {}, "req-1", "/venv")
    assert result.run_result.violations[0]["message"] == PUBLIC_VALIDATOR_ERROR


def test_ansible_server_validate_empty_returns_empty() -> None:
    """No files and no payload short-circuits to empty."""

    async def _run() -> None:
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer

        req = validate_pb2.ValidateRequest(request_id="empty-1")
        resp = await AnsibleValidatorServicer().Validate(req, MagicMock())
        assert resp.violations == []  # type: ignore[attr-defined]
        assert resp.request_id == "empty-1"  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_ansible_server_validate_bad_hierarchy_payload() -> None:
    """Unparseable hierarchy payload still validates files."""

    async def _run() -> None:
        from apme_engine.daemon import ansible_validator_server as mod
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer
        from apme_engine.validators.ansible import AnsibleRunResult

        req = validate_pb2.ValidateRequest(
            request_id="bad-h",
            files=[common_pb2.File(path="a.yml", content=b"x\n")],
            hierarchy_payload=b"not-json",
            ansible_core_version="2.20",
        )
        fake = mod._AnsibleResult(
            run_result=AnsibleRunResult(violations=[], rule_timings=[], metadata={}), ansible_core_version="2.20"
        )
        with patch.object(mod, "_run_ansible_validate", return_value=fake):
            resp = await AnsibleValidatorServicer().Validate(req, MagicMock())
        assert resp.request_id == "bad-h"  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_ansible_server_validate_metadata_and_source() -> None:
    """Metadata entries stringify and violations gain ansible source."""

    async def _run() -> None:
        from apme_engine.daemon import ansible_validator_server as mod
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer
        from apme_engine.validators.ansible import AnsibleRuleTiming, AnsibleRunResult

        req = validate_pb2.ValidateRequest(
            request_id="meta-1",
            files=[common_pb2.File(path="a.yml", content=b"x\n")],
            hierarchy_payload=b"{}",
        )
        fake = mod._AnsibleResult(
            run_result=AnsibleRunResult(
                violations=[
                    {"rule_id": "L057", "severity": "error", "message": "m", "file": "a.yml", "line": 1, "path": ""}
                ],
                rule_timings=[AnsibleRuleTiming(rule_id="L057", elapsed_ms=1.0, violations=1)],
                metadata={"cache_introspect_hits": 2},
            ),
            ansible_core_version="2.20",
        )
        with patch.object(mod, "_run_ansible_validate", return_value=fake):
            resp = await AnsibleValidatorServicer().Validate(req, MagicMock())
        assert resp.diagnostics.metadata["cache_introspect_hits"] == "2"  # type: ignore[attr-defined]
        assert resp.diagnostics.metadata["ansible_core_version"] == "2.20"  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_ansible_server_validate_exception_returns_infra() -> None:
    """Unhandled executor errors return the infra violation."""

    async def _run() -> None:
        from apme_engine.daemon import ansible_validator_server as mod
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer
        from apme_engine.daemon.validator_errors import RULE_VALIDATOR_FAILURE

        req = validate_pb2.ValidateRequest(
            request_id="exc-1",
            files=[common_pb2.File(path="a.yml", content=b"x\n")],
            hierarchy_payload=b"{}",
        )
        with patch.object(mod, "_run_ansible_validate", side_effect=RuntimeError("boom")):
            resp = await AnsibleValidatorServicer().Validate(req, MagicMock())
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_ansible_server_health_and_serve() -> None:
    """Health is ok and serve delegates to the shared starter."""

    async def _run() -> None:
        from apme_engine.daemon import ansible_validator_server as mod
        from apme_engine.daemon.ansible_validator_server import AnsibleValidatorServicer

        resp = await AnsibleValidatorServicer().Health(common_pb2.HealthRequest(), MagicMock())
        assert resp.status == "ok"
        sentinel = MagicMock()
        with patch(
            "apme_engine.daemon.validator_grpc.start_validator_server", new=AsyncMock(return_value=sentinel)
        ) as starter:
            out = await mod.serve("127.0.0.1:50053")
        assert out is sentinel
        assert starter.await_count == 1

    asyncio.run(_run())


def test_session_start_operation_alias() -> None:
    """Deprecated start_operation delegates to begin_operation_phase."""
    state = SessionState(session_id="alias-1")
    state.start_operation(120)
    assert state.operation_budget_s == 120
    assert state.operation_started_at > 0
    assert state.operation_generation == 1


def test_session_record_progress_linked_and_unlinked() -> None:
    """Task-linked progress resets the stall clock; heartbeats do not."""
    state = SessionState(session_id="prog-1")
    state.begin_operation_phase(600)
    first = state.last_progress_at
    state.last_progress_at = first - 10.0
    state.record_progress(task_linked=True)
    assert state.last_progress_at > first - 10.0
    pinned = state.last_progress_at
    state.record_progress(task_linked=False)
    assert state.last_progress_at == pinned


def test_session_budget_remaining_unset_is_zero() -> None:
    """Zero budget or zero start returns zero remaining."""
    state = SessionState(session_id="budget-0")
    assert state.operation_budget_remaining() == 0
    state.operation_budget_s = 100
    assert state.operation_budget_remaining() == 0


def test_session_cleanup_galaxy_and_temp(tmp_path: Path) -> None:
    """Galaxy config parent and temp dir are both removed.

    Args:
        tmp_path: Pytest temporary directory.
    """
    state = SessionState(session_id="clean-1")
    cfg_dir = tmp_path / "galaxy"
    cfg_dir.mkdir()
    cfg = cfg_dir / "ansible.cfg"
    cfg.write_text("[galaxy]\n")
    temp = tmp_path / "work"
    temp.mkdir()
    state.galaxy_cfg_path = cfg
    state.temp_dir = temp
    state.cleanup()
    assert not cfg_dir.exists()
    assert not temp.exists()
    assert state.galaxy_cfg_path is None
    assert state.temp_dir is None


def test_session_store_touch_missing_is_noop() -> None:
    """Touching an unknown session does not raise."""
    store = SessionStore()
    store.touch("missing")
    assert store.count == 0


def test_session_store_remove_unknown_is_false() -> None:
    """Removing an unknown session returns False."""
    assert SessionStore().remove("missing") is False


def test_session_store_reaper_lifecycle() -> None:
    """start/stop manage the background task without leaks."""

    async def _run() -> None:
        store = SessionStore()
        store.start_reaper()
        assert store._reaper_task is not None
        store.start_reaper()
        assert store._reaper_task is not None
        store.stop_reaper()
        assert store._reaper_task is None
        store.stop_reaper()
        assert store._reaper_task is None

    asyncio.run(_run())


def test_session_store_reap_loop_removes_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reap loop evicts expired sessions on its first sweep.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import session as session_mod

    async def _run() -> None:
        monkeypatch.setattr(session_mod, "_REAP_INTERVAL", 0.01)
        store = SessionStore()
        stale = store.create()
        stale.last_activity_at = datetime.now(UTC) - timedelta(seconds=session_mod._DEFAULT_TTL + 5)
        live = store.create()
        assert store.count == 2
        store.start_reaper()
        for _ in range(100):
            await asyncio.sleep(0.02)
            if store.count == 1:
                break
        assert store.get(live.session_id) is not None
        assert store.count == 1
        store.stop_reaper()
        await asyncio.sleep(0)

    asyncio.run(_run())


def test_collection_health_run_scan_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside-root and non-dir venvs short-circuit; valid venv scans.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import collection_health_server as mod

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(mod, "_SESSIONS_ROOT", sessions)

    from apme_engine.validators.collection_health.scanner import CollectionHealthScannerError

    with pytest.raises(CollectionHealthScannerError, match="outside sessions root"):
        mod._run_scan("/etc/passwd", False)
    with pytest.raises(CollectionHealthScannerError, match="not a directory"):
        mod._run_scan(str(sessions / "missing"), False)

    venv = sessions / "v1"
    venv.mkdir()
    with patch.object(mod, "scan_collections", return_value=[{"rule_id": "X"}]) as scan_mock:
        out = mod._run_scan(str(venv), True)
    assert out == [{"rule_id": "X"}]
    scan_mock.assert_called_once()


def test_collection_health_validate_no_venv() -> None:
    """Empty venv_path returns empty violations."""

    async def _run() -> None:
        from apme_engine.daemon.collection_health_server import CollectionHealthValidatorServicer

        req = validate_pb2.ValidateRequest(request_id="ch-empty")
        resp = await CollectionHealthValidatorServicer().Validate(req, MagicMock())
        assert resp.violations == []  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_collection_health_validate_success() -> None:
    """Scan findings convert to protos with diagnostics."""

    async def _run() -> None:
        from apme_engine.daemon import collection_health_server as mod
        from apme_engine.daemon.collection_health_server import CollectionHealthValidatorServicer

        req = validate_pb2.ValidateRequest(request_id="ch-1", venv_path="/sessions/v1")
        viol = {"rule_id": "L001", "severity": "low", "message": "m", "file": "c.yml", "line": 1, "path": ""}
        with patch.object(mod, "_run_scan", return_value=[viol]):
            resp = await CollectionHealthValidatorServicer().Validate(req, MagicMock())
        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.diagnostics.validator_name == "collection_health"  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_collection_health_validate_exception_returns_infra() -> None:
    """Unexpected scan errors return the infra violation."""

    async def _run() -> None:
        from apme_engine.daemon import collection_health_server as mod
        from apme_engine.daemon.collection_health_server import CollectionHealthValidatorServicer
        from apme_engine.daemon.validator_errors import RULE_VALIDATOR_FAILURE

        req = validate_pb2.ValidateRequest(request_id="ch-exc", venv_path="/sessions/v1")
        with patch.object(mod, "_run_scan", side_effect=RuntimeError("boom")):
            resp = await CollectionHealthValidatorServicer().Validate(req, MagicMock())
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_collection_health_health_and_serve() -> None:
    """Health is ok and serve delegates to the shared starter."""

    async def _run() -> None:
        from apme_engine.daemon import collection_health_server as mod
        from apme_engine.daemon.collection_health_server import CollectionHealthValidatorServicer

        resp = await CollectionHealthValidatorServicer().Health(common_pb2.HealthRequest(), MagicMock())
        assert resp.status == "ok"
        sentinel = MagicMock()
        with patch("apme_engine.daemon.validator_grpc.start_validator_server", new=AsyncMock(return_value=sentinel)):
            assert await mod.serve("127.0.0.1:50058") is sentinel

    asyncio.run(_run())


def test_dep_audit_run_audit_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Outside-root and non-dir venvs short-circuit; valid venv audits.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import dep_audit_server as mod

    sessions = tmp_path / "sessions"
    sessions.mkdir()
    monkeypatch.setattr(mod, "_SESSIONS_ROOT", sessions)

    from apme_engine.validators.dep_audit.auditor import DepAuditScannerError

    with pytest.raises(DepAuditScannerError, match="outside sessions root"):
        mod._run_audit("/etc/passwd")
    with pytest.raises(DepAuditScannerError, match="not a directory"):
        mod._run_audit(str(sessions / "missing"))

    venv = sessions / "v1"
    venv.mkdir()
    with patch.object(mod, "run_pip_audit", return_value=[{"rule_id": "R200"}]) as audit_mock:
        assert mod._run_audit(str(venv)) == [{"rule_id": "R200"}]
    audit_mock.assert_called_once()


def test_dep_audit_validate_no_venv() -> None:
    """Empty venv_path returns empty violations."""

    async def _run() -> None:
        from apme_engine.daemon.dep_audit_server import DepAuditValidatorServicer

        req = validate_pb2.ValidateRequest(request_id="dep-empty")
        resp = await DepAuditValidatorServicer().Validate(req, MagicMock())
        assert resp.violations == []  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_dep_audit_validate_success() -> None:
    """Audit findings convert to protos with diagnostics."""

    async def _run() -> None:
        from apme_engine.daemon import dep_audit_server as mod
        from apme_engine.daemon.dep_audit_server import DepAuditValidatorServicer

        req = validate_pb2.ValidateRequest(request_id="dep-1", venv_path="/sessions/v1")
        viol = {"rule_id": "R200", "severity": "high", "message": "cve", "file": "", "line": 1, "path": ""}
        with patch.object(mod, "_run_audit", return_value=[viol]):
            resp = await DepAuditValidatorServicer().Validate(req, MagicMock())
        assert len(resp.violations) == 1  # type: ignore[attr-defined]
        assert resp.diagnostics.validator_name == "dep_audit"  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_dep_audit_validate_exception_returns_infra() -> None:
    """Unexpected audit errors return the infra violation."""

    async def _run() -> None:
        from apme_engine.daemon import dep_audit_server as mod
        from apme_engine.daemon.dep_audit_server import DepAuditValidatorServicer
        from apme_engine.daemon.validator_errors import RULE_VALIDATOR_FAILURE

        req = validate_pb2.ValidateRequest(request_id="dep-exc", venv_path="/sessions/v1")
        with patch.object(mod, "_run_audit", side_effect=RuntimeError("boom")):
            resp = await DepAuditValidatorServicer().Validate(req, MagicMock())
        assert resp.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]

    asyncio.run(_run())


def test_dep_audit_health_available_and_missing() -> None:
    """Health reports pip-audit availability with version or error."""

    async def _run() -> None:
        from apme_engine.daemon import dep_audit_server as mod
        from apme_engine.daemon.dep_audit_server import DepAuditValidatorServicer

        with patch.object(mod, "pip_audit_available", return_value=(True, "25.0")):
            resp = await DepAuditValidatorServicer().Health(common_pb2.HealthRequest(), MagicMock())
        assert resp.status.startswith("ok")

        with patch.object(mod, "pip_audit_available", return_value=(False, "not found")):
            resp2 = await DepAuditValidatorServicer().Health(common_pb2.HealthRequest(), MagicMock())
        assert "not available" in resp2.status

        sentinel = MagicMock()
        with patch("apme_engine.daemon.validator_grpc.start_validator_server", new=AsyncMock(return_value=sentinel)):
            assert await mod.serve("127.0.0.1:50059") is sentinel

    asyncio.run(_run())


def test_launcher_save_load_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """DaemonState.save persists fields that load restores.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    state = launcher.DaemonState(
        pid=4242,
        engine="127.0.0.1:50051",
        version="9.9.9",
        started_at=datetime.now(UTC).isoformat(),
        services={"engine": "127.0.0.1:50051"},
    )
    state.save()
    loaded = launcher.DaemonState.load()
    assert loaded is not None
    assert loaded.pid == 4242
    assert loaded.services == {"engine": "127.0.0.1:50051"}
    launcher.DaemonState.remove()
    assert launcher.DaemonState.load() is None


def test_launcher_run_daemon_engine_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """Engine-only services skip every validator and proxy branch.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    import apme_engine.daemon.launcher as launcher

    engine_server = MagicMock()
    engine_server.wait_for_termination = AsyncMock(return_value=None)
    monkeypatch.setattr("apme_engine.log_bridge.install_handler", lambda: None)

    async def _fake_engine(_addr: str) -> MagicMock:
        return engine_server

    monkeypatch.setattr("apme_engine.daemon.engine_server.serve", _fake_engine)
    old_env = dict(os.environ)
    try:
        asyncio.run(launcher._run_daemon({"engine": "127.0.0.1:50051"}))
    finally:
        os.environ.clear()
        os.environ.update(old_env)


def test_launcher_start_includes_optional_ports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """include_optional adds gitleaks/collection/dep-audit ports.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    monkeypatch.setattr(launcher, "_HEALTH_POLL_INTERVAL", 0.001)
    seen: dict[str, dict[str, int]] = {}
    healthy = {
        "engine": {"ok": True},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }

    def _capture(_host: str, ports: dict[str, int]) -> None:
        seen["ports"] = dict(ports)

    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free", side_effect=_capture),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", return_value=healthy),
    ):
        state = launcher._start_daemon_unlocked(include_optional=True)
    assert state.pid == 4242
    assert "gitleaks" in seen["ports"]
    assert "dep_audit" in seen["ports"]


def test_launcher_stop_daemon_wrapper_no_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """stop_daemon wrapper returns False when no daemon is recorded.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    assert launcher.stop_daemon() is False


def test_launcher_start_poll_retries_then_succeeds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll loop sleeps between an unhealthy and a healthy probe.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", data_dir / "daemon.json")
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    bad = {
        "engine": {"ok": False},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    good = {
        "engine": {"ok": True},
        "native": {"ok": True},
        "opa": {"ok": True},
        "ansible": {"ok": True},
        "galaxy_proxy": {"ok": True},
    }
    with (
        patch.object(launcher, "_require_proc_identity"),
        patch.object(launcher, "_daemon_status_unlocked", return_value=None),
        patch.object(launcher, "_assert_ports_free"),
        patch("apme_engine.daemon.launcher.os.fork", return_value=4242),
        patch.object(launcher, "_write_daemon_marker"),
        patch.object(launcher.DaemonState, "save"),
        patch("apme_engine.daemon.health_check.run_health_checks", side_effect=[bad, good]),
        patch.object(launcher, "_pid_alive", return_value=True),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None) as sleep_mock,
    ):
        state = launcher._start_daemon_unlocked()
    assert state.pid == 4242
    sleep_mock.assert_called()


def test_chunked_build_bundle_read_error_skipped(tmp_path: Path) -> None:
    """Unreadable files are skipped without failing the bundle.

    Per-file read failures are skipped; the ignore policy itself still
    loads normally so the scan does not silently lose its exclusions.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon import chunked_fs
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    target = tmp_path / "play.yml"
    target.write_text("- hosts: all\n")
    real_read = chunked_fs._read_file_beneath

    def _deny_other_reads(root: Path, rel: Path, **kwargs: object) -> bytes:
        if rel == Path(".apmeignore"):
            return real_read(root, rel, **kwargs)  # type: ignore[arg-type]
        raise OSError("denied")

    with patch("apme_engine.daemon.chunked_fs._read_file_beneath", side_effect=_deny_other_reads):
        bundle = build_scan_bundle(target, scan_id="r1")
    assert bundle.files == []


def test_chunked_build_bundle_skips_non_files(tmp_path: Path) -> None:
    """Dangling symlinks in the walk are skipped.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    root = tmp_path / "proj"
    root.mkdir()
    (root / "play.yml").write_text("- hosts: all\n")
    os.symlink(root / "does-not-exist.yml", root / "dangling.yml")
    bundle = build_scan_bundle(root, scan_id="d1")
    assert sorted(f.path for f in bundle.files) == ["play.yml"]


def test_session_reanchor_lifetime_deadline() -> None:
    """Re-anchor preserves remaining lifetime from creation age."""
    import time as _time

    from apme_engine.daemon import session as session_mod

    state = SessionState(session_id="reanchor-1")
    state.created_at = datetime.now(UTC) - timedelta(seconds=100)
    before = _time.monotonic()
    state.reanchor_lifetime_deadline()
    remaining = session_mod._MAX_LIFETIME - 100
    assert before + remaining - 5 <= state.max_lifetime_deadline_mono <= before + remaining + 5


def test_health_stub_protocol_body_executes() -> None:
    """Calling the Protocol method itself covers its placeholder body."""
    from typing import cast

    from apme_engine.daemon.health_check import _HealthStub

    result = _HealthStub.Health(cast(_HealthStub, MagicMock()), object(), timeout=1.0)
    assert result is None


def test_launcher_stop_breaks_when_child_dies_in_grace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Child dying during the grace loop avoids SIGKILL.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import launcher

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    state_file = data_dir / "daemon.json"
    state_file.write_text(
        json.dumps(
            {"pid": 4242, "engine": "127.0.0.1:50051", "version": "v", "started_at": datetime.now(UTC).isoformat()}
        )
    )
    monkeypatch.setattr(launcher, "_DATA_DIR", data_dir)
    monkeypatch.setattr(launcher, "_STATE_FILE", state_file)
    monkeypatch.setattr(launcher, "_MARKER_FILE", data_dir / "daemon.marker")
    kills: list[int] = []
    with (
        patch.object(launcher, "_verify_daemon_ownership", return_value=True),
        patch.object(launcher, "_pid_alive", side_effect=[True, False]),
        patch("apme_engine.daemon.launcher.os.kill", side_effect=lambda pid, sig: kills.append(int(sig))),
        patch("apme_engine.daemon.launcher.time.sleep", return_value=None),
    ):
        assert launcher._stop_daemon_unlocked() is True
    assert kills == [int(signal.SIGTERM)]


def test_grpc_sink_probe_state_combos() -> None:
    """Probe covers already-available success and already-down failure."""

    async def _run() -> None:
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        sink._channel = MagicMock()
        sink._available = True
        with patch(
            "grpc_health.v1.health_pb2_grpc.HealthStub",
            return_value=MagicMock(Check=AsyncMock(return_value=MagicMock())),
        ):
            await sink._probe()
        assert sink._available is True

        sink._available = False
        with patch(
            "grpc_health.v1.health_pb2_grpc.HealthStub",
            return_value=MagicMock(Check=AsyncMock(side_effect=RuntimeError("down"))),
        ):
            await sink._probe()
        assert sink._available is False

    asyncio.run(_run())


def test_grpc_sink_emit_when_already_available() -> None:
    """Delivery on a healthy endpoint skips the recovery log branch."""

    async def _run() -> None:
        from apme.v1 import reporting_pb2
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        stub = MagicMock()
        stub.ReportFixCompleted = AsyncMock(return_value=MagicMock())
        stub.RegisterRules = AsyncMock(return_value=MagicMock())
        sink._stub = stub
        sink._available = True
        await sink.on_fix_completed(reporting_pb2.FixCompletedEvent(scan_id="s"))
        assert sink._available is True
        resp = await sink.register_rules(reporting_pb2.RegisterRulesRequest())
        assert resp is not None
        assert sink._available is True

    asyncio.run(_run())


def test_ansible_resolve_wider_later_keeps_first() -> None:
    """A later containing range with a wider span does not replace best."""
    from apme_engine.validators.ansible import resolve_file_line_to_node

    lookup = {"a.yml": [(1, 10, "wide"), (2, 20, "wider")]}
    assert resolve_file_line_to_node(lookup, "a.yml", 5) == "wide"


def test_ansible_run_timing_l057_unresolvable_violations(tmp_path: Path) -> None:
    """L057 rows without file/line or outside the graph keep no path.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import json as _json

    from apme_engine.validators.ansible import AnsibleValidator
    from apme_engine.validators.base import ScanContext

    root = tmp_path / "proj"
    root.mkdir()
    (root / "play.yml").write_text("- hosts: all\n")
    graph = {"nodes": [{"id": "node-1", "data": {"file_path": "play.yml", "line_start": 1, "line_end": 3}}]}
    l057_viol = [
        {"rule_id": "L057", "message": "no location"},
        {"rule_id": "L057", "file": "missing.yml", "line": 99, "message": "unknown file"},
        {"rule_id": "L057", "file": "play.yml", "line": 0, "message": "no line"},
    ]
    with (
        patch("apme_engine.validators.ansible.L057_syntax.run", return_value=l057_viol),
        patch("apme_engine.validators.ansible.M001_M004_introspect.run", return_value=[]),
        patch("apme_engine.validators.ansible.L058_argspec_doc.run", return_value=[]),
        patch("apme_engine.validators.ansible.L059_argspec_mock.run", return_value=[]),
    ):
        result = AnsibleValidator(venv_root=tmp_path).run_with_timing(
            ScanContext(hierarchy_payload={}, root_dir=str(root)),
            content_graph_data=_json.dumps(graph).encode(),
        )
    assert len(result.violations) == 3
    assert all("path" not in v for v in result.violations)
