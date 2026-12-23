"""Tests for the remediation engine: registry, partition, transforms."""

import textwrap
from collections.abc import Callable
from typing import NamedTuple, cast

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import RemediationClass, RemediationResolution, RuleScope, ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.remediation.partition import (
    FQCN_RULES,
    add_classification_to_violations,
    classify_violation,
    count_by_remediation_class,
    count_by_resolution,
    is_ai_escalatable,
    is_finding_resolvable,
    normalize_rule_id,
    partition_violations,
)
from apme_engine.remediation.registry import TransformRegistry
from apme_engine.remediation.transforms import build_default_registry
from apme_engine.remediation.transforms._helpers import (
    find_task_at_line,
    find_task_by_index,
    violation_line_to_int,
    violation_task_index,
)
from apme_engine.remediation.transforms.L007_shell_to_command import fix_shell_to_command
from apme_engine.remediation.transforms.L010_ignore_errors import fix_ignore_errors
from apme_engine.remediation.transforms.L021_missing_mode import fix_missing_mode
from apme_engine.remediation.transforms.M001_fqcn import fix_fqcn


class _ApplyResult(NamedTuple):
    """Result of applying a transform in tests.

    Attributes:
        content: File content (possibly modified).
        applied: True if the transform made a change.
    """

    content: str
    applied: bool


def _apply_node(
    fn: Callable[[CommentedMap, ViolationDict], bool],
    content: str,
    violation: ViolationDict,
) -> _ApplyResult:
    """Adapter: parse YAML, find task, call node transform, serialize.

    Args:
        fn: Node transform function.
        content: YAML file content string.
        violation: Violation dict.

    Returns:
        _ApplyResult with serialized content and applied flag.
    """
    yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
    try:
        data = yaml.load(content)
    except Exception:  # noqa: BLE001
        return _ApplyResult(content, False)

    line = violation_line_to_int(violation)
    task = find_task_at_line(data, line) if line > 0 else None
    if task is None:
        idx = violation_task_index(violation)
        if idx is not None:
            task = find_task_by_index(data, idx)
    if task is None:
        return _ApplyResult(content, False)

    applied = fn(task, violation)
    return _ApplyResult(yaml.dumps(data) if applied else content, applied)


class TestTransformRegistry:
    """Tests for TransformRegistry register, apply_node, len, iter, rule_ids."""

    def test_register_and_contains(self) -> None:
        """Verifies register adds rule and contains checks membership."""
        reg = TransformRegistry()
        reg.register_node("L021", lambda t, v: False)
        assert "L021" in reg
        assert "L999" not in reg

    def test_apply_node_known_rule(self) -> None:
        """Verifies apply_node calls the transform and returns True."""
        reg = TransformRegistry()
        reg.register_node("TEST", lambda t, v: True)
        task = CommentedMap({"name": "test", "ansible.builtin.debug": {"msg": "hi"}})
        assert reg.apply_node("TEST", task, {}) is True

    def test_apply_node_unknown_rule(self) -> None:
        """Verifies apply_node returns False for unknown rule."""
        reg = TransformRegistry()
        task = CommentedMap({"name": "test"})
        assert reg.apply_node("UNKNOWN", task, {}) is False

    def test_len_and_iter(self) -> None:
        """Verifies len and iteration over registered rule IDs."""
        reg = TransformRegistry()
        reg.register_node("A", lambda t, v: False)
        reg.register_node("B", lambda t, v: False)
        assert len(reg) == 2
        assert set(reg) == {"A", "B"}

    def test_rule_ids_sorted(self) -> None:
        """Verifies rule_ids returns sorted list of registered IDs."""
        reg = TransformRegistry()
        reg.register_node("Z", lambda t, v: False)
        reg.register_node("A", lambda t, v: False)
        assert reg.rule_ids == ["A", "Z"]


class TestPartition:
    """Tests for is_finding_resolvable and partition_violations tiers."""

    def test_is_finding_resolvable(self) -> None:
        """Verifies resolvable when rule_id in registry, not otherwise."""
        reg = TransformRegistry()
        reg.register_node("L021", lambda t, v: False)
        assert is_finding_resolvable({"rule_id": "L021"}, reg) is True
        assert is_finding_resolvable({"rule_id": "L999"}, reg) is False

    def test_normalize_rule_id_strips_native_prefix(self) -> None:
        """Verifies normalize_rule_id strips 'native:' prefix."""
        assert normalize_rule_id("native:L021") == "L021"
        assert normalize_rule_id("L021") == "L021"
        assert normalize_rule_id("native:M001") == "M001"
        assert normalize_rule_id("") == ""

    def test_is_finding_resolvable_with_native_prefix(self) -> None:
        """Verifies native:L021 is resolvable when L021 is registered."""
        reg = TransformRegistry()
        reg.register_node("L021", lambda t, v: False)
        assert is_finding_resolvable({"rule_id": "native:L021"}, reg) is True
        assert is_finding_resolvable({"rule_id": "native:L999"}, reg) is False

    def test_partition_native_prefix_to_tier1(self) -> None:
        """Verifies native:-prefixed violations partition into Tier 1."""
        reg = TransformRegistry()
        reg.register_node("L021", lambda t, v: False)

        violations: list[ViolationDict] = [
            {"rule_id": "native:L021"},
            {"rule_id": "R118"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t1) == 1
        assert t1[0]["rule_id"] == "native:L021"
        assert len(t2) == 1
        assert len(t3) == 0

    def test_partition_three_tiers(self) -> None:
        """Verifies partition_violations splits into resolvable, AI, manual tiers."""
        reg = TransformRegistry()
        reg.register_node("L021", lambda t, v: False)

        violations: list[ViolationDict] = [
            {"rule_id": "L021"},
            {"rule_id": "R118"},
            {"rule_id": "POLICY", "ai_proposable": False},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t1) == 1
        assert t1[0]["rule_id"] == "L021"
        assert len(t2) == 1
        assert t2[0]["rule_id"] == "R118"
        assert len(t3) == 1
        assert t3[0]["rule_id"] == "POLICY"

    def test_is_ai_escalatable_matches_tier2_eligibility(self) -> None:
        """Escalation applies the Tier 2 scope and ai_proposable checks."""
        assert is_ai_escalatable({"rule_id": "L011", "scope": "task"}) is True
        assert is_ai_escalatable({"rule_id": "L018", "scope": "play"}) is False
        assert is_ai_escalatable({"rule_id": "L011", "scope": "task", "ai_proposable": False}) is False
        assert is_ai_escalatable({"rule_id": "R111", "scope": "task"}) is False
        assert is_ai_escalatable({"rule_id": "M001", "scope": "task"}) is False
        assert (
            is_ai_escalatable({"rule_id": "L011", "scope": "task", "remediation_class": RemediationClass.MANUAL_REVIEW})
            is False
        )

    def test_classify_remaining_never_auto_fixable(self) -> None:
        """Remaining violations are never AUTO_FIXABLE — even if a transform exists."""
        assert classify_violation({"rule_id": "L021"}) == RemediationClass.AI_CANDIDATE
        assert classify_violation({"rule_id": "native:L021"}) == RemediationClass.AI_CANDIDATE

    def test_classify_violation_ai_candidate(self) -> None:
        """Verifies classify_violation returns ai-candidate for task-scoped rules."""
        assert classify_violation({"rule_id": "R118"}) == RemediationClass.AI_CANDIDATE
        assert classify_violation({"rule_id": "L999", "ai_proposable": True}) == RemediationClass.AI_CANDIDATE

    def test_classify_violation_manual_review(self) -> None:
        """Verifies classify_violation returns manual-review when ai_proposable is False."""
        assert classify_violation({"rule_id": "POLICY", "ai_proposable": False}) == RemediationClass.MANUAL_REVIEW

    def test_add_classification_to_violations(self) -> None:
        """Verifies add_classification_to_violations classifies remaining violations."""
        violations: list[ViolationDict] = [
            {"rule_id": "L021"},
            {"rule_id": "R118"},
            {"rule_id": "POLICY", "ai_proposable": False},
        ]
        add_classification_to_violations(violations)
        assert violations[0]["remediation_class"] == RemediationClass.AI_CANDIDATE
        assert violations[1]["remediation_class"] == RemediationClass.AI_CANDIDATE
        assert violations[2]["remediation_class"] == RemediationClass.MANUAL_REVIEW
        for v in violations:
            assert "remediation_resolution" not in v

    def test_manual_review_survives_routing_and_classification(self) -> None:
        """Explicit manual findings remain manual even with a registered transform."""
        registry = TransformRegistry()
        registry.register_node("L058", lambda task, violation: False)
        findings: list[ViolationDict] = [
            {"rule_id": "L058", "remediation_class": "manual-review"},
            {"rule_id": "L059", "remediation_class": RemediationClass.MANUAL_REVIEW},
            {"rule_id": "L058"},
        ]
        tier1, tier2, tier3 = partition_violations(findings, registry)
        assert tier1 == [findings[2]]
        assert tier2 == []
        assert tier3 == findings[:2]
        add_classification_to_violations(findings)
        counts = count_by_remediation_class(findings)
        assert counts[RemediationClass.MANUAL_REVIEW.value] == 2
        assert counts[RemediationClass.AI_CANDIDATE.value] == 1

    def test_count_by_remediation_class(self) -> None:
        """Verifies count_by_remediation_class returns correct counts."""
        violations: list[ViolationDict] = [
            {"rule_id": "L021", "remediation_class": RemediationClass.AUTO_FIXABLE},
            {"rule_id": "L022", "remediation_class": RemediationClass.AUTO_FIXABLE},
            {"rule_id": "R118", "remediation_class": RemediationClass.AI_CANDIDATE},
            {"rule_id": "POLICY", "remediation_class": RemediationClass.MANUAL_REVIEW},
        ]
        counts = count_by_remediation_class(violations)
        assert counts[RemediationClass.AUTO_FIXABLE.value] == 2
        assert counts[RemediationClass.AI_CANDIDATE.value] == 1
        assert counts[RemediationClass.MANUAL_REVIEW.value] == 1

    def test_count_by_remediation_class_skips_audit_debug_rules(self) -> None:
        """Disabled-by-default audit rules do not inflate remediation totals."""
        violations: list[ViolationDict] = [
            {"rule_id": "L021", "remediation_class": RemediationClass.AI_CANDIDATE},
            {"rule_id": "R402", "remediation_class": RemediationClass.MANUAL_REVIEW},
            {"rule_id": "R404", "remediation_class": RemediationClass.MANUAL_REVIEW},
        ]
        counts = count_by_remediation_class(violations)
        assert counts[RemediationClass.AI_CANDIDATE.value] == 1
        assert counts[RemediationClass.MANUAL_REVIEW.value] == 0

    def test_count_by_resolution_skips_audit_debug_rules(self) -> None:
        """Disabled-by-default audit rules do not inflate resolution totals."""
        violations: list[ViolationDict] = [
            {"rule_id": "L021", "remediation_resolution": RemediationResolution.UNRESOLVED},
            {"rule_id": "R404", "remediation_resolution": RemediationResolution.INFORMATIONAL},
        ]
        counts = count_by_resolution(violations)
        assert counts[RemediationResolution.UNRESOLVED.value] == 1
        assert RemediationResolution.INFORMATIONAL.value not in counts

    def test_count_by_resolution(self) -> None:
        """Verifies count_by_resolution returns correct counts."""
        violations: list[ViolationDict] = [
            {"rule_id": "L021", "remediation_resolution": RemediationResolution.UNRESOLVED},
            {"rule_id": "L022", "remediation_resolution": RemediationResolution.TRANSFORM_FAILED},
            {"rule_id": "R118", "remediation_resolution": RemediationResolution.TRANSFORM_FAILED},
            {"rule_id": "POLICY", "remediation_resolution": RemediationResolution.OSCILLATION},
        ]
        counts = count_by_resolution(violations)
        assert counts[RemediationResolution.UNRESOLVED.value] == 1
        assert counts[RemediationResolution.TRANSFORM_FAILED.value] == 2
        assert counts[RemediationResolution.OSCILLATION.value] == 1

    def test_remediation_class_is_str_enum(self) -> None:
        """Verifies RemediationClass is iterable and members have string values."""
        assert list(RemediationClass) == [
            RemediationClass.AUTO_FIXABLE,
            RemediationClass.AI_CANDIDATE,
            RemediationClass.MANUAL_REVIEW,
        ]
        assert RemediationClass.AUTO_FIXABLE.value == "auto-fixable"

    def test_remediation_resolution_is_str_enum(self) -> None:
        """Verifies RemediationResolution members have string values."""
        assert RemediationResolution.UNRESOLVED.value == "unresolved"
        assert RemediationResolution.TRANSFORM_FAILED.value == "transform-failed"
        assert RemediationResolution.AI_ABSTAINED.value == "ai-abstained"
        assert len(list(RemediationResolution)) == 11

    def test_all_registered_rules_classify_as_remaining(self) -> None:
        """Remaining violations classify as AI_CANDIDATE unless they are FQCN rules.

        AUTO_FIXABLE is only for violations proven fixed during convergence.
        FQCN rules without a canonical target are manual-review items: neither a
        deterministic rewrite nor an AI guess may invent a module name.
        """
        reg = build_default_registry()
        for rule_id in reg:
            v: ViolationDict = {"rule_id": rule_id}
            if rule_id in FQCN_RULES:
                assert classify_violation(v) == RemediationClass.MANUAL_REVIEW, (
                    f"Remaining targetless {rule_id} should require manual review"
                )
                continue
            assert classify_violation(v) == RemediationClass.AI_CANDIDATE, (
                f"Remaining {rule_id} should classify as AI_CANDIDATE"
            )

    def test_fqcn_rule_with_target_classifies_as_manual_review(self) -> None:
        """A remaining FQCN finding stays manual because the AI gate rejects it."""
        v: ViolationDict = {"rule_id": "M001", "resolved_fqcn": "ansible.builtin.apt"}
        assert classify_violation(v) == RemediationClass.MANUAL_REVIEW

    def test_partition_play_scope_to_tier3(self) -> None:
        """Verifies play-scoped violations route to tier3 via scope metadata."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "L042", "scope": RuleScope.PLAY},
            {"rule_id": "M010", "scope": "play"},
            {"rule_id": "R108", "scope": RuleScope.PLAY},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t1) == 0
        assert len(t2) == 0
        assert len(t3) == 3
        for v in t3:
            assert v["remediation_resolution"] == RemediationResolution.MANUAL

    def test_partition_role_scope_to_tier3(self) -> None:
        """Verifies role-scoped violations route to tier3."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "L027", "scope": RuleScope.ROLE},
            {"rule_id": "L052", "scope": "role"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t3) == 2

    def test_unresolved_fqcn_findings_route_to_tier3(self) -> None:
        """Verifies unresolved FQCN findings stay manual instead of going to AI."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "L026", "scope": RuleScope.TASK},
            {"rule_id": "L026", "scope": "task"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert t1 == []
        assert t2 == []
        assert len(t3) == 2
        for v in t3:
            assert v["remediation_resolution"] == RemediationResolution.MANUAL

    def test_targeted_fqcn_without_registered_transform_routes_to_tier3(self) -> None:
        """A canonical target alone must not send an unregistered rule to AI."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "M048", "scope": RuleScope.TASK, "resolved_fqcn": "ansible.builtin.copy"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert t1 == []
        assert t2 == []
        assert t3 == violations
        assert t3[0]["remediation_resolution"] == RemediationResolution.MANUAL

    def test_partition_block_scope_to_tier2(self) -> None:
        """Verifies block-scoped violations are AI-proposable."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "BLOCK001", "scope": RuleScope.BLOCK},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t2) == 1

    def test_partition_cross_file_rules_still_tier3(self) -> None:
        """Verifies cross-file and data-flow rules route to tier3."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "R111", "scope": RuleScope.TASK},
            {"rule_id": "R112", "scope": "task"},
            {"rule_id": "L006", "scope": RuleScope.TASK},
            {"rule_id": "L080", "scope": "task"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t1) == 0
        assert len(t2) == 0
        assert len(t3) == 4
        for v in t3:
            assert v["remediation_resolution"] == RemediationResolution.NEEDS_CROSS_FILE

    def test_legacy_register_preserves_context_aware_transform(self) -> None:
        """Legacy register() routes three-argument transforms to context path."""
        reg = TransformRegistry()

        def context_transform(
            task: CommentedMap,
            violation: ViolationDict,
            context: object | None = None,
        ) -> bool:
            del task, violation, context
            return False

        reg.register("L025", node=context_transform)
        assert reg.is_context_transform("L025") is True
        assert reg.get_node_transform("L025") is context_transform

    def test_cross_file_rules_beat_registry(self) -> None:
        """Verifies L006/L080 stay Tier 3 even if a transform is registered."""
        reg = TransformRegistry()
        reg.register_node("L006", lambda t, v: False)
        reg.register_node("L080", lambda t, v: False)
        violations: list[ViolationDict] = [
            {"rule_id": "L006", "scope": RuleScope.TASK},
            {"rule_id": "L080", "scope": "task"},
        ]
        assert is_finding_resolvable(violations[0], reg) is False
        assert is_finding_resolvable(violations[1], reg) is False
        t1, t2, t3 = partition_violations(violations, reg)
        assert t1 == []
        assert t2 == []
        assert len(t3) == 2
        for v in t3:
            assert v["remediation_resolution"] == RemediationResolution.NEEDS_CROSS_FILE

    def test_classify_data_flow_rules_manual_review(self) -> None:
        """Verifies L006/L080 classify as manual-review despite task scope."""
        assert classify_violation({"rule_id": "L006", "scope": RuleScope.TASK}) == RemediationClass.MANUAL_REVIEW
        assert classify_violation({"rule_id": "L080", "scope": "task"}) == RemediationClass.MANUAL_REVIEW

    def test_partition_missing_scope_defaults_to_task(self) -> None:
        """Verifies violations without scope default to task (AI proposable)."""
        reg = TransformRegistry()
        violations: list[ViolationDict] = [
            {"rule_id": "L999"},
        ]
        t1, t2, t3 = partition_violations(violations, reg)
        assert len(t2) == 1

    def test_classify_play_scope_manual_review(self) -> None:
        """Verifies play-scoped violations classify as manual-review."""
        assert classify_violation({"rule_id": "L042", "scope": RuleScope.PLAY}) == RemediationClass.MANUAL_REVIEW

    def test_classify_collection_scope_manual_review(self) -> None:
        """Verifies collection-scoped violations classify as manual-review."""
        assert classify_violation({"rule_id": "L037", "scope": RuleScope.COLLECTION}) == RemediationClass.MANUAL_REVIEW

    def test_classify_unresolved_fqcn_manual_review(self) -> None:
        """Verifies unresolved FQCN findings classify as manual review."""
        assert classify_violation({"rule_id": "L026", "scope": RuleScope.TASK}) == RemediationClass.MANUAL_REVIEW


class TestDefaultRegistry:
    """Tests for build_default_registry rule coverage."""

    def test_build_default_registry(self) -> None:
        """Verifies default registry contains expected rule IDs and count."""
        reg = build_default_registry()
        for rule_id in (
            "L002",
            "L005",
            "L026",
            "L007",
            "L008",
            "L009",
            "L010",
            "L011",
            "L012",
            "L013",
            "L015",
            "L018",
            "L020",
            "L021",
            "L022",
            "L025",
            "L043",
            "L046",
            "L047",
            "L084",
            "M001",
            "M003",
            "M006",
            "M008",
            "M009",
        ):
            assert rule_id in reg, f"{rule_id} missing from default registry"
        assert len(reg) == 27


class TestL010IgnoreErrors:
    """Tests for fix_ignore_errors L010 transform."""

    def test_removes_redundant_ignore_errors_when_failed_when_false(self) -> None:
        """Verifies ignore_errors is removed when failed_when is already false."""
        content = textwrap.dedent("""\
        - name: Best effort
          ansible.builtin.command: whoami
          ignore_errors: true
          failed_when: false
        """)
        result = _apply_node(fix_ignore_errors, content, {"rule_id": "L010", "line": 1})
        assert result.applied is True
        assert "ignore_errors" not in result.content
        assert "failed_when: false" in result.content

    def test_no_change_without_explicit_failed_when_false(self) -> None:
        """Verifies no failed_when is invented when ignore_errors is set."""
        content = textwrap.dedent("""\
        - name: Best effort
          ansible.builtin.command: whoami
          ignore_errors: true
        """)
        result = _apply_node(fix_ignore_errors, content, {"rule_id": "L010", "line": 1})
        assert result.applied is False
        assert "ignore_errors: true" in result.content
        assert "failed_when" not in result.content

    def test_no_change_with_existing_failed_when_condition(self) -> None:
        """Verifies existing failed_when conditions keep ignore_errors behavior."""
        content = textwrap.dedent("""\
        - name: Best effort
          ansible.builtin.command: whoami
          ignore_errors: true
          failed_when: result.rc == 2
        """)
        result = _apply_node(fix_ignore_errors, content, {"rule_id": "L010", "line": 1})
        assert result.applied is False
        assert "ignore_errors: true" in result.content


class TestL021MissingMode:
    """Tests for fix_missing_mode L021 transform."""

    def test_adds_mode_to_file_module(self) -> None:
        """Verifies adds mode 0644 to copy module without mode."""
        content = textwrap.dedent("""\
        - name: Copy a file
          ansible.builtin.copy:
            src: /tmp/foo
            dest: /tmp/bar
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is True
        assert "mode:" in result.content
        assert "0644" in result.content

    def test_no_change_when_mode_present(self) -> None:
        """Verifies no change when mode already set."""
        content = textwrap.dedent("""\
        - name: Copy a file
          ansible.builtin.copy:
            src: /tmp/foo
            dest: /tmp/bar
            mode: "0755"
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False

    def test_no_change_for_non_file_module(self) -> None:
        """Verifies no change for command module."""
        content = textwrap.dedent("""\
        - name: Run command
          ansible.builtin.command: echo hello
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Template it
          ansible.builtin.template:
            src: foo.j2
            dest: /etc/foo.conf
        """)
        r1 = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert r1.applied is True
        r2 = _apply_node(fix_missing_mode, r1.content, {"rule_id": "L021", "line": 1})
        assert r2.applied is False

    def test_no_change_for_directory_task(self) -> None:
        """Verifies directory tasks do not receive file mode 0644."""
        content = textwrap.dedent("""\
        - name: Create directory
          ansible.builtin.file:
            path: /srv/app
            state: directory
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_freeform_directory_task(self) -> None:
        """Verifies free-form state=directory tasks are also skipped."""
        content = textwrap.dedent("""\
        - name: Create directory
          ansible.builtin.file: path=/srv/app state=directory
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_task_level_directory_state(self) -> None:
        """Verifies task-level state=directory is detected."""
        content = textwrap.dedent("""\
        - name: Create directory
          ansible.builtin.file: path=/srv/app
          state: directory
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_templated_state(self) -> None:
        """Verifies templated state that could be directory is skipped."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file:
            path: /srv/{{ item.name }}
            state: "{{ item.state }}"
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_templated_state_with_jinja_comment(self) -> None:
        """Verifies Jinja comments cannot hide a templated directory state."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file:
            path: /srv/app
            state: "direc{# note #}tory"
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_freeform_jinja_comment_state(self) -> None:
        """Verifies free-form Jinja comments cannot hide a templated state."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file: path=/srv/app state=direc{# note #}tory
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_file_module_without_state(self) -> None:
        """Verifies generic file tasks with omitted state are skipped."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file:
            path: /srv/app
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_file_module_with_recurse(self) -> None:
        """Verifies recursive file tasks are skipped."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file:
            path: /srv/app
            recurse: true
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_file_module_file_state(self) -> None:
        """Verifies state: file is skipped because it follows symlink targets."""
        content = textwrap.dedent("""\
        - name: Manage file
          ansible.builtin.file:
            path: /etc/foo
            state: file
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_touch_state(self) -> None:
        """Verifies touch state may target a directory and is skipped."""
        content = textwrap.dedent("""\
        - name: Touch path
          ansible.builtin.file:
            path: /srv/app
            state: touch
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_null_state(self) -> None:
        """Verifies an explicit null state is treated as uncertain."""
        content = textwrap.dedent("""\
        - name: Manage path
          ansible.builtin.file:
            path: /srv/app
            state: null
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_freeform_missing_mode(self) -> None:
        """Verifies free-form tasks are not given an invalid root mode key."""
        content = textwrap.dedent("""\
        - name: Copy file
          ansible.builtin.copy: src=/tmp/foo dest=/tmp/bar
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_null_module_args(self) -> None:
        """Verifies tasks with no module mapping are skipped."""
        content = textwrap.dedent("""\
        - name: Copy file
          ansible.builtin.copy:
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    async def test_no_change_when_module_defaults_sets_mode(self) -> None:
        """Verifies play module_defaults mode is not overridden by 0644."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"ansible.builtin.copy": {"mode": "0600"}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.copy",
            yaml_lines=textwrap.dedent("""\
            - name: Copy secret
              ansible.builtin.copy:
                src: secret.key
                dest: /etc/app/secret.key
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_missing_mode, {"rule_id": "L021", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "mode:" not in task.yaml_lines

    def test_no_change_when_freeform_mode_present(self) -> None:
        """Verifies free-form mode= is not duplicated."""
        content = textwrap.dedent("""\
        - name: Copy file
          ansible.builtin.copy: src=/tmp/foo dest=/tmp/bar mode=0644
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False

    def test_no_change_when_args_mode_present(self) -> None:
        """Verifies args: mode is not duplicated."""
        content = textwrap.dedent("""\
        - name: Copy file
          ansible.builtin.copy: src=/tmp/foo dest=/tmp/bar
          args:
            mode: "0644"
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False

    def test_no_change_for_link_state(self) -> None:
        """Verifies symlink mode is not changed over its target."""
        content = textwrap.dedent("""\
        - name: Symlink
          ansible.builtin.file:
            src: /opt/app/bin
            dest: /usr/local/bin/app
            state: link
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    def test_no_change_for_unarchive(self) -> None:
        """Verifies unarchive is skipped because mode applies to directories too."""
        content = textwrap.dedent("""\
        - name: Extract archive
          ansible.builtin.unarchive:
            src: /tmp/app.tar.gz
            dest: /opt/app
        """)
        result = _apply_node(fix_missing_mode, content, {"rule_id": "L021", "line": 1})
        assert result.applied is False
        assert "mode:" not in result.content

    async def test_no_change_when_list_form_defaults_set_mode(self) -> None:
        """Verifies ordered-list play defaults reach the mode guard."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": [{"ansible.builtin.copy": {"mode": "0600"}}]},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.copy",
            yaml_lines=textwrap.dedent("""\
            - name: Copy secret
              ansible.builtin.copy:
                src: secret.key
                dest: /etc/app/secret.key
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_missing_mode, {"rule_id": "L021", "line": 1})
        assert applied is False
        assert task.yaml_lines is not None
        assert "mode:" not in task.yaml_lines

    async def test_unrelated_group_defaults_do_not_block_mode_fix(self) -> None:
        """Verifies group/aws defaults do not match a built-in copy task."""
        from apme_engine.graph.content_graph import (  # noqa: PLC0415
            ContentGraph,
            ContentNode,
            EdgeType,
            NodeIdentity,
            NodeType,
        )

        graph = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            options={"module_defaults": {"group/aws": {"mode": "0600"}}},
            yaml_lines="- hosts: all\n  tasks: []\n",
        )
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            module="ansible.builtin.copy",
            yaml_lines=textwrap.dedent("""\
            - name: Copy secret
              ansible.builtin.copy:
                src: secret.key
                dest: /etc/app/secret.key
            """),
        )
        graph.add_node(play)
        graph.add_node(task)
        graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
        applied = await graph.apply_transform(task.node_id, fix_missing_mode, {"rule_id": "L021", "line": 1})
        assert applied is True
        assert task.yaml_lines is not None
        assert "0644" in task.yaml_lines

    def test_handles_invalid_yaml(self) -> None:
        """Verifies invalid YAML returns applied False without raising."""
        result = _apply_node(fix_missing_mode, "{{{{invalid", {"rule_id": "L021", "line": 1})
        assert result.applied is False


class TestL007ShellToCommand:
    """Tests for fix_shell_to_command L007 transform."""

    def test_replaces_shell_with_command(self) -> None:
        """Verifies shell replaced with command for simple command."""
        content = textwrap.dedent("""\
        - name: List files
          ansible.builtin.shell: ls -la /tmp
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.command" in result.content
        assert "ansible.builtin.shell" not in result.content

    def test_no_change_when_pipe_present(self) -> None:
        """Verifies no change when pipe in command."""
        content = textwrap.dedent("""\
        - name: Grep output
          ansible.builtin.shell: cat /tmp/log | grep error
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_for_echo_builtin(self) -> None:
        """Keep shell for echo, whose behavior can differ from command's echo."""
        content = textwrap.dedent("""\
        - name: Print with shell echo
          ansible.builtin.shell: echo -e hello
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_for_printf_builtin(self) -> None:
        """Keep shell for Bash printf's shell-only ``-v`` option."""
        content = textwrap.dedent("""\
        - name: Assign with printf
          ansible.builtin.shell: "printf -v RESULT '%s' hello"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_for_true_builtin(self) -> None:
        """Keep shell for true, which needs no external binary."""
        content = textwrap.dedent("""\
        - name: Run true
          ansible.builtin.shell: true
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False
        assert "ansible.builtin.shell" in result.content

    def test_no_change_for_false_builtin(self) -> None:
        """Keep shell for false, which needs no external binary."""
        content = textwrap.dedent("""\
        - name: Run false
          ansible.builtin.shell: false
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False
        assert "ansible.builtin.shell" in result.content

    def test_no_change_when_bash_append_assignment_is_used(self) -> None:
        """Keep shell for Bash's PATH+= assignment form."""
        content = textwrap.dedent("""\
        - name: Extend PATH for command
          ansible.builtin.shell: "PATH+=:/opt/bin printenv PATH"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_jinja_is_used_in_environment_assignment_name(self) -> None:
        """Retain shell when Jinja renders the name on an environment assignment."""
        content = textwrap.dedent("""\
        - name: Set a rendered environment variable
          ansible.builtin.shell: "{{ var_name }}=bar printenv FOO"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_for_shell_comment_in_raw_params(self) -> None:
        """Retain shell when raw parameters contain a shell comment."""
        content = textwrap.dedent("""\
        - name: Keep explanatory shell comment
          ansible.builtin.shell:
            _raw_params: "ls --color=auto # explanation"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_and_present(self) -> None:
        """Verifies no change when && in command."""
        content = textwrap.dedent("""\
        - name: Chain commands
          ansible.builtin.shell:
            cmd: mkdir /tmp/foo && touch /tmp/foo/bar
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_redirect_present(self) -> None:
        """Verifies no change when redirect in command."""
        content = textwrap.dedent("""\
        - name: Write output
          ansible.builtin.shell: echo hello > /tmp/out
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_for_command_module(self) -> None:
        """Verifies no change when already using command module."""
        content = textwrap.dedent("""\
        - name: Already command
          ansible.builtin.command: echo hello
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Simple command
          ansible.builtin.shell: whoami
        """)
        r1 = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert r1.applied is True
        r2 = _apply_node(fix_shell_to_command, r1.content, {"rule_id": "L007", "line": 1})
        assert r2.applied is False

    def test_dict_form_cmd(self) -> None:
        """Verifies shell with cmd dict form converted to command."""
        content = textwrap.dedent("""\
        - name: Simple command
          ansible.builtin.shell:
            cmd: whoami
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.command" in result.content

    def test_converts_argv_without_shell_features(self) -> None:
        """Verifies argv-only shell without pipes is converted to command."""
        content = textwrap.dedent("""\
        - name: Simple argv
          ansible.builtin.shell:
            argv:
              - whoami
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.command" in result.content

    def test_no_change_when_argv_has_pipe(self) -> None:
        """Verifies argv containing a pipe is not converted to command."""
        content = textwrap.dedent("""\
        - name: Piped argv
          ansible.builtin.shell:
            argv:
              - cat
              - /proc/meminfo
              - "|"
              - grep
              - MemTotal
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_command_uninspectable(self) -> None:
        """Verifies shell without cmd or argv is left unchanged."""
        content = textwrap.dedent("""\
        - name: Only chdir
          ansible.builtin.shell:
            chdir: /tmp
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_module_sets_executable(self) -> None:
        """Keep shell when its module mapping selects an interpreter."""
        content = textwrap.dedent("""\
        - name: Run with bash
          ansible.builtin.shell:
            cmd: whoami
            executable: /bin/bash
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_task_args_set_executable(self) -> None:
        """Keep shell when task-level args selects an interpreter."""
        content = textwrap.dedent("""\
        - name: Run with bash
          ansible.builtin.shell: whoami
          args:
            executable: /bin/bash
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_converts_when_pipe_is_jinja_filter(self) -> None:
        """Verifies Jinja |quote is not treated as a shell pipe."""
        content = textwrap.dedent("""\
        - name: Cat quoted path
          ansible.builtin.shell: "cat {{ myfile | quote }}"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.command" in result.content

    def test_no_change_when_background_ampersand(self) -> None:
        """Verifies standalone & is treated as a shell feature."""
        content = textwrap.dedent("""\
        - name: Background sleep
          ansible.builtin.shell:
            cmd: sleep 10 &
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_argv_has_ampersand(self) -> None:
        """Verifies argv containing & is not converted to command."""
        content = textwrap.dedent("""\
        - name: Background argv
          ansible.builtin.shell:
            argv:
              - sleep
              - "10"
              - "&"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_shell_variable(self) -> None:
        """Verifies $VAR expansion is treated as a shell feature."""
        content = textwrap.dedent("""\
        - name: Echo home
          ansible.builtin.shell: "echo $HOME"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_command_is_only_jinja(self) -> None:
        """Verifies a whole-command Jinja expression is not converted."""
        content = textwrap.dedent("""\
        - name: Dynamic command
          ansible.builtin.shell: "{{ command }}"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_jinja_command_has_trailing_tab(self) -> None:
        """Verifies Jinja plus trailing whitespace is still uninspectable."""
        content = '- name: Dynamic command\n  ansible.builtin.shell: "{{ command }}\t"\n'
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_no_change_when_jinja_has_dict_literal(self) -> None:
        """Verifies a Jinja dict literal is stripped, not treated as inspectable."""
        content = textwrap.dedent("""\
        - name: Dynamic mapping
          ansible.builtin.shell: "{{ {'k': 'v'} }}"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False

    def test_converts_when_jinja_dict_is_an_argument(self) -> None:
        """Verifies Jinja dict-plus-filter is stripped so cat remains convertible."""
        content = textwrap.dedent("""\
        - name: Cat quoted mapping
          ansible.builtin.shell: "cat {{ {'path': item} | quote }}"
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is True
        assert "ansible.builtin.command" in result.content

    def test_no_change_when_bracket_glob(self) -> None:
        """Verifies [ab] glob classes are treated as shell features."""
        content = textwrap.dedent("""\
        - name: Cat glob
          ansible.builtin.shell: cat /tmp/[ab].txt
        """)
        result = _apply_node(fix_shell_to_command, content, {"rule_id": "L007", "line": 1})
        assert result.applied is False


class TestFQCNTransform:
    """Tests for the shared fix_fqcn transform."""

    def test_rewrites_short_name_with_resolved_fqcn(self) -> None:
        """Verifies short module name replaced with resolved_fqcn from violation."""
        content = textwrap.dedent("""\
        - name: Debug message
          debug:
            msg: hello
        """)
        violation = cast(
            ViolationDict,
            {
                "rule_id": "M001",
                "line": 1,
                "resolved_fqcn": "ansible.builtin.debug",
                "original_module": "debug",
            },
        )
        result = _apply_node(fix_fqcn, content, violation)
        assert result.applied is True
        assert "ansible.builtin.debug" in result.content
        assert "\n  debug:" not in result.content

    def test_no_fix_without_resolved_fqcn(self) -> None:
        """Findings without a resolver target remain for manual review."""
        content = textwrap.dedent("""\
        - name: Copy file
          copy:
            src: /a
            dest: /b
        """)
        violation = cast(ViolationDict, {"rule_id": "M001", "line": 1})
        result = _apply_node(fix_fqcn, content, violation)
        assert result.applied is False

    def test_no_change_when_already_fqcn(self) -> None:
        """Verifies no change when module already FQCN."""
        content = textwrap.dedent("""\
        - name: Debug message
          ansible.builtin.debug:
            msg: hello
        """)
        violation = cast(ViolationDict, {"rule_id": "M001", "line": 1})
        result = _apply_node(fix_fqcn, content, violation)
        assert result.applied is False

    def test_no_change_for_unknown_short_name(self) -> None:
        """Verifies no change for unknown short module name."""
        content = textwrap.dedent("""\
        - name: Custom module
          my_custom_module:
            param: value
        """)
        violation = cast(ViolationDict, {"rule_id": "M001", "line": 1})
        result = _apply_node(fix_fqcn, content, violation)
        assert result.applied is False

    def test_idempotent(self) -> None:
        """Verifies second pass produces no change after first fix."""
        content = textwrap.dedent("""\
        - name: Install package
          yum:
            name: httpd
            state: present
        """)
        violation = cast(
            ViolationDict,
            {"rule_id": "M001", "line": 1, "resolved_fqcn": "ansible.builtin.yum"},
        )
        r1 = _apply_node(fix_fqcn, content, violation)
        assert r1.applied is True
        r2 = _apply_node(fix_fqcn, r1.content, violation)
        assert r2.applied is False

    def test_m003_redirect_uses_resolved_fqcn(self) -> None:
        """Verifies M003 uses resolved_fqcn for module redirect."""
        content = textwrap.dedent("""\
        - name: Install package
          yum:
            name: httpd
        """)
        violation = cast(
            ViolationDict,
            {
                "rule_id": "M003",
                "line": 1,
                "original_module": "yum",
                "resolved_fqcn": "ansible.builtin.dnf",
                "redirect_chain": ["ansible.builtin.yum", "ansible.builtin.dnf"],
            },
        )
        result = _apply_node(fix_fqcn, content, violation)
        assert result.applied is True
        assert "ansible.builtin.dnf" in result.content
