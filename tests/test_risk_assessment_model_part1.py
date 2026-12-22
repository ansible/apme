"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import (
    ModuleMetadata,
    ObjectList,
    YAMLDict,
)
from apme_engine.engine.risk_assessment_model import (
    _collect_offspring_objects,
    _get_modules_list,
    _get_roles_list,
    _get_taskfiles_list,
    _get_tasks_list,
    _safe_dict,
    _safe_list,
    _safe_str,
    action_group_index_name,
    module_index_name,
    role_index_name,
    taskfile_index_name,
)
from tests.support.risk_assessment_builders import (
    build_client,
    build_collection,
    build_findings,
    build_module,
    build_role,
    build_task,
    build_taskfile,
)


def test_safe_str_none_default() -> None:
    """None converts to the empty default string."""
    assert _safe_str(None) == ""


def test_safe_str_none_custom_default() -> None:
    """None converts to a custom default string."""
    assert _safe_str(None, "dflt") == "dflt"


def test_safe_str_value() -> None:
    """String values pass through unchanged."""
    assert _safe_str("hello") == "hello"


def test_safe_str_int_value() -> None:
    """Integer values stringify instead of returning the default."""
    assert _safe_str(5) == "5"


def test_safe_dict_with_dict() -> None:
    """Dict input returns the same dict."""
    assert _safe_dict({"a": "b"}) == {"a": "b"}


def test_safe_dict_with_list() -> None:
    """List input yields an empty dict."""
    assert _safe_dict(["x"]) == {}


def test_safe_dict_with_none() -> None:
    """None input yields an empty dict."""
    assert _safe_dict(None) == {}


def test_safe_dict_with_str() -> None:
    """String input yields an empty dict."""
    assert _safe_dict("nope") == {}


def test_safe_list_with_list() -> None:
    """List input returns an equal list."""
    assert _safe_list(["a", "b"]) == ["a", "b"]


def test_safe_list_with_dict() -> None:
    """Dict input yields an empty list."""
    assert _safe_list({"a": "b"}) == []


def test_safe_list_with_none() -> None:
    """None input yields an empty list."""
    assert _safe_list(None) == []


def test_safe_list_with_str() -> None:
    """String input yields an empty list."""
    assert _safe_list("nope") == []


def test_get_modules_list_objectlist() -> None:
    """ObjectList definitions expose their items."""
    mod = build_module()
    obj_list = ObjectList(items=[mod])
    defs = cast(YAMLDict, {"modules": obj_list})
    assert _get_modules_list(defs) == [mod]


def test_get_modules_list_plain_list() -> None:
    """Plain list definitions return a copy of the list."""
    mod = build_module()
    defs = cast(YAMLDict, {"modules": [mod]})
    assert _get_modules_list(defs) == [mod]


def test_get_modules_list_missing() -> None:
    """Missing modules key yields an empty list."""
    assert _get_modules_list({}) == []


def test_get_modules_list_wrong_type() -> None:
    """Non-list modules value yields an empty list."""
    defs = cast(YAMLDict, {"modules": "junk"})
    assert _get_modules_list(defs) == []


def test_get_roles_list_objectlist() -> None:
    """ObjectList role definitions expose their items."""
    role = build_role()
    obj_list = ObjectList(items=[role])
    defs = cast(YAMLDict, {"roles": obj_list})
    assert _get_roles_list(defs) == [role]


def test_get_roles_list_plain_list() -> None:
    """Plain list role definitions return a copy."""
    role = build_role()
    defs = cast(YAMLDict, {"roles": [role]})
    assert _get_roles_list(defs) == [role]


def test_get_roles_list_missing() -> None:
    """Missing roles key yields an empty list."""
    assert _get_roles_list({}) == []


def test_get_roles_list_wrong_type() -> None:
    """Non-list roles value yields an empty list."""
    defs = cast(YAMLDict, {"roles": 42})
    assert _get_roles_list(defs) == []


def test_get_taskfiles_list_objectlist() -> None:
    """ObjectList taskfile definitions expose their items."""
    taskfile = build_taskfile()
    obj_list = ObjectList(items=[taskfile])
    defs = cast(YAMLDict, {"taskfiles": obj_list})
    assert _get_taskfiles_list(defs) == [taskfile]


def test_get_taskfiles_list_plain_list() -> None:
    """Plain list taskfile definitions return a copy."""
    taskfile = build_taskfile()
    defs = cast(YAMLDict, {"taskfiles": [taskfile]})
    assert _get_taskfiles_list(defs) == [taskfile]


def test_get_taskfiles_list_missing() -> None:
    """Missing taskfiles key yields an empty list."""
    assert _get_taskfiles_list({}) == []


def test_get_taskfiles_list_wrong_type() -> None:
    """Non-list taskfiles value yields an empty list."""
    defs = cast(YAMLDict, {"taskfiles": "junk"})
    assert _get_taskfiles_list(defs) == []


def test_get_tasks_list_objectlist() -> None:
    """ObjectList task definitions expose their items."""
    task = build_task()
    obj_list = ObjectList(items=[task])
    defs = cast(YAMLDict, {"tasks": obj_list})
    assert _get_tasks_list(defs) == [task]


def test_get_tasks_list_plain_list() -> None:
    """Plain list task definitions return a copy."""
    task = build_task()
    defs = cast(YAMLDict, {"tasks": [task]})
    assert _get_tasks_list(defs) == [task]


def test_get_tasks_list_missing() -> None:
    """Missing tasks key yields an empty list."""
    assert _get_tasks_list({}) == []


def test_get_tasks_list_wrong_type() -> None:
    """Non-list tasks value yields an empty list."""
    defs = cast(YAMLDict, {"tasks": 7})
    assert _get_tasks_list(defs) == []


def test_collect_offspring_empty_results() -> None:
    """Empty search results append nothing."""
    out: YAMLDict = {}
    out_list: list[YAMLDict] = []
    assert out == {}
    _collect_offspring_objects([], out_list)
    assert out_list == []


def test_collect_offspring_non_dict_first() -> None:
    """Non-dict first result appends nothing."""
    out: list[YAMLDict] = []
    _collect_offspring_objects(cast(list[YAMLDict], ["junk"]), out)
    assert out == []


def test_collect_offspring_missing_key() -> None:
    """First result without offspring_objects appends nothing."""
    out: list[YAMLDict] = []
    _collect_offspring_objects([{"type": "task"}], out)
    assert out == []


def test_collect_offspring_skips_non_dict_entries() -> None:
    """Non-dict offspring entries are skipped."""
    out: list[YAMLDict] = []
    first = cast(YAMLDict, {"offspring_objects": ["junk", 42]})
    _collect_offspring_objects([first], out)
    assert out == []


def test_collect_offspring_skips_missing_object() -> None:
    """Offspring entries without an object are skipped."""
    out: list[YAMLDict] = []
    first = cast(YAMLDict, {"offspring_objects": [{"name": "x"}]})
    _collect_offspring_objects([first], out)
    assert out == []


def test_collect_offspring_skips_object_without_key() -> None:
    """Offspring objects lacking a key attribute are skipped."""

    class _NoKey:
        """Helper without a key attribute."""

    out: list[YAMLDict] = []
    first = cast(YAMLDict, {"offspring_objects": [{"object": _NoKey()}]})
    _collect_offspring_objects([first], out)
    assert out == []


def test_collect_offspring_dedups_by_key() -> None:
    """Duplicate offspring keys appear only once."""
    mod = build_module()
    entry_one = cast(YAMLDict, {"object": mod})
    entry_two = cast(YAMLDict, {"object": mod})
    first = cast(YAMLDict, {"offspring_objects": [entry_one, entry_two]})
    out: list[YAMLDict] = []
    _collect_offspring_objects([first], out)
    assert out == [entry_one]


def test_collect_offspring_appends_unique() -> None:
    """Distinct offspring keys are all appended."""
    mod_one = build_module(name="one", fqcn="ns.coll.one")
    mod_two = build_module(name="two", fqcn="ns.coll.two")
    entry_one = cast(YAMLDict, {"object": mod_one})
    entry_two = cast(YAMLDict, {"object": mod_two})
    first = cast(YAMLDict, {"offspring_objects": [entry_one, entry_two]})
    out: list[YAMLDict] = []
    _collect_offspring_objects([first], out)
    assert out == [entry_one, entry_two]


def test_post_init_no_indices(tmp_path: Path) -> None:
    """Empty root leaves all indices empty.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    assert client.module_index == {}
    assert client.role_index == {}
    assert client.taskfile_index == {}
    assert client.action_group_index == {}


def test_post_init_loads_all_indices(tmp_path: Path) -> None:
    """Present index files populate all four indices.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    indices = tmp_path / "indices"
    indices.mkdir()
    (indices / module_index_name).write_text(json.dumps({"m": "v"}))
    (indices / role_index_name).write_text(json.dumps({"r": "v"}))
    (indices / taskfile_index_name).write_text(json.dumps({"t": "v"}))
    (indices / action_group_index_name).write_text(json.dumps({"a": "v"}))
    client = build_client(tmp_path)
    assert client.module_index == {"m": "v"}
    assert client.role_index == {"r": "v"}
    assert client.taskfile_index == {"t": "v"}
    assert client.action_group_index == {"a": "v"}


def test_post_init_partial_indices(tmp_path: Path) -> None:
    """Only existing index files are loaded.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    indices = tmp_path / "indices"
    indices.mkdir()
    (indices / module_index_name).write_text(json.dumps({"m": "v"}))
    client = build_client(tmp_path)
    assert client.module_index == {"m": "v"}
    assert client.role_index == {}
    assert client.taskfile_index == {}
    assert client.action_group_index == {}


def test_remove_old_item_under_limit(tmp_path: Path) -> None:
    """Cache under the limit is unchanged.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    data: YAMLDict = {"a": "1", "b": "2"}
    client._remove_old_item(data, 5)
    assert data == {"a": "1", "b": "2"}


def test_remove_old_item_at_limit(tmp_path: Path) -> None:
    """Cache exactly at the limit is unchanged.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    data: YAMLDict = {"a": "1", "b": "2"}
    client._remove_old_item(data, 2)
    assert data == {"a": "1", "b": "2"}


def test_remove_old_item_evicts_oldest(tmp_path: Path) -> None:
    """Overflow evicts the oldest inserted keys first.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    data: YAMLDict = {"a": "1", "b": "2", "c": "3", "d": "4"}
    client._remove_old_item(data, 2)
    assert data == {"c": "3", "d": "4"}


def test_clear_old_cache_evicts_all(tmp_path: Path) -> None:
    """All five caches shrink to max_cache_size.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    client.max_cache_size = 2
    client.findings_cache = {"a": "1", "b": "2", "c": "3"}
    client.module_search_cache = {"a": "1", "b": "2", "c": "3"}
    client.role_search_cache = {"a": "1", "b": "2", "c": "3"}
    client.taskfile_search_cache = {"a": "1", "b": "2", "c": "3"}
    client.task_search_cache = {"a": "1", "b": "2", "c": "3"}
    client.clear_old_cache()
    assert len(client.findings_cache) == 2
    assert len(client.module_search_cache) == 2
    assert len(client.role_search_cache) == 2
    assert len(client.taskfile_search_cache) == 2
    assert len(client.task_search_cache) == 2


def test_clear_old_cache_under_limit_noop(tmp_path: Path) -> None:
    """Small caches are left untouched.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    client.findings_cache = {"a": "1"}
    client.clear_old_cache()
    assert client.findings_cache == {"a": "1"}


def test_register_saves_and_clears(tmp_path: Path) -> None:
    """Register writes findings to the derived directory.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    findings = build_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.save_findings") as mock_save,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.clear_old_cache") as mock_clear,
    ):
        client.register(findings)
    assert mock_save.call_count == 1
    assert mock_clear.call_count == 1
    out_dir = str(mock_save.call_args[0][1])
    assert out_dir == client.make_findings_dir_path("collection", "ns.coll", "1.0.0", "abc123")


def test_register_empty_metadata_defaults(tmp_path: Path) -> None:
    """Missing metadata keys default to empty strings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    findings = Findings(metadata={})
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.save_findings") as mock_save,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.clear_old_cache"),
    ):
        client.register(findings)
    out_dir = str(mock_save.call_args[0][1])
    assert out_dir == client.make_findings_dir_path("", "", "", "")


def test_register_indices_delegates(tmp_path: Path) -> None:
    """register_indices_to_ram fans out to all four registrars.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    findings = build_findings()
    with (
        patch("apme_engine.engine.risk_assessment_model.RAMClient.register_module_index_to_ram") as m_mod,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.register_role_index_to_ram") as m_role,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.register_taskfile_index_to_ram") as m_tf,
        patch("apme_engine.engine.risk_assessment_model.RAMClient.register_action_group_index_to_ram") as m_ag,
    ):
        client.register_indices_to_ram(findings, include_test_contents=True)
    assert m_mod.call_count == 1
    assert m_role.call_count == 1
    assert m_tf.call_count == 1
    assert m_ag.call_count == 1
    assert bool(m_mod.call_args[1]["include_test_contents"]) is True


def test_register_module_index_new_module(tmp_path: Path) -> None:
    """A new module is persisted to the module index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module()
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings)
    loaded = client.load_module_index()
    assert "mymod" in loaded


def test_register_module_index_duplicate_skips_save(tmp_path: Path) -> None:
    """Re-registering the same module performs no second save.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module()
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_skips_non_module(tmp_path: Path) -> None:
    """Non-Module entries in the modules list are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    defs = cast(YAMLDict, {"modules": ["junk", 42]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_skips_test_content(tmp_path: Path) -> None:
    """Test-path modules are skipped when the flag is set.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module(defined_in="tests/integration/foo.py")
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings, include_test_contents=True)
    assert mock_save.call_count == 0


def test_register_module_index_includes_test_without_flag(tmp_path: Path) -> None:
    """Test-path modules are kept when the flag is unset.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module(defined_in="tests/integration/foo.py")
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings, include_test_contents=False)
    assert "mymod" in client.load_module_index()


def test_register_module_index_existing_dict_duplicate(tmp_path: Path) -> None:
    """Dict-encoded existing entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module()
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_existing_object_duplicate(tmp_path: Path) -> None:
    """ModuleMetadata object entries compare equal and skip saving.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module()
    findings = build_findings()
    meta = ModuleMetadata.from_module(mod, findings.metadata)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = {"mymod": [meta]}
        with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
            defs = cast(YAMLDict, {"modules": [mod]})
            findings.root_definitions = cast(YAMLDict, {"definitions": defs})
            client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_junk_existing_entry(tmp_path: Path) -> None:
    """Junk existing entries are skipped before appending the new module.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    mod = build_module()
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"mymod": ["junk"]})
        defs = cast(YAMLDict, {"modules": [mod]})
        findings = build_findings()
        findings.root_definitions = cast(YAMLDict, {"definitions": defs})
        client.register_module_index_to_ram(findings)
    assert "mymod" in client.load_module_index()


def test_register_module_index_routing_redirect(tmp_path: Path) -> None:
    """Plugin routing redirects create deprecated index entries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": "ns.coll.newmod"}}}})
    defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings)
    assert "oldmod" in client.load_module_index()


def test_register_module_index_routing_empty_redirect(tmp_path: Path) -> None:
    """Routing entries without a redirect are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": ""}}}})
    defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_routing_duplicate(tmp_path: Path) -> None:
    """Duplicate routing redirects are not saved twice.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": "ns.coll.newmod"}}}})
    defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_module_index_to_ram(findings)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_routing_junk_existing(tmp_path: Path) -> None:
    """Junk routing entries are skipped before appending.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = cast(YAMLDict, {"plugin_routing": {"modules": {"oldmod": {"redirect": "ns.coll.newmod"}}}})
    defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.load_module_index") as mock_load:
        mock_load.return_value = cast(YAMLDict, {"oldmod": [42]})
        client.register_module_index_to_ram(findings)
    assert "oldmod" in client.load_module_index()


def test_register_module_index_skips_non_collection(tmp_path: Path) -> None:
    """Non-Collection entries in collections are ignored.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    defs = cast(YAMLDict, {"modules": [], "collections": ["junk"]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_module_index_collection_no_runtime(tmp_path: Path) -> None:
    """Collections without meta_runtime add no routing entries.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    coll = build_collection()
    coll.meta_runtime = {}
    defs = cast(YAMLDict, {"modules": [], "collections": [coll]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.save_module_index") as mock_save:
        client.register_module_index_to_ram(findings)
    assert mock_save.call_count == 0


def test_register_role_index_new_role(tmp_path: Path) -> None:
    """A new role is persisted to the role index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    role = build_role()
    defs = cast(YAMLDict, {"roles": [role]})
    findings = build_findings()
    findings.root_definitions = cast(YAMLDict, {"definitions": defs})
    client.register_role_index_to_ram(findings)
    assert "ns.coll.myrole" in client.load_role_index()
