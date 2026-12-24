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
        if path.endswith("/graph"):
            return {"version": 1, "nodes": [], "edges": [], "execution_edges": []}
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
        "ai_triage_candidates": None,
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
    assert calls[15][2] == {
        "approved_ids": ["p-1"],
        "approval_gate_id": "gate-1",
        "strict_unknown_ids": True,
    }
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
async def test_get_operation_scrubs_credential_urls_in_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(_method: str, _path: str, _payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "operation_id": "op-1",
            "status": "failed",
            "error": "git clone failed for https://user:hunter2%21@git.example/repo.git",
            "result": {"detail": "fallback https://user:secret@other.example/x.git"},
        }

    monkeypatch.setattr(server, "_call", fake_call)

    result = await server.get_operation("project-1")
    assert "hunter2" not in str(result)
    assert "secret" not in str(result)
    assert result["error"] == "git clone failed for https://[REDACTED]@git.example/repo.git"
    assert result["result"]["detail"] == "fallback https://[REDACTED]@other.example/x.git"


@pytest.mark.asyncio
async def test_wait_for_operation_scrubs_credentials_on_terminal_paths(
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
                'data: {"status":"running","operation_id":"op-1","error":"retrying https://user:hunter2@git.example/repo.git"}',
                "",
                "event: status_changed",
                'data: {"status":"failed","previous":"running","error":"clone failed: https://user:secret@git.example/repo.git"}',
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
                "status": "failed",
                "operation_id": "op-1",
                "error": "persisted https://user:stored@git.example/repo.git",
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert "hunter2" not in str(result)
    assert "secret" not in str(result)
    assert "stored" not in str(result)
    assert result["operation"]["error"] == "clone failed: https://[REDACTED]@git.example/repo.git"


@pytest.mark.asyncio
async def test_wait_for_operation_scrubs_credentials_on_nonterminal_close(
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
                'data: {"status":"running","operation_id":"op-1","error":"running https://user:hunter2@git.example/repo.git"}',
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
                "status": "running",
                "operation_id": "op-1",
                "error": "refreshed https://user:fetched@git.example/repo.git",
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is False
    assert "hunter2" not in str(result)
    assert "fetched" not in str(result)
    assert result["operation"]["error"] == "refreshed https://[REDACTED]@git.example/repo.git"


@pytest.mark.asyncio
async def test_wait_for_operation_scrubs_credentials_on_disconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            raise httpx.ConnectError("connection reset")

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            yield ""  # pragma: no cover - never reached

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
                "status": "running",
                "operation_id": "op-1",
                "error": "disconnected https://user:recovered@git.example/repo.git",
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is False
    assert result["disconnected"] is True
    assert "recovered" not in str(result)
    assert result["operation"]["error"] == "disconnected https://[REDACTED]@git.example/repo.git"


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
        "ai_triage_candidates": None,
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
        "ai_triage_candidates": None,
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
        "ai_triage_candidates": None,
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
        "ai_triage_candidates": None,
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
    assert result["operation"]["result"] == {"total_violations": 7, "patches": [{"path": "a.yml"}]}
    assert "total_violations" not in result["operation"]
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
        "ai_triage_candidates": None,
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
        "ai_triage_candidates": None,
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
        "ai_triage_candidates": None,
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


@pytest.mark.asyncio
async def test_get_operation_scrubs_truncated_legacy_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(_method: str, _path: str, _payload: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "operation_id": "op-1",
            "status": "failed",
            # Legacy Gateway diagnostic: the 60-char truncation cut the
            # userinfo "@", so only whole-tail redaction removes the fragment.
            "error": "Invalid repository URL for authentication: https://user:" + "x" * 47,
        }

    monkeypatch.setattr(server, "_call", fake_call)

    result = await server.get_operation("project-1")
    assert result["error"] == "Invalid repository URL for authentication: [REDACTED]"
    assert "xxxxxxxx" not in str(result)


@pytest.mark.asyncio
async def test_wait_for_operation_timeout_path_scrubs_truncated_legacy_diagnostics(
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
                'data: {"status":"running","operation_id":"op-1","error":"Invalid repository URL for authentication: https://user:'
                + "z" * 47
                + '"}',
                "",
            ):
                yield line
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

    result = await server.wait_for_operation("project-1", 1)
    assert result["terminal"] is False
    assert result["timed_out"] is True
    assert result["operation"]["error"] == "Invalid repository URL for authentication: [REDACTED]"
    assert "zzzzzzzz" not in str(result)


@pytest.mark.asyncio
async def test_start_project_scan_rejects_remediation_options() -> None:
    # A check must not be able to flip into remediation: assess_pause lets a
    # timed-out begin window commit Tier 1 fixes without an approval call,
    # and interactive only governs remediation gates.
    for options in (
        {"assess_pause": True},
        {"interactive": True},
        {"assess_pause": False, "interactive": False},
    ):
        with pytest.raises(ValueError, match="start_remediation"):
            await server.start_project_scan("project-1", options)


@pytest.mark.asyncio
async def test_approve_proposals_requires_gate_id() -> None:
    # Enumerated proposal IDs can repeat across rounds; the gate ID is the
    # only value scoping an approval to the reviewed round, so it must be
    # supplied even for an empty selection.
    with pytest.raises(ValueError, match="approval_gate_id"):
        await server.approve_proposals("project-1", ["p-1"], "")
    with pytest.raises(ValueError, match="approval_gate_id"):
        await server.approve_proposals("project-1", [], "  ")


@pytest.mark.asyncio
async def test_wait_for_operation_reports_superseded_on_opening_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-2"}',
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
            raise AssertionError("superseded opening must not read the replacement further")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5, operation_id="op-1") == {
        "terminal": False,
        "superseded": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_reports_superseded_on_nonterminal_close(monkeypatch: pytest.MonkeyPatch) -> None:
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
            return {"status": "running", "operation_id": "op-2"}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5, operation_id="op-1") == {
        "terminal": False,
        "superseded": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_reports_superseded_on_disconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            raise httpx.ConnectError("connection refused")
            yield ""  # pragma: no cover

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
            return {"status": "running", "operation_id": "op-2"}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5, operation_id="op-1") == {
        "terminal": False,
        "disconnected": True,
        "superseded": True,
        "operation": None,
    }


@pytest.mark.asyncio
async def test_wait_for_operation_binding_passes_when_operation_matches(monkeypatch: pytest.MonkeyPatch) -> None:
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
            return {"status": "completed", "operation_id": "op-1"}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5, operation_id="op-1")
    assert result["terminal"] is True
    assert result["operation"]["operation_id"] == "op-1"


@pytest.mark.asyncio
async def test_wait_for_operation_terminal_merge_prefers_persisted_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                # The stream opens before any progress is recorded; the
                # persisted snapshot carries the progress appended while
                # the scan ran and must not be overwritten by the opening
                # (empty) list.
                "event: snapshot",
                'data: {"status":"running","operation_id":"op-1","progress":[]}',
                "",
                "event: result",
                'data: {"total_violations":4}',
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
                "progress": [{"message": "cloned"}],
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["operation"]["progress"] == [{"message": "cloned"}]
    assert result["operation"]["previous"] == "running"
    assert result["operation"]["result"] == {"total_violations": 4}


@pytest.mark.asyncio
async def test_wait_for_operation_reads_trailing_detail_events(monkeypatch: pytest.MonkeyPatch) -> None:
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
                'data: {"status":"pr_submitted","previous":"running"}',
                "",
                # Trailing detail events the Gateway forwards after the
                # terminal status change, before closing the stream.
                "event: result",
                'data: {"total_violations":2}',
                "",
                "event: pr_created",
                'data: {"pr_url":"https://git.example/pull/42"}',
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
                "status": "pr_submitted",
                "operation_id": "op-1",
                "result": {"total_violations": 7},
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    assert await server.wait_for_operation("project-1", 5) == {
        "event": "status_changed",
        "terminal": True,
        "operation": {
            "status": "pr_submitted",
            "operation_id": "op-1",
            "previous": "running",
            "result": {"total_violations": 2},
            "pr_url": "https://git.example/pull/42",
        },
    }


@pytest.mark.asyncio
async def test_wait_for_operation_terminal_snapshot_survives_same_id_refresh(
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
                # The stream opens on an already-completed operation; another
                # client then moves the same operation into PR submission.
                "event: snapshot",
                'data: {"status":"completed","operation_id":"op-1","progress":[{"message":"scanned"}]}',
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
                "status": "submitting_pr",
                "operation_id": "op-1",
                "progress": [{"message": "submitting"}],
            }

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert result["operation"]["status"] == "completed"
    # Only the observed status is preserved from the opening snapshot; the
    # fresher progress from the same-id refresh enriches the merged result.
    assert result["operation"]["progress"] == [{"message": "submitting"}]


@pytest.mark.asyncio
async def test_wait_for_operation_keeps_trailing_result_when_enrichment_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A trailing ``result`` event must survive on its own: the enrichment
    # snapshot can fail or time out, and the recomposed terminal is then
    # the only payload the caller receives.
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
                'data: {"status":"completed","operation_id":"op-1"}',
                "",
                "event: result",
                'data: {"total_violations":3,"files_scanned":12}',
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
            raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert result["operation"]["status"] == "completed"
    assert result["operation"]["result"] == {"total_violations": 3, "files_scanned": 12}


@pytest.mark.asyncio
async def test_wait_for_operation_clean_close_reports_terminal_snapshot_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The stream can close just before the terminal status is queued; the
    # refresh then observes a finished operation, and the returned flag
    # must match what the opening-snapshot path reports for the same status.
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
            return {"status": "completed", "operation_id": "op-1"}

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 5)
    assert result["terminal"] is True
    assert result["operation"]["status"] == "completed"


@pytest.mark.asyncio
async def test_wait_for_operation_timeout_returns_last_observed_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The timeout payload must report the last status the stream delivered
    # for the bound operation, not the state the stream opened on.
    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"status":"applying","operation_id":"op-1","progress":[{"message":"start"}]}',
                "",
                "event: status_changed",
                'data: {"status":"awaiting_ai_triage","previous":"applying","operation_id":"op-1"}',
                "",
            ):
                yield line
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
            raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.wait_for_operation("project-1", 1)
    assert result["terminal"] is False
    assert result["timed_out"] is True
    assert result["operation"]["status"] == "awaiting_ai_triage"
    assert result["operation"]["operation_id"] == "op-1"
    assert result["operation"]["progress"] == [{"message": "start"}]


@pytest.mark.asyncio
async def test_get_project_violations_scrubs_credential_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "total": 2,
            "items": [
                {
                    "id": "finding-1",
                    "rule_id": "yaml-structure",
                    "path": "tasks/main.yml",
                    "original_yaml": (
                        "src: https://user:secretpw@repo.example # galaxy role\n"
                        "password: literal-hunter2\n"
                        "api_key=inline-secret"
                    ),
                },
                {
                    "id": "finding-2",
                    "rule_id": "yaml-clean",
                    "path": "tasks/other.yml",
                    "original_yaml": "src: https://galaxy.example/role",
                },
            ],
        }

    monkeypatch.setattr(server, "_call", fake_call)

    page = await server.get_project_violations("project-1", limit=50, offset=0)
    assert page["items"][0]["id"] == "finding-1"
    assert page["items"][0]["path"] == "tasks/main.yml"
    assert page["items"][0]["original_yaml"] == (
        "src: https://[REDACTED]@repo.example # galaxy role\npassword: [REDACTED]\napi_key=[REDACTED]"
    )
    assert page["items"][1]["original_yaml"] == "src: https://galaxy.example/role"
    assert "secretpw" not in str(page)
    assert "literal-hunter2" not in str(page)
    assert "inline-secret" not in str(page)


@pytest.mark.asyncio
async def test_get_project_graph_omits_credential_bearing_node_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    # Task options, variables, environment, and raw source YAML can repeat
    # literal credentials that no URL scrubber catches, so the MCP graph
    # view keeps only node identity, location, and module fields.
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "version": 1,
            "nodes": [
                {
                    "id": "node-1",
                    "data": {
                        "file_path": "tasks/deploy.yml",
                        "line_start": 3,
                        "line_end": 8,
                        "name": "clone with literal-hunter2",
                        "module": "ansible.builtin.git",
                        "role_fqcn": None,
                        "module_options": {
                            "repo": "https://user:secretpw@repo.example/org/repo.git",
                            "password": "literal-hunter2",
                        },
                        "variables": {"vault_password": "literal-hunter2"},
                        "environment": {"API_TOKEN": "literal-hunter2"},
                        "yaml_lines": ["- name: clone repo", "  ansible.builtin.git:", "    password: literal-hunter2"],
                    },
                },
                {
                    "id": "node-2",
                    "data": {
                        "file_path": "tasks/fetch.yml",
                        "line_start": 1,
                        "line_end": 2,
                        "name": "fetch package",
                        "module": "ansible.builtin.get_url",
                    },
                },
            ],
            "edges": [
                {
                    "source": "node-1",
                    "target": "node-2",
                    "edge_type": "CONTAINS",
                    "position": 0,
                    "dynamic": False,
                    "conditional": True,
                    "when_expr": "password == 'literal-hunter2'",
                    "tags": ["literal-hunter2"],
                    "role_invocation": {"module_defaults": {"password": "literal-hunter2"}},
                }
            ],
            "execution_edges": [{"source": "node-1", "target": "node-2", "when_expr": "literal-hunter2"}],
        }

    monkeypatch.setattr(server, "_call", fake_call)

    graph = await server.get_project_graph("project-1")
    node = graph["nodes"][0]
    assert node["id"] == "node-1"
    assert node["data"] == {
        "file_path": "tasks/deploy.yml",
        "line_start": 3,
        "line_end": 8,
        "module": "ansible.builtin.git",
        "role_fqcn": None,
    }
    for dropped in ("module_options", "variables", "environment", "yaml_lines", "name"):
        assert dropped not in node["data"]
    assert graph["nodes"][1]["data"]["module"] == "ansible.builtin.get_url"
    assert graph["edges"] == [
        {
            "source": "node-1",
            "target": "node-2",
            "edge_type": "CONTAINS",
            "position": 0,
            "dynamic": False,
            "conditional": True,
        }
    ]
    assert graph["execution_edges"] == [{"source": "node-1", "target": "node-2"}]
    assert "secretpw" not in str(graph)
    assert "literal-hunter2" not in str(graph)

    async def fake_unexpected(*_args: object, **_kwargs: object) -> dict[str, Any]:
        return {"version": 1, "message": "password: literal-hunter2"}

    monkeypatch.setattr(server, "_call", fake_unexpected)
    with pytest.raises(ValueError, match="unexpected graph"):
        await server.get_project_graph("project-1")


@pytest.mark.asyncio
async def test_update_draft_proposals_scrubs_credential_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        assert method == "PATCH"
        return {
            "operation_id": "op-1",
            "proposals": [
                {
                    "id": "prop-1",
                    "status": "approved",
                    "diff_hunk": "+ url: https://user:secretpw@repo.example/x.yml\n+ password: literal-hunter2",
                    "before_text": "url: https://user:secretpw@repo.example # was here",
                },
                {
                    "id": "prop-2",
                    "status": "rejected",
                    "diff_hunk": "+ url: https://galaxy.example/x.yml",
                },
            ],
        }

    monkeypatch.setattr(server, "_call", fake_call)

    updated = await server.update_draft_proposals("project-1", [{"id": "prop-1", "status": "approved"}])
    assert updated["proposals"][0]["id"] == "prop-1"
    assert updated["proposals"][0]["status"] == "approved"
    assert updated["proposals"][0]["diff_hunk"] == (
        "+ url: https://[REDACTED]@repo.example/x.yml\n+ password: [REDACTED]"
    )
    assert updated["proposals"][0]["before_text"] == "url: https://[REDACTED]@repo.example # was here"
    assert updated["proposals"][1]["diff_hunk"] == "+ url: https://galaxy.example/x.yml"
    assert "secretpw" not in str(updated)
    assert "literal-hunter2" not in str(updated)


@pytest.mark.asyncio
async def test_list_galaxy_servers_strips_legacy_url_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return [
            {
                "id": "gs-1",
                "name": "legacy",
                "url": "https://user:pass@galaxy.example/api/",
                "auth_url": "",
            },
            {
                "id": "gs-2",
                "name": "modern",
                "url": "https://galaxy2.example/api/",
                "auth_url": "https://client:secret@sso.example/oauth2/token",
            },
        ]

    monkeypatch.setattr(server, "_call", fake_call)

    servers = await server.list_galaxy_servers()
    assert servers[0]["url"] == "https://galaxy.example/api/"
    assert servers[0]["id"] == "gs-1"
    assert servers[1]["url"] == "https://galaxy2.example/api/"
    assert servers[1]["auth_url"] == "https://sso.example/oauth2/token"
    assert "user:pass" not in str(servers)
    assert "client:secret" not in str(servers)


@pytest.mark.asyncio
async def test_get_proposals_scrubs_credential_urls_in_proposal_bodies(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "awaiting_approval",
            "approval_gate_id": "gate-1",
            "approval_gate_open": True,
            "proposals": [
                {
                    "id": "prop-1",
                    "before_text": "url: https://user:secretpw@repo.example/x.yml\npassword: literal-hunter2",
                    "after_text": "url: https://user:secretpw@repo.example/y.yml",
                    "diff_hunk": "- url: https://user:secretpw@repo.example/x.yml\n- token: abc123",
                }
            ],
        }

    monkeypatch.setattr(server, "_call", fake_call)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is False
    assert result["approval_gate_id"] == "gate-1"
    assert result["proposals"][0]["id"] == "prop-1"
    assert result["proposals"][0]["before_text"] == ("url: https://[REDACTED]@repo.example/x.yml\npassword: [REDACTED]")
    assert result["proposals"][0]["after_text"] == "url: https://[REDACTED]@repo.example/y.yml"
    assert result["proposals"][0]["diff_hunk"] == ("- url: https://[REDACTED]@repo.example/x.yml\n- token: [REDACTED]")
    assert "secretpw" not in str(result)
    assert "literal-hunter2" not in str(result)
    assert "abc123" not in str(result)


@pytest.mark.asyncio
async def test_get_proposals_scrubs_credential_urls_from_stream_events(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "applying",
            "approval_gate_id": "gate-1",
            "approval_gate_open": False,
            "proposals": [],
        }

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
                '"approval_gate_id":"gate-1","approval_gate_open":false,"proposals":[]}',
                "",
                "event: proposals",
                'data: {"approval_gate_id":"gate-2","approval_gate_open":true,'
                '"proposals":[{"id":"prop-1",'
                '"before_text":"url: https://user:secretpw@repo.example/x.yml",'
                '"after_text":"url: https://user:secretpw@repo.example # trailing comment",'
                '"diff_hunk":"- url: https://user:secretpw@repo.example\\n+ url: https://galaxy.example"}]}',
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
            return {"status": "awaiting_approval", "proposals": []}

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is False
    assert result["proposals"][0]["id"] == "prop-1"
    assert result["proposals"][0]["before_text"] == "url: https://[REDACTED]@repo.example/x.yml"
    assert result["proposals"][0]["after_text"] == "url: https://[REDACTED]@repo.example # trailing comment"
    assert (
        result["proposals"][0]["diff_hunk"] == "- url: https://[REDACTED]@repo.example\n+ url: https://galaxy.example"
    )
    assert "secretpw" not in str(result)


@pytest.mark.asyncio
async def test_get_proposals_stale_event_cannot_reopen_resolved_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "applying",
            "approval_gate_id": "gate-1",
            "approval_gate_open": False,
            "proposals": [],
        }

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                # The opening snapshot already reports the gate resolved...
                "event: snapshot",
                'data: {"operation_id":"op-1","status":"awaiting_approval",'
                '"approval_gate_id":"gate-1","approval_gate_open":false,"proposals":[]}',
                "",
                # ...but a proposals event queued before the snapshot is
                # delivered after it and still carries the open gate.
                "event: proposals",
                'data: {"approval_gate_id":"gate-1","approval_gate_open":true,"proposals":[{"id":"prop-1"}]}',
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
            return {
                "operation_id": "op-1",
                "status": "awaiting_approval",
                "approval_gate_id": "gate-1",
                "approval_gate_open": False,
                "proposals": [],
            }

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is True
    assert result["approval_gate_open"] is False
    assert result["proposals"] == []


@pytest.mark.asyncio
async def test_get_proposals_accepts_new_round_gate_after_resolved_one(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "applying",
            "approval_gate_id": "gate-1",
            "approval_gate_open": False,
            "proposals": [],
        }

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
                '"approval_gate_id":"gate-1","approval_gate_open":false,"proposals":[]}',
                "",
                # A genuinely new round carries a different gate id and must
                # still end the wait as ready.
                "event: proposals",
                'data: {"approval_gate_id":"gate-2","approval_gate_open":true,"proposals":[{"id":"prop-2"}]}',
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
            return {"status": "awaiting_approval", "proposals": []}

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is False
    assert result["approval_gate_id"] == "gate-2"
    assert result["approval_gate_open"] is True
    assert result["proposals"] == [{"id": "prop-2"}]


@pytest.mark.asyncio
async def test_get_proposals_returns_at_existing_ai_triage_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    # An operation already paused for AI selections must return immediately:
    # the Gateway holds a bounded escalate window, and waiting it out would
    # escalate every candidate without the caller's selections.
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "awaiting_ai_triage",
            "approval_gate_id": None,
            "approval_gate_open": False,
            "proposals": [],
            "ai_triage_candidates": [{"path": "tasks/main.yml", "rule_ids": ["yaml-structure"]}],
        }

    monkeypatch.setattr(server, "_call", fake_call)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is False
    assert result["status"] == "awaiting_ai_triage"
    assert result["ai_triage_candidates"] == [{"path": "tasks/main.yml", "rule_ids": ["yaml-structure"]}]


@pytest.mark.asyncio
async def test_get_proposals_returns_when_stream_reports_ai_triage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
        return {
            "operation_id": "op-1",
            "status": "applying",
            "approval_gate_id": None,
            "approval_gate_open": False,
            "proposals": [],
        }

    class FakeResponse:
        is_error = False

        async def __aenter__(self) -> FakeResponse:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            return None

        async def aiter_lines(self) -> Any:
            for line in (
                "event: snapshot",
                'data: {"operation_id":"op-1","status":"applying","approval_gate_open":false,"proposals":[]}',
                "",
                "event: status_changed",
                'data: {"status":"awaiting_ai_triage","previous":"applying"}',
                "",
                "event: ai_triage",
                'data: {"candidates":[{"path":"tasks/main.yml","rule_ids":["yaml-structure"]}]}',
                "",
            ):
                yield line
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

        async def get(self, path: str) -> dict[str, Any]:
            return {"status": "applying", "proposals": []}

        def stream(self, *_args: object, **_kwargs: object) -> FakeResponse:
            return FakeResponse()

    monkeypatch.setattr(server, "_call", fake_call)
    monkeypatch.setattr(server, "GatewayClient", FakeGateway)

    result = await server.get_proposals("project-1", timeout_seconds=5)
    assert result["proposals_pending"] is False
    assert result["status"] == "awaiting_ai_triage"
    assert result["operation_id"] == "op-1"
    assert result["ai_triage_candidates"] == [{"path": "tasks/main.yml", "rule_ids": ["yaml-structure"]}]


@pytest.mark.asyncio
async def test_get_project_violations_rejects_unsafe_scan_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append((method, path))
        return {"ok": True}

    monkeypatch.setattr(server, "_call", fake_call)

    # A dot segment would be normalized away, turning the pinned read into
    # the unpinned latest-scan route.
    for bad in ("..", ".", "scan/../../violations", ""):
        with pytest.raises(ValueError):
            await server.get_project_violations("project-1", scan_id=bad)
    assert calls == []


@pytest.mark.asyncio
async def test_get_project_violations_quotes_scan_id_segment(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    async def fake_call(method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        calls.append((method, path))
        return {"ok": True}

    monkeypatch.setattr(server, "_call", fake_call)

    assert await server.get_project_violations("project-1", scan_id="scan 42#x") == {"ok": True}
    assert calls == [("GET", "/api/v1/projects/project-1/scans/scan%2042%23x/violations?limit=50&offset=0")]
