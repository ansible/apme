"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.metadata_models import (
    ActionGroupMetadata,
    RoleMetadata,
    TaskFileMetadata,
)
from apme_engine.engine.models import (
    Collection,
    Module,
    Role,
    Task,
    TaskFile,
    YAMLDict,
    YAMLList,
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


def test_register_role_index_duplicate(tmp_path: Path) -> None:
    """Re-registering the same role performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    defs = cast(YAMLDict, {"roles": [role]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_role_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
        client.register_role_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_skips_non_role(tmp_path: Path) -> None:
    """Non-Role entries are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    defs = cast(YAMLDict, {"roles": ["junk"]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
        client.register_role_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_skips_test_content(tmp_path: Path) -> None:
    """Test-path roles are skipped when the flag is set.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role(defined_in="molecule/default")
    defs = cast(YAMLDict, {"roles": [role]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
        client.register_role_index_to_ram(findings, include_test_contents=True)
    assert mock_save.call_count == 0


def test_register_role_index_object_duplicate(tmp_path: Path) -> None:
    """RoleMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    findings = _make_findings()
    meta = RoleMetadata.from_role(role, findings.metadata)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_role_index") as mock_load:
        mock_load.return_value = {"ns.coll.myrole": [meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
            defs = cast(YAMLDict, {"roles": [role]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_role_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_junk_existing(tmp_path: Path) -> None:
    """Junk existing role entries are skipped before appending.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    role = _make_role()
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_role_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"ns.coll.myrole": [None]})
        defs = cast(YAMLDict, {"roles": [role]})
        findings = _make_findings()
        findings.root_definitions = cast(YAMLDict, {"definitions": defs})
        client.register_role_index_to_ram(findings)
    assert "ns.coll.myrole" in client.load_role_index()


def test_register_taskfile_index_new(tmp_path: Path) -> None:
    """A new taskfile is persisted to the taskfile index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_taskfile_index_to_ram(findings)
    assert taskfile.key in client.load_taskfile_index()


def test_register_taskfile_index_duplicate(tmp_path: Path) -> None:
    """Re-registering the same taskfile performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_taskfile_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
        client.register_taskfile_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_taskfile_index_skips_non_taskfile(tmp_path: Path) -> None:
    """Non-TaskFile entries are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    defs = cast(YAMLDict, {"taskfiles": ["junk"]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
        client.register_taskfile_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_taskfile_index_skips_test_content(tmp_path: Path) -> None:
    """Test-path taskfiles are skipped when the flag is set.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    taskfile.defined_in = "tests/integration/tasks.yml"
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
        client.register_taskfile_index_to_ram(findings, include_test_contents=True)
    assert mock_save.call_count == 0


def test_register_taskfile_index_object_duplicate(tmp_path: Path) -> None:
    """TaskFileMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    findings = _make_findings()
    meta = TaskFileMetadata.from_taskfile(taskfile, findings.metadata)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_taskfile_index") as mock_load:
        mock_load.return_value = {taskfile.key: [meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
            defs = cast(YAMLDict, {"taskfiles": [taskfile]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_taskfile_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_taskfile_index_junk_existing(tmp_path: Path) -> None:
    """Junk existing taskfile entries are skipped before appending.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    taskfile = _make_taskfile()
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_taskfile_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {taskfile.key: [None]})
        defs = cast(YAMLDict, {"taskfiles": [taskfile]})
        findings = _make_findings()
        findings.root_definitions = cast(YAMLDict, {"definitions": defs})
        client.register_taskfile_index_to_ram(findings)
    assert taskfile.key in client.load_taskfile_index()


def test_register_action_group_new(tmp_path: Path) -> None:
    """Action groups register both short and fully qualified names.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1", "ns.coll.mod2"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_action_group_index_to_ram(findings)
    loaded = client.load_action_group_index()
    assert "group/aws" in loaded
    assert "group/ns.coll.aws" in loaded


def test_register_action_group_duplicate(tmp_path: Path) -> None:
    """Re-registering the same action group performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_action_group_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
        client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_action_group_skips_non_collection(tmp_path: Path) -> None:
    """Non-Collection entries are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    defs = cast(YAMLDict, {"collections": ["junk"]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
        client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_action_group_no_runtime(tmp_path: Path) -> None:
    """Collections without meta_runtime add no groups.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = {}
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
        client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_action_group_empty_modules(tmp_path: Path) -> None:
    """Empty group module lists yield no crash and no duplicate crash.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": []}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    agm_none = ActionGroupMetadata.from_action_group("group/aws", [], findings.metadata)
    assert agm_none is None
    client.register_action_group_index_to_ram(findings)
    loaded = client.load_action_group_index()
    assert "group/aws" in loaded


def test_register_action_group_junk_existing(tmp_path: Path) -> None:
    """Junk existing action group entries are skipped before appending.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_action_group_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"group/aws": [None], "group/ns.coll.aws": ["junk"]})
        client.register_action_group_index_to_ram(findings)
    loaded = client.load_action_group_index()
    assert "group/aws" in loaded


def test_register_action_group_object_duplicate(tmp_path: Path) -> None:
    """ActionGroupMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    coll = _make_collection()
    modules_list = [_make_module()]
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": modules_list}})
    findings = _make_findings()
    agm1 = ActionGroupMetadata.from_action_group("group/aws", modules_list, findings.metadata)
    agm2 = ActionGroupMetadata.from_action_group("group/ns.coll.aws", modules_list, findings.metadata)
    assert agm1 is not None
    assert agm2 is not None
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_action_group_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"group/aws": [agm1], "group/ns.coll.aws": [agm2]})
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
            defs = cast(YAMLDict, {"collections": [coll]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_make_findings_dir_path_collection(tmp_path: Path) -> None:
    """Collection paths use the plain name without escaping.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out = client.make_findings_dir_path("collection", "ns.coll", "1.0", "abc")
    assert out == os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "abc")


def test_make_findings_dir_path_project_escapes(tmp_path: Path) -> None:
    """Project paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out = client.make_findings_dir_path("project", "https://example.com/a/b", "1.0", "abc")
    assert "https__example.com_a_b" in out
    assert out.startswith(os.path.join(str(tmp_path), "projects"))


def test_make_findings_dir_path_playbook_escapes(tmp_path: Path) -> None:
    """Playbook paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out = client.make_findings_dir_path("playbook", "https://example.com/p.yml", "2.0", "h")
    assert out.startswith(os.path.join(str(tmp_path), "playbooks"))


def test_make_findings_dir_path_taskfile_escapes(tmp_path: Path) -> None:
    """Taskfile paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out = client.make_findings_dir_path("taskfile", "https://example.com/t.yml", "2.0", "h")
    assert out.startswith(os.path.join(str(tmp_path), "taskfiles"))


def test_make_findings_dir_path_unknown_version_hash(tmp_path: Path) -> None:
    """Empty version and hash become unknown placeholders.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    out = client.make_findings_dir_path("role", "myrole", "", "")
    assert out == os.path.join(str(tmp_path), "roles", "findings", "myrole", "unknown", "unknown")


def test_load_metadata_not_found(tmp_path: Path) -> None:
    """Missing findings return a not-loaded tuple.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient._search_findings") as mock_search:
        mock_search.return_value = None
        loaded, meta, deps = client.load_metadata_from_findings("collection", "ns.coll", "1.0")
    assert loaded is False
    assert meta is None
    assert deps is None


def test_load_metadata_non_findings(tmp_path: Path) -> None:
    """Non-Findings search results return a not-loaded tuple.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient._search_findings") as mock_search:
        mock_search.return_value = cast(Findings | None, cast(object, "junk"))
        loaded, meta, deps = client.load_metadata_from_findings("collection", "ns.coll", "1.0")
    assert loaded is False
    assert meta is None
    assert deps is None


def test_load_metadata_success(tmp_path: Path) -> None:
    """Matching findings return metadata and dependencies.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    findings.dependencies = cast(YAMLList, ["dep"])
    with patch("apme_engine.engine.risk_assessment_model.RAMClient._search_findings") as mock_search:
        mock_search.return_value = findings
        loaded, meta, deps = client.load_metadata_from_findings("collection", "ns.coll", "1.0")
    assert loaded is True
    assert meta == findings.metadata
    assert deps == findings.dependencies


def test_load_definitions_missing_file(tmp_path: Path) -> None:
    """Absent findings.json yields empty definitions and mappings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists:
        mock_exists.return_value = False
        loaded, defs, maps = client.load_definitions_from_findings("collection", "ns.coll", "1.0", "abc")
    assert loaded is False
    assert defs == {}
    assert maps == {}


def test_load_definitions_none_findings(tmp_path: Path) -> None:
    """Findings.load returning None yields empty results.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = None
        loaded, defs, maps = client.load_definitions_from_findings("collection", "ns.coll", "1.0", "abc")
    assert loaded is False
    assert defs == {}
    assert maps == {}


def test_load_definitions_unresolved_blocked(tmp_path: Path) -> None:
    """Extra requirements block loading unless allowed.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    findings.extra_requirements = cast(YAMLList, ["req"])
    findings.root_definitions = cast(YAMLDict, {"definitions": {"modules": []}, "mappings": {"a": "b"}})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        loaded, _defs, _maps = client.load_definitions_from_findings(
            "collection", "ns.coll", "1.0", "abc", allow_unresolved=False
        )
    assert loaded is False


def test_load_definitions_unresolved_allowed(tmp_path: Path) -> None:
    """Allow-unresolved loads definitions despite extra requirements.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    findings.extra_requirements = cast(YAMLList, ["req"])
    findings.root_definitions = cast(YAMLDict, {"definitions": {"modules": []}, "mappings": {"a": "b"}})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        loaded, defs, maps = client.load_definitions_from_findings(
            "collection", "ns.coll", "1.0", "abc", allow_unresolved=True
        )
    assert loaded is True
    assert defs == {"modules": []}
    assert maps == {"a": "b"}


def test_load_definitions_empty_mappings(tmp_path: Path) -> None:
    """Empty mappings leave the loaded flag false.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    findings = _make_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": {"modules": []}, "mappings": {}})
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load,
    ):
        mock_exists.return_value = True
        mock_load.return_value = findings
        loaded, _defs, _maps = client.load_definitions_from_findings("collection", "ns.coll", "1.0", "abc")
    assert loaded is False


def test_search_builtin_module_cache_hit(tmp_path: Path) -> None:
    """Cached builtin modules avoid the loader call.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module(name="ping", fqcn="ansible.builtin.ping", collection="ansible.builtin")
    client.builtin_modules_cache = cast(YAMLDict, {"ping": mod})
    with patch("apme_engine.engine.risk_assessment_model.load_builtin_modules") as mock_loader:
        result = client.search_builtin_module("ping", used_in="/x.yml")
    assert mock_loader.call_count == 0
    assert len(result) == 1
    assert result[0]["name"] == "ansible.builtin.ping"
    assert result[0]["used_in"] == "/x.yml"


def test_search_builtin_module_loads_and_strips_fqcn(tmp_path: Path) -> None:
    """FQCN input strips to the short name before lookup.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    mod = _make_module(name="ping", fqcn="ansible.builtin.ping", collection="ansible.builtin")
    with patch("apme_engine.engine.risk_assessment_model.load_builtin_modules") as mock_loader:
        mock_loader.return_value = {"ping": mod}
        result = client.search_builtin_module("ansible.builtin.ping")
    assert len(result) == 1
    assert client.builtin_modules_cache != {}


def test_search_builtin_module_miss(tmp_path: Path) -> None:
    """Unknown builtin names return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.load_builtin_modules") as mock_loader:
        mock_loader.return_value = {}
        result = client.search_builtin_module("nosuchmod")
    assert result == []


def test_load_from_indice_collection(tmp_path: Path) -> None:
    """Collection-typed metadata builds a module wrapper.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    meta = cast(
        YAMLDict, {"type": "collection", "name": "ns.coll", "fqcn": "ns.coll.mymod", "version": "1.0", "hash": "h"}
    )
    wrapper = client.load_from_indice("mymod", meta, used_in="/u.yml")
    assert wrapper["type"] == "module"
    assert wrapper["name"] == "ns.coll.mymod"
    assert wrapper["used_in"] == "/u.yml"
    assert cast(Module, cast(object, wrapper["object"])).collection == "ns.coll"
    assert cast(YAMLDict, cast(object, wrapper["defined_in"]))["name"] == "ns.coll"


def test_load_from_indice_role(tmp_path: Path) -> None:
    """Role-typed metadata records the role name.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    meta = cast(YAMLDict, {"type": "role", "name": "myrole", "fqcn": "ns.coll.mymod", "version": "1.0", "hash": "h"})
    wrapper = client.load_from_indice("mymod", meta)
    assert cast(Module, cast(object, wrapper["object"])).role == "myrole"
    assert cast(YAMLDict, cast(object, wrapper["defined_in"]))["name"] == "myrole"


def test_load_from_indice_other_type(tmp_path: Path) -> None:
    """Unknown index types leave collection and role empty.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    meta = cast(YAMLDict, {"type": "", "name": "n", "fqcn": "f.q.m", "version": "", "hash": ""})
    wrapper = client.load_from_indice("m", meta)
    assert wrapper["type"] == "module"
    assert cast(YAMLDict, cast(object, wrapper["defined_in"]))["type"] == "module"


def test_search_module_max_match_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits to an empty list.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = _make_client(tmp_path)
    assert client.search_module("anything", max_match=0) == []
