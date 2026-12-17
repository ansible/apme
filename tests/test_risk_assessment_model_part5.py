"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

import pytest

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import (
    Collection,
    ExecutableType,
    Module,
    ObjectList,
    Role,
    Task,
    TaskFile,
    YAMLDict,
)
from apme_engine.engine.risk_assessment_model import (
    RAMClient,
    _path_to_collection_name,
    _path_to_reversed_version_num,
    _version_to_num,
    action_group_index_name,
    module_index_name,
    role_index_name,
    taskfile_index_name,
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


def test_search_task_empty_name_never_fuzzy_matches(tmp_path: Path) -> None:
    """Tasks with empty names never match fuzzy queries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k6", task_name="", executable_type="")
    task.name = ""
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_task("anything", content_info=info)
    assert result == []


def test_search_task_findings_cache_and_skips(tmp_path: Path) -> None:
    """Findings cache hits avoid loads; bad entries are skipped.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k7", executable_type="")
    findings_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1", "h", "findings.json")
    client.findings_cache[findings_path] = cast(object, {"tasks": ["junk", task]})  # type: ignore[assignment]
    with patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists:
        mock_exists.return_value = True
        with patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load:
            result = client.search_task("k7", is_key=True, content_info=info)
    assert mock_load.call_count == 0
    assert len(result) == 1
    client2 = _make_client(tmp_path)
    client2.findings_cache[findings_path] = client.findings_cache[findings_path]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = None
        assert client2.search_task("other", is_key=True, content_info=info) == []


def test_search_task_max_match_and_falsy_child(tmp_path: Path) -> None:
    """max_match limits tasks and falsy children skip direct appends.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task_one = _make_task(task_key="dup", task_name="n", executable_type="")
    task_two = _make_task(task_key="dup", task_name="n", executable_type="")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task_one, task_two]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_task("dup", is_key=True, content_info=info, max_match=1)
    assert len(result) == 1
    client2 = _make_client(tmp_path)
    task_three = _make_task(task_key="k8", executable="m", executable_type=ExecutableType.MODULE_TYPE)
    findings2 = _make_findings()
    findings2.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task_three]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_module") as mock_mod,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = findings2
        mock_mod.return_value = cast(list[YAMLDict], [{}])
        result2 = client2.search_task("k8", is_key=True, content_info=info)
    assert len(result2) == 1
    assert result2[0]["offspring_objects"] == []


def test_search_action_group_max_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits action group search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_action_group("group/aws", max_match=0) == []


def test_search_action_group_miss(tmp_path: Path) -> None:
    """Unknown groups return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_action_group("group/missing") == []


def test_search_action_group_hit(tmp_path: Path) -> None:
    """Known groups return their indexed entries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    entry = cast(YAMLDict, {"group_name": "group/aws"})
    client.action_group_index = cast(YAMLDict, {"group/aws": [entry]})
    assert client.search_action_group("group/aws") == [entry]


def test_search_action_group_max_match_slice(tmp_path: Path) -> None:
    """max_match truncates long group lists.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    one = cast(YAMLDict, {"group_name": "a"})
    two = cast(YAMLDict, {"group_name": "b"})
    three = cast(YAMLDict, {"group_name": "c"})
    client.action_group_index = cast(YAMLDict, {"group/aws": [one, two, three]})
    assert client.search_action_group("group/aws", max_match=2) == [one, two]
    assert client.search_action_group("group/aws", max_match=10) == [one, two, three]


def test_get_object_by_key_hit(tmp_path: Path) -> None:
    """Matching keys return the object plus defined-in metadata.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    obj_list = ObjectList(items=[mod])
    obj_list.update_dict()
    coll_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "root", "modules.json")
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.ObjectList.from_json") as mock_from,
    ):
        mock_glob.side_effect = lambda pattern: [coll_path] if "collections" in str(pattern) else []
        mock_from.return_value = obj_list
        result = client.get_object_by_key(mod.key)
    assert result is not None
    assert cast(Module, cast(object, result["object"])) is mod
    assert "defined_in" in result


def test_get_object_by_key_miss(tmp_path: Path) -> None:
    """Unknown keys return None.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.ObjectList.from_json") as mock_from,
    ):
        mock_glob.return_value = []
        mock_from.return_value = ObjectList(items=[mod])
        assert client.get_object_by_key(mod.key) is None


def test_get_object_by_key_role_path(tmp_path: Path) -> None:
    """Role-side findings files are also searched.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    obj_list = ObjectList(items=[mod])
    obj_list.update_dict()
    role_path = os.path.join(str(tmp_path), "roles", "findings", "myrole", "1.0", "h", "root", "modules.json")
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.ObjectList.from_json") as mock_from,
    ):
        mock_glob.side_effect = lambda pattern: [] if "collections" in str(pattern) else [role_path]
        mock_from.return_value = obj_list
        result = client.get_object_by_key(mod.key)
    assert result is not None


def test_get_object_by_key_find_miss_in_file(tmp_path: Path) -> None:
    """Files without the key yield None.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    other = _make_module(name="other", fqcn="ns.coll.other")
    obj_list = ObjectList(items=[other])
    obj_list.update_dict()
    coll_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "root", "modules.json")
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.ObjectList.from_json") as mock_from,
    ):
        mock_glob.side_effect = lambda pattern: [coll_path] if "collections" in str(pattern) else []
        mock_from.return_value = obj_list
        assert client.get_object_by_key(mod.key) is None


def test_init_findings_json_list_cache(tmp_path: Path) -> None:
    """Cache combines collection and role findings paths.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = os.path.join(str(tmp_path), "collections", "findings", "a", "1", "h", "findings.json")
    role = os.path.join(str(tmp_path), "roles", "findings", "b", "1", "h", "findings.json")
    with patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob:
        mock_glob.side_effect = lambda pattern: [coll] if "collections" in str(pattern) else [role]
        client._init_findings_json_list_cache()
    assert client._findings_json_list_cache == [coll, role]


def test_search_findings_empty_name_raises(tmp_path: Path) -> None:
    """Empty target names raise ValueError.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client._findings_json_list_cache = ["x"]
    with pytest.raises(ValueError):
        client._search_findings("", "1.0")


def test_search_findings_cache_hit(tmp_path: Path) -> None:
    """Cached findings searches return without scanning.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    import json as _json

    findings = _make_findings()
    args_str = _json.dumps(["ns.coll", "1.0", None])
    client._findings_json_list_cache = ["x"]
    client._findings_search_cache[args_str] = cast(object, findings)  # type: ignore[assignment]
    assert client._search_findings("ns.coll", "1.0") is findings


def test_search_findings_single_match(tmp_path: Path) -> None:
    """A single matching path loads and caches its findings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    other = os.path.join(str(tmp_path), "collections", "findings", "other", "2.0", "h", "findings.json")
    client._findings_json_list_cache = [path, other]
    findings = _make_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client._search_findings("ns.coll", "*")
    assert result is findings


def test_search_findings_version_filter_skips(tmp_path: Path) -> None:
    """Version-filtered searches skip non-matching versions.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "9.9", "h", "findings.json")
    client._findings_json_list_cache = [path]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.return_value = False
        mock_load.return_value = None
        result = client._search_findings("ns.coll", "1.0")
    assert result is None


def test_search_findings_type_filter(tmp_path: Path) -> None:
    """Type filters skip non-matching entries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    client._findings_json_list_cache = [path]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.return_value = False
        mock_load.return_value = None
        result = client._search_findings("ns.coll", "*", target_type="collection")
    assert result is None


def test_search_findings_empty_version_defaults_star(tmp_path: Path) -> None:
    """Empty versions behave like wildcard searches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    client._findings_json_list_cache = [path]
    findings = _make_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        assert client._search_findings("ns.coll", "") is findings


def test_search_findings_multiple_picks_newest(tmp_path: Path) -> None:
    """Multiple matches select the newest mtime path.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    old = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    new = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h2", "findings.json")
    client._findings_json_list_cache = [old, new]
    findings = _make_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.getmtime") as mock_mtime,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_mtime.side_effect = lambda p: 200.0 if str(p) == new else 100.0
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client._search_findings("ns.coll", "*")
        assert mock_load.call_args[0][0] == new
    assert result is findings


def test_search_findings_multiple_first_newest(tmp_path: Path) -> None:
    """The first path wins when it already has the newest mtime.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    first = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    second = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h2", "findings.json")
    client._findings_json_list_cache = [first, second]
    findings = _make_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.getmtime") as mock_mtime,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_mtime.side_effect = lambda p: 300.0 if str(p) == first else 100.0
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client._search_findings("ns.coll", "*")
        assert mock_load.call_args[0][0] == first
    assert result is findings


def test_search_findings_inits_cache_when_empty(tmp_path: Path) -> None:
    """Empty list caches trigger a glob-backed initialization.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client._findings_json_list_cache == []
    path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "h", "findings.json")
    findings = _make_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.safe_glob") as mock_glob,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.RAMClient._load_findings") as mock_load,
    ):
        mock_glob.side_effect = lambda pattern: [path] if "collections" in str(pattern) else []
        mock_exists.return_value = True
        mock_load.return_value = findings
        assert client._search_findings("ns.coll", "*") is findings
    assert client._findings_json_list_cache == [path]


def test_load_findings_from_file(tmp_path: Path) -> None:
    """File paths load findings.json from their directory.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    target = tmp_path / "out" / "findings.json"
    with patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load:
        mock_load.return_value = findings
        assert client._load_findings(str(target)) is findings
        assert mock_load.call_args[1]["fpath"] == os.path.join(str(tmp_path / "out"), "findings.json")


def test_load_findings_from_dir(tmp_path: Path) -> None:
    """Directory paths append findings.json before loading.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    target = tmp_path / "outdir"
    with patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load:
        mock_load.return_value = findings
        assert client._load_findings(str(target)) is findings
        assert mock_load.call_args[1]["fpath"] == os.path.join(str(target), "findings.json")


def test_save_findings_empty_dir_raises(tmp_path: Path) -> None:
    """Empty output directories raise ValueError.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with pytest.raises(ValueError):
        client.save_findings(_make_findings(), "")


def test_save_findings_creates_dir(tmp_path: Path) -> None:
    """Missing directories are created and findings.json is written.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out_dir = str(tmp_path / "newdir" / "nested")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": {}, "mappings": {}})
    client.save_findings(findings, out_dir)
    assert os.path.exists(os.path.join(out_dir, "findings.json"))


def test_save_findings_existing_dir(tmp_path: Path) -> None:
    """Existing directories are reused without recreation errors.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out_dir = str(tmp_path / "exists")
    os.makedirs(out_dir)
    client.save_findings(_make_findings(), out_dir)
    assert os.path.exists(os.path.join(out_dir, "findings.json"))


def test_save_index_roundtrip(tmp_path: Path) -> None:
    """Saved indices load back the same content.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.save_index(cast(YAMLDict, {"k": "v"}), module_index_name)
    assert client.load_index(module_index_name) == {"k": "v"}
    client.save_index(cast(YAMLDict, {"k2": "v2"}), module_index_name)
    assert client.load_index(module_index_name) == {"k2": "v2"}


def test_load_index_missing_returns_empty(tmp_path: Path) -> None:
    """Missing index files load as empty dicts.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.load_index("does-not-exist.json") == {}


def test_index_wrapper_delegation(tmp_path: Path) -> None:
    """Typed wrappers delegate to save_index and load_index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    payload = cast(YAMLDict, {"x": "y"})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_index") as mock_save:
        client.save_module_index(payload)
        assert mock_save.call_args[0][1] == module_index_name
        client.save_role_index(payload)
        assert mock_save.call_args[0][1] == role_index_name
        client.save_taskfile_index(payload)
        assert mock_save.call_args[0][1] == taskfile_index_name
        client.save_action_group_index(payload)
        assert mock_save.call_args[0][1] == action_group_index_name
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_index") as mock_load:
        mock_load.return_value = payload
        assert client.load_module_index() == payload
        assert mock_load.call_args[0][0] == module_index_name
        assert client.load_role_index() == payload
        assert client.load_taskfile_index() == payload
        assert client.load_action_group_index() == payload


def test_save_error_empty_dir_raises(tmp_path: Path) -> None:
    """Empty output directories raise ValueError for errors.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with pytest.raises(ValueError):
        client.save_error("boom", "")


def test_save_error_writes_file(tmp_path: Path) -> None:
    """Error text lands in error.log inside new directories.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out_dir = str(tmp_path / "errdir")
    client.save_error("boom", out_dir)
    assert (Path(out_dir) / "error.log").read_text() == "boom"


def test_save_error_existing_dir(tmp_path: Path) -> None:
    """Existing directories accept additional error writes.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out_dir = str(tmp_path / "errexists")
    os.makedirs(out_dir)
    client.save_error("again", out_dir)
    assert (Path(out_dir) / "error.log").read_text() == "again"


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "case",
    [
        ("unknown", 0.0),
        ("1", 1.0),
        ("1.2", 1.002),
        ("2.0.1", 2.000001),
        ("1.2.3-suffix", 1.002003),
        ("abc", 0.0),
        ("1.x.3", 1.000003),
        ("", 0.0),
    ],
)
def test_version_to_num_cases(case: tuple[str, float]) -> None:
    """Version strings convert to comparable numbers.

    Args:
        case: Version string paired with its expected numeric value.
    """
    ver, expected = case
    assert _version_to_num(ver) == pytest.approx(expected)


def test_version_to_num_two_parts_nonnumeric_minor() -> None:
    """Non-numeric minor versions contribute only the major part."""
    assert _version_to_num("3.x") == 3.0


def test_version_to_num_nonnumeric_patch() -> None:
    """Non-numeric patch versions keep major and minor parts."""
    assert _version_to_num("1.2.x") == pytest.approx(1.002)


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("path", "expected"),
    [
        ("/r/collections/findings/ns.coll/2.0.0/hash/findings.json", -2.0),
        (r"C:\r\collections\findings\ns.coll\2.0.0\hash\findings.json", -2.0),
        ("/r/roles/findings/findings/2.0.0/hash/findings.json", -2.0),
        (r"C:\r\roles\findings\findings\2.0.0\hash\findings.json", -2.0),
        ("findings/ns.coll/2.0.0/hash/findings.json", -2.0),
        (r"findings\ns.coll\2.0.0\hash\findings.json", -2.0),
        (r"\\server\share\findings\ns.coll\2.0.0\hash\findings.json", -2.0),
        ("C:/r/collections/findings/ns.coll/2.0.0/hash/findings.json", -2.0),
        ("C:/r\\collections/findings\\ns.coll/2.0.0\\hash/findings.json", -2.0),
        ("findings/findings/2.0.0/hash/findings.json", -2.0),
        ("/srv/findings/findings/ns.coll/2.0.0/hash/findings.json", -2.0),
        ("//server/share/findings/ns.coll/2.0.0/hash/findings.json", -2.0),
        ("/ram/collections/findings/findings/1.0.0/1a2b/root/modules.json", -1.0),
        (r"C:\ram\roles\findings\findings\main\hash\root\tasks.json", 0.0),
        ("/ram/collections/findings/ns.coll/unknown/hash/findings.json", 0.0),
    ],
)
def test_path_to_reversed_version_num(path: str, expected: float) -> None:
    """Higher versions sort first via negated numbers.

    Args:
        path: POSIX or Windows findings path.
        expected: Expected negated version number.
    """
    assert _path_to_reversed_version_num(path) == pytest.approx(expected)


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("path", "expected"),
    [
        ("/r/collections/findings/ns.coll/1.0/hash/findings.json", "ns.coll"),
        (r"C:\r\collections\findings\ns.coll\1.0\hash\findings.json", "ns.coll"),
        ("/r/roles/findings/findings/1.0/hash/findings.json", "findings"),
        (r"C:\r\roles\findings\findings\1.0\hash\findings.json", "findings"),
        ("findings/ns.coll/1.0/hash/findings.json", "ns.coll"),
        (r"findings\ns.coll\1.0\hash\findings.json", "ns.coll"),
        (r"\\server\share\findings\ns.coll\1.0\hash\findings.json", "ns.coll"),
        ("C:/r/collections/findings/ns.coll/1.0/hash/findings.json", "ns.coll"),
        ("C:/r\\collections/findings\\ns.coll/1.0\\hash/findings.json", "ns.coll"),
        ("findings/findings/1.0/hash/findings.json", "findings"),
        ("/srv/findings/findings/ns.coll/1.0/hash/findings.json", "ns.coll"),
        ("//server/share/findings/ns.coll/1.0/hash/findings.json", "ns.coll"),
        ("/ram/collections/findings/findings/1.0.0/1a2b/root/modules.json", "findings"),
        (r"C:\ram\roles\findings\findings\main\hash\root\tasks.json", "findings"),
        ("/ram/collections/findings/ns.coll/unknown/hash/findings.json", "ns.coll"),
    ],
)
def test_path_to_collection_name(path: str, expected: str) -> None:
    """Collection names extract from findings paths.

    Args:
        path: POSIX or Windows findings path.
        expected: Expected collection or role name.
    """
    assert _path_to_collection_name(path) == expected


def test_path_helpers_without_findings_marker() -> None:
    """Paths without a findings marker yield neutral values instead of failing."""
    path = r"C:\tmp\ns.coll\1.0\hash\findings.json"
    assert _path_to_collection_name(path) == ""
    assert _path_to_reversed_version_num(path) == 0.0
    short_path = "/r/collections/findings/ns.coll"
    assert _path_to_collection_name(short_path) == ""
    assert _path_to_reversed_version_num(short_path) == 0.0
