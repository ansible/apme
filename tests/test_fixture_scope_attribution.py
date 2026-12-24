"""Regression tests for fixture matching and source attribution (issue #1126).

Line-scoped rules must report the exact offending source line, and
role-scoped rules must identify the role (directory path, ``role`` scope)
rather than a playbook reference line.  Fixture matchers rely on both
properties to pair a finding with its annotated case.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from apme_engine.graph.scanner import (
    graph_report_to_violations,
    load_graph_rules,
)
from apme_engine.graph.scanner import scan as graph_scan
from apme_engine.engine.scan_state import SingleScan
from apme_engine.graph.types import ViolationDict
from apme_engine.runner import run_scan
from apme_engine.validators.base import ScanContext
from tests.rule_doc_harness import run_scan_playbook_yaml
from tests.rule_doc_parser import parse_rule_doc


def _native_rules_dir() -> Path:
    """Return the installed graph-rules directory.

    Returns:
        Path containing the built-in GraphRule modules and their docs.
    """
    import apme_engine.graph.rules as rules_pkg

    return Path(rules_pkg.__file__).parent


def _graph_violations(context: ScanContext) -> list[ViolationDict]:
    """Run all built-in GraphRules over a scan context.

    Args:
        context: Scan context produced by ``run_scan``.

    Returns:
        Flat violation dicts as the gRPC response would carry them.
    """
    assert context.scandata is not None
    graph = cast(SingleScan, context.scandata).content_graph
    assert graph is not None
    rules, _ = load_graph_rules(rules_dir=str(_native_rules_dir()))
    return graph_report_to_violations(graph_scan(graph, rules))


def _findings(violations: list[ViolationDict], rule_id: str) -> list[ViolationDict]:
    """Filter violations by rule id.

    Args:
        violations: Flat violation dicts.
        rule_id: Rule identifier to keep.

    Returns:
        Violations produced by ``rule_id``.
    """
    return [v for v in violations if v.get("rule_id") == rule_id]


# ---------------------------------------------------------------------------
# L060: line-scoped attribution
# ---------------------------------------------------------------------------


def _l060_playbook(comment_lengths: list[int]) -> str:
    """Build a playbook whose last task is followed by long comment lines.

    Args:
        comment_lengths: Character lengths for trailing ``#`` comment lines.

    Returns:
        Playbook YAML string.
    """
    lines = [
        "---",
        "- name: L060 attribution",
        "  hosts: localhost",
        "  gather_facts: false",
        "  tasks:",
        "    - name: short task",
        "      ansible.builtin.debug:",
        "        msg: ok",
    ]
    for length in comment_lengths:
        prefix = f"# L060 column count {length} "
        lines.append(prefix + "x" * (length - len(prefix)))
    return "\n".join(lines) + "\n"


def _comment_line_numbers(content: str) -> dict[int, int]:
    """Map comment column count to its 1-based line number.

    Args:
        content: Playbook text produced by ``_l060_playbook``.

    Returns:
        Mapping of comment length to absolute line number.
    """
    numbers: dict[int, int] = {}
    for number, line in enumerate(content.splitlines(), start=1):
        if line.startswith("# L060 column count "):
            numbers[int(line.split()[4])] = number
    return numbers


def test_l060_reports_exact_long_line_not_task_start() -> None:
    """L060 attributes each hit to the offending line, not the task start."""
    content = _l060_playbook([159, 160, 161, 200])
    violations = _findings(_graph_violations(run_scan_playbook_yaml(content)), "L060")
    lines = _comment_line_numbers(content)

    reported = sorted(int(cast(int, v["line"])) for v in violations)
    assert reported == [lines[161], lines[200]]
    assert lines[159] not in reported
    assert lines[160] not in reported

    task_start = next(n for n, line in enumerate(content.splitlines(), start=1) if "name: short task" in line)
    assert task_start not in reported

    assert {v.get("file") for v in violations} == {"playbook.yml"}
    assert {v.get("scope") for v in violations} == {"playbook"}


def test_l060_clean_at_documented_limit() -> None:
    """159 and 160 character lines are clean at the documented 160 limit."""
    content = _l060_playbook([159, 160])
    assert _findings(_graph_violations(run_scan_playbook_yaml(content)), "L060") == []


# ---------------------------------------------------------------------------
# Role-scoped rules: identity-based attribution
# ---------------------------------------------------------------------------

_ROLE_TASKS = "- name: role task\n  ansible.builtin.debug:\n    msg: ok\n"

_CLEAN_META = (
    "galaxy_info:\n"
    "  author: fixture\n"
    "  description: clean role\n"
    "  version: 1.2.3\n"
    "  galaxy_tags:\n"
    "    - web\n"
    "dependencies: []\n"
)

_BAD_META = "galaxy_info:\n  author: 123\n  version: latest\n"


def _write_role(root: Path, name: str, meta: str | None) -> None:
    """Create a minimal role tree under ``root``.

    Args:
        root: Project root containing ``roles/``.
        name: Short role name.
        meta: ``meta/main.yml`` content, or None to omit the meta directory.
    """
    tasks = root / "roles" / name / "tasks"
    tasks.mkdir(parents=True)
    (tasks / "main.yml").write_text(_ROLE_TASKS)
    if meta is not None:
        meta_dir = root / "roles" / name / "meta"
        meta_dir.mkdir()
        (meta_dir / "main.yml").write_text(meta)


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def role_project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Project with a broken role, a clean role, and a role with bad metadata.

    Args:
        tmp_path_factory: Pytest-provided temporary directory factory.

    Returns:
        Project root path.
    """
    root = Path(tmp_path_factory.mktemp("role_scope"))
    _write_role(root, "broken_role", meta=None)
    _write_role(root, "clean_role", meta=_CLEAN_META)
    _write_role(root, "bad_meta_role", meta=_BAD_META)
    (root / "playbook.yml").write_text(
        "---\n"
        "- name: Role scope fixture\n"
        "  hosts: localhost\n"
        "  gather_facts: false\n"
        "  roles:\n"
        "    - broken_role\n"
        "    - clean_role\n"
        "    - bad_meta_role\n"
    )
    return root


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def role_violations(role_project: Path) -> list[ViolationDict]:
    """Graph-rule violations for the role fixture project.

    Args:
        role_project: Project root fixture.

    Returns:
        Flat violation dicts.
    """
    context = run_scan(str(role_project / "playbook.yml"), str(role_project), include_scandata=True)
    return _graph_violations(context)


@pytest.mark.parametrize(
    ("rule_id", "role_name"),
    [
        ("L027", "broken_role"),
        ("L052", "bad_meta_role"),
        ("L053", "bad_meta_role"),
        ("L054", "bad_meta_role"),
    ],
)  # type: ignore[untyped-decorator]
def test_role_scoped_finding_identifies_role(
    role_violations: list[ViolationDict],
    rule_id: str,
    role_name: str,
) -> None:
    """Role rules report the role path and ``role`` scope at line 0.

    Args:
        role_violations: Graph-rule violations for the role fixture.
        rule_id: Rule under test.
        role_name: Role expected to be flagged.
    """
    findings = _findings(role_violations, rule_id)
    assert findings, f"{rule_id} did not fire"
    role_path = f"roles/{role_name}"
    for finding in findings:
        assert finding.get("scope") == "role"
        assert finding.get("path") == role_path
        assert finding.get("file") == role_path
        assert finding.get("line") == 0


def test_role_pair_control_clean_role_has_no_findings(role_violations: list[ViolationDict]) -> None:
    """A role with valid metadata is not flagged by the role-scoped rules.

    Args:
        role_violations: Graph-rule violations for the role fixture.
    """
    flagged = [
        v
        for v in role_violations
        if str(v.get("path", "")).startswith("roles/clean_role")
        and v.get("rule_id") in {"L027", "L052", "L053", "L054"}
    ]
    assert not flagged


def test_role_findings_are_not_attributed_to_playbook(role_violations: list[ViolationDict]) -> None:
    """Role findings carry role identity, never the playbook reference line.

    Args:
        role_violations: Graph-rule violations for the role fixture.
    """
    role_findings = [v for v in role_violations if v.get("rule_id") in {"L027", "L052", "L053", "L054"}]
    assert role_findings
    assert all(v.get("file") != "playbook.yml" for v in role_findings)
    assert all(v.get("line") == 0 for v in role_findings)


# ---------------------------------------------------------------------------
# Declared scope must match documented scope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("rule_id", ["L027", "L052", "L053", "L054", "L060"])  # type: ignore[untyped-decorator]
def test_rule_scope_matches_documented_scope(rule_id: str) -> None:
    """The rule's structural scope matches the scope declared in its doc.

    Args:
        rule_id: Rule to compare.
    """
    rules, _ = load_graph_rules(rules_dir=str(_native_rules_dir()))
    rule = next(r for r in rules if r.rule_id == rule_id)
    doc_path = next(_native_rules_dir().glob(f"{rule_id}_*.md"))
    doc = parse_rule_doc(doc_path)
    assert doc is not None
    assert doc.get("scope"), f"{doc_path} must declare a scope"
    assert rule.scope == doc["scope"], f"{rule_id} runtime scope {rule.scope!r} != documented {doc['scope']!r}"
