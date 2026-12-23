"""Regression tests for nested collection discovery and graph inputs (#1123).

Collections installed under ``collections/ansible_collections/<ns>/<name>``
must reach the collection-scoped graph rules, both when the enclosing
repository is scanned and when each collection root is scanned directly.
Plugin Python files under ``plugins/filter`` must reach the plugin
code-quality rules (L089, L090) as Python plugin nodes.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apme_engine.graph.content_graph import ContentGraph
from apme_engine.graph.content_model import NodeType
from apme_engine.graph.scanner import graph_report_to_violations, load_graph_rules
from apme_engine.graph.scanner import scan as graph_scan
from apme_engine.graph.types import ViolationDict
from apme_engine.runner import run_scan

TRIGGER = "sample/trigger"
CONTROL = "sample/control"

_TYPED_FILTER = '''"""Short, fully typed filter plugin."""


def identity(value: str) -> str:
    """Return the supplied value."""
    return value


class FilterModule:
    """Expose the fixture filter."""

    def filters(self) -> dict[str, object]:
        """Return the available filters."""
        return {"identity": identity}
'''

_UNTYPED_FILTER = '''"""Long filter plugin with untyped helpers."""


def identity(value):
    """Return the supplied value."""
    return value


class FilterModule:
    """Expose the fixture filter."""

    def filters(self):
        """Return the available filters."""
        return {"identity": identity}

''' + "".join(
    f'''

def operation_{i:03d}(value):
    """Apply fixture operation {i:03d}."""
    return value + "{i:03d}"
'''
    for i in range(120)
)


def _native_rules_dir() -> Path:
    import apme_engine.graph.rules as rules_pkg

    return Path(rules_pkg.__file__).parent


def _scan(
    target: Path, data_dir: Path, dependency_dir: str = "", owned_only: bool = True
) -> tuple[ContentGraph, list[ViolationDict]]:
    context = run_scan(str(target), str(data_dir), include_scandata=True, dependency_dir=dependency_dir)
    assert context.scandata is not None
    graph = getattr(context.scandata, "content_graph", None)
    assert isinstance(graph, ContentGraph)
    rules, _missing = load_graph_rules(rules_dir=str(_native_rules_dir()))
    return graph, graph_report_to_violations(graph_scan(graph, rules, owned_only=owned_only))


def _graph_violations(target: Path, data_dir: Path) -> list[ViolationDict]:
    return _scan(target, data_dir)[1]


def _rule_hits(violations: list[ViolationDict], rule_id: str, needle: str = "") -> list[ViolationDict]:
    hits = []
    for violation in violations:
        if str(violation.get("rule_id", "")) != rule_id:
            continue
        location = f"{violation.get('file', '')} {violation.get('path', '')}"
        if needle and needle not in location:
            continue
        hits.append(violation)
    return hits


def _assert_rule(hits: list[ViolationDict], rule_id: str, expected: bool, where: str) -> None:
    if expected:
        assert hits, f"expected {rule_id} to fire for {where}"
    else:
        assert not hits, f"expected {rule_id} not to fire for {where}, got {hits}"


def _write_collection(
    root: Path,
    *,
    name: str,
    clean: bool,
    runtime: str | None,
    filter_source: str,
) -> Path:
    """Create a minimal collection rooted at ``root/namespace/name``.

    Args:
        root: ``ansible_collections`` parent directory.
        name: Collection name (namespace is ``sample``).
        clean: When True, include every file the collection rules expect.
        runtime: Contents for ``meta/runtime.yml``; None omits the file.
        filter_source: Source of ``plugins/filter/fixture.py``.

    Returns:
        Path to the created collection root.
    """
    collection_root = root / "sample" / name
    (collection_root / "plugins" / "filter").mkdir(parents=True)

    galaxy_lines = ["namespace: sample", f"name: {name}", "version: '1.0.0'" if clean else "version: '0.1.0'"]
    if clean:
        galaxy_lines.append("repository: https://example.com/sample/fixture")
    (collection_root / "galaxy.yml").write_text("\n".join(galaxy_lines) + "\n")

    if clean:
        (collection_root / "LICENSE").write_text("fixture license\n")
        (collection_root / "README.md").write_text("# fixture\n")
        (collection_root / "CHANGELOG.md").write_text("# changelog\n")

    if runtime is not None:
        (collection_root / "meta").mkdir()
        (collection_root / "meta" / "runtime.yml").write_text(runtime)

    (collection_root / "plugins" / "filter" / "fixture.py").write_text(filter_source)
    return collection_root


@pytest.fixture()  # type: ignore[untyped-decorator]
def project(tmp_path: Path) -> Path:
    """Build an Ansible project with two nested collections and a playbook.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        Root directory of the generated project.
    """
    collections_root = tmp_path / "project" / "collections" / "ansible_collections"
    _write_collection(
        collections_root,
        name="trigger",
        clean=False,
        runtime=None,
        filter_source=_UNTYPED_FILTER,
    )
    _write_collection(
        collections_root,
        name="control",
        clean=True,
        runtime="requires_ansible: '>=2.15.0'\n",
        filter_source=_TYPED_FILTER,
    )
    project_root = tmp_path / "project"
    (project_root / "playbook.yml").write_text(
        "- name: fixture\n  hosts: localhost\n  tasks:\n    - name: noop\n"
        "      ansible.builtin.debug:\n        msg: ok\n"
    )
    return project_root


@pytest.fixture()  # type: ignore[untyped-decorator]
def data_dir(tmp_path: Path) -> Path:
    """Provide an empty data directory for the scan.

    Args:
        tmp_path: Pytest-provided temporary directory.

    Returns:
        Empty directory used as the scan data root.
    """
    path = tmp_path / "data"
    path.mkdir()
    return path


METADATA_RULES = ("L087", "L088", "L103", "L104", "L105", "L114")

_VENDORED_MODULE = '''"""Vendored collection module."""

DOCUMENTATION = """
module: vendored
short_description: Fixture module.
"""


def main(value):
    """Return the supplied value."""
    return value
'''

_LONG_TYPED_UTILS = '"""Long but fully typed module utility."""\n' + "".join(
    f"""

def helper_{i:03d}(value: str) -> str:
    \"\"\"Return the supplied value.\"\"\"
    return value
"""
    for i in range(170)
)


def _collection_root(project: Path, name: str) -> Path:
    """Return the vendored collection root for ``name`` inside ``project``.

    Args:
        project: Project root directory.
        name: Collection name (namespace is ``sample``).

    Returns:
        Path to ``<project>/collections/ansible_collections/sample/<name>``.
    """
    return project / "collections" / "ansible_collections" / "sample" / name


class TestCollectionRootTargets:
    """Scanning a collection root directly must produce collection nodes."""

    def test_metadata_rules_fire_on_trigger(self, project: Path, data_dir: Path) -> None:
        """Metadata rules fire on an incomplete collection root.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(_collection_root(project, "trigger"), data_dir)
        for rule_id in METADATA_RULES:
            _assert_rule(_rule_hits(violations, rule_id), rule_id, True, "trigger collection root")

    def test_metadata_rules_clean_on_control(self, project: Path, data_dir: Path) -> None:
        """Metadata rules stay quiet on a complete collection root.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(_collection_root(project, "control"), data_dir)
        for rule_id in METADATA_RULES:
            _assert_rule(_rule_hits(violations, rule_id), rule_id, False, "control collection root")

    def test_plugin_rules_fire_on_trigger(self, project: Path, data_dir: Path) -> None:
        """L089 and L090 fire on an untyped, oversized filter plugin.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(_collection_root(project, "trigger"), data_dir)
        for rule_id in ("L089", "L090"):
            _assert_rule(_rule_hits(violations, rule_id), rule_id, True, "trigger filter plugin")

    def test_plugin_rules_clean_on_control(self, project: Path, data_dir: Path) -> None:
        """L089 and L090 stay quiet on a typed, short filter plugin.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(_collection_root(project, "control"), data_dir)
        for rule_id in ("L089", "L090"):
            _assert_rule(_rule_hits(violations, rule_id), rule_id, False, "control filter plugin")

    def test_plugin_directories_map_to_node_types(self, project: Path, data_dir: Path) -> None:
        """Lookup, action, and module_utils plugin files get their own node types.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        collection_root = _collection_root(project, "trigger")
        expected = {
            "lookup": NodeType.LOOKUP_PLUGIN,
            "action": NodeType.ACTION_PLUGIN,
            "module_utils": NodeType.MODULE_UTILS,
        }
        for plugin_dir in expected:
            directory = collection_root / "plugins" / plugin_dir
            directory.mkdir()
            (directory / "fixture.py").write_text(_UNTYPED_FILTER)

        graph, violations = _scan(collection_root, data_dir)
        node_types = {node.file_path: node.node_type for node in graph.nodes()}
        for plugin_dir, node_type in expected.items():
            rel_path = f"plugins/{plugin_dir}/fixture.py"
            assert node_types.get(rel_path) == node_type
            _assert_rule(_rule_hits(violations, "L089", rel_path), "L089", True, rel_path)

    def test_l090_skips_module_utils(self, project: Path, data_dir: Path) -> None:
        """A large typed module_utils file is not an L090 entry-file violation.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        collection_root = _collection_root(project, "trigger")
        directory = collection_root / "plugins" / "module_utils"
        directory.mkdir()
        (directory / "helpers.py").write_text(_LONG_TYPED_UTILS)

        _graph, violations = _scan(collection_root, data_dir)
        _assert_rule(_rule_hits(violations, "L089", "helpers.py"), "L089", False, "typed module_utils")
        _assert_rule(_rule_hits(violations, "L090", "helpers.py"), "L090", False, "module_utils helper")

    def test_rejects_paths_escaping_collection_root(self, project: Path, data_dir: Path) -> None:
        """FILES.json entries outside the collection are not read.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        collection_root = _collection_root(project, "trigger")
        outside = project.parent / "outside.py"
        outside.write_text(_UNTYPED_FILTER)
        traversal = os.path.relpath(outside, collection_root)
        link = collection_root / "plugins" / "filter" / "link.py"
        link.symlink_to(outside)
        files_json = {
            "format": 1,
            "files": [
                {"name": "plugins/filter/fixture.py"},
                {"name": f"plugins/filter/{traversal}"},
                {"name": "plugins/filter/link.py"},
            ],
        }
        (collection_root / "FILES.json").write_text(json.dumps(files_json))

        graph, _violations = _scan(collection_root, data_dir)
        paths = {node.file_path for node in graph.nodes()}
        assert "plugins/filter/fixture.py" in paths
        assert not any("outside.py" in path for path in paths)
        assert "plugins/filter/link.py" not in paths

    def test_collection_root_roles_use_fqcn(self, project: Path, data_dir: Path) -> None:
        """Roles in a collection root are named ``ns.collection.role``, not by path.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        collection_root = _collection_root(project, "trigger")
        tasks = collection_root / "roles" / "myrole" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "main.yml").write_text("- name: noop\n  ansible.builtin.debug:\n    msg: ok\n")

        graph, _violations = _scan(collection_root, data_dir)
        role_names = [node.name for node in graph.nodes() if node.node_type == NodeType.ROLE]
        assert role_names
        assert any(name and name.startswith("sample.trigger.") for name in role_names)

    def test_declared_name_wins_over_directory_name(self, tmp_path: Path, data_dir: Path) -> None:
        """A checkout directory is named after the collection's metadata.

        Args:
            tmp_path: Temporary directory for the generated collection.
            data_dir: Scan data directory.
        """
        checkout = tmp_path / "checkout"
        tasks = checkout / "roles" / "myrole" / "tasks"
        tasks.mkdir(parents=True)
        (checkout / "galaxy.yml").write_text("namespace: sample\nname: trigger\nversion: '1.0.0'\n")
        (tasks / "main.yml").write_text("- name: noop\n  ansible.builtin.debug:\n    msg: ok\n")

        graph, _violations = _scan(checkout, data_dir)
        role_names = [node.name for node in graph.nodes() if node.node_type == NodeType.ROLE]
        assert role_names
        assert all(name == "sample.trigger.myrole" for name in role_names)

    def test_vendored_role_uses_its_own_collection_name(self, tmp_path: Path, data_dir: Path) -> None:
        """A role in a vendored child collection keeps that collection's FQCN.

        Args:
            tmp_path: Temporary directory for the generated collection tree.
            data_dir: Scan data directory.
        """
        outer = tmp_path / "outer"
        outer.mkdir()
        (outer / "galaxy.yml").write_text("namespace: sample\nname: outer\nversion: '1.0.0'\n")
        child = outer / "collections" / "ansible_collections" / "sample" / "child"
        tasks = child / "roles" / "child_role" / "tasks"
        tasks.mkdir(parents=True)
        (child / "galaxy.yml").write_text("namespace: sample\nname: child\nversion: '1.0.0'\n")
        (tasks / "main.yml").write_text("- name: noop\n  ansible.builtin.debug:\n    msg: ok\n")

        graph, _violations = _scan(outer, data_dir)
        role_names = [node.name for node in graph.nodes() if node.node_type == NodeType.ROLE]
        assert "sample.child.child_role" in role_names
        assert "sample.outer.child_role" not in role_names


class TestNestedCollectionsInProject:
    """Scanning the enclosing project must reach both nested collections."""

    def test_metadata_rules_fire_on_trigger(self, project: Path, data_dir: Path) -> None:
        """Metadata rules fire for the nested trigger collection only.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(project, data_dir)
        for rule_id in METADATA_RULES:
            _assert_rule(_rule_hits(violations, rule_id, TRIGGER), rule_id, True, "nested trigger collection")
            _assert_rule(_rule_hits(violations, rule_id, CONTROL), rule_id, False, "nested control collection")

    def test_plugin_rules_fire_on_trigger(self, project: Path, data_dir: Path) -> None:
        """Plugin rules fire for the nested trigger collection only.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        violations = _graph_violations(project, data_dir)
        for rule_id in ("L089", "L090"):
            _assert_rule(_rule_hits(violations, rule_id, TRIGGER), rule_id, True, "nested trigger plugin")
            _assert_rule(_rule_hits(violations, rule_id, CONTROL), rule_id, False, "nested control plugin")

    def test_vendored_module_is_still_scanned(self, project: Path, data_dir: Path) -> None:
        """Project loading scans a vendored collection module as a MODULE node.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        modules = _collection_root(project, "trigger") / "plugins" / "modules"
        modules.mkdir()
        (modules / "vendored.py").write_text(_VENDORED_MODULE)
        violations = _graph_violations(project, data_dir)
        _assert_rule(_rule_hits(violations, "L089", "vendored.py"), "L089", True, "vendored module")

    def test_vendored_collection_roles_use_fqcn(self, project: Path, data_dir: Path) -> None:
        """A vendored collection role keeps its collection-qualified name.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
        """
        tasks = _collection_root(project, "trigger") / "roles" / "vendored_role" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "main.yml").write_text("- name: noop\n  ansible.builtin.debug:\n    msg: ok\n")

        graph, _violations = _scan(project, data_dir)
        role_names = [node.name for node in graph.nodes() if node.node_type == NodeType.ROLE]
        assert "sample.trigger.vendored_role" in role_names
        assert "vendored_role" not in role_names


class TestStandaloneProjectRoles:
    """A project role must not inherit collection metadata from an ancestor."""

    def test_ancestor_collection_metadata_does_not_qualify_role(self, tmp_path: Path, data_dir: Path) -> None:
        """An enclosing directory's galaxy.yml does not name a project role.

        Args:
            tmp_path: Temporary directory for the generated tree.
            data_dir: Scan data directory.
        """
        outer = tmp_path / "outer"
        outer.mkdir()
        (outer / "galaxy.yml").write_text("namespace: sample\nname: ancestor\nversion: '1.0.0'\n")
        project = outer / "project"
        tasks = project / "roles" / "myrole" / "tasks"
        tasks.mkdir(parents=True)
        (tasks / "main.yml").write_text("- name: noop\n  ansible.builtin.debug:\n    msg: ok\n")

        graph, _violations = _scan(project, data_dir)
        role_names = [node.name for node in graph.nodes() if node.node_type == NodeType.ROLE]
        assert role_names
        assert all(name and not name.startswith("sample.ancestor") for name in role_names)


class TestExternalCollections:
    """Referenced collections resolve plugin files from their own source tree."""

    def test_external_collection_plugins_resolve(self, project: Path, data_dir: Path, tmp_path: Path) -> None:
        """A dependency collection plugin is analyzed from its installed path.

        Args:
            project: Fixture project directory.
            data_dir: Scan data directory.
            tmp_path: Temporary directory holding the dependency tree.
        """
        dependency_root = tmp_path / "dependencies"
        _write_collection(
            dependency_root / "ansible_collections",
            name="demo",
            clean=False,
            runtime=None,
            filter_source=_UNTYPED_FILTER,
        )
        (dependency_root / ".apme-git-dependencies.json").write_text(json.dumps({"collections": ["sample.demo"]}))

        _graph, violations = _scan(project, data_dir, dependency_dir=str(dependency_root), owned_only=False)
        _assert_rule(_rule_hits(violations, "L089", "sample/demo"), "L089", True, "external collection plugin")


class TestRuntimeMetadataRule:
    """L096 needs a runtime manifest that is present but incomplete."""

    def test_runtime_requires_ansible(self, tmp_path: Path, data_dir: Path) -> None:
        """L096 fires when runtime.yml lacks requires_ansible, for root and nested scans.

        Args:
            tmp_path: Temporary directory for the generated project.
            data_dir: Scan data directory.
        """
        collections_root = tmp_path / "project" / "collections" / "ansible_collections"
        _write_collection(
            collections_root,
            name="trigger",
            clean=True,
            runtime="plugin_routing: {}\n",
            filter_source=_TYPED_FILTER,
        )
        _write_collection(
            collections_root,
            name="control",
            clean=True,
            runtime="requires_ansible: '>=2.15.0'\n",
            filter_source=_TYPED_FILTER,
        )
        project_root = tmp_path / "project"

        for label, target in (
            ("trigger root", collections_root / "sample" / "trigger"),
            ("control root", collections_root / "sample" / "control"),
        ):
            violations = _graph_violations(target, data_dir)
            expected = label == "trigger root"
            _assert_rule(_rule_hits(violations, "L096"), "L096", expected, label)

        violations = _graph_violations(project_root, data_dir)
        _assert_rule(_rule_hits(violations, "L096", TRIGGER), "L096", True, "nested trigger")
        _assert_rule(_rule_hits(violations, "L096", CONTROL), "L096", False, "nested control")
