"""ContentGraphScanner — drives GraphRule evaluation over a ContentGraph.

Iterates over all owned nodes in the graph, applying each GraphRule's
``match`` / ``process`` contract.  Results are collected as
``GraphRuleResult`` objects and aggregated into a ``GraphScanReport``.

Also provides ``graph_report_to_violations`` for converting results to
the ``ViolationDict`` format expected by the gRPC response path.

Supports inline ``# noqa: <rule_id>`` comments in YAML to suppress
specific rules on a per-task basis.  Native rules skip noqa'd IDs during
``scan()`` unless the rule is enforced via ``RuleConfig`` (ADR-041);
``filter_noqa_violations()`` applies the same comments to merged
validator findings (e.g. OPA) in the engine after fan-out while honoring
the resolved ``_enforced`` metadata.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import threading
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from apme_engine.graph._loader import load_classes_in_dir
from apme_engine.graph.audit_metadata import AUDIT_JSON_METADATA_KEYS, serialize_audit_metadata_value
from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeScope, NodeType
from apme_engine.graph.noqa import parse_noqa as parse_noqa
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.severity import get_severity, severity_to_label
from apme_engine.graph.types import RuleScope, ViolationDict
from apme_engine.rule_ids import normalize_rule_id

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Scan report
# ---------------------------------------------------------------------------


@dataclass
class GraphNodeResult:
    """Results of evaluating all rules against a single graph node.

    Attributes:
        node_id: ContentGraph node identifier.
        node: ContentNode snapshot for reference.
        rule_results: Outcomes from every matched rule.
    """

    node_id: str = ""
    node: ContentNode | None = None
    rule_results: list[GraphRuleResult] = field(default_factory=list)


@dataclass
class GraphScanReport:
    """Aggregated results of a full ContentGraph scan.

    Attributes:
        node_results: Per-node rule outcomes.
        rules_evaluated: Number of enabled rules in the scan.
        nodes_scanned: Number of nodes visited.
        elapsed_ms: Total wall-clock time in milliseconds.
        missing_requested_rule_ids: Rule IDs explicitly requested but not loaded.
        audit_serialization_failures: Count of audit metadata fields dropped on encode failure.
    """

    node_results: list[GraphNodeResult] = field(default_factory=list)
    rules_evaluated: int = 0
    nodes_scanned: int = 0
    elapsed_ms: float = 0.0
    missing_requested_rule_ids: list[str] = field(default_factory=list)
    audit_serialization_failures: int = 0


# ---------------------------------------------------------------------------
# Rule loader
# ---------------------------------------------------------------------------


def native_rules_dir() -> str:
    """Return the absolute path to the built-in graph-rules directory.

    Useful for callers outside the native validator daemon that need
    to load the same rule set (e.g. the Engine remediation bridge).

    Returns:
        Absolute path to ``graph/rules``.
    """
    return os.path.join(os.path.dirname(__file__), "rules")


DISABLED_BY_DEFAULT_GRAPH_RULE_IDS: frozenset[str] = frozenset({"R402", "R404"})


# ---------------------------------------------------------------------------
# Rule-class discovery cache (#388)
# ---------------------------------------------------------------------------
#
# ``load_classes_in_dir`` re-executes every rule module on each call. With
# ~150 rule files, that dominates repeated ``Validate`` requests (including
# incremental rescans during remediation convergence), while the discovered
# classes only change when rule files are added, removed, or modified.
# This cache stores discovered classes per directory, keyed by a fingerprint
# of the directory listing. Rule *instances* are still created fresh on
# every ``load_graph_rules`` call, preserving per-scan isolation (including
# per-instance scan state such as ``_scanned_dirs``).
#
# Approximation notes (accepted risks):
# - Loadable rule modules (``.py``, not ``*_test.py``) are fingerprinted by
#   SHA-256 content; other top-level files use ``(mtime_ns, size)``. Hidden
#   dot-prefixed ``.py`` files are included (``load_classes_in_dir`` loads them).
# - Cached classes are shared across scans: rules must keep mutable state
#   on instances, never on the class or module level (previously reset by
#   re-exec; now persistent for the daemon lifetime).
# - Keys are ``normpath``-normalized directory strings. ``rules_dir`` is
#   server-side (no proto field carries it), so growth is bounded by
#   in-tree callers passing ``native_rules_dir()``.

# Fingerprint: sorted (filename, token) for top-level files.
_DirFingerprint = tuple[tuple[str, str], ...]

_rule_class_cache: dict[str, tuple[_DirFingerprint, list[type[GraphRule]], list[str]]] = {}
_rule_class_cache_lock = threading.Lock()
# Serializes miss-path rediscovery so N concurrent Validates on a cold/stale
# cache share one re-exec instead of each paying full discovery (#4).
_rule_class_discovery_lock = threading.Lock()
# Bumped on every invalidate; miss-path writes only when the generation is
# unchanged, so an invalidation issued mid-load is not silently restored (#6).
_rule_class_cache_generation = 0
# Negative cache for error loads: (fingerprint, classes, errors, monotonic_ts).
# Persistent breakage costs only a fingerprint hash per scan within the
# cooldown; file changes still invalidate via fingerprint mismatch (#5).
_rule_class_error_cache: dict[str, tuple[_DirFingerprint, list[type[GraphRule]], list[str], float]] = {}
_RULE_CLASS_ERROR_COOLDOWN_S = 30.0


def _clear_rule_pycache(directory: str) -> None:
    """Remove bytecode for rule modules before rediscovery.

    ``importlib`` can reuse a stale ``.pyc`` when a rule file is rewritten
    with an unchanged timestamp (or within filesystem timestamp resolution).
    Called only on class-cache miss, when rule files are about to be re-exec'd.

    Args:
        directory: Rules directory whose ``__pycache__`` should be cleared.
    """
    pycache = os.path.join(directory, "__pycache__")
    if os.path.isdir(pycache):

        def _on_exc(func: object, path: str, exc: BaseException) -> None:
            logger.warning(
                "Failed to clear rule __pycache__ at %s: %s",
                pycache,
                exc,
            )

        shutil.rmtree(pycache, onexc=_on_exc)


def _is_loadable_rule_module(filename: str) -> bool:
    """Return whether ``filename`` is a rule module the loader would execute.

    Mirrors ``load_classes_in_dir``: direct ``.py`` files, excluding ``*_test.py``.
    Dot-prefixed names (e.g. ``.hidden_rule.py``) are included.

    Args:
        filename: Basename from a directory listing.

    Returns:
        True when the loader would import the file as a rule module.
    """
    return filename.endswith(".py") and not filename.endswith("_test.py")


def _dir_fingerprint(directory: str) -> _DirFingerprint | None:
    """Fingerprint top-level files in a directory.

    Loadable rule modules are keyed by SHA-256 content so same-size rewrites
    with preserved timestamps still invalidate the cache. Other top-level files
    use ``mtime_ns`` and size. Non-rule files that vanish or cannot be stat'ed
    between listing and fingerprinting are skipped. If a loadable rule module
    cannot be read, ``None`` is returned so discovery bypasses a stale cache.

    Args:
        directory: Directory to fingerprint.

    Returns:
        Sorted ``(filename, token)`` tuples, or ``None`` when the directory
        does not exist, cannot be listed, or a rule module cannot be read.
    """
    try:
        entries = os.listdir(directory)
    except OSError:
        return None
    fingerprint: list[tuple[str, str]] = []
    for filename in entries:
        full = os.path.join(directory, filename)
        if not os.path.isfile(full):
            continue
        if _is_loadable_rule_module(filename):
            try:
                with open(full, "rb") as fh:
                    digest = hashlib.file_digest(fh, "sha256").hexdigest()
            except OSError:
                return None
            fingerprint.append((filename, digest))
            continue
        try:
            stat = os.stat(full)
        except OSError:
            continue
        fingerprint.append((filename, f"m:{stat.st_mtime_ns}:{stat.st_size}"))
    fingerprint.sort()
    return tuple(fingerprint)


def _discover_rule_classes(directory: str) -> tuple[list[type[GraphRule]], list[str]]:
    """Discover GraphRule subclasses in a directory, using the class cache.

    On fingerprint match the cached classes are reused without re-executing
    rule modules; otherwise the directory is rescanned and the cache updated.
    Directories that cannot be fingerprinted (e.g. vanishing mid-scan) are
    loaded uncached, preserving the pre-cache behavior for that edge.
    Directories whose load reports errors use a short negative cache
    (same-fingerprint errors within the cooldown skip re-exec); file changes
    still invalidate via fingerprint mismatch, and fixed files reload.

    Args:
        directory: Directory containing rule modules.

    Returns:
        Tuple of (rule classes, error messages).
    """
    key = os.path.normpath(directory)
    fingerprint = _dir_fingerprint(directory)
    if fingerprint is None:
        classes, errors = load_classes_in_dir(directory, GraphRule, fail_on_error=False)
        return (
            [cls for cls in classes if isinstance(cls, type) and issubclass(cls, GraphRule)],
            errors,
        )
    with _rule_class_cache_lock:
        cached = _rule_class_cache.get(key)
        if cached is not None and cached[0] == fingerprint:
            logger.debug("Graph rule class cache hit: %s (%d classes)", key, len(cached[1]))
            return list(cached[1]), list(cached[2])
        err_entry = _rule_class_error_cache.get(key)
        if (
            err_entry is not None
            and err_entry[0] == fingerprint
            and time.monotonic() - err_entry[3] < _RULE_CLASS_ERROR_COOLDOWN_S
        ):
            logger.debug("Graph rule class error-cache hit: %s", key)
            return list(err_entry[1]), list(err_entry[2])
    # Single-flight: serialize rediscovery so concurrent misses share one load.
    with _rule_class_discovery_lock:
        with _rule_class_cache_lock:
            cached = _rule_class_cache.get(key)
            if cached is not None and cached[0] == fingerprint:
                logger.debug("Graph rule class cache hit: %s (%d classes)", key, len(cached[1]))
                return list(cached[1]), list(cached[2])
            err_entry = _rule_class_error_cache.get(key)
            if (
                err_entry is not None
                and err_entry[0] == fingerprint
                and time.monotonic() - err_entry[3] < _RULE_CLASS_ERROR_COOLDOWN_S
            ):
                logger.debug("Graph rule class error-cache hit: %s", key)
                return list(err_entry[1]), list(err_entry[2])
            generation = _rule_class_cache_generation
        logger.debug("Graph rule class cache miss: %s", key)
        _clear_rule_pycache(directory)
        classes, errors = load_classes_in_dir(directory, GraphRule, fail_on_error=False)
        # Narrowing mirror of the loader's only_subclass filter (for typing).
        rule_classes = [cls for cls in classes if isinstance(cls, type) and issubclass(cls, GraphRule)]
        with _rule_class_cache_lock:
            if _rule_class_cache_generation != generation:
                # Invalidated mid-load: do not restore the discarded entry.
                return list(rule_classes), list(errors)
            if not errors:
                _rule_class_cache[key] = (fingerprint, rule_classes, errors)
                _rule_class_error_cache.pop(key, None)
            else:
                _rule_class_error_cache[key] = (
                    fingerprint,
                    rule_classes,
                    errors,
                    time.monotonic(),
                )
        return list(rule_classes), list(errors)


def invalidate_graph_rule_cache(rules_dir: str = "") -> None:
    """Drop cached rule classes, forcing rediscovery on the next load.

    Intended for tests and future operator-triggered reload paths; the
    daemon otherwise relies on fingerprint invalidation (plus restarts).

    Args:
        rules_dir: Directory to invalidate, or empty to clear all entries.
    """
    global _rule_class_cache_generation
    with _rule_class_cache_lock:
        _rule_class_cache_generation += 1
        if rules_dir:
            norm = os.path.normpath(rules_dir)
            _rule_class_cache.pop(norm, None)
            _rule_class_error_cache.pop(norm, None)
        else:
            _rule_class_cache.clear()
            _rule_class_error_cache.clear()


def graph_rule_opt_in_from_rule_configs(rule_configs: Sequence[object] | None) -> list[str]:
    """Return disabled-by-default GraphRule IDs enabled via ``RuleConfig``.

    Args:
        rule_configs: Proto ``RuleConfig`` messages from ``ScanOptions``.

    Returns:
        Sorted rule IDs to opt in when loading native graph rules.
    """
    if not rule_configs:
        return []
    return sorted(
        rc.rule_id  # type: ignore[attr-defined]
        for rc in rule_configs
        if rc.enabled and rc.rule_id in DISABLED_BY_DEFAULT_GRAPH_RULE_IDS  # type: ignore[attr-defined]
    )


def enforced_rule_ids_from_rule_configs(rule_configs: Sequence[object] | None) -> list[str]:
    """Return enabled, enforced RuleConfig IDs for native graph noqa bypass.

    Duplicate normalized IDs resolve last-wins, matching the engine's
    ``_apply_rule_configs`` behavior. Legacy validator prefixes such as
    ``native:`` are stripped and IDs are uppercased to match ``parse_noqa``.

    Args:
        rule_configs: Proto ``RuleConfig`` messages from ``ScanOptions``.

    Returns:
        Sorted rule IDs whose resolved configuration is enabled and enforced.
    """
    if not rule_configs:
        return []
    resolved: dict[str, bool] = {}
    for rc in rule_configs:
        rule_id = normalize_rule_id(str(rc.rule_id).strip()).upper()  # type: ignore[attr-defined]
        if not rule_id:
            continue
        resolved[rule_id] = bool(rc.enabled and rc.enforced)  # type: ignore[attr-defined]
    return sorted(rule_id for rule_id, enforced in resolved.items() if enforced)


def load_graph_rules(
    rules_dir: str = "",
    rule_id_list: list[str] | None = None,
    opt_in_rule_ids: list[str] | None = None,
    exclude_rule_ids: list[str] | None = None,
    *,
    preserve_disabled_defaults: bool = False,
) -> tuple[list[GraphRule], list[str]]:
    """Discover and instantiate GraphRule subclasses from directories.

    Uses the same directory-scanning approach as ``risk_detector.load_rules``
    but filters for ``GraphRule`` subclasses instead of ``Rule``.

    Args:
        rules_dir: Colon-separated directories containing rule modules.
        rule_id_list: If non-empty, only include these rule IDs (restrictive
            whitelist).  IDs listed here are loaded even when the rule class
            sets ``enabled=False``.
        opt_in_rule_ids: In normal (non-whitelist) mode, additionally load
            these disabled-by-default rule IDs.
        exclude_rule_ids: Rule IDs to skip.
        preserve_disabled_defaults: When True, do not flip ``enabled=False`` rules
            to enabled even when explicitly requested via ``rule_id_list`` or
            ``opt_in_rule_ids``.  Used by the ADR-041 catalog collector.

    Returns:
        Tuple of sorted GraphRule instances and any requested rule IDs that
        failed to load.
    """
    if not rules_dir:
        return [], []
    if rule_id_list is None:
        rule_id_list = []
    if opt_in_rule_ids is None:
        opt_in_rule_ids = []
    if exclude_rule_ids is None:
        exclude_rule_ids = []

    rules: list[GraphRule] = []
    for directory in rules_dir.split(":"):
        if not os.path.isdir(directory):
            continue
        classes, errors = _discover_rule_classes(directory)
        for err in errors:
            logger.warning("Skipped graph rule: %s", err)
        for cls in classes:
            try:
                rule = cls()
                if not isinstance(rule, GraphRule):
                    continue
                if rule.rule_id in exclude_rule_ids:
                    continue
                if rule_id_list:
                    if rule.rule_id not in rule_id_list:
                        continue
                    explicitly_requested = True
                else:
                    explicitly_requested = rule.rule_id in opt_in_rule_ids
                    if not rule.enabled and not explicitly_requested:
                        continue
                if explicitly_requested and not rule.enabled and not preserve_disabled_defaults:
                    rule = replace(rule, enabled=True)
                rules.append(rule)
            except Exception:
                logger.warning("Failed to instantiate graph rule %s: %s", cls, traceback.format_exc())

    missing_requested: list[str] = []
    requested = (set(rule_id_list) | set(opt_in_rule_ids)) - set(exclude_rule_ids)
    if requested:
        loaded = {r.rule_id for r in rules}
        missing = sorted(requested - loaded)
        if missing:
            logger.warning("Requested graph rules not loaded: %s", missing)
            missing_requested = missing

    rules.sort(key=lambda r: r.precedence)
    return rules, missing_requested


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------

_SCANNABLE_TYPES = frozenset(
    {
        NodeType.TASK,
        NodeType.HANDLER,
        NodeType.BLOCK,
        NodeType.PLAY,
        NodeType.ROLE,
        NodeType.TASKFILE,
        NodeType.PLAYBOOK,
        NodeType.COLLECTION,
        NodeType.MODULE,
        NodeType.MODULE_UTILS,
        NodeType.FILTER_PLUGIN,
        NodeType.ACTION_PLUGIN,
        NodeType.LOOKUP_PLUGIN,
        NodeType.RULEBOOK,
        NodeType.RULESET,
    }
)

_AGGREGATE_SCOPE_NODE_TYPES: dict[str, frozenset[NodeType]] = {
    RuleScope.BLOCK.value: frozenset({NodeType.BLOCK}),
    RuleScope.PLAY.value: frozenset({NodeType.PLAY}),
    RuleScope.PLAYBOOK.value: frozenset({NodeType.PLAYBOOK}),
    RuleScope.ROLE.value: frozenset({NodeType.ROLE}),
    RuleScope.COLLECTION.value: frozenset({NodeType.COLLECTION}),
}


def filter_noqa_violations(
    violations: Sequence[ViolationDict],
    graph: ContentGraph | None,
) -> list[ViolationDict]:
    """Drop violations suppressed by ``# noqa:`` on their graph node.

    Used by the engine after validator fan-out so inline noqa comments
    work for findings that carry a ContentGraph ``path`` (node id) with
    non-empty ``yaml_lines`` — notably OPA task-scoped rules such as
    L068.  Native rules already skip noqa'd IDs at match time unless the
    rule is enforced; filtering again here is a no-op for those findings.
    Violations carrying resolved ``_enforced`` metadata (ADR-041) bypass
    inline suppression.

    Lookup is by violation ``path`` (ContentGraph ``node_id``).  A
    violation carrying its own ``original_yaml`` excerpt (for example a
    play-level role entry expanded from a nested rule result) is checked
    against that excerpt so suppression stays scoped to the entry instead
    of the shared node.  When *graph* is ``None``, or a violation has no
    matching node / empty ``yaml_lines`` / empty ``path``, the violation
    is kept (fail-open).

    Args:
        violations: Merged violation dicts from one or more validators.
        graph: ContentGraph with ``yaml_lines`` on nodes, or ``None``.

    Returns:
        Violations whose rule ID is not listed in a matching noqa, plus
        all enforced violations regardless of noqa.
    """
    if graph is None or not violations:
        return list(violations)

    kept: list[ViolationDict] = []
    dropped = 0
    noqa_by_path: dict[str, frozenset[str]] = {}
    for violation in violations:
        if violation.get("_enforced"):
            kept.append(violation)
            continue
        path = str(violation.get("path") or "").strip()
        rule_id = str(violation.get("rule_id") or "").strip().upper()
        if not path or not rule_id:
            kept.append(violation)
            continue
        node = graph.get_node(path)
        if node is None:
            kept.append(violation)
            continue
        entry_yaml = str(violation.get("original_yaml") or "")
        if entry_yaml:
            if rule_id in parse_noqa(entry_yaml):
                dropped += 1
                continue
            kept.append(violation)
            continue
        if not node.yaml_lines:
            kept.append(violation)
            continue
        suppressed = noqa_by_path.get(path)
        if suppressed is None:
            suppressed = parse_noqa(node.yaml_lines)
            noqa_by_path[path] = suppressed
        if rule_id in suppressed:
            dropped += 1
            continue
        kept.append(violation)

    if dropped:
        logger.debug("Filtered %d violation(s) via # noqa on ContentGraph nodes", dropped)
    return kept


def _reset_rule_scan_state(rules: list[GraphRule]) -> None:
    """Reset per-scan mutable state on rules before evaluation.

    Args:
        rules: Enabled rules for the upcoming scan pass.
    """
    for rule in rules:
        rule.reset_scan_state()


def _set_rule_source_files(rules: list[GraphRule], source_files: Mapping[str, bytes] | None) -> None:
    """Hand the scan's source files to every enabled rule.

    Args:
        rules: Enabled rules for the upcoming scan pass.
        source_files: Project-relative path to raw content, or None when the
            caller has no file transport (in-process scans on a project tree).
    """
    for rule in rules:
        rule.set_source_files(source_files)


def _evaluate_node(
    graph: ContentGraph,
    node: ContentNode,
    enabled_rules: list[GraphRule],
    report: GraphScanReport,
    enforced_rule_ids: frozenset[str] = frozenset(),
) -> None:
    """Run all rules against a single node and append results to ``report``.

    Rules suppressed via ``# noqa: <rule_id>`` in the node's YAML are
    skipped unless their rule ID is in ``enforced_rule_ids`` or the rule
    scopes noqa to individual entries (``noqa_applies_to_node``). Suppressed
    rules are not included in the node's recorded rule results.

    Args:
        graph: ContentGraph being scanned.
        node: Node to evaluate.
        enabled_rules: Pre-filtered list of enabled rules.
        report: Report to accumulate results into (mutated in place).
        enforced_rule_ids: Normalized uppercase rule IDs that bypass noqa.
    """
    report.nodes_scanned += 1
    node_result = GraphNodeResult(node_id=node.node_id, node=node)

    suppressed = parse_noqa(node.yaml_lines) if node.yaml_lines else frozenset()

    for rule in enabled_rules:
        rule_id = rule.rule_id.upper()
        if rule_id in suppressed and rule_id not in enforced_rule_ids and rule.noqa_applies_to_node(node):
            continue
        try:
            matched = rule.match(graph, node.node_id)
            if not matched:
                continue
            result = rule.process(graph, node.node_id)
            if result is not None:
                result.rule = rule.get_metadata()
                node_result.rule_results.append(result)
        except Exception as err:
            logger.warning(
                "Rule %s failed on %s: %s",
                rule.rule_id,
                node.node_id,
                err,
                exc_info=True,
            )
            node_result.rule_results.append(
                GraphRuleResult(
                    rule=rule.get_metadata(),
                    verdict=False,
                    node_id=node.node_id,
                    error=f"Rule execution failed: {type(err).__name__}: {err}",
                )
            )

    if node_result.rule_results:
        report.node_results.append(node_result)


def scan(
    graph: ContentGraph,
    rules: list[GraphRule],
    *,
    owned_only: bool = True,
    missing_requested_rule_ids: list[str] | None = None,
    enforced_rule_ids: Sequence[str] = (),
    source_files: Mapping[str, bytes] | None = None,
) -> GraphScanReport:
    """Evaluate all rules against every eligible node in a ContentGraph.

    Iterates nodes in stable order (sorted by ``node_id``).  For each node,
    each enabled rule's ``match`` is tested; on match, ``process`` runs.
    Results are accumulated into a ``GraphScanReport``.

    Args:
        graph: ContentGraph to scan.
        rules: Pre-loaded GraphRule instances.
        owned_only: If True (default), skip ``REFERENCED`` nodes.
        missing_requested_rule_ids: Rule IDs that were requested at load time
            but could not be instantiated (surfaced on the report).
        enforced_rule_ids: Rule IDs whose resolved config has
            ``enforced=true``; inline ``# noqa`` cannot suppress them.
        source_files: Optional project-relative source file contents for
            rules that inspect files outside the graph.

    Returns:
        GraphScanReport with per-node results and timing.
    """
    start = time.monotonic()
    enabled_rules = [r for r in rules if r.enabled]
    report = GraphScanReport(
        rules_evaluated=len(enabled_rules),
        missing_requested_rule_ids=list(missing_requested_rule_ids or ()),
    )
    _reset_rule_scan_state(enabled_rules)
    _set_rule_source_files(enabled_rules, source_files)
    normalized_enforced = frozenset(
        normalize_rule_id(str(rule_id).strip()).upper() for rule_id in enforced_rule_ids if str(rule_id).strip()
    )

    all_nodes = sorted(graph.nodes(), key=lambda n: n.node_id)

    for node in all_nodes:
        if node.node_type not in _SCANNABLE_TYPES:
            continue
        if owned_only and node.scope != NodeScope.OWNED:
            continue
        _evaluate_node(graph, node, enabled_rules, report, normalized_enforced)

    report.elapsed_ms = round((time.monotonic() - start) * 1000, 3)
    return report


def rescan_dirty(
    graph: ContentGraph,
    rules: list[GraphRule],
    dirty_node_ids: frozenset[str],
    *,
    owned_only: bool = True,
    enforced_rule_ids: Sequence[str] = (),
    source_files: Mapping[str, bytes] | None = None,
) -> GraphScanReport:
    """Re-evaluate rules against only the specified (dirty) nodes.

    Called in two contexts: (1) by the native validator servicer when
    ``dirty_node_ids`` are present in a ``ValidateRequest`` (gRPC path),
    and (2) by ``GraphRemediationEngine`` as a fallback when no external
    ``rescan_fn`` bridge is configured (in-process path).

    Args:
        graph: ContentGraph (may have been mutated since last scan).
        rules: Pre-loaded GraphRule instances.
        dirty_node_ids: Node IDs to re-evaluate.
        owned_only: If True (default), skip ``REFERENCED`` nodes
            (consistent with ``scan()``).
        enforced_rule_ids: Rule IDs whose resolved config has
            ``enforced=true``; inline ``# noqa`` cannot suppress them.
        source_files: Optional project-relative source file contents for
            rules that inspect files outside the graph.

    Returns:
        GraphScanReport scoped to the dirty nodes.
    """
    start = time.monotonic()
    enabled_rules = [r for r in rules if r.enabled]
    report = GraphScanReport(rules_evaluated=len(enabled_rules))
    _reset_rule_scan_state(enabled_rules)
    _set_rule_source_files(enabled_rules, source_files)
    normalized_enforced = frozenset(
        normalize_rule_id(str(rule_id).strip()).upper() for rule_id in enforced_rule_ids if str(rule_id).strip()
    )

    effective_dirty_ids = expand_dirty_node_ids(graph, enabled_rules, dirty_node_ids)
    for node_id in sorted(effective_dirty_ids):
        node = graph.get_node(node_id)
        if node is None:
            continue
        if node.node_type not in _SCANNABLE_TYPES:
            continue
        if owned_only and node.scope != NodeScope.OWNED:
            continue
        _evaluate_node(graph, node, enabled_rules, report, normalized_enforced)

    report.elapsed_ms = round((time.monotonic() - start) * 1000, 3)
    return report


def expand_dirty_node_ids(
    graph: ContentGraph,
    rules: Sequence[GraphRule],
    dirty_node_ids: frozenset[str],
) -> frozenset[str]:
    """Expand dirty nodes to include inherited descendants and aggregate ancestors.

    Task-local rescans are sufficient for task-scoped rules, but play-, role-,
    playbook-, block-, and collection-scoped rules may derive findings from
    descendant content. When one of those descendant nodes changes, the enclosing
    aggregate node must also be re-evaluated so remediation convergence and
    audit/reporting rules observe the updated graph state.

    Args:
        graph: ContentGraph containing the dirty nodes.
        rules: Enabled graph rules participating in the rescan.
        dirty_node_ids: Node IDs directly modified since the last pass.

    Returns:
        Dirty nodes, positional descendants, and structural ancestors required
        by enabled aggregate-scope rules.
    """
    if not dirty_node_ids:
        return frozenset()

    aggregate_node_types = {
        node_type
        for rule in rules
        for node_type in _AGGREGATE_SCOPE_NODE_TYPES.get(
            rule.scope.value if isinstance(rule.scope, RuleScope) else str(rule.scope),
            frozenset(),
        )
    }
    expanded = set(dirty_node_ids)
    # Defaults, entry selectors and include arguments can affect descendants
    # even when the edited scope no longer contains module_defaults.
    pending = list(dirty_node_ids)
    seen = set(pending)
    while pending:
        source = pending.pop()
        for target, attrs in graph.edges_from(source):
            if target not in seen and graph.is_positional_edge(source, target, attrs.get("edge_type")):
                seen.add(target)
                expanded.add(target)
                pending.append(target)
    for node_id in dirty_node_ids:
        node = graph.get_node(node_id)
        if node is None:
            continue
        if node.node_type in aggregate_node_types:
            expanded.add(node_id)
        for ancestor_id in graph.positional_ancestor_ids(node_id):
            ancestor = graph.get_node(ancestor_id)
            if ancestor is not None and ancestor.node_type in aggregate_node_types:
                expanded.add(ancestor_id)
    return frozenset(expanded)


# ---------------------------------------------------------------------------
# Result conversion (graph -> violation dicts for gRPC response)
# ---------------------------------------------------------------------------


def graph_report_to_violations(
    report: GraphScanReport,
    *,
    enforced_rule_ids: Sequence[str] = (),
) -> list[ViolationDict]:
    """Convert a GraphScanReport to the flat violation dict list the gRPC response uses.

    Only results with ``verdict=True`` (rule fired, violation detected) are
    included.  Results with ``verdict=False`` are clean passes or errors.

    When ``detail["violations"]`` is a list of dicts, each entry is expanded
    into a separate ViolationDict with its own file/line/message. This
    supports rules like L111 that scan sibling files and emit multiple
    per-file violations from a single graph node.  Entries carrying their
    own ``original_yaml`` excerpt are checked against the ``# noqa`` comments
    in that excerpt, so a suppression on one entry does not hide its
    siblings; enforced rules ignore those comments (ADR-041).

    Note:
        Increments ``report.audit_serialization_failures`` in place for each
        audit metadata value that fails to serialize.

    Args:
        report: Completed scan report from ``scan()``.
        enforced_rule_ids: Rule IDs that bypass inline ``# noqa`` (ADR-041).

    Returns:
        List of ``ViolationDict`` dicts ready for ``violation_dict_to_proto``.
    """
    enforced = {rule_id.upper() for rule_id in enforced_rule_ids}
    violations: list[ViolationDict] = []
    for node_result in report.node_results:
        node = node_result.node
        for rr in node_result.rule_results:
            if not rr.verdict:
                continue
            rule = rr.rule
            detail = rr.detail or {}
            rid = rule.rule_id if rule else ""

            # Check for nested violations list (e.g., L111 inventory scan)
            nested_violations = detail.get("violations")
            if isinstance(nested_violations, list) and nested_violations:
                expanded: list[ViolationDict] = []
                suppressed_entries = False
                for nested in nested_violations:
                    if not isinstance(nested, dict):
                        continue
                    nested_yaml = nested.get("original_yaml")
                    nested_text = nested_yaml if isinstance(nested_yaml, str) else ""
                    if nested_text and rid.upper() not in enforced and rid.upper() in parse_noqa(nested_text):
                        suppressed_entries = True
                        continue
                    nested_line = nested.get("line")
                    line_val: int | list[int] | None = None
                    if isinstance(nested_line, int):
                        line_val = nested_line
                    elif isinstance(nested_line, list):
                        line_val = [int(x) for x in nested_line if isinstance(x, int | float)]
                    nested_scope = nested.get("scope")
                    fallback_scope = str(detail.get("scope", "")) or (rule.scope if rule else "task")
                    expanded_violation: ViolationDict = {
                        "rule_id": rid,
                        "severity": severity_to_label(get_severity(rid)),
                        "message": str(nested.get("message", rule.description if rule else "")),
                        "file": str(nested.get("file", "")),
                        "line": line_val,
                        "path": rr.node_id,
                        "source": "native",
                        "scope": str(nested_scope) if nested_scope else fallback_scope,
                    }
                    if nested_text:
                        expanded_violation["original_yaml"] = nested_text
                    for nested_key in ("role", "role_index"):
                        nested_value = nested.get(nested_key)
                        if isinstance(nested_value, str | int):
                            expanded_violation[nested_key] = nested_value
                    expanded.append(expanded_violation)
                if expanded or suppressed_entries:
                    violations.extend(expanded)
                    continue

            # Standard single-violation path
            file_path = ""
            line: int | list[int] | None = None
            if rr.file:
                if len(rr.file) >= 1:
                    file_path = str(rr.file[0])
                if len(rr.file) >= 2:
                    line = int(rr.file[1])
            elif node:
                file_path = node.file_path
                line = node.line_start if node.line_start else None

            msg = str(detail.get("message", "")) or (rule.description if rule else "")
            scope = str(detail.get("scope", "")) or (rule.scope if rule else "task")
            v = {
                "rule_id": rid,
                "severity": severity_to_label(get_severity(rid)),
                "message": msg,
                "file": file_path,
                "line": line,
                "path": rr.node_id,
                "source": "native",
                "scope": scope,
            }

            for key in ("resolved_fqcn", "original_module", "fqcn", "with_key"):
                val = detail.get(key)
                if val is not None:
                    v[key] = str(val)

            for key in AUDIT_JSON_METADATA_KEYS:
                val = detail.get(key)
                if val is not None:
                    serialized = serialize_audit_metadata_value(val, rule_id=rid, key=key)
                    if serialized is not None:
                        v[key] = serialized
                    else:
                        report.audit_serialization_failures += 1

            affected = detail.get("affected_children")
            if isinstance(affected, int) and affected > 0:
                v["affected_children"] = affected

            violations.append(v)

    return violations
