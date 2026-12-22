"""L061: unquoted YAML boolean spellings are reported and quoted strings are not."""

from pathlib import Path
from typing import cast

import pytest

from apme_engine.engine.models import ViolationDict, YAMLDict, YAMLValue
from apme_engine.graph.yaml_scalars import plain_boolean_spellings
from apme_engine.opa_client import opa_eval_unavailable_reason
from apme_engine.validators.base import ScanContext
from apme_engine.validators.opa import OpaValidator
from tests.rule_doc_harness import run_scan_playbook_yaml

# Mirrors the L061 intent fixture: triggers at lines 6 and 11, controls at
# lines 16 and 21.
PLAYBOOK = """\
---
- name: Check L061 intent
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: L061 trigger 1
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      no_log: yes
    - name: L061 trigger 2
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      no_log: False
    - name: L061 control 1
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      no_log: true
    - name: L061 control 2
      ansible.builtin.debug:
        msg: "yes"
        verbosity: 1
"""


def _bundle_dir() -> Path:
    """Return the built-in OPA bundle directory.

    Returns:
        Path to the OPA bundle.
    """
    import apme_engine.validators.opa as opa_pkg

    return Path(opa_pkg.__file__).parent / "bundle"


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def scan_context() -> ScanContext:
    """Scan the L061 fixture playbook once for all assertions.

    Returns:
        Scan context with the OPA hierarchy payload.
    """
    context = run_scan_playbook_yaml(PLAYBOOK, include_scandata=False)
    assert context.hierarchy_payload, "Fixture produced no scan hierarchy"
    return context


def _spellings_by_line(context: ScanContext) -> dict[int, list[YAMLDict]]:
    """Map task start line to its serialized boolean spellings.

    Args:
        context: Scan context with the OPA hierarchy payload.

    Returns:
        Mapping of line number to boolean spelling entries.
    """
    spellings: dict[int, list[YAMLDict]] = {}
    hierarchy = cast(list[YAMLDict], context.hierarchy_payload.get("hierarchy", []))
    for tree in hierarchy:
        nodes = cast(list[YAMLDict], tree.get("nodes", []))
        for node in nodes:
            if node.get("type") != "taskcall":
                continue
            line = node.get("line")
            if not (isinstance(line, list) and line and isinstance(line[0], int)):
                continue
            raw = node.get("boolean_spellings")
            spellings[line[0]] = cast(list[YAMLDict], raw) if isinstance(raw, list) else []
    return spellings


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def l061_violations(scan_context: ScanContext) -> list[ViolationDict]:
    """Return L061 findings for the fixture.

    Args:
        scan_context: Scan context with the OPA hierarchy payload.

    Returns:
        L061 violations from the OPA validator.
    """
    if reason := opa_eval_unavailable_reason(_bundle_dir()):
        pytest.skip(f"OPA runtime unavailable: {reason}")
    violations = OpaValidator(str(_bundle_dir())).run(scan_context)
    return [v for v in violations if v.get("rule_id") == "L061"]


def _violation_line(violation: ViolationDict) -> int:
    """Return a violation's integer source line.

    Args:
        violation: Violation produced by the OPA validator.

    Returns:
        The reported line number.
    """
    line = violation.get("line")
    assert isinstance(line, int), f"L061 violation has no integer line: {violation}"
    return line


def test_boolean_spellings_reach_policy_payload(scan_context: ScanContext) -> None:
    """Unquoted spellings survive as text while quoted strings stay out.

    Args:
        scan_context: Scan context with the OPA hierarchy payload.
    """
    by_line = _spellings_by_line(scan_context)
    assert [(e["key"], e["value"]) for e in by_line[6]] == [("no_log", "yes")]
    assert [(e["key"], e["value"]) for e in by_line[11]] == [("no_log", "False")]
    assert [(e["key"], e["value"]) for e in by_line[16]] == [("no_log", "true")]
    assert by_line[21] == []


def test_l061_reports_legacy_boolean_triggers(l061_violations: list[ViolationDict]) -> None:
    """Unquoted yes and mixed-case False are reported at task scope.

    Args:
        l061_violations: L061 findings for the fixture.
    """
    by_line = {_violation_line(v): v for v in l061_violations}
    assert {6, 11} <= set(by_line)
    assert {v.get("scope") for v in l061_violations} == {"task"}
    assert {v.get("file") for v in l061_violations} == {"playbook.yml"}


def test_l061_leaves_canonical_and_quoted_controls(l061_violations: list[ViolationDict]) -> None:
    """Canonical booleans and quoted strings are not reported.

    Args:
        l061_violations: L061 findings for the fixture.
    """
    lines = {_violation_line(v) for v in l061_violations}
    assert {16, 21}.isdisjoint(lines)


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("yaml_text", "expected"),
    [
        ("no_log: yes\n", [("no_log", "yes", 1)]),
        ("no_log: False\n", [("no_log", "False", 1)]),
        ("no_log: true\n", [("no_log", "true", 1)]),
        ('msg: "yes"\n', []),
        ("debug:\n  msg: fixture\n  no_log: Off\n", [("no_log", "Off", 3)]),
        ("when: [yes, true]\n", [("when", "yes", 1), ("when", "true", 1)]),
        ("- name: task\n  no_log: on\n", [("no_log", "on", 2)]),
        ("not: [valid\n", []),
        ("", []),
    ],
)
def test_plain_boolean_spellings_extraction(yaml_text: str, expected: list[tuple[str, str, int]]) -> None:
    """Only unquoted boolean scalars are extracted, with key and line.

    Args:
        yaml_text: Raw YAML fragment.
        expected: Expected (key, value, line) tuples.
    """
    entries = plain_boolean_spellings(yaml_text)
    assert [(e["key"], e["value"], e["line"]) for e in entries] == expected


def test_plain_boolean_spellings_are_json_values() -> None:
    """Extracted entries stay plain JSON-compatible values."""
    entries = plain_boolean_spellings("no_log: yes\n")
    assert entries
    for entry in entries:
        for value in entry.values():
            assert isinstance(value, str | int)


def test_plain_boolean_spellings_entry_type() -> None:
    """The extractor returns mapping entries for YAML consumers."""
    entries: list[YAMLDict] = plain_boolean_spellings("no_log: yes\n")
    assert cast(YAMLValue, entries) == [{"key": "no_log", "value": "yes", "line": 1}]
