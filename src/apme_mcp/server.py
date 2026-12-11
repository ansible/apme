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

from apme_mcp.gateway_client import GatewayClient, GatewayError, project_path, strip_url_credentials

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


async def _bounded_snapshot(
    gateway: GatewayClient,
    project_id: str,
    deadline: float,
) -> dict[str, Any] | None:
    """Fetch the operation snapshot with at most the remaining wait budget.

    Args:
        gateway: Client used for the snapshot request.
        project_id: Project whose operation snapshot is fetched.
        deadline: Absolute loop-time deadline for the whole tool call.

    Returns:
        The snapshot, or ``None`` when no budget remains or the Gateway is
        unreachable.
    """
    if deadline - asyncio.get_running_loop().time() <= 0:
        return None
    try:
        async with asyncio.timeout_at(deadline):
            return await _operation_snapshot(gateway, project_id)
    except TimeoutError:
        return None


def _compose_terminal_event(
    delta: dict[str, Any],
    observed: dict[str, Any] | None,
    captured_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Layer stream-observed state and a terminal delta into one payload.

    The opening SSE snapshot and any ``result`` event come from the same
    stream — and therefore the same operation — as the terminal delta, so
    they are safe fallback bases when the persisted snapshot cannot be
    fetched or belongs to a different operation. Delta fields win.

    Args:
        delta: Terminal event fields; wins over base fields.
        observed: Opening SSE snapshot for the streamed operation.
        captured_result: ``result`` event payload with counts and patches.

    Returns:
        The composed terminal operation payload.
    """
    base: dict[str, Any] = {}
    if observed is not None:
        base.update(observed)
    if captured_result is not None:
        base.update(captured_result)
    return {**base, **delta}


def _proposals_ready(snapshot: dict[str, Any]) -> bool:
    """Return whether the snapshot state ends the proposal wait.

    A round is ready when the operation pauses at an open approval gate
    (``approval_gate_open`` true) or reaches a terminal status. The status
    alone is not sufficient: after ``POST /approve`` resolves the gate the
    operation stays ``awaiting_approval`` until Engine acknowledges, and a
    non-empty proposal list can also outlive its round while the Gateway
    applies an approved one — reporting either as ready would hand the
    caller a stale or already-approved round. ``approval_gate_id`` carries
    only the round identity (it survives resolution so approvals can be
    scoped), so it must not be used as the readiness signal.

    Args:
        snapshot: Operation snapshot or event payload.

    Returns:
        True when the wait should report the current state as ready.
    """
    status = snapshot.get("status")
    if status in _TERMINAL_STATUSES:
        return True
    return bool(snapshot.get("approval_gate_open"))


def _sanitize_project(record: Any) -> Any:
    """Return a project record with credentials stripped from ``repo_url``.

    The Gateway stores the clone URL as submitted; HTTPS URLs may embed
    userinfo credentials, which must not reach the MCP host.

    Args:
        record: Decoded project record, or any other JSON value.

    Returns:
        The record with a sanitized ``repo_url``; other values unchanged.
    """
    if not isinstance(record, dict):
        return record
    repo_url = record.get("repo_url")
    if isinstance(repo_url, str):
        return {**record, "repo_url": strip_url_credentials(repo_url)}
    return record


def _sanitize_galaxy_servers(payload: Any) -> Any:
    """Return Galaxy server records with credentials stripped from ``auth_url``.

    The Gateway validates ``url`` against embedded userinfo but stores
    ``auth_url`` exactly as submitted, and OIDC token endpoints frequently
    embed ``client_id:client_secret`` — those must not reach the MCP host.

    Args:
        payload: Decoded list of Galaxy server records, a single record, or
            any other JSON value.

    Returns:
        The records with sanitized ``auth_url`` values; other values unchanged.
    """
    if isinstance(payload, list):
        return [_sanitize_galaxy_servers(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    auth_url = payload.get("auth_url")
    if isinstance(auth_url, str) and auth_url:
        return {**payload, "auth_url": strip_url_credentials(auth_url)}
    return payload


@mcp.tool()
async def list_projects(limit: int = 50, offset: int = 0) -> Any:
    """List a page of projects registered in APME.

    Args:
        limit: Maximum projects to return (1-200).
        offset: Zero-based offset into the result set.

    Returns:
        Gateway project records with credentials stripped from ``repo_url``.

    Raises:
        ValueError: If ``limit`` or ``offset`` is outside the supported range.
    """
    if limit < 1 or limit > 200:
        raise ValueError("limit must be between 1 and 200")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    records = await _call("GET", f"/api/v1/projects?limit={limit}&offset={offset}")
    if isinstance(records, list):
        return [_sanitize_project(record) for record in records]
    if isinstance(records, dict) and isinstance(records.get("items"), list):
        return {**records, "items": [_sanitize_project(record) for record in records["items"]]}
    return records


@mcp.tool()
async def get_project(project_id: str) -> Any:
    """Get one project by ID.

    Args:
        project_id: Project identifier.

    Returns:
        The Gateway project record with credentials stripped from ``repo_url``.
    """
    return _sanitize_project(await _call("GET", project_path(project_id)))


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
        The created Gateway project record with credentials stripped from
        ``repo_url``.
    """
    payload: dict[str, Any] = {"name": name, "repo_url": repo_url, "branch": branch}
    for key, value in (
        ("scm_provider", scm_provider),
        ("scm_token", scm_token),
        ("requirements_token", requirements_token),
    ):
        if value is not None:
            payload[key] = value
    return _sanitize_project(await _call("POST", "/api/v1/projects", payload))


@mcp.tool()
async def list_galaxy_servers() -> Any:
    """List configured Galaxy servers.

    Returns:
        Gateway Galaxy server settings with credentials stripped from
        ``auth_url``.
    """
    return _sanitize_galaxy_servers(await _call("GET", "/api/v1/settings/galaxy-servers"))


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
        The created Galaxy server settings with credentials stripped from
        ``auth_url``.
    """
    payload: dict[str, Any] = {"name": name, "url": url, "token": token, "auth_url": auth_url}
    if validate_certs is not None:
        payload["validate_certs"] = validate_certs
    return _sanitize_galaxy_servers(await _call("POST", "/api/v1/settings/galaxy-servers", payload))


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
        options: Optional Gateway remediation options; ``assess_pause`` and
            ``interactive`` are always forced to true so Tier 1 proposals
            pause at an approval gate instead of being auto-applied when
            the assessment finishes.
        abandon_working_set: Discard an existing interactive draft before starting.

    Returns:
        Gateway operation metadata.
    """
    remediation_options = dict(options or {})
    remediation_options["assess_pause"] = True
    remediation_options["interactive"] = True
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

    The budget covers the stream and every snapshot request the wait
    performs: snapshot enrichment runs only within the remaining budget, and
    a terminal event observed before the deadline is reported even when
    enrichment cannot finish.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).

    Returns:
        The terminal event and operation, or a non-terminal result when the
        wait times out or the Gateway stream disconnects. Terminal results
        carry the streamed counts and patches when the persisted snapshot
        cannot be fetched or belongs to a different operation.

    Raises:
        ValueError: If ``timeout_seconds`` is outside the supported range.
        GatewayError: If the operation stream responds with an error status;
            reported to the caller as a disconnected result.
    """
    if timeout_seconds < 1 or timeout_seconds > 600:
        raise ValueError("timeout_seconds must be between 1 and 600")
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    path = project_path(project_id, "/operation/events")
    async with GatewayClient() as gateway:
        terminal: dict[str, Any] | None = None
        terminal_event = "message"
        observed: dict[str, Any] | None = None
        captured_result: dict[str, Any] | None = None
        try:
            async with asyncio.timeout_at(deadline):
                stream_timeout = httpx.Timeout(30.0, read=None)
                async with gateway.client.stream(
                    "GET", path, headers={"Accept": "text/event-stream"}, timeout=stream_timeout
                ) as response:
                    if response.is_error:
                        raise GatewayError(response.status_code, path, "operation stream returned an error status")
                    async for event_name, payload in _iter_sse_events(response.aiter_lines()):
                        if payload is None:
                            continue
                        if event_name == "snapshot":
                            # The opening snapshot binds every following delta to
                            # the operation this stream is attached to.
                            observed = payload
                            if payload.get("status") in _TERMINAL_STATUSES:
                                terminal = payload
                                terminal_event = event_name
                                break
                            continue
                        if event_name == "result":
                            # ``result`` events carry counts and patches without a
                            # status field; the Gateway follows them with a
                            # terminal ``status_changed``, so they are kept as
                            # fallback data rather than deciding terminality.
                            captured_result = payload
                            continue
                        if event_name not in {"status_changed", "pr_created"}:
                            continue
                        if event_name != "pr_created" and payload.get("status") not in _TERMINAL_STATUSES:
                            continue
                        terminal = _compose_terminal_event(payload, observed, captured_result)
                        terminal_event = event_name
                        break
                if terminal is not None:
                    # Enrich with the persisted snapshot when it still matches the
                    # streamed operation; the recorded terminal event survives a
                    # failed or mismatched snapshot and a budget overrun.
                    snapshot = await _operation_snapshot(gateway, project_id)
                    if (
                        snapshot is not None
                        and observed is not None
                        and snapshot.get("operation_id") == observed.get("operation_id")
                    ):
                        terminal = {**snapshot, **terminal}
                    return {"event": terminal_event, "terminal": True, "operation": terminal}
                # The stream closed without a terminal event; report the freshest
                # state available within the remaining budget.
                refreshed = await _operation_snapshot(gateway, project_id)
                return {
                    "terminal": False,
                    "operation": refreshed if refreshed is not None else observed,
                }
        except TimeoutError:
            if terminal is not None:
                return {"event": terminal_event, "terminal": True, "operation": terminal}
            return {"terminal": False, "timed_out": True, "operation": observed}
        except (httpx.HTTPError, GatewayError):
            refreshed = await _bounded_snapshot(gateway, project_id, deadline)
            return {
                "terminal": False,
                "disconnected": True,
                "operation": refreshed if refreshed is not None else observed,
            }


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

    The budget covers the initial read, the stream, and any refresh. A round
    is ready only when the operation pauses at an open approval gate or
    reaches a terminal status, so a still-applying previous round is never
    reported as ready.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).

    Returns:
        Current proposals with a pending flag, falling back to the last known
        state when the Gateway stream times out or disconnects.

    Raises:
        ValueError: If ``timeout_seconds`` is outside the supported range.
        GatewayError: If the initial operation read fails, or the proposal
            stream responds with an error status; the stream error is
            reported to the caller as a pending result.
    """
    if timeout_seconds < 1 or timeout_seconds > 600:
        raise ValueError("timeout_seconds must be between 1 and 600")
    deadline = asyncio.get_running_loop().time() + timeout_seconds
    path = project_path(project_id, "/operation")

    def result(snapshot: dict[str, Any], *, pending: bool = False) -> dict[str, Any]:
        proposals = snapshot.get("proposals", [])
        return {
            "operation_id": snapshot.get("operation_id"),
            "status": snapshot.get("status"),
            "proposals": proposals,
            "approval_gate_id": snapshot.get("approval_gate_id"),
            "approval_gate_open": snapshot.get("approval_gate_open"),
            "proposals_pending": pending,
        }

    try:
        async with asyncio.timeout_at(deadline):
            snapshot = await _call("GET", path)
    except TimeoutError:
        return result({}, pending=True)
    if not isinstance(snapshot, dict):
        snapshot = {}
    if _proposals_ready(snapshot):
        return result(snapshot)

    async with GatewayClient() as gateway:
        observed: dict[str, Any] | None = None
        try:
            async with asyncio.timeout_at(deadline):
                stream_timeout = httpx.Timeout(30.0, read=None)
                async with gateway.client.stream(
                    "GET", f"{path}/events", headers={"Accept": "text/event-stream"}, timeout=stream_timeout
                ) as response:
                    if response.is_error:
                        raise GatewayError(response.status_code, path, "proposal stream returned an error status")
                    async for event_name, event in _iter_sse_events(response.aiter_lines()):
                        if event is None:
                            continue
                        if event_name == "snapshot":
                            # Rebind to the operation this stream is attached to;
                            # deltas from the stream never merge over an earlier
                            # REST snapshot of a different operation.
                            observed = event
                            if _proposals_ready(event):
                                return result(event)
                            continue
                        if event_name == "proposals":
                            # A proposals delta ends the wait only when it carries
                            # an open approval gate; otherwise record it and keep
                            # waiting for the gate or a terminal status.
                            merged = {
                                **(observed if observed is not None else {}),
                                **event,
                                "status": "awaiting_approval",
                            }
                            if _proposals_ready(merged):
                                return result(merged)
                            observed = merged
                            continue
                        if event.get("status") in _TERMINAL_STATUSES:
                            base = observed if observed is not None else {}
                            return result({**base, **event})
        except (TimeoutError, httpx.HTTPError, GatewayError):
            pass

        # Best-effort refresh within the remaining budget; keep the freshest
        # known state when the Gateway cannot be reached so the pending result
        # still reports last-known state.
        refreshed = await _bounded_snapshot(gateway, project_id, deadline)
        latest = refreshed if refreshed is not None else (observed if observed is not None else snapshot)
        return result(latest, pending=not _proposals_ready(latest))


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
        approval_gate_id: Optional approval gate identifier. Pass the
            ``approval_gate_id`` from the current ``get_proposals`` result to
            scope the decision to that round; the Gateway then rejects
            superseded rounds with 409 instead of declining the open one.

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
