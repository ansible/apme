"""Regression tests for R103 artifact identity (issue #1120).

The fixture playbook mirrors the R103 case table: a static and a templated
download whose destinations are executed, plus controls where the artifact
is only inspected, a similarly named backup is executed, or the execution
precedes the download.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from apme_engine.graph.content_graph import ContentGraph
from apme_engine.graph.scanner import graph_report_to_violations, load_graph_rules
from apme_engine.graph.scanner import scan as graph_scan
from tests.rule_doc_harness import run_scan_playbook_yaml

_FIXTURE = """---
- name: Check R103 intent
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: Download the static fixture artifact
      ansible.builtin.get_url:
        url: "https://downloads.invalid/static.sh"
        dest: "/tmp/apme-fixture/static.sh"
        mode: "0644"
    - name: Invoke the statically sourced artifact
      ansible.builtin.command:
        cmd: "/tmp/apme-fixture/static.sh"
      changed_when: false
    - name: Download the variable fixture artifact
      ansible.builtin.get_url:
        url: "{{ demo_download_url }}"
        dest: "/tmp/apme-fixture/dynamic.sh"
        mode: "0644"
    - name: Invoke the dynamically sourced artifact
      ansible.builtin.command:
        cmd: "/tmp/apme-fixture/dynamic.sh"
      changed_when: false
    - name: Only inspect the downloaded artifact
      ansible.builtin.stat:
        path: "/tmp/apme-fixture/dynamic.sh"
    - name: Invoke a separate similarly named artifact
      ansible.builtin.command:
        cmd: "/tmp/apme-fixture/dynamic.sh.bak"
      changed_when: false
    - name: Invoke an artifact before its download
      ansible.builtin.command:
        cmd: "/tmp/apme-fixture/later.sh"
      changed_when: false
    - name: Download the later artifact
      ansible.builtin.get_url:
        url: "https://downloads.invalid/later.sh"
        dest: "/tmp/apme-fixture/later.sh"
        mode: "0644"
"""


def _r103_lines(playbook: str) -> list[int]:
    """Return the sorted source lines R103 reports for a playbook.

    Args:
        playbook: Playbook YAML text.

    Returns:
        One-based line numbers of R103 violations.
    """
    context = run_scan_playbook_yaml(playbook)
    assert context.scandata is not None
    graph: ContentGraph | None = None
    if hasattr(context.scandata, "content_graph"):
        graph = context.scandata.content_graph
    assert graph is not None
    import apme_engine.graph.rules as rules_pkg

    rules, errors = load_graph_rules(rules_dir=str(Path(rules_pkg.__file__).parent))
    assert not errors
    violations = graph_report_to_violations(graph_scan(graph, rules))
    lines: list[int] = []
    for violation in violations:
        if violation.get("rule_id") != "R103":
            continue
        line = violation.get("line")
        if isinstance(line, int):
            lines.append(line)
    return sorted(lines)


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def r103_lines() -> list[int]:
    """Return the sorted source lines R103 reports for the fixture playbook.

    Returns:
        One-based line numbers of R103 violations.
    """
    return _r103_lines(_FIXTURE)


def test_r103_reports_downloaded_artifacts_executed(r103_lines: list[int]) -> None:
    """Both the static and the templated downloaded artifact are reported.

    Args:
        r103_lines: R103 violation lines for the fixture playbook.
    """
    assert r103_lines == [11, 20]


def test_r103_ignores_backup_suffix(r103_lines: list[int]) -> None:
    """Executing ``dynamic.sh.bak`` is not attributed to ``dynamic.sh``.

    Args:
        r103_lines: R103 violation lines for the fixture playbook.
    """
    assert 27 not in r103_lines


def test_r103_ignores_execution_before_download(r103_lines: list[int]) -> None:
    """An execution that precedes the download cannot come from it.

    Args:
        r103_lines: R103 violation lines for the fixture playbook.
    """
    assert 31 not in r103_lines


def test_r103_ignores_metadata_inspection(r103_lines: list[int]) -> None:
    """Reading metadata with ``stat`` is not executing the artifact.

    Args:
        r103_lines: R103 violation lines for the fixture playbook.
    """
    assert 24 not in r103_lines


_UNARCHIVE_FIXTURE = """---
- name: Check R103 unarchive intent
  hosts: apme_fixture_hosts
  gather_facts: false
  tasks:
    - name: Unpack a controller-local archive
      ansible.builtin.unarchive:
        src: "./bundle.tar.gz"
        dest: "/opt/local"
    - name: Run from the controller-local archive
      ansible.builtin.command:
        cmd: "/opt/local/bin/start"
      changed_when: false
    - name: Unpack a remote archive
      ansible.builtin.unarchive:
        src: "https://downloads.invalid/bundle.tar.gz"
        dest: "/opt/remote"
        remote_src: true
    - name: Run from the remote archive
      ansible.builtin.command:
        cmd: "/opt/remote/bin/start"
      changed_when: false
"""


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def r103_unarchive_lines() -> list[int]:
    """Return R103 violation lines for the unarchive fixture playbook.

    Returns:
        One-based line numbers of R103 violations.
    """
    return _r103_lines(_UNARCHIVE_FIXTURE)


def test_r103_ignores_controller_local_unarchive(r103_unarchive_lines: list[int]) -> None:
    """A controller-local archive is not a download of its destination.

    Args:
        r103_unarchive_lines: R103 violation lines for the unarchive fixture.
    """
    assert 10 not in r103_unarchive_lines


def test_r103_reports_execution_after_remote_unarchive(r103_unarchive_lines: list[int]) -> None:
    """A remote archive is downloaded content, so running from it is reported.

    Args:
        r103_unarchive_lines: R103 violation lines for the unarchive fixture.
    """
    assert r103_unarchive_lines == [19]
