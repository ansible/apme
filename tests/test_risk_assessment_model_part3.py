"""Unit tests for RAMClient risk assessment model loading, search, and index persistence."""

from __future__ import annotations

import os
from pathlib import Path
from typing import cast
from unittest.mock import patch

from apme_engine.engine.models import (
    YAMLDict,
)
from tests.support.risk_assessment_builders import (
    build_client,
    build_findings,
    build_module,
    build_role,
    build_taskfile,
)


def test_search_module_cache_hit(tmp_path: Path) -> None:
    """Cached module searches return without index work.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = build_client(tmp_path)
    args_str = _json.dumps(["mymod", False, -1, "", ""])
    cached = cast(YAMLDict, {"type": "module"})
    client.module_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_module("mymod") == [cached]


def test_search_module_builtin_hit(tmp_path: Path) -> None:
    """Builtin matches are cached and returned directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    with patch("apme_engine.engine.risk_assessment_model.RAMClient.search_builtin_module") as mock_b:
        mock_b.return_value = []
        result = client.search_module("nosuchmod_xyz")
    assert result == []


def test_search_module_index_empty_list(tmp_path: Path) -> None:
    """Empty index lists behave like a missing index.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    mod = build_module()
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    defs = cast(YAMLDict, {"modules": [mod]})
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module()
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module()
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = build_findings()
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
    client2 = build_client(tmp_path)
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
    client = build_client(tmp_path)
    mod = build_module(fqcn="other.coll.mymod")
    client.module_index = cast(
        YAMLDict,
        {
            "mymod": [
                {"fqcn": "other.coll.mymod", "type": "collection", "name": "other.coll", "version": "1", "hash": "h"}
            ]
        },
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module()
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod_one = build_module(name="mymod", fqcn="ns.coll.mymod")
    mod_two = build_module(name="mymod", fqcn="other.mymod")
    mod_two.fqcn = "ns.coll.mymod"
    client.module_index = cast(
        YAMLDict,
        {"mymod": [{"fqcn": "ns.coll.mymod", "type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]},
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module()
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
    findings = build_findings()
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
    client = build_client(tmp_path)
    mod = build_module()
    client.module_index = cast(
        YAMLDict,
        {
            "mymod": [
                {"fqcn": "ns.coll.mymod", "deprecated": True, "type": "c", "name": "old", "version": "9", "hash": "h"},
            ]
        },
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    assert client.search_role("r", max_match=0) == []


def test_search_role_cache_hit(tmp_path: Path) -> None:
    """Cached role searches return directly.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    import json as _json

    client = build_client(tmp_path)
    args_str = _json.dumps(["myrole", False, -1])
    cached = cast(YAMLDict, {"type": "role"})
    client.role_search_cache[args_str] = cast(object, [cached])  # type: ignore[assignment]
    assert client.search_role("myrole") == [cached]


def test_search_role_index_miss(tmp_path: Path) -> None:
    """Roles absent from the index return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    assert client.search_role("nosuchrole") == []


def test_search_role_index_empty_list(tmp_path: Path) -> None:
    """Empty role index lists behave like a miss.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    client.role_index = cast(YAMLDict, {"myrole": []})
    assert client.search_role("myrole") == []


def test_search_role_nondict_index(tmp_path: Path) -> None:
    """Non-dict role index entries resolve to no findings.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
    client.role_index = cast(YAMLDict, {"myrole": ["junk"]})
    assert client.search_role("myrole") == []


def test_search_role_path_missing(tmp_path: Path) -> None:
    """Indexed roles without findings files return no matches.

    Args:
        tmp_path: Pytest temporary directory fixture.
    """
    client = build_client(tmp_path)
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
    client = build_client(tmp_path)
    role = build_role()
    taskfile = build_taskfile()
    role.taskfiles = [taskfile]
    client.role_index = cast(
        YAMLDict, {"ns.coll.myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    role = build_role()
    role.taskfiles = ["some-string-key"]
    client.role_index = cast(
        YAMLDict, {"myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = build_findings()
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
    client = build_client(tmp_path)
    role = build_role(fqcn="ns.coll.myrole")
    client.role_index = cast(
        YAMLDict, {"myrole": [{"type": "collection", "name": "ns.coll", "version": "1", "hash": "h"}]}
    )
    findings = build_findings()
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
    client2 = build_client(tmp_path)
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
    client = build_client(tmp_path)
    role = build_role(fqcn="ns.coll.myrole")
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
    client2 = build_client(tmp_path)
    client2.role_index = client.role_index
    with (
        patch("apme_engine.engine.risk_assessment_model.os.path.exists") as mock_exists2,
        patch("apme_engine.engine.risk_assessment_model.Findings.load") as mock_load2,
    ):
        mock_exists2.return_value = True
        mock_load2.return_value = None
        assert client2.search_role("ns.coll.myrole") == []
