"""Tests for AI-as-graph-transform: ai_context, AINodeFix, unified convergence.

Covers ``build_ai_node_context``, ``AINodeFix``, the unified Tier 1 + Tier 2
convergence loop in ``GraphRemediationEngine``, and ``approve_pending``
with ``source_filter``.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import pytest

from apme_engine.engine.models import ViolationDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeType,
)
from apme_engine.graph.rule_base import (
    GraphRule,
    GraphRuleResult,
)
from apme_engine.graph.types import YAMLValue
from apme_engine.remediation.ai_context import (
    AINodeContext,
    _simplify_dict,
    _truncate_snippet,
    build_ai_node_context,
)
from apme_engine.remediation.ai_provider import AINodeFix, AIProviderError, AISkipped
from apme_engine.remediation.graph_engine import (
    AINodeProposal,
    GraphRemediationEngine,
)
from apme_engine.remediation.registry import TransformRegistry
from apme_engine.remediation.transforms.L011_literal_bool import fix_literal_bool

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap


# ---------------------------------------------------------------------------
# Shared test helpers
# ---------------------------------------------------------------------------

_TASK_YAML_APT = """\
- name: Install nginx
  apt:
    name: nginx
    state: present
"""

_TASK_YAML_FQCN = """\
- name: Install nginx
  ansible.builtin.apt:
    name: nginx
    state: present
"""


def _make_node(
    node_id: str = "site.yml/plays[0]/tasks[0]",
    *,
    node_type: NodeType = NodeType.TASK,
    module: str = "apt",
    yaml_lines: str = _TASK_YAML_APT,
    file_path: str = "/workspace/site.yml",
    line_start: int = 3,
    line_end: int = 6,
    name: str = "",
) -> ContentNode:
    """Create a ContentNode for testing.

    Args:
        node_id: Graph node identifier.
        node_type: Type of node.
        module: Module name.
        yaml_lines: YAML content.
        file_path: File path.
        line_start: Line start.
        line_end: Line end.
        name: Node name.

    Returns:
        Configured ContentNode.
    """
    identity = NodeIdentity(path=node_id, node_type=node_type)
    return ContentNode(
        identity=identity,
        file_path=file_path,
        line_start=line_start,
        line_end=line_end,
        module=module,
        yaml_lines=yaml_lines,
        name=name,
    )


class _FQCNRule(GraphRule):
    """Mock rule that flags non-FQCN module names."""

    def __init__(self) -> None:
        """Initialize the FQCN rule."""
        super().__init__(rule_id="M001", description="Use FQCN for modules", enabled=True, precedence=1)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Check if the node uses a short module name.

        Args:
            graph: ContentGraph to inspect.
            node_id: Node to check.

        Returns:
            True if the node has a non-FQCN module name.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type != NodeType.TASK:
            return False
        return bool(node.module and "." not in (node.module or ""))

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Create a violation result for non-FQCN modules.

        Args:
            graph: ContentGraph to inspect.
            node_id: Node to process.

        Returns:
            GraphRuleResult with the violation details.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=True,
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={
                "message": f"Use FQCN for {node.module}",
                # Production M001 findings carry the resolver target; FQCN
                # remediation no longer guesses one, so the fixture must too.
                "fqcn": f"ansible.builtin.{node.module}",
            },
        )


def _fqcn_transform(task: CommentedMap, violation: ViolationDict) -> bool:
    """Node transform: rename short module to FQCN.

    Args:
        task: Ephemeral CommentedMap for the task.
        violation: Violation dict with rule metadata.

    Returns:
        True if the module key was renamed.
    """
    from apme_engine.remediation.transforms._helpers import get_module_key, rename_key

    mk = get_module_key(task)
    if mk and "." not in mk:
        rename_key(task, mk, f"ansible.builtin.{mk}")
        return True
    return False


def _build_registry_with_fqcn() -> TransformRegistry:
    """Build a TransformRegistry with the FQCN transform.

    Returns:
        TransformRegistry with M001 registered.
    """
    reg = TransformRegistry()
    reg.register_node("M001", _fqcn_transform)
    return reg


# ---------------------------------------------------------------------------
# AINodeContext tests
# ---------------------------------------------------------------------------


class TestAINodeContext:
    """Tests for ``build_ai_node_context`` and helpers."""

    def test_build_basic_context(self) -> None:
        """Build context for a simple single-node graph."""
        graph = ContentGraph()
        node = _make_node()
        graph.add_node(node)

        violations: list[ViolationDict] = [
            {"rule_id": "M001", "message": "Use FQCN", "path": node.node_id},
        ]

        ctx = build_ai_node_context(graph, node.node_id, violations)

        assert ctx is not None
        assert ctx.node_id == node.node_id
        assert ctx.node_type == "task"
        assert ctx.yaml_lines == _TASK_YAML_APT
        assert len(ctx.violations) == 1
        assert ctx.file_path == "/workspace/site.yml"
        assert ctx.feedback == ""

    def test_returns_none_for_missing_node(self) -> None:
        """Returns None for a node that doesn't exist."""
        graph = ContentGraph()
        ctx = build_ai_node_context(graph, "nonexistent", [])
        assert ctx is None

    def test_returns_none_for_empty_yaml(self) -> None:
        """Returns None for a node with no YAML content."""
        graph = ContentGraph()
        node = _make_node(yaml_lines="")
        graph.add_node(node)
        ctx = build_ai_node_context(graph, node.node_id, [])
        assert ctx is None

    def test_feedback_passthrough(self) -> None:
        """Feedback string is passed through to the context."""
        graph = ContentGraph()
        node = _make_node()
        graph.add_node(node)

        ctx = build_ai_node_context(
            graph,
            node.node_id,
            [{"rule_id": "M001", "message": "x"}],
            feedback="Your fix broke things",
        )

        assert ctx is not None
        assert ctx.feedback == "Your fix broke things"

    def test_frozen_dataclass(self) -> None:
        """AINodeContext is immutable (frozen + slots)."""
        import dataclasses

        assert dataclasses.fields(AINodeContext)
        ctx = AINodeContext(
            node_id="test",
            node_type="task",
            yaml_lines="- debug:",
            violations=[],
        )
        with pytest.raises((dataclasses.FrozenInstanceError, AttributeError)):
            ctx.__dict__  # noqa: B018 — slots=True means no __dict__

    def test_parent_context_with_vars(self) -> None:
        """Parent context includes play variables."""
        graph = ContentGraph()
        play = _make_node(
            "site.yml/plays[0]",
            node_type=NodeType.PLAY,
            yaml_lines="- hosts: all\n  vars:\n    pkg: nginx\n",
            name="Install stuff",
        )
        play.variables = {"pkg": "nginx"}
        task = _make_node(
            "site.yml/plays[0]/tasks[0]",
            node_type=NodeType.TASK,
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)

        ctx = build_ai_node_context(graph, task.node_id, [])
        assert ctx is not None
        assert "pkg" in ctx.parent_context

    def test_sibling_snippets(self) -> None:
        """Sibling YAML snippets are included."""
        graph = ContentGraph()
        play = _make_node(
            "site.yml/plays[0]",
            node_type=NodeType.PLAY,
            yaml_lines="- hosts: all\n",
        )
        t1 = _make_node(
            "site.yml/plays[0]/tasks[0]",
            yaml_lines="- name: Task one\n  debug:\n    msg: hello\n",
            line_start=3,
            line_end=5,
        )
        t2 = _make_node(
            "site.yml/plays[0]/tasks[1]",
            yaml_lines="- name: Task two\n  apt:\n    name: vim\n",
            line_start=6,
            line_end=8,
        )
        t3 = _make_node(
            "site.yml/plays[0]/tasks[2]",
            yaml_lines="- name: Task three\n  copy:\n    src: a\n    dest: b\n",
            line_start=9,
            line_end=12,
        )
        graph.add_node(play)
        graph.add_node(t1)
        graph.add_node(t2)
        graph.add_node(t3)
        graph.add_edge(play.node_id, t1.node_id, EdgeType.CONTAINS)
        graph.add_edge(play.node_id, t2.node_id, EdgeType.CONTAINS)
        graph.add_edge(play.node_id, t3.node_id, EdgeType.CONTAINS)

        ctx = build_ai_node_context(graph, t2.node_id, [], max_siblings=1)
        assert ctx is not None
        assert len(ctx.sibling_snippets) == 2
        assert "Task one" in ctx.sibling_snippets[0]
        assert "Task three" in ctx.sibling_snippets[1]


class TestContextHelpers:
    """Tests for ai_context helper functions."""

    def test_simplify_dict_truncates_long_values(self) -> None:
        """Long string values are truncated."""
        d = {"short": "hello", "long": "x" * 300}
        result = _simplify_dict(d)
        assert result["short"] == "hello"
        assert len(str(result["long"])) < 300
        assert str(result["long"]).endswith("...")

    def test_simplify_dict_recurses(self) -> None:
        """Nested dicts are recursively simplified."""
        d = {"nested": {"deep": "y" * 300}}
        result = _simplify_dict(d)
        assert isinstance(result["nested"], dict)

    def test_simplify_dict_non_dict(self) -> None:
        """Non-dict input returns empty dict."""
        assert _simplify_dict("not a dict") == {}

    def test_truncate_snippet_short(self) -> None:
        """Short snippets are returned unchanged."""
        text = "line1\nline2\n"
        assert _truncate_snippet(text, max_lines=5) == text

    def test_truncate_snippet_long(self) -> None:
        """Long snippets are truncated with a marker."""
        text = "\n".join(f"line{i}" for i in range(30)) + "\n"
        result = _truncate_snippet(text, max_lines=5)
        assert result.endswith("# ... (truncated)\n")
        assert result.count("\n") <= 6


# ---------------------------------------------------------------------------
# AINodeFix tests
# ---------------------------------------------------------------------------


class TestAINodeFix:
    """Tests for the AINodeFix dataclass."""

    def test_basic_construction(self) -> None:
        """AINodeFix is constructable with just fixed_snippet."""
        fix = AINodeFix(fixed_snippet="- name: fixed\n  ansible.builtin.apt:\n    name: nginx\n")
        assert fix.confidence == 0.85
        assert fix.rule_ids == []
        assert fix.skipped == []

    def test_with_metadata(self) -> None:
        """AINodeFix carries rule IDs and explanation."""
        fix = AINodeFix(
            fixed_snippet="fixed yaml",
            rule_ids=["M001", "L007"],
            explanation="Applied FQCN and formatting",
            confidence=0.92,
            skipped=[AISkipped(rule_id="L013", line=5, reason="complex", suggestion="add changed_when")],
        )
        assert fix.rule_ids == ["M001", "L007"]
        assert len(fix.skipped) == 1


# ---------------------------------------------------------------------------
# approve_pending with source_filter
# ---------------------------------------------------------------------------


class TestApprovePendingSourceFilter:
    """Tests for ``ContentGraph.approve_pending(source_filter=...)``."""

    def test_no_filter_approves_all(self) -> None:
        """Without source_filter, all pending entries are approved."""
        graph = ContentGraph()
        node = _make_node()
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.record_state(1, "transformed", source="deterministic")
        node.record_state(2, "transformed", source="ai")

        count = graph.approve_pending()
        assert count == 3
        assert all(s.approved for s in node.progression)

    def test_filter_skips_ai(self) -> None:
        """source_filter='deterministic' skips AI entries."""
        graph = ContentGraph()
        node = _make_node()
        graph.add_node(node)
        node.record_state(0, "scanned")
        node.record_state(1, "transformed", source="deterministic")
        node.record_state(2, "transformed", source="ai")

        count = graph.approve_pending(source_filter="deterministic")
        assert count == 2

        scanned = node.progression[0]
        det = node.progression[1]
        ai = node.progression[2]
        assert scanned.approved is True
        assert det.approved is True
        assert ai.approved is False

    def test_filter_approves_empty_source(self) -> None:
        """Entries with empty source (scans) are approved even with a filter."""
        graph = ContentGraph()
        node = _make_node()
        graph.add_node(node)
        node.record_state(0, "scanned")

        count = graph.approve_pending(source_filter="deterministic")
        assert count == 1
        assert node.progression[0].approved is True


# ---------------------------------------------------------------------------
# Unified convergence loop with AI
# ---------------------------------------------------------------------------


class _MockAIProvider:
    """Mock AIProvider that returns canned AINodeFix results."""

    def __init__(self, fixes: dict[str, AINodeFix | None] | None = None) -> None:
        """Initialize mock provider.

        Args:
            fixes: Map of node_id -> AINodeFix to return.
        """
        self._fixes = fixes or {}
        self.call_count = 0
        self.calls: list[str] = []
        self.feedbacks: list[str] = []

    async def propose_node_fix(
        self,
        context: AINodeContext,
        *,
        model: str | None = None,
    ) -> AINodeFix | None:
        """Return canned fix for the requested node.

        Args:
            context: AI node context.
            model: Model identifier.

        Returns:
            Canned AINodeFix or None.
        """
        self.call_count += 1
        self.calls.append(context.node_id)
        self.feedbacks.append(context.feedback)
        return self._fixes.get(context.node_id)


class _L013Rule(GraphRule):
    """Mock rule that flags tasks without changed_when."""

    def __init__(self) -> None:
        """Initialize the rule."""
        super().__init__(rule_id="L013", description="Use changed_when", enabled=True, precedence=2)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Check if a task uses shell/command without changed_when.

        Args:
            graph: ContentGraph.
            node_id: Node to check.

        Returns:
            True if the node matches.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type != NodeType.TASK:
            return False
        return node.module in ("ansible.builtin.command", "ansible.builtin.shell") and "changed_when" not in (
            node.yaml_lines or ""
        )

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Create a violation.

        Args:
            graph: ContentGraph.
            node_id: Node to process.

        Returns:
            GraphRuleResult.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=True,
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={"message": "Use changed_when"},
        )


class _L011Rule(GraphRule):
    """Mock rule that flags tasks carrying a when clause."""

    def __init__(self) -> None:
        """Initialize the rule."""
        super().__init__(rule_id="L011", description="Avoid literal true/false in when", enabled=True, precedence=2)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Check if a task has a when clause.

        Args:
            graph: ContentGraph.
            node_id: Node to check.

        Returns:
            True when the task YAML contains a when clause.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type != NodeType.TASK:
            return False
        return "when:" in (node.yaml_lines or "")

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Create a violation for a task with a when clause.

        Args:
            graph: ContentGraph.
            node_id: Node to process.

        Returns:
            GraphRuleResult.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=True,
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={"message": "Avoid literal true/false in when", "scope": "task"},
        )


class _L115Rule(GraphRule):
    """Mock rule that reports one L115 finding per bad parameter line."""

    def __init__(self) -> None:
        """Initialize the rule."""
        super().__init__(rule_id="L115", description="Molecule diagnostic", enabled=True, precedence=2)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Check if a task has a bad parameter line.

        Args:
            graph: ContentGraph.
            node_id: Node to check.

        Returns:
            True when the task YAML contains ``bad_param``.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type != NodeType.TASK:
            return False
        return "bad_param" in (node.yaml_lines or "")

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Create one nested violation per bad parameter line.

        Args:
            graph: ContentGraph.
            node_id: Node to process.

        Returns:
            GraphRuleResult with per-line findings.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        findings: list[YAMLValue] = [
            {"line": line_no, "message": line.strip()}
            for line_no, line in enumerate((node.yaml_lines or "").splitlines(), start=node.line_start)
            if "bad_param" in line
        ]
        return GraphRuleResult(
            rule=self.get_metadata(),
            verdict=bool(findings),
            node_id=node_id,
            file=(node.file_path, node.line_start or 0),
            detail={"violations": findings, "scope": "task"},
        )


class TestUnifiedConvergence:
    """Tests for unified Tier 1 + Tier 2 convergence."""

    async def test_tier1_only_no_ai(self) -> None:
        """Without AI provider, only Tier 1 runs and auto-approves."""
        graph = ContentGraph()
        node = _make_node(module="apt")
        graph.add_node(node)
        rules: list[GraphRule] = [_FQCNRule()]
        registry = _build_registry_with_fqcn()

        engine = GraphRemediationEngine(registry, graph, rules)
        report = await engine.remediate()

        assert report.fixed >= 1
        assert report.ai_proposals == []
        assert all(s.approved for s in node.progression)

    async def test_ai_fires_after_tier1_exhausts(self) -> None:
        """AI is called when Tier 1 has no transforms for remaining violations."""
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        fixed_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n  changed_when: false\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L013"])},
        )

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        report = await engine.remediate()

        assert mock_ai.call_count >= 1
        assert len(report.ai_proposals) == 1
        assert report.ai_proposals[0].node_id == node.node_id
        assert report.ai_proposals[0].after_yaml == fixed_yaml

    async def test_ai_entries_not_auto_approved(self) -> None:
        """AI transforms remain unapproved after convergence."""
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        fixed_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n  changed_when: false\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L013"])},
        )

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        await engine.remediate()

        ai_entries = [s for s in node.progression if s.source == "ai"]
        assert len(ai_entries) >= 1
        assert not any(s.approved for s in ai_entries)

    async def test_ai_not_called_when_tier1_suffices(self) -> None:
        """AI is NOT called when Tier 1 fixes everything."""
        graph = ContentGraph()
        node = _make_node(module="apt")
        graph.add_node(node)
        rules: list[GraphRule] = [_FQCNRule()]
        registry = _build_registry_with_fqcn()

        mock_ai = _MockAIProvider()

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        await engine.remediate()

        assert mock_ai.call_count == 0

    async def test_max_ai_attempts_respected(self) -> None:
        """AI resubmission stops after max_ai_attempts."""
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        mock_ai = _MockAIProvider(fixes={})

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
            max_ai_attempts=1,
        )
        await engine.remediate()

        assert mock_ai.call_count == 1

    async def test_ai_proposal_contains_before_after(self) -> None:
        """AINodeProposal captures before and after YAML."""
        graph = ContentGraph()
        original_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n"
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines=original_yaml,
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        fixed_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n  changed_when: false\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L013"])},
        )

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        report = await engine.remediate()

        proposal = report.ai_proposals[0]
        assert proposal.before_yaml == original_yaml
        assert proposal.after_yaml == fixed_yaml
        assert "L013" in proposal.rule_ids
        assert proposal.line_start == 3
        assert proposal.line_end == 6

    async def test_ai_skip_unchanged_snippet(self) -> None:
        """AI returning unchanged YAML produces no proposal."""
        graph = ContentGraph()
        original_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n"
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines=original_yaml,
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=original_yaml)},
        )

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        report = await engine.remediate()

        assert len(report.ai_proposals) == 0

    async def test_provider_failure_is_reported_without_failing_remediation(self) -> None:
        """Infrastructure failures retain open violations and are not retried as abstentions."""
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)

        class FailedProvider:
            calls = 0

            async def propose_node_fix(self, context: AINodeContext, *, model: str | None = None) -> AINodeFix | None:
                self.calls += 1
                raise AIProviderError("AI service unavailable")

        provider = FailedProvider()
        engine = GraphRemediationEngine(TransformRegistry(), graph, [_L013Rule()], ai_provider=provider)
        report = await engine.remediate()

        assert provider.calls == 1
        assert report.ai_error == "AI provider unavailable; this AI batch was not applied."
        assert graph.query_violations(status="ai_abstained") == []
        assert graph.query_violations(status="open")
        assert node.yaml_lines == "- name: Run thing\n  ansible.builtin.command: hostname\n"

    async def test_provider_failure_cancels_siblings_and_does_not_apply_batch(self) -> None:
        """A provider failure cancels in-flight siblings and leaves batch unapplied."""
        graph = ContentGraph()
        original = "- name: Run thing\n  ansible.builtin.command: hostname\n"
        nodes = [_make_node(f"task-{i}", module="ansible.builtin.command", yaml_lines=original) for i in range(2)]
        for node in nodes:
            graph.add_node(node)
        calls: list[str] = []
        sibling_cancelled = asyncio.Event()
        sibling_started = asyncio.Event()

        class MixedProvider:
            async def propose_node_fix(self, context: AINodeContext, *, model: str | None = None) -> AINodeFix | None:
                calls.append(context.node_id)
                if context.node_id == "task-0":
                    await sibling_started.wait()
                    raise AIProviderError("AI service unavailable")
                sibling_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    sibling_cancelled.set()
                    raise
                return AINodeFix(fixed_snippet=original + "  changed_when: false\n", rule_ids=["L013"])

        engine = GraphRemediationEngine(
            TransformRegistry(), graph, [_L013Rule()], ai_provider=MixedProvider(), max_ai_concurrency=2
        )
        report = await engine.remediate()
        assert set(calls) == {"task-0", "task-1"}
        assert sibling_cancelled.is_set()
        assert report.ai_error is not None
        assert all(node.yaml_lines == original for node in nodes)
        assert graph.query_violations(status="ai_abstained") == []

    async def test_ai_returns_none(self) -> None:
        """AI returning None produces no proposal."""
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule()]
        registry = TransformRegistry()

        mock_ai = _MockAIProvider(fixes={})

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        report = await engine.remediate()

        assert len(report.ai_proposals) == 0

    async def test_skip_tier1_exits_early_when_no_tier2(self) -> None:
        """Gate 2 skip_tier1 must not spin to max_passes with empty Tier 2.

        Returns:
            None.
        """
        graph = ContentGraph()
        node = _make_node(module="apt")
        graph.add_node(node)
        rules: list[GraphRule] = [_FQCNRule()]
        registry = _build_registry_with_fqcn()
        mock_ai = _MockAIProvider()

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
            max_passes=5,
        )
        report = await engine.remediate(skip_tier1=True)

        assert report.passes == 1
        assert mock_ai.call_count == 0

    async def test_skip_tier1_promotes_unfixable_tier1_to_ai(self) -> None:
        """Gate 2 hands open Tier 1 findings to AI when the transform cannot fix them.

        L011 reports bare boolean conditions, but its deterministic transform
        only rewrites string comparisons. The finding must reach the AI
        provider instead of being dropped by skip_tier1.

        Returns:
            None.
        """
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.debug",
            yaml_lines="- name: Always run\n  ansible.builtin.debug:\n    msg: hi\n  when: true\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L011Rule()]
        registry = TransformRegistry()
        registry.register_node("L011", fix_literal_bool)

        fixed_yaml = "- name: Always run\n  ansible.builtin.debug:\n    msg: hi\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L011"])},
        )

        engine = GraphRemediationEngine(
            registry,
            graph,
            rules,
            ai_provider=mock_ai,
        )
        report = await engine.remediate(interactive=True, skip_tier1=True)

        assert mock_ai.call_count == 1
        assert len(report.ai_proposals) == 1
        assert report.ai_proposals[0].node_id == node.node_id

    async def test_skip_tier1_keeps_unselected_tier1_from_ai(self) -> None:
        """Gate 2 sends only user-selected findings to the AI provider.

        A post-AI rescan repopulates the working set from the whole ledger;
        open Tier 1 findings outside the Gate 2 selection must stay out of
        the AI provider path.

        Returns:
            None.
        """
        when_yaml = "- name: Always run\n  ansible.builtin.debug:\n    msg: hi\n  when: true\n"
        graph = ContentGraph()
        selected = _make_node(
            node_id="site.yml/plays[0]/tasks[0]",
            module="ansible.builtin.debug",
            yaml_lines=when_yaml,
        )
        unselected = _make_node(
            node_id="site.yml/plays[0]/tasks[1]",
            module="ansible.builtin.debug",
            yaml_lines=when_yaml,
        )
        graph.add_node(selected)
        graph.add_node(unselected)

        unselected_violation: ViolationDict = {
            "rule_id": "L011",
            "severity": "low",
            "message": "Avoid literal true/false in when",
            "file": unselected.file_path,
            "line": unselected.line_start,
            "path": unselected.node_id,
            "scope": "task",
        }
        # Gate 1 already registered the unselected finding in the ledger.
        graph.register_violations([unselected_violation], pass_number=0)

        registry = TransformRegistry()
        registry.register_node("L011", fix_literal_bool)
        fixed_yaml = "- name: Always run\n  ansible.builtin.debug:\n    msg: hi\n"
        mock_ai = _MockAIProvider(
            fixes={selected.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L011"])},
        )
        engine = GraphRemediationEngine(registry, graph, [_L011Rule()], ai_provider=mock_ai)

        await engine.remediate(
            [dict(unselected_violation, path=selected.node_id)],
            interactive=True,
            skip_tier1=True,
        )

        assert mock_ai.calls == [selected.node_id]

    async def test_gate2_ai_created_tier2_finding_not_sent_to_ai(self) -> None:
        """Gate 2 keeps AI-created Tier 2 findings outside the selection from AI.

        A selected AI edit can introduce a new Tier 2 finding on rescan. Only
        findings from the Gate 2 entry selection may reach the provider.

        Returns:
            None.
        """
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule(), _L011Rule()]
        registry = TransformRegistry()

        # The AI edit resolves L013 but introduces an L011 finding.
        fixed_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n  changed_when: false\n  when: true\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L013"])},
        )
        l013_violation: ViolationDict = {
            "rule_id": "L013",
            "severity": "low",
            "message": "Use changed_when",
            "file": node.file_path,
            "line": node.line_start,
            "path": node.node_id,
            "scope": "task",
        }

        engine = GraphRemediationEngine(registry, graph, rules, ai_provider=mock_ai)
        await engine.remediate([l013_violation], interactive=True, skip_tier1=True)

        assert mock_ai.call_count == 1

    async def test_gate2_selection_keeps_same_rule_siblings_distinct(self) -> None:
        """Gate 2 selection uses the ledger identity, including the diagnostic.

        Two L115 findings on one node differ only by their diagnostic
        discriminator. Selecting one must not promote its sibling to AI.

        Returns:
            None.
        """
        yaml_lines = (
            "- name: Task\n  ansible.builtin.command: echo hi\n  args:\n    bad_param: 1\n    other_bad_param: 2\n"
        )
        graph = ContentGraph()
        node = _make_node(module="ansible.builtin.command", yaml_lines=yaml_lines)
        graph.add_node(node)

        selected: ViolationDict = {
            "rule_id": "L115",
            "severity": "high",
            "message": "bad_param: 1",
            "file": node.file_path,
            "line": 4,
            "path": node.node_id,
            "scope": "task",
        }
        unselected: ViolationDict = dict(selected, message="other_bad_param: 2", line=5)
        # Gate 1 already registered the unselected sibling in the ledger.
        graph.register_violations([unselected], pass_number=0)

        registry = TransformRegistry()
        registry.register_node("L115", lambda task, violation: False)

        # The AI edit removes only the selected parameter line.
        fixed_yaml = "- name: Task\n  ansible.builtin.command: echo hi\n  args:\n    other_bad_param: 2\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L115"])},
        )

        engine = GraphRemediationEngine(registry, graph, [_L115Rule()], ai_provider=mock_ai)
        await engine.remediate([selected], interactive=True, skip_tier1=True)

        assert mock_ai.call_count == 1

    async def test_gate2_retry_feedback_excludes_unselected_findings(self) -> None:
        """AI retry feedback only covers findings from the Gate 2 selection.

        The post-AI cleanup returns every open Tier 2 finding in the ledger.
        Feedback built from that list would leak unselected findings into the
        provider prompt on the next attempt.

        Returns:
            None.
        """
        yaml_lines = "- name: Run thing\n  ansible.builtin.command: hostname\n  when: true\n"
        graph = ContentGraph()
        node = _make_node(module="ansible.builtin.command", yaml_lines=yaml_lines)
        graph.add_node(node)

        selected: ViolationDict = {
            "rule_id": "L013",
            "severity": "low",
            "message": "Use changed_when",
            "file": node.file_path,
            "line": node.line_start,
            "path": node.node_id,
            "scope": "task",
        }
        unselected: ViolationDict = {
            "rule_id": "L011",
            "severity": "low",
            "message": "Avoid literal true/false in when",
            "file": node.file_path,
            "line": node.line_start,
            "path": node.node_id,
            "scope": "task",
        }
        # Gate 1 already registered the unselected finding in the ledger.
        graph.register_violations([unselected], pass_number=0)

        # The AI edit keeps both findings open, forcing a retry with feedback.
        retry_yaml = yaml_lines + "# retry\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=retry_yaml, rule_ids=["L013"])},
        )
        engine = GraphRemediationEngine(
            TransformRegistry(),
            graph,
            [_L013Rule(), _L011Rule()],
            ai_provider=mock_ai,
        )

        await engine.remediate([selected], interactive=True, skip_tier1=True)

        assert mock_ai.call_count == 2
        assert "L013" in mock_ai.feedbacks[1]
        assert "L011" not in mock_ai.feedbacks[1]

    async def test_gate2_promoted_tier1_retry_gets_feedback(self) -> None:
        """A promoted Tier 1 finding keeps its retry feedback.

        When a selected Tier 1 finding stays open after an AI edit, the
        post-AI cleanup classifies it as Tier 1 again. The retry must still
        tell the provider that the previous fix did not resolve it.

        Returns:
            None.
        """
        yaml_lines = "- name: Run thing\n  ansible.builtin.command: hostname\n  when: true\n"
        graph = ContentGraph()
        node = _make_node(module="ansible.builtin.command", yaml_lines=yaml_lines)
        graph.add_node(node)

        selected: ViolationDict = {
            "rule_id": "L011",
            "severity": "low",
            "message": "Avoid literal true/false in when",
            "file": node.file_path,
            "line": node.line_start,
            "path": node.node_id,
            "scope": "task",
        }

        registry = TransformRegistry()
        # The deterministic transform cannot fix the bare boolean.
        registry.register_node("L011", lambda task, violation: False)

        # The AI edit leaves the finding open, forcing a retry.
        retry_yaml = yaml_lines + "# retry\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=retry_yaml, rule_ids=["L011"])},
        )
        engine = GraphRemediationEngine(registry, graph, [_L011Rule()], ai_provider=mock_ai)

        await engine.remediate([selected], interactive=True, skip_tier1=True)

        assert mock_ai.call_count == 2
        assert "L011" in mock_ai.feedbacks[1]

    async def test_ai_retry_feedback_includes_new_tier2_finding(self) -> None:
        """A Tier 2 finding introduced by an AI edit gets retry feedback.

        Without a Gate 2 selection there is no selection boundary: the next
        attempt may receive the newly introduced finding, so its prompt must
        explain that the previous edit introduced it.

        Returns:
            None.
        """
        graph = ContentGraph()
        node = _make_node(
            module="ansible.builtin.command",
            yaml_lines="- name: Run thing\n  ansible.builtin.command: hostname\n",
        )
        graph.add_node(node)
        rules: list[GraphRule] = [_L013Rule(), _L011Rule()]

        # The AI edit resolves L013 but introduces an L011 finding.
        fixed_yaml = "- name: Run thing\n  ansible.builtin.command: hostname\n  changed_when: false\n  when: true\n"
        mock_ai = _MockAIProvider(
            fixes={node.node_id: AINodeFix(fixed_snippet=fixed_yaml, rule_ids=["L013"])},
        )
        l013_violation: ViolationDict = {
            "rule_id": "L013",
            "severity": "low",
            "message": "Use changed_when",
            "file": node.file_path,
            "line": node.line_start,
            "path": node.node_id,
            "scope": "task",
        }

        engine = GraphRemediationEngine(TransformRegistry(), graph, rules, ai_provider=mock_ai)
        await engine.remediate([l013_violation], interactive=True)

        assert mock_ai.call_count == 2
        assert "L011" in mock_ai.feedbacks[1]


# ---------------------------------------------------------------------------
# AINodeProposal dataclass
# ---------------------------------------------------------------------------


class TestAINodeProposal:
    """Tests for the AINodeProposal dataclass."""

    def test_basic_construction(self) -> None:
        """AINodeProposal is constructable with required fields."""
        p = AINodeProposal(
            node_id="test",
            file_path="site.yml",
            before_yaml="old",
            after_yaml="new",
            rule_ids=["M001"],
            explanation="Fixed FQCN",
            confidence=0.95,
        )
        assert p.node_id == "test"
        assert p.confidence == 0.95

    def test_line_fields_default_to_zero(self) -> None:
        """Line fields default to 0 when not specified."""
        p = AINodeProposal(
            node_id="n",
            file_path="f.yml",
            before_yaml="a",
            after_yaml="b",
        )
        assert p.line_start == 0
        assert p.line_end == 0

    def test_line_fields_populated(self) -> None:
        """Line fields are stored when explicitly provided."""
        p = AINodeProposal(
            node_id="site.yml/plays[0]/tasks[0]",
            file_path="site.yml",
            before_yaml="old",
            after_yaml="new",
            line_start=10,
            line_end=15,
        )
        assert p.line_start == 10
        assert p.line_end == 15


# ---------------------------------------------------------------------------
# _build_graph_proposals proto conversion
# ---------------------------------------------------------------------------


class TestBuildGraphProposals:
    """Proto conversion preserves line info from AINodeProposal."""

    def test_line_fields_forwarded_to_proto(self) -> None:
        """Line start/end from AINodeProposal appear on the Proposal proto."""
        from apme_engine.daemon.engine_server import EngineServicer

        anp = AINodeProposal(
            node_id="site.yml/plays[0]/tasks[0]",
            file_path="site.yml",
            before_yaml="- name: Old\n  debug:\n    msg: hi\n",
            after_yaml="- name: New\n  debug:\n    msg: hi\n",
            rule_ids=["L013"],
            confidence=0.9,
            line_start=5,
            line_end=8,
        )
        proposals = EngineServicer._build_graph_proposals([anp])

        assert len(proposals) == 1
        assert proposals[0].line_start == 5
        assert proposals[0].line_end == 8
        assert proposals[0].file == "site.yml"
        assert proposals[0].tier == 2
