"""Unit tests for CLI surface coverage: check, remediate, format, suppress, output."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import grpc
import pytest

from apme.v1 import engine_pb2
from apme.v1.engine_pb2 import (
    FixReport,
    ScanChunk,
)
from apme_engine.cli._exit_codes import EXIT_ERROR, EXIT_VIOLATIONS


class _FakeRpcError(grpc.RpcError):
    """Minimal RpcError carrying a status code and details string."""

    def __init__(self, code: grpc.StatusCode, details: str = "boom") -> None:
        """Store code and details.

        Args:
            code: gRPC status code to report.
            details: Human-readable error details.
        """
        super().__init__()
        self._code = code
        self._details = details

    def code(self) -> grpc.StatusCode:
        """Return the configured status code.

        Returns:
            The gRPC status code.
        """
        return self._code

    def details(self) -> str:
        """Return the configured details string.

        Returns:
            Details string.
        """
        return self._details


def _rem_args(target: str | list[str], **overrides: object) -> argparse.Namespace:
    """Build a remediate namespace with sane defaults.

    Args:
        target: Scan target path string or list of paths.
        **overrides: Attribute overrides.

    Returns:
        Populated argparse namespace.

    """
    defaults: dict[str, object] = {
        "target": target,
        "session": None,
        "max_passes": 5,
        "ansible_version": None,
        "collections": None,
        "ai": False,
        "model": None,
        "interactive": False,
        "timeout": None,
        "json": False,
        "verbose": 0,
        "auto_approve": False,
        "show_suppressed": False,
        "skip_dep_scan": False,
        "skip_collection_scan": False,
        "skip_python_audit": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _check_args_ns(target: str | list[str], **overrides: object) -> argparse.Namespace:
    """Build a check namespace with sane defaults.

    Args:
        target: Scan target path string or list of paths.
        **overrides: Attribute overrides.

    Returns:
        Populated argparse namespace.

    """
    defaults: dict[str, object] = {
        "command": "check",
        "target": target,
        "verbose": 0,
        "json": False,
        "sarif": False,
        "diff": False,
        "session": None,
        "timeout": 300,
        "ansible_version": None,
        "collections": None,
        "no_ansi": False,
        "skip_dep_scan": False,
        "skip_collection_scan": False,
        "skip_python_audit": False,
        "show_suppressed": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _format_args_ns(target: str | list[str], **overrides: object) -> argparse.Namespace:
    """Build a format namespace with sane defaults.

    Args:
        target: Format target path string or list of paths.
        **overrides: Attribute overrides.

    Returns:
        Populated argparse namespace.

    """
    defaults: dict[str, object] = {
        "command": "format",
        "target": target,
        "verbose": 0,
        "check": False,
        "apply": False,
        "session": None,
        "no_ansi": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _mk_event(kind: str) -> MagicMock:
    """Create a SessionEvent mock reporting the given oneof kind.

    Args:
        kind: Value for ``WhichOneof("event")``.

    Returns:
        Configured MagicMock event.

    """
    ev = MagicMock()
    ev.WhichOneof.return_value = kind
    if kind == "proposals":
        ev.proposals.approval_token = "cli-gate-token"
    return ev


def _scan_chunk(scan_id: str = "scan-1") -> ScanChunk:
    """Build a minimal ScanChunk proto.

    Args:
        scan_id: Scan identifier.

    Returns:
        ScanChunk proto.

    """
    return ScanChunk(scan_id=scan_id, project_root="project", last=True)


def test_suppress_add_duplicate_reports_exists(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Adding the same fingerprint twice reports already-exists.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add

    fp = "b" * 64
    args = argparse.Namespace(
        target=str(tmp_path),
        rule_id="L001",
        mode="full",
        reason="",
        original_yaml="",
        module_fqcn="",
        fingerprint=fp,
    )
    _suppress_add(args)
    capsys.readouterr()
    _suppress_add(args)
    assert "already exists" in capsys.readouterr().err


def test_suppress_add_computed_full_and_rule_module(tmp_path: Path) -> None:
    """Computed fingerprints work for full and rule_module modes.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli._suppressions import load_suppressions
    from apme_engine.cli.suppress_cmd import _suppress_add

    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L001",
            mode="full",
            reason="r",
            original_yaml="key: value",
            module_fqcn="",
            fingerprint=None,
        )
    )
    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L002",
            mode="rule_module",
            reason="",
            original_yaml="",
            module_fqcn="ansible.builtin.debug",
            fingerprint=None,
        )
    )
    assert len(load_suppressions(tmp_path)) == 2


def test_suppress_list_empty_and_nonempty(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """List reports empty state and then populated entries.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add, _suppress_list

    _suppress_list(argparse.Namespace(target=str(tmp_path)))
    assert "No suppressions" in capsys.readouterr().out
    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L001",
            mode="rule_only",
            reason="why",
            original_yaml="",
            module_fqcn="",
            fingerprint="c" * 64,
        )
    )
    capsys.readouterr()
    _suppress_list(argparse.Namespace(target=str(tmp_path)))
    out = capsys.readouterr().out
    assert "suppression(s) total" in out
    assert "why" in out


def test_suppress_remove_no_match_exits_error(tmp_path: Path) -> None:
    """Unknown prefix exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_remove

    with pytest.raises(SystemExit) as exc:
        _suppress_remove(argparse.Namespace(target=str(tmp_path), fingerprint="deadbeef"))
    assert exc.value.code == EXIT_ERROR


def test_suppress_remove_ambiguous_exits_error(tmp_path: Path) -> None:
    """Prefix matching multiple entries exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add, _suppress_remove

    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L001",
            mode="full",
            reason="",
            original_yaml="",
            module_fqcn="",
            fingerprint="d" * 64,
        )
    )
    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L002",
            mode="full",
            reason="",
            original_yaml="",
            module_fqcn="",
            fingerprint="d" * 63 + "e",
        )
    )
    with pytest.raises(SystemExit) as exc:
        _suppress_remove(argparse.Namespace(target=str(tmp_path), fingerprint="d"))
    assert exc.value.code == EXIT_ERROR


def test_suppress_remove_success(tmp_path: Path) -> None:
    """Exact prefix removal deletes the entry.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli._suppressions import load_suppressions
    from apme_engine.cli.suppress_cmd import _suppress_add, _suppress_remove

    fp = "e" * 64
    _suppress_add(
        argparse.Namespace(
            target=str(tmp_path),
            rule_id="L001",
            mode="full",
            reason="",
            original_yaml="",
            module_fqcn="",
            fingerprint=fp,
        )
    )
    _suppress_remove(argparse.Namespace(target=str(tmp_path), fingerprint=fp[:12]))
    assert load_suppressions(tmp_path) == []


def test_suppress_dispatch_add_list_remove(tmp_path: Path) -> None:
    """run_suppress dispatches to add, list, and remove.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import run_suppress

    fp = "f" * 64
    run_suppress(
        argparse.Namespace(
            suppress_command="add",
            target=str(tmp_path),
            rule_id="L001",
            mode="full",
            reason="",
            original_yaml="",
            module_fqcn="",
            fingerprint=fp,
        )
    )
    run_suppress(argparse.Namespace(suppress_command="list", target=str(tmp_path)))
    run_suppress(argparse.Namespace(suppress_command="remove", target=str(tmp_path), fingerprint=fp))


def test_scan_summary_compat_none_and_report() -> None:
    """Compat wraps None as zeros and FixReport fields otherwise."""
    from apme_engine.cli.check import _ScanSummaryCompat

    empty = _ScanSummaryCompat(None)
    assert empty.auto_fixable == 0
    assert empty.by_resolution == {}
    full = _ScanSummaryCompat(FixReport(fixed=3, remaining_ai=1, remaining_manual=2))
    assert full.auto_fixable == 3
    assert full.ai_candidate == 1
    assert full.manual_review == 2


def test_resolve_session_id_variants(tmp_path: Path) -> None:
    """Explicit valid passes through; invalid exits; missing derives.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import _resolve_session_id

    assert _resolve_session_id(argparse.Namespace(session="ok-123_abc", target=str(tmp_path))) == "ok-123_abc"
    with pytest.raises(SystemExit) as exc:
        _resolve_session_id(argparse.Namespace(session="bad value!", target=str(tmp_path)))
    assert exc.value.code == EXIT_ERROR
    derived = _resolve_session_id(argparse.Namespace(session=None, target=str(tmp_path)))
    assert len(derived) == 16


def test_apply_dep_scan_flags_strips_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip flags pop daemon env vars and return booleans.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.cli.check import _apply_dep_scan_flags

    monkeypatch.setenv("COLLECTION_HEALTH_GRPC_ADDRESS", "x")
    monkeypatch.setenv("DEP_AUDIT_GRPC_ADDRESS", "y")
    import os

    skip_c, skip_p = _apply_dep_scan_flags(argparse.Namespace(skip_dep_scan=True))
    assert (skip_c, skip_p) == (True, True)
    assert "COLLECTION_HEALTH_GRPC_ADDRESS" not in os.environ
    assert "DEP_AUDIT_GRPC_ADDRESS" not in os.environ
    skip_c2, skip_p2 = _apply_dep_scan_flags(
        argparse.Namespace(skip_dep_scan=False, skip_collection_scan=False, skip_python_audit=False)
    )
    assert (skip_c2, skip_p2) == (False, False)


def test_check_full_event_flow(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """run_check handles created/progress/tier1/proposals/triage/result/expiring/closed.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    created = _mk_event("created")
    progress = _mk_event("progress")
    progress.progress.level = 4
    progress.progress.phase = "engine"
    progress.progress.message = "working"
    tier1 = _mk_event("tier1_complete")
    tier1.tier1_complete.report = FixReport(fixed=1, remaining_ai=0, remaining_manual=0)
    proposals = _mk_event("proposals")
    proposals.proposals.proposals = []
    triage = _mk_event("ai_triage")
    triage.ai_triage.candidates = []
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    expiring = _mk_event("expiring")
    expiring.expiring.ttl_seconds = 30
    closed = _mk_event("closed")
    events = [created, progress, tier1, proposals, triage, expiring, result, closed]
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = events
    chunk = _scan_chunk()
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([chunk])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns(str(target), show_suppressed=True))
    assert "Session expires in 30s" in capsys.readouterr().err


def test_check_progress_filtered_and_proposals_with_ids(tmp_path: Path) -> None:
    """Low-level progress is filtered; proposals send empty approval.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    low = _mk_event("progress")
    low.progress.level = 1
    low.progress.phase = ""
    low.progress.message = "debug-noise"
    prop_ev = _mk_event("proposals")
    prop = MagicMock()
    prop.id = "p1"
    prop_ev.proposals.proposals = [prop]
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    closed = _mk_event("closed")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [low, prop_ev, result, closed]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns(str(target), verbose=0, show_suppressed=True))


def test_check_grpc_error_exits(tmp_path: Path) -> None:
    """FixSession RpcError exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "down")
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR


def test_check_error_event_exits_and_closes_channel(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """CLI check surfaces SessionEvent.error like remediate and stops cleanly.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    err = _mk_event("error")
    err.error.code = "operation_stalled"
    err.error.message = "no progress within stall window"
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [err]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR
    stderr = capsys.readouterr().err
    assert "operation_stalled" in stderr
    assert "no progress within stall window" in stderr
    channel.close.assert_called_once()


def test_check_empty_repository_handles_empty_result(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """An empty target directory sends an empty terminal chunk and accepts zero results.

    Args:
        tmp_path: Temporary empty repository directory.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.check import run_check
    from apme_engine.daemon.chunked_fs import yield_scan_chunks

    chunks = list(yield_scan_chunks(tmp_path))
    assert len(chunks) == 1
    assert list(chunks[0].files) == []
    assert chunks[0].last is True

    created = _mk_event("created")
    tier1 = _mk_event("tier1_complete")
    tier1.tier1_complete.report = FixReport()
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [created, tier1, result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter(chunks)),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns(str(tmp_path), show_suppressed=True))
    captured = capsys.readouterr()
    assert "Error:" not in captured.err


def test_check_no_result_exits(tmp_path: Path) -> None:
    """Empty event stream exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [_mk_event("created"), _mk_event("closed")]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR


def test_check_json_output_and_violations_exit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Verbose JSON includes diagnostics and exits 1 when violations remain.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    result = _mk_event("result")
    result.result.remaining_violations = [object(), object()]
    result.result.diagnostics = engine_pb2.ScanDiagnostics(total_ms=42.5)
    mpatch = MagicMock()
    mpatch.path = "a.yml"
    mpatch.diff = "DIFF"
    result.result.patches = [mpatch]
    closed = _mk_event("closed")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, closed]
    violation_dicts = [
        {"rule_id": "L001", "severity": "error", "remediation_class": "ai-candidate", "file": "a.yml", "line": 1},
        {"rule_id": "L002", "severity": "low", "remediation_class": "manual-review", "file": "b.yml", "line": 2},
    ]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.check.violation_proto_to_dict", side_effect=violation_dicts),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target), json=True, verbose=1, show_suppressed=True))
    assert exc.value.code == EXIT_VIOLATIONS
    doc = json.loads(capsys.readouterr().out)
    assert doc["count"] == 2
    assert doc["diffs"] == [{"path": "a.yml", "diff": "DIFF"}]
    assert doc["diagnostics"]["total_ms"] == 42.5


def test_check_diff_flag_and_suppressed_message(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--diff prints patch diffs; suppressed violations emit a hint.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli._suppressions import SuppressionResult
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    result = _mk_event("result")
    result.result.remaining_violations = [object()]
    dpatch = MagicMock()
    dpatch.diff = "PATCH-DIFF"
    result.result.patches = [dpatch]
    closed = _mk_event("closed")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, closed]
    active = [{"rule_id": "L001", "severity": "error", "file": "a.yml", "line": 1, "message": "m"}]
    suppressed = [{"rule_id": "L002", "severity": "low", "file": "b.yml", "line": 2, "message": "s"}]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.check.violation_proto_to_dict", side_effect=active),
        patch("apme_engine.cli.check.load_suppressions", return_value=[]),
        patch(
            "apme_engine.cli.check.apply_suppressions",
            return_value=SuppressionResult(active=active, suppressed=suppressed),  # type: ignore[arg-type]
        ),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target), diff=True, show_suppressed=False))
    assert exc.value.code == EXIT_VIOLATIONS
    captured = capsys.readouterr()
    assert "PATCH-DIFF" in captured.out
    assert "suppressed violation(s) hidden" in captured.err


@pytest.mark.parametrize("verbosity", [0, 1, 2])  # type: ignore[untyped-decorator]
def test_check_sarif_flag_success_path(tmp_path: Path, capsys: pytest.CaptureFixture[str], verbosity: int) -> None:
    """SARIF stays valid on stdout while verbosity controls stderr diagnostics.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
        verbosity: Number of verbose flags supplied.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    result = engine_pb2.SessionEvent(
        result=engine_pb2.SessionResult(
            diagnostics=engine_pb2.ScanDiagnostics(files_scanned=1, graph_nodes_built=7, total_ms=42.5),
        ),
    )
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns(str(target), sarif=True, verbose=verbosity, show_suppressed=True))
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert doc["version"] == "2.1.0"
    assert doc["runs"][0]["results"] == []
    assert ("Total:" in captured.err) == (verbosity > 0)
    assert ("Files:" in captured.err) == (verbosity == 1)
    assert ("7 graph node(s)" in captured.err) == (verbosity == 2)


def test_remediate_target_missing() -> None:
    """Nonexistent target exits with EXIT_ERROR."""
    from apme_engine.cli.remediate import run_remediate

    with pytest.raises(SystemExit) as exc:
        run_remediate(_rem_args("/nonexistent/path-xyz"))
    assert exc.value.code == EXIT_ERROR


def test_remediate_full_event_flow_text(tmp_path: Path) -> None:
    """All event branches run in text mode and exit 0 with no violations.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    target = tmp_path
    created = _mk_event("created")
    progress_hi = _mk_event("progress")
    progress_hi.progress.level = 4
    progress_hi.progress.phase = "engine"
    progress_hi.progress.message = "oops"
    progress_lo = _mk_event("progress")
    progress_lo.progress.level = 1
    progress_lo.progress.phase = ""
    progress_lo.progress.message = "skip-me"
    tier1 = _mk_event("tier1_complete")
    tier1.tier1_complete.report = FixReport(fixed=1, remaining_ai=0, remaining_manual=0)
    tier1.tier1_complete.format_diffs = []
    tier1.tier1_complete.applied_patches = []
    tier1.tier1_complete.idempotency_ok = True
    proposals = _mk_event("proposals")
    proposals.proposals.proposals = []
    triage = _mk_event("ai_triage")
    cand = MagicMock()
    cand.path = "site.yml"
    triage.ai_triage.candidates = [cand]
    ack = _mk_event("approval_ack")
    ack.approval_ack.applied_count = 2
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    expiring = _mk_event("expiring")
    expiring.expiring.ttl_seconds = 10
    data = _mk_event("data")
    data.data.kind = "custom"
    closed = _mk_event("closed")
    events = [created, progress_hi, progress_lo, tier1, proposals, triage, ack, result, expiring, data, closed]
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = events
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="sess-1"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_remediate(_rem_args(str(target), verbose=2, show_suppressed=True))


def test_remediate_explicit_session_and_verbose_filter(tmp_path: Path) -> None:
    """Explicit session is used; low progress filtered at verbosity 0.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    target = tmp_path
    prog = _mk_event("progress")
    prog.progress.level = 1
    prog.progress.phase = "x"
    prog.progress.message = "hidden"
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [prog, result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate.derive_session_id") as der,
    ):
        run_remediate(_rem_args(str(target), session="explicit-s", verbose=0, show_suppressed=True))
        der.assert_not_called()


def test_remediate_error_event_exits(tmp_path: Path) -> None:
    """Error event exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    err = _mk_event("error")
    err.error.code = "BUDGET"
    err.error.message = "nope"
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [err]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path)))
    assert exc.value.code == EXIT_ERROR


def test_remediate_proposals_auto_approve(tmp_path: Path) -> None:
    """auto_approve sends all proposal ids without prompting.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    prop1 = MagicMock()
    prop1.id = "a1"
    prop2 = MagicMock()
    prop2.id = "a2"
    proposals = _mk_event("proposals")
    proposals.proposals.proposals = [prop1, prop2]
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [proposals, result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate._interactive_review") as review,
    ):
        run_remediate(_rem_args(str(tmp_path), auto_approve=True, show_suppressed=True))
        review.assert_not_called()


def test_remediate_proposals_json_skips_review(tmp_path: Path) -> None:
    """JSON mode approves nothing and skips the interactive prompt.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    prop = MagicMock()
    prop.id = "x1"
    proposals = _mk_event("proposals")
    proposals.proposals.proposals = [prop]
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [proposals, result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate._interactive_review") as review,
    ):
        run_remediate(_rem_args(str(tmp_path), json=True, show_suppressed=True))
        review.assert_not_called()


def test_remediate_proposals_interactive_review(tmp_path: Path) -> None:
    """Interactive proposals call _interactive_review when not auto/json.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    prop = MagicMock()
    prop.id = "y1"
    proposals = _mk_event("proposals")
    proposals.proposals.proposals = [prop]
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [proposals, result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate._interactive_review", return_value=["y1"]) as review,
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
        review.assert_called_once()


def test_remediate_retry_on_transient_then_success(tmp_path: Path) -> None:
    """UNAVAILABLE before any result retries once and succeeds.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    events2 = [result, _mk_event("closed")]
    channel1 = MagicMock()
    channel2 = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = [_FakeRpcError(grpc.StatusCode.UNAVAILABLE, "blip"), events2]
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([_scan_chunk()]),
        ),
        patch(
            "apme_engine.cli.remediate.resolve_engine",
            side_effect=[(channel1, "a1"), (channel2, "a2")],
        ),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate.time.sleep", return_value=None),
        patch("apme_engine.cli.remediate.random.uniform", return_value=0.0),
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
    channel1.close.assert_called_once()
    channel2.close.assert_called_once()
