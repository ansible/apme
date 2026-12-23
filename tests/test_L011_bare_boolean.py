"""L011: bare boolean literals in when are reported at task scope with paired controls."""

from pathlib import Path
from typing import cast

import pytest

from apme_engine.engine.models import ViolationDict, YAMLDict, YAMLValue
from apme_engine.opa_client import opa_eval_unavailable_reason
from apme_engine.validators.base import ScanContext
from apme_engine.validators.opa import OpaValidator
from tests.rule_doc_harness import run_scan_playbook_yaml

# Mirrors the L011 intent fixture: triggers at lines 6 and 11, controls at
# lines 16 and 21.
PLAYBOOK = """\
---
- name: Check L011 intent
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: L011 trigger 1
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      when: true
    - name: L011 trigger 2
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      when: false
    - name: L011 control 1
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      when: fixture_enabled | bool
    - name: L011 control 2
      ansible.builtin.debug:
        msg: fixture
        verbosity: 1
      when: fixture_status == 'false'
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
    """Scan the L011 fixture playbook once for all assertions.

    Returns:
        Scan context with the OPA hierarchy payload.
    """
    context = run_scan_playbook_yaml(PLAYBOOK, include_scandata=False)
    assert context.hierarchy_payload, "Fixture produced no scan hierarchy"
    return context


def _when_by_line(context: ScanContext) -> dict[int, YAMLValue]:
    """Map task start line to the when value in the OPA payload.

    Args:
        context: Scan context with the OPA hierarchy payload.

    Returns:
        Mapping of line number to raw when value.
    """
    whens: dict[int, YAMLValue] = {}
    hierarchy = cast(list[YAMLDict], context.hierarchy_payload.get("hierarchy", []))
    for tree in hierarchy:
        nodes = cast(list[YAMLDict], tree.get("nodes", []))
        for node in nodes:
            if node.get("type") != "taskcall":
                continue
            line = node.get("line")
            if not (isinstance(line, list) and line and isinstance(line[0], int)):
                continue
            options = node.get("options")
            whens[line[0]] = options.get("when") if isinstance(options, dict) else None
    return whens


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def l011_violations(scan_context: ScanContext) -> list[ViolationDict]:
    """Return L011 findings for the fixture.

    Args:
        scan_context: Scan context with the OPA hierarchy payload.

    Returns:
        L011 violations from the OPA validator.
    """
    if reason := opa_eval_unavailable_reason(_bundle_dir()):
        pytest.skip(f"OPA runtime unavailable: {reason}")
    violations = OpaValidator(str(_bundle_dir())).run(scan_context)
    return [v for v in violations if v.get("rule_id") == "L011"]


def _violation_line(violation: ViolationDict) -> int:
    """Return a violation's integer source line.

    Args:
        violation: Violation produced by the OPA validator.

    Returns:
        The reported line number.
    """
    line = violation.get("line")
    assert isinstance(line, int), f"L011 violation has no integer line: {violation}"
    return line


def test_bare_boolean_when_reaches_policy_payload(scan_context: ScanContext) -> None:
    """Bare boolean when values survive into the OPA payload untouched.

    Args:
        scan_context: Scan context with the OPA hierarchy payload.
    """
    whens = _when_by_line(scan_context)
    assert whens[6] is True
    assert whens[11] is False
    assert whens[16] == "fixture_enabled | bool"
    assert whens[21] == "fixture_status == 'false'"


def test_l011_reports_bare_boolean_triggers(l011_violations: list[ViolationDict]) -> None:
    """Bare true/false when values are reported at the task scope.

    Args:
        l011_violations: L011 findings for the fixture.
    """
    by_line = {_violation_line(v): v for v in l011_violations}
    assert {6, 11} <= set(by_line)
    assert {v.get("scope") for v in l011_violations} == {"task"}
    assert {v.get("file") for v in l011_violations} == {"playbook.yml"}


def test_l011_leaves_computed_and_string_comparison_controls(l011_violations: list[ViolationDict]) -> None:
    """Computed conditions and string comparisons are not reported.

    Args:
        l011_violations: L011 findings for the fixture.
    """
    lines = {_violation_line(v) for v in l011_violations}
    assert {16, 21}.isdisjoint(lines)
