from __future__ import annotations

# Tests use names as specifications; per-test docstrings add no signal.
# ruff: noqa: D100,D103
import asyncio
from typing import Any

import httpx
import pytest

from apme_mcp import server
from apme_mcp.gateway_client import GatewayError


def test_server_registers_core_tools() -> None:
    assert callable(server.start_project_scan)
    assert callable(server.start_remediation)
    assert callable(server.approve_proposals)
    assert callable(server.submit_remediation)


@pytest.mark.asyncio
async def test_tools_cover_project_and_remediation_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append((method, path, payload))
        if path.endswith("/operation") and method == "GET":
            return {"operation_id": "op-1", "status": "completed", "proposals": [{"id": "p-1"}]}
        return {"ok": True}

    monkeypatch.setattr(server, "_call", fake_call)

    await server.list_projects()
    await server.get_project("project-1")
    await server.create_project("demo", "https://git.example/demo", scm_provider="github")
    await server.list_galaxy_servers()
    await server.create_galaxy_server("community", "https://galaxy.example", validate_certs=True)
    await server.start_project_scan("project-1", {"profile": "full"})
    await server.start_remediation("project-1", abandon_working_set=True)
    await server.get_operation("project-1")
    await server.get_project_violations("project-1")
    await server.get_project_activity("project-1")
    await server.get_project_dependencies("project-1")
    await server.get_project_sbom("project-1")
    await server.get_project_graph("project-1")
    assert await server.get_proposals("project-1") == {
        "operation_id": "op-1",
        "status": "completed",
        "proposals": [{"id": "p-1"}],
        "approval_gate_id": None,
        "approval_gate_open": None,
        "proposals_pending": False,
    }
    await server.begin_remediate("project-1")
    await server.approve_proposals("project-1", ["p-1"], "gate-1")
    await server.update_draft_proposals("project-1", [{"proposal_id": "p-1", "status": "approved"}])
    await server.escalate_ai("project-1", [{"path": "play.yml", "rule_ids": ["L001"]}])
    await server.cancel_operation("project-1")
    await server.submit_remediation("project-1", branch_name="apme/fix", create_pr=True, title="Apply fixes")

    assert [(method, path) for method, path, _ in calls] == [
        ("GET", "/api/v1/projects?limit=50&offset=0"),
        ("GET", "/api/v1/projects/project-1"),
        ("POST", "/api/v1/projects"),
        ("GET", "/api/v1/settings/galaxy-servers"),
        ("POST", "/api/v1/settings/galaxy-servers"),
        ("POST", "/api/v1/projects/project-1/operation"),
        ("POST", "/api/v1/projects/project-1/operation"),
        ("GET", "/api/v1/projects/project-1/operation"),
        ("GET", "/api/v1/projects/project-1/violations?limit=50&offset=0"),
        ("GET", "/api/v1/projects/project-1/activity"),
        ("GET", "/api/v1/projects/project-1/dependencies"),
        ("GET", "/api/v1/projects/project-1/sbom"),
        ("GET", "/api/v1/projects/project-1/graph"),
        ("GET", "/api/v1/projects/project-1/operation"),
        ("POST", "/api/v1/projects/project-1/operation/begin-remediate"),
        ("POST", "/api/v1/projects/project-1/operation/approve"),
        ("PATCH", "/api/v1/projects/project-1/operation/proposals"),
        ("POST", "/api/v1/projects/project-1/operation/escalate-ai"),
        ("POST", "/api/v1/projects/project-1/operation/cancel"),
        ("POST", "/api/v1/projects/project-1/operation/submit"),
    ]
    assert calls[2][2] == {
        "name": "demo",
        "repo_url": "https://git.example/demo",
        "branch": "main",
        "scm_provider": "github",
    }
    assert calls[6][2] == {
        "action": "remediate",
        "options": {"assess_pause": True, "interactive": True},
        "abandon_working_set": True,
    }
    assert calls[4][2] == {
        "name": "community",
        "url": "https://galaxy.example",
        "token": "",
        "auth_url": "",
        "validate_certs": True,
    }
    assert calls[15][2] == {"approved_ids": ["p-1"], "approval_gate_id": "gate-1"}
    assert calls[19][2] == {"create_pr": True, "branch_name": "apme/fix", "title": "Apply fixes"}


@pytest.mark.asyncio
async def test_start_remediation_preserves_draft_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Default remediation request must not discard an interactive draft.

    Args:
        monkeypatch: Pytest fixture for replacing the Gateway call helper.
    """
    calls: list[dict[str, Any]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append({"method": method, "path": path, "payload": payload})
        return {"operation_id": "op-2"}

    monkeypatch.setattr(server, "_call", fake_call)

    assert await server.start_remediation("project-1") == {"operation_id": "op-2"}
    assert calls[0]["payload"] == {
        "action": "remediate",
        "options": {"assess_pause": True, "interactive": True},
        "abandon_working_set": False,
    }


@pytest.mark.asyncio
async def test_get_project_violations_supports_pagination(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append((method, path, payload))
        return {"ok": True}

    monkeypatch.setattr(server, "_call", fake_call)

    assert await server.get_project_violations("project-1", limit=500, offset=500) == {"ok": True}
    assert calls == [("GET", "/api/v1/projects/project-1/violations?limit=500&offset=500", None)]


@pytest.mark.parametrize(
    ("limit", "offset", "message"),
    [
        (0, 0, "limit must be between 1 and 500"),
        (501, 0, "limit must be between 1 and 500"),
        (50, -1, "offset must be non-negative"),
    ],
)
@pytest.mark.asyncio
async def test_get_project_violations_rejects_invalid_pagination(
    limit: int,
    offset: int,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        await server.get_project_violations("project-1", limit=limit, offset=offset)


@pytest.mark.asyncio
async def test_wait_for_operation_rejects_invalid_timeout() -> None:
    with pytest.raises(ValueError, match="between 1 and 600"):
        await server.wait_for_operation("project-1", 0)


@pytest.mark.asyncio
async def test_wait_for_operation_returns_terminal_sse_event(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1"}',
                "",
                "event: status_changed",
                'data: {"status":"completed","previous":"running"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            return {
                "status": "completed",
                "operation_id": "op-1",
                "result": {"total_violations": 4},
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "event": "status_changed",
        "terminal": True,
        "operation": {
            "status": "completed",
            "operation_id": "op-1",
            "result": {"total_violations": 4},
            "previous": "running",
        },
    }


@pytest.mark.asyncio
async def test_wait_for_operation_handles_terminal_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"completed","operation_id":"op-1"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            return {"status": "completed", "operation_id": "op-1", "findings": [{"rule_id": "L001"}]}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert result["operation"]["status"] == "completed"


@pytest.mark.asyncio
async def test_wait_for_operation_ignores_snapshot_for_different_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1"}',
                "",
                "event: status_changed",
                'data: {"status":"completed","previous":"running"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            return {"status": "running", "operation_id": "op-other", "result": {"stale": True}}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "event": "status_changed",
        "terminal": True,
        "operation": {"status": "completed", "operation_id": "op-1", "previous": "running"},
    }


@pytest.mark.asyncio
async def test_wait_for_operation_preserves_terminal_event_when_snapshot_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1"}',
                "",
                "event: status_changed",
                'data: {"status":"failed","previous":"running","error":"scan failed"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise GatewayError(503, "/operation", "unavailable")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "event": "status_changed",
        "terminal": True,
        "operation": {
            "status": "failed",
            "operation_id": "op-1",
            "previous": "running",
            "error": "scan failed",
        },
    }


@pytest.mark.asyncio
async def test_wait_for_operation_reports_disconnected_when_stream_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> object:
            raise httpx.ConnectError("connection refused")

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "terminal": False,
        "disconnected": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_reports_disconnected_on_stream_error_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = True
        status_code = 503

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            yield ""

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "terminal": False,
        "disconnected": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_timeout_survives_gateway_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            await asyncio.sleep(30)
            yield ""

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 1) == {
        "terminal": False,
        "timed_out": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_handles_non_json_sse_and_nonterminal_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in ("data: not-json", ""):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, path: str) -> dict[str, str]:
            return {"status": "running", "path": path}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "terminal": False,
        "operation": {"status": "running", "path": "/api/v1/projects/project-1/operation"},
    }


@pytest.mark.asyncio
async def test_get_proposals_reports_pending_when_gateway_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"operation_id": "op-1", "status": "assessed", "proposals": []}

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> object:
            raise httpx.ConnectError("connection refused")

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": "op-1",
        "status": "assessed",
        "proposals": [],
        "approval_gate_id": None,
        "approval_gate_open": None,
        "proposals_pending": True,
    }


@pytest.mark.asyncio
async def test_get_proposals_handles_stream_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"operation_id": "op-2", "status": "assessed", "proposals": []}

    class FakeResponse:
        is_error = True
        status_code = 503

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            yield ""

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": "op-2",
        "status": "assessed",
        "proposals": [],
        "approval_gate_id": None,
        "approval_gate_open": None,
        "proposals_pending": True,
    }


@pytest.mark.asyncio
async def test_get_proposals_waits_for_proposals_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: proposals",
                'data: {"status":"awaiting_approval","proposals":[{"id":"p-1"}],'
                '"approval_gate_id":"g-1","approval_gate_open":true}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def get(self, path: str) -> dict[str, Any]:
            return {"status": "assessed", "proposals": []}

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": None,
        "status": "awaiting_approval",
        "proposals": [{"id": "p-1"}],
        "approval_gate_id": "g-1",
        "approval_gate_open": True,
        "proposals_pending": False,
    }


@pytest.mark.asyncio
async def test_get_proposals_not_ready_after_approval_submitted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A resolved gate with lingering ``awaiting_approval`` status stays pending:
    # ``POST /approve`` resolves the gate before Engine's ``approval_ack`` moves
    # the operation to ``applying``. The snapshot keeps the round's
    # ``approval_gate_id`` (identity) but reports ``approval_gate_open=false``,
    # so the already-approved round must not read as ready.

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "operation_id": "op-1",
            "status": "awaiting_approval",
            "proposals": [{"id": "approved-1"}],
            "approval_gate_id": "g-1",
            "approval_gate_open": False,
        }

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            return
            yield ""

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": "op-1",
        "status": "awaiting_approval",
        "proposals": [{"id": "approved-1"}],
        "approval_gate_id": "g-1",
        "approval_gate_open": False,
        "proposals_pending": True,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_keeps_streamed_result_when_snapshot_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1"}',
                "",
                "event: result",
                'data: {"total_violations":7,"patches":[{"path":"a.yml"}]}',
                "",
                "event: status_changed",
                'data: {"status":"completed","previous":"running"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert result["operation"]["total_violations"] == 7
    assert result["operation"]["patches"] == [{"path": "a.yml"}]
    assert result["operation"]["operation_id"] == "op-1"


@pytest.mark.asyncio
async def test_wait_for_operation_reports_terminal_when_enrichment_exceeds_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1"}',
                "",
                "event: status_changed",
                'data: {"status":"completed","previous":"running"}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            await asyncio.sleep(30)
            return {}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 1)
    assert result["terminal"] is True
    assert result["event"] == "status_changed"
    assert result["operation"]["status"] == "completed"


@pytest.mark.asyncio
async def test_get_proposals_not_ready_while_applying_previous_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "operation_id": "op-1",
            "status": "applying",
            "proposals": [{"id": "stale-1"}],
            "approval_gate_id": None,
            "approval_gate_open": None,
        }

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            return
            yield ""

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": "op-1",
        "status": "applying",
        "proposals": [{"id": "stale-1"}],
        "approval_gate_id": None,
        "approval_gate_open": None,
        "proposals_pending": True,
    }


@pytest.mark.asyncio
async def test_get_proposals_ready_from_opening_stream_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"operation_id": "op-1", "status": "assessed", "proposals": []}

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"operation_id":"op-1","status":"awaiting_approval",'
                '"proposals":[{"id":"p-1"}],"approval_gate_id":"g-1","approval_gate_open":true}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            return {"operation_id": "op-1", "status": "assessed", "proposals": []}

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.get_proposals("project-1", timeout_seconds=5) == {
        "operation_id": "op-1",
        "status": "awaiting_approval",
        "proposals": [{"id": "p-1"}],
        "approval_gate_id": "g-1",
        "approval_gate_open": True,
        "proposals_pending": False,
    }


@pytest.mark.asyncio
async def test_get_proposals_stream_rebinds_to_current_operation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"operation_id": "op-a", "status": "assessed", "proposals": []}

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"operation_id":"op-b","status":"assessed","proposals":[]}',
                "",
                "event: proposals",
                'data: {"proposals":[{"id":"p-b"}],"approval_gate_id":"g-b","approval_gate_open":true}',
                "",
            ):
                yield line

    class FakeGateway:
        client = None

        def __init__(self) -> None:
            self.client = self

        async def __aenter__(self) -> FakeGateway:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

        async def get(self, _path: str) -> dict[str, Any]:
            return {"operation_id": "op-a", "status": "assessed", "proposals": []}

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["operation_id"] == "op-b"
    assert result["proposals"] == [{"id": "p-b"}]
    assert result["approval_gate_id"] == "g-b"
    assert result["approval_gate_open"] is True
    assert result["proposals_pending"] is False


@pytest.mark.asyncio
async def test_get_proposals_initial_read_bounded_by_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def slow_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    monkeypatch.setattr(server, "_call", slow_call)

    assert await server.get_proposals("project-1", timeout_seconds=1) == {
        "operation_id": None,
        "status": None,
        "proposals": [],
        "approval_gate_id": None,
        "approval_gate_open": None,
        "proposals_pending": True,
    }


@pytest.mark.asyncio
async def test_project_tools_strip_repo_url_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    credentialed = {
        "id": "p1",
        "name": "demo",
        "repo_url": "https://ci:hunter2@example.com/org/repo.git",
        "branch": "main",
    }

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        if method == "GET" and path == "/api/v1/projects?limit=50&offset=0":
            return {"total": 1, "limit": 50, "offset": 0, "items": [dict(credentialed)]}
        if method == "GET":
            return dict(credentialed)
        return dict(credentialed)

    monkeypatch.setattr(server, "_call", fake_call)

    listed = await server.list_projects()
    assert listed["items"][0]["repo_url"] == "https://example.com/org/repo.git"
    fetched = await server.get_project("p1")
    assert fetched["repo_url"] == "https://example.com/org/repo.git"
    created = await server.create_project("demo", "https://ci:hunter2@example.com/org/repo.git")
    assert created["repo_url"] == "https://example.com/org/repo.git"


@pytest.mark.asyncio
async def test_list_projects_pages_and_sanitizes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Paging arguments reach the Gateway and every page is sanitized.
    requested: list[str] = []
    pages = {
        "/api/v1/projects?limit=2&offset=0": {
            "total": 3,
            "limit": 2,
            "offset": 0,
            "items": [
                {"id": "p1", "repo_url": "https://ci:hunter2@example.com/org/one.git"},
                {"id": "p2", "repo_url": "https://example.com/org/two.git"},
            ],
        },
        "/api/v1/projects?limit=2&offset=2": {
            "total": 3,
            "limit": 2,
            "offset": 2,
            "items": [{"id": "p3", "repo_url": "https://token@example.com/org/three.git"}],
        },
    }

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        assert method == "GET"
        requested.append(path)
        return pages[path]

    monkeypatch.setattr(server, "_call", fake_call)

    first = await server.list_projects(limit=2, offset=0)
    second = await server.list_projects(limit=2, offset=2)
    assert requested == ["/api/v1/projects?limit=2&offset=0", "/api/v1/projects?limit=2&offset=2"]
    assert [item["repo_url"] for item in first["items"]] == [
        "https://example.com/org/one.git",
        "https://example.com/org/two.git",
    ]
    assert [item["repo_url"] for item in second["items"]] == ["https://example.com/org/three.git"]

    with pytest.raises(ValueError, match="limit"):
        await server.list_projects(limit=0)
    with pytest.raises(ValueError, match="limit"):
        await server.list_projects(limit=201)
    with pytest.raises(ValueError, match="offset"):
        await server.list_projects(offset=-1)


@pytest.mark.asyncio
async def test_start_remediation_forces_assess_pause_and_interactive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[tuple[str, str, dict[str, Any] | None]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        captured.append((method, path, payload))
        return {"operation_id": "op-1"}

    monkeypatch.setattr(server, "_call", fake_call)

    await server.start_remediation("p1")
    await server.start_remediation("p1", options={"interactive": False, "assess_pause": False})

    for _, _, payload in captured:
        assert payload is not None
        assert payload["options"]["assess_pause"] is True
        assert payload["options"]["interactive"] is True


@pytest.mark.asyncio
async def test_list_galaxy_servers_strips_auth_url_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return [
            {
                "id": "gs-1",
                "name": "community",
                "url": "https://galaxy.example/api/",
                "auth_url": "https://client:secret@sso.example/oauth2/token",
                "has_token": True,
                "validate_certs": True,
            },
            {
                "id": "gs-2",
                "name": "bare",
                "url": "https://galaxy2.example/api/",
                "auth_url": "",
            },
        ]

    monkeypatch.setattr(server, "_call", fake_call)

    servers = await server.list_galaxy_servers()
    assert servers[0]["auth_url"] == "https://sso.example/oauth2/token"
    assert servers[1]["auth_url"] == ""
    assert "client:secret" not in str(servers)


@pytest.mark.asyncio
async def test_create_galaxy_server_strips_auth_url_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict[str, Any] | None] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        captured.append(payload)
        return {
            "id": "gs-3",
            "name": "private",
            "url": "https://galaxy.internal/api/",
            "auth_url": "https://id:secret@idp.internal/token",
        }

    monkeypatch.setattr(server, "_call", fake_call)

    created = await server.create_galaxy_server(
        "private",
        "https://galaxy.internal/api/",
        auth_url="https://id:secret@idp.internal/token",
    )
    # The setup route still receives the credential; the host does not.
    assert captured[0] is not None
    assert captured[0]["auth_url"] == "https://id:secret@idp.internal/token"
    assert created["auth_url"] == "https://idp.internal/token"
