"""Tests for static inventory variable resolution and L034's inventory path."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.inventory_variables import (
    discover_inventory,
    resolve_host_pattern,
    unused_inventory_overrides,
)
from apme_engine.graph.rule_base import GraphRuleResult
from apme_engine.graph.rules.L034_unused_override_graph import UnusedOverrideGraphRule

_FIXTURE_INVENTORY = """\
---
all:
  children:
    apme_fixture_hosts:
      hosts:
        fixture_host:
"""

_TWO_GROUP_INVENTORY = """\
---
all:
  children:
    web:
      hosts:
        w:
    prod:
      hosts:
        w:
    db:
      hosts:
        d:
"""


def _write(root: Path, relative: str, content: str) -> Path:
    """Write a project file, creating parent directories.

    Args:
        root: Project directory.
        relative: Path relative to ``root``.
        content: File content.

    Returns:
        The written path.
    """
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture_project(root: Path, *, inventory: str = _FIXTURE_INVENTORY) -> Path:
    """Write the issue #1102 fixture layout.

    Args:
        root: Project directory.
        inventory: Inventory file content.

    Returns:
        Path to the playbook.
    """
    _write(root, "inventory.yml", inventory)
    _write(root, "playbook.yml", "---\n- name: play\n  hosts: apme_fixture_hosts\n  tasks: []\n")
    _write(root, "group_vars/all.yml", "---\nfixture_color: blue\nfixture_port: 9090\n")
    _write(root, "group_vars/apme_fixture_hosts.yml", "---\nfixture_color: green\n")
    return root / "playbook.yml"


def _graph_for(
    tmp_path: Path,
    hosts: str | list[str],
    *,
    relative: bool = False,
    scan_base: str | None = None,
    files: Mapping[str, bytes] | None = None,
    playbook: str = "playbook.yml",
) -> tuple[ContentGraph, str]:
    """Build a playbook -> play(s) graph with ``hosts`` options.

    Args:
        tmp_path: Project directory containing ``playbook.yml``.
        hosts: Raw play ``hosts`` value, or one value per play.
        relative: Store ``file_path`` relative to the scan base.
        scan_base: Value for ``ContentGraph.scan_base``.
        files: Uploaded file contents for ``ContentGraph.scan_files``.
        playbook: Playbook path relative to ``tmp_path``.

    Returns:
        Tuple of (graph, playbook node id).
    """
    playbook_path = playbook if relative else str(tmp_path / playbook)
    graph = ContentGraph()
    if scan_base is not None:
        graph.scan_base = scan_base
    graph.scan_files = dict(files) if files is not None else None
    playbook_node = ContentNode(
        identity=NodeIdentity(path=playbook_path, node_type=NodeType.PLAYBOOK),
        file_path=playbook_path,
        line_start=1,
        scope=NodeScope.OWNED,
    )
    graph.add_node(playbook_node)
    host_values = [hosts] if isinstance(hosts, str) else hosts
    for index, host_value in enumerate(host_values):
        play = ContentNode(
            identity=NodeIdentity(path=f"{playbook_path}/plays[{index}]", node_type=NodeType.PLAY),
            file_path=playbook_path,
            line_start=2,
            options={"hosts": host_value},
            scope=NodeScope.OWNED,
        )
        graph.add_node(play)
        graph.add_edge(playbook_node.node_id, play.node_id, EdgeType.CONTAINS)
    return graph, playbook_node.node_id


def _run_l034(
    tmp_path: Path,
    hosts: str | list[str],
    *,
    relative: bool = False,
    scan_base: str | None = None,
    files: Mapping[str, bytes] | None = None,
    playbook: str = "playbook.yml",
) -> GraphRuleResult:
    """Run L034 against a playbook node for the fixture project.

    Args:
        tmp_path: Project directory.
        hosts: Raw play ``hosts`` value, or one value per play.
        relative: Store ``file_path`` relative to the scan base.
        scan_base: Value for ``ContentGraph.scan_base``.
        files: Uploaded file contents for ``ContentGraph.scan_files``.
        playbook: Playbook path relative to ``tmp_path``.

    Returns:
        Rule result for the playbook node.
    """
    graph, playbook_id = _graph_for(
        tmp_path, hosts, relative=relative, scan_base=scan_base, files=files, playbook=playbook
    )
    result = UnusedOverrideGraphRule().process(graph, playbook_id)
    assert result is not None
    return result


def _violations(result: GraphRuleResult) -> list[tuple[str, int, str]]:
    """Extract ``(file, line, variable)`` from a nested-violation result.

    Args:
        result: L034 result.

    Returns:
        One tuple per reported override.
    """
    assert result.detail is not None
    raw = result.detail.get("violations")
    assert isinstance(raw, list)
    extracted: list[tuple[str, int, str]] = []
    for item in raw:
        assert isinstance(item, dict)
        line = item.get("line")
        assert isinstance(line, int)
        extracted.append((str(item.get("file")), line, str(item.get("variable"))))
    return extracted


def _reported(result: GraphRuleResult) -> set[tuple[str, str]]:
    """Extract ``(file, variable)`` pairs from a nested-violation result.

    Args:
        result: L034 result.

    Returns:
        Set of reported file and variable pairs.
    """
    return {(file, name) for file, _line, name in _violations(result)}


def _stacked_merge_yaml(levels: int, *, top_level_merge: bool) -> str:
    """Build a YAML document whose ``<<`` aliases double at every level.

    Args:
        levels: Number of stacked merge aliases.
        top_level_merge: Whether the document root also merges the last alias.

    Returns:
        YAML text with ``2**levels`` expanded pairs at the deepest mapping.
    """
    lines = ["a0: &a0 {k: 1}"]
    for level in range(1, levels + 1):
        lines.append(f"a{level}: &a{level} {{<<: [*a{level - 1}, *a{level - 1}]}}")
    if top_level_merge:
        lines.append(f"<<: [*a{levels}, *a{levels}]")
    return "---\n" + "\n".join(lines) + "\n"


def _linear_merge_yaml(levels: int) -> str:
    """Build a YAML document with a linear chain of merge aliases.

    Args:
        levels: Number of successive aliases, each adding one pair.

    Returns:
        YAML text whose deepest mapping merges through every prior mapping.
    """
    lines = ["a0: &a0 {k0: 0}"]
    for level in range(1, levels + 1):
        lines.append(f"a{level}: &a{level} {{<<: *a{level - 1}, k{level}: {level}}}")
    return "---\n" + "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Inventory discovery and precedence
# ---------------------------------------------------------------------------


class TestDiscoverInventory:
    """Tests for ``discover_inventory`` and ``resolve_host_pattern``."""

    def test_no_inventory_returns_none(self, tmp_path: Path) -> None:
        """A project without inventory files yields no inventory data.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "playbook.yml", "---\n- hosts: all\n  tasks: []\n")
        assert discover_inventory(str(tmp_path / "playbook.yml")) is None

    def test_yaml_groups_hosts_and_depths(self, tmp_path: Path) -> None:
        """YAML inventory groups resolve transitively with nesting depths.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        web01:\n"
            "      children:\n        app:\n          hosts:\n            app01:\n",
        )
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"app01", "web01"}
        assert inventory.depths["all"] == 0
        assert inventory.depths["web"] == 1
        assert inventory.depths["app"] == 2
        assert inventory.groups_for_host("app01") == {"all": 0, "web": 1, "app": 2}

    def test_ini_inventory_groups(self, tmp_path: Path) -> None:
        """INI inventories populate hosts and children sections.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.ini",
            "[web]\nweb01\n\n[web:children]\napp\n\n[app]\napp01\n",
        )
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"app01", "web01"}
        assert inventory.depths["app"] == 2
        assert inventory.groups_for_host("app01") == {"all": 0, "web": 1, "app": 2}

    def test_group_vars_files_load_with_line_numbers(self, tmp_path: Path) -> None:
        """File and directory forms of group_vars load, with key line numbers.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _FIXTURE_INVENTORY)
        _write(tmp_path, "group_vars/all.yml", "---\nfixture_color: blue\nfixture_port: 9090\n")
        _write(tmp_path, "group_vars/apme_fixture_hosts/main.yml", "---\nfixture_color: green\n")
        _write(tmp_path, "host_vars/fixture_host", "fixture_color: red\n")
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None

        all_vars = {var.name: var for var in inventory.group_vars["all"]}
        assert all_vars["fixture_color"].line == 2
        assert all_vars["fixture_port"].line == 3
        assert inventory.group_vars["apme_fixture_hosts"][0].depth == 1
        assert inventory.host_vars["fixture_host"][0].source == "host_vars"

    def test_multiple_inventory_candidates_are_ambiguous(self, tmp_path: Path) -> None:
        """Alternative inventory sources are not combined into one tree.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _FIXTURE_INVENTORY)
        _write(tmp_path, "inventory.ini", "[web]\nweb01\n")
        assert discover_inventory(str(tmp_path / "playbook.yml")) is None

    def test_non_inventory_yaml_is_ignored(self, tmp_path: Path) -> None:
        """A settings YAML file in an inventory directory adds no groups.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory/settings.yml", "---\ntimeout: 30\nretries:\n  count: 3\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        assert discover_inventory(str(tmp_path / "playbook.yml")) is None

    def test_extensionless_inventory_in_inventories_directory(self, tmp_path: Path) -> None:
        """An extensionless environment inventory is parsed like Ansible does.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventories/production", "[web]\nweb01\n")
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"web01"}

    def test_relative_playbook_path_requires_scan_base(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative playbook path is never resolved against the process directory.

        Args:
            tmp_path: Temporary project directory.
            monkeypatch: Pytest monkeypatch fixture.
        """
        _fixture_project(tmp_path)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        assert discover_inventory("playbook.yml") is None
        assert discover_inventory("playbook.yml", base_dir=str(tmp_path)) is not None

    def test_resolve_host_pattern_variants(self, tmp_path: Path) -> None:
        """Group, host, all/glob and exclusion patterns resolve; odd ones don't.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _FIXTURE_INVENTORY)
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert resolve_host_pattern(inventory, "apme_fixture_hosts") == {"fixture_host"}
        assert resolve_host_pattern(inventory, "fixture_host") == {"fixture_host"}
        assert resolve_host_pattern(inventory, "all") == {"fixture_host"}
        assert resolve_host_pattern(inventory, "apme_*") == {"fixture_host"}
        assert resolve_host_pattern(inventory, ["all", "!fixture_host"]) == set()
        assert resolve_host_pattern(inventory, "{{ target }}") is None
        assert resolve_host_pattern(inventory, "all:&apme_fixture_hosts") is None
        assert resolve_host_pattern(inventory, "unknown_group") is None

    def test_resolve_host_pattern_applies_operators_in_ansible_order(self, tmp_path: Path) -> None:
        """Plain patterns, then intersections, then exclusions, regardless of order.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _TWO_GROUP_INVENTORY)
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert resolve_host_pattern(inventory, "web,&prod,db") == {"w"}
        assert resolve_host_pattern(inventory, "&prod,web,!db") == {"w"}
        assert resolve_host_pattern(inventory, "all,!web") == {"d"}
        assert resolve_host_pattern(inventory, "&web") == {"w"}


# ---------------------------------------------------------------------------
# L034 inventory path
# ---------------------------------------------------------------------------


class TestL034Inventory:
    """End-to-end tests for L034's PLAYBOOK-node inventory analysis."""

    def test_flags_shadowed_group_var_and_keeps_independent_one(self, tmp_path: Path) -> None:
        """The issue #1102 fixture reports only the shadowed ``fixture_color``.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert UnusedOverrideGraphRule.rule_id == "L034"
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["scope"] == "inventory"
        assert _violations(result) == [("group_vars/all.yml", 2, "fixture_color")]

    def test_host_vars_shadows_group_vars(self, tmp_path: Path) -> None:
        """A host_vars value with a different value makes group values unused.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "host_vars/fixture_host.yml", "---\nfixture_color: red\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is True
        reported = {(Path(file).name, line, name) for file, line, name in _violations(result)}
        assert reported == {("all.yml", 2, "fixture_color"), ("apme_fixture_hosts.yml", 2, "fixture_color")}

    def test_equal_value_is_not_flagged(self, tmp_path: Path) -> None:
        """An override with the same effective value is still used.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/apme_fixture_hosts.yml", "---\nfixture_color: blue\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert UnusedOverrideGraphRule.rule_id == "L034"
        assert result.verdict is False

    def test_non_targeted_group_is_not_flagged(self, tmp_path: Path) -> None:
        """Group vars for a group the play does not target never apply.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/other_group.yml", "---\nfixture_color: green\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is True
        assert [(line, name) for _, line, name in _violations(result)] == [(2, "fixture_color")]

    def test_nested_groups_flag_every_shadowed_level(self, tmp_path: Path) -> None:
        """Each lower-precedence group value is unused when a child differs.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      children:\n        app:\n          hosts:\n            app01:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: app\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "group_vars/app.yml", "---\ncolor: red\n")
        result = _run_l034(tmp_path, "app")
        assert result.verdict is True
        assert [name for _, _, name in _violations(result)] == ["color", "color"]

    def test_sibling_group_ambiguity_is_skipped(self, tmp_path: Path) -> None:
        """Two same-depth groups disagreeing is not reported.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        host01:\n    db:\n      hosts:\n        host01:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: host01\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "group_vars/db.yml", "---\ncolor: red\n")
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.depths["web"] == inventory.depths["db"] == 1
        assert inventory.groups_for_host("host01") == {"all": 0, "web": 1, "db": 1}
        result = _run_l034(tmp_path, "host01")
        assert result.verdict is False

    def test_single_group_control_reports_the_same_inventory(self, tmp_path: Path) -> None:
        """Without the sibling, the inventory path reports the shadowed value.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        host01:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: host01\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        result = _run_l034(tmp_path, "host01")
        assert result.verdict is True
        assert _violations(result) == [("group_vars/all.yml", 2, "color")]

    def test_templated_hosts_pattern_is_skipped(self, tmp_path: Path) -> None:
        """An unresolvable ``hosts`` template produces no findings.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        result = _run_l034(tmp_path, "{{ target_group }}")
        assert result.verdict is False

    def test_unresolvable_play_hosts_suppress_all_findings(self, tmp_path: Path) -> None:
        """One unresolvable play silences findings for the other plays.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        result = _run_l034(tmp_path, ["apme_fixture_hosts", "{{ target_group }}"])
        assert result.verdict is False

    def test_hosts_are_evaluated_as_one_union_across_plays(self, tmp_path: Path) -> None:
        """A value used by another play's hosts is not reported as unused.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _TWO_GROUP_INVENTORY)
        _write(
            tmp_path,
            "playbook.yml",
            "---\n- name: one\n  hosts: web\n  tasks: []\n- name: two\n  hosts: db\n  tasks: []\n",
        )
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        result = _run_l034(tmp_path, ["web", "db"])
        assert result.verdict is False

    def test_no_inventory_is_clean(self, tmp_path: Path) -> None:
        """A playbook without nearby inventory stays clean.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: all\n  tasks: []\n")
        result = _run_l034(tmp_path, "all")
        assert result.verdict is False

    def test_imported_playbook_hosts_are_counted(self, tmp_path: Path) -> None:
        """A host run by an imported playbook keeps the override in use.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _TWO_GROUP_INVENTORY)
        _write(tmp_path, "site.yml", "---\n- name: web\n  hosts: web\n  tasks: []\n")
        _write(tmp_path, "db.yml", "---\n- name: db\n  hosts: db\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")

        graph = ContentGraph()
        graph.scan_base = str(tmp_path)
        site = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        db = ContentNode(
            identity=NodeIdentity(path="db.yml", node_type=NodeType.PLAYBOOK),
            file_path="db.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        web_play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=2,
            options={"hosts": "web"},
            scope=NodeScope.OWNED,
        )
        db_play = ContentNode(
            identity=NodeIdentity(path="db.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="db.yml",
            line_start=2,
            options={"hosts": "db"},
            scope=NodeScope.OWNED,
        )
        for node in (site, db, web_play, db_play):
            graph.add_node(node)
        graph.add_edge(site.node_id, web_play.node_id, EdgeType.CONTAINS)
        graph.add_edge(site.node_id, db.node_id, EdgeType.IMPORT)
        graph.add_edge(db.node_id, db_play.node_id, EdgeType.CONTAINS)

        result = UnusedOverrideGraphRule().process(graph, site.node_id)
        assert result is not None
        assert result.verdict is False

    def test_unparsed_imported_playbook_suppresses_findings(self, tmp_path: Path) -> None:
        """An imported playbook without parsed plays is treated as unresolved.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _TWO_GROUP_INVENTORY)
        _write(tmp_path, "site.yml", "---\n- name: web\n  hosts: web\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")

        graph = ContentGraph()
        graph.scan_base = str(tmp_path)
        site = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        imported = ContentNode(
            identity=NodeIdentity(path="db.yml", node_type=NodeType.PLAYBOOK),
            file_path="db.yml",
            line_start=1,
            scope=NodeScope.OWNED,
        )
        web_play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=2,
            options={"hosts": "web"},
            scope=NodeScope.OWNED,
        )
        for node in (site, imported, web_play):
            graph.add_node(node)
        graph.add_edge(site.node_id, web_play.node_id, EdgeType.CONTAINS)
        graph.add_edge(site.node_id, imported.node_id, EdgeType.IMPORT)

        result = UnusedOverrideGraphRule().process(graph, site.node_id)
        assert result is not None
        assert result.verdict is False

    def test_nested_host_vars_directory_prevents_wrong_winner(self, tmp_path: Path) -> None:
        """Nested extensionless host_vars directories are loaded recursively.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _TWO_GROUP_INVENTORY)
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: web\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "host_vars/w/platform/main.yml", "---\ncolor: blue\n")
        result = _run_l034(tmp_path, "web")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/web.yml", "color")}

    def test_direct_helper_returns_no_override_for_untargeted_host(self, tmp_path: Path) -> None:
        """The helper only reports definitions for hosts it is asked about.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert unused_inventory_overrides(inventory, {"fixture_host"})
        assert unused_inventory_overrides(inventory, set()) == []

    def test_relative_playbook_path_uses_scan_base(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """A relative playbook path is resolved against the graph scan base.

        Args:
            tmp_path: Temporary project directory.
            monkeypatch: Pytest monkeypatch fixture.
        """
        _fixture_project(tmp_path)
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        result = _run_l034(tmp_path, "apme_fixture_hosts", relative=True, scan_base=str(tmp_path))
        assert result.verdict is True
        assert _violations(result) == [("group_vars/all.yml", 2, "fixture_color")]

    def test_relative_playbook_path_without_scan_base_stays_clean(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without a scan base, the working directory inventory is not read.

        Args:
            tmp_path: Temporary project directory.
            monkeypatch: Pytest monkeypatch fixture.
        """
        _fixture_project(tmp_path)
        monkeypatch.chdir(tmp_path)
        result = _run_l034(tmp_path, "apme_fixture_hosts", relative=True)
        assert result.verdict is False


# ---------------------------------------------------------------------------
# Precedence edge cases from review feedback
# ---------------------------------------------------------------------------


class TestInventoryPrecedence:
    """Regression tests for precedence, unknown values and inline host vars."""

    def test_playbook_group_vars_rank_above_inventory_group_vars(self, tmp_path: Path) -> None:
        """A shallower playbook group var beats a deeper inventory group var.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory/hosts",
            "[web_child]\nh\n\n[web:children]\nweb_child\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: web_child\n  tasks: []\n")
        _write(tmp_path, "group_vars/web.yml", "---\nx: A\n")
        _write(tmp_path, "inventory/group_vars/web_child.yml", "---\nx: B\n")
        result = _run_l034(tmp_path, "web_child")
        assert result.verdict is True
        assert _reported(result) == {("inventory/group_vars/web_child.yml", "x")}

    def test_yaml_inline_host_vars_win_at_host_precedence(self, tmp_path: Path) -> None:
        """Inline YAML host variables determine the effective value.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        h:\n          color: blue\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        result = _run_l034(tmp_path, "h")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/web.yml", "color")}

    def test_ini_inline_host_vars_win_at_host_precedence(self, tmp_path: Path) -> None:
        """Inline INI host variables determine the effective value.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.ini", "[web]\nh color=blue\n")
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        result = _run_l034(tmp_path, "h")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/web.yml", "color")}

    def test_vault_value_does_not_drop_other_keys(self, tmp_path: Path) -> None:
        """An unreadable value keeps the file's plain definitions.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(
            tmp_path,
            "group_vars/apme_fixture_hosts.yml",
            "---\nfixture_color: green\nsecret: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  616263\n",
        )
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/all.yml", "fixture_color")}

    def test_unknown_winner_suppresses_wrong_winner_report(self, tmp_path: Path) -> None:
        """An unknown host-level value hides the intermediate winner.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    mid:\n      children:\n        web:\n          hosts:\n            h:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/mid.yml", "---\ncolor: red\n")
        _write(
            tmp_path,
            "group_vars/web.yml",
            "---\ncolor: !vault |\n  $ANSIBLE_VAULT;1.1;AES256\n  616263\n",
        )
        result = _run_l034(tmp_path, "h")
        assert result.verdict is False

    def test_templated_winner_suppresses_lower_findings(self, tmp_path: Path) -> None:
        """A higher-precedence template blocks reporting the intermediate value.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.yml", _FIXTURE_INVENTORY)
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: apme_fixture_hosts\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/apme_fixture_hosts.yml", "---\ncolor: green\n")
        _write(tmp_path, "host_vars/fixture_host.yml", "---\ncolor: \"{{ 'blue' }}\"\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is False

    def test_fully_encrypted_vars_file_makes_the_host_uncertain(self, tmp_path: Path) -> None:
        """An opaque vars file suppresses findings it could invalidate.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    mid:\n      children:\n        web:\n          hosts:\n            h:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/mid.yml", "---\ncolor: red\n")
        _write(tmp_path, "group_vars/web.yml", "$ANSIBLE_VAULT;1.1;AES256\n616263\n")
        result = _run_l034(tmp_path, "h")
        assert result.verdict is False

    def test_boolean_and_integer_overrides_are_distinct(self, tmp_path: Path) -> None:
        """``true`` overrides ``1``; Python equality must not conflate them.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/all.yml", "---\nfixture_color: 1\n")
        _write(tmp_path, "group_vars/apme_fixture_hosts.yml", "---\nfixture_color: true\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/all.yml", "fixture_color")}

    def test_malformed_vars_file_logs_a_warning(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """A broken vars file is reported to the log instead of disappearing.

        Args:
            tmp_path: Temporary project directory.
            caplog: Pytest caplog fixture.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/broken.yml", "---\ncolor: [unclosed\n")
        with caplog.at_level(logging.WARNING, logger="apme_engine.graph.inventory_variables"):
            discover_inventory(str(tmp_path / "playbook.yml"))
        assert any("broken.yml" in record.getMessage() for record in caplog.records)

    def test_shared_alias_dag_is_walked_once_per_group(self, tmp_path: Path) -> None:
        """Acyclic shared aliases do not cause exponential walks.

        Args:
            tmp_path: Temporary project directory.
        """
        payload: dict[str, object] = {"hosts": {"h": None}}
        for level in range(20):
            payload = {"children": {f"a{level}": payload, f"b{level}": payload}}
        _write(tmp_path, "inventory.yml", yaml.safe_dump({"all": payload}))
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"h"}
        assert max(inventory.depths.values()) == 20


class TestInventoryParsingRegressions:
    """Regressions for alias bounds, INI decoding, merge keys and ``all``."""

    def test_shared_alias_dag_is_bounded_at_thirty_levels(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The preliminary alias walk stays within its traversal budget.

        Args:
            tmp_path: Temporary project directory.
            monkeypatch: Pytest monkeypatch fixture.
        """
        monkeypatch.setattr("apme_engine.graph.inventory_variables._MAX_GROUP_WALKS", 100)
        payload: dict[str, object] = {"hosts": {"h": None}}
        for level in range(30):
            payload = {"children": {f"a{level}": payload, f"b{level}": payload}}
        _write(tmp_path, "inventory.yml", yaml.safe_dump({"all": payload}))
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"h"}
        assert max(inventory.depths.values()) == 30

    def test_recursive_alias_inventory_terminates(self, tmp_path: Path) -> None:
        """A self-referential YAML alias is walked without recursing forever.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    a: &a\n      children:\n        b: *a\n      hosts:\n        h:\n",
        )
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == {"h"}

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("inline", "group_value"),
        [
            ("port=42", "port: 42"),
            ("color='blue'", "color: blue"),
            ('msg="hello world"', "msg: hello world"),
            ("flag=true", "flag: 'true'"),
            ("color=blue  # trailing comment", "color: blue"),
        ],
    )
    def test_ini_inline_values_use_ansible_typed_decoding(self, tmp_path: Path, inline: str, group_value: str) -> None:
        """INI host values are decoded like ansible-core before comparison.

        Args:
            tmp_path: Temporary project directory.
            inline: Inline host variables written in the INI inventory.
            group_value: Equivalent YAML definition in ``group_vars``.
        """
        _write(tmp_path, "inventory.ini", f"[web]\nh {inline}\n")
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/web.yml", f"---\n{group_value}\n")
        result = _run_l034(tmp_path, "h")
        assert result.verdict is False

    def test_merge_keys_expand_inherited_variables(self, tmp_path: Path) -> None:
        """A top-level ``<<`` merge contributes its inherited definitions.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/all.yml", "---\nfixture_color: blue\n")
        _write(
            tmp_path,
            "group_vars/apme_fixture_hosts.yml",
            "---\n<<: &defaults\n  fixture_color: green\n",
        )
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/all.yml", "fixture_color")}

    def test_explicit_key_wins_over_merged_key(self, tmp_path: Path) -> None:
        """An explicit top-level key replaces the merged value of the same name.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(
            tmp_path,
            "group_vars/apme_fixture_hosts.yml",
            "---\n<<: &defaults\n  fixture_color: green\nfixture_color: red\n",
        )
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        colors = [
            d.value
            for d in inventory.definitions_for_host("fixture_host")
            if d.name == "fixture_color" and d.file == "group_vars/apme_fixture_hosts.yml"
        ]
        assert colors == ["red"]

    def test_stacked_merge_inventory_is_rejected(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """A YAML inventory with unbounded merge aliases is refused, not expanded.

        Args:
            tmp_path: Temporary project directory.
            caplog: Pytest log capture fixture.
        """
        _write(tmp_path, "playbook.yml", "---\\n- name: play\\n  hosts: web\\n  tasks: []\\n")
        _write(tmp_path, "inventory.yml", _stacked_merge_yaml(30, top_level_merge=True))
        with caplog.at_level(logging.WARNING):
            inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is None
        assert any("merge expansion" in record.getMessage() for record in caplog.records)

    def test_stacked_merge_top_level_vars_are_rejected(self, tmp_path: Path) -> None:
        """A vars file whose root merge expands without bound is refused.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/all.yml", _stacked_merge_yaml(30, top_level_merge=True))
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is False
        assert not result.detail

    def test_stacked_merge_nested_value_is_rejected(self, tmp_path: Path) -> None:
        """A vars value whose merge aliases expand without bound is refused.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(
            tmp_path,
            "group_vars/all.yml",
            _stacked_merge_yaml(30, top_level_merge=False) + "payload: *a30\n",
        )
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is False
        assert not result.detail

    def test_document_merge_budget_is_total_across_mappings(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Many mappings that each stay under the cap cannot expand together.

        Args:
            tmp_path: Temporary project directory.
            monkeypatch: Pytest monkeypatch fixture.
            caplog: Pytest log capture fixture.
        """
        monkeypatch.setattr("apme_engine.graph.inventory_variables._MAX_MERGE_PAIRS", 20)
        monkeypatch.setattr("apme_engine.graph.inventory_variables._MAX_TOTAL_MERGE_PAIRS", 30)
        lines = ["base: &base {k1: 1, k2: 2, k3: 3, k4: 4}"]
        lines.extend(f"m{index}: {{<<: *base}}" for index in range(6))
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: web\n  tasks: []\n")
        _write(tmp_path, "inventory.yml", "---\n" + "\n".join(lines) + "\n")
        with caplog.at_level(logging.WARNING):
            inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is None
        assert any("merge expansion" in record.getMessage() for record in caplog.records)

    def test_deep_linear_merge_chain_is_rejected_without_recursion_error(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A long linear alias chain is bounded iteratively in both loaders.

        Args:
            tmp_path: Temporary project directory.
            caplog: Pytest log capture fixture.
        """
        text = _linear_merge_yaml(1500)
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: web\n  tasks: []\n")
        _write(tmp_path, "inventory.yml", text)
        with caplog.at_level(logging.WARNING):
            inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is None
        assert any("merge expansion" in record.getMessage() for record in caplog.records)

        _fixture_project(tmp_path)
        _write(tmp_path, "group_vars/all.yml", text)
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is False
        assert not result.detail

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        "inventory_text",
        [
            "---\nall:\n  children:\n    web:\n      hosts:\n        node[1:1000000000]:\n",
            "---\nall:\n  children:\n    web:\n      hosts:\n        node[1:10000]-[1:10000]:\n",
            "[web]\nnode[1:1000000000]\n",
        ],
    )
    def test_oversized_host_expansions_are_rejected(
        self, tmp_path: Path, inventory_text: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Range cardinality and Cartesian totals are checked before allocation.

        Args:
            tmp_path: Temporary project directory.
            inventory_text: Inventory with an oversized host declaration.
            caplog: Pytest log capture fixture.
        """
        suffix = ".ini" if inventory_text.startswith("[") else ".yml"
        _write(tmp_path, f"inventory{suffix}", inventory_text)
        with caplog.at_level(logging.WARNING):
            inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is None
        assert any("could not be expanded" in record.getMessage() for record in caplog.records)

    def test_load_failure_marks_vars_entity_opaque(self, tmp_path: Path) -> None:
        """A dropped vars file suppresses findings it could have invalidated.

        Args:
            tmp_path: Temporary project directory.
        """
        _fixture_project(tmp_path)
        _write(tmp_path, "host_vars/fixture_host.yml", "---\ncolor: [unclosed\n")
        result = _run_l034(tmp_path, "apme_fixture_hosts")
        assert result.verdict is False

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("inventory_text", "expected_hosts"),
        [
            (
                "---\nall:\n  children:\n    web:\n      hosts:\n        node[01:02]:\n",
                {"node01", "node02"},
            ),
            (
                "[web]\nnode[01:02]\n",
                {"node01", "node02"},
            ),
            (
                "[web]\nnode1:2222\n",
                {"node1"},
            ),
            (
                "---\nall:\n  children:\n    web:\n      hosts:\n        node1:2222:\n",
                {"node1"},
            ),
        ],
    )
    def test_inventory_host_ranges_and_ports_are_normalized(
        self, tmp_path: Path, inventory_text: str, expected_hosts: set[str]
    ) -> None:
        """Bracket ranges expand and ports strip in both inventory parsers.

        Args:
            tmp_path: Temporary project directory.
            inventory_text: Inventory file content.
            expected_hosts: Concrete host names Ansible would create.
        """
        suffix = ".ini" if inventory_text.startswith("[") else ".yml"
        _write(tmp_path, f"inventory{suffix}", inventory_text)
        inventory = discover_inventory(str(tmp_path / "playbook.yml"))
        assert inventory is not None
        assert inventory.all_hosts() == expected_hosts

    def test_range_host_vars_prevent_false_unused_override(self, tmp_path: Path) -> None:
        """Host vars for an expanded range member are honored.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        node[01:02]:\n",
        )
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "host_vars/node01.yml", "---\ncolor: blue\n")
        result = _run_l034(tmp_path, "web")
        assert result.verdict is False

    def test_port_host_vars_prevent_false_unused_override(self, tmp_path: Path) -> None:
        """Host vars for a host declared with a port are honored.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(tmp_path, "inventory.ini", "[web]\nnode1:2222\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "host_vars/node1.yml", "---\ncolor: blue\n")
        result = _run_l034(tmp_path, "web", scan_base=str(tmp_path))
        assert result.verdict is True
        assert _reported(result) == {("group_vars/web.yml", "color")}

    def test_playbooks_subdir_keeps_inventory_origin(self, tmp_path: Path) -> None:
        """Playbook vars beat inventory vars when the playbook is in playbooks/.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "hosts",
            "[web:children]\nweb_child\n\n[web_child]\nh\n",
        )
        _write(tmp_path, "playbooks/site.yml", "---\n- name: play\n  hosts: web_child\n  tasks: []\n")
        _write(tmp_path, "playbooks/group_vars/web.yml", "---\nx: A\n")
        _write(tmp_path, "group_vars/web_child.yml", "---\nx: B\n")
        result = _run_l034(tmp_path, "web_child", scan_base=str(tmp_path), playbook="playbooks/site.yml")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/web_child.yml", "x")}

    def test_inventory_group_var_outranks_playbook_all(self, tmp_path: Path) -> None:
        """Inventory ``group_vars/<group>`` beats playbook ``group_vars/all``.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory/inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        h:\n",
        )
        _write(tmp_path, "inventory/group_vars/web.yml", "---\ncolor: green\n")
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        result = _run_l034(tmp_path, "h")
        assert result.verdict is True
        assert _reported(result) == {("group_vars/all.yml", "color")}


class TestUploadedScanFiles:
    """Discovery when the native validator receives files instead of a tree."""

    @staticmethod
    def _files() -> dict[str, bytes]:
        """Return uploaded file contents for a small project.

        Returns:
            Scan-base-relative POSIX path -> content.
        """
        return {
            "playbook.yml": b"---\n- name: play\n  hosts: h\n  tasks: []\n",
            "inventory.yml": b"---\nall:\n  children:\n    web:\n      hosts:\n        h:\n",
            "group_vars/all.yml": b"---\ncolor: blue\n",
            "group_vars/web.yml": b"---\ncolor: green\n",
        }

    def test_discover_inventory_reads_uploaded_files(self, tmp_path: Path) -> None:
        """Uploaded contents are discovered when the scan tree is unreadable.

        Args:
            tmp_path: Temporary project directory.
        """
        scan_base = tmp_path / "scan"
        scan_base.mkdir()
        inventory = discover_inventory("playbook.yml", base_dir=str(scan_base), files=self._files())
        assert inventory is not None
        assert inventory.all_hosts() == {"h"}
        assert inventory.groups_for_host("h") == {"all": 0, "web": 1}

    def test_uploaded_files_win_over_stale_disk(self, tmp_path: Path) -> None:
        """The authoritative uploaded snapshot wins over a stale working tree.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        h:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: stale\n")
        files = self._files()
        files["group_vars/web.yml"] = b"---\ncolor: fresh\n"
        inventory = discover_inventory("playbook.yml", base_dir=str(tmp_path), files=files)
        assert inventory is not None
        web = [d.value for d in inventory.definitions_for_host("h") if d.file == "group_vars/web.yml"]
        assert web == ["fresh"]

    def test_uploaded_snapshot_ignores_disk_only_vars_file(self, tmp_path: Path) -> None:
        """A disk-only vars file cannot change a native validator finding.

        Args:
            tmp_path: Temporary project directory.
        """
        _write(
            tmp_path,
            "inventory.yml",
            "---\nall:\n  children:\n    web:\n      hosts:\n        h:\n",
        )
        _write(tmp_path, "playbook.yml", "---\n- name: play\n  hosts: h\n  tasks: []\n")
        _write(tmp_path, "group_vars/all.yml", "---\ncolor: blue\n")
        _write(tmp_path, "group_vars/web.yml", "---\ncolor: green\n")
        files = {
            "playbook.yml": b"---\n- name: play\n  hosts: h\n  tasks: []\n",
            "inventory.yml": b"---\nall:\n  children:\n    web:\n      hosts:\n        h:\n",
            "group_vars/all.yml": b"---\ncolor: blue\n",
        }
        inventory = discover_inventory("playbook.yml", base_dir=str(tmp_path), files=files)
        assert inventory is not None
        assert unused_inventory_overrides(inventory, {"h"}) == []
        result = _run_l034(tmp_path, "h", files=files)
        assert result.verdict is False

    def test_l034_reads_graph_scan_files(self, tmp_path: Path) -> None:
        """L034 uses the files carried on the graph when disk has no tree.

        Args:
            tmp_path: Temporary project directory.
        """
        scan_base = tmp_path / "scan"
        scan_base.mkdir()
        result = _run_l034(tmp_path, "h", relative=True, scan_base=str(scan_base), files=self._files())
        assert result.verdict is True
        assert _reported(result) == {("group_vars/all.yml", "color")}

    def test_native_graph_run_receives_uploaded_files(self, tmp_path: Path) -> None:
        """The native validator forwards uploaded files to the graph rules.

        Args:
            tmp_path: Temporary project directory.
        """
        from apme_engine.daemon.native_validator_server import _run_graph

        scan_base = tmp_path / "scan"
        scan_base.mkdir()
        graph, _playbook_id = _graph_for(tmp_path, "h", relative=True, scan_base=str(scan_base))
        result = _run_graph(json.dumps(graph.to_dict()).encode("utf-8"), source_files=self._files())
        l034 = [v for v in result.violations if v.get("rule_id") == "L034"]
        assert l034
        assert {v.get("file") for v in l034} == {"group_vars/all.yml"}
