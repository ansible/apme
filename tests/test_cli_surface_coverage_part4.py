"""Unit tests for CLI surface coverage: check, remediate, format, suppress, output."""

from __future__ import annotations

import argparse
import json
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import grpc
import pytest

from apme.v1 import engine_pb2
from apme.v1.engine_pb2 import (
    FileDiff,
    FilePatch,
    FixReport,
    ScanChunk,
)
from apme_engine.cli._exit_codes import EXIT_ERROR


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


def test_check_json_no_violations_returns_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """JSON mode with no violations prints zero count and returns.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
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
        run_check(_check_args_ns(str(target), json=True, show_suppressed=True))
    assert json.loads(capsys.readouterr().out)["count"] == 0


def test_remediate_producer_success_leaves_stream_open(tmp_path: Path) -> None:
    """Producer success leaves the FixSession stream open for approvals.

    Drains the two upload chunks then probes the request generator from a
    background thread: it must stay blocked (stream open) instead of
    raising StopIteration (premature half-close).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    c1 = _scan_chunk("s1")
    c2 = _scan_chunk("s2")
    channel = MagicMock()
    stub = MagicMock()
    probe_outcome: list[str] = []
    probe_thread_holder: list[threading.Thread] = []

    def _capture_and_probe(cmd_iter: Iterable[object], timeout: object = None) -> list[MagicMock]:
        """Drain uploads, probe openness, then emit an empty result.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout.

        Returns:
            Event list with result and close.
        """
        it: Iterator[object] = iter(cmd_iter)
        first = next(it)
        second = next(it)
        assert first is not None
        assert second is not None
        # Give a buggy producer time to enqueue its premature None sentinel;
        # with the fix no sentinel ever arrives on success.
        time.sleep(0.5)

        def _probe() -> None:
            """Attempt one more next; blocked means open, StopIteration means closed.

            Returns:
                None.
            """
            try:
                next(it)
            except StopIteration:
                probe_outcome.append("stopped")
            else:
                probe_outcome.append("value")

        probe = threading.Thread(target=_probe, daemon=True)
        probe_thread_holder.append(probe)
        probe.start()
        probe.join(timeout=0.5)
        assert probe.is_alive(), "request stream closed before approvals (premature None)"
        assert probe_outcome == []
        result = _mk_event("result")
        result.result.remaining_violations = []
        result.result.patches = []
        return [result, _mk_event("closed")]

    def _chunks(*args: object, **kwargs: object) -> Iterator[ScanChunk]:
        """Return two upload chunks.

        Args:
            *args: Positional chunk args.
            **kwargs: Chunk keyword args.

        Returns:
            Iterator of two ScanChunk protos.
        """
        return iter([c1, c2])

    stub.FixSession.side_effect = _capture_and_probe
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_chunks),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
    for probe in probe_thread_holder:
        probe.join(timeout=5.0)


def test_remediate_producer_error_terminates_stream(tmp_path: Path) -> None:
    """Producer error terminates the request stream with a sentinel.

    Args:
        tmp_path: Temporary directory fixture.

    Raises:
        AssertionError: If remediate does not exit as expected.
    """
    from apme_engine.cli.remediate import run_remediate

    channel = MagicMock()
    stub = MagicMock()

    def _capture_terminating(cmd_iter: Iterable[object], timeout: object = None) -> list[MagicMock]:
        """Drain the error-path stream; it must terminate via sentinel.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout.

        Returns:
            Empty event list (triggers no-result exit).
        """
        drained = list(cmd_iter)
        assert drained == []
        return []

    stub.FixSession.side_effect = _capture_terminating
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=RuntimeError("disk-gone")),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate.time.sleep", return_value=None),
    ):
        try:
            run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
        except SystemExit as exc:
            assert exc.code == EXIT_ERROR
        else:
            raise AssertionError("expected SystemExit")


def test_remediate_retry_resets_state_and_mints_fresh_scan_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Retry resets per-attempt state and mints a fresh scan_id per attempt.

    First attempt reports tier1 fixed=99 then a transient UNAVAILABLE;
    second attempt reports a result with no tier1. JSON must show
    auto_fixable 0 (not stale 99). Each attempt calls
    ``yield_scan_chunks`` without a shared scan_id so the server mints a
    fresh session (``SessionStore.create`` has no dedup on ``scan_id``);
    the retry therefore produces distinct chunk scan_ids.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    tier1_ev = _mk_event("tier1_complete")
    tier1_ev.tier1_complete.report = FixReport(fixed=99, remaining_ai=0, remaining_manual=0)

    def _first_attempt() -> Iterator[MagicMock]:
        """Yield stale tier1 then raise transient UNAVAILABLE.

        Yields:
            MagicMock: Tier1 event from the failed first attempt.

        Raises:
            _FakeRpcError: Transient UNAVAILABLE to trigger retry.
        """
        yield tier1_ev
        raise _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "blip")

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    events2 = [result, _mk_event("closed")]
    channel1 = MagicMock()
    channel2 = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = [_first_attempt(), events2]
    seen_scan_kwargs: list[object] = []
    seen_chunk_ids: list[str] = []
    call_index = 0

    def _chunks(*args: object, **kwargs: object) -> Iterator[ScanChunk]:
        """Record scan_id kwarg and return one chunk with a fresh ID.

        Mimics real ``yield_scan_chunks`` (mints a fresh scan_id when the
        caller omits it) so the test proves attempts do not share an ID.

        Args:
            *args: Positional chunk args.
            **kwargs: Chunk keyword args.

        Returns:
            Iterator with a single ScanChunk carrying a fresh scan_id.
        """
        nonlocal call_index
        call_index += 1
        seen_scan_kwargs.append(kwargs.get("scan_id"))
        fresh_id = f"fresh-scan-{call_index}"
        seen_chunk_ids.append(fresh_id)
        return iter([_scan_chunk(fresh_id)])

    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_chunks),
        patch(
            "apme_engine.cli.remediate.resolve_engine",
            side_effect=[(channel1, "a1"), (channel2, "a2")],
        ),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch("apme_engine.cli.remediate.time.sleep", return_value=None),
        patch("apme_engine.cli.remediate.random.uniform", return_value=0.0),
    ):
        run_remediate(_rem_args(str(tmp_path), json=True, show_suppressed=True))
    doc = json.loads(capsys.readouterr().out)
    assert doc["remediation_summary"]["auto_fixable"] == 0
    assert len(seen_scan_kwargs) == 2
    # No shared scan_id is passed: each attempt lets yield_scan_chunks mint one.
    assert seen_scan_kwargs[0] is None
    assert seen_scan_kwargs[1] is None
    assert len(seen_chunk_ids) == 2
    assert seen_chunk_ids[0] != ""
    assert seen_chunk_ids[0] != seen_chunk_ids[1]


def test_write_patches_stale_skip_not_counted(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Stale files skipped by _safe_write are not counted as updated.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _write_patches

    p = tmp_path / "stale.yml"
    p.write_bytes(b"changed")
    patches = [FilePatch(path="stale.yml", original=b"orig", patched=b"new", diff="d")]
    written, failed = _write_patches(tmp_path, patches, [str(tmp_path)])
    assert written == 0
    assert failed is True
    assert "Fixed:" not in capsys.readouterr().err


def test_write_patches_returns_written_count(tmp_path: Path) -> None:
    """_write_patches returns files actually written, skipping OSError.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import _write_patches

    patches = [
        FilePatch(path="a.yml", original=b"o", patched=b"n", diff="D1"),
        FilePatch(path="b.yml", original=b"o", patched=b"n", diff="D2"),
    ]
    with patch(
        "apme_engine.cli.remediate._safe_write",
        side_effect=[True, OSError("denied")],
    ):
        written, failed = _write_patches(tmp_path, patches, [str(tmp_path)])
    assert written == 1
    assert failed is True


def test_write_patches_rejects_unselected_sibling(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Patches outside the selected targets are skipped even inside the scan base.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _write_patches

    selected = tmp_path / "selected"
    sibling = tmp_path / "sibling.yml"
    selected.mkdir()
    (selected / "a.yml").write_bytes(b"orig")
    sibling.write_bytes(b"orig")
    patches = [FilePatch(path="sibling.yml", original=b"orig", patched=b"new", diff="d")]
    written, failed = _write_patches(tmp_path, patches, [str(selected)])
    assert written == 0
    assert failed is True
    assert "outside selected targets" in capsys.readouterr().err
    assert sibling.read_bytes() == b"orig"


def test_format_apply_exits_error_on_write_failure(tmp_path: Path) -> None:
    """Format --apply exits with error when any requested write is skipped.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli._exit_codes import EXIT_ERROR
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_bytes(b"orig")
    resp = engine_pb2.FormatResponse(
        diffs=[
            FileDiff(path="site.yml", original=b"orig", formatted=b"new", diff="d"),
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


def test_emit_json_uses_written_count(capsys: pytest.CaptureFixture[str]) -> None:
    """_emit_json prefers explicit written count over patch length.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _emit_json

    patches = [
        FilePatch(path="a.yml", original=b"o", patched=b"n", diff="D1"),
        FilePatch(path="b.yml", original=b"o", patched=b"n", diff="D2"),
    ]
    _emit_json([], patches, None, 1)
    assert json.loads(capsys.readouterr().out)["files_updated"] == 1
    _emit_json([], patches, None)
    assert json.loads(capsys.readouterr().out)["files_updated"] == 2


def test_remediate_json_files_updated_reflects_written(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """End-to-end JSON files_updated reflects actually written files.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = [
        FilePatch(path="a.yml", original=b"o", patched=b"n", diff="D1"),
        FilePatch(path="b.yml", original=b"o", patched=b"n", diff="D2"),
    ]
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, _mk_event("closed")]

    def _chunks(*args: object, **kwargs: object) -> Iterator[ScanChunk]:
        """Return one upload chunk.

        Args:
            *args: Positional chunk args.
            **kwargs: Chunk keyword args.

        Returns:
            Iterator with a single ScanChunk.
        """
        return iter([_scan_chunk()])

    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_chunks),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        patch(
            "apme_engine.cli.remediate._safe_write",
            side_effect=[True, OSError("denied")],
        ),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), json=True, show_suppressed=True))
    assert exc.value.code == EXIT_ERROR
    payload = json.loads(capsys.readouterr().out)
    assert payload["files_updated"] == 1


def test_check_producer_error_exits(tmp_path: Path) -> None:
    """Check upload producer failure exits EXIT_ERROR without hang (finding #3).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")

    def _failing_chunks(*args: object, **kwargs: object) -> Iterator[ScanChunk]:
        yield _scan_chunk()
        raise RuntimeError("disk-gone")

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = []
    with (
        patch(
            "apme_engine.cli.check.yield_scan_chunks",
            side_effect=_failing_chunks,
        ),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR
    channel.close.assert_called_once()


def test_check_multi_target_plumbing_forwards_list(tmp_path: Path) -> None:
    """Check executes multi-target list through chunking (finding #5).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "x.yml").write_text("- hosts: all\n", encoding="utf-8")
    (dir_b / "y.yml").write_text("- hosts: all\n", encoding="utf-8")
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    closed = _mk_event("closed")
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, closed]
    with (
        patch(
            "apme_engine.cli.check.yield_scan_chunks",
            return_value=iter([_scan_chunk()]),
        ) as y,
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns([str(dir_a), str(dir_b)], show_suppressed=True))
        assert y.call_count == 1
        forwarded = y.call_args.args[0] if y.call_args.args else y.call_args.kwargs.get("target_path")
        assert forwarded is not None
        assert list(forwarded) == [str(dir_a), str(dir_b)]


def test_remediate_multi_target_plumbing_confines_writes(tmp_path: Path) -> None:
    """Remediate multi-target list reaches chunking and write confinement (finding #5).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "x.yml").write_text("- hosts: all\n", encoding="utf-8")
    (dir_b / "y.yml").write_text("- hosts: all\n", encoding="utf-8")
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, _mk_event("closed")]
    with (
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            return_value=iter([_scan_chunk()]),
        ) as y,
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_remediate(_rem_args([str(dir_a), str(dir_b)]))
        assert y.call_count >= 1
        forwarded = y.call_args.args[0] if y.call_args.args else None
        assert forwarded is not None and list(forwarded) == [str(dir_a), str(dir_b)]


def test_format_multi_target_plumbing_forwards_list(tmp_path: Path) -> None:
    """Format multi-target list reaches chunking (finding #5).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "x.yml").write_text("a: 1\n", encoding="utf-8")
    (dir_b / "y.yml").write_text("a: 1\n", encoding="utf-8")
    resp = MagicMock()
    resp.logs = []
    resp.diffs = []
    channel = MagicMock()
    with (
        patch(
            "apme_engine.cli.format_cmd.yield_scan_chunks",
            return_value=iter([_scan_chunk()]),
        ) as y,
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns([str(dir_a), str(dir_b)]))
        assert y.call_count == 1
        forwarded = y.call_args.args[0] if y.call_args.args else None
        assert forwarded is not None and list(forwarded) == [str(dir_a), str(dir_b)]


def test_format_stream_not_found_exits_error(tmp_path: Path) -> None:
    """FileNotFoundError from FormatStream exits EXIT_ERROR (finding #7).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    channel = MagicMock()
    with (
        patch(
            "apme_engine.cli.format_cmd.yield_scan_chunks",
            return_value=iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.side_effect = FileNotFoundError("gone")
        run_format(_format_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR
    channel.close.assert_called_once()


def test_format_safe_write_oserror_returns_false(tmp_path: Path) -> None:
    """_safe_write OSError on read/write returns False (finding #11).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import _safe_write

    target = tmp_path / "site.yml"
    target.write_bytes(b"orig")
    with patch("pathlib.Path.read_bytes", side_effect=OSError("denied")):
        assert _safe_write(target, b"orig", b"new") is False
    with patch("pathlib.Path.write_bytes", side_effect=OSError("denied")):
        assert _safe_write(target, b"orig", b"new") is False


def test_format_apply_in_scope_stale_counts_and_exits(tmp_path: Path) -> None:
    """In-scope stale file is skipped by _safe_write, counted, exits error (finding #11).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.format_cmd import run_format

    target = tmp_path / "site.yml"
    target.write_bytes(b"changed")
    resp = engine_pb2.FormatResponse(
        diffs=[
            FileDiff(path="site.yml", original=b"orig", formatted=b"new", diff="d"),
        ],
        logs=[],
    )
    channel = MagicMock()
    with (
        patch(
            "apme_engine.cli.format_cmd.yield_scan_chunks",
            return_value=iter([_scan_chunk()]),
        ),
        patch("apme_engine.cli.format_cmd.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.format_cmd.engine_pb2_grpc.EngineStub") as stub_cls,
        pytest.raises(SystemExit) as exc,
    ):
        stub_cls.return_value.FormatStream.return_value = resp
        run_format(_format_args_ns(str(tmp_path), apply=True))
    assert exc.value.code == EXIT_ERROR
    assert target.read_bytes() == b"changed"
