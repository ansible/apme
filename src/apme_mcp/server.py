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

from apme_mcp.gateway_client import (
    GatewayClient,
    GatewayError,
    path_segment,
    project_path,
    scrub_embedded_credentials,
    strip_url_credentials,
)

logger = logging.getLogger(__name__)
mcp = MCPServer("apme")
_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "expired", "pr_submitted"})

# The Gateway's AI-triage pause: the operation waits for explicit
# ``escalate_ai`` selections inside a bounded escalate window, so callers
# must regain control while the window is still open.
_AWAITING_AI_TRIAGE = "awaiting_ai_triage"

# Grace window for trailing detail events (``result`` counts, ``pr_created``
# pull-request URLs) that the Gateway forwards after a terminal
# ``status_changed`` before closing the stream.
_TRAILING_EVENT_GRACE_S = 5.0

# Structural fields kept in the sanitized graph view. Repository-derived
# fields (module options, variables, environment, raw source, task names,
# edge conditions/tags, role invocation defaults) can repeat literal credential
# values that no URL scrubber catches, so only structural fields cross this
# boundary.
_GRAPH_NODE_DATA_FIELDS = frozenset({"file_path", "line_start", "line_end", "module", "role_fqcn"})
_GRAPH_EDGE_FIELDS = frozenset({"source", "target", "edge_type", "position", "dynamic", "conditional"})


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
        if not isinstance(snapshot, dict):
            return None
        # Operation diagnostics may echo credential-bearing URLs from
        # Gateway-side failures; scrub before the payload leaves the boundary.
        scrubbed: dict[str, Any] = scrub_embedded_credentials(snapshot)
        return scrubbed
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
    base: dict[str, Any] | None,
    captured_result: dict[str, Any] | None,
) -> dict[str, Any]:
    """Layer a terminal delta over a base snapshot into one payload.

    The opening SSE snapshot and any ``result`` event come from the same
    stream — and therefore the same operation — as the terminal delta, so
    they are safe fallback bases when the persisted snapshot cannot be
    fetched or belongs to a different operation. When the persisted
    snapshot does match, it is passed as the base instead: the Gateway
    appends progress while the scan runs, so the persisted snapshot's
    fields can be fresher than the opening ones. Delta fields win.

    Args:
        delta: Terminal event fields; wins over base fields.
        base: Snapshot for the streamed operation — the opening SSE
            snapshot, or the matching persisted snapshot when available.
        captured_result: ``result`` event payload with counts and patches.

    Returns:
        The composed terminal operation payload.
    """
    merged: dict[str, Any] = {}
    if base is not None:
        merged.update(base)
    if captured_result is not None:
        existing_result = merged.get("result")
        merged["result"] = (
            {**existing_result, **captured_result} if isinstance(existing_result, dict) else dict(captured_result)
        )
    return {**merged, **delta}


def _proposals_ready(snapshot: dict[str, Any]) -> bool:
    """Return whether the snapshot state ends the proposal wait.

    A round is ready when the operation pauses at an open approval gate
    (``approval_gate_open`` true), pauses for explicit AI selections
    (``awaiting_ai_triage`` — the Gateway holds a bounded escalate window,
    so the caller must regain control to send ``escalate_ai`` within it),
    or reaches a terminal status. The status alone is not sufficient
    otherwise: after ``POST /approve`` resolves the gate the operation
    stays ``awaiting_approval`` until Engine acknowledges, and a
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
    if status == _AWAITING_AI_TRIAGE:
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
    """Return Galaxy server records with credentials stripped from their URLs.

    The Gateway validates both ``url`` and ``auth_url`` against embedded
    userinfo now, but older builds stored ``auth_url`` exactly as submitted
    — OIDC token endpoints historically embedded ``client_id:client_secret``
    — so rows saved by older builds can still carry credentials in either
    field. Both are stripped on the way out; those secrets must not reach
    the MCP host.

    Args:
        payload: Decoded list of Galaxy server records, a single record, or
            any other JSON value.

    Returns:
        The records with sanitized ``url``/``auth_url`` values; other values
        unchanged.
    """
    if isinstance(payload, list):
        return [_sanitize_galaxy_servers(item) for item in payload]
    if not isinstance(payload, dict):
        return payload
    sanitized = dict(payload)
    for key in ("url", "auth_url"):
        value = sanitized.get(key)
        if isinstance(value, str) and value:
            sanitized[key] = strip_url_credentials(value)
    return sanitized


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
            Remediation-only options are rejected: ``assess_pause`` would
            let a timed-out begin window flip the check into remediation
            (applying Tier 1 fixes without an approval call), and
            ``interactive`` only governs remediation gates. Call
            :func:`start_remediation` to assess before remediating.

    Returns:
        Gateway operation metadata.

    Raises:
        ValueError: If ``options`` contains remediation-only keys.
    """
    rejected = sorted(set(options or {}) & {"assess_pause", "interactive"})
    if rejected:
        raise ValueError(
            f"start_project_scan runs a check only; {', '.join(rejected)} control remediation. "
            "Use start_remediation to assess before remediating."
        )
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
        The current Gateway operation snapshot with credential-bearing
        URLs scrubbed from diagnostics.
    """
    return scrub_embedded_credentials(await _call("GET", project_path(project_id, "/operation")))


@mcp.tool()
async def wait_for_operation(project_id: str, timeout_seconds: int = 30, operation_id: str | None = None) -> Any:
    """Wait on Gateway SSE until operation terminal or timeout; never cancels it.

    The budget covers the stream and every snapshot request the wait
    performs: snapshot enrichment runs only within the remaining budget, and
    a terminal event observed before the deadline is reported even when
    enrichment cannot finish. A terminal event is recorded immediately, then
    the wait reads the trailing detail events the Gateway forwards before
    closing the stream (``result`` counts, ``pr_created`` with the
    pull-request URL) within a short grace window bounded by the remaining
    budget; the recorded terminal survives a stream that never closes.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).
        operation_id: Optional operation identifier from the tool that
            started the operation. When supplied, the wait binds to that
            operation: the Gateway stream and every fallback snapshot are
            keyed by project, so a newer operation started by another
            client would otherwise be reported as the result. If the
            project's current operation no longer matches, the wait
            returns ``superseded`` instead of the replacement's state.

    Returns:
        The terminal event and operation, or a non-terminal result when the
        wait times out or the Gateway stream disconnects. Terminal results
        carry the streamed counts and patches when the persisted snapshot
        cannot be fetched or belongs to a different operation. A timeout
        reports the last observed state — nonterminal status changes seen
        on the stream update the recorded state — and never cancels the
        operation. When ``operation_id`` is supplied and the project's
        current operation no longer matches it, the result carries
        ``superseded`` instead of the replacement operation's state.
        Credential-bearing URLs are scrubbed from operation diagnostics on
        every return path.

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
        # Set whenever ``terminal`` is set; the empty default only satisfies
        # the type checker on paths that never reach the merge below.
        terminal_delta: dict[str, Any] = {}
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
                    lines = response.aiter_lines()
                    async for event_name, payload in _iter_sse_events(lines):
                        if payload is None:
                            continue
                        # Every event payload may carry Gateway diagnostics
                        # that echo credential-bearing URLs; scrub before any
                        # part of a payload can reach the returned result.
                        payload = scrub_embedded_credentials(payload)
                        if event_name == "snapshot":
                            # The opening snapshot binds every following delta to
                            # the operation this stream is attached to.
                            observed = payload
                            if operation_id is not None and payload.get("operation_id") != operation_id:
                                # The project's current operation was replaced
                                # after the caller started theirs; report the
                                # substitution instead of streaming the
                                # replacement as if it were the requested result.
                                return {
                                    "terminal": False,
                                    "superseded": True,
                                    "operation": None,
                                }
                            if payload.get("status") in _TERMINAL_STATUSES:
                                # Preserve the observed terminal status separately
                                # in ``terminal_delta``: a same-id refresh can
                                # show a later phase (e.g. ``submitting_pr``) of
                                # the operation the waiter already watched
                                # complete, and only the status must win — the
                                # refresh still enriches every other field
                                # (progress and the like).
                                terminal_delta = {"status": payload["status"]}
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
                            # Nonterminal progress: record the freshest state of
                            # the bound operation so the timeout payload reports
                            # the last observed status, not the opening snapshot.
                            event_operation = payload.get("operation_id")
                            if operation_id is None or event_operation is None or event_operation == operation_id:
                                base = observed if observed is not None else {}
                                observed = {**base, **payload}
                            continue
                        terminal_delta = payload
                        terminal = _compose_terminal_event(payload, observed, captured_result)
                        terminal_event = event_name
                        break
                    if terminal is not None:
                        # The Gateway queues trailing detail events behind a
                        # terminal ``status_changed`` — ``result`` counts and
                        # ``pr_created`` with the pull-request URL — and closes
                        # the stream after forwarding them. Keep reading the
                        # same stream within a short grace bounded by the
                        # remaining budget; a stream that never closes or a
                        # budget overrun keeps the terminal already recorded.
                        try:
                            loop = asyncio.get_running_loop()
                            async with asyncio.timeout_at(min(deadline, loop.time() + _TRAILING_EVENT_GRACE_S)):
                                async for event_name, payload in _iter_sse_events(lines):
                                    if payload is None:
                                        continue
                                    payload = scrub_embedded_credentials(payload)
                                    if event_name == "result":
                                        captured_result = payload
                                        # Recompose so a trailing result is kept
                                        # even when the enrichment snapshot
                                        # fails, times out, or belongs to
                                        # another operation and the terminal
                                        # recorded here is the one returned.
                                        terminal = _compose_terminal_event(terminal_delta, observed, captured_result)
                                    elif event_name == "pr_created":
                                        # Trailing PR details enrich the recorded
                                        # terminal; the recorded status itself
                                        # never changes.
                                        terminal_delta = {**terminal_delta, **payload}
                                        terminal = _compose_terminal_event(terminal_delta, observed, captured_result)
                        except (TimeoutError, httpx.HTTPError):
                            pass
                if terminal is not None:
                    # Enrich with the persisted snapshot when it still matches the
                    # streamed operation; the recorded terminal event survives a
                    # failed or mismatched snapshot and a budget overrun. The
                    # persisted snapshot replaces the opening fields (the Gateway
                    # appends progress while the scan runs, so the opening list
                    # can be staler); the captured result and the terminal delta
                    # still win — they share the terminal event's stream.
                    snapshot = await _operation_snapshot(gateway, project_id)
                    if (
                        snapshot is not None
                        and observed is not None
                        and snapshot.get("operation_id") == observed.get("operation_id")
                    ):
                        terminal = _compose_terminal_event(terminal_delta, snapshot, captured_result)
                    return {"event": terminal_event, "terminal": True, "operation": terminal}
                # The stream closed without a terminal event; report the freshest
                # state available within the remaining budget. The recovered
                # snapshot can already be terminal — the operation finished
                # between the last streamed event and the refresh — so the flag
                # is derived from its status, matching what the opening-snapshot
                # path reports for the same state.
                refreshed = await _operation_snapshot(gateway, project_id)
                if operation_id is not None and (
                    refreshed is not None and refreshed.get("operation_id") != operation_id
                ):
                    # The project's current operation was replaced mid-wait.
                    return {
                        "terminal": False,
                        "superseded": True,
                        "operation": None,
                    }
                fallback = refreshed if refreshed is not None else observed
                return {
                    "terminal": fallback is not None and fallback.get("status") in _TERMINAL_STATUSES,
                    "operation": fallback,
                }
        except TimeoutError:
            if terminal is not None:
                return {"event": terminal_event, "terminal": True, "operation": terminal}
            return {"terminal": False, "timed_out": True, "operation": observed}
        except (httpx.HTTPError, GatewayError):
            refreshed = await _bounded_snapshot(gateway, project_id, deadline)
            if operation_id is not None and (refreshed is not None and refreshed.get("operation_id") != operation_id):
                # The project's current operation was replaced mid-wait.
                return {
                    "terminal": False,
                    "disconnected": True,
                    "superseded": True,
                    "operation": None,
                }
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
    scan_id: str | None = None,
) -> Any:
    """Get a page of findings for a project scan.

    Args:
        project_id: Project identifier.
        limit: Maximum findings to return (1-500).
        offset: Zero-based offset into the result set.
        scan_id: Optional scan identifier to pin the read to one completed
            run. Without it the latest scan is served, and a newer scan
            finishing mid-paging can change later pages — pin the scan_id
            from the completed operation to page a stable result set.

    Returns:
        A page of finding records, each carrying its ``scan_id``. Finding
        text comes from repository content, so credential-bearing URLs are
        scrubbed before the page leaves the boundary; finding IDs and paths
        are preserved.

    Raises:
        ValueError: If ``limit`` or ``offset`` is outside the supported
            range, or ``scan_id`` is not a safe path segment (empty, a dot
            segment, or containing a slash).
    """
    if limit < 1 or limit > 500:
        raise ValueError("limit must be between 1 and 500")
    if offset < 0:
        raise ValueError("offset must be non-negative")
    if scan_id is None:
        path = f"{project_path(project_id, '/violations')}?limit={limit}&offset={offset}"
    else:
        scan_segment = path_segment(scan_id, name="scan_id")
        path = f"{project_path(project_id, f'/scans/{scan_segment}/violations')}?limit={limit}&offset={offset}"
    return scrub_embedded_credentials(await _call("GET", path))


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
        A sanitized view of the latest content graph: node identities,
        location fields, and structural edge fields are preserved, while
        repository-derived node fields (module options, variables,
        environment, raw task source, task names, task state) and edge
        conditions/tags/role defaults are omitted — literal credential
        values in those fields survive no URL scrubber, so they never
        cross this boundary.

    Raises:
        ValueError: If the Gateway returns an unexpected graph payload.
    """
    graph = await _call("GET", project_path(project_id, "/graph"))
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise ValueError("Gateway returned an unexpected graph payload")
    nodes: list[dict[str, Any]] = []
    for node in graph["nodes"]:
        if not isinstance(node, dict):
            continue
        data = node.get("data")
        safe_data: dict[str, Any] = (
            {key: value for key, value in data.items() if key in _GRAPH_NODE_DATA_FIELDS}
            if isinstance(data, dict)
            else {}
        )
        nodes.append({"id": node.get("id"), "data": safe_data})
    raw_edges = graph.get("edges")
    edges = [
        {key: edge[key] for key in _GRAPH_EDGE_FIELDS if key in edge}
        for edge in (raw_edges if isinstance(raw_edges, list) else [])
        if isinstance(edge, dict)
    ]
    raw_execution_edges = graph.get("execution_edges")
    execution_edges = [
        {key: edge[key] for key in ("source", "target") if key in edge}
        for edge in (raw_execution_edges if isinstance(raw_execution_edges, list) else [])
        if isinstance(edge, dict)
    ]
    view: dict[str, Any] = {
        "version": graph.get("version"),
        "nodes": nodes,
        "edges": edges,
        "execution_edges": execution_edges,
    }
    return scrub_embedded_credentials(view)


@mcp.tool()
async def get_proposals(project_id: str, timeout_seconds: int = 30) -> Any:
    """Wait for current remediation proposals, or report that they remain pending.

    The budget covers the initial read, the stream, and any refresh. A round
    is ready only when the operation pauses at an open approval gate,
    pauses for explicit AI selections (``awaiting_ai_triage`` — control
    returns so the caller can escalate within the Gateway's window), or
    reaches a terminal status, so a still-applying previous round is never
    reported as ready, and a proposals event queued before the opening
    snapshot cannot reopen a gate that a later snapshot already reported
    resolved.

    Args:
        project_id: Project identifier.
        timeout_seconds: Maximum seconds to wait (1-600).

    Returns:
        Current proposals with a pending flag, falling back to the last known
        state when the Gateway stream times out or disconnects. An
        ``awaiting_ai_triage`` result carries the AI-triage candidates when
        the stream delivered them; otherwise read them with ``get_operation``.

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
        payload = {
            "operation_id": snapshot.get("operation_id"),
            "status": snapshot.get("status"),
            "proposals": proposals,
            "approval_gate_id": snapshot.get("approval_gate_id"),
            "approval_gate_open": snapshot.get("approval_gate_open"),
            "ai_triage_candidates": snapshot.get("ai_triage_candidates"),
            "proposals_pending": pending,
        }
        # Proposal bodies come from project YAML and can embed
        # credential-bearing URLs; scrub every return path (initial GET,
        # SSE, refresh) while preserving proposal ids and gate fields.
        scrubbed: dict[str, Any] = scrub_embedded_credentials(payload)
        return scrubbed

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
                            base = observed if observed is not None else {}
                            merged = {
                                **base,
                                **event,
                                "status": "awaiting_approval",
                            }
                            if (
                                base.get("approval_gate_id") is not None
                                and base.get("approval_gate_id") == event.get("approval_gate_id")
                                and not base.get("approval_gate_open")
                                and merged.get("approval_gate_open")
                            ):
                                # A proposals event queued before the opening
                                # snapshot can be delivered after another client
                                # resolved the same gate: the snapshot was taken
                                # later and already reports the resolution, so
                                # the stale event must not reopen the round. A
                                # genuinely new round carries a different gate id
                                # and still ends the wait.
                                merged["approval_gate_open"] = base.get("approval_gate_open")
                            if _proposals_ready(merged):
                                return result(merged)
                            observed = merged
                            continue
                        if event_name == "ai_triage":
                            # The Gateway paused the operation for explicit AI
                            # selections; return control immediately so the
                            # caller can send ``escalate_ai`` within the
                            # Gateway's bounded escalate window. A missed
                            # ``status_changed`` is covered by the same pause
                            # on the opening snapshot or the final refresh.
                            base = observed if observed is not None else {}
                            return result(
                                {
                                    **base,
                                    "status": _AWAITING_AI_TRIAGE,
                                    "ai_triage_candidates": event.get("candidates"),
                                }
                            )
                        if event.get("status") in _TERMINAL_STATUSES:
                            base = observed if observed is not None else {}
                            return result({**base, **event})
                        if event.get("status") == _AWAITING_AI_TRIAGE:
                            # Gateway broadcasts status_changed before the
                            # ai_triage event carrying candidates; keep
                            # reading so the same wait returns them.
                            base = observed if observed is not None else {}
                            observed = {**base, **event}
                            continue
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
async def approve_proposals(project_id: str, approved_ids: list[str], approval_gate_id: str) -> Any:
    """Approve exactly supplied proposal IDs; never auto-approves omitted proposals.

    The request opts into strict unknown-id handling: when every named id
    is unknown to the current round the Gateway rejects with 409 instead of
    committing decline-all, so a stale proposal list cannot silently decline
    the currently-open round.

    Args:
        project_id: Project identifier.
        approved_ids: Proposal IDs to approve.
        approval_gate_id: Approval gate identifier from the current
            ``get_proposals`` result. Required for every approval,
            including an empty selection: enumerated proposal IDs can
            repeat across rounds, so the gate ID is the only value that
            scopes the decision to the reviewed round — the Gateway
            rejects superseded rounds with 409 instead of committing the
            approval against a later one.

    Returns:
        Gateway operation metadata.

    Raises:
        ValueError: If ``approval_gate_id`` is empty.
    """
    if not approval_gate_id.strip():
        raise ValueError("approval_gate_id is required: pass the approval_gate_id from get_proposals")
    payload: dict[str, Any] = {
        "approved_ids": approved_ids,
        "strict_unknown_ids": True,
        "approval_gate_id": approval_gate_id,
    }
    return await _call("POST", project_path(project_id, "/operation/approve"), payload)


@mcp.tool()
async def update_draft_proposals(project_id: str, updates: list[dict[str, str]]) -> Any:
    """Update proposal working-set statuses without applying fixes.

    Args:
        project_id: Project identifier.
        updates: Proposal status updates for the working set.

    Returns:
        Gateway operation metadata. The response echoes the updated rows
        with their stored diff content, so credential-bearing URLs are
        scrubbed before it leaves the boundary; proposal IDs and updated
        statuses are preserved.
    """
    return scrub_embedded_credentials(
        await _call("PATCH", project_path(project_id, "/operation/proposals"), {"updates": updates})
    )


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
