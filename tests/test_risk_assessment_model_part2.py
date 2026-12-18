"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import (
    ActionGroupMetadata,
    Module,
    RoleMetadata,
    TaskFileMetadata,
    YAMLDict,
    YAMLList,
)
from tests.support.risk_assessment_builders import (
    build_client,
    build_collection,
    build_findings,
    build_module,
    build_role,
    build_taskfile,
)


def test_register_role_index_duplicate(tmp_path: Path) -> None:
    """Re-registering the same role performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    role = build_role()
    defs = cast(YAMLDict, {"roles": [role]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    defs = cast(YAMLDict, {"roles": ["junk"]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
        client.register_role_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_skips_test_content(tmp_path: Path) -> None:
    """Test-path roles are skipped when the flag is set.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    role = build_role(defined_in="molecule/default")
    defs = cast(YAMLDict, {"roles": [role]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_role_index") as mock_save:
        client.register_role_index_to_ram(findings, include_test_contents=True)
    assert mock_save.call_count == 0


def test_register_role_index_object_duplicate(tmp_path: Path) -> None:
    """RoleMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    role = build_role()
    findings = build_findings()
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
    client = build_client(tmp_path)
    role = build_role()
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_role_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"ns.coll.myrole": [None]})
        defs = cast(YAMLDict, {"roles": [role]})
        findings = build_findings()
        findings.root_definitions = cast(YAMLDict, {"definitions": defs})
        client.register_role_index_to_ram(findings)
    assert "ns.coll.myrole" in client.load_role_index()


def test_register_taskfile_index_new(tmp_path: Path) -> None:
    """A new taskfile is persisted to the taskfile index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    taskfile = build_taskfile()
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_taskfile_index_to_ram(findings)
    assert taskfile.key in client.load_taskfile_index()


def test_register_taskfile_index_duplicate(tmp_path: Path) -> None:
    """Re-registering the same taskfile performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    taskfile = build_taskfile()
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    defs = cast(YAMLDict, {"taskfiles": ["junk"]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
        client.register_taskfile_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_taskfile_index_skips_test_content(tmp_path: Path) -> None:
    """Test-path taskfiles are skipped when the flag is set.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    taskfile = build_taskfile()
    taskfile.defined_in = "tests/integration/tasks.yml"
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_taskfile_index") as mock_save:
        client.register_taskfile_index_to_ram(findings, include_test_contents=True)
    assert mock_save.call_count == 0


def test_register_taskfile_index_object_duplicate(tmp_path: Path) -> None:
    """TaskFileMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    taskfile = build_taskfile()
    findings = build_findings()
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
    client = build_client(tmp_path)
    taskfile = build_taskfile()
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_taskfile_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {taskfile.key: [None]})
        defs = cast(YAMLDict, {"taskfiles": [taskfile]})
        findings = build_findings()
        findings.root_definitions = cast(YAMLDict, {"definitions": defs})
        client.register_taskfile_index_to_ram(findings)
    assert taskfile.key in client.load_taskfile_index()


def test_register_action_group_new(tmp_path: Path) -> None:
    """Action groups register both short and fully qualified names.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1", "ns.coll.mod2"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    defs = cast(YAMLDict, {"collections": ["junk"]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
        client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_action_group_no_runtime(tmp_path: Path) -> None:
    """Collections without meta_runtime add no groups.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = {}
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_action_group_index") as mock_save:
        client.register_action_group_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_action_group_empty_modules(tmp_path: Path) -> None:
    """Empty group module lists yield no crash and no duplicate crash.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": []}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": ["ns.coll.mod1"]}})
    defs = cast(YAMLDict, {"collections": [coll]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    coll = build_collection()
    modules_list = [build_module()]
    coll.meta_runtime = cast(YAMLDict, {"action_groups": {"aws": modules_list}})
    findings = build_findings()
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
    client = build_client(tmp_path)
    out = client.make_findings_dir_path("collection", "ns.coll", "1.0", "abc")
    assert out == os.path.join(str(tmp_path), "collections", "findings", "ns.coll", "1.0", "abc")


def test_make_findings_dir_path_project_escapes(tmp_path: Path) -> None:
    """Project paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    out = client.make_findings_dir_path("project", "https://example.com/a/b", "1.0", "abc")
    assert "https__example.com_a_b" in out
    assert out.startswith(os.path.join(str(tmp_path), "projects"))


def test_make_findings_dir_path_playbook_escapes(tmp_path: Path) -> None:
    """Playbook paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    out = client.make_findings_dir_path("playbook", "https://example.com/p.yml", "2.0", "h")
    assert out.startswith(os.path.join(str(tmp_path), "playbooks"))


def test_make_findings_dir_path_taskfile_escapes(tmp_path: Path) -> None:
    """Taskfile paths escape URL characters.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    out = client.make_findings_dir_path("taskfile", "https://example.com/t.yml", "2.0", "h")
    assert out.startswith(os.path.join(str(tmp_path), "taskfiles"))


def test_make_findings_dir_path_unknown_version_hash(tmp_path: Path) -> None:
    """Empty version and hash become unknown placeholders.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    out = client.make_findings_dir_path("role", "myrole", "", "")
    assert out == os.path.join(str(tmp_path), "roles", "findings", "myrole", "unknown", "unknown")


def test_load_metadata_not_found(tmp_path: Path) -> None:
    """Missing findings return a not-loaded tuple.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    findings = build_findings()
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    findings = build_findings()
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
    client = build_client(tmp_path)
    findings = build_findings()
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
    client = build_client(tmp_path)
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module(name="ping", fqcn="ansible.builtin.ping", collection="ansible.builtin")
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
    client = build_client(tmp_path)
    mod = build_module(name="ping", fqcn="ansible.builtin.ping", collection="ansible.builtin")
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
    client = build_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.load_builtin_modules") as mock_loader:
        mock_loader.return_value = {}
        result = client.search_builtin_module("nosuchmod")
    assert result == []


def test_load_from_indice_collection(tmp_path: Path) -> None:
    """Collection-typed metadata builds a module wrapper.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    meta = cast(YAMLDict, {"type": "role", "name": "myrole", "fqcn": "ns.coll.mymod", "version": "1.0", "hash": "h"})
    wrapper = client.load_from_indice("mymod", meta)
    assert cast(Module, cast(object, wrapper["object"])).role == "myrole"
    assert cast(YAMLDict, cast(object, wrapper["defined_in"]))["name"] == "myrole"


def test_load_from_indice_other_type(tmp_path: Path) -> None:
    """Unknown index types leave collection and role empty.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    meta = cast(YAMLDict, {"type": "", "name": "n", "fqcn": "f.q.m", "version": "", "hash": ""})
    wrapper = client.load_from_indice("m", meta)
    assert wrapper["type"] == "module"
    assert cast(YAMLDict, cast(object, wrapper["defined_in"]))["type"] == "module"


def test_search_module_max_match_zero(tmp_path: Path) -> None:
    """max_match zero short-circuits to an empty list.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    assert client.search_module("anything", max_match=0) == []
