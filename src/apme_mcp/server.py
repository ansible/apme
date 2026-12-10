"""APME MCP server backed by the Gateway REST API."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from typing import Any

import httpx
from mcp.server import MCPServer

from apme_mcp.gateway_client import GatewayClient, GatewayError, project_path

logger = logging.getLogger(__name__)
mcp = MCPServer("apme")
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired", "pr_submitted"})


async def _call(method: str, path: str, payload: dict[str, Any] | None = None) -> Any:
    async with GatewayClient() as gateway:
        return await gateway.request(method, path, json=payload) if payload is not None else await gateway.get(path)


async def _iter_sse_events(lines: AsyncIterator[str]) -> AsyncIterator[tuple[str, dict[str, Any] | None]]:
    """Yield ``(event_name, payload)`` for each dispatched Gateway SSE message.

    Payloads that do not decode to a JSON object yield ``None``; the event
    name resets to ``message`` after each dispatched message.

    Args:
        lines: Raw lines from a Gateway SSE response body.

    Yields:
        tuple[str, dict[str, Any] | None]: SSE event name and decoded JSON
        payload, or ``None`` for non-object payloads.
    """
    event_name = "message"
    data_lines: list[str] = []
    async for line in lines:
        if line.startswith("event:"):
            event_name = line.partition(":")[2].strip()
        elif line.startswith("data:"):
            data_lines.append(line.partition(":")[2].lstrip())
        elif not line and data_lines:
            raw = "\n".join(data_lines)
            data_lines = []
            try:
                payload: Any = json.loads(raw)
            except json.JSONDecodeError:
                payload = None
            yield event_name, payload if isinstance(payload, dict) else None
            event_name = "message"


async def _operation_snapshot(gateway: GatewayClient, project_id: str) -> dict[str, Any] | None:
    """Fetch the current operation snapshot without raising.

    Args:
        gateway: Client used for the snapshot request.
        project_id: Project whose operation snapshot is fetched.

    Returns:
        The snapshot, or ``None`` when the Gateway is unreachable.
    """
    with contextlib.suppress(httpx.HTTPError, GatewayError):
        snapshot = await gateway.get(project_path(project_id, "/operation"))
        return snapshot if isinstance(snapshot, dict) else None
    return None


async def _merge_terminal_snapshot(
    gateway: GatewayClient,
    project_id: str,
    payload: dict[str, Any],
    observed_operation_id: str | None,
) -> dict[str, Any]:
    """Reconcile a terminal ``status_changed`` delta with a Gateway snapshot.

    Gateway status deltas omit ``operation_id``, so snapshot fields merge only
    when the snapshot matches the operation observed on the stream; terminal
    event fields remain authoritative. Snapshot failures keep the event.

    Args:
        gateway: Client used for the best-effort snapshot fetch.
        project_id: Project whose current operation snapshot is fetched.
        payload: Terminal event fields; wins over snapshot fields.
        observed_operation_id: Operation ID captured from the initial snapshot.

    Returns:
        The terminal payload, enriched with matching snapshot fields.
    """
    snapshot = await _operation_snapshot(gateway, project_id)
    event_operation_id = payload.get("operation_id")
    expected_operation_id = (
        observed_operation_id
        if observed_operation_id is not None
        else event_operation_id
        if isinstance(event_operation_id, str)
        else None
    )
    if (
        expected_operation_id is not None
        and isinstance(snapshot, dict)
        and snapshot.get("operation_id") == expected_operation_id
    ):
        return {**snapshot, **payload}
    return payload


@mcp.tool()
async def list_projects() -> Any:
    """List projects registered in APME.

    Returns:
        Gateway project records.
    """
    return await _call("GET", "/api/v1/projects")


@mcp.tool()
async def get_project(project_id: str) -> Any:
    """Get one project by ID.

    Args:
        project_id: Project identifier.

    Returns:
        The Gateway project record.
    """
    return await _call("GET", project_path(project_id))


@mcp.tool()
async def create_project(
    name: str,
    repo_url: str,
    branch: str = "main",
    scm_provider: str | None = None,
    scm_token: str | None = None,
    requirements_token: str | None = None,
) -> Any:
    """Create a repository-backed project; credentials are never returned.

    Args:
        name: Display name for the project.
        repo_url: Repository URL to scan.
        branch: Branch to analyze.
        scm_provider: Optional SCM provider identifier.
        scm_token: Optional repository access token.
        requirements_token: Optional requirements-scanning token.

    Returns:
        The created Gateway project record.
    """
    payload: dict[str, Any] = {"name": name, "repo_url": repo_url, "branch": branch}
    for key, value in (
        ("scm_provider", scm_provider),
        ("scm_token", scm_token),
        ("requirements_token", requirements_token),
    ):
        if value is not None:
            payload[key] = value
    return await _call("POST", "/api/v1/projects", payload)


@mcp.tool()
async def list_galaxy_servers() -> Any:
    """List configured Galaxy servers.

    Returns:
        Gateway Galaxy server settings.
    """
    return await _call("GET", "/api/v1/settings/galaxy-servers")


@mcp.tool()
async def create_galaxy_server(
    name: str,
    url: str,
    token: str = "",
    auth_url: str = "",
    validate_certs: bool | None = None,
) -> Any:
    """Add a Galaxy server; token is accepted for setup but never returned.

    Args:
        name: Galaxy server display name.
        url: Galaxy server URL.
        token: Optional API token for the server.
        auth_url: Optional OIDC auth URL for the server.
        validate_certs: Optional TLS certificate validation override.

    Returns:
        The created Galaxy server settings.
    """
    payload: dict[str, Any] = {"name": name, "url": url, "token": token, "auth_url": auth_url}
    if validate_certs is not None:
        payload["validate_certs"] = validate_certs
    return await _call("POST", "/api/v1/settings/galaxy-servers", payload)


@mcp.tool()
async def start_project_scan(project_id: str, options: dict[str, Any] | None = None) -> Any:
    """Start asynchronous check scan for a project.

    Args:
        project_id: Project identifier.
        options: Optional scan options forwarded to the Gateway.

    Returns:
        Gateway operation metadata.
    """
    return await _call("POST", project_path(project_id, "/operation"), {"action": "check", "options": options or {}})


@mcp.tool()
async def start_remediation(
    project_id: str,
    options: dict[str, Any] | None = None,
    abandon_working_set: bool = False,
) -> Any:
    """Start asynchronous remediation without approving proposals.

    Args:
        project_id: Registered project identifier.
        options: Optional Gateway remediation options; ``assess_pause`` is
            always forced to true so proposals pause for explicit approval.
        abandon_working_set: Discard an existing interactive draft before starting.

    Returns:
        Gateway operation metadata.
    """
    remediation_options = dict(options or {})
    remediation_options["assess_pause"] = True
    return await _call(
        "POST",
        project_path(project_id, "/operation"),
        {
            "action": "remediate",
            "options": remediation_options,
            "abandon_working_set": abandon_working_set,
        },
    )


@mcp.tool()
async def get_operation(project_id: str) -> Any:
    """Read current operation snapshot for a project.

    Args:
        project_id: Project identifier.

    Returns:
        The current Gateway operation snapshot.
    """
    return await _call("GET", project_path(project_id, "/operation"))


@mcp.tool()
async def wait_for_operation(project_id: str, timeout_seconds: int = 30) -> Any:
    """Wait on Gateway SSE until operation terminal or timeout; never cancels it.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).

    Returns:
        The terminal event and operation, or a non-terminal result when the
        wait times out or the Gateway stream disconnects.

    Raises:
        ValueError: If ``timeout_seconds`` is outside the supported range.
        GatewayError: If the operation stream responds with an error status;
            reported to the caller as a disconnected result.
    """
    if timeout_seconds < 1 or timeout_seconds > 600:
        raise ValueError("timeout_seconds must be between 1 and 600")
    path = project_path(project_id, "/operation/events")
    async with GatewayClient() as gateway:
        try:
            async with asyncio.timeout(timeout_seconds):
                stream_timeout = httpx.Timeout(30.0, read=None)
                async with gateway.client.stream(
                    "GET", path, headers={"Accept": "text/event-stream"}, timeout=stream_timeout
                ) as response:
                    if response.is_error:
                        raise GatewayError(response.status_code, path, "operation stream returned an error status")
                    observed_operation_id: str | None = None
                    async for event_name, payload in _iter_sse_events(response.aiter_lines()):
                        if payload is None:
                            continue
                        if event_name == "snapshot":
                            snapshot_operation_id = payload.get("operation_id")
                            if isinstance(snapshot_operation_id, str):
                                observed_operation_id = snapshot_operation_id
                        # Gateway ``result`` events carry counts and patches without a
                        # status field; the Gateway always follows them with a
                        # terminal ``status_changed``, so only status-bearing events
                        # (and ``pr_created``) decide terminality here.
                        if event_name not in {"snapshot", "status_changed", "pr_created"}:
                            continue
                        if event_name != "pr_created" and payload.get("status") not in _TERMINAL_STATUSES:
                            continue
                        if event_name == "status_changed":
                            payload = await _merge_terminal_snapshot(
                                gateway, project_id, payload, observed_operation_id
                            )
                        return {"event": event_name, "terminal": True, "operation": payload}
        except TimeoutError:
            return {
                "terminal": False,
                "timed_out": True,
                "operation": await _operation_snapshot(gateway, project_id),
            }
        except (httpx.HTTPError, GatewayError):
            return {
                "terminal": False,
                "disconnected": True,
                "operation": await _operation_snapshot(gateway, project_id),
            }
    return {"terminal": False, "operation": await _call("GET", project_path(project_id, "/operation"))}


@mcp.tool()
async def get_project_violations(
    project_id: str,
    limit: int = 50,
    offset: int = 0,
) -> Any:
    """Get a page of findings for the latest project scan.

    Args:
        project_id: Project identifier.
        limit: Maximum findings to return (1-500).
        offset: Zero-based offset into the result set.

    Returns:
        A page of finding records for the latest scan.

    Raises:
        ValueError: If ``limit`` or ``offset`` is outside the supported range.
    """
    if limit < 1 or limit > 500:
        raise ValueError("limit must be between 1 and 500")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    path = f"{project_path(project_id, '/violations')}?limit={limit}&offset={offset}"
    return await _call("GET", path)


@mcp.tool()
async def get_project_activity(project_id: str) -> Any:
    """Get persisted scan and remediation activity for a project.

    Args:
        project_id: Project identifier.

    Returns:
        Persisted activity records.
    """
    return await _call("GET", project_path(project_id, "/activity"))


@mcp.tool()
async def get_project_dependencies(project_id: str) -> Any:
    """Get latest collection, Python package, and ansible-core dependencies.

    Args:
        project_id: Project identifier.

    Returns:
        The latest dependency inventory.
    """
    return await _call("GET", project_path(project_id, "/dependencies"))


@mcp.tool()
async def get_project_sbom(project_id: str) -> Any:
    """Get latest project SBOM data.

    Args:
        project_id: Project identifier.

    Returns:
        The latest SBOM record.
    """
    return await _call("GET", project_path(project_id, "/sbom"))


@mcp.tool()
async def get_project_graph(project_id: str) -> Any:
    """Get latest project content graph.

    Args:
        project_id: Project identifier.

    Returns:
        The latest content graph record.
    """
    return await _call("GET", project_path(project_id, "/graph"))


@mcp.tool()
async def get_proposals(project_id: str, timeout_seconds: int = 30) -> Any:
    """Wait for current remediation proposals, or report that they remain pending.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).

    Returns:
        Current proposals with a pending flag, falling back to the last known
        snapshot when the Gateway stream times out or disconnects.

    Raises:
        ValueError: If ``timeout_seconds`` is outside the supported range.
        GatewayError: If the proposal stream responds with an error status;
            reported to the caller as a pending result.
    """
    if timeout_seconds < 1 or timeout_seconds > 600:
        raise ValueError("timeout_seconds must be between 1 and 600")

    path = project_path(project_id, "/operation")
    terminal_statuses = _TERMINAL_STATUSES

    def result(snapshot: dict[str, Any], *, pending: bool = False) -> dict[str, Any]:
        proposals = snapshot.get("proposals", [])
        return {
            "operation_id": snapshot.get("operation_id"),
            "status": snapshot.get("status"),
            "proposals": proposals,
            "approval_gate_id": snapshot.get("approval_gate_id"),
            "proposals_pending": pending,
        }

    snapshot = await _call("GET", path)
    if snapshot.get("status") == "awaiting_approval" or snapshot.get("proposals"):
        return result(snapshot)
    if snapshot.get("status") in terminal_statuses:
        return result(snapshot)

    async with GatewayClient() as gateway:
        try:
            async with asyncio.timeout(timeout_seconds):
                stream_timeout = httpx.Timeout(30.0, read=None)
                async with gateway.client.stream(
                    "GET", f"{path}/events", headers={"Accept": "text/event-stream"}, timeout=stream_timeout
                ) as response:
                    if response.is_error:
                        raise GatewayError(response.status_code, path, "proposal stream returned an error status")
                    async for event_name, event in _iter_sse_events(response.aiter_lines()):
                        if event is None:
                            continue
                        if event_name == "proposals":
                            merged = {**snapshot, **event, "status": event.get("status", "awaiting_approval")}
                            return result(merged)
                        if event.get("status") in terminal_statuses:
                            return result({**snapshot, **event})
        except (TimeoutError, httpx.HTTPError, GatewayError):
            pass

        # Best-effort refresh; keep the initial snapshot when the Gateway cannot
        # be reached so the pending result still reports last-known state.
        with contextlib.suppress(httpx.HTTPError, GatewayError):
            snapshot = await gateway.get(path)
        pending = snapshot.get("status") not in terminal_statuses and not snapshot.get("proposals")
        return result(snapshot, pending=pending)


@mcp.tool()
async def begin_remediate(project_id: str) -> Any:
    """Advance an assessed operation into remediation.

    Args:
        project_id: Project identifier.

    Returns:
        Gateway operation metadata.
    """
    return await _call("POST", project_path(project_id, "/operation/begin-remediate"), {})


@mcp.tool()
async def approve_proposals(project_id: str, approved_ids: list[str], approval_gate_id: str | None = None) -> Any:
    """Approve exactly supplied proposal IDs; never auto-approves omitted proposals.

    Args:
        project_id: Project identifier.
        approved_ids: Proposal IDs to approve.
        approval_gate_id: Optional approval gate identifier.

    Returns:
        Gateway operation metadata.
    """
    payload: dict[str, Any] = {"approved_ids": approved_ids}
    if approval_gate_id is not None:
        payload["approval_gate_id"] = approval_gate_id
    return await _call("POST", project_path(project_id, "/operation/approve"), payload)


@mcp.tool()
async def update_draft_proposals(project_id: str, updates: list[dict[str, str]]) -> Any:
    """Update proposal working-set statuses without applying fixes.

    Args:
        project_id: Project identifier.
        updates: Proposal status updates for the working set.

    Returns:
        Gateway operation metadata.
    """
    return await _call("PATCH", project_path(project_id, "/operation/proposals"), {"updates": updates})


@mcp.tool()
async def escalate_ai(project_id: str, targets: list[dict[str, Any]]) -> Any:
    """Send explicitly selected paths and rule IDs to AI remediation.

    Args:
        project_id: Project identifier.
        targets: Explicit path and rule ID selections to escalate.

    Returns:
        Gateway operation metadata.
    """
    return await _call("POST", project_path(project_id, "/operation/escalate-ai"), {"targets": targets})


@mcp.tool()
async def cancel_operation(project_id: str) -> Any:
    """Cancel the active project operation.

    Args:
        project_id: Project identifier.

    Returns:
        Gateway operation metadata.
    """
    return await _call("POST", project_path(project_id, "/operation/cancel"), {})


@mcp.tool()
async def submit_remediation(
    project_id: str,
    branch_name: str | None = None,
    create_pr: bool = False,
    title: str | None = None,
    body: str | None = None,
) -> Any:
    """Submit completed remediation to SCM; PR creation is opt-in.

    Args:
        project_id: Project identifier.
        branch_name: Optional target branch for the submission.
        create_pr: Whether to open a pull request after submitting.
        title: Optional pull request title.
        body: Optional pull request body.

    Returns:
        Gateway submission metadata.
    """
    payload: dict[str, Any] = {"create_pr": create_pr}
    for key, value in (("branch_name", branch_name), ("title", title), ("body", body)):
        if value is not None:
            payload[key] = value
    return await _call("POST", project_path(project_id, "/operation/submit"), payload)


def main() -> None:
    """Run stdio MCP transport."""
    logging.basicConfig(level=os.getenv("APME_MCP_LOG_LEVEL", "WARNING"), stream=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
