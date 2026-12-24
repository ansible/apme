"""Validator failures must be visible without turning clean scans into failures."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from apme.v1.common_pb2 import ProgressUpdate, ValidatorDiagnostics
from apme.v1.engine_pb2 import RuleConfig
from apme.v1.validate_pb2 import ValidateRequest
from apme_engine.daemon import engine_scan
from apme_engine.daemon.engine_scan import (
    RequiredValidatorDependencyError,
    _fan_out_validators,
    _ValidatorResult,
)
from apme_engine.daemon.engine_server import EngineServicer
from apme_engine.daemon.session import SessionState
from apme_engine.daemon.session_approval import _extend_with_unattached, _reconcile_after_approval
from apme_engine.daemon.validator_errors import PUBLIC_VALIDATOR_ERROR, RULE_VALIDATOR_FAILURE, infra_violation
from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
from apme_engine.infra_violation import assessment_scope
from apme_engine.remediation.graph_engine import GraphFixReport, GraphRemediationEngine, RescanResult
from apme_engine.violation_identity import deduplicate_violations


def _configure_validators(monkeypatch: pytest.MonkeyPatch, *, include_optional: bool = False) -> None:
    """Configure required validator endpoints and optionally Gitleaks.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        include_optional: Whether to configure the optional Gitleaks endpoint.
    """
    for var in engine_scan.VALIDATOR_ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    for name in ("native", "opa", "ansible"):
        monkeypatch.setenv(engine_scan.VALIDATOR_ENV_VARS[name], name)
    if include_optional:
        monkeypatch.setenv(engine_scan.VALIDATOR_ENV_VARS["gitleaks"], "gitleaks")


async def _fan_out(
    scan_id: str,
) -> tuple[list[ViolationDict], list[ValidatorDiagnostics], list[list[ProgressUpdate]], float]:
    """Run validator fan-out with a minimal request.

    Args:
        scan_id: Scan identifier for correlation.

    Returns:
        The fan-out result tuple.
    """
    return await _fan_out_validators(
        validate_request=ValidateRequest(request_id=scan_id),
        files=[],
        ansible_context_files=[],
        skip_validators=frozenset(),
        progress_callback=None,
        scan_id=scan_id,
    )


async def test_required_validator_rpc_failure_aborts_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    """A required validator RPC failure aborts the scan instead of returning clean.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Return an RPC error from the required Native validator.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An error result for Native, empty results for the other validators.
        """
        if address == "native":
            return _ValidatorResult(error="connection refused")
        return _ValidatorResult()

    with (
        patch.object(engine_scan, "_call_validator", side_effect=dispatch),
        pytest.raises(RequiredValidatorDependencyError, match="native RPC failed"),
    ):
        await _fan_out("required-rpc-failure")


async def test_optional_validator_rpc_failure_surfaces_infra_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An optional validator RPC failure is visible as R902 without aborting.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch, include_optional=True)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Return an RPC error from the optional Gitleaks validator.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An error result for Gitleaks, empty results for the other validators.
        """
        if address == "gitleaks":
            return _ValidatorResult(error="internal connection detail")
        return _ValidatorResult()

    with patch.object(engine_scan, "_call_validator", side_effect=dispatch):
        violations, diagnostics, logs, _elapsed = await _fan_out("optional-rpc-failure")

    assert len(violations) == 1
    assert violations[0]["rule_id"] == RULE_VALIDATOR_FAILURE
    assert violations[0]["source"] == "gitleaks"
    assert "internal connection detail" not in str(violations[0]["message"])
    assert diagnostics == []
    assert logs == []


async def test_optional_validator_exception_surfaces_infra_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An optional validator exception is visible as R902 without aborting.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch, include_optional=True)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Raise from the optional Gitleaks validator.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An empty result for unaffected validators.

        Raises:
            RuntimeError: For the optional Gitleaks validator.
        """
        if address == "gitleaks":
            raise RuntimeError("private scanner detail")
        return _ValidatorResult()

    progress: list[str] = []

    def record(_phase: str, message: str, _fraction: float, _level: int) -> None:
        """Record a client-visible progress message.

        Args:
            _phase: Progress phase.
            message: Progress text.
            _fraction: Completion fraction.
            _level: Progress verbosity level.
        """
        progress.append(message)

    with patch.object(engine_scan, "_call_validator", side_effect=dispatch):
        violations, _diagnostics, _logs, _elapsed = await _fan_out_validators(
            validate_request=ValidateRequest(request_id="optional-exception"),
            files=[],
            ansible_context_files=[],
            skip_validators=frozenset(),
            progress_callback=record,
            scan_id="optional-exception",
        )

    assert len(violations) == 1
    assert violations[0]["rule_id"] == RULE_VALIDATOR_FAILURE
    assert violations[0]["source"] == "gitleaks"
    assert "private scanner detail" not in str(violations[0]["message"])
    assert all("private scanner detail" not in message for message in progress)


async def test_successful_clean_scan_has_no_infra_violation(monkeypatch: pytest.MonkeyPatch) -> None:
    """A clean run from all validators remains a zero-finding scan.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch, include_optional=True)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Return empty successful results from every validator.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An empty successful validator result.
        """
        return _ValidatorResult()

    with patch.object(engine_scan, "_call_validator", side_effect=dispatch):
        violations, diagnostics, logs, _elapsed = await _fan_out("clean-scan")

    assert violations == []
    assert diagnostics == []
    assert logs == []


def test_multiple_optional_failures_survive_deduplication() -> None:
    """Distinct optional validator infrastructure failures are not collapsed."""
    violations = [
        infra_violation("gitleaks: failure", source="gitleaks"),
        infra_violation("dep_audit: failure", source="dep_audit"),
    ]
    deduplicated = deduplicate_violations(violations)
    assert len(deduplicated) == 2
    assert {v["source"] for v in deduplicated} == {"gitleaks", "dep_audit"}
    assert all(v["remediation_class"] == "manual-review" for v in deduplicated)


def test_same_validator_distinct_infra_failures_survive_deduplication() -> None:
    """Different collection failures from one validator remain distinct findings."""
    violations = [
        infra_violation(f"{PUBLIC_VALIDATOR_ERROR} (collection ns.one)", source="collection_health"),
        infra_violation(f"{PUBLIC_VALIDATOR_ERROR} (collection ns.two)", source="collection_health"),
    ]
    deduplicated = deduplicate_violations(violations)
    assert len(deduplicated) == 2
    assert {v["message"] for v in deduplicated} == {v["message"] for v in violations}


@pytest.mark.parametrize("failure_mode", ["error", "exception", "response"])  # type: ignore[untyped-decorator]
async def test_rescan_optional_validator_failure_surfaces_infra_violation(failure_mode: str) -> None:
    """Optional validator failures stay visible during remediation rescans.

    Args:
        failure_mode: Whether the validator returns an RPC error, raises, or
            returns a successful response carrying an R902 infrastructure finding.
    """
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    session = SessionState(session_id="rescan-optional")

    async def optional_result() -> _ValidatorResult:
        """Represent a failing optional validator call.

        Returns:
            An error result or a response carrying the validator's R902 finding.

        Raises:
            RuntimeError: For the exception mode.
        """
        if failure_mode == "exception":
            raise RuntimeError("private rescan detail")
        if failure_mode == "response":
            return _ValidatorResult(
                violations=[infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")],
            )
        return _ValidatorResult(error="private rescan error")

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return only a failing optional validator request.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            The scheduled optional call and its validator name.
        """
        return [optional_result()], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan",
            session=session,
            rule_configs=None,
        )
        result = await bridge(graph, frozenset({node.node_id}))

    assert result.violations == []
    assert len(result.infrastructure_violations) == 1
    assert result.infrastructure_violations[0]["rule_id"] == RULE_VALIDATOR_FAILURE
    assert result.infrastructure_violations[0]["source"] == "gitleaks"
    assert "private rescan" not in str(result.infrastructure_violations[0]["message"])


def test_unattached_merge_keeps_distinct_validator_infra_failures() -> None:
    """Run-level R902 findings from different validators both survive report merging."""
    session = SessionState(session_id="unattached-sources")
    session.unattached_violations = [
        infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks"),
        infra_violation(PUBLIC_VALIDATOR_ERROR, source="dep_audit"),
    ]
    remaining: list[ViolationDict] = []
    _extend_with_unattached(remaining, session)
    assert {v["source"] for v in remaining} == {"gitleaks", "dep_audit"}


async def test_optional_cancellation_is_not_converted_to_infra_violation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancellation of a validator task propagates instead of becoming a finding.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch, include_optional=True)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Cancel the optional Gitleaks validator call.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An empty result for unaffected validators.

        Raises:
            asyncio.CancelledError: For the optional Gitleaks validator.
        """
        if address == "gitleaks":
            raise asyncio.CancelledError
        return _ValidatorResult()

    with (
        patch.object(engine_scan, "_call_validator", side_effect=dispatch),
        pytest.raises(asyncio.CancelledError),
    ):
        await _fan_out("optional-cancel")


async def test_rescan_infra_failure_preserves_open_findings_and_report() -> None:
    """Rescan validator failure neither resolves findings nor disappears from report."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    secret: ViolationDict = {
        "rule_id": "SEC:aws-access-key-id",
        "severity": "critical",
        "message": "secret",
        "file": "play.yml",
        "line": 1,
        "path": node.node_id,
        "source": "gitleaks",
    }
    graph.register_violations([secret], 0)
    assert graph.apply_yaml(node.node_id, "- debug:\n    msg: changed\n")

    async def rescan(_graph: ContentGraph, _dirty: frozenset[str]) -> RescanResult:
        """Return only an optional-validator infrastructure failure.

        Args:
            _graph: Content graph being rescanned.
            _dirty: Dirty node IDs.

        Returns:
            Empty findings with a Gitleaks R902 failure.
        """
        return RescanResult(
            infrastructure_violations=[infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")],
        )

    engine = GraphRemediationEngine(registry=MagicMock(), graph=graph, rules=[], rescan_fn=rescan)
    await engine._rescan_and_record(graph, 1, resolve_fixed_by="deterministic")
    assert any(v["rule_id"] == "SEC:aws-access-key-id" for v in graph.query_violations(status="open"))
    report = engine._build_fix_report(graph, passes=1, interactive=False, oscillation=False, ai_proposals=[])
    assert any(
        v["rule_id"] == RULE_VALIDATOR_FAILURE and v.get("source") == "gitleaks" for v in report.remaining_violations
    )


async def test_rescan_bridge_response_infra_violation_keeps_findings_and_report() -> None:
    """A response-level R902 from an optional rescan preserves open findings."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    secret: ViolationDict = {
        "rule_id": "SEC:aws-access-key-id",
        "severity": "critical",
        "message": "secret",
        "file": "play.yml",
        "line": 1,
        "path": node.node_id,
        "source": "gitleaks",
    }
    graph.register_violations([secret], 0)
    assert graph.apply_yaml(node.node_id, "- debug:\n    msg: changed\n")
    session = SessionState(session_id="rescan-response")

    async def optional_result() -> _ValidatorResult:
        """Return a successful reply carrying only a Gitleaks R902 finding.

        Returns:
            Validator result whose R902 must be partitioned from findings.
        """
        return _ValidatorResult(
            violations=[infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")],
        )

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return only the Gitleaks rescan request.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled Gitleaks call and its validator name.
        """
        return [optional_result()], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-response",
            session=session,
            rule_configs=None,
        )
        engine = GraphRemediationEngine(registry=MagicMock(), graph=graph, rules=[], rescan_fn=bridge)
        await engine._rescan_and_record(graph, 1, resolve_fixed_by="deterministic")

    assert any(v["rule_id"] == "SEC:aws-access-key-id" for v in graph.query_violations(status="open"))
    report = engine._build_fix_report(graph, passes=1, interactive=False, oscillation=False, ai_proposals=[])
    assert any(
        v["rule_id"] == RULE_VALIDATOR_FAILURE and v.get("source") == "gitleaks" for v in report.remaining_violations
    )
    assert any(
        v["rule_id"] == RULE_VALIDATOR_FAILURE and v.get("source") == "gitleaks"
        for v in session.infrastructure_violations
    )

    _reconcile_after_approval(session, graph, set())
    assert session.report is not None
    assert any(
        v["rule_id"] == RULE_VALIDATOR_FAILURE and v.get("source") == "gitleaks" for v in session.remaining_manual
    )
    assert any(
        p.rule_id == RULE_VALIDATOR_FAILURE and p.source == "gitleaks" for p in session.report.remaining_violations
    )


def test_finalize_ai_gate_report_retains_rescan_infra_violations() -> None:
    """Gate 2 report assembly keeps retained rescan infrastructure failures."""
    session = SessionState(session_id="gate2-infra")
    session.infrastructure_violations = [infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")]
    graph = ContentGraph()
    servicer = EngineServicer()

    remaining = servicer._finalize_ai_gate_report(session, graph, GraphFixReport(passes=1))

    assert any(v["rule_id"] == RULE_VALIDATOR_FAILURE and v.get("source") == "gitleaks" for v in remaining)
    assert session.report is not None
    assert any(
        p.rule_id == RULE_VALIDATOR_FAILURE and p.source == "gitleaks" for p in session.report.remaining_violations
    )


async def test_optional_rescan_cancellation_propagates() -> None:
    """Cancellation of an optional validator rescan is not converted to R902."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    session = SessionState(session_id="rescan-cancel")

    async def cancelled() -> _ValidatorResult:
        """Cancel the optional validator call.

        Returns:
            Never returns.

        Raises:
            asyncio.CancelledError: Always, to simulate task cancellation.
        """
        raise asyncio.CancelledError

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return only the cancelling optional validator request.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled cancelling call and its validator name.
        """
        return [cancelled()], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-cancel",
            session=session,
            rule_configs=None,
        )
        with pytest.raises(asyncio.CancelledError):
            await bridge(graph, frozenset({node.node_id}))


async def test_rescan_failure_defers_only_failed_validator_source() -> None:
    """A Gitleaks outage does not keep unrelated Native findings from resolving."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    secret: ViolationDict = {
        "rule_id": "SEC:aws-access-key-id",
        "severity": "critical",
        "message": "secret",
        "file": "play.yml",
        "line": 1,
        "path": node.node_id,
        "source": "gitleaks",
    }
    native_finding: ViolationDict = {
        "rule_id": "L001",
        "severity": "low",
        "message": "native finding",
        "file": "play.yml",
        "line": 1,
        "path": node.node_id,
        "source": "native",
    }
    graph.register_violations([secret, native_finding], 0)
    assert graph.apply_yaml(node.node_id, "- debug:\n    msg: changed\n")

    async def rescan(_graph: ContentGraph, _dirty: frozenset[str]) -> RescanResult:
        """Return only a Gitleaks infrastructure failure.

        Args:
            _graph: Content graph being rescanned.
            _dirty: Dirty node IDs.

        Returns:
            Empty findings with a Gitleaks R902 failure.
        """
        return RescanResult(
            infrastructure_violations=[infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")],
        )

    engine = GraphRemediationEngine(registry=MagicMock(), graph=graph, rules=[], rescan_fn=rescan)
    await engine._rescan_and_record(graph, 1, resolve_fixed_by="deterministic")
    open_violations = graph.query_violations(status="open")
    fixed_violations = graph.query_violations(status="fixed")
    assert any(v["rule_id"] == "SEC:aws-access-key-id" for v in open_violations)
    assert any(v["rule_id"] == "L001" for v in fixed_violations)


async def test_disabled_infra_rule_config_does_not_hide_optional_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disabling R902 in rule configs cannot suppress an optional outage.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    _configure_validators(monkeypatch, include_optional=True)

    async def dispatch(address: str, request: ValidateRequest, **kwargs: object) -> _ValidatorResult:
        """Return an RPC error from the optional Gitleaks validator.

        Args:
            address: Validator endpoint label.
            request: Validate request.
            **kwargs: Per-validator transport options.

        Returns:
            An error result for Gitleaks, empty results for other validators.
        """
        if address == "gitleaks":
            return _ValidatorResult(error="connection refused")
        return _ValidatorResult()

    with patch.object(engine_scan, "_call_validator", side_effect=dispatch):
        violations, _diagnostics, _logs, _elapsed = await _fan_out("disabled-r902")

    filtered = engine_scan._apply_rule_configs(
        violations,
        [RuleConfig(rule_id=RULE_VALIDATOR_FAILURE, enabled=False)],
    )
    assert len(filtered) == 1
    assert filtered[0]["rule_id"] == RULE_VALIDATOR_FAILURE


async def test_rescan_success_clears_stale_infrastructure_failures() -> None:
    """A later successful rescan removes retained R902 from session and engine reports."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    session = SessionState(session_id="rescan-clear")
    outcomes = iter(
        [
            _ValidatorResult(
                violations=[infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")],
            ),
            _ValidatorResult(),
        ]
    )

    async def optional_result(result: _ValidatorResult) -> _ValidatorResult:
        """Return a predetermined optional validator result.

        Args:
            result: Validator result to return.

        Returns:
            The supplied result.
        """
        return result

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return the next predetermined Gitleaks rescan result.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled Gitleaks call and its validator name.
        """
        return [optional_result(next(outcomes))], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-clear",
            session=session,
            rule_configs=None,
        )
        engine = GraphRemediationEngine(registry=MagicMock(), graph=graph, rules=[], rescan_fn=bridge)
        assert graph.apply_yaml(node.node_id, "- debug:\n    msg: first\n")
        await engine._rescan_and_record(graph, 1)
        assert session.infrastructure_violations
        assert engine._infrastructure_violations

        assert graph.apply_yaml(node.node_id, "- debug:\n    msg: clean\n")
        await engine._rescan_and_record(graph, 2, resolve_fixed_by="deterministic")

    assert session.infrastructure_violations == []
    assert engine._infrastructure_violations == {}
    report = engine._build_fix_report(graph, passes=2, interactive=False, oscillation=False, ai_proposals=[])
    assert not any(v.get("rule_id") == RULE_VALIDATOR_FAILURE for v in report.remaining_violations)


async def test_partial_gitleaks_rescan_keeps_initial_full_failure() -> None:
    """A successful dirty-node rescan cannot clear an initial full-project failure."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    session = SessionState(session_id="rescan-partial-full")
    session.infrastructure_violations = [infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")]

    async def optional_result() -> _ValidatorResult:
        """Return a clean successful optional validator result.

        Returns:
            Empty successful validator result.
        """
        return _ValidatorResult()

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return only the Gitleaks rescan request.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled Gitleaks call and its validator name.
        """
        return [optional_result()], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-partial-full",
            session=session,
            rule_configs=None,
        )
        result = await bridge(graph, frozenset({node.node_id}))

    assert result.assessed_scopes == {"gitleaks": frozenset({node.node_id})}
    assert [v.get("source") for v in session.infrastructure_violations] == ["gitleaks"]
    assert assessment_scope(session.infrastructure_violations[0]) is None


async def test_partial_gitleaks_rescan_failure_does_not_narrow_full_scope() -> None:
    """A partial rescan failure preserves the full-project scope of an initial failure."""
    graph = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(node)
    session = SessionState(session_id="rescan-partial-failure")
    session.infrastructure_violations = [infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")]

    async def optional_result() -> _ValidatorResult:
        """Raise from the optional Gitleaks rescan.

        Returns:
            Never returns.

        Raises:
            RuntimeError: Always, to simulate a failed rescan.
        """
        raise RuntimeError("partial rescan failure")

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return only the failing Gitleaks rescan request.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled Gitleaks call and its validator name.
        """
        return [optional_result()], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-partial-failure",
            session=session,
            rule_configs=None,
        )
        result = await bridge(graph, frozenset({node.node_id}))

    assert result.assessed_scopes == {"gitleaks": frozenset({node.node_id})}
    assert len(session.infrastructure_violations) == 1
    assert assessment_scope(session.infrastructure_violations[0]) is None


async def test_graph_engine_keeps_broader_failure_until_scope_reassessed() -> None:
    """A partial successful rescan clears a retained rescan failure only when it covers it."""
    graph = ContentGraph()
    first = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    second = ContentNode(
        identity=NodeIdentity(path="play.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
        yaml_lines="- debug:\n",
    )
    graph.add_node(first)
    graph.add_node(second)
    session = SessionState(session_id="rescan-scoped-engine")
    outcomes = iter(
        [
            _ValidatorResult(error="private rescan error"),
            _ValidatorResult(),
            _ValidatorResult(),
        ]
    )

    async def optional_result(result: _ValidatorResult) -> _ValidatorResult:
        """Return a predetermined optional validator result.

        Args:
            result: Validator result to return.

        Returns:
            The supplied result.
        """
        return result

    async def fake_requests(**_kwargs: object) -> tuple[list[Awaitable[_ValidatorResult]], list[str]]:
        """Return the next predetermined Gitleaks rescan result.

        Args:
            **_kwargs: Rescan request inputs.

        Returns:
            Scheduled Gitleaks call and its validator name.
        """
        return [optional_result(next(outcomes))], ["gitleaks"]

    servicer = EngineServicer()
    with patch.object(EngineServicer, "_rescan_requests", side_effect=fake_requests):
        bridge = servicer._build_rescan_bridge(
            opt_in_rules=[],
            scan_id="rescan-scoped-engine",
            session=session,
            rule_configs=None,
        )
        engine = GraphRemediationEngine(registry=MagicMock(), graph=graph, rules=[], rescan_fn=bridge)

        assert graph.apply_yaml(first.node_id, "- debug:\n    msg: first\n")
        await engine._rescan_and_record(graph, 1)
        assert any(v.get("source") == "gitleaks" for v in engine._infrastructure_violations.values())

        assert graph.apply_yaml(second.node_id, "- debug:\n    msg: second\n")
        await engine._rescan_and_record(graph, 2)
        assert any(v.get("source") == "gitleaks" for v in engine._infrastructure_violations.values())

        assert graph.apply_yaml(first.node_id, "- debug:\n    msg: clean\n")
        await engine._rescan_and_record(graph, 3)

    assert engine._infrastructure_violations == {}
    assert session.infrastructure_violations == []


def test_failed_run_reset_clears_stale_infrastructure_failures_from_retry() -> None:
    """A clean retry after a failed run does not report the abandoned R902."""
    session = SessionState(session_id="retry-infra")
    session.infrastructure_violations = [infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks")]

    session.reset_partial_run_state()
    remaining = EngineServicer()._finalize_ai_gate_report(session, ContentGraph(), GraphFixReport(passes=1))

    assert not any(v.get("rule_id") == RULE_VALIDATOR_FAILURE for v in remaining)
    assert session.infrastructure_violations == []
    assert session.report is not None
    assert not any(p.rule_id == RULE_VALIDATOR_FAILURE for p in session.report.remaining_violations)


def test_merge_session_infrastructure_replaces_only_assessed_sources() -> None:
    """Reconciling rescan failures keeps unassessed validator failures intact."""
    from apme_engine.daemon.engine_server import _merge_session_infrastructure_violations

    session = SessionState(session_id="merge-assessed")
    session.infrastructure_violations = [
        infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks"),
        infra_violation(PUBLIC_VALIDATOR_ERROR, source="dep_audit"),
    ]

    _merge_session_infrastructure_violations(session, [], assessed_sources=["gitleaks"])

    assert [v.get("source") for v in session.infrastructure_violations] == ["dep_audit"]


async def test_initial_infra_failure_is_reconciled_on_recovery(tmp_path: Path) -> None:
    """Initial pathless infrastructure failures are recoverable by later rescans.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    from apme_engine.daemon.engine_server import _merge_session_infrastructure_violations

    work_dir = tmp_path
    play_file = work_dir / "play.yml"
    play_file.write_text("- name: OK\n  ansible.builtin.debug:\n    msg: hi\n")
    session = SessionState(session_id="initial-infra-recovery")
    session.working_files = {"play.yml": play_file.read_bytes()}
    session.original_files = dict(session.working_files)
    initial: list[ViolationDict] = [
        infra_violation(PUBLIC_VALIDATOR_ERROR, source="gitleaks"),
        {"rule_id": "L001", "message": "run notice", "path": "", "file": ""},
    ]
    progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

    async def scan_fn(_paths: list[str]) -> list[ViolationDict]:
        """Return the initial scan findings.

        Args:
            _paths: YAML file paths.

        Returns:
            Initial infrastructure and unattached findings.
        """
        return initial

    async def noop_heartbeat() -> None:
        """Do nothing for the periodic heartbeat."""
        return None

    def noop_format(content: bytes, **_kwargs: object) -> bytes:
        """Pass file content through unchanged.

        Args:
            content: File content.
            **_kwargs: Formatter options.

        Returns:
            Unchanged content.
        """
        return content

    servicer = EngineServicer()
    with (
        patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
        patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as mock_engine_cls,
        patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
        patch("apme_engine.remediation.partition.add_classification_to_violations"),
    ):
        mock_engine_cls.return_value.remediate = AsyncMock(return_value=GraphFixReport())
        async for _event in servicer._session_graph_remediate(
            session=session,
            scan_id="initial-infra-recovery",
            registry=MagicMock(),
            scan_fn=scan_fn,
            captured_graph=[ContentGraph()],
            yaml_paths=[str(play_file)],
            temp_dir=work_dir,
            max_passes=5,
            progress_queue=progress_queue,
            progress_callback=lambda *a, **kwargs: None,
            _heartbeat=noop_heartbeat,
            format_content=noop_format,
            format_diffs=[],
        ):
            pass

    assert [v.get("source") for v in session.infrastructure_violations] == ["gitleaks"]
    assert [v.get("rule_id") for v in session.unattached_violations] == ["L001"]
    assert session.report is not None
    assert any(p.rule_id == RULE_VALIDATOR_FAILURE for p in session.report.remaining_violations)
    assert any(p.rule_id == "L001" for p in session.report.remaining_violations)

    _merge_session_infrastructure_violations(session, [], assessed_sources=["gitleaks"])
    remaining: list[ViolationDict] = []
    _extend_with_unattached(remaining, session)

    assert not any(v.get("rule_id") == RULE_VALIDATOR_FAILURE for v in remaining)
    assert [v.get("rule_id") for v in remaining] == ["L001"]


async def test_off_graph_finding_is_retained_in_report(tmp_path: Path) -> None:
    """Findings on paths outside the graph survive to the final report.

    Gitleaks scans files the playbook graph has no node for (vars files,
    play headers) and attributes those findings to the file path. The graph
    ledger cannot hold them, so they must be retained instead of silently
    dropped, while findings on graph nodes still go through remediation.

    Two distinct off-graph hits share rule, message, source and line and
    differ only in path, the shape Gitleaks produces for different vars
    files, so the retention merge must keep both. The clean control lines
    of the issue fixture (``group_vars/all/fixture.yml`` lines 3-4) are
    represented by the absence of findings there: the report must not
    invent SEC findings the scan did not produce. The retention path runs
    no Ansible code, so the target ansible-core version (>= 2.20.7) does
    not affect this test.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    play_file = tmp_path / "play.yml"
    play_file.write_text("- name: OK\n  ansible.builtin.debug:\n    msg: hi\n")
    task_id = "play.yml/plays[0]/tasks[0]"
    graph = ContentGraph()
    graph.add_node(
        ContentNode(
            identity=NodeIdentity(path=task_id, node_type=NodeType.TASK),
            file_path=str(play_file),
            yaml_lines="- debug:\n    msg: hi\n",
        )
    )

    session = SessionState(session_id="off-graph-retention")
    session.working_files = {"play.yml": play_file.read_bytes()}
    session.original_files = dict(session.working_files)

    off_graph: ViolationDict = {
        "rule_id": "SEC:generic-api-key",
        "message": "Generic API Key",
        "file": "",
        "line": 2,
        "path": "group_vars/all/fixture.yml",
        "source": "gitleaks",
    }
    off_graph_sibling: ViolationDict = {
        "rule_id": "SEC:generic-api-key",
        "message": "Generic API Key",
        "file": "",
        "line": 2,
        "path": "group_vars/all/other_vars.yml",
        "source": "gitleaks",
    }
    on_graph: ViolationDict = {
        "rule_id": "SEC:generic-api-key",
        "message": "Generic API Key",
        "file": "",
        "line": 1,
        "path": task_id,
        "source": "gitleaks",
    }
    progress_queue: asyncio.Queue[ProgressUpdate | None] = asyncio.Queue()

    async def scan_fn(_paths: list[str]) -> list[ViolationDict]:
        """Return two off-graph and one on-graph finding.

        Args:
            _paths: YAML file paths.

        Returns:
            Initial findings.
        """
        return [off_graph, off_graph_sibling, on_graph]

    async def noop_heartbeat() -> None:
        """Do nothing for the periodic heartbeat."""
        return None

    def noop_format(content: bytes, **_kwargs: object) -> bytes:
        """Pass file content through unchanged.

        Args:
            content: File content.
            **_kwargs: Formatter options.

        Returns:
            Unchanged content.
        """
        return content

    servicer = EngineServicer()
    with (
        patch("apme_engine.graph.scanner.load_graph_rules", return_value=([], [])),
        patch("apme_engine.remediation.graph_engine.GraphRemediationEngine") as mock_engine_cls,
        patch("apme_engine.remediation.graph_engine.splice_modifications", return_value=[]),
        patch("apme_engine.remediation.partition.add_classification_to_violations"),
    ):
        mock_engine_cls.return_value.remediate = AsyncMock(return_value=GraphFixReport())
        async for _event in servicer._session_graph_remediate(
            session=session,
            scan_id="off-graph-retention",
            registry=MagicMock(),
            scan_fn=scan_fn,
            captured_graph=[graph],
            yaml_paths=[str(play_file)],
            temp_dir=tmp_path,
            max_passes=5,
            progress_queue=progress_queue,
            progress_callback=lambda *a, **kwargs: None,
            _heartbeat=noop_heartbeat,
            format_content=noop_format,
            format_diffs=[],
        ):
            pass

    # Both off-graph findings are retained verbatim instead of entering the
    # ledger, even though they agree on every field except their path.
    assert [(v.get("path"), v.get("line")) for v in session.unattached_violations] == [
        ("group_vars/all/fixture.yml", 2),
        ("group_vars/all/other_vars.yml", 2),
    ]
    # The on-graph finding is still handed to the remediation engine.
    passed = mock_engine_cls.return_value.remediate.await_args.args[0]
    assert [v.get("path") for v in passed] == [task_id]
    # And both retained findings reach the persisted report.
    assert session.report is not None
    reported = [
        (p.rule_id, p.path, p.line if p.HasField("line") else None) for p in session.report.remaining_violations
    ]
    assert reported == [
        ("SEC:generic-api-key", "group_vars/all/fixture.yml", 2),
        ("SEC:generic-api-key", "group_vars/all/other_vars.yml", 2),
    ]
    # The fixture's clean control lines (3-4) never become SEC findings.
    assert not [entry for entry in reported if entry[1] == "group_vars/all/fixture.yml" and entry[2] in (3, 4)]
