"""Native validator daemon: graph rules and static file checks through async gRPC."""

import asyncio
import contextvars
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import cast

import grpc
import grpc.aio
from google.protobuf.message import DecodeError

from apme.v1 import common_pb2, validate_pb2, validate_pb2_grpc
from apme.v1.common_pb2 import HealthResponse, ValidatorDiagnostics
from apme.v1.validate_pb2 import ValidateResponse
from apme_engine.daemon.validator_errors import infra_error_response
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import ContentGraph
from apme_engine.graph.scanner import (
    GraphScanReport,
    graph_report_to_violations,
    load_graph_rules,
    rescan_dirty,
)
from apme_engine.graph.scanner import scan as graph_scan
from apme_engine.log_bridge import attach_collector
from apme_engine.molecule import validate_molecule
from apme_engine.validators.native.rules.L094 import validate_template_dates
from apme_engine.validators.native.rules.M040 import validate_inventory_plugins

logger = logging.getLogger("apme.native")

_MAX_CONCURRENT_RPCS = int(os.environ.get("APME_NATIVE_MAX_RPCS", "32"))
_MAX_STREAMED_VALIDATE_REQUEST_BYTES = 512 * 1024 * 1024


@dataclass
class _GraphRunResult:
    """Result of running GraphRules on a deserialized ContentGraph.

    Attributes:
        violations: Violation dicts produced by graph rules.
        report: Full scan report for diagnostics.
    """

    violations: list[ViolationDict] = field(default_factory=list)
    report: GraphScanReport | None = None


def _default_rules_dir() -> str:
    """Return default path to the native rules directory.

    Returns:
        Absolute path to ``graph/rules`` (ADR-059).
    """
    from apme_engine.graph.scanner import native_rules_dir  # noqa: PLC0415

    return native_rules_dir()


def _run_graph(
    raw_graph_data: bytes,
    dirty_node_ids: frozenset[str] | None = None,
    opt_in_rule_ids: list[str] | None = None,
    enforced_rule_ids: list[str] | None = None,
    source_files: Mapping[str, bytes] | None = None,
) -> _GraphRunResult:
    """Blocking function: deserialize ContentGraph, load GraphRules, and scan.

    Deserialization happens here (not in the async handler) so that JSON
    parsing and graph construction run in the executor thread rather than
    blocking the gRPC event loop.

    When *dirty_node_ids* is non-empty only those nodes are re-evaluated
    (incremental rescan during remediation convergence).  An empty or
    ``None`` value triggers a full graph scan.

    Args:
        raw_graph_data: Raw JSON bytes from ``ValidateRequest.content_graph_data``.
        dirty_node_ids: Optional set of node IDs to rescan.
        opt_in_rule_ids: Disabled-by-default GraphRule IDs to enable for this scan.
        enforced_rule_ids: Enforced rule IDs that bypass inline ``# noqa`` (ADR-041).
        source_files: Project-relative file contents from ``ValidateRequest.files``;
            rules that inspect sibling files use these instead of the filesystem.

    Returns:
        _GraphRunResult with violations and the raw report.
    """
    graph_dict = json.loads(raw_graph_data)
    content_graph = ContentGraph.from_dict(graph_dict)
    content_graph.scan_files = dict(source_files) if source_files is not None else None
    rules_dir = _default_rules_dir()
    rules, missing = load_graph_rules(rules_dir=rules_dir, opt_in_rule_ids=opt_in_rule_ids or [])
    enforced = list(enforced_rule_ids or [])
    if dirty_node_ids:
        report = rescan_dirty(
            content_graph,
            rules,
            dirty_node_ids,
            enforced_rule_ids=enforced,
            source_files=source_files,
        )
        if missing:
            report.missing_requested_rule_ids = missing
    else:
        report = graph_scan(
            content_graph,
            rules,
            missing_requested_rule_ids=missing,
            enforced_rule_ids=enforced,
            source_files=source_files,
        )
    violations = graph_report_to_violations(report, enforced_rule_ids=enforced)
    return _GraphRunResult(violations=violations, report=report)


def _run_native(request: validate_pb2.ValidateRequest) -> _GraphRunResult:
    """Assess supplied files and optional graph data in the executor.

    An empty file list is treated as "no file transport" rather than an
    authoritative empty project snapshot, so graph rules keep their
    filesystem fallback when the caller cannot supply file contents.

    Incremental rescans carry files only as source-file transport for graph
    rules; file-level findings are reassessed separately against the session's
    applied snapshot, so they are not regenerated here.

    Args:
        request: Immutable request snapshot for this validation.

    Returns:
        Combined file and graph findings with graph diagnostics.
    """
    file_messages = cast(list[common_pb2.File], list(request.files))
    files = {file.path: bytes(file.content) for file in file_messages}
    if request.content_graph_data:
        dirty = frozenset(request.dirty_node_ids) if request.dirty_node_ids else None
        result = _run_graph(
            request.content_graph_data,
            dirty,
            list(request.graph_rule_opt_in),
            list(request.enforced_rule_ids),
            source_files=files or None,
        )
        if dirty is None:
            result.violations.extend(validate_molecule(files))
            result.violations.extend(validate_inventory_plugins(files))
            result.violations.extend(validate_template_dates(files))
        return result
    file_findings = validate_molecule(files)
    file_findings.extend(validate_inventory_plugins(files))
    file_findings.extend(validate_template_dates(files))
    return _GraphRunResult(violations=file_findings)


class NativeValidatorServicer(validate_pb2_grpc.ValidatorServicer):
    """Async gRPC adapter for graph and file checks in the executor."""

    async def Validate(
        self,
        request: validate_pb2.ValidateRequest,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> ValidateResponse:
        """Handle Validate RPC: assess uploaded files and any supplied graph.

        Args:
            request: ValidateRequest with files and optional content_graph_data.
            context: gRPC servicer context.

        Returns:
            ValidateResponse with violations and diagnostics.
        """
        req_id = request.request_id or ""
        t0 = time.monotonic()
        with attach_collector() as sink:
            try:
                logger.info("Native: validate start (req=%s)", req_id)

                dirty: frozenset[str] | None = frozenset(request.dirty_node_ids) if request.dirty_node_ids else None
                if dirty:
                    logger.info(
                        "Native: incremental rescan (%d dirty nodes, req=%s)",
                        len(dirty),
                        req_id,
                    )

                ctx = contextvars.copy_context()
                result = await asyncio.get_event_loop().run_in_executor(
                    None,
                    ctx.run,
                    _run_native,
                    request,
                )

                total_ms = (time.monotonic() - t0) * 1000
                logger.info(
                    "Native: validate done (%.0fms, %d violations, req=%s)",
                    total_ms,
                    len(result.violations),
                    req_id,
                )

                diag_metadata: dict[str, str] = {}
                if result.report and result.report.missing_requested_rule_ids:
                    diag_metadata["missing_requested_rules"] = ",".join(result.report.missing_requested_rule_ids)
                if result.report and result.report.audit_serialization_failures:
                    diag_metadata["audit_serialization_failures"] = str(result.report.audit_serialization_failures)

                diag = ValidatorDiagnostics(
                    validator_name="native",
                    request_id=req_id,
                    total_ms=total_ms,
                    files_received=len(request.files),
                    violations_found=len(result.violations),
                    metadata=diag_metadata,
                )

                return validate_pb2.ValidateResponse(
                    violations=[violation_dict_to_proto(v) for v in result.violations],
                    request_id=req_id,
                    diagnostics=diag,
                    logs=sink.entries,
                )
            except Exception:
                logger.error("Native: unhandled error (req=%s): [REDACTED]", req_id)
                return infra_error_response(req_id, sink.entries, source="native")

    async def ValidateStream(
        self,
        request_iterator: AsyncIterator[validate_pb2.ValidateRequestChunk],
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> ValidateResponse:
        """Receive a bounded streamed request and run the ordinary validation path.

        Args:
            request_iterator: Consecutive chunks of a serialized request.
            context: RPC context forwarded to validation.

        Returns:
            The validation response, or an infrastructure error for invalid input.
        """
        serialized = bytearray()
        try:
            async for chunk in request_iterator:
                if len(serialized) + len(chunk.serialized_request_chunk) > _MAX_STREAMED_VALIDATE_REQUEST_BYTES:
                    return infra_error_response("", [], source="native")
                serialized.extend(chunk.serialized_request_chunk)
        except Exception:
            logger.warning("Native: failed to receive streamed validation request", exc_info=True)
            return infra_error_response("", [], source="native")
        if not serialized:
            return infra_error_response("", [], source="native")
        try:
            request = await asyncio.get_running_loop().run_in_executor(
                None, lambda: validate_pb2.ValidateRequest.FromString(bytes(serialized))
            )
        except DecodeError:
            return infra_error_response("", [], source="native")
        return await self.Validate(request, context)

    async def Health(
        self,
        request: common_pb2.HealthRequest,
        context: grpc.aio.ServicerContext,  # type: ignore[type-arg]
    ) -> HealthResponse:
        """Handle Health RPC.

        Args:
            request: Health request (unused).
            context: gRPC servicer context.

        Returns:
            HealthResponse with status "ok".
        """
        return HealthResponse(status="ok")


async def serve(listen: str = "0.0.0.0:50055") -> grpc.aio.Server:
    """Create, bind, and start async gRPC server with Native servicer.

    Args:
        listen: Host:port to bind (e.g. 0.0.0.0:50055).

    Returns:
        Started gRPC server (caller must wait_for_termination).
    """
    from apme_engine.daemon.validator_grpc import start_validator_server

    return await start_validator_server(
        NativeValidatorServicer(),
        listen,
        service="native",
        max_concurrent_rpcs=_MAX_CONCURRENT_RPCS,
    )
