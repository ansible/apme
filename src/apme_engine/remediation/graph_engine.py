"""Graph-aware remediation engine — unified Tier 1 + Tier 2 convergence.

The ``ContentGraph`` acts as a mutable working copy: transforms modify
``ContentNode.yaml_lines`` in memory, dirty nodes are rescanned with
only graph rules (no full pipeline rebuild), and files on disk are
never touched until final approval via ``splice_modifications()``.

Tier 1 (deterministic) and Tier 2 (AI) transforms participate in the
same convergence loop.  After AI applies, rescanning catches cross-tier
violations and Tier 1 cleanup runs automatically.

See :doc:`/sdlc/research/ai-as-graph-transform` for the design rationale.
"""

from __future__ import annotations

import asyncio
import difflib
import inspect
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple, Protocol, cast

from ruamel.yaml.error import YAMLError
from ruamel.yaml.events import (
    AliasEvent,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)

from apme_engine.argspec_coverage import decode_argspec_coverage
from apme_engine.engine.models import ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.graph.content_graph import (
    ContentGraph,
    CoupledNodeChange,
    TransformNodeEdit,
)
from apme_engine.graph.content_graph import (
    SpliceConflictError as SpliceConflictError,
)
from apme_engine.graph.content_model import ViolationKey, _violation_key
from apme_engine.graph.rule_base import GraphRule
from apme_engine.graph.scanner import (
    expand_dirty_node_ids,
    graph_report_to_violations,
    rescan_dirty,
    scan,
)
from apme_engine.infra_violation import merge_infrastructure_violations
from apme_engine.remediation.ai_provider import AIProviderError
from apme_engine.remediation.partition import is_ai_escalatable, partition_violations
from apme_engine.remediation.registry import TransformRegistry
from apme_engine.remediation.transforms.M001_fqcn import enrich_fqcn_targets
from apme_engine.rule_ids import normalize_rule_id

if TYPE_CHECKING:
    from apme_engine.remediation.ai_provider import AIProvider

logger = logging.getLogger("apme.remediation.graph")


class ProgressCallback(Protocol):
    """Progress sink accepting phase, message, fraction, level, and AI counters."""

    def __call__(
        self,
        phase: str,
        message: str,
        fraction: float,
        level: int,
        /,
        *,
        ai_completed: int = 0,
        ai_total: int = 0,
    ) -> None:
        """Report one remediation progress update.

        Args:
            phase: Progress phase label.
            message: Human-readable progress text.
            fraction: Completion fraction in ``[0, 1]``.
            level: Progress verbosity/severity level.
            ai_completed: Completed AI node calls in this phase.
            ai_total: Total AI node calls in this phase.
        """
        ...


FourArgProgressCallback = Callable[[str, str, float, int], None]
ProgressSink = ProgressCallback | FourArgProgressCallback


AiPhaseStartCallback = Callable[[list[ViolationDict]], Awaitable[None] | None]


@dataclass
class RescanResult:
    """Rescan findings plus assessment coverage unaffected by display filters.

    Attributes:
        violations: Findings after rule configuration and suppression.
        unassessed: Task IDs mapped to rules with incomplete assessment;
            ``*`` applies to every task when coverage is unavailable.
        infrastructure_violations: Run-level R901/R902 failures from optional
            validators that could not assess the rescan. Resolution is deferred
            only for findings sourced from a validator that failed here.
        assessed_sources: Validator names that completed assessment in this
            rescan. Retained failures for these sources are cleared only when
            the assessment covers the failed scope; sources omitted here keep
            their retained failures.
        assessed_scopes: Node IDs assessed successfully per validator source.
            ``None`` for a source (or for the mapping itself) means a
            full-project assessment.
    """

    violations: list[ViolationDict] = field(default_factory=list)
    unassessed: dict[str, frozenset[str]] = field(default_factory=lambda: decode_argspec_coverage(None))
    infrastructure_violations: list[ViolationDict] = field(default_factory=list)
    assessed_sources: frozenset[str] = frozenset()
    assessed_scopes: Mapping[str, frozenset[str] | None] | None = None


RescanFn = Callable[[ContentGraph, frozenset[str]], Awaitable[list[ViolationDict] | RescanResult]]


@dataclass
class FilePatch:
    """A single file patch with diff and applied rule IDs.

    Attributes:
        path: File path that was patched.
        original: Original file content before patching.
        patched: Content after applying transforms.
        diff: Unified diff string (original -> patched).
        rule_ids: List of rule IDs applied to this file.
    """

    path: str
    original: str
    patched: str
    diff: str
    rule_ids: list[str] = field(default_factory=list)


@dataclass
class GraphFixReport:
    """Summary of a graph-aware remediation run.

    ``applied_patches`` is **not** populated by ``remediate()`` itself.
    Callers produce patches by passing the post-convergence graph to
    :func:`splice_modifications`, then store the result here.

    All violation counts are sourced from the ``ContentGraph`` violation
    ledger — ``fixed`` and ``fixed_violations`` come from
    ``query_violations(status="fixed")``, ``remaining_violations`` from
    ``query_violations(status="open")`` plus ``ai_abstained``.  No
    snapshot diffs.

    Attributes:
        passes: Number of convergence passes executed.
        fixed: Count of violations resolved during convergence.
        applied_patches: File patches produced by ``splice_modifications``
            (populated by the caller, not by ``remediate``).
        remaining_violations: Violations not resolved (open + ai_abstained).
        fixed_violations: Violations resolved during convergence.
        ai_abstained_violations: Subset of remaining where AI attempted
            but could not produce a fix.
        oscillation_detected: True if the loop bailed due to oscillation.
        nodes_modified: Number of ContentNodes modified.
        step_diffs: Per-progression-step content diffs.
        ai_proposals: AI-proposed node fixes pending human approval.
        tier1_proposals: Deterministic node fixes pending approval when
            ``interactive=True`` (empty when auto-approved).
        ai_error: Safe warning when the optional AI provider failed.
    """

    passes: int = 0
    fixed: int = 0
    applied_patches: list[FilePatch] = field(default_factory=list)
    remaining_violations: list[ViolationDict] = field(default_factory=list)
    fixed_violations: list[ViolationDict] = field(default_factory=list)
    ai_abstained_violations: list[ViolationDict] = field(default_factory=list)
    oscillation_detected: bool = False
    nodes_modified: int = 0
    step_diffs: list[dict[str, object]] = field(default_factory=list)
    ai_proposals: list[AINodeProposal] = field(default_factory=list)
    tier1_proposals: list[Tier1NodeProposal] = field(default_factory=list)
    ai_error: str | None = None


@dataclass
class AINodeProposal:
    """AI-proposed fix for a single graph node, pending human approval.

    Attributes:
        node_id: Graph node that was modified by AI.
        file_path: Source file path (for display).
        before_yaml: Node's YAML before the AI transform.
        after_yaml: Node's YAML after the AI transform.
        rule_ids: Rule IDs addressed by this fix.
        explanation: Human-readable summary.
        confidence: AI confidence score.
        line_start: Starting line in the original source file (0 if unknown).
        line_end: Ending line in the original source file (0 if unknown).
        node_type: ContentGraph NodeType value (task, block, play, …).
    """

    node_id: str
    file_path: str
    before_yaml: str
    after_yaml: str
    rule_ids: list[str] = field(default_factory=list)
    explanation: str = ""
    confidence: float = 0.85
    line_start: int = 0
    line_end: int = 0
    node_type: str = ""


@dataclass
class Tier1NodeProposal:
    """Deterministic Tier 1 fix for a single graph node, pending approval.

    Used when ``FixOptions.interactive`` is true (ADR-062 Phase 3 / Option C).

    Attributes:
        node_id: Graph node with unapproved deterministic progression.
        file_path: Source file path (for display).
        before_yaml: Node YAML before deterministic transforms.
        after_yaml: Node YAML after deterministic transforms.
        rule_ids: Rule IDs addressed by this node's Tier 1 fixes.
        violation_summaries: ``[rule_id]: message`` lines for Gate 1 review UI.
        line_start: Starting line in the original source file (0 if unknown).
        line_end: Ending line in the original source file (0 if unknown).
        node_type: ContentGraph NodeType value (task, block, play, …).
        coupled_changes: Side-effect node edits written atomically with this
            owner proposal.
    """

    node_id: str
    file_path: str
    before_yaml: str
    after_yaml: str
    rule_ids: list[str] = field(default_factory=list)
    violation_summaries: list[str] = field(default_factory=list)
    line_start: int = 0
    line_end: int = 0
    node_type: str = ""
    coupled_changes: list[CoupledNodeChange] = field(default_factory=list)


def _progress_callback_accepts_ai(callback: ProgressSink | None) -> bool:
    """Return whether a progress callback accepts AI counter keyword args.

    Args:
        callback: Callback passed to ``GraphRemediationEngine``.

    Returns:
        True when the callable accepts ``ai_completed``/``ai_total`` keywords.
    """
    if callback is None:
        return False
    try:
        parameters = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        return False
    if any(param.kind is inspect.Parameter.VAR_KEYWORD for param in parameters.values()):
        return True
    return "ai_completed" in parameters and "ai_total" in parameters


def _filter_gate2_selection(
    violations: list[ViolationDict],
    selection: set[ViolationKey] | None,
) -> list[ViolationDict]:
    """Keep only findings that belong to the Gate 2 entry selection.

    Args:
        violations: Findings to filter.
        selection: Gate 2 entry selection, or None outside Gate 2.

    Returns:
        Filtered findings (unchanged when ``selection`` is None).
    """
    if selection is None:
        return violations
    return [v for v in violations if _violation_key(v) in selection]


class GraphRemediationEngine:
    """In-memory convergence loop on a ContentGraph.

    Operates entirely in memory — no files are written to disk during
    convergence.  Line numbers always reference the original file.
    After convergence, call :func:`splice_modifications` to produce
    file patches.

    The engine does NOT own scanning — it receives pre-loaded
    ``GraphRule`` instances and a ``TransformRegistry``.
    """

    def __init__(
        self,
        registry: TransformRegistry,
        graph: ContentGraph,
        rules: list[GraphRule],
        *,
        max_passes: int = 5,
        max_ai_attempts: int = 2,
        max_ai_concurrency: int = 4,
        progress_callback: ProgressSink | None = None,
        rescan_fn: RescanFn | None = None,
        ai_provider: AIProvider | None = None,
        ai_phase_start_cb: AiPhaseStartCallback | None = None,
    ) -> None:
        """Initialize the graph remediation engine.

        Args:
            registry: Transform registry mapping rule IDs to fix functions.
            graph: ContentGraph to remediate (mutated in place).
            rules: Pre-loaded GraphRule instances for re-scanning.
            max_passes: Maximum convergence passes (default 5).
            max_ai_attempts: Maximum AI resubmission rounds (default 2).
            max_ai_concurrency: Maximum concurrent AI proposal calls
                (default 4).  Bounds the number of simultaneous LLM
                round-trips per AI pass.
            progress_callback: Optional progress callback. Either a
                :class:`ProgressCallback` accepting ``ai_completed`` and
                ``ai_total`` keyword arguments or a four-argument callback
                ``(phase, message, fraction, level)`` for compatibility.
            rescan_fn: Optional callback that replaces the built-in
                ``rescan_dirty`` call during convergence.  Receives
                ``(graph, dirty_node_ids)`` and returns violations.
                When set, this enables the validator bridge — the
                caller can fan out to real gRPC validators instead of
                only in-memory graph rules.
            ai_provider: Optional AI provider for Tier 2 transforms.
            ai_phase_start_cb: Optional callback when Tier 2 begins (ADR-068).
        """
        self._registry = registry
        self._graph = graph
        self._rules = rules
        self._max_passes = max_passes
        self._max_ai_attempts = max_ai_attempts
        self._max_ai_concurrency = max(1, max_ai_concurrency)
        self._progress_cb = progress_callback
        self._progress_accepts_ai = _progress_callback_accepts_ai(progress_callback)
        self._rescan_fn = rescan_fn
        self._ai_provider = ai_provider
        self._ai_phase_start_cb = ai_phase_start_cb
        self._ai_error: str | None = None
        self._infrastructure_violations: dict[tuple[str, str, str], ViolationDict] = {}

    def _progress(
        self,
        phase: str,
        message: str,
        fraction: float = 0.0,
        level: int = 2,
        *,
        ai_completed: int = 0,
        ai_total: int = 0,
    ) -> None:
        if self._progress_cb is None:
            return
        try:
            if self._progress_accepts_ai:
                cast_progress = cast("ProgressCallback", self._progress_cb)
                cast_progress(
                    phase,
                    message,
                    fraction,
                    level,
                    ai_completed=ai_completed,
                    ai_total=ai_total,
                )
            else:
                self._progress_cb(phase, message, fraction, level)
        except Exception:
            logger.warning("Progress callback raised; ignoring", exc_info=True)

    async def remediate(
        self,
        initial_violations: list[ViolationDict] | None = None,
        *,
        interactive: bool = False,
        skip_ai: bool = False,
        skip_tier1: bool = False,
    ) -> GraphFixReport:
        """Run the unified Tier 1 + Tier 2 convergence loop.

        Tier 1 deterministic transforms run first.  When Tier 1
        exhausts and an ``ai_provider`` is set (and ``skip_ai`` is
        false), Tier 2 AI transforms fire on remaining AI-candidate
        violations.  Post-AI rescanning catches cross-tier interactions
        (e.g., an AI fix introducing a new L013), and Tier 1 cleanup
        runs automatically.  The AI resubmission loop is capped by
        ``max_ai_attempts``.

        After convergence, deterministic transforms are auto-approved
        unless ``interactive`` is true (ADR-062 Phase 3 / Option C).
        AI transforms remain pending (``approved=False``) for human
        review via the ``FixSession`` approval flow.

        Args:
            initial_violations: Pre-computed violations from a prior scan.
                When ``None``, an initial full graph scan is performed.
            interactive: When true, skip deterministic auto-approve and
                populate ``tier1_proposals`` for Gate 1 review.
            skip_ai: When true, do not run Tier 2 even if an AI provider
                is configured (Option C Gate 1 — AI runs after Tier 1
                approval on a separate ``remediate`` call).
            skip_tier1: When true, skip the initial Tier 1 phase (Gate 2
                after Gate 1 decisions). Post-AI Tier 1 cleanup still runs
                for newly introduced deterministic issues.

        Returns:
            GraphFixReport with patches, counts, and remaining violations.
        """
        graph = self._graph
        registry = self._registry

        if initial_violations is None:
            initial_report = scan(graph, self._rules)
            violations = graph_report_to_violations(initial_report)
        else:
            violations = list(initial_violations)

        _record_violations(graph, violations, pass_number=0, phase="scanned")

        # Gate 2 runs on a user-selected subset of open findings. A post-AI
        # rescan repopulates ``violations`` from the whole ledger, so remember
        # the entry selection and keep unselected findings out of the AI path.
        gate2_selection: set[ViolationKey] | None = None
        if skip_tier1:
            gate2_selection = {_violation_key(v) for v in violations}

        prev_count: float = float("inf")
        passes = 0
        ai_proposals: list[AINodeProposal] = []
        oscillation = False
        ai_attempts = 0
        ai_provider_failed = False
        ai_feedback_by_node: dict[str, str] = {}
        run_ai = self._ai_provider is not None and not skip_ai

        for pass_num in range(1, self._max_passes + 1):
            passes = pass_num
            tier1_stalled = False
            tier1, tier2, tier3 = partition_violations(violations, registry)
            tier2 = _filter_gate2_selection(tier2, gate2_selection)
            logger.debug(
                "Graph remediation pass %d: %d violations -> tier1=%d tier2=%d "
                "tier3=%d (ai_provider=%s skip_ai=%s skip_tier1=%s)",
                pass_num,
                len(violations),
                len(tier1),
                len(tier2),
                len(tier3),
                self._ai_provider is not None,
                skip_ai,
                skip_tier1,
            )

            # Phase A: Tier 1 deterministic transforms
            if tier1 and skip_tier1:
                # Gate 2: do not re-apply Gate 1 decisions. A Tier 1 finding
                # still open here was not fixable by its deterministic
                # transform in Gate 1 (applied ones are pending review and
                # declined ones are sticky in the ledger), so hand it to AI
                # instead of silently leaving it unresolved.
                tier1_stalled = True
                selection = gate2_selection or set()
                ai_escalatable = [
                    violation
                    for violation in tier1
                    if run_ai and _violation_key(violation) in selection and is_ai_escalatable(violation)
                ]
                tier2.extend(ai_escalatable)
                logger.debug(
                    "Graph remediation pass %d: skip_tier1 — %d Tier 1 open, promoted %d to tier2 (total tier2=%d)",
                    pass_num,
                    len(tier1),
                    len(ai_escalatable),
                    len(tier2),
                )
                # No Tier 2 work → nothing left to do; avoid spinning to max_passes
                # while run_ai is true but Phase B never fires (empty tier2).
                if not tier2:
                    break
            elif tier1:
                self._progress("graph-tier1", f"Pass {pass_num}/{self._max_passes}")
                applied_this_pass = await self._apply_tier1(
                    graph,
                    registry,
                    tier1,
                    pass_num,
                )
                logger.debug(
                    "Graph remediation pass %d: tier1 applied=%d/%d",
                    pass_num,
                    applied_this_pass,
                    len(tier1),
                )

                if applied_this_pass == 0:
                    tier1_stalled = True
                    ai_escalatable = [violation for violation in tier1 if is_ai_escalatable(violation)]
                    tier2.extend(ai_escalatable)
                    logger.debug(
                        "Graph remediation pass %d: tier1 stalled (0 applied); promoted %d to tier2 (total tier2=%d)",
                        pass_num,
                        len(ai_escalatable),
                        len(tier2),
                    )
                    if not ai_escalatable and not tier2:
                        break
                else:
                    # Interactive Gate 1: pending_review until ApprovalRequest.
                    resolve_status = "pending_review" if interactive else "fixed"
                    await self._rescan_and_record(
                        graph,
                        pass_num,
                        resolve_fixed_by="deterministic",
                        resolve_status=resolve_status,
                    )
                    violations = graph.collect_violations()
                    new_tier1, new_tier2, _ = partition_violations(violations, registry)
                    new_fixable = len(new_tier1)

                    if new_fixable >= prev_count:
                        logger.warning(
                            "Graph remediation: oscillation at pass %d (%d >= %d)",
                            pass_num,
                            new_fixable,
                            prev_count,
                        )
                        oscillation = True
                        break

                    prev_count = new_fixable
                    if new_fixable > 0:
                        continue

                    tier1, tier2 = new_tier1, _filter_gate2_selection(new_tier2, gate2_selection)

            # Phase B: Tier 2 AI transforms (also when tier1 stalled)
            if (
                (not tier1 or tier1_stalled)
                and tier2
                and run_ai
                and not ai_provider_failed
                and ai_attempts < self._max_ai_attempts
            ):
                if ai_attempts == 0 and self._ai_phase_start_cb is not None:
                    cb_result = self._ai_phase_start_cb(tier2)
                    if inspect.isawaitable(cb_result):
                        await cb_result
                ai_attempts += 1
                self._progress(
                    "graph-ai",
                    f"AI attempt {ai_attempts}/{self._max_ai_attempts}: {len(tier2)} candidates",
                )

                attempted_keys = {_violation_key(v) for v in tier2}
                new_ai_proposals = await self._apply_ai_transforms(
                    graph,
                    tier2,
                    pass_num,
                    ai_feedback_by_node,
                )
                ai_proposals.extend(new_ai_proposals)
                ai_provider_failed = self._ai_error is not None

                if graph.dirty_nodes:
                    await self._rescan_and_record(
                        graph,
                        pass_num,
                        resolve_fixed_by="ai",
                        resolve_status="proposed",
                    )
                    violations = graph.collect_violations()

                    # Phase C: Post-AI Tier 1 cleanup
                    violations, residual_tier2 = await self._post_ai_tier1_cleanup(
                        graph,
                        registry,
                        violations,
                        pass_num,
                        interactive,
                    )

                    # Feedback for the next attempt covers every finding this
                    # attempt touched that is still open. A promoted Tier 1
                    # finding is classified as Tier 1 again by the cleanup, so
                    # filtering on the residual Tier 2 list alone would drop it.
                    retryable = [v for v in violations if _violation_key(v) in attempted_keys]
                    if gate2_selection is None:
                        # Outside Gate 2 there is no selection boundary to
                        # protect: the next attempt may also receive Tier 2
                        # findings the AI edit introduced, so explain those too.
                        retryable.extend(v for v in residual_tier2 if _violation_key(v) not in attempted_keys)
                    if retryable:
                        ai_feedback_by_node = _build_ai_feedback(retryable)
                        continue

            if not tier1 and not tier1_stalled and not tier2:
                self._progress(
                    "graph-tier1",
                    f"Fully converged at pass {pass_num}",
                )
                logger.info("Graph remediation: fully converged at pass %d", pass_num)
                break

            ai_exhausted = (not run_ai) or ai_provider_failed or ai_attempts >= self._max_ai_attempts
            if (not tier1 or tier1_stalled) and ai_exhausted:
                logger.info(
                    "Graph remediation: Tier 1 exhausted, %d remaining AI candidates (ai_attempts=%d/%d skip_ai=%s)",
                    len(tier2),
                    ai_attempts,
                    self._max_ai_attempts,
                    skip_ai,
                )
                break

        if not interactive:
            graph.approve_pending(source_filter="deterministic")
            graph.prune_transform_groups()

        return self._build_fix_report(
            graph,
            passes=passes,
            interactive=interactive,
            oscillation=oscillation,
            ai_proposals=ai_proposals,
        )

    async def _post_ai_tier1_cleanup(
        self,
        graph: ContentGraph,
        registry: TransformRegistry,
        violations: list[ViolationDict],
        pass_num: int,
        interactive: bool,
    ) -> tuple[list[ViolationDict], list[ViolationDict]]:
        """Run Tier 1 cleanup on violations introduced by AI edits (Phase C).

        Args:
            graph: ContentGraph mutated by the AI phase.
            registry: Transform registry for Tier 1 fixes.
            violations: Violations present after the AI phase.
            pass_num: Current remediation pass number.
            interactive: Whether the run is gated on approvals.

        Returns:
            Remaining violations and residual Tier 2 candidates.
        """
        new_tier1, new_tier2, _ = partition_violations(violations, registry)
        if new_tier1:
            self._progress(
                "graph-tier1",
                f"Post-AI cleanup: {len(new_tier1)} Tier 1 violations",
            )
            await self._apply_tier1(
                graph,
                registry,
                new_tier1,
                pass_num,
            )
            await self._rescan_and_record(
                graph,
                pass_num,
                resolve_fixed_by="deterministic",
                resolve_status="pending_review" if interactive else "fixed",
            )
            violations = graph.collect_violations()
            _, new_tier2, _ = partition_violations(violations, registry)
        return violations, new_tier2

    def _build_fix_report(
        self,
        graph: ContentGraph,
        *,
        passes: int,
        interactive: bool,
        oscillation: bool,
        ai_proposals: list[AINodeProposal],
    ) -> GraphFixReport:
        """Assemble the final GraphFixReport from the converged graph.

        Args:
            graph: Converged content graph.
            passes: Remediation passes consumed.
            interactive: Whether the run was gated on approvals.
            oscillation: Whether oscillation was detected.
            ai_proposals: AI proposals pending interactive approval.

        Returns:
            The assembled fix report.
        """
        remaining = graph.query_violations(status="open")
        # Infrastructure failures are run-level findings kept outside the node ledger.
        # Interactive Gate 1: count includes pending_review (awaiting ApprovalRequest;
        # not yet spliced/applied). Non-interactive path uses status "fixed" only.
        fixed_violations = graph.query_violations(status="fixed")
        if interactive:
            fixed_violations = fixed_violations + graph.query_violations(status="pending_review")
        ai_abstained = graph.query_violations(status="ai_abstained")
        step_diffs = graph.collect_step_diffs()
        tier1_proposals = collect_tier1_proposals(graph) if interactive else []

        remaining.extend(self._infrastructure_violations.values())
        return GraphFixReport(
            passes=passes,
            fixed=len(fixed_violations),
            remaining_violations=remaining + ai_abstained,
            fixed_violations=fixed_violations,
            ai_abstained_violations=ai_abstained,
            oscillation_detected=oscillation,
            nodes_modified=_count_modified_nodes(graph),
            step_diffs=step_diffs,
            ai_proposals=ai_proposals,
            tier1_proposals=tier1_proposals,
            ai_error=self._ai_error,
        )

    async def _apply_tier1(
        self,
        graph: ContentGraph,
        registry: TransformRegistry,
        tier1: list[ViolationDict],
        pass_num: int,
    ) -> int:
        """Apply Tier 1 deterministic transforms for one pass.

        Args:
            graph: ContentGraph to transform.
            registry: Transform registry.
            tier1: Tier 1 fixable violations.
            pass_num: Current convergence pass number.

        Returns:
            Number of transforms applied this pass.
        """
        self._progress(
            "graph-tier1",
            f"Pass {pass_num}: {len(tier1)} fixable violations",
        )

        applied_this_pass = 0
        skipped_no_transform = 0
        skipped_no_apply = 0
        for v in tier1:
            rule_id = normalize_rule_id(str(v.get("rule_id", "")))
            node_id = str(v.get("path", ""))

            transform_fn = registry.get_node_transform(rule_id)
            if transform_fn is None:
                skipped_no_transform += 1
                continue

            applied = await graph.apply_transform(
                node_id,
                transform_fn,
                v,
                accepts_context=registry.is_context_transform(rule_id),
            )
            if applied:
                applied_this_pass += 1
            else:
                skipped_no_apply += 1
                logger.debug("Tier1 transform %s on %r: not applied", rule_id, node_id)
        logger.debug(
            "Tier1 pass %d summary: applied=%d skipped_no_transform=%d skipped_no_apply=%d",
            pass_num,
            applied_this_pass,
            skipped_no_transform,
            skipped_no_apply,
        )

        for nid in graph.dirty_nodes:
            node = graph.get_node(nid)
            if node is not None:
                node.record_state(pass_num, "transformed", source="deterministic")

        self._progress(
            "graph-tier1",
            f"Pass {pass_num}: {applied_this_pass} transforms applied",
        )

        return applied_this_pass

    async def _apply_ai_transforms(
        self,
        graph: ContentGraph,
        tier2: list[ViolationDict],
        pass_num: int,
        feedback_by_node: dict[str, str],
    ) -> list[AINodeProposal]:
        """Apply AI transforms for Tier 2 violations.

        Proposals are fetched concurrently (bounded by
        ``max_ai_concurrency``), then applied serially because
        ``ContentGraph`` is not thread-safe.

        Args:
            graph: ContentGraph to transform.
            tier2: AI-candidate violations.
            pass_num: Current convergence pass number.
            feedback_by_node: Per-node feedback from prior AI attempts.

        Returns:
            List of AI proposals applied.

        Provider failures abort the current AI batch while retaining deterministic
        work and any earlier accepted proposals.
        """
        from apme_engine.remediation.ai_context import build_ai_node_context
        from apme_engine.remediation.ai_provider import AINodeFix

        by_node: dict[str, list[ViolationDict]] = defaultdict(list)
        for v in tier2:
            node_id = str(v.get("path", ""))
            if node_id:
                by_node[node_id].append(v)

        logger.debug(
            "AI transforms: %d tier2 violations grouped into %d nodes",
            len(tier2),
            len(by_node),
        )

        assert self._ai_provider is not None  # noqa: S101
        sem = asyncio.Semaphore(self._max_ai_concurrency)

        async def _propose_one(
            node_id: str,
            node_violations: list[ViolationDict],
        ) -> tuple[str, AINodeFix, str] | None:
            """Fetch a single AI proposal under the concurrency semaphore.

            Args:
                node_id: Graph node identifier.
                node_violations: Violations for this node.

            Returns:
                ``(node_id, fix, before_yaml)`` on success, ``None`` if
                the node was skipped or the AI returned no change.
            """
            async with sem:
                node = graph.get_node(node_id)
                if node is None:
                    logger.warning("AI: node %r not found in graph — skipping", node_id)
                    return None
                before_yaml = node.yaml_lines

                feedback = feedback_by_node.get(node_id, "")
                context = build_ai_node_context(
                    graph,
                    node_id,
                    node_violations,
                    feedback=feedback,
                )
                if context is None:
                    logger.warning("AI: context is None for node %s — skipping", node_id)
                    return None

                logger.debug(
                    "AI: calling propose_node_fix for %s (%d violations)",
                    node_id,
                    len(node_violations),
                )
                fix = await self._ai_provider.propose_node_fix(context)  # type: ignore[union-attr]
                logger.debug(
                    "AI: propose_node_fix returned for %s: fix=%s",
                    node_id,
                    fix is not None,
                )

                if fix is None or not fix.fixed_snippet:
                    logger.debug("AI returned no usable fix for node %s", node_id)
                    return None

                if fix.fixed_snippet.strip() == before_yaml.strip():
                    logger.debug(
                        "AI returned identical content for node %s (no change)",
                        node_id,
                    )
                    return None

                return (node_id, fix, before_yaml)

        # Fan out proposals concurrently; emit per-node progress (ADR-068).
        total_nodes = len(by_node)
        progress_lock = asyncio.Lock()
        completed_count = 0

        async def _propose_one_tracked(
            node_id: str,
            node_violations: list[ViolationDict],
        ) -> tuple[str, AINodeFix, str] | BaseException | None:
            nonlocal completed_count
            try:
                return await _propose_one(node_id, node_violations)
            except asyncio.CancelledError:
                raise
            except AIProviderError:
                raise
            except Exception as exc:  # noqa: BLE001 — reported per-node, not raised
                return exc
            finally:
                async with progress_lock:
                    completed_count += 1
                    self._progress(
                        "graph-ai",
                        f"AI {completed_count}/{total_nodes}: {node_id}",
                        completed_count / total_nodes if total_nodes else 0.0,
                        ai_completed=completed_count,
                        ai_total=total_nodes,
                    )

        tasks = [asyncio.create_task(_propose_one_tracked(nid, nvs)) for nid, nvs in by_node.items()]
        try:
            results = await asyncio.gather(*tasks)
        except AIProviderError as exc:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._ai_error = "AI provider unavailable; this AI batch was not applied."
            logger.warning("AI proposal batch aborted: %s", type(exc).__name__)
            self._progress("graph-ai", self._ai_error, level=3)
            return []

        # Apply accepted fixes serially (graph mutations are not thread-safe)
        proposals: list[AINodeProposal] = []
        proposed_node_ids: set[str] = set()
        failed_node_ids: set[str] = set()
        node_id_list = list(by_node.keys())
        for idx, r in enumerate(results):
            if isinstance(r, BaseException):
                failed_node_ids.add(node_id_list[idx])
                # Infrastructure errors were surfaced above; this path covers
                # unexpected exceptions from other provider implementations.
                logger.warning(
                    "AI proposal failed for %s: %s",
                    node_id_list[idx],
                    r,
                )
                logger.debug(
                    "AI proposal failed for %s (detail)",
                    node_id_list[idx],
                    exc_info=(type(r), r, r.__traceback__),
                )
                continue
            if r is None:
                continue
            node_id, fix, before_yaml = r

            node = graph.get_node(node_id)
            if node is None:
                continue

            applied = graph.apply_yaml(node_id, fix.fixed_snippet)
            if not applied:
                logger.debug("AI apply_yaml was a no-op for node %s", node_id)
                continue
            graph.register_transform_edits(
                node_id,
                {node_id: TransformNodeEdit(before_yaml, node.yaml_lines)},
                source="ai",
                depends_on_ai=False,
            )
            proposed_node_ids.add(node_id)
            node.record_state(pass_num, "transformed", source="ai")

            proposals.append(
                AINodeProposal(
                    node_id=node_id,
                    file_path=node.file_path,
                    before_yaml=before_yaml,
                    after_yaml=node.yaml_lines,
                    rule_ids=fix.rule_ids,
                    explanation=fix.explanation,
                    confidence=fix.confidence,
                    line_start=node.line_start,
                    line_end=node.line_end,
                    node_type=node.node_type.value,
                ),
            )

            if fix.skipped:
                skipped_reasons = {normalize_rule_id(s.rule_id): (s.reason, s.suggestion) for s in fix.skipped}
                graph.abstain_violations(
                    node_id,
                    frozenset(skipped_reasons.keys()),
                    reasons=skipped_reasons,
                )

            logger.info(
                "AI transform applied to %s (rules: %s, confidence: %.2f)",
                node_id,
                fix.rule_ids,
                fix.confidence,
            )

        abstained_total = 0
        for nid, nvs in by_node.items():
            if nid in proposed_node_ids or nid in failed_node_ids:
                continue
            rule_ids = frozenset(normalize_rule_id(str(v.get("rule_id", ""))) for v in nvs)
            abstained_total += graph.abstain_violations(nid, rule_ids)

        if abstained_total > 0:
            logger.info("AI abstained: %d violations marked ai_abstained", abstained_total)

        self._progress(
            "graph-ai",
            f"{len(proposals)} AI transforms applied",
        )
        return proposals

    async def _rescan_and_record(
        self,
        graph: ContentGraph,
        pass_num: int,
        resolve_fixed_by: str | None = None,
        resolve_status: str = "fixed",
    ) -> list[ViolationDict]:
        """Rescan dirty nodes, register violations, and optionally resolve.

        Args:
            graph: ContentGraph with dirty nodes to rescan.
            pass_num: Current convergence pass number.
            resolve_fixed_by: When set, transitions violations that
                disappeared on dirty nodes.  Leave ``None`` to skip
                resolution (register only).
            resolve_status: Target status for resolved violations
                (``"fixed"`` for deterministic, ``"proposed"`` for AI).

        Returns:
            Fresh violations from the rescan.
        """
        dirty = graph.dirty_nodes
        effective_dirty = expand_dirty_node_ids(graph, self._rules, dirty)
        # NOTE: both rescan paths receive the *expanded* set.  Recording and
        # resolution below already operate on effective_dirty, and the
        # built-in rescan expands internally as well — scanning only the raw
        # dirty set would resolve ancestors that were never re-evaluated.
        unassessed = decode_argspec_coverage(None)
        infrastructure_violations: list[ViolationDict] = []
        assessed_sources: frozenset[str] = frozenset()
        assessed_scopes: Mapping[str, frozenset[str] | None] | None = None
        if self._rescan_fn is not None:
            result = await self._rescan_fn(graph, effective_dirty)
            if isinstance(result, RescanResult):
                new_violations = result.violations
                unassessed = result.unassessed
                infrastructure_violations = result.infrastructure_violations
                assessed_sources = result.assessed_sources
                assessed_scopes = result.assessed_scopes
            else:
                new_violations = result
        else:
            rescan_report = rescan_dirty(graph, self._rules, effective_dirty)
            new_violations = graph_report_to_violations(rescan_report)

        merged_infrastructure = merge_infrastructure_violations(
            list(self._infrastructure_violations.values()),
            infrastructure_violations,
            assessed_sources=assessed_sources,
            assessed_scopes=assessed_scopes,
        )
        self._infrastructure_violations = {
            (
                str(violation.get("rule_id", "")),
                str(violation.get("source", "")),
                str(violation.get("message", "")),
            ): violation
            for violation in merged_infrastructure
        }

        _record_violations(
            graph,
            new_violations,
            pass_number=pass_num,
            phase="scanned",
            dirty_node_ids=effective_dirty,
        )

        deferred_sources = frozenset(str(violation.get("source") or "*") for violation in infrastructure_violations)
        if resolve_fixed_by is not None:
            _resolve_dirty_violations(
                graph,
                new_violations,
                effective_dirty,
                fixed_by=resolve_fixed_by,
                pass_number=pass_num,
                status=resolve_status,
                unassessed=unassessed,
                deferred_sources=deferred_sources,
            )

        graph.clear_dirty()
        return new_violations


_LineRoles = frozenset[tuple[str, ...]]


class _LineEdit(NamedTuple):
    """Inclusive source-line replacement with roles for each output line.

    Attributes:
        start: First original line, one-based.
        end: Last original line, inclusive.
        text: Replacement source text.
        rules: Contributing rule identifiers.
        roles: Expected structural roles per output line.
    """

    start: int
    end: int
    text: str
    rules: list[str]
    roles: tuple[_LineRoles, ...]


class _SourceEdit(NamedTuple):
    """Owned source edit with its proposed snapshot offset.

    Attributes:
        start: First original line, one-based.
        end: Last original line, inclusive.
        text: Replacement source text.
        rules: Contributing rule identifiers.
        owner_span: Inclusive original span of the proposing node.
        owner_id: Identity of the proposing node.
        after_start: Zero-based line offset in the proposed snapshot.
        roles: Expected structural roles per output line.
    """

    start: int
    end: int
    text: str
    rules: list[str]
    owner_span: tuple[int, int]
    owner_id: str
    after_start: int
    roles: tuple[_LineRoles, ...] = ()


class _Insertion(NamedTuple):
    """Boundary addition retaining its owner and structural expectations.

    Attributes:
        text: Added source text.
        rules: Contributing rule identifiers.
        owner: Inclusive original span of the proposing node.
        roles: Expected structural roles per output line.
    """

    text: str
    rules: list[str]
    owner: tuple[int, int]
    roles: tuple[_LineRoles, ...]


def _yaml_line_roles(text: str) -> tuple[_LineRoles, ...]:
    """Describe each source line's YAML structural roles without rewriting it.

    Args:
        text: Complete YAML source or a self-contained node snapshot.

    Returns:
        Container-kind paths ending in key, value, or sequence-item roles.
        Comments and blank lines retain distinct roles.
    """
    lines = text.splitlines()
    roles: list[set[tuple[str, ...]]] = [set() for _ in lines]
    # Parser events preserve each alias occurrence without resolving it. This
    # allows snapshots to reference anchors owned by other approved nodes while
    # keeping their local structural intent independent of those nodes.
    stack: list[tuple[str, bool]] = []
    yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
    for event in yaml.parse(text):
        if isinstance(event, (MappingEndEvent, SequenceEndEvent)):
            stack.pop()
            continue
        if not isinstance(event, (ScalarEvent, AliasEvent, MappingStartEvent, SequenceStartEvent)):
            continue
        parents = tuple(kind for kind, _ in stack)
        role = "value"
        if stack:
            kind, key = stack[-1]
            if kind == "mapping":
                role = "key" if key else "value"
                stack[-1] = (kind, not key)
            elif event.start_mark is not None and event.start_mark.line < len(roles):
                roles[event.start_mark.line].add((*parents, "item"))
        if isinstance(event, (MappingStartEvent, SequenceStartEvent)):
            stack.append(("mapping" if isinstance(event, MappingStartEvent) else "sequence", True))
        elif event.start_mark is not None:
            start = event.start_mark.line
            end = event.end_mark
            if end is not None and event.start_mark.index == end.index:
                # Implicit nulls have no source bytes; their marks may point at
                # the following key, whose line must not inherit a value role.
                continue
            stop = max(start + 1, end.line + bool(end.column)) if end is not None else start + 1
            for index in range(start, min(stop, len(roles))):
                roles[index].add((*parents, role))
    return tuple(
        frozenset(found or {("blank" if not line.strip() else "comment" if line.lstrip().startswith("#") else "text",)})
        for line, found in zip(lines, roles, strict=True)
    )


def _bind_edit_roles(edits: list[_SourceEdit], versions: dict[str, str], file_path: str) -> list[_SourceEdit]:
    """Bind each contributing owner's local structural intent for combined patches.

    Scalars can absorb content across unchanged lines and sibling boundaries.
    Parse every contributing snapshot once when multiple owners modify a file.
    Parser events retain alias occurrences without resolving anchors, so
    external anchors cannot change local expectations.

    Args:
        edits: Source edits before reconciliation.
        versions: Proposed YAML snapshots indexed by owner.
        file_path: Source path for diagnostics.

    Returns:
        Edits carrying structural roles for every potentially affected owner.

    Raises:
        SpliceConflictError: When a proposed source variant cannot be parsed.
    """
    by_owner: dict[str, list[_SourceEdit]] = defaultdict(list)
    for edit in edits:
        by_owner[edit.owner_id].append(edit)
    if len(by_owner) < 2:
        return edits
    bound: dict[int, _SourceEdit] = {}
    for owner, rows in by_owner.items():
        try:
            roles = _yaml_line_roles(versions[owner])
            for edit in rows:
                count = len(edit.text.splitlines())
                bound[id(edit)] = edit._replace(roles=roles[edit.after_start : edit.after_start + count])
        except YAMLError as exc:
            raise SpliceConflictError(f"Conflicting remediation edits in {file_path}; invalid proposed YAML") from exc
    return [bound.get(id(edit), edit) for edit in edits]


def _merge_source_edits(edits: list[_SourceEdit], file_path: str) -> list[_LineEdit]:
    """Reconcile whole-line changes while retaining ownership and YAML intent.

    Args:
        edits: One-based inclusive edits with source owners and structural roles.
        file_path: Source path for diagnostics.

    Returns:
        Non-overlapping edits ready for bottom-up assembly.

    Raises:
        SpliceConflictError: When line replacements or same-owner insertions conflict.
    """
    insertions: dict[int, list[_Insertion]] = defaultdict(list)
    for edit in edits:
        if edit.start > edit.end:
            roles = edit.roles or tuple(frozenset() for _ in edit.text.splitlines())
            insertions[edit.start].append(_Insertion(edit.text, edit.rules, edit.owner_span, roles))
    unique: dict[tuple[int, int, str], _LineEdit] = {}
    additions: dict[int, list[_Insertion]] = defaultdict(list)

    def union(left: tuple[_LineRoles, ...], right: tuple[_LineRoles, ...]) -> tuple[_LineRoles, ...]:
        return tuple(a | b for a, b in zip(left, right, strict=True))

    def add(
        start: int, end: int, text: str, rules: list[str], owner: tuple[int, int], roles: tuple[_LineRoles, ...]
    ) -> None:
        if start > end:
            additions[start].append(_Insertion(text, list(rules), owner, roles))
        else:
            key = (start, end, text)
            if key in unique:
                previous = unique[key]
                unique[key] = previous._replace(rules=previous.rules + rules, roles=union(previous.roles, roles))
            else:
                unique[key] = _LineEdit(start, end, text, list(rules), roles)

    for edit in edits:
        start, end, replacement, rules, owner_span = edit[:5]
        replacement_roles = edit.roles or tuple(frozenset() for _ in replacement.splitlines())
        extra_rules: list[str] = []
        for boundary, prefix in ((start, True), (end + 1, False)) if start <= end else []:
            for addition in insertions.get(boundary, []):
                span = addition.owner
                related = (
                    owner_span[0] <= span[0] <= span[1] <= owner_span[1]
                    or span[0] <= owner_span[0] <= owner_span[1] <= span[1]
                )
                if not related:
                    continue
                count = len(addition.text.splitlines())
                extra = len(replacement.splitlines()) - (end - start + 1)
                matches = replacement.startswith(addition.text) if prefix else replacement.endswith(addition.text)
                if addition.text and matches and extra >= count:
                    shared = replacement_roles[:count] if prefix else replacement_roles[-count:]
                    add(boundary, boundary - 1, addition.text, addition.rules, span, union(shared, addition.roles))
                    replacement = replacement[len(addition.text) :] if prefix else replacement[: -len(addition.text)]
                    replacement_roles = replacement_roles[count:] if prefix else replacement_roles[:-count]
                    extra_rules.extend(addition.rules)
                    break
        after = replacement.splitlines(keepends=True)
        all_rules = [*rules, *extra_rules]
        if start <= end and len(after) == end - start + 1:
            for index, line in enumerate(after):
                add(start + index, start + index, line, all_rules, owner_span, (replacement_roles[index],))
        else:
            add(start, end, replacement, all_rules, owner_span, replacement_roles)

    for position, rows in additions.items():
        rows.sort(
            key=lambda row: (
                0 if row.owner[1] < position else 1,
                -row.owner[0] if row.owner[1] < position else row.owner[0],
                row.owner[1],
                row.text,
            )
        )
        accepted: list[_Insertion] = []
        for row in rows:
            for index, previous in enumerate(accepted):
                owner, other = row.owner, previous.owner
                related = owner[0] <= other[0] <= other[1] <= owner[1] or other[0] <= owner[0] <= owner[1] <= other[1]
                if related and row.text == previous.text:
                    accepted[index] = previous._replace(
                        rules=previous.rules + row.rules, roles=union(previous.roles, row.roles)
                    )
                    break
                if owner == other:
                    raise SpliceConflictError(
                        f"Conflicting remediation edits in {file_path} at line {position}; "
                        "competing insertions have the same source owner"
                    )
            else:
                accepted.append(row)
        text = "".join(row.text for row in accepted)
        unique[(position, position - 1, text)] = _LineEdit(
            position,
            position - 1,
            text,
            [rule for row in accepted for rule in row.rules],
            tuple(role for row in accepted for role in row.roles),
        )

    ordered = sorted(unique.values(), key=lambda row: (row.start, row.end, row.text))
    previous_end = 0
    for line_edit in ordered:
        if line_edit.start - 1 < previous_end:
            raise SpliceConflictError(
                f"Conflicting remediation edits in {file_path} at line {line_edit.start}; "
                "cannot safely assemble patches"
            )
        previous_end = line_edit.end
    return ordered


def splice_modifications(
    graph: ContentGraph,
    originals: dict[str, str],
    *,
    include_pending: bool = False,
) -> list[FilePatch]:
    """Splice modified ``yaml_lines`` back into original files.

    Compares each modified fragment with its original progression state and
    groups the changed line spans by ``file_path``. Applies spans bottom-up
    so that edits do not shift source offsets. Unchanged child bodies are
    preserved when a parent play header or block is also modified. Overlapping
    edits are refined into atomic source-line changes: matching changes apply
    once and independent changes compose; ambiguous replacements raise SpliceConflictError.

    Args:
        graph: ContentGraph after convergence (nodes may have updated
            ``yaml_lines``).
        originals: Map of ``file_path`` to original file content
            (before any transforms).
        include_pending: When ``True``, use the latest progression
            entry (approved or not) instead of the last approved one.
            Set to ``True`` during convergence re-scans so external
            validators see the current in-memory state.

    Returns:
        List of ``FilePatch`` objects for files that changed.

    Raises:
        SpliceConflictError: When edits conflict, align ambiguously, or combine into invalid YAML.
    """
    modified_by_file: dict[str, list[_SourceEdit]] = defaultdict(list)
    contributors: dict[str, set[str]] = defaultdict(set)
    versions: dict[str, str] = {}

    for node in graph.nodes():
        if not node.progression or len(node.progression) < 2:
            continue
        if not node.file_path or not node.yaml_lines:
            continue
        if node.line_start <= 0 or node.line_end <= 0:
            continue
        if node.line_end < node.line_start:
            continue

        original_hash = node.progression[0].content_hash
        if include_pending:
            effective = node.progression[-1]
        else:
            effective = next(
                (s for s in reversed(node.progression) if s.approved),
                node.progression[0],
            )
        if original_hash == effective.content_hash:
            continue

        node_rule_ids = [rec.key[1] for rec in node.violation_ledger.values()]
        contributors[node.file_path].add(node.node_id)
        versions[node.node_id] = effective.yaml_lines

        # Snippets may omit the final newline even though files and dumped
        # fragments have one. That difference is not an edit to a child line.
        before = node.progression[0].yaml_lines.splitlines()
        after = effective.yaml_lines.splitlines()
        for tag, start, end, new_start, new_end in difflib.SequenceMatcher(
            None, before, after, autojunk=False
        ).get_opcodes():
            if tag == "equal":
                continue
            replacement_lines = after[new_start:new_end]
            modified_by_file[node.file_path].append(
                _SourceEdit(
                    node.line_start + start,
                    node.line_start + end - 1,
                    "\n".join(replacement_lines) + "\n" if replacement_lines else "",
                    node_rule_ids,
                    (node.line_start, node.line_end),
                    node.node_id,
                    new_start,
                ),
            )

    patches: list[FilePatch] = []
    for file_path, edits in modified_by_file.items():
        original = originals.get(file_path)
        if original is None:
            continue

        lines = original.splitlines(keepends=True)
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"

        edits = _bind_edit_roles(edits, versions, file_path)
        line_edits = _merge_source_edits(edits, file_path)

        # At a shared boundary, replace existing lines before inserting new
        # ones, so both operations still refer to the original source offsets.
        line_edits.reverse()
        rule_ids: list[str] = []
        expected_roles: list[_LineRoles] = [frozenset() for _ in lines]

        for line_start, line_end, yaml_text, edit_rules, edit_roles in line_edits:
            new_lines = yaml_text.splitlines(keepends=True)
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            # line_start/line_end are 1-based inclusive; Python slice
            # [start-1:end] is equivalent because slice end is exclusive.
            lines[line_start - 1 : line_end] = new_lines
            expected_roles[line_start - 1 : line_end] = edit_roles
            rule_ids.extend(edit_rules)

        patched = "".join(lines)
        if len(contributors[file_path]) > 1:
            # Disjoint proposals can also introduce duplicate keys or invalid
            # structure. Match formatting's YAML 1.1 scalar resolution.
            try:
                yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
                yaml.allow_duplicate_keys = False
                list(yaml.load_all(patched))
                if any(expected_roles):
                    actual_roles = _yaml_line_roles(patched)
                    for expected, actual in zip(expected_roles, actual_roles, strict=True):
                        if any(
                            not any(len(path) >= len(role) and path[-len(role) :] == role for path in actual)
                            for role in expected
                        ):
                            raise SpliceConflictError(
                                f"Conflicting remediation edits in {file_path}; "
                                "an edit changed its YAML container or structural role"
                            )
            except YAMLError as exc:
                raise SpliceConflictError(
                    f"Conflicting remediation edits in {file_path}; assembled YAML is invalid"
                ) from exc

        if patched != original:
            diff = "".join(
                difflib.unified_diff(
                    original.splitlines(keepends=True),
                    patched.splitlines(keepends=True),
                    fromfile=f"a/{file_path}",
                    tofile=f"b/{file_path}",
                )
            )
            patches.append(
                FilePatch(
                    path=file_path,
                    original=original,
                    patched=patched,
                    diff=diff,
                    rule_ids=rule_ids,
                )
            )

    return patches


def _record_violations(
    graph: ContentGraph,
    violations: list[ViolationDict],
    *,
    pass_number: int,
    phase: str,
    dirty_node_ids: frozenset[str] | None = None,
) -> None:
    """Record NodeState snapshots and register violations in the ledger.

    Records a ``NodeState`` (content-only) for each node that has
    violations, then registers all violations into the graph's
    violation ledger.

    When ``dirty_node_ids`` is provided, also records a clean snapshot
    for dirty nodes that have no violations in this batch.

    Args:
        graph: ContentGraph with nodes to update.
        violations: Violation dicts (``path`` should be a graph node ID).
        pass_number: Convergence pass number.
        phase: Pipeline phase (``"scanned"``, ``"transformed"``).
        dirty_node_ids: When set, dirty nodes absent from violations
            get a snapshot entry recorded.
    """
    enrich_fqcn_targets(violations)
    by_node: dict[str, list[ViolationDict]] = defaultdict(list)
    for v in violations:
        node_id = str(v.get("path", ""))
        if node_id:
            by_node[node_id].append(v)

    for node_id in by_node:
        node = graph.get_node(node_id)
        if node is not None:
            node.record_state(pass_number, phase)

    if dirty_node_ids is not None:
        for nid in dirty_node_ids - set(by_node):
            node = graph.get_node(nid)
            if node is not None:
                node.record_state(pass_number, phase)

    graph.register_violations(violations, pass_number)


def _resolve_dirty_violations(
    graph: ContentGraph,
    rescan_violations: list[ViolationDict],
    dirty_ids: frozenset[str],
    *,
    fixed_by: str,
    pass_number: int,
    status: str = "fixed",
    unassessed: dict[str, frozenset[str]] | None = None,
    deferred_sources: frozenset[str] = frozenset(),
) -> None:
    """Resolve violations on dirty nodes based on rescan results.

    For each dirty node, forwards remaining rule IDs and diagnostic payloads
    so absent argspec diagnostics can resolve independently of their peers.

    Args:
        graph: ContentGraph whose ledger to update.
        rescan_violations: Violations returned by the rescan.
        dirty_ids: Node IDs that were rescanned.
        fixed_by: Attribution (``"deterministic"`` or ``"ai"``).
        pass_number: Current convergence pass number.
        status: Target status (``"fixed"`` or ``"proposed"``).
        unassessed: Explicit node/rule coverage exclusions; ``*`` applies to all.
        deferred_sources: Validator sources whose findings remain open; ``*``
            defers every source.
    """
    remaining_by_node: dict[str, list[ViolationDict]] = defaultdict(list)
    for v in rescan_violations:
        node_id = str(v.get("path", ""))
        if node_id:
            remaining_by_node[node_id].append(v)

    for nid in dirty_ids:
        remaining = remaining_by_node.get(nid, [])
        graph.resolve_violations(
            nid,
            {normalize_rule_id(str(v.get("rule_id", ""))) for v in remaining},
            fixed_by=fixed_by,
            pass_number=pass_number,
            status=status,
            remaining_violations=remaining,
            unassessed_rule_ids=(
                unassessed.get(nid, frozenset()) | unassessed.get("*", frozenset())
                if unassessed is not None
                else frozenset()
            ),
            deferred_sources=deferred_sources,
        )


def _build_ai_feedback(tier2: list[ViolationDict]) -> dict[str, str]:
    """Build per-node feedback strings from remaining Tier 2 violations.

    When AI resubmission fires, the LLM receives feedback about
    violations that appeared after its previous fix attempt.

    Args:
        tier2: Remaining Tier 2 violations after rescan.

    Returns:
        Dict mapping node_id to a feedback string.
    """
    by_node: dict[str, list[ViolationDict]] = defaultdict(list)
    for v in tier2:
        node_id = str(v.get("path", ""))
        if node_id:
            by_node[node_id].append(v)

    feedback: dict[str, str] = {}
    for node_id, violations in by_node.items():
        lines = ["Your previous fix introduced or did not resolve these violations:"]
        for v in violations:
            rule_id = str(v.get("rule_id", ""))
            message = str(v.get("message", ""))
            lines.append(f"- [{rule_id}]: {message}")
        feedback[node_id] = "\n".join(lines)

    return feedback


def collect_tier1_proposals(graph: ContentGraph) -> list[Tier1NodeProposal]:
    """Build per-node Tier 1 proposals from unapproved deterministic progression.

    Bundles all deterministic content changes on a node into one proposal
    (Option C Gate 1 / issue #379 per-node granularity).

    Args:
        graph: ContentGraph after interactive Tier 1 convergence.

    Returns:
        One ``Tier1NodeProposal`` per node with pending deterministic changes.
    """
    proposals: list[Tier1NodeProposal] = []
    for node in graph.nodes():
        prog = node.progression
        if len(prog) < 2:
            continue
        has_pending_det = any((not entry.approved) and entry.source == "deterministic" for entry in prog)
        if not has_pending_det:
            continue
        owned_groups = graph.transform_groups_for_owner(node.node_id)
        owned_ids = {group.group_id for group in owned_groups if node.node_id in group.edits}
        if owned_ids:
            chosen = [group for group in owned_groups if group.group_id in owned_ids]
            before_yaml = chosen[0].edits[node.node_id].before_yaml
            try:
                replayed = graph.replay_transform_groups(node.node_id, owned_ids)
            except SpliceConflictError:
                replayed = chosen[-1].edits[node.node_id].after_yaml
            after_yaml = replayed if replayed is not None else before_yaml
        else:
            baseline = next((s for s in reversed(prog) if s.approved), prog[0])
            before_yaml = baseline.yaml_lines
            after_yaml = prog[-1].yaml_lines
        if before_yaml == after_yaml:
            continue
        rule_ids: list[str] = []
        seen: set[str] = set()
        violation_summaries: list[str] = []
        for record in node.violation_ledger.values():
            if record.status != "pending_review" or record.fixed_by != "deterministic":
                continue
            rid = str(record.violation.get("rule_id", "") or "")
            msg = str(record.violation.get("message", "") or "").strip()
            sev = str(record.violation.get("severity", "") or "").strip()
            if rid and rid not in seen:
                seen.add(rid)
                rule_ids.append(rid)
            if msg:
                if rid and sev:
                    violation_summaries.append(f"[{rid}|{sev}]: {msg}")
                elif rid:
                    violation_summaries.append(f"[{rid}]: {msg}")
                else:
                    violation_summaries.append(msg)
        is_side_effect_only = (
            not rule_ids
            and not owned_groups
            and any(group.owner_id != node.node_id for group in graph.transform_groups_containing(node.node_id))
        )
        if is_side_effect_only:
            # Deterministic side-effect-only node coupled to an owning
            # proposal; its diff is shown in that owner's proposal.
            continue
        proposals.append(
            Tier1NodeProposal(
                node_id=node.node_id,
                file_path=node.file_path,
                before_yaml=before_yaml,
                after_yaml=after_yaml,
                rule_ids=rule_ids,
                violation_summaries=violation_summaries,
                line_start=node.line_start,
                line_end=node.line_end,
                node_type=node.node_type.value,
                coupled_changes=list(graph.coupled_changes_for_owner(node.node_id)),
            )
        )
    return proposals


def _count_modified_nodes(graph: ContentGraph) -> int:
    """Count nodes with at least two progression entries and a content change.

    Args:
        graph: ContentGraph after convergence.

    Returns:
        Number of modified nodes.
    """
    count = 0
    for node in graph.nodes():
        if len(node.progression) >= 2 and node.progression[0].content_hash != node.progression[-1].content_hash:
            count += 1
    return count
