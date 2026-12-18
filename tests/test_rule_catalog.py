"""Unit tests for ADR-041 rule catalog, Engine rule config helpers, and Gateway registration."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from packaging.specifiers import SpecifierSet
from sqlalchemy import text

from apme.v1 import common_pb2, engine_pb2, reporting_pb2
from apme_engine.daemon.engine_scan import _apply_rule_configs
from apme_engine.daemon.engine_server import _validate_rule_configs
from apme_engine.engine.models import ViolationDict
from apme_engine.rule_catalog import (
    _category_from_rule_id,
    _collect_gitleaks_rules,
    _index_rule_doc_files,
    _load_rule_guidance_map,
    _parse_frontmatter,
    _strip_quotes,
    collect_all_rules,
    get_rule_documentation,
    get_rule_guidance,
    list_rules_with_guidance,
)
from apme_gateway import db as gateway_db
from apme_gateway.api.router import _to_rule_detail, _to_rule_list_item
from apme_gateway.app import create_app
from apme_gateway.db import get_session
from apme_gateway.db import queries as q
from apme_gateway.db.migrations import _migrate_rules_table
from apme_gateway.grpc_reporting.servicer import ReportingServicer


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("rule_id", "expected_category"),
    [
        ("A001", "aap"),
        ("L001", "lint"),
        ("M002", "modernize"),
        ("R101", "risk"),
        ("P001", "policy"),
        ("SEC:generic-api-key", "secrets"),
        ("R901", "risk"),
        ("X999-unknown", "unknown"),
    ],
)
def test_category_from_rule_id(rule_id: str, expected_category: str) -> None:
    """``_category_from_rule_id`` maps ADR-008 prefixes to catalog categories.

    Args:
        rule_id: Sample rule identifier under test.
        expected_category: Expected category label from the catalog.

    Returns:
        None: Assert-only test.
    """
    got = _category_from_rule_id(rule_id)
    assert got == expected_category, f"expected category {expected_category!r} for {rule_id!r}, got {got!r}"


def test_collect_all_rules_non_empty_and_fields() -> None:
    """``collect_all_rules`` returns a sorted list with required metadata per entry.

    Returns:
        None: Assert-only test.
    """
    rules = collect_all_rules()
    assert len(rules) > 0, "expected built-in catalog to contain at least one rule"
    for d in rules:
        assert d.rule_id, "each RuleDefinition must have a non-empty rule_id"
        assert d.category, "each RuleDefinition must have a non-empty category"
        assert d.source, "each RuleDefinition must have a non-empty source"
        assert d.default_severity != common_pb2.SEVERITY_UNSPECIFIED, (
            f"rule {d.rule_id!r} must have a resolved default_severity"
        )
    ids = [d.rule_id for d in rules]
    assert ids == sorted(ids), "collect_all_rules must return rules sorted by rule_id"


def test_collect_all_rules_registers_disabled_by_default_audit_rules() -> None:
    """Disabled-by-default audit rules in the catalog have ``enabled=False`` for ADR-041 opt-in."""
    from apme_engine.graph.scanner import DISABLED_BY_DEFAULT_GRAPH_RULE_IDS

    rules = collect_all_rules()
    by_id = {r.rule_id: r for r in rules}
    assert {"R402", "R404"} <= DISABLED_BY_DEFAULT_GRAPH_RULE_IDS
    assert set(DISABLED_BY_DEFAULT_GRAPH_RULE_IDS) <= set(by_id)
    for rule_id in sorted(DISABLED_BY_DEFAULT_GRAPH_RULE_IDS):
        assert by_id[rule_id].enabled is False, f"{rule_id} must remain disabled by default in catalog"
        assert by_id[rule_id].source == "native"


def test_collect_all_rules_registers_delegated_policy_aliases() -> None:
    """Delegated P001-P004 aliases remain visible and disabled in the catalog."""
    delegated_ids = {"P001", "P002", "P003", "P004"}
    by_id = {rule.rule_id: rule for rule in collect_all_rules() if rule.rule_id in delegated_ids}

    assert delegated_ids <= by_id.keys()
    for rule_id in sorted(delegated_ids):
        assert by_id[rule_id].source == "ansible"
        assert by_id[rule_id].enabled is False


def test_collect_gitleaks_rules_sec_placeholder_critical() -> None:
    """Gitleaks contributes a single ``SEC:*`` placeholder with critical severity.

    Returns:
        None: Assert-only test.
    """
    defs = _collect_gitleaks_rules()
    assert len(defs) == 1, "gitleaks catalog must expose exactly one placeholder rule"
    r = defs[0]
    assert r.rule_id == "SEC:*", "gitleaks placeholder rule_id must be SEC:*"
    assert r.default_severity == common_pb2.SEVERITY_CRITICAL, "gitleaks placeholder must use CRITICAL default severity"
    assert r.category == "secrets", "gitleaks rules must be categorized as secrets"
    assert r.source == "gitleaks", "gitleaks placeholder source must be gitleaks"


def test_m_rules_have_ansible_core_version() -> None:
    """M-series rules in the catalog carry ``ansible_core_version`` metadata (ADR-057).

    Returns:
        None: Assert-only test.
    """
    rules = collect_all_rules()
    m_rules = [r for r in rules if r.rule_id.startswith("M")]
    assert len(m_rules) > 0, "catalog should contain at least one M-rule"
    for r in m_rules:
        assert r.ansible_core_version, f"M-rule {r.rule_id!r} must have ansible_core_version set"
        try:
            parsed = SpecifierSet(r.ansible_core_version)
        except Exception as exc:
            pytest.fail(f"M-rule {r.rule_id!r} has invalid PEP 440 specifier {r.ansible_core_version!r}: {exc}")
        assert len(parsed) > 0, f"M-rule {r.rule_id!r} specifier must be non-empty, got {r.ansible_core_version!r}"


def test_non_m_rules_have_empty_ansible_core_version() -> None:
    """Non-M rules should have empty ``ansible_core_version`` (version-agnostic).

    Returns:
        None: Assert-only test.
    """
    rules = collect_all_rules()
    non_m = [r for r in rules if not r.rule_id.startswith("M")]
    assert len(non_m) > 0, "catalog should contain non-M rules"
    for r in non_m:
        assert r.ansible_core_version == "", f"non-M rule {r.rule_id!r} should have empty ansible_core_version"


def test_apply_rule_configs_filters_disabled_rule() -> None:
    """Violations for disabled ``RuleConfig`` entries are dropped.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [
        {"rule_id": "L001", "severity": "error"},
        {"rule_id": "L002", "severity": "medium"},
    ]
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=False, severity=common_pb2.SEVERITY_ERROR),
        engine_pb2.RuleConfig(rule_id="L002", enabled=True),
    ]
    out = _apply_rule_configs(violations, configs)
    assert len(out) == 1, "disabled rule violation should be removed"
    assert out[0]["rule_id"] == "L002", "only the enabled rule's violation should remain"


def test_apply_rule_configs_severity_override() -> None:
    """When ``RuleConfig.severity`` is set, the violation severity label is replaced.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [{"rule_id": "L001", "severity": "medium"}]
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True, severity=common_pb2.SEVERITY_HIGH),
    ]
    out = _apply_rule_configs(violations, configs)
    assert len(out) == 1, "single violation should remain"
    assert out[0]["severity"] == "high", "severity should be overridden to high"


def test_apply_rule_configs_enforced_flag() -> None:
    """``RuleConfig.enforced`` attaches ``_enforced`` on the violation dict.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [{"rule_id": "L001", "severity": "error"}]
    configs: list[object] = [engine_pb2.RuleConfig(rule_id="L001", enabled=True, enforced=True)]
    out = _apply_rule_configs(violations, configs)
    assert len(out) == 1, "violation should pass through when enabled"
    assert out[0].get("_enforced") is True, "enforced=True must set _enforced metadata"


def test_apply_rule_configs_sec_family_disables_concrete_findings() -> None:
    """A ``SEC:*`` family config applies to concrete ``SEC:<id>`` findings.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [
        {"rule_id": "SEC:aws-access-key-id", "severity": "critical"},
        {"rule_id": "L001", "severity": "low"},
    ]
    configs: list[object] = [engine_pb2.RuleConfig(rule_id="SEC:*", enabled=False)]
    out = _apply_rule_configs(violations, configs)
    assert [v["rule_id"] for v in out] == ["L001"]


def test_apply_rule_configs_sec_family_severity_and_enforced() -> None:
    """A ``SEC:*`` family config overrides severity and enforced on findings.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [{"rule_id": "SEC:generic-api-key", "severity": "low"}]
    configs: list[object] = [
        engine_pb2.RuleConfig(
            rule_id="SEC:*",
            enabled=True,
            severity=common_pb2.SEVERITY_HIGH,
            enforced=True,
        ),
    ]
    out = _apply_rule_configs(violations, configs)
    assert len(out) == 1
    assert out[0]["severity"] == "high"
    assert out[0].get("_enforced") is True


def test_apply_rule_configs_exact_id_precedes_sec_family() -> None:
    """An exact ``SEC:<id>`` config overrides the ``SEC:*`` family entry.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [
        {"rule_id": "SEC:generic-api-key", "severity": "low"},
        {"rule_id": "SEC:aws-access-key-id", "severity": "low"},
    ]
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="SEC:*", enabled=True, severity=common_pb2.SEVERITY_HIGH),
        engine_pb2.RuleConfig(rule_id="SEC:generic-api-key", enabled=False),
    ]
    out = _apply_rule_configs(violations, configs)
    assert [v["rule_id"] for v in out] == ["SEC:aws-access-key-id"]
    assert out[0]["severity"] == "high"


def test_apply_rule_configs_ignores_unvalidated_wildcards() -> None:
    """Only validated family placeholders match while unknown wildcards do not.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [
        {"rule_id": "L026", "severity": "low"},
        {"rule_id": "SEC:aws-access-key-id", "severity": "critical"},
    ]
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L0*", enabled=False),
        engine_pb2.RuleConfig(
            rule_id="SEC:*",
            enabled=True,
            severity=common_pb2.SEVERITY_HIGH,
            enforced=True,
        ),
    ]
    out = _apply_rule_configs(violations, configs)
    assert [v["rule_id"] for v in out] == ["L026", "SEC:aws-access-key-id"]
    assert out[0]["severity"] == "low"
    assert out[1]["severity"] == "high"
    assert out[1].get("_enforced") is True


def test_validate_rule_configs_accepts_concrete_sec_with_family_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A concrete SEC:<id> config is known when the SEC:* placeholder is known.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"SEC:*", "L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="SEC:generic-api-key", enabled=False),
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, _missing, divergent = _validate_rule_configs(configs)
    assert unknown == []
    assert divergent == []


def test_validate_rule_configs_complete_requires_sec_family_placeholder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A concrete SEC:<id> config does not cover the known SEC:* family in complete audit.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"SEC:*", "L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="SEC:generic-api-key", enabled=True),
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == []
    assert missing == ["SEC:*"]
    assert divergent == []


def test_validate_rule_configs_complete_accepts_family_with_exact_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The family placeholder plus exact override covers the complete catalog.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"SEC:*", "L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="SEC:*", enabled=True),
        engine_pb2.RuleConfig(rule_id="SEC:generic-api-key", enabled=False),
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == []
    assert missing == []
    assert divergent == []


def test_validate_rule_configs_rejects_malformed_sec_family_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed SEC:* family IDs are unknown while concrete IDs remain valid.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"SEC:*", "L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="SEC:*foo", enabled=True),
        engine_pb2.RuleConfig(rule_id="SEC:", enabled=True),
        engine_pb2.RuleConfig(rule_id="SEC:generic-api-key", enabled=True),
        engine_pb2.RuleConfig(rule_id="SEC:*", enabled=True),
    ]
    unknown, _missing, divergent = _validate_rule_configs(configs)
    assert unknown == ["SEC:*foo", "SEC:"]
    assert divergent == []


def test_apply_rule_configs_empty_configs_returns_same_list() -> None:
    """An empty ``rule_configs`` list must leave violations untouched.

    Returns:
        None: Assert-only test.
    """
    violations: list[ViolationDict] = [{"rule_id": "L001", "severity": "low"}]
    out = _apply_rule_configs(violations, [])
    assert out is violations, "empty rule_configs should return the original list instance"


def test_validate_rule_configs_unknown_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown rule IDs in configs are collected and returned.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001", "M001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
        engine_pb2.RuleConfig(rule_id="NOT_A_RULE", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs)
    assert unknown == ["NOT_A_RULE"], "unknown rule_id must be reported"
    assert divergent == [], "no conflicting repeats"
    assert missing == [], "partial mode should not report missing"


def test_validate_rule_configs_known_ids_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Configs referencing only known rule IDs produce an empty error list.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001", "P010"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
        engine_pb2.RuleConfig(rule_id="P010", enabled=False),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs)
    assert unknown == [], "all rule IDs are known; no errors expected"
    assert divergent == [], "no conflicting repeats"
    assert missing == [], "all known IDs covered; no missing expected"


def test_validate_rule_configs_empty_known_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the known-id set is empty, validation is a no-op (no errors).

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr("apme_engine.daemon.engine_server._known_rule_ids", set())
    configs: list[object] = [engine_pb2.RuleConfig(rule_id="ANYTHING", enabled=True)]
    unknown, missing, divergent = _validate_rule_configs(configs)
    assert unknown == [], "empty known set must skip validation"
    assert divergent == [], "no conflicting repeats"
    assert missing == [], "empty known set must skip validation"


def test_validate_rule_configs_complete_detects_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bidirectional audit reports rules the Engine knows but the config omits.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001", "L002", "M001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == [], "L001 is known; no unknowns"
    assert missing == ["L002", "M001"], "L002 and M001 are known but absent from config"


def test_validate_rule_configs_complete_all_covered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bidirectional audit passes when config covers all known rules exactly.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001", "M001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
        engine_pb2.RuleConfig(rule_id="M001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == [], "all config IDs are known"
    assert divergent == [], "no conflicting repeats"
    assert missing == [], "all known IDs are covered"


def test_validate_rule_configs_complete_both_directions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bidirectional audit detects both unknown and missing simultaneously.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001", "L002"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
        engine_pb2.RuleConfig(rule_id="X999", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == ["X999"], "X999 is not known to the Engine"
    assert missing == ["L002"], "L002 is known but absent from config"


def test_validate_rule_configs_divergent_flags_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One normalized ID with conflicting flags is reported as divergent.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="native:L001", enabled=False),
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == [], "both IDs are known"
    assert missing == [], "L001 is covered"
    assert divergent == ["L001"], "conflicting enabled flags must be reported"


def test_validate_rule_configs_identical_repeat_not_divergent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identical repeats (same flags) warn but are not divergent.

    Args:
        monkeypatch: Pytest monkeypatch fixture.

    Returns:
        None: Assert-only test.
    """
    monkeypatch.setattr(
        "apme_engine.daemon.engine_server._known_rule_ids",
        {"L001"},
    )
    configs: list[object] = [
        engine_pb2.RuleConfig(rule_id="native:L001", enabled=True),
        engine_pb2.RuleConfig(rule_id="L001", enabled=True),
    ]
    unknown, missing, divergent = _validate_rule_configs(configs, complete=True)
    assert unknown == []
    assert missing == []
    assert divergent == [], "same flags resolve identically; warn-only is enough"


class TestGetRuleGuidance:
    """Tests for the public ``get_rule_guidance`` / ``list_rules_with_guidance`` API."""

    def setup_method(self) -> None:
        """Clear the guidance cache before each test.

        Returns:
            None.
        """
        _load_rule_guidance_map.cache_clear()

    def teardown_method(self) -> None:
        """Clear the guidance cache after each test to avoid cross-test leakage.

        Returns:
            None.
        """
        _load_rule_guidance_map.cache_clear()

    def test_get_rule_guidance_known_rule(self) -> None:
        """``get_rule_guidance`` returns non-empty text for a rule with ``ai_prompt``.

        Returns:
            None: Assert-only test.
        """
        guidance = get_rule_guidance("R114")
        assert guidance is not None, "R114 defines an ai_prompt and must return guidance"
        assert "noqa" in guidance.lower(), "R114 guidance should mention the noqa exemption workflow"

    def test_get_rule_guidance_unknown_rule_returns_none(self) -> None:
        """``get_rule_guidance`` returns ``None`` for a rule with no guidance defined.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_guidance("R9999-does-not-exist") is None

    def test_get_rule_guidance_strips_validator_prefix(self) -> None:
        """A ``validator:RULE_ID`` prefixed form resolves to the same guidance.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_guidance("native:R114") == get_rule_guidance("R114")

    def test_list_rules_with_guidance_sorted_and_contains_r114(self) -> None:
        """``list_rules_with_guidance`` returns a sorted list including R114.

        Returns:
            None: Assert-only test.
        """
        rule_ids = list_rules_with_guidance()
        assert rule_ids == sorted(rule_ids), "rule IDs must be sorted"
        assert "R114" in rule_ids, "R114 defines ai_prompt and must be listed"

    def test_get_rule_guidance_preserves_sec_wildcard_id(self) -> None:
        """A colon-bearing ``SEC:*`` rule ID must not be mangled by prefix stripping.

        ``SEC:*`` has no doc frontmatter (Gitleaks is a dynamic external
        binary, see ``_collect_gitleaks_rules``), so this must resolve to
        ``None`` rather than being corrupted into looking up ``"*"``.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_guidance("SEC:*") is None

    def test_get_rule_guidance_preserves_concrete_sec_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A concrete ``SEC:<id>`` rule ID keeps its colon intact for lookup.

        Naively splitting on the last ``:`` would turn
        ``SEC:generic-api-key`` into ``generic-api-key`` before lookup,
        which can never match a real rule_id. Guard against that
        regression with a patched guidance map so the assertion can only
        pass if the full, colon-bearing ID is preserved through
        canonicalization and used as the lookup key—comparing against the
        real (empty) map would be vacuous, since both sides could be
        ``None``.

        Args:
            monkeypatch: Pytest monkeypatch fixture.

        Returns:
            None: Assert-only test.
        """
        monkeypatch.setattr(
            "apme_engine.rule_catalog._load_rule_guidance_map",
            lambda: {"SEC:generic-api-key": "guidance"},
        )
        assert get_rule_guidance("SEC:generic-api-key") == "guidance"


class TestGetRuleDocumentation:
    """Tests for the public ``get_rule_documentation`` full-docs API."""

    def setup_method(self) -> None:
        """Clear the doc-file index cache before each test.

        Returns:
            None.
        """
        _index_rule_doc_files.cache_clear()

    def teardown_method(self) -> None:
        """Clear the doc-file index cache after each test.

        Returns:
            None.
        """
        _index_rule_doc_files.cache_clear()

    def test_get_rule_documentation_strips_frontmatter(self) -> None:
        """``get_rule_documentation`` returns the markdown body without the frontmatter block.

        Returns:
            None: Assert-only test.
        """
        doc = get_rule_documentation("R114")
        assert doc is not None, "R114 has a doc file and must return content"
        assert not doc.startswith("---"), "frontmatter delimiter must be stripped"
        assert "ai_prompt" not in doc, "frontmatter fields must not leak into the doc body"
        assert "## File change (R114)" in doc, "doc body should retain the markdown heading"
        assert "### Example: pass" in doc, "doc body should retain worked examples"

    def test_get_rule_documentation_unknown_rule_returns_none(self) -> None:
        """``get_rule_documentation`` returns ``None`` when no doc file exists for the rule.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_documentation("R9999-does-not-exist") is None

    def test_get_rule_documentation_strips_validator_prefix(self) -> None:
        """A ``validator:RULE_ID`` prefixed form resolves to the same documentation.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_documentation("native:R114") == get_rule_documentation("R114")

    def test_get_rule_documentation_preserves_sec_wildcard_id(self) -> None:
        """``SEC:*`` must not be mangled into ``"*"`` before doc lookup.

        Returns:
            None: Assert-only test.
        """
        assert get_rule_documentation("SEC:*") is None

    def test_get_rule_documentation_resolves_quoted_rule_id(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A quoted ``rule_id: "T777"`` frontmatter value is indexed under the bare ID.

        Regression test: ``_index_rule_doc_files`` used the raw regex-based
        ``_parse_frontmatter`` output as the index key, while
        ``_parse_ai_prompt_map`` (used by ``get_rule_guidance``) unquotes
        via ``yaml.safe_load``. A quoted rule_id would therefore be indexed
        under ``'"T777"'`` instead of ``"T777"``, making
        ``get_rule_documentation("T777")`` incorrectly return ``None``.

        Args:
            tmp_path: Pytest temporary directory fixture.
            monkeypatch: Pytest monkeypatch fixture.

        Returns:
            None: Assert-only test.
        """
        rule_md = tmp_path / "T777_test.md"
        rule_md.write_text(
            '---\nrule_id: "T777"\ndescription: quoted rule id\n---\n# T777 body\n',
            encoding="utf-8",
        )
        monkeypatch.setattr("apme_engine.rule_catalog._GRAPH_RULES_DIR", tmp_path)
        monkeypatch.setattr("apme_engine.rule_catalog._OPA_BUNDLE_DIR", tmp_path / "does-not-exist-opa")
        monkeypatch.setattr("apme_engine.rule_catalog._ANSIBLE_RULES_DIR", tmp_path / "does-not-exist-ansible")
        doc = get_rule_documentation("T777")
        assert doc is not None, "quoted rule_id must still resolve under its bare form"
        assert "T777 body" in doc


class TestParseFrontmatterQuoting:
    """Tests for ``_strip_quotes`` and ``_parse_frontmatter`` quote normalization."""

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("raw", "expected"),
        [
            ('"R114"', "R114"),
            ("'R114'", "R114"),
            ("R114", "R114"),
            ('"unterminated', '"unterminated'),
            ("'mismatched\"", "'mismatched\""),
            ('""', ""),
        ],
    )
    def test_strip_quotes(self, raw: str, expected: str) -> None:
        """``_strip_quotes`` removes one matching pair of quotes, else passes through.

        Args:
            raw: Raw captured frontmatter value.
            expected: Expected normalized value.

        Returns:
            None: Assert-only test.
        """
        assert _strip_quotes(raw) == expected

    def test_parse_frontmatter_unquotes_rule_id(self, tmp_path: Path) -> None:
        """``_parse_frontmatter`` normalizes a quoted ``rule_id`` to its bare form.

        Args:
            tmp_path: Pytest temporary directory fixture.

        Returns:
            None: Assert-only test.
        """
        rule_md = tmp_path / "T778.md"
        rule_md.write_text('---\nrule_id: "T778"\n---\n', encoding="utf-8")
        fm = _parse_frontmatter(rule_md)
        assert fm["rule_id"] == "T778", "quoted rule_id must be unquoted, matching yaml.safe_load parsers"


def _grpc_context() -> AsyncMock:
    """Build an async mock gRPC servicer context.

    Returns:
        AsyncMock suitable as ``ServicerContext`` for gateway tests.
    """
    return AsyncMock()


def _sample_rule(rule_id: str, *, ansible_core_version: str = "") -> reporting_pb2.RuleDefinition:
    """Construct a minimal ``RuleDefinition`` for registration tests.

    Args:
        rule_id: Rule identifier.
        ansible_core_version: PEP 440 specifier for rule applicability.

    Returns:
        Populated ``RuleDefinition`` proto.
    """
    return reporting_pb2.RuleDefinition(
        rule_id=rule_id,
        default_severity=common_pb2.SEVERITY_MEDIUM,
        category="lint",
        source="native",
        description="test rule",
        scope=common_pb2.RULE_SCOPE_TASK,  # type: ignore[attr-defined]
        enabled=True,
        ansible_core_version=ansible_core_version,
    )


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_migrate_rules_table_adds_version_column_to_legacy_postgresql_catalog() -> None:
    """The PostgreSQL migration defaults pre-existing rows and is idempotent."""
    assert gateway_db._engine is not None
    async with gateway_db._engine.begin() as conn:
        await conn.execute(text("DROP TABLE rules CASCADE"))
        await conn.execute(text("CREATE TABLE rules (rule_id TEXT PRIMARY KEY)"))
        await conn.execute(text("INSERT INTO rules (rule_id) VALUES ('M001')"))

        await conn.run_sync(_migrate_rules_table)
        version = await conn.scalar(text("SELECT ansible_core_version FROM rules WHERE rule_id = 'M001'"))
        assert version == ""

        await conn.execute(text("UPDATE rules SET ansible_core_version = '>=2.19' WHERE rule_id = 'M001'"))
        await conn.run_sync(_migrate_rules_table)
        version = await conn.scalar(text("SELECT ansible_core_version FROM rules WHERE rule_id = 'M001'"))
        assert version == ">=2.19"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_register_rules_rejects_non_authority() -> None:
    """``RegisterRules`` with ``is_authority=False`` is rejected without persistence.

    Returns:
        None: Assert-only test.
    """
    servicer = ReportingServicer()
    req = reporting_pb2.RegisterRulesRequest(
        pod_id="pod-secondary",
        is_authority=False,
        rules=[_sample_rule("L001")],
    )
    resp = await servicer.RegisterRules(req, _grpc_context())
    assert resp.accepted is False, "non-authority registration must not be accepted"
    assert "not the rule authority" in resp.message.lower(), "message should explain rejection"

    async with get_session() as db:
        rows = await q.list_rules(db)
    assert len(rows) == 0, "rejected registration must not write rules"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_register_rules_adds_new_rules() -> None:
    """Authority ``RegisterRules`` inserts new catalog rows.

    Returns:
        None: Assert-only test.
    """
    servicer = ReportingServicer()
    req = reporting_pb2.RegisterRulesRequest(
        pod_id="pod-a",
        is_authority=True,
        rules=[_sample_rule("L010"), _sample_rule("L020")],
    )
    resp = await servicer.RegisterRules(req, _grpc_context())
    assert resp.accepted is True, "authority registration should succeed"
    assert resp.rules_added == 2, "both rules should be new"
    assert resp.rules_removed == 0, "first registration removes nothing"
    assert resp.rules_unchanged == 0, "no pre-existing rows to update"

    async with get_session() as db:
        rows = await q.list_rules(db)
    ids = {r.rule_id for r in rows}
    assert ids == {"L010", "L020"}, "database should contain exactly the registered rule IDs"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_rule_version_is_persisted_and_exposed_in_catalog_responses() -> None:
    """ADR-057 applicability metadata survives registration and both REST shapes."""
    servicer = ReportingServicer()
    req = reporting_pb2.RegisterRulesRequest(
        pod_id="pod-a",
        is_authority=True,
        rules=[_sample_rule("M001", ansible_core_version=">=2.19")],
    )
    response = await servicer.RegisterRules(req, _grpc_context())
    assert response.accepted is True

    async with get_session() as db:
        rows = await q.list_rules(db)
        assert len(rows) == 1
        rule = rows[0]
        assert rule.rule_id == "M001"
        assert rule.ansible_core_version == ">=2.19"
        assert _to_rule_list_item(rule).ansible_core_version == ">=2.19"
        assert _to_rule_detail(rule).ansible_core_version == ">=2.19"

    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        list_response = await client.get("/api/v1/rules")
        detail_response = await client.get("/api/v1/rules/M001")

    assert list_response.status_code == 200
    assert list_response.json()[0]["ansible_core_version"] == ">=2.19"
    assert detail_response.status_code == 200
    assert detail_response.json()["ansible_core_version"] == ">=2.19"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_rule_version_is_updated_during_reconciliation() -> None:
    """A later authority registration refreshes the persisted specifier."""
    servicer = ReportingServicer()
    context = _grpc_context()
    for specifier in (">=2.19", ">=2.20"):
        response = await servicer.RegisterRules(
            reporting_pb2.RegisterRulesRequest(
                pod_id="pod-a",
                is_authority=True,
                rules=[_sample_rule("M001", ansible_core_version=specifier)],
            ),
            context,
        )
        assert response.accepted is True

    async with get_session() as db:
        rows = await q.list_rules(db)
        assert len(rows) == 1
        rule = rows[0]
        assert rule.rule_id == "M001"
        assert rule.ansible_core_version == ">=2.20"


@pytest.mark.asyncio  # type: ignore[untyped-decorator]
@pytest.mark.usefixtures("gateway_db")  # type: ignore[untyped-decorator]
async def test_register_rules_reconcile_removes_absent_rules() -> None:
    """A second full registration drops rules missing from the incoming set.

    Returns:
        None: Assert-only test.
    """
    servicer = ReportingServicer()
    ctx = _grpc_context()
    first = reporting_pb2.RegisterRulesRequest(
        pod_id="pod-a",
        is_authority=True,
        rules=[_sample_rule("R-KEEP"), _sample_rule("R-DROP")],
    )
    r1 = await servicer.RegisterRules(first, ctx)
    assert r1.accepted is True, "initial registration should succeed"
    assert r1.rules_added == 2, "two new rules on first sync"

    second = reporting_pb2.RegisterRulesRequest(
        pod_id="pod-a",
        is_authority=True,
        rules=[_sample_rule("R-KEEP")],
    )
    r2 = await servicer.RegisterRules(second, ctx)
    assert r2.accepted is True, "reconciliation should succeed"
    assert r2.rules_removed == 1, "one rule absent from payload should be deleted"
    assert r2.rules_unchanged == 1, "remaining rule should count as unchanged/update"
    assert r2.rules_added == 0, "no new IDs in second payload"

    async with get_session() as db:
        rows = await q.list_rules(db)
    assert len(rows) == 1, "catalog should shrink to the single retained rule"
    assert rows[0].rule_id == "R-KEEP", "the retained rule must match the second payload"
