"""AI escalation triage — engine filter helpers and Gateway pause wiring."""

from __future__ import annotations

import asyncio

from apme_gateway.operation_types import OperationStatus, SSEEventType


def test_awaiting_ai_triage_status_is_non_terminal() -> None:
    """AWAITING_AI_TRIAGE must not be treated as terminal.

    Returns:
        None.
    """
    from apme_gateway.operation_types import TERMINAL_STATUSES

    assert OperationStatus.AWAITING_AI_TRIAGE not in TERMINAL_STATUSES
    assert OperationStatus.AWAITING_AI_TRIAGE.value == "awaiting_ai_triage"


def test_ai_triage_sse_event_type() -> None:
    """AI_TRIAGE event type is registered for SSE clients.

    Returns:
        None.
    """
    assert SSEEventType.AI_TRIAGE.value == "ai_triage"


def test_session_status_name_maps_awaiting_ai_triage() -> None:
    """WS clients must see AWAITING_AI_TRIAGE, not AWAITING_APPROVAL.

    Returns:
        None.
    """
    from apme_gateway.session_client import _status_name

    assert _status_name(4) == "AWAITING_AI_TRIAGE"
    assert _status_name(1) == "AWAITING_APPROVAL"


def test_ai_triage_candidates_use_current_yaml_not_scan_baseline() -> None:
    """AI escalation snippets must reflect post–Quick-fix node YAML.

    Returns:
        None.
    """
    from apme_engine.daemon.engine_server import _collect_ai_triage_candidates
    from apme_engine.daemon.session import SessionState
    from apme_engine.engine.models import RemediationClass
    from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

    baseline = "- name: old\n  debug:\n    msg: before\n"
    current = "- name: new\n  ansible.builtin.debug:\n    msg: after-t1\n"
    path = "play.yml/plays[0]/tasks[0]"
    node = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.TASK),
        file_path="play.yml",
        line_start=1,
        line_end=3,
        yaml_lines=baseline,
    )
    node.record_state(0, "scanned")
    node.yaml_lines = current
    node.record_state(1, "transformed", source="deterministic")

    graph = ContentGraph()
    graph.add_node(node)
    graph.register_violations(
        [
            {
                "path": path,
                "rule_id": "L050",
                "message": "needs AI",
                "file": "play.yml",
                "remediation_class": RemediationClass.AI_CANDIDATE,
            }
        ],
        0,
    )

    session = SessionState(session_id="esc-yaml")
    session.content_graph = graph
    cands = _collect_ai_triage_candidates(session)
    assert len(cands) == 1
    assert cands[0]["original_yaml"] == current
    assert cands[0]["original_yaml"] != baseline


def test_decline_skipped_ai_escalation_keeps_allow_list_open() -> None:
    """Skipped candidates stay out of AI and appear in the final report.

    Returns:
        None.
    """
    from apme_engine.daemon.engine_server import EngineServicer, _decline_skipped_ai_escalation
    from apme_engine.daemon.session import SessionState
    from apme_engine.engine.models import RemediationClass, RemediationResolution, ViolationDict
    from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType
    from apme_engine.remediation.graph_engine import GraphFixReport

    graph = ContentGraph()
    for path in ("a::0", "b::1"):
        graph.add_node(
            ContentNode(
                identity=NodeIdentity(path=path, node_type=NodeType.TASK),
                file_path="play.yml",
                line_start=1,
                line_end=2,
                yaml_lines="- debug: msg=hi\n",
            )
        )
    viols: list[ViolationDict] = [
        {
            "path": "a::0",
            "rule_id": "L050",
            "message": "ai",
            "file": "play.yml",
            "remediation_class": RemediationClass.AI_CANDIDATE,
        },
        {
            "path": "b::1",
            "rule_id": "L050",
            "message": "ai",
            "file": "play.yml",
            "remediation_class": RemediationClass.AI_CANDIDATE,
        },
    ]
    graph.register_violations(viols, 0)

    session = SessionState(session_id="esc-decline")
    session.content_graph = graph
    session.ai_escalate_targets = [("a::0", frozenset())]

    n = _decline_skipped_ai_escalation(session)
    assert n == 1
    open_paths = {str(v.get("path")) for v in graph.query_violations(status="open")}
    declined_paths = {str(v.get("path")) for v in graph.query_violations(status="declined")}
    assert open_paths == {"a::0"}
    assert declined_paths == {"b::1"}

    # Sticky: re-register must not reopen declined
    graph.register_violations(
        [
            {
                "path": "b::1",
                "rule_id": "L050",
                "message": "ai",
                "file": "play.yml",
            }
        ],
        1,
    )
    assert "b::1" not in {str(v.get("path")) for v in graph.query_violations(status="open")}

    servicer = EngineServicer()
    report = GraphFixReport(remaining_violations=graph.query_violations(status="open"))
    remaining = servicer._finalize_ai_gate_report(session, graph, report)
    by_path = {v["path"]: v for v in remaining}
    assert len(remaining) == 2
    assert by_path["a::0"]["remediation_class"] == RemediationClass.AI_CANDIDATE
    assert by_path["b::1"]["remediation_class"] == RemediationClass.MANUAL_REVIEW
    assert by_path["b::1"]["remediation_resolution"] == RemediationResolution.USER_REJECTED
    assert by_path["b::1"]["ai_triage_skipped"] == "true"
    assert [v["path"] for v in session.remaining_ai] == ["a::0"]
    assert [v["path"] for v in session.remaining_manual] == ["b::1"]
    completion = servicer._build_fix_event(session, [])
    assert completion.summary.total == 2
    assert completion.summary.ai_candidate == 1
    assert completion.summary.manual_review == 1


async def test_skip_all_ai_reports_declined_findings() -> None:
    """Skipping AI entirely still reports each skipped finding as unresolved.

    Returns:
        None.
    """
    from unittest.mock import AsyncMock, patch

    from apme_engine.daemon.engine_server import EngineServicer
    from apme_engine.daemon.session import SessionState
    from apme_engine.daemon.violation_convert import violation_proto_to_dict
    from apme_engine.engine.models import RemediationClass, RemediationResolution
    from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

    path = "play.yml/plays[0]/tasks[0]"
    graph = ContentGraph()
    graph.add_node(
        ContentNode(
            identity=NodeIdentity(path=path, node_type=NodeType.TASK),
            file_path="play.yml",
            line_start=1,
            line_end=1,
            yaml_lines="- debug: msg=hi\n",
        )
    )
    graph.register_violations([{"path": path, "rule_id": "L050", "file": "play.yml"}], 0)
    session = SessionState(session_id="esc-skip-all")
    session.content_graph = graph
    session.awaiting_ai_triage = True
    session.file_violations = [{"rule_id": "L001", "file": "play.yml", "line": 2, "scope": "file"}]

    with patch("apme_engine.daemon.engine_server.emit_fix_completed", new_callable=AsyncMock) as emit:
        events = [event async for event in EngineServicer()._session_handle_ai_escalate(session, [])]

    assert [event.WhichOneof("event") for event in events] == ["result"]
    result = events[0].result
    findings = {v.rule_id: violation_proto_to_dict(v) for v in result.remaining_violations}
    assert set(findings) == {"L001", "L050"}
    assert findings["L050"]["remediation_resolution"] == RemediationResolution.USER_REJECTED
    assert findings["L050"]["ai_triage_skipped"] == "true"
    assert findings["L001"]["remediation_class"] == RemediationClass.MANUAL_REVIEW
    assert result.report is not None
    assert result.report.remaining_manual == 2
    assert result.report.remaining_ai == 0
    emitted = emit.await_args
    assert emitted is not None
    assert emitted.args[0].summary.total == 2
    assert emitted.args[0].summary.manual_review == 2
    assert emitted.args[0].summary.ai_candidate == 0


def test_skipped_finding_can_be_fixed_by_an_approved_patch() -> None:
    """A co-fix counts only when the patch that resolves it is approved."""
    from apme_engine.engine.models import ViolationDict
    from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

    path = "play.yml/plays[0]/tasks[0]"
    node = ContentNode(identity=NodeIdentity(path=path, node_type=NodeType.TASK))
    graph = ContentGraph()
    graph.add_node(node)
    skipped: ViolationDict = {"path": path, "rule_id": "L050"}
    selected: ViolationDict = {"path": path, "rule_id": "L013"}
    graph.register_violations([skipped, selected], 0)
    graph.decline_open_violations([skipped])
    node.record_state(1, "ai_transformed", source="ai")

    assert graph.resolve_violations(path, set(), fixed_by="ai", pass_number=1, status="proposed") == 2
    assert len(graph.query_violations(status="proposed")) == 2
    assert not graph.query_violations(status="fixed")
    graph.decline_proposed(path)
    declined = {v["rule_id"]: v for v in graph.query_violations(status="declined")}
    assert declined["L050"]["ai_triage_skipped"] == "true"
    assert "ai_triage_skipped" not in declined["L013"]

    assert graph.resolve_violations(path, set(), fixed_by="ai", pass_number=2, status="proposed") == 1
    graph.approve_proposed(path)
    fixed = graph.query_violations(status="fixed")
    assert [v["rule_id"] for v in fixed] == ["L050"]
    assert "ai_triage_skipped" not in fixed[0]
    graph.register_violations([skipped], 3)
    assert not graph.query_violations(status="open")


def test_skipped_finding_on_mixed_shared_node_stays_unfixed() -> None:
    """Approving one co-fix group must not fix a skipped finding resolved only by a rejected group.

    Two AI transform groups owned by different handler nodes both edit a shared
    task node. The finding on the shared node is only resolved by the rejected
    group, so it must stay declined (skipped), even though the other group was
    approved.
    """
    from apme_engine.daemon.session import SessionState
    from apme_engine.daemon.session_approval import _reconcile_after_approval
    from apme_engine.engine.models import ViolationDict
    from apme_engine.graph.content_graph import (
        ContentGraph,
        ContentNode,
        NodeIdentity,
        NodeType,
        TransformNodeEdit,
    )

    handler_a = "play.yml/plays[0]/handlers[0]"
    handler_b = "play.yml/plays[0]/handlers[1]"
    task_path = "play.yml/plays[0]/tasks[0]"
    baseline_task = "- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n  notify: restart service\n"
    after_a = baseline_task + "  # co-fix A\n"
    after_b = after_a + "  # co-fix B\n"

    graph = ContentGraph()
    for path_id, node_type in (
        (handler_a, NodeType.HANDLER),
        (handler_b, NodeType.HANDLER),
        (task_path, NodeType.TASK),
    ):
        graph.add_node(
            ContentNode(
                identity=NodeIdentity(path=path_id, node_type=node_type),
                file_path="play.yml",
                line_start=1,
                line_end=1,
                yaml_lines=baseline_task if path_id == task_path else "- name: handler\n",
            )
        )
    for path_id in (handler_a, handler_b, task_path):
        node = graph.get_node(path_id)
        assert node is not None
        node.record_state(0, "scanned")

    skipped: ViolationDict = {"path": task_path, "rule_id": "L050"}
    graph.register_violations([skipped], 0)
    graph.decline_open_violations([skipped])

    # Group A (approved): edits only the shared task node.
    assert graph.apply_yaml(task_path, after_a) is True
    graph.register_transform_edits(
        handler_a,
        {task_path: TransformNodeEdit(baseline_task, after_a)},
        source="ai",
        depends_on_ai=False,
    )
    # Group B (rejected): builds on A's snapshot and edits the shared node too.
    assert graph.apply_yaml(task_path, after_b) is True
    graph.register_transform_edits(
        handler_b,
        {task_path: TransformNodeEdit(after_a, after_b)},
        source="ai",
        depends_on_ai=False,
    )
    task_node = graph.get_node(task_path)
    assert task_node is not None
    task_node.record_state(1, "ai_transformed", source="ai")

    # Both patches were applied before the rescan, so the finding disappeared.
    assert graph.resolve_violations(task_path, set(), fixed_by="ai", pass_number=1, status="proposed") == 1

    rejected, approved = graph.apply_approval_decisions({handler_a: True, handler_b: False})

    assert task_path not in approved
    assert task_path in rejected

    session = SessionState(session_id="mixed-shared-node")
    _reconcile_after_approval(session, graph, rejected, approved)

    fixed_rules = [v["rule_id"] for v in graph.query_violations(status="fixed")]
    assert "L050" not in fixed_rules
    declined = {v["rule_id"]: v for v in graph.query_violations(status="declined")}
    assert declined["L050"]["ai_triage_skipped"] == "true"


def test_filter_violations_by_escalate_targets() -> None:
    """Empty targets skip AI; path match with empty rule_ids allows all rules.

    Returns:
        None.
    """
    from apme_engine.daemon.engine_server import _filter_violations_by_escalate_targets
    from apme_engine.engine.models import ViolationDict

    viols: list[ViolationDict] = [
        {"path": "a::0", "rule_id": "L001"},
        {"path": "a::0", "rule_id": "L002"},
        {"path": "b::1", "rule_id": "L001"},
    ]
    assert _filter_violations_by_escalate_targets(viols, None) == viols
    assert _filter_violations_by_escalate_targets(viols, []) == []
    whole_a = _filter_violations_by_escalate_targets(viols, [("a::0", frozenset())])
    assert {v["rule_id"] for v in whole_a} == {"L001", "L002"}
    one_rule = _filter_violations_by_escalate_targets(viols, [("a::0", frozenset({"L002"}))])
    assert [v["rule_id"] for v in one_rule] == ["L002"]
    # Legacy native: prefix on either side must still match bare rule_ids.
    prefixed = [{"path": "a::0", "rule_id": "native:L002"}]
    assert (
        _filter_violations_by_escalate_targets(
            prefixed,  # type: ignore[arg-type]
            [("a::0", frozenset({"L002"}))],
        )
        == prefixed
    )
    assert _filter_violations_by_escalate_targets(
        [{"path": "a::0", "rule_id": "L002"}],
        [("a::0", frozenset({"native:L002"}))],
    ) == [{"path": "a::0", "rule_id": "L002"}]


def test_decline_skipped_ai_escalation_normalizes_native_prefix() -> None:
    """Allowed findings with native: rule_id must not be sticky-declined.

    Returns:
        None.
    """
    from apme_engine.daemon.engine_server import _decline_skipped_ai_escalation
    from apme_engine.daemon.session import SessionState
    from apme_engine.engine.models import RemediationClass, ViolationDict
    from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeIdentity, NodeType

    graph = ContentGraph()
    graph.add_node(
        ContentNode(
            identity=NodeIdentity(path="a::0", node_type=NodeType.TASK),
            file_path="play.yml",
            line_start=1,
            line_end=2,
            yaml_lines="- debug: msg=hi\n",
        )
    )
    viols: list[ViolationDict] = [
        {
            "path": "a::0",
            "rule_id": "native:L050",
            "message": "ai",
            "file": "play.yml",
            "remediation_class": RemediationClass.AI_CANDIDATE,
        },
    ]
    graph.register_violations(viols, 0)

    session = SessionState(session_id="esc-native")
    session.content_graph = graph
    session.ai_escalate_targets = [("a::0", frozenset({"L050"}))]

    assert _decline_skipped_ai_escalation(session) == 0
    open_paths = {str(v.get("path")) for v in graph.query_violations(status="open")}
    assert open_paths == {"a::0"}


def test_set_ai_triage_creates_future_and_status() -> None:
    """set_ai_triage transitions to AWAITING_AI_TRIAGE and creates escalate future.

    Returns:
        None.
    """
    from apme_gateway.operation_registry import OperationRegistry

    async def _run() -> None:
        registry = OperationRegistry()
        op_id = "op-ai-triage"
        registry.create(
            operation_id=op_id,
            project_id="proj-ai",
            scan_id="scan-ai",
            scan_type="remediate",
        )
        registry.transition(op_id, OperationStatus.APPLYING)
        registry.set_ai_triage(
            op_id,
            [{"rule_id": "L001", "path": "p::0", "message": "ai"}],
        )
        op = registry.get(op_id)
        assert op is not None
        assert op.status == OperationStatus.AWAITING_AI_TRIAGE
        assert op.escalate_ai_future is not None
        assert not op.escalate_ai_future.done()
        assert op.ai_triage_candidates is not None
        assert op.ai_triage_candidates[0]["rule_id"] == "L001"
        snap = op.to_snapshot()
        assert snap["ai_triage_candidates"][0]["path"] == "p::0"

    asyncio.run(_run())


def test_set_ai_triage_ignores_after_escalate() -> None:
    """Replayed AiTriageReady must not regress APPLYING after escalate-ai.

    Covers both bridge-cleared future (None) and done-but-not-yet-cleared.

    Returns:
        None.
    """
    from apme_gateway.operation_registry import OperationRegistry

    async def _run() -> None:
        registry = OperationRegistry()
        op_id = "op-ai-no-regress"
        registry.create(
            operation_id=op_id,
            project_id="proj-ai-2",
            scan_id="scan-ai-2",
            scan_type="remediate",
        )
        registry.set_ai_triage(op_id, [{"rule_id": "L001", "message": "first"}])
        op = registry.get(op_id)
        assert op is not None
        # Window after POST /escalate-ai: future done, status APPLYING, bridge
        # has not cleared escalate_ai_future yet.
        assert op.escalate_ai_future is not None
        op.escalate_ai_future.set_result([{"path": "p::0", "rule_ids": []}])
        registry.transition(op_id, OperationStatus.APPLYING)
        registry.set_ai_triage(op_id, [{"rule_id": "L002", "message": "late-done"}])
        mid = registry.get(op_id)
        assert mid is not None
        assert mid.status == OperationStatus.APPLYING
        assert mid.ai_triage_candidates is not None
        assert mid.ai_triage_candidates[0]["rule_id"] == "L001"

        # After bridge clears the future.
        mid.escalate_ai_future = None
        registry.set_ai_triage(op_id, [{"rule_id": "L003", "message": "late-none"}])
        again = registry.get(op_id)
        assert again is not None
        assert again.status == OperationStatus.APPLYING
        assert again.ai_triage_candidates is not None
        assert again.ai_triage_candidates[0]["rule_id"] == "L001"

    asyncio.run(_run())


def test_set_proposals_retires_pending_operator_futures() -> None:
    """ProposalsReady resolves stale begin and escalate futures after timeouts.

    Returns:
        None.
    """
    import asyncio

    from apme_gateway.operation_registry import OperationRegistry
    from apme_gateway.operation_types import Proposal

    async def _run() -> None:
        registry = OperationRegistry()
        op_id = "op-proposals-retire"
        registry.create(
            operation_id=op_id,
            project_id="proj-proposals",
            scan_id="scan-proposals",
            scan_type="remediate",
        )
        registry.set_findings(op_id, [{"rule_id": "L001", "message": "assess"}])
        op = registry.get(op_id)
        assert op is not None
        begin_future = op.begin_remediate_future
        assert begin_future is not None

        registry.transition(op_id, OperationStatus.APPLYING)
        registry.set_ai_triage(op_id, [{"rule_id": "L001", "path": "p::0", "message": "ai"}])
        op = registry.get(op_id)
        assert op is not None
        escalate_future = op.escalate_ai_future
        assert escalate_future is not None
        assert not escalate_future.done()

        await registry.set_proposals(
            op_id,
            [Proposal(id="t1-aaa", rule_id="L001", file="a.yml")],
            prompt_generation=1,
        )

        assert begin_future.done()
        assert begin_future.result() is None
        assert escalate_future.done()
        assert escalate_future.result() == []

    asyncio.run(_run())


def test_escalate_ai_endpoint_resolves_future() -> None:
    """POST escalate-ai resolves the future and transitions to APPLYING.

    Returns:
        None.
    """
    from apme_gateway.api.operation_router import EscalateAiRequest, escalate_ai
    from apme_gateway.operation_registry import get_operation_registry

    async def _run() -> None:
        registry = get_operation_registry()
        await registry.shutdown()
        try:
            op_id = "op-esc"
            project_id = "proj-esc"
            registry.create(
                operation_id=op_id,
                project_id=project_id,
                scan_id="scan-esc",
                scan_type="remediate",
            )
            registry.set_ai_triage(op_id, [{"rule_id": "L001", "path": "x::0", "message": "m"}])
            body = EscalateAiRequest.model_validate({"targets": [{"path": "x::0", "rule_ids": []}]})
            result = await escalate_ai(project_id, body)
            assert result == {"status": "escalate_ai"}
            op = registry.get(op_id)
            assert op is not None
            assert op.status == OperationStatus.APPLYING
            assert op.escalate_ai_future is not None
            assert op.escalate_ai_future.done()
            assert op.escalate_ai_future.result() == [{"path": "x::0", "rule_ids": []}]
        finally:
            await registry.shutdown()

    asyncio.run(_run())
