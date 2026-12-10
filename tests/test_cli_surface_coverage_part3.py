"""Unit tests for CLI surface coverage: check, remediate, format, suppress, output."""

from __future__ import annotations

import argparse
import itertools
import json
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import grpc
import pytest

from apme.v1.engine_pb2 import (
    FileDiff,
    FilePatch,
    FixReport,
    ScanChunk,
    Tier1Summary,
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


def test_remediate_deadline_exceeded_never_retries(tmp_path: Path) -> None:
    """DEADLINE_EXCEEDED never retries (server budget or user timeout).

    With ``stream_timeout=None`` a DEADLINE_EXCEEDED is the server
    adaptive budget expiring — retrying would re-run the whole scan and
    double load. Only UNAVAILABLE is retried.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    for timeout in (None, 5):
        channel = MagicMock()
        stub = MagicMock()
        stub.FixSession.side_effect = _FakeRpcError(grpc.StatusCode.DEADLINE_EXCEEDED, "slow")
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
            patch("apme_engine.cli.remediate.time.sleep") as slp,
            pytest.raises(SystemExit) as exc,
        ):
            run_remediate(_rem_args(str(tmp_path), timeout=timeout))
        assert exc.value.code == EXIT_ERROR
        slp.assert_not_called()
        assert stub.FixSession.call_count == 1


def test_remediate_user_deadline_no_retry(tmp_path: Path) -> None:
    """DEADLINE_EXCEEDED with user --timeout does not retry.

    Kept as an alias for the never-retry behavior: DEADLINE_EXCEEDED is
    never retried regardless of ``--timeout`` (see
    ``test_remediate_deadline_exceeded_never_retries``).

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _FakeRpcError(grpc.StatusCode.DEADLINE_EXCEEDED, "slow")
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
        patch("apme_engine.cli.remediate.time.sleep") as slp,
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), timeout=5))
    assert exc.value.code == EXIT_ERROR
    slp.assert_not_called()


def test_remediate_producer_error_exits(tmp_path: Path) -> None:
    """Upload producer failure exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = []
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=RuntimeError("disk-gone")),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path)))
    assert exc.value.code == EXIT_ERROR


def _drain_with_deadline(cmd_iter: Iterable[object], timeout: float = 5.0) -> None:
    """Drain the request stream, failing if the EOF sentinel never arrives.

    The upload worker enqueues a ``None`` sentinel when it finishes or
    fails; a regression that drops the sentinel after an error would
    otherwise block this drain forever inside ``queue.get()`` and stall
    the suite until the CI job timeout. Draining on a helper thread
    with a join deadline turns that regression into a named failure
    while keeping the EOF check on the passing path.

    Args:
        cmd_iter: Command iterator from run_remediate.
        timeout: Seconds to wait for the EOF sentinel.

    Raises:
        pytest.fail.Failed: If the EOF sentinel does not arrive in time.
    """  # noqa: DOC502 -- pytest.fail() raises dynamically; no raise statement

    def _consume() -> None:
        for _ in cmd_iter:
            pass

    worker = threading.Thread(target=_consume, daemon=True)
    worker.start()
    worker.join(timeout=timeout)
    if worker.is_alive():
        pytest.fail(f"upload worker did not send the EOF sentinel within {timeout}s")


def test_remediate_producer_error_wins_over_result(tmp_path: Path) -> None:
    """Mid-upload producer death fails even when the server yields a result.

    A partial upload must never silently pass: the producer error takes
    precedence over an arrived result.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    def _flaky_chunks(*a: object, **k: object) -> Iterator[ScanChunk]:
        """Yield one chunk, then fail like a mid-upload disk error.

        Args:
            *a: Positional args ignored (mirrors yield_scan_chunks).
            **k: Keyword args ignored (mirrors yield_scan_chunks).

        Yields:
            ScanChunk: A single upload chunk before failing.

        Raises:
            RuntimeError: Simulated mid-upload disk failure.
        """
        yield _scan_chunk("scan-prior")
        raise RuntimeError("mid-upload boom")

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []

    def _result_after_producer_death(cmd_iter: Iterable[object], timeout: object = None) -> Iterator[MagicMock]:
        """Drain the upload before yielding the synthetic server result.

        The producer's injected failure enqueues the terminating
        sentinel, so consuming the request stream to its end records
        the error before the result becomes observable: the producer
        error then wins deterministically regardless of thread
        scheduling. (A full drain is only safe here because this
        producer fails; a clean producer emits no sentinel, see
        ``_drain_and_result`` further down.)

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout (ignored by the stub).

        Yields:
            MagicMock: The buffered result and closed events.
        """
        _drain_with_deadline(cmd_iter)
        yield result
        yield _mk_event("closed")

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _result_after_producer_death
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_flaky_chunks),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
    assert exc.value.code == EXIT_ERROR


def test_remediate_producer_error_writes_nothing(tmp_path: Path) -> None:
    """A producer failure leaves disk untouched even with server patches.

    Patches stay buffered until the producer is verified clean, so a
    partial upload that still yields a result must not mutate files.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    target_file = tmp_path / "site.yml"
    target_file.write_bytes(b"orig")

    def _flaky_chunks(*a: object, **k: object) -> Iterator[ScanChunk]:
        """Yield one chunk, then fail like a mid-upload disk error.

        Args:
            *a: Positional args ignored (mirrors yield_scan_chunks).
            **k: Keyword args ignored (mirrors yield_scan_chunks).

        Yields:
            ScanChunk: A single upload chunk before failing.

        Raises:
            RuntimeError: Simulated mid-upload disk failure.
        """
        yield _scan_chunk("scan-flaky")
        raise RuntimeError("mid-upload boom")

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = [
        FilePatch(path="site.yml", original=b"orig", patched=b"new", diff="d", applied_rules=["L001"]),
    ]

    def _result_after_producer_death(cmd_iter: Iterable[object], timeout: object = None) -> Iterator[MagicMock]:
        """Drain the upload before yielding the synthetic server result.

        The producer's injected failure enqueues the terminating
        sentinel, so consuming the request stream to its end records
        the error before the result becomes observable: the producer
        error then wins deterministically regardless of thread
        scheduling, and the buffered patches are provably never
        written. (A full drain is only safe here because this producer
        fails; a clean producer emits no sentinel, see
        ``_drain_and_result`` further down.)

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout (ignored by the stub).

        Yields:
            MagicMock: The buffered result and closed events.
        """
        _drain_with_deadline(cmd_iter)
        yield result
        yield _mk_event("closed")

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _result_after_producer_death
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_flaky_chunks),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
    assert exc.value.code == EXIT_ERROR
    assert target_file.read_bytes() == b"orig"


def test_remediate_result_before_producer_error_writes_nothing(tmp_path: Path) -> None:
    """A result observed before the producer fails still writes nothing.

    Patches stay buffered until the producer is proven clean, even when
    the server result arrives while the upload is still in flight: a
    regression that writes from the result handler as soon as
    ``producer_errors`` is empty must be caught here, not only in the
    error-first ordering.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    target_file = tmp_path / "site.yml"
    target_file.write_bytes(b"orig")

    producer_go = threading.Event()
    gate_released: dict[str, bool] = {}

    def _gated_chunks(*a: object, **k: object) -> Iterator[ScanChunk]:
        """Yield one chunk, then fail only once the result was observed.

        Args:
            *a: Positional args ignored (mirrors yield_scan_chunks).
            **k: Keyword args ignored (mirrors yield_scan_chunks).

        Yields:
            ScanChunk: A single upload chunk before failing.

        Raises:
            RuntimeError: Simulated mid-upload disk failure, gated on
                the stub having already delivered the result.
        """
        yield _scan_chunk("scan-gated")
        # Record the outcome: a timed-out gate means the producer error
        # arrived before the CLI observed the result, so the result-first
        # ordering was never exercised and the test must not pass
        # vacuously. (An assertion raised here would only surface as the
        # producer error the test already expects.)
        gate_released["ok"] = producer_go.wait(timeout=10)
        raise RuntimeError("late producer boom")

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = [
        FilePatch(path="site.yml", original=b"orig", patched=b"new", diff="d", applied_rules=["L001"]),
    ]

    def _result_first_then_drain(cmd_iter: Iterable[object], timeout: object = None) -> Iterator[MagicMock]:
        """Deliver the result while the producer is still blocked.

        The result is yielded before the upload is released, so the CLI
        observably processes it with ``producer_errors`` still empty;
        the producer is then allowed to fail and the stream is drained
        to its terminating sentinel before the stream closes.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout (ignored by the stub).

        Yields:
            MagicMock: The buffered result and closed events.
        """
        yield result
        producer_go.set()
        _drain_with_deadline(cmd_iter)
        yield _mk_event("closed")

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _result_first_then_drain
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.remediate.yield_scan_chunks", side_effect=_gated_chunks),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
    assert exc.value.code == EXIT_ERROR
    assert target_file.read_bytes() == b"orig"
    # The gate must have been released by the stub after the CLI handled
    # the result; otherwise the error arrived first and the result-first
    # ordering was never actually exercised.
    assert gate_released.get("ok") is True


def test_remediate_post_result_transport_drop_uses_result(tmp_path: Path) -> None:
    """A transport drop after a result keeps the buffered result.

    The run completes on the success path instead of discarding the
    received result with an error exit.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []

    def _drop_after_result(cmd_iter: Iterable[object], timeout: object = None) -> Iterator[MagicMock]:
        """Yield a result, then fail like a post-result transport drop.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout.

        Yields:
            MagicMock: The buffered result event before failing.

        Raises:
            _FakeRpcError: UNAVAILABLE transport drop after the result.
        """
        yield result
        raise _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "drop")

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _drop_after_result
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
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))


def test_remediate_retry_logs_prior_scan_id_and_attempt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Retry log carries the failed attempt's scan_id and attempt number.

    Two server-side scan rows result from one CLI invocation; the log
    must attribute the retry to the prior row. Each attempt mints a fresh
    scan_id, so the two attempts must differ.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    calls: list[int] = []
    minted: list[str] = []

    def _fresh_chunks(*a: object, **k: object) -> Iterator[ScanChunk]:
        """Mint a fresh scan_id per attempt, mirroring yield_scan_chunks.

        Args:
            *a: Positional args ignored (mirrors yield_scan_chunks).
            **k: Keyword args ignored (mirrors yield_scan_chunks).

        Returns:
            Iterator with a single chunk carrying the fresh scan_id.
        """
        sid = f"scan-prior-{len(minted) + 1}"
        minted.append(sid)
        return iter([_scan_chunk(sid)])

    def _blip(cmd_iter: Iterable[object], timeout: object = None) -> list[MagicMock]:
        """Drain one upload (pinning the attempt scan_id), then fail transiently.

        First call drains a single upload command so the producer has
        recorded the attempt scan_id, then raises; the second call
        returns the success events.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout.

        Returns:
            Success events on the retry call.

        Raises:
            _FakeRpcError: UNAVAILABLE transport blip before any result.
        """
        if not calls:
            calls.append(1)
            list(itertools.islice(cmd_iter, 1))
            raise _FakeRpcError(grpc.StatusCode.UNAVAILABLE, "blip")
        return events2

    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    events2 = [result, _mk_event("closed")]
    channel1 = MagicMock()
    channel2 = MagicMock()
    stub = MagicMock()
    stub.FixSession.side_effect = _blip
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=_fresh_chunks,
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
    assert minted == ["scan-prior-1", "scan-prior-2"]
    assert minted[0] != minted[1]
    err = capsys.readouterr().err
    assert minted[0] in err
    assert "attempt 1" in err
    assert "retrying session once" in err


def test_remediate_no_result_exits(tmp_path: Path) -> None:
    """Stream ending without result exits with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [_mk_event("created"), _mk_event("closed")]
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


def test_remediate_json_and_violations_exit(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """JSON mode emits structured output and exits 1 on remaining violations.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    result = _mk_event("result")
    result.result.remaining_violations = [object()]
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, _mk_event("closed")]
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
        patch(
            "apme_engine.cli.remediate.violation_proto_to_dict",
            return_value={"rule_id": "L001", "remediation_class": "ai-candidate", "file": "a.yml", "line": 1},
        ),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), json=True, show_suppressed=True))
    assert exc.value.code == EXIT_VIOLATIONS
    doc = json.loads(capsys.readouterr().out)
    assert doc["count"] == 1
    assert "remediation_summary" in doc


def test_remediate_text_counts_and_suppressed_hint(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Text mode reports AI/manual counts and suppressed hint, then exits 1.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli._suppressions import SuppressionResult
    from apme_engine.cli.remediate import run_remediate

    result = _mk_event("result")
    result.result.remaining_violations = [object(), object()]
    result.result.patches = []
    channel = MagicMock()
    stub = MagicMock()
    stub.FixSession.return_value = [result, _mk_event("closed")]
    active = [
        {"rule_id": "L001", "remediation_class": "ai-candidate"},
        {"rule_id": "L002", "remediation_class": "manual-review"},
    ]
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
        patch("apme_engine.cli.remediate.violation_proto_to_dict", side_effect=active),
        patch("apme_engine.cli.remediate.load_suppressions", return_value=[]),
        patch(
            "apme_engine.cli.remediate.apply_suppressions",
            return_value=SuppressionResult(active=active, suppressed=[{"rule_id": "L003"}]),  # type: ignore[arg-type]
        ),
        pytest.raises(SystemExit) as exc,
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=False))
    assert exc.value.code == EXIT_VIOLATIONS
    err = capsys.readouterr().err
    assert "Tier 2" in err
    assert "Tier 3" in err
    assert "suppressed" in err


def test_emit_json_writes_structured_output(capsys: pytest.CaptureFixture[str]) -> None:
    """_emit_json deduplicates, sorts, counts, and prints diffs.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _emit_json

    violations = [
        {"rule_id": "L002", "file": "b.yml", "line": 2, "remediation_class": "manual-review"},
        {"rule_id": "L001", "file": "a.yml", "line": 1, "remediation_class": "ai-candidate"},
        {"rule_id": "L001", "file": "a.yml", "line": 1, "remediation_class": "ai-candidate"},
    ]
    patches = [
        FilePatch(path="a.yml", original=b"o", patched=b"n", diff="D1", applied_rules=["L001"]),
        FilePatch(path="b.yml", original=b"o", patched=b"n", diff="", applied_rules=[]),
    ]
    _emit_json(violations, patches, FixReport(fixed=2))  # type: ignore[arg-type]
    doc = json.loads(capsys.readouterr().out)
    assert doc["count"] == 2
    assert doc["remediation_summary"]["auto_fixable"] == 2
    assert doc["diffs"] == [{"path": "a.yml", "diff": "D1"}]
    assert doc["files_updated"] == 2


def test_emit_json_no_report(capsys: pytest.CaptureFixture[str]) -> None:
    """_emit_json with None report reports zero auto-fixable.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _emit_json

    _emit_json([], [], None)
    doc = json.loads(capsys.readouterr().out)
    assert doc["count"] == 0
    assert doc["remediation_summary"]["auto_fixable"] == 0


def test_render_tier1_full(capsys: pytest.CaptureFixture[str]) -> None:
    """_render_tier1 covers format diffs, idempotency warning, oscillation, applied.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _render_tier1

    summary = Tier1Summary(
        format_diffs=[FileDiff(path="a.yml", original=b"o", formatted=b"n", diff="d")],
        applied_patches=[FilePatch(path="a.yml", original=b"o", patched=b"n", diff="d")],
        idempotency_ok=False,
        report=FixReport(passes=2, fixed=1, remaining_ai=1, remaining_manual=1, oscillation_detected=True),
    )
    _render_tier1(summary)
    err = capsys.readouterr().err
    assert "Formatted 1" in err
    assert "idempotent" in err
    assert "oscillation" in err
    assert "Tier 1 patch" in err


def test_render_tier1_empty(capsys: pytest.CaptureFixture[str]) -> None:
    """Unset report field produces no remediation line.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _render_tier1

    _render_tier1(Tier1Summary(idempotency_ok=True))
    err = capsys.readouterr().err
    assert "Remediation:" not in err
    assert "Formatted" not in err
    assert "idempotent" not in err
    assert "Applied" not in err


def test_render_tier1_no_report_object(capsys: pytest.CaptureFixture[str]) -> None:
    """Falsy report attribute skips the remediation line.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _render_tier1

    summary = MagicMock()
    summary.format_diffs = []
    summary.applied_patches = []
    summary.idempotency_ok = True
    summary.report = None
    _render_tier1(summary)
    assert capsys.readouterr().err == ""


def test_interactive_review_all_branches(capsys: pytest.CaptureFixture[str]) -> None:
    """Review loop covers y/n/a/s/q answers.

    Args:
        capsys: Pytest capture fixture.
    """
    from apme.v1.engine_pb2 import Proposal
    from apme_engine.cli.remediate import _interactive_review

    proposals = [
        Proposal(
            id="p1",
            rule_id="L001",
            file="a.yml",
            line_start=1,
            line_end=2,
            confidence=0.9,
            explanation="e",
            diff_hunk="d",
        ),
        Proposal(id="p2", rule_id="L002", file="b.yml", line_start=3, line_end=4),
        Proposal(id="p3", rule_id="L003", file="c.yml", line_start=5, line_end=6),
        Proposal(id="p4", rule_id="L004", file="d.yml", line_start=7, line_end=8),
        Proposal(id="p5", rule_id="L005", file="e.yml", line_start=9, line_end=10),
    ]
    with patch("apme_engine.cli.remediate._prompt_ynasq", side_effect=["y", "n", "s", "y", "q"]):
        approved = _interactive_review(proposals)
    assert approved == ["p1"]


def test_interactive_review_accept_all_and_quit() -> None:
    """'a' accepts the remainder; 'q' aborts the loop."""
    from apme.v1.engine_pb2 import Proposal
    from apme_engine.cli.remediate import _interactive_review

    proposals = [
        Proposal(id="p1", rule_id="L001", file="a.yml", line_start=1, line_end=2),
        Proposal(id="p2", rule_id="L002", file="b.yml", line_start=3, line_end=4),
    ]
    with patch("apme_engine.cli.remediate._prompt_ynasq", side_effect=["a"]):
        assert _interactive_review(proposals) == ["p1", "p2"]
    with patch("apme_engine.cli.remediate._prompt_ynasq", side_effect=["q"]):
        assert _interactive_review(proposals) == []


def test_prompt_ynasq_variants() -> None:
    """_prompt_ynasq maps yes/no/accept/skip/quit and reprompts invalid."""
    from apme_engine.cli.remediate import _prompt_ynasq

    with patch("builtins.input", return_value="yes"):
        assert _prompt_ynasq() == "y"
    with patch("builtins.input", return_value="NO"):
        assert _prompt_ynasq() == "n"
    with patch("builtins.input", return_value="accept"):
        assert _prompt_ynasq() == "a"
    with patch("builtins.input", return_value="skip"):
        assert _prompt_ynasq() == "s"
    with patch("builtins.input", return_value="quit"):
        assert _prompt_ynasq() == "q"
    with patch("builtins.input", side_effect=["bogus", "y"]):
        assert _prompt_ynasq() == "y"
    with patch("builtins.input", side_effect=EOFError):
        assert _prompt_ynasq() == "q"
    with patch("builtins.input", side_effect=KeyboardInterrupt):
        assert _prompt_ynasq() == "q"


def test_write_patches_dir_and_file_targets(tmp_path: Path) -> None:
    """_write_patches writes via base dir join and rejects escaping paths.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import _write_patches

    dfile = tmp_path / "play.yml"
    dfile.write_bytes(b"orig")
    patches = [FilePatch(path="play.yml", original=b"orig", patched=b"new", diff="d", applied_rules=["L001"])]
    targets = [str(tmp_path)]
    _write_patches(tmp_path, patches, targets)
    assert dfile.read_bytes() == b"new"
    solo = tmp_path / "solo.yml"
    solo.write_bytes(b"o2")
    _write_patches(tmp_path, [FilePatch(path="solo.yml", original=b"o2", patched=b"n2", diff="d")], targets)
    assert solo.read_bytes() == b"n2"
    written, failed = _write_patches(
        tmp_path,
        [FilePatch(path="../escape.yml", original=b"x", patched=b"y", diff="d")],
        targets,
    )
    assert written == 0
    assert failed is True


def test_write_patches_oserror_skips(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """OSError from _safe_write is reported and skipped.

    Args:
        tmp_path: Temporary directory fixture.
        capsys: Pytest capture fixture.
    """
    from apme_engine.cli.remediate import _write_patches

    patches = [FilePatch(path="x.yml", original=b"o", patched=b"n", diff="d")]
    with patch("apme_engine.cli.remediate._safe_write", side_effect=OSError("denied")):
        written, failed = _write_patches(tmp_path, patches, [str(tmp_path)])
    assert written == 0
    assert failed is True
    assert "WARNING: skipping" in capsys.readouterr().err


def test_rem_safe_write_match_and_skip(tmp_path: Path) -> None:
    """_safe_write writes on match and skips when modified.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import _safe_write

    p = tmp_path / "w.yml"
    p.write_bytes(b"orig")
    assert _safe_write(p, b"orig", b"new") is True
    assert p.read_bytes() == b"new"
    assert _safe_write(p, b"stale", b"other") is False
    assert p.read_bytes() == b"new"


def test_check_chunk_not_found_exits(tmp_path: Path) -> None:
    """Missing target chunks exit check with EXIT_ERROR.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", side_effect=FileNotFoundError("gone")),
        pytest.raises(SystemExit) as exc,
    ):
        run_check(_check_args_ns(str(target)))
    assert exc.value.code == EXIT_ERROR


def test_check_missing_target_prevalidates_exits(tmp_path: Path) -> None:
    """Nonexistent check targets exit before any engine contact.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    missing = tmp_path / "nope.yml"
    with pytest.raises(SystemExit) as exc:
        run_check(_check_args_ns(str(missing)))
    assert exc.value.code == EXIT_ERROR


def test_check_two_chunks_and_draining_stub(tmp_path: Path) -> None:
    """Two upload chunks cover first and subsequent producer iterations.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.check import run_check

    target = tmp_path / "site.yml"
    target.write_text("a: 1\n", encoding="utf-8")
    c1 = _scan_chunk("s1")
    c2 = _scan_chunk("s2")
    channel = MagicMock()
    stub = MagicMock()
    result = _mk_event("result")
    result.result.remaining_violations = []
    result.result.patches = []
    # NOTE: the stub intentionally does not drain cmd_iter. Draining here would
    # deadlock because check's producer never emits the None sentinel; the
    # sentinel is only queued in the finally block after FixSession returns.
    stub.FixSession.return_value = [result, _mk_event("closed")]
    with (
        patch("apme_engine.cli.check.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.check.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.check.load_rule_configs_from_project", return_value=[]),
        patch("apme_engine.cli.check.yield_scan_chunks", return_value=iter([c1, c2])),
        patch("apme_engine.cli.check.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.check.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_check(_check_args_ns(str(target), show_suppressed=True))


def test_remediate_two_chunks_and_draining_stub(tmp_path: Path) -> None:
    """Two scan chunks and a draining stub cover first/non-first upload paths.

    Args:
        tmp_path: Temporary directory fixture.
    """
    from apme_engine.cli.remediate import run_remediate

    c1 = _scan_chunk("s1")
    c2 = _scan_chunk("s2")
    channel = MagicMock()
    stub = MagicMock()

    def _drain_and_result(cmd_iter: Iterable[object], timeout: object = None) -> list[MagicMock]:
        """Drain uploads then emit an empty result.

        Only the two upload chunks are consumed: the producer no longer
        emits a terminating None on success, so a full ``list(cmd_iter)``
        would block forever waiting for the teardown sentinel.

        Args:
            cmd_iter: Command iterator from run_remediate.
            timeout: Stream timeout.

        Returns:
            Event list with result and close.

        """
        drained = list(itertools.islice(cmd_iter, 2))
        assert len(drained) >= 2
        result = _mk_event("result")
        result.result.remaining_violations = []
        result.result.patches = []
        return [result, _mk_event("closed")]

    stub.FixSession.side_effect = _drain_and_result
    with (
        patch("apme_engine.cli.remediate.discover_project_root", return_value=tmp_path),
        patch("apme_engine.cli.remediate.derive_session_id", return_value="s"),
        patch("apme_engine.cli.remediate.discover_galaxy_servers", return_value=[]),
        patch("apme_engine.cli.remediate.load_rule_configs_from_project", return_value=[]),
        patch(
            "apme_engine.cli.remediate.yield_scan_chunks",
            side_effect=lambda *a, **k: iter([c1, c2]),
        ),
        patch("apme_engine.cli.remediate.resolve_engine", return_value=(channel, "addr")),
        patch("apme_engine.cli.remediate.engine_pb2_grpc.EngineStub", return_value=stub),
    ):
        run_remediate(_rem_args(str(tmp_path), show_suppressed=True))
