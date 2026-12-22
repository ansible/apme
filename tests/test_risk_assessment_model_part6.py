"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.metadata_models import (
    ActionGroupMetadata,
    ModuleMetadata,
    RoleMetadata,
    TaskFileMetadata,
)
from apme_engine.engine.models import (
    Collection,
    Module,
    ObjectList,
    Role,
    Task,
    TaskFile,
    YAMLDict,
)
from apme_engine.engine.risk_assessment_model import (
    RAMClient,
    sort_by_version,
)


def _make_module(
    name: str = "mymod",
    fqcn: str = "ns.coll.mymod",
    defined_in: str = "lib/mymod.py",
    collection: str = "ns.coll",
) -> Module:
    """Build a minimal Module for registrar and search tests.

    Args:
        name: Short module name.
        fqcn: Fully qualified module name.
        defined_in: Path where the module is defined.
        collection: Collection the module belongs to.

    Returns:
        Configured Module instance.
    """
    mod = Module(name=name, fqcn=fqcn, collection=collection, defined_in=defined_in)
    mod.key = "module collection:" + collection + "#module:" + fqcn
    return mod


def _make_role(
    name: str = "myrole",
    fqcn: str = "ns.coll.myrole",
    defined_in: str = "roles/myrole",
    collection: str = "ns.coll",
) -> Role:
    """Build a minimal Role for registrar and search tests.

    Args:
        name: Role name.
        fqcn: Fully qualified role name.
        defined_in: Path where the role is defined.
        collection: Collection the role belongs to.

    Returns:
        Configured Role instance.
    """
    role = Role(name=name, fqcn=fqcn, defined_in=defined_in, collection=collection)
    role.key = "role collection:" + collection + "#role:" + fqcn
    return role


def _make_taskfile(taskfile_key: str = "taskfile collection:ns.coll#taskfile:tasks/main.yml") -> TaskFile:
    """Build a minimal TaskFile with the given key.

    Args:
        taskfile_key: Full taskfile key string.

    Returns:
        Configured TaskFile instance.
    """
    taskfile = TaskFile(name="main.yml", defined_in="tasks/main.yml", key=taskfile_key)
    return taskfile


def _make_task(
    task_key: str = "task collection:ns.coll#task:[0]",
    task_name: str = "do thing",
    executable: str = "ns.coll.mymod",
    executable_type: str = "Module",
    defined_in: str = "tasks/main.yml",
) -> Task:
    """Build a minimal Task for search tests.

    Args:
        task_key: Full task key string.
        task_name: Human-readable task name.
        executable: Executable reference (module/role/taskfile).
        executable_type: One of Module, Role, TaskFile, or unknown.
        defined_in: Path where the task is defined.

    Returns:
        Configured Task instance.
    """
    task = Task(name=task_name, executable=executable, executable_type=executable_type, defined_in=defined_in)
    task.key = task_key
    return task


def _make_collection(collection_name: str = "ns.coll") -> Collection:
    """Build a minimal Collection with the given name.

    Args:
        collection_name: Collection name.

    Returns:
        Configured Collection instance.
    """
    coll = Collection(name=collection_name)
    coll.key = "collection collection:" + collection_name
    return coll


def _make_findings(
    type_name: str = "collection",
    target_name: str = "ns.coll",
    version: str = "1.0.0",
    hash_value: str = "abc123",
) -> Findings:
    """Build Findings with standard metadata and empty definitions.

    Args:
        type_name: Load type string.
        target_name: Target name string.
        version: Target version string.
        hash_value: Target content hash string.

    Returns:
        Findings instance with metadata set.
    """
    meta: YAMLDict = {"type": type_name, "name": target_name, "version": version, "hash": hash_value}
    return Findings(metadata=meta, root_definitions=cast(YAMLDict, {"definitions": {}, "mappings": {}}))


def _make_client(root: Path) -> RAMClient:
    """Build a RAMClient rooted at the given directory.

    Args:
        root: Root directory for RAM data files.

    Returns:
        RAMClient with empty indices.
    """
    return RAMClient(root_dir=str(root))


def test_sort_by_version_groups_and_orders() -> None:
    """Paths group by collection with newest versions first."""
    base = "/r/collections/findings"
    paths = [
        base + "/b/1.0.0/h/findings.json",
        base + "/a/2.0.0/h/findings.json",
        base + "/a/1.0.0/h/findings.json",
        base + "/b/2.0.0/h/findings.json",
    ]
    ordered = sort_by_version(paths)
    assert ordered[0] == base + "/a/2.0.0/h/findings.json"
    assert ordered[1] == base + "/a/1.0.0/h/findings.json"
    assert ordered[2] == base + "/b/2.0.0/h/findings.json"
    assert ordered[3] == base + "/b/1.0.0/h/findings.json"


def test_sort_by_version_empty() -> None:
    """Empty path lists sort to empty lists."""
    assert sort_by_version([]) == []


def test_sort_by_version_windows_paths() -> None:
    """Backslash-separated findings paths sort by collection and version."""
    base = r"C:\ram\collections\findings"
    paths = [
        base + r"\b\1.0.0\h\findings.json",
        base + r"\a\2.0.0\h\findings.json",
        base + r"\a\1.0.0\h\findings.json",
        base + r"\b\2.0.0\h\findings.json",
    ]
    ordered = sort_by_version(paths)
    assert ordered == [
        base + r"\a\2.0.0\h\findings.json",
        base + r"\a\1.0.0\h\findings.json",
        base + r"\b\2.0.0\h\findings.json",
        base + r"\b\1.0.0\h\findings.json",
    ]


def test_sort_by_version_target_named_findings() -> None:
    """Targets named findings do not shift collection or version parsing."""
    base = r"C:\ram\roles\findings"
    paths = [
        base + r"\findings\1.0.0\h\findings.json",
        base + r"\findings\2.0.0\h\findings.json",
        base + r"\other\1.5.0\h\findings.json",
    ]
    ordered = sort_by_version(paths)
    assert ordered == [
        base + r"\findings\2.0.0\h\findings.json",
        base + r"\findings\1.0.0\h\findings.json",
        base + r"\other\1.5.0\h\findings.json",
    ]
    root_paths = [
        base + r"\findings\1.0.0\1a2b\root\modules.json",
        base + r"\findings\2.0.0\2c3d\root\modules.json",
        base + r"\other\1.5.0\3e4f\root\modules.json",
    ]
    assert sort_by_version(root_paths) == [
        base + r"\findings\2.0.0\2c3d\root\modules.json",
        base + r"\findings\1.0.0\1a2b\root\modules.json",
        base + r"\other\1.5.0\3e4f\root\modules.json",
    ]
    ancestor = "/home/findings/a/b/c/root/collections/findings/ns.coll/1.0/hash/findings.json"
    assert sort_by_version([ancestor, ancestor.replace("ns.coll", "other")]) == [
        ancestor,
        ancestor.replace("ns.coll", "other"),
    ]


def test_register_module_index_mismatch_appends(tmp_path: Path) -> None:
    """Differing existing module entries append the new metadata.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    findings = _make_findings()
    other_meta = ModuleMetadata.from_module(
        mod, cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "9.9", "hash": "h"})
    )
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = {"mymod": [other_meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
            defs = cast(YAMLDict, {"modules": [mod]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 1


def test_register_module_index_routing_mismatch_appends(tmp_path: Path) -> None:
    """Differing routing entries append the new redirect metadata.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": "ns.coll.newmod"}}}})
    findings = _make_findings()
    existing = cast(YAMLDict, {"fqcn": "other.mod", "type": "c", "name": "x", "version": "1", "hash": "h"})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"oldmod": [existing]})
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
            defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 1


def test_register_module_index_routing_object_duplicate(tmp_path: Path) -> None:
    """Routing ModuleMetadata objects compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": "ns.coll.newmod"}}}})
    findings = _make_findings()
    existing = ModuleMetadata.from_routing("ns.coll.newmod", findings.metadata)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = {"oldmod": [existing]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
            defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_mismatch_appends(tmp_path: Path) -> None:
    """Differing existing role entries append the new metadata.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    findings = _make_findings()
    other_meta = RoleMetadata.from_role(
        role, cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "9.9", "hash": "h"})
    )
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_role_index") as mock_load:
        mock_load.return_value = {"ns.coll.myrole": [other_meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
            defs = cast(YAMLDict, {"roles": [role]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_role_index_to_ram(findings)
    assert mock_save.call_count == 1


def test_register_taskfile_index_mismatch_appends(tmp_path: Path) -> None:
    """Differing existing taskfile entries append the new metadata.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    findings = _make_findings()
    other_meta = TaskFileMetadata.from_taskfile(taskfile, findings.metadata)
    other_meta.version = "9.9"
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_taskfile_index") as mock_load:
        mock_load.return_value = {taskfile.key: [other_meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
            defs = cast(YAMLDict, {"taskfiles": [taskfile]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_taskfile_index_to_ram(findings)
    assert mock_save.call_count == 1


def test_register_action_group_mismatch_appends(tmp_path: Path) -> None:
    """Differing action group entries append new metadata for both names.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": [_make_module()]}})
    findings = _make_findings()
    short_meta = ActionGroupMetadata()
    short_meta.group_name = "group/aws"
    short_meta.type = "collection"
    short_meta.name = "ns.coll"
    short_meta.version = "9.9"
    short_meta.hash = "h"
    fq_meta = ActionGroupMetadata()
    fq_meta.group_name = "group/ns.coll.aws"
    fq_meta.type = "collection"
    fq_meta.name = "ns.coll"
    fq_meta.version = "9.9"
    fq_meta.hash = "h"
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_action_group_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"group/aws": [short_meta], "group/ns.coll.aws": [fq_meta]})
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
            defs = cast(YAMLDict, {"collections": [coll]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 1


def test_search_module_exact_miss_with_findings(tmp_path: Path) -> None:
    """Exact searches miss when findings hold a different FQCN.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module(name="different", fqcn="ns.coll.different")
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"modules": [mod]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = findings
        assert client.search_module("ns.coll.mymod", exact_match=True) == []


def test_search_module_fuzzy_miss_with_findings(tmp_path: Path) -> None:
    """Fuzzy searches miss when no FQCN component matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module(name="different", fqcn="ns.coll.different")
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"modules": [mod]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = findings
        assert client.search_module("mymod") == []


def test_search_role_exact_hit(tmp_path: Path) -> None:
    """Exact role searches hit on full FQCN equality.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(fqcn="ns.coll.myrole")
    client.role_index = cast(
        YAMLDict, {"ns.coll.myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"roles": [role]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_tf.return_value = []
        result = client.search_role("ns.coll.myrole", exact_match=True)
    assert len(result) == 1


def test_search_role_fuzzy_miss_with_findings(tmp_path: Path) -> None:
    """Fuzzy role searches miss when findings hold another role.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(name="other", fqcn="ns.coll.other")
    client.role_index = cast(
        YAMLDict, {"myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"roles": [role]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_tf.return_value = []
        assert client.search_role("myrole") == []


def test_search_taskfile_key_mismatch(tmp_path: Path) -> None:
    """Taskfile searches miss when findings hold another key.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    wanted = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    other = "taskfile collection:ns.coll#taskfile:tasks/other.yml"
    taskfile = _make_taskfile(other)
    client.taskfile_index = cast(
        YAMLDict, {wanted: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"taskfiles": [taskfile]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_task") as mock_task,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_task.return_value = []
        assert client.search_taskfile(wanted, is_key=True) == []


def test_search_task_load_not_findings(tmp_path: Path) -> None:
    """Task searches skip non-Findings loads gracefully.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = None
        assert client.search_task("whatever", is_key=True, content_info=info) == []


def test_search_findings_version_filter_returns_match(tmp_path: Path) -> None:
    """Version-filtered searches return the row with the matching version.

    Guards the ``target_version`` comparison: the path version must be
    compared against the requested version, not the target name, so a
    filtered search finds its row while other versions are skipped.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    other = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "2.0", "h2", "findings.json")
    client._findings_json_list_cache = [path, other]
    findings = _make_findings(version="1.0")
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.side_effect = lambda p: bool(p)
        mock_load.return_value = findings
        result = client._search_findings("ns.coll", "1.0")
    assert result is findings
    assert mock_load.call_args[0][0] == path


def test_search_findings_skips_short_path(tmp_path: Path) -> None:
    """Findings paths too short to index into are skipped, not crashed on.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client._findings_json_list_cache = ["short.json"]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.side_effect = lambda p: bool(p)
        mock_load.return_value = None
        assert client._search_findings("ns.coll", "*") is None
    assert mock_load.call_count == 0


def test_get_object_by_key_skips_short_path(tmp_path: Path) -> None:
    """Object JSON paths too short to index into are skipped, not crashed on.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    obj_list = ObjectList(items=[mod])
    obj_list.update_dict()
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.ObjectList.from_json") as mock_from,
    ):
        # Short enough (< 6 segments) to hit the guard, but shaped so the
        # version sort key derivation does not crash first.
        mock_glob.side_effect = lambda pattern: ["findings/n/1"] if "collections" in str(pattern) else []
        mock_from.return_value = obj_list
        assert client.get_object_by_key(mod.key) is None
