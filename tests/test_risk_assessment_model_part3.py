"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import (
    Collection,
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


def test_search_module_cache_hit(tmp_path: Path) -> None:
    """Cached module searches return without index work.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = _make_client(tmp_path)
    args_str = _json.dumps(["mymod", False, -1, "", ""])
    cached = cast(YAMLDict, {"type": "module"})
    client.module_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_module("mymod") == [cached]


def test_search_module_builtin_hit(tmp_path: Path) -> None:
    """Builtin matches are cached and returned directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    sentinel = cast(YAMLDict, {"type": "module"})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b:
        mock_b.return_value = [sentinel]
        result = client.search_module("ping")
    assert result == [sentinel]
    assert len(client.module_search_cache) == 1


def test_search_module_index_miss(tmp_path: Path) -> None:
    """Names absent from the index return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b:
        mock_b.return_value = []
        result = client.search_module("nosuchmod_xyz")
    assert result == []


def test_search_module_index_empty_list(tmp_path: Path) -> None:
    """Empty index lists behave like a missing index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.module_index = cast(YAMLDict, {"mymod": []})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b:
        mock_b.return_value = []
        result = client.search_module("mymod")
    assert result == []


def test_search_module_index_path_missing(tmp_path: Path) -> None:
    """Indexed entries without findings files return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
    ):
        mock_b.return_value = []
        mock_exists.return_value = False
        result = client.search_module("mymod")
    assert result == []


def test_search_module_fuzzy_match_via_findings(tmp_path: Path) -> None:
    """Fuzzy short-name matches resolve through the findings cache.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_module("mymod")
    assert len(result) == 1
    assert result[0]["name"] == "ns.coll.mymod"


def test_findings_path_parts_windows_backslashes() -> None:
    """Backslash-separated findings paths split into usable components."""
    from apme_engine.engine.risk_assessment_model import _findings_path_parts

    parts = _findings_path_parts(r"C:\cache\collections\findings\ns.coll\1.0.0\abc123\findings.json")
    assert len(parts) >= 6
    assert parts[-4] == "ns.coll"
    assert parts[-3] == "1.0.0"
    assert parts[-2] == "abc123"


def test_search_module_findings_cache_hit(tmp_path: Path) -> None:
    """Populated findings caches avoid Findings.load calls.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    findings_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1", "h", "findings.json")
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    client.findings_cache[findings_path] = cast(object, {"modules": [mod]})  # type: ignore[assignment]
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        result = client.search_module("mymod")
    assert mock_load.call_count == 0
    assert len(result) == 1


def test_search_module_load_not_findings(tmp_path: Path) -> None:
    """Non-Findings loads are skipped gracefully.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = None
        result = client.search_module("mymod")
    assert result == []


def test_search_module_skips_non_module(tmp_path: Path) -> None:
    """Non-Module definitions never match.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"modules": ["junk"]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_module("mymod")
    assert result == []


def test_search_module_exact_match(tmp_path: Path) -> None:
    """Exact matching requires full FQCN equality.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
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
        matched = client.search_module("ns.coll.mymod", exact_match=True)
    assert len(matched) == 1
    client2 = _make_client(tmp_path)
    client2.module_index = client.module_index
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b2,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_b2.return_value = []
        mock_exists2.return_value = True
        mock_load2.return_value = findings
        missed = client2.search_module("ns.coll.other", exact_match=True)
    assert missed == []


def test_search_module_fqcn_suffix_match(tmp_path: Path) -> None:
    """Short names match the trailing FQCN component.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module(fqcn="other.coll.mymod")
    client.module_index = cast(
        YAMLDict,
        {
            "mymod": [
                {"fqcn": "other.coll.mymod", "type": "collection", "name": "other.coll", "version": "1", "hash": "h"}
            ]
        },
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
        result = client.search_module("mymod")
    assert len(result) == 1


def test_search_module_fqcn_name_match(tmp_path: Path) -> None:
    """FQCN queries match findings entries by full name.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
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
        result = client.search_module("ns.coll.mymod")
    assert len(result) == 1


def test_search_module_max_match_limits(tmp_path: Path) -> None:
    """max_match stops the scan after enough matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod_one = _make_module(name="mymod", fqcn="ns.coll.mymod")
    mod_two = _make_module(name="mymod", fqcn="other.mymod")
    mod_two.fqcn = "ns.coll.mymod"
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"modules": [mod_one, mod_two]})})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b,
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_b.return_value = []
        mock_exists.return_value = True
        mock_load.return_value = findings
        result = client.search_module("mymod", max_match=1)
    assert len(result) == 1


def test_search_module_deprecated_preference(tmp_path: Path) -> None:
    """FQCN lookups prefer non-deprecated index entries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    client.module_index = cast(
        YAMLDict,
        {
            "mymod": [
                {"fqcn": "ns.coll.mymod", "deprecated": True, "type": "c", "name": "old", "version": "1", "hash": "h"},
                {"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "2", "hash": "h2"},
                "junk-entry",
            ]
        },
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
        result = client.search_module("ns.coll.mymod")
    assert len(result) == 1
    assert cast(YAMLDict, cast(object, result[0]["defined_in"]))["version"] == "2"


def test_search_module_all_deprecated_fallback(tmp_path: Path) -> None:
    """All-deprecated lists fall back to the first index entry.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module()
    client.module_index = cast(
        YAMLDict,
        {
            "mymod": [
                {"fqcn": "ns.coll.mymod", "deprecated": True, "type": "c", "name": "old", "version": "9", "hash": "h"},
            ]
        },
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
        result = client.search_module("mymod")
    assert len(result) == 1


def test_search_module_nondict_first_index(tmp_path: Path) -> None:
    """Non-dict first entries resolve to no index and miss.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.module_index = cast(YAMLDict, {"mymod": ["junk"]})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b:
        mock_b.return_value = []
        result = client.search_module("mymod")
    assert result == []


def test_search_role_max_match_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits role search.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_role("r", max_match=0) == []


def test_search_role_cache_hit(tmp_path: Path) -> None:
    """Cached role searches return directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = _make_client(tmp_path)
    args_str = _json.dumps(["myrole", False, -1])
    cached = cast(YAMLDict, {"type": "role"})
    client.role_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_role("myrole") == [cached]


def test_search_role_index_miss(tmp_path: Path) -> None:
    """Roles absent from the index return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_role("nosuchrole") == []


def test_search_role_index_empty_list(tmp_path: Path) -> None:
    """Empty role index lists behave like a miss.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.role_index = cast(YAMLDict, {"myrole": []})
    assert client.search_role("myrole") == []


def test_search_role_nondict_index(tmp_path: Path) -> None:
    """Non-dict role index entries resolve to no findings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.role_index = cast(YAMLDict, {"myrole": ["junk"]})
    assert client.search_role("myrole") == []


def test_search_role_path_missing(tmp_path: Path) -> None:
    """Indexed roles without findings files return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    client.role_index = cast(
        YAMLDict, {"myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    with patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists:
        mock_exists.return_value = False
        assert client.search_role("myrole") == []


def test_search_role_match_with_offspring(tmp_path: Path) -> None:
    """Role matches collect taskfile offspring recursively.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    taskfile = _make_taskfile()
    role.taskfiles = [taskfile]
    client.role_index = cast(
        YAMLDict, {"ns.coll.myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": cast(YAMLDict, {"roles": [role]})})
    child = cast(YAMLDict, {"object": taskfile, "offspring_objects": []})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        mock_tf.return_value = [child]
        result = client.search_role("ns.coll.myrole")
    assert len(result) == 1
    assert result[0]["name"] == "ns.coll.myrole"
    assert len(cast(list[YAMLDict], cast(object, result[0]["offspring_objects"]))) >= 1


def test_search_role_string_taskfile_key(tmp_path: Path) -> None:
    """String taskfile references are resolved via search_taskfile.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    role.taskfiles = ["some-string-key"]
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
        result = client.search_role("myrole")
    assert len(result) == 1
    assert cast(list[YAMLDict], cast(object, result[0]["offspring_objects"])) == []


def test_search_role_exact_and_fuzzy(tmp_path: Path) -> None:
    """Exact matching rejects suffixes that fuzzy matching accepts.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(fqcn="ns.coll.myrole")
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
        fuzzy = client.search_role("myrole")
    assert len(fuzzy) == 1
    client2 = _make_client(tmp_path)
    client2.role_index = client.role_index
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = findings
        mock_tf2.return_value = []
        exact_miss = client2.search_role("myrole", exact_match=True)
    assert exact_miss == []


def test_search_role_findings_cache_and_non_findings(tmp_path: Path) -> None:
    """Findings cache hits avoid loads; non-Findings loads are skipped.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(fqcn="ns.coll.myrole")
    findings_path = os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1", "h", "findings.json")
    client.role_index = cast(
        YAMLDict, {"ns.coll.myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    client.findings_cache[findings_path] = cast(object, {"roles": [role]})  # type: ignore[assignment]
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.search_taskfile") as mock_tf,
    ):
        mock_exists.return_value = True
        mock_tf.return_value = []
        result = client.search_role("ns.coll.myrole")
    assert mock_load.call_count == 0
    assert len(result) == 1
    client2 = _make_client(tmp_path)
    client2.role_index = client.role_index
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = None
        assert client2.search_role("ns.coll.myrole") == []
