"""Unit tests for CLI surface coverage: check, remediate, format, suppress, output."""

from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import MagicMock, patch

import grpc
import pytest

from apme.v1 import common_pb2, engine_pb2
from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    FileDiff,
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


def test_render_logs_verbosity_zero_filters_info(capsys: pytest.CaptureFixture[str]) -> None:
    """Verbosity 0 shows warning and above only.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import render_logs

    logs = [
        ProgressUpdate(message="debug-msg", phase="engine", level=1),
        ProgressUpdate(message="info-msg", phase="engine", level=2),
        ProgressUpdate(message="warn-msg", phase="engine", level=3),
        ProgressUpdate(message="err-msg", phase="", level=4),
    ]
    render_logs(logs, 0)
    err = capsys.readouterr().err
    assert "debug-msg" not in err
    assert "info-msg" not in err
    assert "warn-msg" in err
    assert "err-msg" in err


def test_render_logs_verbosity_one_and_two(capsys: pytest.CaptureFixture[str]) -> None:
    """Verbosity 1 shows info+, verbosity 2 shows everything.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import render_logs

    logs = [
        ProgressUpdate(message="m1", phase="p", level=1),
        ProgressUpdate(message="m2", phase="", level=2),
    ]
    render_logs(logs, 1)
    err1 = capsys.readouterr().err
    assert "m1" not in err1
    assert "m2" in err1
    render_logs(logs, 2)
    err2 = capsys.readouterr().err
    assert "m1" in err2
    assert "m2" in err2


def test_sort_violations_list_line_and_missing() -> None:
    """List/tuple lines sort by first element; missing lines sort as zero."""
    from apme_engine.cli.output import sort_violations

    violations = [
        {"rule_id": "L1", "file": "b.yml", "line": [10, 12]},
        {"rule_id": "L2", "file": "a.yml", "line": 3},
        {"rule_id": "L3", "file": "a.yml", "line": None},
        {"rule_id": "L4", "file": "a.yml", "line": (1, 2)},
        {"rule_id": "L5", "file": "a.yml", "line": ["x", "y"]},
        {"rule_id": "L6", "file": "a.yml", "line": 1.5},
    ]
    out = sort_violations(violations)  # type: ignore[arg-type]
    assert out[0]["file"] == "a.yml"
    assert out[-1]["file"] == "b.yml"


def test_deduplicate_violations_tuple_and_list() -> None:
    """List lines normalize to tuples so duplicates collapse."""
    from apme_engine.cli.output import deduplicate_violations

    violations = [
        {"rule_id": "L1", "file": "a.yml", "line": [1, 2]},
        {"rule_id": "L1", "file": "a.yml", "line": [1, 2]},
        {"rule_id": "L1", "file": "a.yml", "line": (1, 2)},
        {"rule_id": "L2", "file": "a.yml", "line": 5},
    ]
    out = deduplicate_violations(violations)  # type: ignore[arg-type]
    assert len(out) == 2


def test_count_by_severity_unknown_goes_info() -> None:
    """Unknown and missing severities count as info."""
    from apme_engine.cli.output import count_by_severity

    counts = count_by_severity(
        [
            {"severity": "critical"},
            {"severity": "bogus"},
            {"severity": ""},
            {"severity": "HIGH"},
            {},
        ]
    )
    assert counts["critical"] == 1
    assert counts["high"] == 1
    assert counts["info"] == 3


def test_format_remediation_summary_none() -> None:
    """None summary formats as 'none'."""
    from apme_engine.cli.output import format_remediation_summary

    assert format_remediation_summary(None) == "none"


def test_format_remediation_summary_counts_and_resolutions() -> None:
    """Auto/AI/manual counts and non-unresolved resolutions render."""
    from apme_engine.cli.output import format_remediation_summary

    class _S:
        auto_fixable = 2
        ai_candidate = 1
        manual_review = 0
        by_resolution = {"fixed": 2, "unresolved": 5, "manual": 1}

    text = format_remediation_summary(_S())
    assert "2 auto-fixable" in text
    assert "1 AI-candidate" in text
    assert "fixed" in text
    assert "unresolved" not in text


def test_format_remediation_summary_empty_is_none() -> None:
    """Zero counts with only unresolved resolutions formats as 'none'."""
    from apme_engine.cli.output import format_remediation_summary

    class _S:
        auto_fixable = 0
        ai_candidate = 0
        manual_review = 0
        by_resolution = {"unresolved": 3}

    assert format_remediation_summary(_S()) == "none"


def test_render_check_results_passed_no_violations(capsys: pytest.CaptureFixture[str]) -> None:
    """Empty violations render PASSED with no issues.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import render_check_results

    render_check_results([], scan_id="s1", scan_time_ms=5.0, summary=None)
    out = capsys.readouterr().out
    assert "PASSED" in out
    assert "No issues found" in out


def test_render_check_results_failed_table_and_tree(capsys: pytest.CaptureFixture[str]) -> None:
    """Failed results render table rows, truncation, locations, and tree.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import render_check_results

    violations = [
        {
            "rule_id": "L001",
            "severity": "error",
            "remediation_class": "auto-fixable",
            "message": "x" * 60,
            "file": "b.yml",
            "line": [3, 5],
        },
        {
            "rule_id": "L002",
            "severity": "medium",
            "remediation_class": "manual-review",
            "message": "short",
            "file": "a.yml",
            "line": 7,
        },
        {
            "rule_id": "L003",
            "severity": "low",
            "remediation_class": "ai-candidate",
            "message": "noloc",
            "file": "a.yml",
            "line": None,
        },
        {
            "rule_id": "L004",
            "severity": "critical",
            "remediation_class": "ai-candidate",
            "message": "single-list",
            "file": "a.yml",
            "line": [9],
        },
        {
            "rule_id": "L005",
            "severity": "info",
            "remediation_class": "ai-candidate",
            "message": "high-sev",
            "file": "c.yml",
            "line": 1,
        },
    ]
    render_check_results(violations, scan_id="abc", scan_time_ms=1500.0, summary=None)  # type: ignore[arg-type]
    out = capsys.readouterr().out
    assert "FAILED" in out
    assert "Issues" in out
    assert "Issues by File" in out
    assert "abc" in out
    assert "..." in out


def test_print_diagnostics_v_full(capsys: pytest.CaptureFixture[str]) -> None:
    """print_diagnostics_v covers engine detail, files, validators, top rules.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import print_diagnostics_v

    vd1 = common_pb2.ValidatorDiagnostics(
        validator_name="native",
        total_ms=10.0,
        violations_found=2,
        rule_timings=[
            common_pb2.RuleTiming(rule_id="L001", elapsed_ms=5.0, violations=1),
            common_pb2.RuleTiming(rule_id="opa_query", elapsed_ms=9.0, violations=0),
            common_pb2.RuleTiming(rule_id="gitleaks_subprocess_x", elapsed_ms=8.0, violations=0),
        ],
        metadata={"k1": "v1", "opa_response_size": "big", "files_written": "0"},
    )
    vd2 = common_pb2.ValidatorDiagnostics(
        validator_name="opa",
        total_ms=3.0,
        violations_found=0,
        metadata={},
    )
    diag = engine_pb2.ScanDiagnostics(
        engine_parse_ms=2.0,
        engine_annotate_ms=1.0,
        engine_total_ms=5.0,
        files_scanned=4,
        validators=[vd1, vd2],
        fan_out_ms=6.0,
        total_ms=12.0,
    )
    print_diagnostics_v(diag)
    err = capsys.readouterr().err
    assert "Engine:" in err
    assert "Files:" in err
    assert "Top slowest rules" in err
    assert "L001" in err
    assert "k1=v1" in err
    assert "opa_response_size" not in err


def test_print_diagnostics_v_no_validators_no_top(capsys: pytest.CaptureFixture[str]) -> None:
    """No validators and no timings skips validator and top-rule sections.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import print_diagnostics_v

    diag = engine_pb2.ScanDiagnostics(engine_total_ms=1.0, fan_out_ms=1.0, total_ms=2.0)
    print_diagnostics_v(diag)
    err = capsys.readouterr().err
    assert "Total:" in err
    assert "Top slowest rules" not in err


def test_print_diagnostics_vv_full(capsys: pytest.CaptureFixture[str]) -> None:
    """print_diagnostics_vv covers files, graph nodes, timings, metadata.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import print_diagnostics_vv

    vd = common_pb2.ValidatorDiagnostics(
        validator_name="native",
        total_ms=4.0,
        violations_found=1,
        rule_timings=[
            common_pb2.RuleTiming(rule_id="L001", elapsed_ms=2.0, violations=1),
            common_pb2.RuleTiming(rule_id="L002", elapsed_ms=0.0, violations=0),
        ],
        metadata={"a": "b"},
    )
    diag = engine_pb2.ScanDiagnostics(
        engine_parse_ms=1.0,
        engine_annotate_ms=1.0,
        engine_total_ms=3.0,
        files_scanned=2,
        graph_nodes_built=7,
        validators=[vd],
        fan_out_ms=2.0,
        total_ms=5.0,
    )
    print_diagnostics_vv(diag)
    err = capsys.readouterr().err
    assert "file(s)" in err
    assert "graph node(s)" in err
    assert "metadata:" in err
    assert "Fan-out:" in err


def test_print_diagnostics_vv_no_metadata(capsys: pytest.CaptureFixture[str]) -> None:
    """Validators without metadata skip the metadata line.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.output import print_diagnostics_vv

    vd = common_pb2.ValidatorDiagnostics(validator_name="opa", total_ms=1.0, violations_found=0)
    diag = engine_pb2.ScanDiagnostics(engine_total_ms=1.0, validators=[vd], fan_out_ms=1.0, total_ms=2.0)
    print_diagnostics_vv(diag)
    err = capsys.readouterr().err
    assert "metadata:" not in err


def test_diag_to_dict_rounds_and_lists() -> None:
    """diag_to_dict converts validators, timings, and metadata."""
    from apme_engine.cli.output import diag_to_dict

    vd = common_pb2.ValidatorDiagnostics(
        validator_name="native",
        total_ms=10.55,
        files_received=3,
        violations_found=1,
        rule_timings=[common_pb2.RuleTiming(rule_id="L001", elapsed_ms=1.234, violations=1)],
        metadata={"k": "v"},
    )
    diag = engine_pb2.ScanDiagnostics(
        engine_parse_ms=1.11,
        engine_annotate_ms=2.22,
        engine_total_ms=3.33,
        files_scanned=2,
        graph_nodes_built=5,
        total_violations=1,
        validators=[vd],
        fan_out_ms=4.44,
        total_ms=9.99,
    )
    d = diag_to_dict(diag)
    assert d["files_scanned"] == 2
    assert d["graph_nodes_built"] == 5
    validators = d["validators"]
    assert isinstance(validators, list)
    first = validators[0]
    assert isinstance(first, dict)
    assert first["validator_name"] == "native"
    assert first["metadata"] == {"k": "v"}


def test_format_uses_explicit_session(tmp_path: Path) -> None:
    """Explicit --session bypasses project-root discovery.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = MagicMock()
    resp.logs = []
    resp.diffs = []
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])) as y,
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        patch("apme_engine.cli.format_cmd.discover_project_root") as disc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), session="explicit-1"))
        disc.assert_not_called()
        y.assert_called_once()
        assert y.call_args.kwargs.get("session_id") == "explicit-1"


def test_format_derives_session_when_missing(tmp_path: Path) -> None:
    """Missing --session derives the id from the project root.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = MagicMock()
    resp.logs = []
    resp.diffs = []
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.discover_project_root_for_targets", return_value=tmp_path) as disc,
        patch("apme_engine.cli.format_cmd.derive_session_id", return_value="derived-1") as der,
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target)))
        disc.assert_called_once()
        der.assert_called_once_with(tmp_path)


def test_format_chunk_not_found_exits_error(tmp_path: Path) -> None:
    """FileNotFoundError from chunking exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", side_effect=FileNotFoundError("gone")),
        pytest.raises(SystemExit) as exc,
    ):
        run_format(_format_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR


def test_format_grpc_error_exits_error(tmp_path: Path) -> None:
    """FormatStream RpcError exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.side_effect = _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "down")
        run_format(_format_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR
    channel.close.assert_called_once()


def test_format_no_diffs_reports_clean(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Empty diff list reports already-formatted and renders logs.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = engine_pb2.FormatResponse(
        diffs=[],
        logs=[ProgressUpdate(message="hello", phase="engine", level=3)],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), verbose=0))
    err = capsys.readouterr().err
    assert "already formatted" in err


def test_format_no_diffs_reports_skips(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Empty diffs with skip WARNING logs must not claim already-formatted.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = engine_pb2.FormatResponse(
        diffs=[],
        logs=[
            ProgressUpdate(
                message="Skipping format for nothing.yml: YAML dump/post-process failed",
                phase="engine",
                level=3,
            ),
        ],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), verbose=0))
    err = capsys.readouterr().err
    assert "already formatted" not in err
    assert "skipped due to format errors" in err


def test_format_check_mode_exits_violations(tmp_path: Path) -> None:
    """--check lists would-reformat files and exits 1.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = engine_pb2.FormatResponse(
        diffs=[FileDiff(path="site.yml", original=b"a", formatted=b"b", diff="d")],
        logs=[],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), check=True))
    assert exc.value.code == EXIT_VIOLATIONS


def test_format_check_mode_exits_error_on_skips_without_diffs(tmp_path: Path) -> None:
    """--check with format skips and no diffs exits EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = engine_pb2.FormatResponse(
        diffs=[],
        logs=[
            ProgressUpdate(
                message="Skipping format for bad.yml: not valid UTF-8",
                phase="engine",
                level=3,
            ),
        ],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), check=True))
    assert exc.value.code == EXIT_ERROR


def test_format_check_mode_exits_error_on_skips_with_diffs(tmp_path: Path) -> None:
    """--check with diffs and format skips exits EXIT_ERROR (incomplete check).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    resp = engine_pb2.FormatResponse(
        diffs=[FileDiff(path="site.yml", original=b"a", formatted=b"b", diff="d")],
        logs=[
            ProgressUpdate(
                message="Skipping format for bad.yml: YAML dump/post-process failed",
                phase="engine",
                level=3,
            ),
        ],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), check=True))
    assert exc.value.code == EXIT_ERROR


def test_format_apply_writes_files(tmp_path: Path) -> None:
    """--apply writes formatted bytes via _safe_write.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_bytes(b"orig")
    resp = engine_pb2.FormatResponse(
        diffs=[FileDiff(path="site.yml", original=b"orig", formatted=b"new", diff="d")],
        logs=[],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), apply=True))
    assert target.read_bytes() == b"new"


def test_format_apply_counts_only_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """--apply reports written files, not skipped ones, and exits error on skips.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli._exit_codes import EXIT_ERROR
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_bytes(b"orig")
    resp = engine_pb2.FormatResponse(
        diffs=[
            FileDiff(path="site.yml", original=b"orig", formatted=b"new", diff="d"),
            FileDiff(path="../escape.yml", original=b"x", formatted=b"y", diff="d"),
            FileDiff(path="stale.yml", original=b"stale", formatted=b"z", diff="d"),
        ],
        logs=[],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target), apply=True))
    assert exc.value.code == EXIT_ERROR
    assert target.read_bytes() == b"new"
    assert "1 file(s) reformatted" in capsys.readouterr().err


def test_format_show_diffs_without_apply(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Default mode prints diffs to stdout without writing.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_bytes(b"orig")
    resp = engine_pb2.FormatResponse(
        diffs=[FileDiff(path="site.yml", original=b"orig", formatted=b"new", diff="DIFF-TEXT")],
        logs=[],
    )
    channel = MagicMock()
    with (
        patch("apme_engine.cli.format_cmd.yield_scan_chunks", return_value=iter([_scan_chunk()])),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(target)))
    out = capsys.readouterr().out
    assert "DIFF-TEXT" in out
    assert target.read_bytes() == b"orig"


def test_format_safe_write_match_and_mismatch(tmp_path: Path) -> None:
    """_safe_write writes on match and skips on mismatch.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import _safe_write

    p = tmp_path / "f.yml"
    p.write_bytes(b"orig")
    _safe_write(p, b"orig", b"new")
    assert p.read_bytes() == b"new"
    _safe_write(p, b"stale", b"other")
    assert p.read_bytes() == b"new"


def test_suppress_requires_subcommand() -> None:
    """Missing subcommand exits with EXIT_ERROR."""
    from apme_engine.cli.suppress_cmd import run_suppress

    with pytest.raises(SystemExit) as exc:
        run_suppress(argparse.Namespace())
    assert exc.value.code == EXIT_ERROR


def test_suppress_add_invalid_fingerprint(tmp_path: Path) -> None:
    """Non-hex fingerprint exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add

    args = argparse.Namespace(
        target=str(tmp_path),
        rule_id="L001",
        mode="full",
        reason="",
        original_yaml="x: 1",
        module_fqcn="",
        fingerprint="not-hex",
    )
    with pytest.raises(SystemExit) as exc:
        _suppress_add(args)
    assert exc.value.code == EXIT_ERROR


def test_suppress_add_full_requires_original_yaml(tmp_path: Path) -> None:
    """Full mode without yaml or fingerprint exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add

    args = argparse.Namespace(
        target=str(tmp_path),
        rule_id="L001",
        mode="full",
        reason="",
        original_yaml=None,
        module_fqcn="",
        fingerprint=None,
    )
    with pytest.raises(SystemExit) as exc:
        _suppress_add(args)
    assert exc.value.code == EXIT_ERROR


def test_suppress_add_rule_module_requires_fqcn(tmp_path: Path) -> None:
    """rule_module mode without fqcn exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.suppress_cmd import _suppress_add

    args = argparse.Namespace(
        target=str(tmp_path),
        rule_id="L001",
        mode="rule_module",
        reason="",
        original_yaml="",
        module_fqcn="",
        fingerprint=None,
    )
    with pytest.raises(SystemExit) as exc:
        _suppress_add(args)
    assert exc.value.code == EXIT_ERROR


def test_suppress_add_with_explicit_fingerprint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Explicit fingerprint add writes the entry.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli._suppressions import load_suppressions
    from apme_engine.cli.suppress_cmd import _suppress_add

    fp = "a" * 64
    args = argparse.Namespace(
        target=str(tmp_path),
        rule_id="L001",
        mode="full",
        reason="test",
        original_yaml="",
        module_fqcn="",
        fingerprint=fp,
    )
    _suppress_add(args)
    out = capsys.readouterr().out
    assert "Added suppression" in out
    assert len(load_suppressions(tmp_path)) == 1
