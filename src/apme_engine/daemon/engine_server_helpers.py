"""Pure helpers shared by the Engine gRPC servicer and its mixins."""

from __future__ import annotations

import asyncio
import configparser
import contextlib
import logging
import os
import posixpath
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TypeVar

from apme.v1.common_pb2 import (
    CollectionRef,
    File,
    GalaxyServerDef,
    ProjectManifest,
    PythonPackageRef,
)
from apme.v1.engine_pb2 import (
    FileDiff,
    ScanOptions,
)
from apme.v1.validate_pb2 import ValidateRequest
from apme_engine.daemon import engine_scan
from apme_engine.daemon.engine_scan import (
    RequiredValidatorDependencyError,
    _apply_rule_configs,
    _attach_snippets,
    _deduplicate_violations,
    _filter_file_noqa,
    _is_file_finding,
    _sort_violations,
)
from apme_engine.daemon.session import (
    SessionState,
)
from apme_engine.daemon.session_approval import (
    _enrich_violations_from_graph,
)
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.engine.models import RemediationClass, ViolationDict
from apme_engine.infra_violation import (
    merge_infrastructure_violations,
)
from apme_engine.rule_ids import normalize_rule_id

logger = logging.getLogger("apme.engine")

_ExecutorResult = TypeVar("_ExecutorResult")


@dataclass(frozen=True)
class _FormatBatchResult:
    """Result of batch formatting: diffs for changed files and skip diagnostics.

    Attributes:
        diffs: FileDiff protos for files whose content changed.
        skipped: ``(path, reason)`` pairs for files that could not be formatted.
    """

    diffs: list[FileDiff]
    skipped: list[tuple[str, str]] = field(default_factory=list)


_MAX_CONCURRENT_RPCS = int(os.environ.get("APME_ENGINE_MAX_RPCS", "16"))
# Allow a control command already on its way to arrive without leaving an idle RPC open indefinitely.
_EXPIRED_SESSION_COMMAND_GRACE_S = 5


_ANSIBLE_PLUGIN_DIR_NAMES = frozenset({"action_plugins", "library", "module_utils", "modules", "plugins"})
_ANSIBLE_COLLECTION_PART = "ansible_collections"


def _ansible_context_files(files: Mapping[str, bytes]) -> list[File]:
    """Select uploaded files needed to reconstruct Ansible project context.

    Task rescans carry their task payload separately, so Ansible only needs
    project config and local plugin sources in addition to the task payload.
    Plugin sources are selected from configured roots, standard role plugin
    directories, and collection plugin trees rather than arbitrary directories
    whose names happen to resemble plugin locations.

    Args:
        files: Current project files keyed by normalized relative path.

    Returns:
        Config and plugin files required for Ansible plugin resolution.
    """
    configs = [(path, content) for path, content in files.items() if PurePosixPath(path).name == "ansible.cfg"]
    plugin_roots: set[str] = set()

    def add_roots(raw_paths: str, base: str = ".") -> None:
        for raw_path in raw_paths.split(os.pathsep):
            value = raw_path.strip()
            if not value or posixpath.isabs(value):
                continue
            normalized = posixpath.normpath(posixpath.join(base, value))
            if normalized != ".." and not normalized.startswith("../"):
                plugin_roots.add(normalized.rstrip("/"))

    plugin_roots.update({"library", "action_plugins"})

    for config_path, content in configs:
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read_string(content.decode("utf-8"))
        except (UnicodeDecodeError, configparser.Error):
            continue
        if parser.has_section("defaults"):
            for option in ("library", "action_plugins"):
                if parser.has_option("defaults", option):
                    add_roots(parser.get("defaults", option), posixpath.dirname(config_path) or ".")

    for env_name in (
        "ANSIBLE_LIBRARY",
        "ANSIBLE_ACTION_PLUGINS",
    ):
        add_roots(os.environ.get(env_name, ""))

    selected: list[File] = []
    for path, content in files.items():
        parsed = PurePosixPath(path)
        parts = parsed.parts
        is_config = parsed.name == "ansible.cfg"
        collection_root = next(
            (index for index, part in enumerate(parts) if part == _ANSIBLE_COLLECTION_PART and len(parts) > index + 3),
            None,
        )
        in_collection_plugins = (
            collection_root is not None and len(parts) > collection_root + 3 and parts[collection_root + 3] == "plugins"
        )
        in_role_plugin_dir = any(
            part == "roles" and len(parts) > index + 2 and parts[index + 2] in _ANSIBLE_PLUGIN_DIR_NAMES
            for index, part in enumerate(parts)
        )
        in_configured_root = any(
            root == "." or path == root or path.startswith(root.rstrip("/") + "/") for root in plugin_roots
        )
        is_plugin_source = parsed.suffix == ".py" and (
            in_collection_plugins or in_role_plugin_dir or in_configured_root
        )
        is_collection_metadata = collection_root is not None and (
            parts[collection_root + 3 :] == ("MANIFEST.json",)
            or parts[collection_root + 3 :] == ("meta", "runtime.yml")
        )
        if is_config or is_plugin_source or is_collection_metadata:
            selected.append(File(path=path, content=content))
    return selected


def _write_session_galaxy_cfg(
    galaxy_servers: Sequence[GalaxyServerDef],
) -> Path | None:
    """Write a session-scoped ``ansible.cfg`` from proto Galaxy server defs (ADR-045).

    The caller is responsible for cleaning up the temp directory
    (typically via ``SessionState.cleanup``).

    Args:
        galaxy_servers: Ordered sequence of ``GalaxyServerDef`` proto messages.

    Returns:
        Path to the written ``ansible.cfg``, or ``None`` if no servers were
        provided or none had a url.
    """
    if not galaxy_servers:
        return None

    from galaxy_proxy.collection_downloader import (  # noqa: PLC0415
        GalaxyServerConfig,
        write_temp_ansible_cfg,
    )

    seen_names: set[str] = set()
    configs: list[GalaxyServerConfig] = []
    for i, s in enumerate(galaxy_servers):
        url = (s.url or "").strip()
        if not url:
            continue
        base_name = s.name or f"server_{i}"
        name = base_name
        suffix = 1
        while name in seen_names:
            name = f"{base_name}_{suffix}"
            suffix += 1
        seen_names.add(name)
        configs.append(
            GalaxyServerConfig(
                name=name,
                url=url,
                token=s.token or None,
                auth_url=s.auth_url or None,
                validate_certs=s.validate_certs if s.HasField("validate_certs") else None,
            )
        )
    if not configs:
        return None

    cfg_dir = Path(tempfile.mkdtemp(prefix="apme-galaxy-session-"))
    try:
        return write_temp_ansible_cfg(configs, cfg_dir)
    except Exception:
        logger.exception("Failed to write session Galaxy config in %s", cfg_dir)
        return None


_DEP_HEALTH_SOURCES = frozenset({"collection_health", "dep_audit"})
_INFRASTRUCTURE_RULES = frozenset({"R901", "R902"})


def _merge_session_infrastructure_violations(
    session: SessionState,
    violations: list[ViolationDict],
    *,
    assessed_sources: Sequence[str] = (),
    assessed_scopes: Mapping[str, frozenset[str] | None] | None = None,
) -> None:
    """Reconcile retained rescan infrastructure failures across approval gates.

    Args:
        session: Active session retaining run-level findings.
        violations: Infrastructure failures reported by the latest rescan.
        assessed_sources: Validator names assessed by this rescan. Retained
            entries for those sources are cleared when the assessment covers
            the failed scope, while unassessed or partially assessed sources
            keep their retained findings.
        assessed_scopes: Per-source node IDs covered by this rescan. ``None``
            treats every assessed source as a full-project assessment.
    """
    session.infrastructure_violations = merge_infrastructure_violations(
        session.infrastructure_violations,
        violations,
        assessed_sources=assessed_sources,
        assessed_scopes=assessed_scopes,
    )


def _is_dep_health_finding(violation: Mapping[str, object]) -> bool:
    """Return whether a violation belongs in dependency-health summaries.

    Args:
        violation: Violation mapping from a scan or rescan.

    Returns:
        True for dependency-health findings, excluding validator infrastructure errors.
    """
    source = str(violation.get("source") or "")
    rule_id = normalize_rule_id(str(violation.get("rule_id") or ""))
    return source in _DEP_HEALTH_SOURCES and rule_id not in _INFRASTRUCTURE_RULES


async def _refresh_session_file_violations(session: SessionState) -> None:
    """Reassess file findings against the session's currently applied bytes.

    The complete snapshot can also raise GraphTransportError during transport.

    Args:
        session: Session with the complete applied file snapshot.

    Raises:
        RequiredValidatorDependencyError: Native is unavailable or assessment fails.

    """
    address = os.environ.get("NATIVE_GRPC_ADDRESS")
    if not address:
        raise RequiredValidatorDependencyError("Required validator native not configured for file rescan")
    files = [File(path=path, content=content) for path, content in session.working_files.items()]
    result = await engine_scan._call_validator(
        address,
        ValidateRequest(request_id=f"{session.session_id}-file-rescan", files=files),
        stream_large_request=True,
        fail_on_infra=True,
    )
    if result.error:
        raise RequiredValidatorDependencyError(f"Required validator native file rescan failed: {result.error}")
    configs, _complete = _scan_rule_audit_inputs(session.scan_options)
    findings = [v for v in result.violations if _is_file_finding(v)]
    findings = _apply_rule_configs(findings, configs)
    findings = _filter_file_noqa(_deduplicate_violations(_sort_violations(findings)))
    _attach_snippets(findings, files)
    session.file_violations = findings


async def _finish_pending_file_reassessment(session: SessionState) -> None:
    """Write pending patches and refresh findings before completing a session.

    Args:
        session: Session holding applied patches and the continuation to resume.
    """
    if session.temp_dir is not None and session.pending_file_patches:
        from apme_engine.daemon import engine_server

        await asyncio.get_running_loop().run_in_executor(
            None, engine_server._write_patches_to_temp_dir, session.temp_dir, session.pending_file_patches
        )
    session.pending_file_patches = []
    from apme_engine.daemon import engine_server

    await engine_server._refresh_session_file_violations(session)
    _sync_session_file_report(session)
    session.pending_file_reassessment = ""


def _sync_session_file_report(session: SessionState) -> None:
    """Replace file findings in an existing report after applied changes.

    Args:
        session: Session with freshly reassessed file findings.
    """
    from apme_engine.remediation.partition import add_classification_to_violations, count_by_remediation_class

    remaining = [v for v in session.remaining_ai + session.remaining_manual if not _is_file_finding(v)]
    remaining.extend(dict(v) for v in session.file_violations)
    add_classification_to_violations(remaining)
    session.remaining_ai = [v for v in remaining if v.get("remediation_class") == RemediationClass.AI_CANDIDATE]
    session.remaining_manual = [v for v in remaining if v.get("remediation_class") != RemediationClass.AI_CANDIDATE]
    if session.report is not None:
        counts = count_by_remediation_class(remaining)
        session.report.remaining_ai = counts.get("ai-candidate", 0)
        session.report.remaining_manual = counts.get("manual-review", 0)
        del session.report.remaining_violations[:]
        session.report.remaining_violations.extend(violation_dict_to_proto(v) for v in remaining)


def _collect_ai_triage_candidates(session: SessionState) -> list[ViolationDict]:
    """Return open AI-candidate findings on the session graph for escalation triage.

    Snippets use the **current** node YAML (post–Gate 1 / Quick-fix apply),
    not ``progression[0]`` scan baseline — that is what Abbenay will see next.

    Args:
        session: Session with a post–Tier-1 ContentGraph.

    Returns:
        Violation dicts classified as AI-candidate (enriched with node_type).
    """
    from apme_engine.graph.content_graph import ContentGraph  # noqa: PLC0415
    from apme_engine.remediation.partition import add_classification_to_violations  # noqa: PLC0415
    from apme_engine.remediation.proposal_yaml import normalize_proposal_yaml  # noqa: PLC0415

    graph = session.content_graph
    if not isinstance(graph, ContentGraph):
        return []
    open_violations = [dict(v) for v in graph.query_violations(status="open")]
    add_classification_to_violations(open_violations)
    _enrich_violations_from_graph(open_violations, graph, fixed=False)
    out: list[ViolationDict] = []
    for v in open_violations:
        rc = v.get("remediation_class")
        rc_val = rc.value if isinstance(rc, RemediationClass) else str(rc or "")
        path = str(v.get("path") or "").strip()
        if rc_val != RemediationClass.AI_CANDIDATE.value or not path:
            continue
        # Overwrite scan-baseline snippet with live post–Quick-fix YAML.
        node = graph.get_node(path)
        if node is not None and node.yaml_lines:
            v["original_yaml"] = normalize_proposal_yaml(node.yaml_lines)
            v["node_line_start"] = node.line_start
        out.append(v)
    return out


def _filter_violations_by_escalate_targets(
    violations: list[ViolationDict],
    targets: list[tuple[str, frozenset[str]]] | None,
) -> list[ViolationDict]:
    """Keep violations matching AI escalate allow-list.

    Args:
        violations: Open violation dicts.
        targets: ``(path, rule_ids)``; empty ``rule_ids`` means entire path.
            ``None`` = no filter (allow all). Empty list = skip AI.
            Rule IDs are compared after ``normalize_rule_id`` (legacy
            ``native:`` prefix).

    Returns:
        Filtered list (or all / none per ``targets``).
    """
    if targets is None:
        return violations
    if not targets:
        return []
    allowed: list[ViolationDict] = []
    for v in violations:
        path = str(v.get("path") or "")
        rule = normalize_rule_id(str(v.get("rule_id") or ""))
        for t_path, rule_ids in targets:
            if path != t_path:
                continue
            if not rule_ids:
                allowed.append(v)
                break
            normalized_ids = frozenset(normalize_rule_id(r) for r in rule_ids)
            if rule in normalized_ids:
                allowed.append(v)
                break
    return allowed


def _decline_skipped_ai_escalation(session: SessionState) -> int:
    """Sticky-decline open AI-candidates not on the escalate allow-list.

    Gate 2 ``remediate`` rescans the full graph after each AI attempt; without
    this, skipped locations reopen as ``open`` and Abbenay runs on them too.

    Args:
        session: Session with ``ai_escalate_targets`` set (not ``None``).

    Returns:
        Number of ledger rows declined.
    """
    from apme_engine.graph.content_graph import ContentGraph  # noqa: PLC0415
    from apme_engine.remediation.partition import add_classification_to_violations  # noqa: PLC0415

    targets = session.ai_escalate_targets
    if targets is None:
        return 0
    graph = session.content_graph
    if not isinstance(graph, ContentGraph):
        return 0

    open_violations = [dict(v) for v in graph.query_violations(status="open")]
    add_classification_to_violations(open_violations)
    allowed = _filter_violations_by_escalate_targets(open_violations, targets)
    # Match ContentGraph ledger keys (path + normalized rule_id).
    allowed_keys = {(str(v.get("path") or ""), normalize_rule_id(str(v.get("rule_id") or ""))) for v in allowed}

    skipped: list[ViolationDict] = []
    for v in open_violations:
        rc = v.get("remediation_class")
        rc_val = rc.value if isinstance(rc, RemediationClass) else str(rc or "")
        if rc_val != RemediationClass.AI_CANDIDATE.value:
            continue
        key = (str(v.get("path") or ""), normalize_rule_id(str(v.get("rule_id") or "")))
        if key not in allowed_keys:
            skipped.append(v)

    if not skipped:
        return 0
    n = graph.decline_open_violations(skipped)
    if n:
        logger.info(
            "AI escalation: declined %d skipped AI-candidate(s) on session %s",
            n,
            session.session_id,
        )
    return n


def _classify_collections(
    installed: list[tuple[str, str, str, str]],
    specified_fqcns: set[str],
    learned_fqcns: set[str],
) -> list[tuple[str, str, str, str, str]]:
    """Classify each installed collection by how it was discovered.

    Args:
        installed: ``(fqcn, version, license, supplier)`` tuples from
            ``list_installed_collections``.
        specified_fqcns: FQCNs explicitly listed in requirements files.
        learned_fqcns: FQCNs discovered via playbook FQCN references.

    Returns:
        List of ``(fqcn, version, source, license, supplier)`` where *source*
        is one of ``"specified"``, ``"learned"``, or ``"dependency"``.
    """
    result: list[tuple[str, str, str, str, str]] = []
    for fqcn, version, lic, supplier in installed:
        if fqcn in specified_fqcns:
            source = "specified"
        elif fqcn in learned_fqcns:
            source = "learned"
        else:
            source = "dependency"
        result.append((fqcn, version, source, lic, supplier))
    return result


def _file_proto_from_path(fp: str, temp_dir: Path) -> File:
    """Read a file from disk and return a relative-path File proto.

    Args:
        fp: Absolute or relative path to read.
        temp_dir: Session temp root for relative path computation.

    Returns:
        File proto with path relative to ``temp_dir`` when possible.
    """
    p = Path(fp)
    rel = str(p.relative_to(temp_dir)) if p.is_absolute() else fp
    return File(path=rel, content=p.read_bytes())


def _load_yaml_originals(yaml_paths: list[str], temp_dir: Path) -> dict[str, str]:
    """Load YAML file contents keyed by absolute and relative paths.

    Args:
        yaml_paths: Paths to YAML files on disk.
        temp_dir: Session temp root for relative keys.

    Returns:
        Mapping of path strings to file text.
    """
    originals: dict[str, str] = {}
    for yp in yaml_paths:
        with contextlib.suppress(OSError):
            content = Path(yp).read_text(encoding="utf-8")
            originals[yp] = content
            with contextlib.suppress(ValueError):
                originals[str(Path(yp).relative_to(temp_dir))] = content
    return originals


def _build_manifest(session: SessionState) -> ProjectManifest:
    """Build a ProjectManifest from session state captured during scanning.

    Constructs ``CollectionRef`` messages from classified ``(fqcn, version,
    source, license, supplier)`` tuples and ``PythonPackageRef`` from
    ``(name, version, license, supplier)`` tuples in ``installed_packages``.

    Args:
        session: Session with manifest fields populated by ``scan_fn``.

    Returns:
        ProjectManifest ready for embedding in FixCompletedEvent.
    """
    collections: list[CollectionRef] = [
        CollectionRef(
            fqcn=fqcn,
            version=version,
            source=source,
            license=lic,
            supplier=sup,
            repository=session.collection_repositories.get((fqcn, version), ""),
        )
        for fqcn, version, source, lic, sup in session.installed_collections
    ]

    packages: list[PythonPackageRef] = [
        PythonPackageRef(name=name, version=ver, license=lic, supplier=sup)
        for name, ver, lic, sup in session.installed_packages
    ]

    return ProjectManifest(
        ansible_core_version=session.ansible_core_version,
        collections=collections,
        python_packages=packages,
        requirements_files=session.requirements_files,
        dependency_tree=session.dependency_tree,
    )


def _scan_rule_audit_inputs(scan_opts: ScanOptions | None) -> tuple[list[object], bool]:
    """Extract the ADR-041 rule-catalog audit inputs from scan options.

    The completeness flag is forwarded independently of list emptiness: an
    empty catalog attested complete must still hard-fail the bidirectional
    audit (missing IDs) instead of silently scanning with the audit skipped.

    Args:
        scan_opts: Scan options from the client's first upload chunk, if any.

    Returns:
        Tuple of (rule configs, completeness flag).
    """
    if scan_opts is None:
        return [], False
    return list(scan_opts.rule_configs), scan_opts.rule_configs_complete
