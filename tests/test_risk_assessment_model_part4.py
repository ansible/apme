"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import (
    Collection,
    ExecutableType,
    Module,
    Role,
    Task,
    TaskFile,
    YAMLDict,
)
from apme_engine.engine.risk_assessment_model import (
    RAMClient,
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


def test_search_role_skips_non_role_and_max_match(tmp_path: Path) -> None:
    """Non-Role definitions are skipped and max_match limits output.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(fqcn="ns.coll.myrole")
    client.role_index = cast(
        YAMLDict, {"ns.coll.myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"roles": ["junk", role, role]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_tf.return_value = []
        result = client.search_role("ns.coll.myrole", max_match=1)
    assert len(result) == 1


def test_search_role_falsy_child_offspring(tmp_path: Path) -> None:
    """Falsy taskfile children skip the direct append but still collect.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(fqcn="ns.coll.myrole")
    role.taskfiles = [_make_taskfile()]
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
        mock_tf.return_value = cast(list[YAMLDict], [{}])
        result = client.search_role("ns.coll.myrole")
    assert len(result) == 1


def test_make_taskfile_key_candidates_empty(tmp_path: Path) -> None:
    """Empty from_path yields no candidates.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.make_taskfile_key_candidates("tasks/a.yml", "", "k") == []


def test_make_taskfile_key_candidates_simple(tmp_path: Path) -> None:
    """Sibling references yield a single candidate key.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    cands = client.make_taskfile_key_candidates("other.yml", "/repo/tasks/main.yml", "taskfile k")
    assert len(cands) == 1
    assert "other.yml" in cands[0]


def test_make_taskfile_key_candidates_roles(tmp_path: Path) -> None:
    """Role-relative references yield two candidate keys.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    cands = client.make_taskfile_key_candidates(
        "roles/other/tasks/x.yml", "/repo/roles/myrole/tasks/main.yml", "taskfile k"
    )
    assert len(cands) == 2


def test_search_taskfile_max_match_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits taskfile search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_taskfile("x", is_key=True, max_match=0) == []


def test_search_taskfile_requires_from_path(tmp_path: Path) -> None:
    """Non-key lookups without from_path return nothing.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_taskfile("tasks/a.yml") == []


def test_search_taskfile_cache_hit(tmp_path: Path) -> None:
    """Cached taskfile searches return directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = _make_client(tmp_path)
    args_str = _json.dumps(["k", "", "", -1, True])
    cached = cast(YAMLDict, {"type": "taskfile"})
    client.taskfile_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_taskfile("k", is_key=True) == [cached]


def test_search_taskfile_index_miss(tmp_path: Path) -> None:
    """Unknown taskfile keys return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_taskfile("unknown-key", is_key=True) == []


def test_search_taskfile_nondict_index(tmp_path: Path) -> None:
    """Non-dict taskfile index entries resolve to no findings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.taskfile_index = cast(YAMLDict, {"mykey": ["junk"]})
    assert client.search_taskfile("mykey", is_key=True) == []


def test_search_taskfile_path_missing(tmp_path: Path) -> None:
    """Indexed taskfiles without findings files return nothing.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    with patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists:
        mock_exists.return_value = False
        assert client.search_taskfile(tkey, is_key=True) == []


def test_search_taskfile_match_with_offspring(tmp_path: Path) -> None:
    """Taskfile matches collect task offspring recursively.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    task = _make_task()
    taskfile = _make_taskfile(tkey)
    taskfile.tasks = [task]
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"taskfiles": [taskfile]})})
    child = cast(YAMLDict, {"object": task, "offspring_objects": []})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_task") as mock_task,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_task.return_value = [child]
        result = client.search_taskfile(tkey, is_key=True)
    assert len(result) == 1
    assert result[0]["name"] == tkey


def test_search_taskfile_string_task_key(tmp_path: Path) -> None:
    """String task references resolve through search_task.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    taskfile = _make_taskfile(tkey)
    taskfile.tasks = ["task-string-key"]
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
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
        result = client.search_taskfile(tkey, is_key=True)
    assert len(result) == 1


def test_search_taskfile_findings_cache_and_non_findings(tmp_path: Path) -> None:
    """Findings cache hits avoid loads; bad loads are skipped.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    taskfile = _make_taskfile(tkey)
    taskfile.tasks = []
    findings_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1", "h", "findings.json")
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    client.findings_cache[findings_path] = cast(object, {"taskfiles": [taskfile]})  # type: ignore[assignment]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_task") as mock_task,
    ):
        mock_exists.return_value = True
        mock_task.return_value = []
        result = client.search_taskfile(tkey, is_key=True)
    assert mock_load.call_count == 0
    assert len(result) == 1
    client2 = _make_client(tmp_path)
    client2.taskfile_index = client.taskfile_index
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = None
        assert client2.search_taskfile(tkey, is_key=True) == []


def test_search_taskfile_skips_non_taskfile_and_max_match(tmp_path: Path) -> None:
    """Non-TaskFile entries are skipped and max_match limits output.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    taskfile = _make_taskfile(tkey)
    taskfile.tasks = []
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(
        YAMLDict, {"definitions": cast(YAMLDict, {"taskfiles": ["junk", taskfile, taskfile]})}
    )
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_task") as mock_task,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_task.return_value = []
        result = client.search_taskfile(tkey, is_key=True, max_match=1)
    assert len(result) == 1


def test_search_taskfile_via_reference_path(tmp_path: Path) -> None:
    """Non-key references build candidate keys from the call site.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    from apme_engine.engine.keyutil import make_imported_taskfile_key

    from_key = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    cand = make_imported_taskfile_key(from_key, os.path.normpath("/repo/tasks/other.yml"))
    taskfile = TaskFile(name="other.yml", defined_in="/repo/tasks/other.yml", key=cand)
    client.taskfile_index = cast(
        YAMLDict, {cand: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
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
        result = client.search_taskfile("other.yml", from_path="/repo/tasks/main.yml", from_key=from_key)
    assert len(result) == 1


def test_search_taskfile_falsy_child(tmp_path: Path) -> None:
    """Falsy task children skip the direct append but still collect.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    tkey = "taskfile collection:ns.coll#taskfile:tasks/main.yml"
    taskfile = _make_taskfile(tkey)
    taskfile.tasks = [_make_task()]
    client.taskfile_index = cast(
        YAMLDict, {tkey: [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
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
        mock_task.return_value = cast(list[YAMLDict], [{}])
        result = client.search_taskfile(tkey, is_key=True)
    assert len(result) == 1


def test_search_task_max_match_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits task search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_task("x", content_info=cast(YAMLDict, {"type": "c"}), max_match=0) == []


def test_search_task_no_content_info(tmp_path: Path) -> None:
    """Missing content info returns no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_task("x") == []
    assert client.search_task("x", content_info=None) == []


def test_search_task_non_dict_content_info(tmp_path: Path) -> None:
    """Non-dict content info returns no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_task("x", content_info=cast(YAMLDict, cast(object, "junk"))) == []


def test_search_task_empty_content_info(tmp_path: Path) -> None:
    """Empty content info returns no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_task("x", content_info={}) == []


def test_search_task_cache_hit(tmp_path: Path) -> None:
    """Cached task searches return directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    args_str = _json.dumps(["k", False, -1, True, info])
    cached = cast(YAMLDict, {"type": "task"})
    client.task_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_task("k", is_key=True, content_info=info) == [cached]


def test_search_task_path_missing(tmp_path: Path) -> None:
    """Missing findings files return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    with patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists:
        mock_exists.return_value = False
        assert client.search_task("k", is_key=True, content_info=info) == []


def test_search_task_empty_type_content(tmp_path: Path) -> None:
    """Content info without a type still builds a findings path.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "", "name": "n", "version": "1", "hash": "h"})
    task = _make_task(task_key="k", task_name="hello")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_task("k", is_key=True, content_info=info)
    assert len(result) == 1


def test_search_task_by_key_module_offspring(tmp_path: Path) -> None:
    """Key matches with module executables collect module offspring.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="mykey", executable="ns.coll.mymod", executable_type=ExecutableType.MODULE_TYPE)
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    child = cast(YAMLDict, {"object": _make_module(), "offspring_objects": []})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_module") as mock_mod,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_mod.return_value = [child]
        result = client.search_task("mykey", is_key=True, content_info=info)
    assert len(result) == 1
    assert len(cast(list[YAMLDict], cast(object, result[0]["offspring_objects"]))) == 1


def test_search_task_role_offspring(tmp_path: Path) -> None:
    """Role executables resolve through role search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k2", executable="ns.coll.myrole", executable_type=ExecutableType.ROLE_TYPE)
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    child = cast(YAMLDict, {"object": _make_role(), "offspring_objects": []})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_role") as mock_role,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_role.return_value = [child]
        result = client.search_task("k2", is_key=True, content_info=info)
    assert len(result) == 1


def test_search_task_taskfile_offspring(tmp_path: Path) -> None:
    """Taskfile executables resolve through taskfile search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k3", executable="other.yml", executable_type=ExecutableType.TASKFILE_TYPE)
    task.defined_in = "/repo/tasks/main.yml"
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    child = cast(YAMLDict, {"object": _make_taskfile(), "offspring_objects": []})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_tf.return_value = [child]
        result = client.search_task("k3", is_key=True, content_info=info)
    assert len(result) == 1


def test_unknown_executable_type_yields_no_offspring(tmp_path: Path) -> None:
    """Matched unknown-type tasks return one result with empty offspring.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="mystery", executable="whatever", executable_type="UnknownType")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_task("mystery", is_key=True, content_info=info)
    assert len(result) == 1
    assert result[0]["offspring_objects"] == []


def test_search_task_empty_executable_type_no_offspring(tmp_path: Path) -> None:
    """Empty executable types also yield empty offspring.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k4", executable="x", executable_type="")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_task("k4", is_key=True, content_info=info)
    assert len(result) == 1
    assert result[0]["offspring_objects"] == []


def test_search_task_name_exact_and_fuzzy(tmp_path: Path) -> None:
    """Exact name search rejects partial names that fuzzy accepts.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    info = cast(YAMLDict, {"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"})
    task = _make_task(task_key="k5", task_name="install nginx server", executable_type="")
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"tasks": [task]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        fuzzy = client.search_task("nginx", content_info=info)
    assert len(fuzzy) == 1
    client2 = _make_client(tmp_path)
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = findings
        exact_miss = client2.search_task("nginx", exact_match=True, content_info=info)
    assert exact_miss == []
    client3 = _make_client(tmp_path)
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists3,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load3,
    ):
        mock_exists3.return_value = True
        mock_load3.return_value = findings
        exact_hit = client3.search_task("install nginx server", exact_match=True, content_info=info)
    assert len(exact_hit) == 1
