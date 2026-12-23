"""Gateway REST/WebSocket API composition root (ADR-029, ADR-037, ADR-052).

Domain routes live in ``routes_*`` modules; this module owns the shared
``/api/v1`` router, health endpoint, and compatibility re-exports.
"""

from __future__ import annotations

import asyncio
import logging
import os

from fastapi import APIRouter, HTTPException

from apme_gateway._galaxy_proxy_sync import get_sync_status
from apme_gateway.api.router_common import (
    _compute_violation_trend as _compute_violation_trend,
)
from apme_gateway.api.router_common import (
    _compute_violation_trend_from_points as _compute_violation_trend_from_points,
)
from apme_gateway.api.router_common import (
    _normalize_scm_provider as _normalize_scm_provider,
)
from apme_gateway.api.router_common import (
    _override_out as _override_out,
)
from apme_gateway.api.router_common import (
    _parse_requirements_files as _parse_requirements_files,
)
from apme_gateway.api.router_common import (
    _primary_override as _primary_override,
)
from apme_gateway.api.router_common import (
    _proposals_for_activity as _proposals_for_activity,
)
from apme_gateway.api.router_common import (
    _require_scm_provider_for_repo as _require_scm_provider_for_repo,
)
from apme_gateway.api.router_common import (
    _resolved_enabled as _resolved_enabled,
)
from apme_gateway.api.router_common import (
    _resolved_severity as _resolved_severity,
)
from apme_gateway.api.router_common import (
    _severity_label_from_int as _severity_label_from_int,
)
from apme_gateway.api.router_common import (
    _to_activity_summary as _to_activity_summary,
)
from apme_gateway.api.router_common import (
    _to_galaxy_schema as _to_galaxy_schema,
)
from apme_gateway.api.router_common import (
    _to_rule_detail as _to_rule_detail,
)
from apme_gateway.api.router_common import (
    _to_rule_list_item as _to_rule_list_item,
)
from apme_gateway.api.router_common import (
    _to_violation_detail as _to_violation_detail,
)
from apme_gateway.api.router_common import (
    _trend_label as _trend_label,
)
from apme_gateway.api.router_common import (
    _violation_fingerprint as _violation_fingerprint,
)
from apme_gateway.api.router_common import router as router_common_router
from apme_gateway.api.routes_activity import (
    ai_acceptance_endpoint as ai_acceptance_endpoint,
)
from apme_gateway.api.routes_activity import (
    dashboard_rankings as dashboard_rankings,
)
from apme_gateway.api.routes_activity import (
    dashboard_summary_endpoint as dashboard_summary_endpoint,
)
from apme_gateway.api.routes_activity import (
    delete_activity as delete_activity,
)
from apme_gateway.api.routes_activity import (
    get_activity_detail as get_activity_detail,
)
from apme_gateway.api.routes_activity import (
    get_session_detail as get_session_detail,
)
from apme_gateway.api.routes_activity import (
    list_active_operations as list_active_operations,
)
from apme_gateway.api.routes_activity import (
    list_activity as list_activity,
)
from apme_gateway.api.routes_activity import (
    list_sessions as list_sessions,
)
from apme_gateway.api.routes_activity import (
    remediation_rates_endpoint as remediation_rates_endpoint,
)
from apme_gateway.api.routes_activity import router as routes_activity_router
from apme_gateway.api.routes_activity import (
    session_trend_endpoint as session_trend_endpoint,
)
from apme_gateway.api.routes_activity import (
    top_violations as top_violations,
)
from apme_gateway.api.routes_notifications import (
    delete_notification_endpoint as delete_notification_endpoint,
)
from apme_gateway.api.routes_notifications import (
    list_notifications_endpoint as list_notifications_endpoint,
)
from apme_gateway.api.routes_notifications import (
    mark_all_notifications_read_endpoint as mark_all_notifications_read_endpoint,
)
from apme_gateway.api.routes_notifications import (
    mark_notification_read_endpoint as mark_notification_read_endpoint,
)
from apme_gateway.api.routes_notifications import (
    notification_stream as notification_stream,
)
from apme_gateway.api.routes_notifications import router as routes_notifications_router
from apme_gateway.api.routes_projects import (
    create_project as create_project,
)
from apme_gateway.api.routes_projects import (
    dep_health_summary as dep_health_summary,
)
from apme_gateway.api.routes_projects import (
    get_collection_detail as get_collection_detail,
)
from apme_gateway.api.routes_projects import (
    get_project_detail as get_project_detail,
)
from apme_gateway.api.routes_projects import (
    get_python_package_detail as get_python_package_detail,
)
from apme_gateway.api.routes_projects import (
    list_collection_projects as list_collection_projects,
)
from apme_gateway.api.routes_projects import (
    list_collections as list_collections,
)
from apme_gateway.api.routes_projects import (
    list_project_activity as list_project_activity,
)
from apme_gateway.api.routes_projects import (
    list_project_violations as list_project_violations,
)
from apme_gateway.api.routes_projects import (
    list_projects as list_projects,
)
from apme_gateway.api.routes_projects import (
    list_python_packages as list_python_packages,
)
from apme_gateway.api.routes_projects import (
    lookup_project_by_repo_url as lookup_project_by_repo_url,
)
from apme_gateway.api.routes_projects import (
    project_dep_health_summary as project_dep_health_summary,
)
from apme_gateway.api.routes_projects import (
    project_dependencies_endpoint as project_dependencies_endpoint,
)
from apme_gateway.api.routes_projects import (
    project_graph_endpoint as project_graph_endpoint,
)
from apme_gateway.api.routes_projects import (
    project_sbom_endpoint as project_sbom_endpoint,
)
from apme_gateway.api.routes_projects import (
    project_trend_endpoint as project_trend_endpoint,
)
from apme_gateway.api.routes_projects import router as routes_projects_router
from apme_gateway.api.routes_projects import (
    update_project as update_project,
)
from apme_gateway.api.routes_rules import (
    delete_rule_config as delete_rule_config,
)
from apme_gateway.api.routes_rules import (
    get_rule_endpoint as get_rule_endpoint,
)
from apme_gateway.api.routes_rules import (
    list_rules_endpoint as list_rules_endpoint,
)
from apme_gateway.api.routes_rules import (
    put_rule_config as put_rule_config,
)
from apme_gateway.api.routes_rules import router as routes_rules_router
from apme_gateway.api.routes_rules import (
    rule_stats_endpoint as rule_stats_endpoint,
)
from apme_gateway.api.routes_suppressions import (
    create_suppression_endpoint as create_suppression_endpoint,
)
from apme_gateway.api.routes_suppressions import (
    delete_suppression_endpoint as delete_suppression_endpoint,
)
from apme_gateway.api.routes_suppressions import (
    list_suppressions_endpoint as list_suppressions_endpoint,
)
from apme_gateway.api.routes_suppressions import router as routes_suppressions_router
from apme_gateway.api.routes_system import (
    create_galaxy_server as create_galaxy_server,
)
from apme_gateway.api.routes_system import (
    delete_galaxy_server as delete_galaxy_server,
)
from apme_gateway.api.routes_system import (
    get_galaxy_server as get_galaxy_server,
)
from apme_gateway.api.routes_system import (
    list_ai_models as list_ai_models,
)
from apme_gateway.api.routes_system import (
    list_galaxy_servers as list_galaxy_servers,
)
from apme_gateway.api.routes_system import router as routes_system_router
from apme_gateway.api.routes_system import (
    update_galaxy_server as update_galaxy_server,
)
from apme_gateway.api.routes_ws import (
    project_operate_ws as project_operate_ws,
)
from apme_gateway.api.routes_ws import router as routes_ws_router
from apme_gateway.api.routes_ws import (
    session_ws as session_ws,
)
from apme_gateway.api.schemas import (
    ComponentHealth,
    HealthStatus,
)
from apme_gateway.db import get_database_type, get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)

try:
    from importlib.metadata import version as _pkg_version  # noqa: PLC0415

    _TOOLS_VERSION = _pkg_version("apme")
except Exception:  # noqa: BLE001
    _TOOLS_VERSION = "0.1.0"

router = APIRouter(prefix="/api/v1")

router.include_router(router_common_router)
router.include_router(routes_activity_router)
router.include_router(routes_notifications_router)
router.include_router(routes_projects_router)
router.include_router(routes_rules_router)
router.include_router(routes_suppressions_router)
router.include_router(routes_system_router)
router.include_router(routes_ws_router)

_UPSTREAM_SERVICES: list[tuple[str, str, str, bool]] = [
    # (name, env var, default address, probe with Engine client TLS policy)
    # Only the gateway→engine hop negotiates TLS (issue #509); validators
    # stay on pod-local plain connections and the Abbenay unix socket is
    # never TLS-wrapped.
    ("Engine", "APME_ENGINE_ADDRESS", "127.0.0.1:50051", True),
    ("Native Validator", "NATIVE_GRPC_ADDRESS", "127.0.0.1:50055", False),
    ("OPA Validator", "OPA_GRPC_ADDRESS", "127.0.0.1:50054", False),
    ("Ansible Validator", "ANSIBLE_GRPC_ADDRESS", "127.0.0.1:50053", False),
    ("Gitleaks Validator", "GITLEAKS_GRPC_ADDRESS", "127.0.0.1:50056", False),
    ("Collection Health", "COLLECTION_HEALTH_GRPC_ADDRESS", "127.0.0.1:50058", False),
    ("Dep Audit", "DEP_AUDIT_GRPC_ADDRESS", "127.0.0.1:50059", False),
    ("Galaxy Proxy", "APME_GALAXY_PROXY_URL", "http://127.0.0.1:8765", False),
    ("Abbenay AI", "APME_ABBENAY_ADDR", "unix:///tmp/abbenay-run/abbenay/daemon.sock", False),
]


async def _probe_grpc(address: str, *, use_engine_tls: bool = False) -> bool:
    """Probe a gRPC service via the standard health check service.

    Returns ``True`` if the health check succeeds **or** the service
    responds with ``UNIMPLEMENTED`` (reachable but no health service).

    Args:
        address: ``host:port`` or ``unix:///path/to.sock`` of the gRPC service.
        use_engine_tls: Open the channel with the Engine client TLS policy
            (issue #509). Only the gateway→engine hop sets this; validator
            probes keep plain connections.

    Returns:
        True if the service is reachable.
    """
    import grpc.aio

    if use_engine_tls:
        from apme_engine.daemon.grpc_tls import EngineTlsConfigError, aio_engine_channel

        try:
            channel = await aio_engine_channel(address)
        except EngineTlsConfigError as exc:
            # Invalid client TLS config makes the Engine unreachable from
            # this gateway; report unavailable instead of failing /health,
            # but keep the error text so operators can fix the variable.
            logger.warning("Engine client TLS configuration invalid: %s", exc)
            return False
    else:
        channel = grpc.aio.insecure_channel(address)
    try:
        from grpc_health.v1 import health_pb2, health_pb2_grpc

        stub = health_pb2_grpc.HealthStub(channel)
        await stub.Check(health_pb2.HealthCheckRequest(), timeout=2)
        return True
    except grpc.aio.AioRpcError as e:
        return e.code() == grpc.StatusCode.UNIMPLEMENTED
    except Exception:
        return False
    finally:
        await channel.close(grace=None)


async def _probe_http(url: str) -> bool:
    """Probe an HTTP service via a simple GET.

    Args:
        url: Base URL (e.g. ``http://127.0.0.1:8765``).

    Returns:
        True if the service responds with a non-server-error status (< 500).
    """
    import httpx

    try:
        async with httpx.AsyncClient(timeout=2) as client:
            resp = await client.get(url.rstrip("/") + "/simple/")
            return bool(resp.status_code < 500)
    except Exception:
        return False


async def _check_component(name: str, env_var: str, default: str, *, use_engine_tls: bool = False) -> ComponentHealth:
    """Check a single upstream component.

    Args:
        name: Display name for the component.
        env_var: Environment variable holding the address.
        default: Default address if env var is not set.
        use_engine_tls: Probe gRPC with the Engine client TLS policy
            (gateway→engine hop only, issue #509).

    Returns:
        ComponentHealth with probed status.
    """
    address = os.environ.get(env_var, "").strip() or default
    if address.startswith("http"):
        ok = await _probe_http(address)
    else:
        ok = await _probe_grpc(address, use_engine_tls=use_engine_tls)
    return ComponentHealth(
        name=name,
        status="ok" if ok else "unavailable",
        address=address,
    )


@router.get("/health")  # type: ignore[untyped-decorator]
async def health() -> HealthStatus:
    """Check gateway health including database and upstream services.

    Returns:
        HealthStatus with overall, database, and per-component statuses.
    """
    db_ok = True
    try:
        async with get_session() as db:
            await q.session_count(db)
    except Exception:
        db_ok = False

    components = await asyncio.gather(
        *(
            _check_component(name, env_var, default, use_engine_tls=tls)
            for name, env_var, default, tls in _UPSTREAM_SERVICES
        )
    )
    component_list = list(components)

    # Galaxy Proxy freshness overlay: a failed config push means scans run
    # on stale proxy config, so surface it as a degraded component with
    # the last-push age instead of a silent warning elsewhere.
    sync = get_sync_status()
    if sync["attempted"]:
        age_s = sync["age_s"]
        age = f"{age_s:.0f}s" if isinstance(age_s, float) else "unknown age"
        for component in component_list:
            if component.name != "Galaxy Proxy":
                continue
            if sync["ok"]:
                component.detail = f"last config push ok {age} ago"
            else:
                component.status = "degraded"
                component.detail = f"last config push failed {age} ago: {sync['error']}"

    all_ok = db_ok and all(c.status == "ok" for c in component_list)

    return HealthStatus(
        status="ok" if all_ok else "degraded",
        database="ok" if db_ok else "unavailable",
        database_type=get_database_type(),
        components=component_list,
    )


@router.delete("/projects/{project_id}", status_code=204)  # type: ignore[untyped-decorator]
async def delete_project_endpoint(project_id: str) -> None:
    """Delete a project and cascade to its scan rows.

    Args:
        project_id: Project UUID.

    Raises:
        HTTPException: 404 if not found.
    """
    from apme_gateway.operation_registry import get_operation_registry
    from apme_gateway.operation_types import TERMINAL_STATUSES

    async with get_session() as db:
        project = await q.resolve_project(db, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")

    registry = get_operation_registry()
    async with registry.project_lock(project.id):
        operation = registry.get_by_project(project.id)
        if operation is not None and operation.status not in TERMINAL_STATUSES:
            raise HTTPException(
                status_code=409,
                detail="Cannot delete a project while an operation is active",
            )
        # Resolve again under the same lock used by operation creation. A
        # deletion that won the lock after the first lookup must not race with
        # an operation request that was waiting on that project.
        async with get_session() as db:
            project = await q.resolve_project(db, project.id)
            if project is None:
                raise HTTPException(status_code=404, detail="Project not found")
            await q.delete_project(db, project.id)
        registry.remove_project(project.id)
