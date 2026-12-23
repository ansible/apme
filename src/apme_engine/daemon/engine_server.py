"""Engine daemon: async gRPC server that runs engine then fans out to all validators.

The Engine is the sole API surface for all clients (CLI, web UI, CI).
Clients send file bytes via gRPC streams and receive processed bytes back.
The Engine delegates internally to validators and remediation.
"""

from __future__ import annotations

import sys
import types

import grpc
import grpc.aio

from apme.v1 import engine_pb2_grpc, reporting_pb2
from apme_engine.daemon.engine_ai_proposal import EngineAiProposalMixin
from apme_engine.daemon.engine_scan import (
    _GRPC_MAX_MSG,
)
from apme_engine.daemon.engine_server_core import EngineCoreMixin
from apme_engine.daemon.engine_server_helpers import _ANSIBLE_COLLECTION_PART as _ANSIBLE_COLLECTION_PART
from apme_engine.daemon.engine_server_helpers import _ANSIBLE_PLUGIN_DIR_NAMES as _ANSIBLE_PLUGIN_DIR_NAMES
from apme_engine.daemon.engine_server_helpers import _DEP_HEALTH_SOURCES as _DEP_HEALTH_SOURCES
from apme_engine.daemon.engine_server_helpers import (
    _EXPIRED_SESSION_COMMAND_GRACE_S as _EXPIRED_SESSION_COMMAND_GRACE_S,
)
from apme_engine.daemon.engine_server_helpers import _INFRASTRUCTURE_RULES as _INFRASTRUCTURE_RULES
from apme_engine.daemon.engine_server_helpers import _MAX_CONCURRENT_RPCS as _MAX_CONCURRENT_RPCS
from apme_engine.daemon.engine_server_helpers import _ansible_context_files as _ansible_context_files
from apme_engine.daemon.engine_server_helpers import _build_manifest as _build_manifest
from apme_engine.daemon.engine_server_helpers import _classify_collections as _classify_collections
from apme_engine.daemon.engine_server_helpers import _collect_ai_triage_candidates as _collect_ai_triage_candidates
from apme_engine.daemon.engine_server_helpers import _decline_skipped_ai_escalation as _decline_skipped_ai_escalation
from apme_engine.daemon.engine_server_helpers import _ExecutorResult as _ExecutorResult
from apme_engine.daemon.engine_server_helpers import _file_proto_from_path as _file_proto_from_path
from apme_engine.daemon.engine_server_helpers import (
    _filter_violations_by_escalate_targets as _filter_violations_by_escalate_targets,
)
from apme_engine.daemon.engine_server_helpers import (
    _finish_pending_file_reassessment as _finish_pending_file_reassessment,
)
from apme_engine.daemon.engine_server_helpers import _FormatBatchResult as _FormatBatchResult
from apme_engine.daemon.engine_server_helpers import _is_dep_health_finding as _is_dep_health_finding
from apme_engine.daemon.engine_server_helpers import _load_yaml_originals as _load_yaml_originals
from apme_engine.daemon.engine_server_helpers import (
    _merge_session_infrastructure_violations as _merge_session_infrastructure_violations,
)
from apme_engine.daemon.engine_server_helpers import (
    _refresh_session_file_violations as _refresh_session_file_violations,
)
from apme_engine.daemon.engine_server_helpers import _scan_rule_audit_inputs as _scan_rule_audit_inputs
from apme_engine.daemon.engine_server_helpers import _sync_session_file_report as _sync_session_file_report
from apme_engine.daemon.engine_server_helpers import _write_session_galaxy_cfg as _write_session_galaxy_cfg
from apme_engine.daemon.engine_server_helpers import logger as logger
from apme_engine.daemon.engine_session_result import EngineSessionResultMixin
from apme_engine.daemon.engine_session_stream import EngineSessionStreamMixin
from apme_engine.daemon.event_emitter import emit_fix_completed as emit_fix_completed
from apme_engine.daemon.event_emitter import emit_register_rules, start_sinks
from apme_engine.daemon.event_emitter import schedule_fix_completed as schedule_fix_completed
from apme_engine.daemon.grpc_tls import (
    EngineTlsConfigError,
    engine_server_credentials,
    log_insecure_engine_warning,
)
from apme_engine.daemon.rule_config_audit import (
    known_rule_ids,
    set_known_rule_ids,
)
from apme_engine.daemon.rule_config_audit import (
    validate_rule_configs as validate_rule_configs,
)
from apme_engine.daemon.session_approval import (
    _write_patches_to_temp_dir as _write_patches_to_temp_dir,
)

_validate_rule_configs = validate_rule_configs


class EngineServicer(
    EngineCoreMixin,
    EngineSessionStreamMixin,
    EngineAiProposalMixin,
    EngineSessionResultMixin,
    engine_pb2_grpc.EngineServicer,
):
    """Engine gRPC servicer — sole API surface for all clients.

    Runs engine, fans out to validators, orchestrates format + remediation.
    Clients send file bytes in, receive processed bytes out.

    The Engine is the sole venv authority — it calls
    ``VenvSessionManager.acquire()`` before fanning out to validators,
    passing the resolved ``venv_path`` so validators never write to venvs.
    """


async def serve(listen_address: str = "0.0.0.0:50051") -> grpc.aio.Server:
    """Create, bind, and start async gRPC server with Engine servicer.

    Args:
        listen_address: Host:port to bind (e.g. 0.0.0.0:50051).

    Returns:
        Started gRPC server (caller must wait_for_termination).

    Raises:
        RuntimeError: If the listen address cannot be bound.
        EngineTlsConfigError: If server TLS is configured for a Unix-socket
            bind, which never negotiates TLS.
    """
    server = grpc.aio.server(
        maximum_concurrent_rpcs=_MAX_CONCURRENT_RPCS,
        options=[
            ("grpc.max_receive_message_length", _GRPC_MAX_MSG),
            ("grpc.max_send_message_length", _GRPC_MAX_MSG),
        ],
    )
    engine_pb2_grpc.add_EngineServicer_to_server(EngineServicer(), server)  # type: ignore[no-untyped-call]
    server_credentials = engine_server_credentials()
    if server_credentials is not None:
        if listen_address.startswith("unix:"):
            msg = (
                f"Engine TLS is configured but {listen_address} is a Unix socket; "
                "Unix-socket targets never negotiate TLS. Unset APME_ENGINE_TLS_* "
                "or bind a TCP address."
            )
            raise EngineTlsConfigError(msg)
        bound_port = server.add_secure_port(listen_address, server_credentials)
        logger.info("Engine gRPC server bound with TLS on %s", listen_address)
    else:
        bound_port = server.add_insecure_port(listen_address)
        log_insecure_engine_warning()
    if bound_port == 0:
        msg = f"Engine failed to bind {listen_address}"
        raise RuntimeError(msg)
    await _collect_rule_catalog()
    await server.start()
    await start_sinks()
    await _push_rule_catalog_to_gateway()
    return server


_cached_register_request: reporting_pb2.RegisterRulesRequest | None = None


async def _collect_rule_catalog() -> None:
    """Collect built-in rules and populate ``_known_rule_ids``.

    This is a **hard requirement** and must complete before the gRPC
    server starts.  If catalog collection fails or returns no rules,
    the Engine cannot perform bidirectional audit (ADR-041) and must
    not serve scans.

    The collected rules are cached for the subsequent best-effort
    Gateway push (``_push_rule_catalog_to_gateway``).

    Raises:
        RuntimeError: If catalog collection fails or returns zero rules.
    """
    import os
    import platform

    global _cached_register_request  # noqa: PLW0603

    from apme_engine.rule_catalog import collect_all_rules

    rules = collect_all_rules()
    if not rules:
        raise RuntimeError(
            "Rule catalog collection returned zero rules. "
            "The Engine cannot start without an authoritative catalog (ADR-041)."
        )

    known = {r.rule_id for r in rules}
    set_known_rule_ids(known)
    logger.info("Known rule IDs populated: %d rules", len(known))

    pod_id = os.environ.get("APME_POD_ID", "").strip() or platform.node()
    is_authority = os.environ.get("APME_RULE_AUTHORITY", "true").strip().lower() in (
        "true",
        "1",
        "yes",
    )

    _cached_register_request = reporting_pb2.RegisterRulesRequest(
        pod_id=pod_id,
        is_authority=is_authority,
        rules=rules,
    )


async def _push_rule_catalog_to_gateway() -> None:
    """Push the collected rule catalog to the Gateway (best-effort).

    Must be called after ``_collect_rule_catalog`` and ``start_sinks``.
    The Engine is authoritative even without a Gateway (CLI-only /
    daemon mode), so failures here are logged but do not prevent serving.

    The cached request is cleared after this call regardless of outcome;
    the retry loop in ``emit_register_rules`` captures its own reference.
    """
    global _cached_register_request  # noqa: PLW0603

    request = _cached_register_request
    _cached_register_request = None
    if request is None:
        logger.warning("No cached rule catalog; skipping Gateway push")
        return
    try:
        await emit_register_rules(request)
    except Exception:
        logger.warning("Gateway push failed (best-effort); local catalog is authoritative", exc_info=True)


_MIRROR_MODULE_NAMES = (
    "apme_engine.daemon.engine_server_helpers",
    "apme_engine.daemon.engine_server_core",
    "apme_engine.daemon.engine_session_stream",
    "apme_engine.daemon.engine_session_protocol",
    "apme_engine.daemon.engine_session_remediation",
    "apme_engine.daemon.engine_ai_proposal",
    "apme_engine.daemon.engine_session_result",
)


class _EngineServerModule(types.ModuleType):
    """Module type that mirrors monkeypatches for existing mixin bindings."""

    def __setattr__(self, name: str, value: object) -> None:
        """Set an attribute on this module and mirror it to implementation modules.

        Args:
            name: Attribute name being set.
            value: New attribute value.

        Raises:
            TypeError: When setting ``_known_rule_ids`` to a non-set value.
        """
        if name == "_known_rule_ids":
            if not isinstance(value, (set, frozenset)):
                msg = "_known_rule_ids must be a set of rule IDs"
                raise TypeError(msg)
            set_known_rule_ids(set(value))
            return
        super().__setattr__(name, value)
        for module_name in _MIRROR_MODULE_NAMES:
            module = sys.modules.get(module_name)
            if module is not None and module is not self and name in module.__dict__:
                setattr(module, name, value)

    def __getattr__(self, name: str) -> object:
        """Expose rule-audit state for compatibility with existing patches.

        Args:
            name: Missing module attribute name.

        Returns:
            The proxied value.

        Raises:
            AttributeError: For any attribute not provided by the proxy.
        """
        if name == "_known_rule_ids":
            return known_rule_ids()
        raise AttributeError(name)


sys.modules[__name__].__class__ = _EngineServerModule
