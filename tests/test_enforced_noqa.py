"""Regression tests for enforced rules bypassing inline ``# noqa`` (F13)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from apme.v1.common_pb2 import File
from apme.v1.engine_pb2 import RuleConfig
from apme_engine.daemon import engine_scan, engine_server
from apme_engine.daemon.engine_scan import _ValidatorResult
from apme_engine.daemon.engine_server import EngineServicer
from apme_engine.daemon.session import SessionState
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.types import ViolationDict


def _noqa_lineinfile_graph() -> tuple[ContentGraph, str]:
    """Build a graph whose task node suppresses L068 with ``# noqa``.

    Returns:
        Tuple of graph and suppressed task node ID.
    """
    graph = ContentGraph()
    playbook = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=2,
        module="ansible.builtin.lineinfile",
        yaml_lines=(
            "- name: Disable SSH root login  # noqa: L068\n"
            "  ansible.builtin.lineinfile:\n"
            "    path: /etc/ssh/sshd_config\n"
            "    line: PermitRootLogin no\n"
        ),
        scope=NodeScope.OWNED,
    )
    for node in (playbook, play, task):
        graph.add_node(node)
    graph.add_edge(playbook.node_id, play.node_id, EdgeType.CONTAINS)
    graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return graph, task.node_id


def _l068_finding(node_id: str) -> ViolationDict:
    """Build an OPA-style L068 finding attached to a graph node.

    Args:
        node_id: ContentGraph node ID for the violated task.

    Returns:
        Violation dict matching the engine validator response shape.
    """
    return {
        "rule_id": "L068",
        "severity": "info",
        "message": "Avoid lineinfile; prefer template, ini_file, or blockinfile",
        "file": "site.yml",
        "line": 2,
        "path": node_id,
    }


def _configure_required_validators(monkeypatch: pytest.MonkeyPatch) -> None:
    """Configure stub validator endpoints and remove optional validators.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.setenv("NATIVE_GRPC_ADDRESS", "stub:native")
    monkeypatch.setenv("OPA_GRPC_ADDRESS", "stub:opa")
    monkeypatch.setenv("ANSIBLE_GRPC_ADDRESS", "stub:ansible")
    for var in (
        "GITLEAKS_GRPC_ADDRESS",
        "COLLECTION_HEALTH_GRPC_ADDRESS",
        "DEP_AUDIT_GRPC_ADDRESS",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.mark.parametrize(("enforced", "expected"), [(True, 1), (False, 0)])  # type: ignore[untyped-decorator]
async def test_scan_pipeline_opa_noqa_respects_enforcement(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    enforced: bool,
    expected: int,
) -> None:
    """OPA graph-node noqa is bypassed only when the rule is enforced.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        tmp_path: Temporary directory for the scan pipeline.
        enforced: Value of ``RuleConfig.enforced`` for L068.
        expected: Expected number of returned findings.
    """
    _configure_required_validators(monkeypatch)
    monkeypatch.setattr(engine_server, "_known_rule_ids", {"L068"})
    graph, node_id = _noqa_lineinfile_graph()
    finding = _l068_finding(node_id)
    fake_ctx = SimpleNamespace(
        hierarchy_payload={"metadata": {}, "collection_set": []},
        scandata=SimpleNamespace(content_graph=graph),
        engine_diagnostics=SimpleNamespace(
            parse_ms=1.0, annotate_ms=2.0, total_ms=5.0, files_scanned=1, graph_nodes_built=1
        ),
    )
    manager = MagicMock()
    manager.get.return_value = None
    manager.peek_warm.return_value = SimpleNamespace(
        venv_root=tmp_path, failed_collections=[], installed_collections=[]
    )
    calls: list[tuple[str, object]] = []

    def fake_call(address: str, request: object, **_kwargs: object) -> _ValidatorResult:
        """Return the OPA finding and record every validator request.

        Args:
            address: Validator endpoint address.
            request: ValidateRequest sent to the validator.
            **_kwargs: Transport options.

        Returns:
            Validator result for the address.
        """
        calls.append((address, request))
        if address == "stub:opa":
            return _ValidatorResult(violations=[dict(finding)])
        return _ValidatorResult()

    servicer = EngineServicer()
    with (
        patch.object(engine_scan, "run_scan", return_value=fake_ctx),
        patch.object(engine_scan, "_call_validator", side_effect=fake_call),
        patch.object(EngineServicer, "_get_venv_manager", return_value=manager),
    ):
        outcome = await servicer._scan_pipeline(
            tmp_path,
            [File(path="site.yml", content=b"- name: test\n")],
            f"enforced-{enforced}",
            rule_configs=[RuleConfig(rule_id="L068", enabled=True, enforced=enforced)],
        )

    violations = outcome.violations
    assert len(violations) == expected
    if expected:
        assert violations[0]["rule_id"] == "L068"
        assert violations[0]["_enforced"] is True
    native_request = next(req for address, req in calls if address == "stub:native")
    assert list(native_request.enforced_rule_ids) == (["L068"] if enforced else [])  # type: ignore[attr-defined]


@pytest.mark.parametrize(("enforced", "expected"), [(True, 1), (False, 0)])  # type: ignore[untyped-decorator]
async def test_rescan_bridge_opa_noqa_respects_enforcement(
    monkeypatch: pytest.MonkeyPatch,
    enforced: bool,
    expected: int,
) -> None:
    """Dirty-node rescans honor enforcement for OPA findings and native requests.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
        enforced: Value of ``RuleConfig.enforced`` for L068.
        expected: Expected number of returned findings.
    """
    _configure_required_validators(monkeypatch)
    graph, node_id = _noqa_lineinfile_graph()
    node = graph.get_node(node_id)
    assert node is not None
    finding = _l068_finding(node_id)
    calls: list[tuple[str, object]] = []

    def fake_call(address: str, request: object, **_kwargs: object) -> _ValidatorResult:
        """Return the OPA finding and record every rescan request.

        Args:
            address: Validator endpoint address.
            request: ValidateRequest sent to the validator.
            **_kwargs: Transport options.

        Returns:
            Validator result for the address.
        """
        calls.append((address, request))
        if address == "stub:opa":
            return _ValidatorResult(violations=[dict(finding)])
        return _ValidatorResult()

    servicer = EngineServicer()
    session = SessionState(session_id="rescan-enforced")
    bridge = servicer._build_rescan_bridge(
        opt_in_rules=[],
        scan_id="rescan-enforced",
        session=session,
        rule_configs=[RuleConfig(rule_id="L068", enabled=True, enforced=enforced)],
    )
    with (
        patch.object(engine_scan, "_call_validator", side_effect=fake_call),
        patch.object(engine_scan, "_serialize_graph_transport", return_value=b'{"version": 1}'),
    ):
        result = await bridge(graph, frozenset({node_id}))

    assert len(result.violations) == expected
    if expected:
        assert result.violations[0]["rule_id"] == "L068"
        assert result.violations[0]["_enforced"] is True
    native_request = next(req for address, req in calls if address == "stub:native")
    assert list(native_request.enforced_rule_ids) == (["L068"] if enforced else [])  # type: ignore[attr-defined]


def test_lowercase_enforced_rule_config_keeps_noqa_finding() -> None:
    """A lowercase enforced rule config still marks and retains noqa findings."""
    from apme_engine.daemon.engine_scan import _apply_rule_configs, _filter_file_noqa

    violations: list[ViolationDict] = [
        {
            "rule_id": "L026",
            "severity": "medium",
            "path": "$",
            "original_yaml": "- name: example  # noqa: L026",
        }
    ]
    configured = _apply_rule_configs(
        [dict(violation) for violation in violations],
        [RuleConfig(rule_id="l026", enabled=True, enforced=True)],
    )
    kept = _filter_file_noqa(configured)
    assert len(kept) == 1
    assert kept[0]["rule_id"] == "L026"
    assert kept[0]["_enforced"] is True
