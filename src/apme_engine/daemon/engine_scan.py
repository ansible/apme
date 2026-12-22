"""Project scan execution and validator fan-out for the Engine daemon."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import datetime
import json
import logging
import os
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import cast

import grpc
import grpc.aio

from apme.v1 import validate_pb2_grpc
from apme.v1.common_pb2 import File, ProgressUpdate, ValidatorDiagnostics
from apme.v1.engine_pb2 import ScanDiagnostics
from apme.v1.validate_pb2 import ValidateRequest, ValidateRequestChunk
from apme_engine.daemon import engine_upload
from apme_engine.daemon.session import limit_venv_builds
from apme_engine.daemon.validator_errors import (
    INFRASTRUCTURE_RULE_IDS,
    PUBLIC_VALIDATOR_ERROR,
    infra_violation,
)
from apme_engine.daemon.violation_convert import violation_proto_to_dict
from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import ContentGraph
from apme_engine.graph.scanner import (
    enforced_rule_ids_from_rule_configs,
    filter_noqa_violations,
    graph_rule_opt_in_from_rule_configs,
    parse_noqa,
)
from apme_engine.rule_ids import lookup_rule_config, normalize_rule_id
from apme_engine.runner import run_scan
from apme_engine.validators.base import ScanContext
from apme_engine.venv_manager.session import VenvSession, VenvSessionManager
from apme_engine.violation_identity import deduplicate_violations

logger = logging.getLogger("apme.engine")

_deduplicate_violations = deduplicate_violations


_GRPC_MAX_MSG = 50 * 1024 * 1024  # 50 MiB — hierarchy+scandata can exceed the 4 MiB default


_GRPC_STREAM_CHUNK_BYTES = 8 * 1024 * 1024


_MAX_STREAMED_VALIDATE_REQUEST_BYTES = 512 * 1024 * 1024


# These budgets apply to the expanded wire representation, not graph node count.
# A normal graph can contain tens of thousands of nodes, each with many fields.
_TRANSPORT_JSON_MAX_BYTES = _GRPC_MAX_MSG


_TRANSPORT_JSON_MAX_VALUES = 5_000_000


_TRANSPORT_JSON_MAX_DEPTH = 256


class GraphTransportError(ValueError):
    """Graph content cannot be transported safely; validation is incomplete."""


def _bounded_transport_json(value: object) -> bytes:
    """Convert and bound an expanded JSON document before encoding it.

    Memoized subtree costs charge every alias occurrence while avoiding alias
    expansion during conversion. Shared containers retain their ordered values;
    cycles, excessive depth, and oversized output abort without truncation.
    Unsafe or unsupported content raises ``GraphTransportError``.

    Args:
        value: Graph or hierarchy data containing inert YAML values.

    Returns:
        Compact ASCII JSON bytes preserving accepted document values.

    """
    memo: dict[int, tuple[object, int, int, int]] = {}
    active: set[int] = set()

    def check(values: int, size: int, depth: int) -> None:
        """Reject unsafe costs before allocating the expanded document.

        Args:
            values: Expanded value and key occurrences.
            size: Expanded JSON bytes.
            depth: Container nesting depth.

        Raises:
            GraphTransportError: If any transport budget is exceeded.
        """
        if values > _TRANSPORT_JSON_MAX_VALUES or size > _TRANSPORT_JSON_MAX_BYTES:
            raise GraphTransportError("Graph transport exceeds assessment limits; validation is incomplete")
        if depth > _TRANSPORT_JSON_MAX_DEPTH:
            raise GraphTransportError("Graph transport is excessively nested; validation is incomplete")

    def string_size(text: str) -> int:
        """Count escaped ASCII JSON bytes using bounded temporary chunks.

        Args:
            text: Literal string or normalized scalar key.

        Returns:
            Exact JSON string size including quotes.
        """
        check(1, len(text) + 2, 0)
        size = 2
        for offset in range(0, len(text), 4096):
            size += len(json.encoder.encode_basestring_ascii(text[offset : offset + 4096])) - 2
            check(1, size, 0)
        return size

    def convert(current: object, nesting: int = 0) -> tuple[object, int, int, int]:
        """Normalize one subtree and calculate its expanded transport costs.

        Args:
            current: Source subtree, whose container identity may be shared.
            nesting: Parent container count.

        Returns:
            Normalized value, occurrence count, JSON bytes, and subtree depth.

        Raises:
            GraphTransportError: If source content cannot be represented safely.
        """
        check(1, 0, nesting)
        identity = id(current)
        if identity in active:
            raise GraphTransportError("Graph transport contains cyclic content; validation is incomplete")
        if identity in memo:
            cached = memo[identity]
            check(cached[1], cached[2], nesting + cached[3])
            return cached
        if current is None:
            result: tuple[object, int, int, int] = (None, 1, 4, 0)
        elif isinstance(current, bool):
            result = (current, 1, 4 if current else 5, 0)
        elif isinstance(current, str):
            result = (current, 1, string_size(current), 0)
        elif isinstance(current, int | float):
            try:
                number = json.dumps(current)
            except ValueError:
                raise GraphTransportError(
                    "Graph transport contains an oversized number; validation is incomplete"
                ) from None
            result = (current, 1, len(number), 0)
        elif isinstance(current, datetime.date | datetime.time | PurePath):
            text = str(current)
            result = (text, 1, string_size(text), 0)
        elif isinstance(current, bytes):
            # Python's bytes representation may use four characters per byte.
            # Bound the conversion itself before creating that representation.
            check(1, len(current) * 4 + 3, nesting)
            text = str(current)
            result = (text, 1, string_size(text), 0)
        elif isinstance(current, dict | list | tuple):
            check(len(current) + 1, 2 + max(0, len(current) - 1), nesting + 1)
            active.add(identity)
            count, size, height = 1, 2 + max(0, len(current) - 1), 1
            mapping: dict[str, object] = {}
            sequence: list[object] = []
            items = current.items() if isinstance(current, dict) else enumerate(current)
            for key, item in items:
                if isinstance(current, dict):
                    if isinstance(key, str):
                        name = key
                    elif key is None or isinstance(key, bool | int | float):
                        try:
                            name = json.dumps(key)
                        except ValueError:
                            raise GraphTransportError(
                                "Graph transport contains an oversized key; validation is incomplete"
                            ) from None
                    else:
                        raise GraphTransportError(
                            "Graph transport contains an unsupported key; validation is incomplete"
                        )
                    if name in mapping:
                        raise GraphTransportError(
                            "Graph transport contains colliding mapping keys; validation is incomplete"
                        )
                    size += string_size(name) + 1
                    count += 1
                    check(count, size, nesting + height)
                converted, child_count, child_size, child_depth = convert(item, nesting + 1)
                count += child_count
                size += child_size
                height = max(height, child_depth + 1)
                check(count, size, nesting + height)
                if isinstance(current, dict):
                    mapping[name] = converted
                else:
                    sequence.append(converted)
            active.remove(identity)
            result = (mapping if isinstance(current, dict) else sequence, count, size, height)
        else:
            raise GraphTransportError("Graph transport contains an unsupported value; validation is incomplete")
        check(result[1], result[2], nesting + result[3])
        memo[identity] = result
        return result

    normalized, _count, _size, _depth = convert(value)
    return json.dumps(normalized, ensure_ascii=True, separators=(",", ":")).encode("ascii")


def _serialize_graph_transport(graph: ContentGraph, *, slim: bool = True) -> bytes:
    """Serialize a complete graph without truncating authored data.

    Unsafe content raises ``GraphTransportError``.

    Args:
        graph: Graph supplying the public transport representation.
        slim: Whether to omit progression and state history.

    Returns:
        Bounded JSON bytes for validator transport or reporting.

    """
    return _bounded_transport_json(graph.to_dict(slim=slim))


@dataclass
class _ValidatorResult:
    """Result from a single validator RPC call.

    Attributes:
        violations: List of violation dicts from the validator.
        diagnostics: Optional ValidatorDiagnostics from the response.
        logs: ProgressUpdate entries collected by the validator (ADR-033).
        error: Set when the validator RPC failed (e.g. ``grpc.RpcError``).
    """

    violations: list[ViolationDict] = field(default_factory=list)
    diagnostics: ValidatorDiagnostics | None = None
    logs: list[ProgressUpdate] = field(default_factory=list)
    error: str | None = None


def _sort_violations(violations: list[ViolationDict]) -> list[ViolationDict]:
    """Sort violations by file then line for stable ordering.

    Args:
        violations: List of violation dicts.

    Returns:
        Sorted list of violations.
    """

    def key(v: ViolationDict) -> tuple[str, int | float]:
        f = str(v.get("file") or "")
        line = v.get("line")
        if isinstance(line, list | tuple) and line:
            line = line[0]
        if not isinstance(line, int | float):
            line = 0
        return (f, line if isinstance(line, int | float) else 0)

    return sorted(violations, key=key)


_SNIPPET_CONTEXT_LINES = 10


_FILE_FINDING_PATH = re.compile(r"^\$(?:\.|\[|$)")


def _is_file_finding(violation: Mapping[str, object]) -> bool:
    """Distinguish file diagnostics from findings on graph nodes.

    File diagnostics locate a position in uploaded source with a YAML path
    (``$``, ``$.driver.name``, ``$[0]``); graph findings reference a node ID.
    Matching the whole path shape keeps findings without a path from being
    mistaken for graph findings and then looked up as an empty node ID.

    Args:
        violation: Finding payload from a validator.

    Returns:
        True for source-position findings rather than graph-node findings.
    """
    return _FILE_FINDING_PATH.match(str(violation.get("path", ""))) is not None


def _filter_file_noqa(violations: list[ViolationDict]) -> list[ViolationDict]:
    """Apply source-local noqa to file findings after rule enforcement.

    Args:
        violations: Findings with original source excerpts and override metadata.

    Returns:
        Findings excluding unenforced, explicitly suppressed file diagnostics.
    """
    return [
        violation
        for violation in violations
        if not _is_file_finding(violation)
        or violation.get("_enforced")
        or str(violation.get("rule_id", "")).upper()
        not in parse_noqa(str(violation.get("original_yaml", "")).split("\n", 1)[0])
    ]


def _attach_snippets(violations: list[ViolationDict], files: list[File]) -> None:
    """Attach source snippet to each violation from the scanned file content.

    Extracts lines around the violation's line number (10 before, 10 after)
    and stores them as a ``snippet`` key on the violation dict.

    Args:
        violations: Violation dicts to enrich (mutated in place).
        files: File protos with path and content from the scan.
    """
    violated_paths = {str(v.get("file", "")) for v in violations}
    file_lines: dict[str, list[str]] = {}
    for f in files:
        if f.path not in violated_paths:
            continue
        file_lines[f.path] = f.content.decode("utf-8", errors="replace").splitlines()

    for v in violations:
        fpath = str(v.get("file", ""))
        lines = file_lines.get(fpath)
        if not lines:
            continue
        raw_line = v.get("line")
        if isinstance(raw_line, list | tuple):
            line_no = int(raw_line[0]) if raw_line else 0
        elif isinstance(raw_line, int):
            line_no = raw_line
        else:
            continue
        if line_no < 1:
            continue
        start = max(0, line_no - 1 - _SNIPPET_CONTEXT_LINES)
        end = min(len(lines), line_no + _SNIPPET_CONTEXT_LINES)
        numbered = [f"{i + 1:>4}: {lines[i]}" for i in range(start, end)]
        v["snippet"] = "\n".join(numbered)


async def _call_validator(
    address: str,
    request: ValidateRequest,
    timeout: int = 300,
    *,
    stream_large_request: bool = False,
    fail_on_infra: bool = False,
) -> _ValidatorResult:
    """Call a validator over async gRPC; return violations + diagnostics.

    Args:
        address: gRPC address of the validator (e.g. localhost:50055).
        request: ValidateRequest to send.
        timeout: Request timeout in seconds (default 300 to accommodate
            collection health scanning of many large collections).
        stream_large_request: Send oversized requests through the validator's
            streaming endpoint instead of a unary gRPC call.
        fail_on_infra: Treat infrastructure findings as a failed assessment.

    Returns:
        _ValidatorResult with violations and optional diagnostics.

    Raises:
        GraphTransportError: The complete request exceeds its supported transport.
    """
    req_id = request.request_id or ""
    request_size = request.ByteSize()
    request_limit = _MAX_STREAMED_VALIDATE_REQUEST_BYTES if stream_large_request else _GRPC_MAX_MSG
    if request_size > request_limit:
        transport = "streamed" if stream_large_request else "unary"
        raise GraphTransportError(
            f"Validator request to {address} is {request_size} bytes, exceeding the {transport} request limit "
            f"({request_limit} bytes); validation is incomplete"
        )
    channel = grpc.aio.insecure_channel(
        address,
        options=[
            ("grpc.max_send_message_length", _GRPC_MAX_MSG),
            ("grpc.max_receive_message_length", _GRPC_MAX_MSG),
        ],
    )
    stub = validate_pb2_grpc.ValidatorStub(channel)  # type: ignore[no-untyped-call]
    try:
        if stream_large_request and request_size > _GRPC_MAX_MSG:
            serialized_request = await asyncio.get_running_loop().run_in_executor(None, request.SerializeToString)

            async def request_chunks() -> AsyncIterator[ValidateRequestChunk]:
                for offset in range(0, len(serialized_request), _GRPC_STREAM_CHUNK_BYTES):
                    yield ValidateRequestChunk(
                        serialized_request_chunk=serialized_request[offset : offset + _GRPC_STREAM_CHUNK_BYTES]
                    )

            resp = await stub.ValidateStream(request_chunks(), timeout=timeout)
        else:
            resp = await stub.Validate(request, timeout=timeout)
        violations = [violation_proto_to_dict(v) for v in resp.violations]
        infra_errors = [
            v for v in violations if normalize_rule_id(str(v.get("rule_id", ""))) in INFRASTRUCTURE_RULE_IDS
        ]
        if fail_on_infra and infra_errors:
            return _ValidatorResult(error=str(infra_errors[0].get("message") or "Validator infrastructure error"))
        return _ValidatorResult(
            violations=violations,
            diagnostics=resp.diagnostics if resp.HasField("diagnostics") else None,
            logs=list(resp.logs),
        )
    except grpc.RpcError as e:
        logger.error("Validator at %s failed (req=%s): %s", address, req_id, e)
        return _ValidatorResult(error=str(e))
    finally:
        await channel.close(grace=None)


def _validator_request(name: str, request: ValidateRequest) -> ValidateRequest:
    """Select complete inputs consumed by one built-in validator.

    Native and Gitleaks need files plus graph data; OPA only uses hierarchy
    data. Ansible needs all three for syntax and node checks. Collection health
    and dependency audit read the session venv. Never truncate a required input
    to make a request fit its transport limit.

    Args:
        name: Built-in validator name.
        request: Complete scan inputs and request metadata.

    Returns:
        A separate request retaining the validator's complete input fields.

    Raises:
        ValueError: The validator has no declared input requirements.
    """
    if name not in VALIDATOR_ENV_VARS:
        raise ValueError(f"Unknown validator input requirements: {name}")
    selected = ValidateRequest(
        request_id=request.request_id,
        project_root=request.project_root,
        ansible_core_version=request.ansible_core_version,
        collection_specs=request.collection_specs,
        session_id=request.session_id,
        venv_path=request.venv_path,
        dirty_node_ids=request.dirty_node_ids,
        graph_rule_opt_in=request.graph_rule_opt_in,
        enforced_rule_ids=request.enforced_rule_ids,
        rescan_deps=request.rescan_deps,
    )
    if name in {"native", "ansible", "gitleaks"}:
        selected.files.extend(request.files)
        selected.content_graph_data = request.content_graph_data
    if name in {"opa", "ansible"}:
        selected.hierarchy_payload = request.hierarchy_payload
    return selected


_REQUIREMENTS_PATHS = {"requirements.yml", "collections/requirements.yml"}


def _discover_collection_specs(files: Sequence[File]) -> tuple[list[str], list[str]]:
    """Extract collection specs from requirements.yml files in the uploaded file set.

    Looks for ``requirements.yml`` and ``collections/requirements.yml``.
    Parses the ``collections`` key and returns ``name[:version]`` strings.

    Args:
        files: Uploaded File protos (or duck-typed objects with ``path``/``content``).

    Returns:
        Tuple of (deduplicated collection specifiers, matched file paths).
    """
    import yaml

    specs: dict[str, str] = {}
    found_paths: list[str] = []
    for f in files:
        norm = f.path.replace("\\", "/").lstrip("/")
        if norm not in _REQUIREMENTS_PATHS:
            continue
        found_paths.append(norm)
        try:
            data = yaml.safe_load(f.content.decode("utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        collections = data.get("collections")
        if not isinstance(collections, list):
            continue
        for entry in collections:
            from apme_engine.git_requirements import is_git_requirement

            if is_git_requirement(entry):
                continue
            if isinstance(entry, str):
                specs.setdefault(entry, entry)
            elif isinstance(entry, dict) and entry.get("name"):
                name = str(entry["name"])
                version = entry.get("version")
                version_text = str(version).strip().replace(" ", "") if version else ""
                spec = f"{name}:{version_text}" if version_text and version_text != "*" else name
                specs.setdefault(name, spec)
    return list(specs.values()), found_paths


def _has_git_collection_requirements(files: Sequence[File]) -> bool:
    """Check uploaded collection requirements for a Git source.

    Args:
        files: Uploaded project files.

    Returns:
        Whether a collection declares a Git source.
    """
    import yaml

    from apme_engine.git_requirements import git_entries

    for file in files:
        if file.path.replace("\\", "/").lstrip("/") not in _REQUIREMENTS_PATHS:
            continue
        try:
            data = yaml.safe_load(file.content.decode("utf-8"))
        except (UnicodeDecodeError, yaml.YAMLError):
            continue
        if any(kind == "collections" for kind, _ in git_entries(data)):
            return True
    return False


def merge_collection_specs(
    request_specs: list[str],
    discovered_specs: list[str],
    hierarchy_collections: Sequence[object],
) -> list[str]:
    """Merge collection specs with precedence: request > requirements.yml > FQCN-derived.

    Each source is deduplicated by bare ``namespace.collection`` name so
    versioned specs from earlier sources take priority over bare names
    discovered later.

    Args:
        request_specs: Specs from the gRPC request (highest precedence).
        discovered_specs: Specs from requirements.yml (may include versions).
        hierarchy_collections: Bare namespace.collection strings from FQCN auto-discovery.

    Returns:
        Merged list with duplicates removed by precedence.
    """
    result = list(request_specs)
    existing = {s.split(":")[0] for s in result}

    for spec in discovered_specs:
        bare = spec.split(":")[0]
        if bare not in existing:
            result.append(spec)
            existing.add(bare)

    for coll in hierarchy_collections:
        if isinstance(coll, str) and coll not in existing:
            result.append(coll)
            existing.add(coll)

    return result


VALIDATOR_ENV_VARS = {
    "native": "NATIVE_GRPC_ADDRESS",
    "opa": "OPA_GRPC_ADDRESS",
    "ansible": "ANSIBLE_GRPC_ADDRESS",
    "gitleaks": "GITLEAKS_GRPC_ADDRESS",
    "collection_health": "COLLECTION_HEALTH_GRPC_ADDRESS",
    "dep_audit": "DEP_AUDIT_GRPC_ADDRESS",
}


# Core validators — scans fail when any required address is unset (ADR-005).
REQUIRED_VALIDATORS = frozenset({"native", "opa", "ansible"})


class RequiredValidatorDependencyError(RuntimeError):
    """Required validator missing, unreachable, or returned an RPC error."""


class CollectionDependencyError(RuntimeError):
    """Required collection(s) could not be resolved or downloaded.

    Raised when the venv session reports failed collections, causing the
    scan to abort rather than continue with incomplete dependencies.
    """

    def __init__(self, failed_collections: list[str]) -> None:
        """Initialize with the list of collections that failed to install.

        Args:
            failed_collections: Collection specs that could not be installed.
        """
        self.failed_collections = failed_collections
        failed_list = ", ".join(failed_collections)
        super().__init__(
            f"Scan aborted: {len(failed_collections)} required collection(s) "
            f"could not be resolved or downloaded from configured Galaxy "
            f"servers: {failed_list}"
        )


def _apply_rule_configs(
    violations: list[ViolationDict],
    rule_configs: list[object],
) -> list[ViolationDict]:
    """Filter and adjust violations based on ``RuleConfig`` overrides (ADR-041).

    - Violations for disabled rules are removed, except validator
      infrastructure failures (``R901``/``R902``), which are never hidden by
      rule configuration.
    - Severity is overridden when ``RuleConfig.severity`` differs from the
      violation's current value.
    - Enforced flag is attached as ``_enforced`` metadata so downstream
      ignore-annotation processing can respect it.
    - Exact rule IDs take precedence over trailing-wildcard family entries
      such as ``SEC:*`` (the catalog placeholder matched by concrete
      ``SEC:<id>`` findings from Gitleaks).

    Args:
        violations: Mutable list of violation dicts from validators.
        rule_configs: Proto ``RuleConfig`` messages from ``ScanOptions``.

    Returns:
        Filtered list with overrides applied.
    """
    if not rule_configs:
        return violations

    from apme_engine.graph.severity import severity_to_label

    config_map: dict[str, object] = {}
    for rc in rule_configs:
        norm = normalize_rule_id(rc.rule_id).upper()  # type: ignore[attr-defined]
        if norm in config_map:
            logger.warning(
                "Duplicate normalized rule ID %r in rule_configs — last-wins; "
                "divergent enabled/severity flags resolve order-dependently",
                norm,
            )
        config_map[norm] = rc
    filtered: list[ViolationDict] = []
    for v in violations:
        rule_id = normalize_rule_id(str(v.get("rule_id", ""))).upper()
        if rule_id in INFRASTRUCTURE_RULE_IDS:
            filtered.append(v)
            continue
        rc = lookup_rule_config(rule_id, config_map)
        if rc is not None:
            if not rc.enabled:  # type: ignore[attr-defined]
                continue
            if rc.severity:  # type: ignore[attr-defined]
                from apme_engine.graph.severity import severity_from_proto

                v["severity"] = severity_to_label(severity_from_proto(rc.severity))  # type: ignore[attr-defined]
            if rc.enforced:  # type: ignore[attr-defined]
                v["_enforced"] = True
        filtered.append(v)
    return filtered


async def _build_validate_request(
    *,
    context_obj: ScanContext,
    files: list[File],
    core_version: str,
    collection_specs: list[str],
    sid: str,
    venv_path: str,
    rule_configs: list[object] | None,
    scan_id: str,
    rescan_deps: bool = False,
) -> tuple[ValidateRequest, bytes, object | None]:
    """Serialize the content graph and assemble the validator request.

    Args:
        context_obj: Scan context produced by ``run_scan``.
        files: Original File protos sent to validators.
        core_version: Target ansible-core version.
        collection_specs: Resolved collection specifiers.
        sid: Session identifier.
        venv_path: Path to the prepared session virtualenv.
        rule_configs: Per-rule overrides.
        scan_id: Request identifier for correlation.
        rescan_deps: Bust the collection health findings cache (ADR-051).

    Returns:
        The validate request, serialized graph bytes, and graph object.
    """
    # 4. Validator fan-out
    content_graph_data = b""
    content_graph: object | None = None
    scandata = context_obj.scandata
    if scandata and hasattr(scandata, "content_graph"):
        cg = getattr(scandata, "content_graph", None)
        if cg is not None:
            content_graph = cg
            loop = asyncio.get_event_loop()
            content_graph_data = await loop.run_in_executor(
                None,
                lambda: _serialize_graph_transport(cg),
            )
            logger.debug(
                "ContentGraph serialized: %d bytes (req=%s)",
                len(content_graph_data),
                scan_id,
            )

    hierarchy_data = await asyncio.get_event_loop().run_in_executor(
        None, _bounded_transport_json, context_obj.hierarchy_payload
    )
    validate_request = ValidateRequest(
        request_id=scan_id,
        project_root="",
        files=files,
        hierarchy_payload=hierarchy_data,
        ansible_core_version=core_version,
        collection_specs=collection_specs,
        session_id=sid,
        venv_path=venv_path,
        content_graph_data=content_graph_data,
        graph_rule_opt_in=graph_rule_opt_in_from_rule_configs(rule_configs),
        enforced_rule_ids=enforced_rule_ids_from_rule_configs(rule_configs),
        rescan_deps=rescan_deps,
    )

    return validate_request, content_graph_data, content_graph


def _optional_validator_failure_violation(name: str) -> ViolationDict:
    """Build a client-visible infrastructure violation for an optional validator failure.

    Args:
        name: Optional validator name.

    Returns:
        R902 violation dict without internal error details.
    """
    return infra_violation(PUBLIC_VALIDATOR_ERROR, source=name)


async def _fan_out_validators(
    *,
    validate_request: ValidateRequest,
    files: list[File],
    ansible_context_files: Sequence[File],
    skip_validators: frozenset[str],
    progress_callback: Callable[[str, str, float, int], None] | None,
    scan_id: str,
) -> tuple[list[ViolationDict], list[ValidatorDiagnostics], list[list[ProgressUpdate]], float]:
    """Resolve configured validators, fan out, and merge their results.

    Args:
        validate_request: Base request shared by all validators.
        files: Original file protos.
        ansible_context_files: Extra project config/plugin files for Ansible.
        skip_validators: Validator names to exclude.
        progress_callback: Optional ``(phase, message, fraction, level)`` callback.
        scan_id: Request identifier for logging.

    Returns:
        Violations, per-validator diagnostics, logs, and fan-out duration in ms.

    Raises:
        GraphTransportError: A required or optional validator's complete input
            cannot be transported.
        RequiredValidatorDependencyError: If a required validator is not
            configured or its RPC fails. Optional validator RPC failures are
            returned as R902 infrastructure violations instead.
        asyncio.CancelledError: If a validator task is cancelled.
        KeyboardInterrupt: If the process is interrupted during fan-out.
        SystemExit: If the process is asked to exit during fan-out.
    """
    _pcb = progress_callback
    validator_targets: list[tuple[str, str]] = []
    missing_required: list[str] = []
    for name, env_var in VALIDATOR_ENV_VARS.items():
        if name in skip_validators:
            logger.debug("Skipping validator %s (request skip flag, req=%s)", name, scan_id)
            continue
        addr = os.environ.get(env_var)
        if not addr:
            if name in REQUIRED_VALIDATORS:
                missing_required.append(f"{name} ({env_var})")
            continue
        validator_targets.append((name, addr))

    if missing_required:
        msg = (
            "Required validator(s) not configured: "
            f"{', '.join(missing_required)}. Set the corresponding *_GRPC_ADDRESS variables."
        )
        logger.error("%s (req=%s)", msg, scan_id)
        raise RequiredValidatorDependencyError(msg)

    task_names = [name for name, _addr in validator_targets]
    task_coros: list[Awaitable[_ValidatorResult]] = []
    for name, addr in validator_targets:
        request = _validator_request(name, validate_request)
        if name == "ansible" and ansible_context_files:
            files_by_path: dict[str, File] = {file.path: file for file in files}
            files_by_path.update({file.path: file for file in ansible_context_files})
            del request.files[:]
            request.files.extend(files_by_path.values())
        task_coros.append(
            _call_validator(
                addr,
                request,
                stream_large_request=name in {"native", "ansible"},
                fail_on_infra=name == "native",
            )
        )

    violations: list[ViolationDict] = []
    validator_diagnostics: list[ValidatorDiagnostics] = []
    validator_logs: list[list[ProgressUpdate]] = []
    fan_out_ms = 0.0

    if task_coros:
        num_validators = len(task_coros)
        if _pcb:
            _pcb("scan", f"Dispatching to {num_validators} validators...", 0.0, 2)
        logger.info("Fan-out: dispatching to %d validators (req=%s)", num_validators, scan_id)
        fan_t0 = time.monotonic()

        validators_done = 0

        async def _run_validator(
            name: str,
            coro: Awaitable[_ValidatorResult],
        ) -> tuple[str, _ValidatorResult]:
            nonlocal validators_done
            try:
                result: _ValidatorResult = await coro
            except BaseException:
                validators_done += 1
                if _pcb:
                    _pcb("scan", f"{name.title()}: error: validator failed", validators_done / num_validators, 4)
                raise
            else:
                validators_done += 1
                if result.error:
                    if _pcb:
                        _pcb(
                            "scan",
                            f"{name.title()}: error: validator RPC failed",
                            validators_done / num_validators,
                            4,
                        )
                    return name, result
                rule_ids = sorted({str(v.get("rule_id", "")) for v in result.violations if isinstance(v, dict)})
                if _pcb:
                    count = len(result.violations)
                    _pcb(
                        "scan",
                        f"{name.title()}: {count} findings {rule_ids}",
                        validators_done / num_validators,
                        2,
                    )
                logger.info(
                    "Fan-out: %s returned %d violations: %s (req=%s)",
                    name,
                    len(result.violations),
                    rule_ids,
                    scan_id,
                )
                return name, result

        named_results = await asyncio.gather(
            *[_run_validator(n, c) for n, c in zip(task_names, task_coros, strict=True)],
            return_exceptions=True,
        )
        fan_out_ms = (time.monotonic() - fan_t0) * 1000

        counts: dict[str, int] = {}
        for vname, item in zip(task_names, named_results, strict=True):
            if isinstance(item, BaseException):
                if isinstance(item, asyncio.CancelledError):
                    raise asyncio.CancelledError from item
                if isinstance(item, KeyboardInterrupt):
                    raise KeyboardInterrupt from item
                if isinstance(item, SystemExit):
                    raise SystemExit from item
                logger.error("Validator %s raised (req=%s): %s", vname, scan_id, item)
                if isinstance(item, GraphTransportError):
                    raise GraphTransportError(str(item)) from item
                if vname in REQUIRED_VALIDATORS:
                    msg = f"Required validator {vname} failed: {item}"
                    raise RequiredValidatorDependencyError(msg) from item
                violations.append(_optional_validator_failure_violation(vname))
                counts[vname] = 0
                continue
            name, result = item
            if result.error:
                if name in REQUIRED_VALIDATORS:
                    msg = f"Required validator {name} RPC failed: {result.error}"
                    logger.error("%s (req=%s)", msg, scan_id)
                    raise RequiredValidatorDependencyError(msg)
                logger.error("Optional validator %s RPC failed (req=%s): %s", name, scan_id, result.error)
                violations.append(_optional_validator_failure_violation(name))
            counts[name] = len(result.violations)
            violations.extend(result.violations)
            if result.diagnostics:
                validator_diagnostics.append(result.diagnostics)
            if result.logs:
                validator_logs.append(list(result.logs))

        parts = " ".join(f"{n.title()}={counts.get(n, 0)}" for n in VALIDATOR_ENV_VARS)
        logger.info("Fan-out: done (%.0fms) %s Total=%d (req=%s)", fan_out_ms, parts, len(violations), scan_id)

    return violations, validator_diagnostics, validator_logs, fan_out_ms


def _apply_scan_rule_configs(
    violations: list[ViolationDict],
    rule_configs: list[object] | None,
    rule_configs_complete: bool,
    validate_rule_configs: Callable[[list[object], bool], tuple[list[str], list[str], list[str]]],
    scan_id: str,
) -> list[ViolationDict]:
    """Validate and apply per-rule overrides to the collected violations.

    Args:
        violations: Violations from the validator fan-out.
        rule_configs: Per-rule overrides, or None.
        rule_configs_complete: Whether the overrides represent the full catalog.
        validate_rule_configs: Audit callback for the override set.
        scan_id: Request identifier for logging.

    Returns:
        Violations with disabled non-infrastructure rules removed and
        severities overridden.

    Raises:
        ValueError: If ``rule_configs_complete`` is ``True`` and either
            direction of the bidirectional audit fails (unknown IDs the
            Engine cannot execute, or known IDs absent from the config).
    """
    if rule_configs or rule_configs_complete:
        configs = rule_configs if rule_configs is not None else []
        unknown, missing, divergent = validate_rule_configs(configs, rule_configs_complete)
        if rule_configs_complete:
            # ADR-041 §5: the Gateway path performs a bidirectional audit
            # and hard-fails on unknown *or* missing rule IDs so catalog
            # skew forces upgrade completion instead of scanning silently.
            # (Relaxing this to degraded-continue needs an ADR-041
            # amendment plus a client-visible degraded flag — tracked.)
            # Divergent repeats fail closed the same way: conflicting
            # enabled/severity flags for one rule would otherwise resolve
            # by row order while the audit attests in-sync.
            errors: list[str] = []
            if unknown:
                errors.append(f"unknown rule IDs: {unknown}")
            if missing:
                errors.append(f"missing rule IDs (known to this engine but absent from config): {missing}")
            if divergent:
                errors.append(
                    f"divergent rule configs for {divergent}: same rule with conflicting "
                    "enabled/severity/enforced flags — refusing to guess"
                )
            if errors:
                raise ValueError(
                    f"Rule catalog mismatch (bidirectional audit): {'; '.join(errors)}. "
                    "The Gateway catalog is out of sync with this engine."
                )
        elif unknown or divergent:
            logger.warning(
                "rule_configs references unknown rule IDs (scan=%s): %s — ignoring; divergent repeats: %s",
                scan_id,
                unknown,
                divergent,
            )
        violations = _apply_rule_configs(violations, configs)
    return violations


@dataclass(frozen=True)
class ScanOutcome:
    """Typed result of an engine scan pipeline run.

    Attributes:
        violations: Processed violation dictionaries from all validators.
        diagnostics: Aggregated scan diagnostics, when collected.
        session_id: Resolved session identifier used for the venv.
        validator_logs: Progress log batches emitted by validators.
        hierarchy_payload: OPA hierarchy payload, when produced.
        venv: Session venv used by this scan.
        requirements_files: Requirements file paths discovered in the project.
        specified_fqcns: Collection FQCNs explicitly requested or discovered.
        learned_fqcns: Collection FQCNs referenced by the parsed hierarchy.
        content_graph: Parsed ContentGraph, when available.
    """

    violations: list[ViolationDict]
    diagnostics: ScanDiagnostics | None
    session_id: str
    validator_logs: list[list[ProgressUpdate]]
    hierarchy_payload: Mapping[str, object] | None
    venv: VenvSession | None
    requirements_files: list[str]
    specified_fqcns: set[str]
    learned_fqcns: set[str]
    content_graph: ContentGraph | None


async def execute_scan(
    get_venv_manager: Callable[[], VenvSessionManager],
    activate_galaxy_proxy_config: Callable[[Path | None], AbstractAsyncContextManager[None]],
    validate_rule_configs: Callable[[list[object], bool], tuple[list[str], list[str], list[str]]],
    temp_dir: Path,
    files: list[File],
    scan_id: str,
    *,
    dependency_files: Mapping[str, bytes] | None = None,
    ansible_context_files: Sequence[File] = (),
    ansible_core_version: str = "",
    collection_specs: list[str] | None = None,
    include_scandata: bool = True,
    session_id: str = "",
    progress_callback: Callable[[str, str, float, int], None] | None = None,
    galaxy_cfg_path: Path | None = None,
    rule_configs: list[object] | None = None,
    rule_configs_complete: bool = False,
    skip_validators: frozenset[str] = frozenset(),
    rescan_deps: bool = False,
) -> ScanOutcome:
    """Load the project, prepare its session venv, and run the validators.

    Args:
        get_venv_manager: Lazily provide the engine-owned venv manager.
        activate_galaxy_proxy_config: Scope Galaxy config to venv acquisition.
        validate_rule_configs: Audit rule overrides against the engine catalog.
        temp_dir: Directory containing the materialized files.
        files: Original File protos (for ValidateRequest).
        scan_id: Request ID for correlation.
        dependency_files: Gateway-fetched Git dependency snapshot.
        ansible_context_files: Project config and local plugin files for Ansible.
        ansible_core_version: Ansible core version constraint.
        collection_specs: Collection specifiers (may be extended by discovery).
        include_scandata: Whether to include scandata in engine call.
        session_id: Client-provided session ID for venv reuse.
        progress_callback: Optional callback ``(phase, message, fraction)``
            for streaming per-validator progress to callers.
        galaxy_cfg_path: Session-scoped ``ansible.cfg`` for Galaxy auth
            (ADR-045). In daemon mode this is temporarily exposed to the
            in-process Galaxy Proxy during venv acquisition.
        rule_configs: Per-rule overrides from ``ScanOptions`` (ADR-041).
            When provided, disabled rules are filtered and severity is
            overridden after validator fan-out.
        rule_configs_complete: When ``True`` the incoming ``rule_configs``
            represents the full catalog (Gateway path).  The Engine
            performs bidirectional audit and hard-fails on unknown **or**
            missing rule IDs.  When ``False`` (CLI path), unknown IDs
            produce a warning only.
        skip_validators: Validator names to exclude from fan-out
            (e.g. ``{"collection_health", "dep_audit"}``).  Allows
            request-scoped control over optional validators (ADR-051).
        rescan_deps: Bust the collection health findings cache instead of
            serving cached results (ADR-051, ``--rescan-deps``).

    Raises:
        CollectionDependencyError: If one or more required collections
            could not be installed into the session venv.

    Returns:
        Typed scan outcome carrying violations, diagnostics, session state,
        validator logs, collections, and the content graph.
    """
    from apme_engine.daemon.git_dependencies import build_git_collection_wheels, install_git_dependencies
    from apme_engine.validators.ansible._venv import DEFAULT_VERSION
    from apme_engine.venv_manager.session import _venv_site_packages
    from apme_engine.venv_manager.venv_collections import LocalCollectionWheel, _requirements_hash

    scan_t0 = time.monotonic()
    collection_specs = list(collection_specs or [])

    core_version = ansible_core_version or DEFAULT_VERSION
    sid = session_id or uuid.uuid4().hex[:12]

    git_collections: set[str] = set()
    git_wheels: dict[str, LocalCollectionWheel] | None = None

    def acquire_scoped(venv_id: str, specs: list[str]) -> VenvSession:
        nonlocal git_wheels
        manager = get_venv_manager()
        if git_collections and dependency_files:
            if git_wheels is None:
                git_wheels = build_git_collection_wheels(dependency_files)
            return manager.acquire(venv_id, core_version, specs, local_wheels=git_wheels)
        return manager.acquire(venv_id, core_version, specs)

    if dependency_files:
        git_collections = {
            ".".join(path.split("/")[1:3]) for path in dependency_files if path.startswith("ansible_collections/")
        }
        snapshot_prefix = "-git-wheel-" if git_collections else "-git-"
        sid += snapshot_prefix + engine_upload._hash_upload_files(dependency_files)[:16]
        discovered_specs, _ = _discover_collection_specs(files)
        initial_specs = merge_collection_specs(collection_specs, discovered_specs, [])
        initial_specs = [spec for spec in initial_specs if spec.split(":")[0] not in git_collections]
        initial_specs.extend(sorted(git_collections))
        git_base_sid = sid
        sid = f"{git_base_sid}-{_requirements_hash(initial_specs)[:16]}"
        loop = asyncio.get_running_loop()
        git_venv = await loop.run_in_executor(None, get_venv_manager().peek_warm, sid, core_version, initial_specs)
        if git_venv is None:
            async with limit_venv_builds() as release_on, activate_galaxy_proxy_config(galaxy_cfg_path):
                acquire_future = loop.run_in_executor(None, acquire_scoped, sid, initial_specs)
                release_on(cast(asyncio.Future[object], acquire_future))
                git_venv = await asyncio.shield(acquire_future)
        if git_venv.failed_collections:
            raise CollectionDependencyError(git_venv.failed_collections)
        await asyncio.get_running_loop().run_in_executor(
            None, install_git_dependencies, git_venv.venv_root, dependency_files
        )

    # Check for warm session venv so the loader can resolve pre-installed collections
    dependency_dir = ""
    warm = get_venv_manager().get(sid, core_version)
    if warm and warm.venv_root.is_dir():
        with contextlib.suppress(FileNotFoundError):
            dependency_dir = str(_venv_site_packages(warm.venv_root))
        if dependency_dir:
            logger.debug("Session(%s): warm venv, dependency_dir=%s", sid, dependency_dir)

    # 1. Project load (parse + build ContentGraph)
    ctx = contextvars.copy_context()
    context_obj = await asyncio.get_event_loop().run_in_executor(
        None,
        ctx.run,
        lambda: run_scan(
            str(temp_dir),
            str(temp_dir),
            include_scandata=include_scandata,
            dependency_dir=dependency_dir,
        ),
    )

    if not context_obj.hierarchy_payload:
        logger.warning("Scan: no hierarchy payload produced (req=%s)", scan_id)
        # File validators still assess configuration-only snapshots.
        context_obj.hierarchy_payload = {"hierarchy": []}

    # 2. Collection discovery
    discovered, requirements_found = _discover_collection_specs(files)
    if not dependency_files and _has_git_collection_requirements(files):
        logger.warning(
            "Git collection requirements were skipped because no dependency snapshot was supplied (req=%s)", scan_id
        )
    hierarchy_collections = context_obj.hierarchy_payload.get("collection_set", [])
    if not isinstance(hierarchy_collections, list):
        hierarchy_collections = []

    logger.info(
        "Collection discovery (req=%s): requirements=%s, hierarchy_fqcns=%s, request_specs=%s",
        scan_id,
        discovered,
        hierarchy_collections,
        collection_specs,
    )

    collection_specs = merge_collection_specs(
        collection_specs,
        discovered,
        hierarchy_collections,
    )
    collection_specs = [spec for spec in collection_specs if spec.split(":")[0] not in git_collections]
    collection_specs.extend(sorted(git_collections))
    logger.info("Collection specs merged (req=%s): %s", scan_id, collection_specs)
    if dependency_files:
        # A changed Galaxy request gets a distinct venv, so incremental pip
        # installs cannot overwrite a Git snapshot already used by readers.
        sid = f"{git_base_sid}-{_requirements_hash(collection_specs)[:16]}"

    # 3. Venv acquire (always — creates or incrementally installs).
    # PE-20: cap concurrent pip/galaxy builds across sessions so one
    # unauthenticated client cannot starve scans. Warm hits never take
    # a build slot: peek first without the semaphore, and only take a
    # slot when a cold build or incremental install is actually needed
    # (acquire re-checks under the same file lock, so the peek cannot
    # race a concurrent build into an inconsistent venv).
    # peek_warm installs nothing, so it runs outside the Galaxy config
    # override; the build slot is acquired before activating the config
    # so a session never waits up to _VENV_BUILD_WAIT_S while holding
    # the process-wide Galaxy lock and ANSIBLE_CONFIG override (which
    # would leak its credentials to lock-free sessions via the
    # in-process proxy and block all other Galaxy-config sessions).
    venv_session = await asyncio.get_event_loop().run_in_executor(
        None,
        ctx.run,
        get_venv_manager().peek_warm,
        sid,
        core_version,
        collection_specs,
    )
    if venv_session is None:
        async with limit_venv_builds() as release_on, activate_galaxy_proxy_config(galaxy_cfg_path):
            loop = asyncio.get_event_loop()
            acquire_future = loop.run_in_executor(
                None,
                ctx.run,
                acquire_scoped,
                sid,
                collection_specs,
            )
            # Hold the build slot until the worker finishes, even if cancelled.
            release_on(cast(asyncio.Future[object], acquire_future))
            venv_session = await asyncio.shield(acquire_future)
    git_wheels = None
    venv_path = str(venv_session.venv_root)
    if venv_session.failed_collections:
        logger.error(
            "collection_dependency_failed session=%s req=%s failed_collections=%s outcome=scan_aborted",
            sid,
            scan_id,
            ", ".join(venv_session.failed_collections),
        )
        raise CollectionDependencyError(venv_session.failed_collections)
    if dependency_files:
        await asyncio.get_running_loop().run_in_executor(
            None, install_git_dependencies, venv_session.venv_root, dependency_files
        )
        if _requirements_hash(collection_specs) != _requirements_hash(initial_specs):
            # Hierarchy discovery selected a different environment. Rebuild
            # against its complete dependencies before serializing the graph.
            dependency_dir = str(_venv_site_packages(venv_session.venv_root))
            context_obj = await asyncio.get_running_loop().run_in_executor(
                None,
                ctx.run,
                lambda: run_scan(
                    str(temp_dir),
                    str(temp_dir),
                    include_scandata=include_scandata,
                    dependency_dir=dependency_dir,
                ),
            )
            if not context_obj.hierarchy_payload:
                context_obj.hierarchy_payload = {"hierarchy": []}
    logger.info(
        "Venv: ready (%d collections installed, session=%s, req=%s)",
        len(venv_session.installed_collections),
        sid,
        scan_id,
    )

    validate_request, content_graph_data, content_graph = await _build_validate_request(
        context_obj=context_obj,
        files=files,
        core_version=core_version,
        collection_specs=collection_specs,
        sid=sid,
        venv_path=venv_path,
        rule_configs=rule_configs,
        scan_id=scan_id,
        rescan_deps=rescan_deps,
    )

    _pcb = progress_callback

    violations, validator_diagnostics, validator_logs, fan_out_ms = await _fan_out_validators(
        validate_request=validate_request,
        files=files,
        ansible_context_files=ansible_context_files,
        skip_validators=skip_validators,
        progress_callback=progress_callback,
        scan_id=scan_id,
    )
    violations = _apply_scan_rule_configs(
        violations,
        rule_configs,
        rule_configs_complete,
        validate_rule_configs,
        scan_id,
    )
    before_noqa = len(violations)
    violations = filter_noqa_violations(violations, content_graph if isinstance(content_graph, ContentGraph) else None)
    if len(violations) < before_noqa:
        logger.info(
            "Fan-out: dropped %d violation(s) via # noqa (req=%s)",
            before_noqa - len(violations),
            scan_id,
        )

    violations = _deduplicate_violations(_sort_violations(violations))
    violations = _filter_file_noqa(violations)
    _attach_snippets(violations, files)

    total_ms = (time.monotonic() - scan_t0) * 1000
    ediag = context_obj.engine_diagnostics
    diag = ScanDiagnostics(
        engine_parse_ms=ediag.parse_ms,
        engine_annotate_ms=ediag.annotate_ms,
        engine_total_ms=ediag.total_ms,
        files_scanned=ediag.files_scanned,
        graph_nodes_built=ediag.graph_nodes_built,
        total_violations=len(violations),
        validators=validator_diagnostics,
        fan_out_ms=fan_out_ms,
        total_ms=total_ms,
    )
    specified_fqcns = {s.split(":")[0] for s in discovered} | git_collections
    learned_fqcns = {str(c) for c in hierarchy_collections if isinstance(c, str)}

    logger.info("Scan: pipeline done (%.0fms, %d violations, req=%s)", total_ms, len(violations), scan_id)
    try:
        from apme_engine.observability import record_scan_diagnostics

        record_scan_diagnostics(diag, status="ok")
    except Exception:  # noqa: BLE001 — metrics must never break the scan pipeline
        logger.debug("Failed to record scan metrics", exc_info=True)
    return ScanOutcome(
        violations=violations,
        diagnostics=diag,
        session_id=sid,
        validator_logs=validator_logs,
        hierarchy_payload=context_obj.hierarchy_payload,
        venv=venv_session,
        requirements_files=requirements_found,
        specified_fqcns=specified_fqcns,
        learned_fqcns=learned_fqcns,
        content_graph=content_graph if isinstance(content_graph, ContentGraph) else None,
    )
