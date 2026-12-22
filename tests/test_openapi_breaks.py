"""Tests for the OpenAPI breaking-change diff guard (ADR-060)."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_openapi_breaks.py"


def _base_spec() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "paths": {
            "/api/v1/widgets": {
                "get": {
                    "parameters": [
                        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}},
                    ],
                    "responses": {
                        "200": {
                            "description": "ok",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "count": {"type": "integer"},
                                            "items": {
                                                "type": "array",
                                                "items": {"$ref": "#/components/schemas/Widget"},
                                            },
                                        },
                                        "required": ["count"],
                                    }
                                }
                            },
                        }
                    },
                },
                "post": {
                    "requestBody": {
                        "required": True,
                        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/WidgetInput"}}},
                    },
                    "responses": {"201": {"description": "created"}},
                },
            }
        },
        "components": {
            "schemas": {
                "Widget": {
                    "type": "object",
                    "properties": {"id": {"type": "string"}, "flavor": {"type": "string", "enum": ["a", "b"]}},
                },
                "WidgetInput": {
                    "type": "object",
                    "properties": {"name": {"type": "string"}},
                    "required": ["name"],
                },
            }
        },
    }


def _run(tmp_path: Path, base: dict[str, Any], new: dict[str, Any]) -> subprocess.CompletedProcess[str]:
    base_file = tmp_path / "base.json"
    new_file = tmp_path / "new.json"
    base_file.write_text(json.dumps(base), encoding="utf-8")
    new_file.write_text(json.dumps(new), encoding="utf-8")
    return subprocess.run(  # noqa: S603 — trusted paths
        [sys.executable, str(SCRIPT), str(base_file), str(new_file)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_identical_spec_passes(tmp_path: Path) -> None:
    """An unchanged artifact produces no breaking findings.

    Args:
        tmp_path: Pytest temporary directory.
    """
    spec = _base_spec()
    result = _run(tmp_path, spec, copy.deepcopy(spec))
    assert result.returncode == 0


def test_removed_endpoint_fails(tmp_path: Path) -> None:
    """Deleting an operation is reported as a breaking change.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    del new["paths"]["/api/v1/widgets"]["get"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "endpoint removed" in result.stdout


def test_removed_response_status_code_fails(tmp_path: Path) -> None:
    """Deleting a response status code is reported as breaking.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    del new["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "response status code 200 removed" in result.stdout


def test_new_required_query_parameter_fails(tmp_path: Path) -> None:
    """Adding a required query parameter is reported as breaking.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["paths"]["/api/v1/widgets"]["get"]["parameters"].append(
        {"name": "forced", "in": "query", "required": True, "schema": {"type": "string"}}
    )
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "new required query parameter" in result.stdout


def test_optional_parameter_made_required_fails(tmp_path: Path) -> None:
    """Tightening an optional parameter to required is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["paths"]["/api/v1/widgets"]["get"]["parameters"][0]["required"] = True
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "optional parameter became required" in result.stdout


def test_removed_linked_response_field_fails(tmp_path: Path) -> None:
    """Deleting a response field referenced via $ref is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    del new["components"]["schemas"]["Widget"]["properties"]["id"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "response field removed" in result.stdout


def test_changed_response_field_type_fails(tmp_path: Path) -> None:
    """Changing a response field type is reported as breaking.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["properties"][
        "count"
    ]["type"] = "string"
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "field type changed" in result.stdout


def test_removed_enum_value_fails(tmp_path: Path) -> None:
    """Removing an enum value from a response schema is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["components"]["schemas"]["Widget"]["properties"]["flavor"]["enum"] = ["a"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "enum values removed" in result.stdout


def test_required_request_body_property_fails(tmp_path: Path) -> None:
    """Making a request-body property required is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["components"]["schemas"]["WidgetInput"]["required"] = ["name", "flavor"]
    new["components"]["schemas"]["WidgetInput"]["properties"]["flavor"] = {"type": "string"}
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout


def test_additive_changes_pass(tmp_path: Path) -> None:
    """Additive changes produce no breaking findings.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["paths"]["/api/v1/gadgets"] = {"get": {"responses": {"200": {"description": "ok"}}}}
    new["paths"]["/api/v1/widgets"]["get"]["parameters"].append(
        {"name": "extra", "in": "query", "required": False, "schema": {"type": "string"}}
    )
    new["components"]["schemas"]["Widget"]["properties"]["new_field"] = {"type": "string"}
    new["components"]["schemas"]["Widget"]["properties"]["flavor"]["enum"] = ["a", "b", "c"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 0


def test_allof_ref_response_field_removed_fails(tmp_path: Path) -> None:
    """An allOf-$ref-only response schema is normalized before comparison.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    schema = base["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    schema.clear()
    schema["allOf"] = [{"$ref": "#/components/schemas/Widget"}]
    new = copy.deepcopy(base)
    del new["components"]["schemas"]["Widget"]["properties"]["id"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "response field removed" in result.stdout


def test_allof_ref_response_field_type_changed_fails(tmp_path: Path) -> None:
    """A type change behind an allOf composition is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    schema = base["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    schema.clear()
    schema["allOf"] = [{"$ref": "#/components/schemas/Widget"}]
    new = copy.deepcopy(base)
    new["components"]["schemas"]["Widget"]["properties"]["id"] = {"type": "integer"}
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "field type changed" in result.stdout


def test_path_item_new_required_parameter_fails(tmp_path: Path) -> None:
    """A required parameter added at path-item level is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["paths"]["/api/v1/widgets"]["parameters"] = [
        {"name": "cursor", "in": "query", "required": True, "schema": {"type": "string"}},
    ]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "new required query parameter added" in result.stdout


def test_path_item_required_parameter_removed_fails(tmp_path: Path) -> None:
    """A required path-item parameter removed in the new document is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["paths"]["/api/v1/widgets"]["parameters"] = [
        {"name": "cursor", "in": "query", "required": True, "schema": {"type": "string"}},
    ]
    result = _run(tmp_path, base, _base_spec())
    assert result.returncode == 1
    assert "required query parameter removed" in result.stdout


def test_operation_level_parameter_overrides_path_item(tmp_path: Path) -> None:
    """Operation-level parameters override path-item entries by (in, name).

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["paths"]["/api/v1/widgets"]["parameters"] = [
        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer"}},
    ]
    new = copy.deepcopy(base)
    new["paths"]["/api/v1/widgets"]["get"]["parameters"] = [
        {"name": "limit", "in": "query", "required": True, "schema": {"type": "integer"}},
    ]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "optional parameter became required" in result.stdout


def test_allof_with_scalar_type_change_fails(tmp_path: Path) -> None:
    """A declared scalar type with allOf constraints keeps its signature.

    Regression test: classifying every allOf schema as ``object`` masked
    ``type: string`` -> ``type: integer`` changes behind constraint parts.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["Widget"]["properties"]["id"] = {
        "type": "string",
        "allOf": [{"maxLength": 20}],
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["Widget"]["properties"]["id"] = {
        "type": "integer",
        "allOf": [{"minimum": 0}],
    }
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "field type changed" in result.stdout


def test_allof_ref_only_composition_still_detected_fails(tmp_path: Path) -> None:
    """A $ref-only allOf composition resolves to the referenced object shape.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetPair"] = {
        "allOf": [{"$ref": "#/components/schemas/Widget"}],
    }
    del base["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    base["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"] = {
        "allOf": [{"$ref": "#/components/schemas/WidgetPair"}],
    }
    new = copy.deepcopy(base)
    del new["components"]["schemas"]["Widget"]["properties"]["id"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "response field removed" in result.stdout


def test_enum_restriction_dropped_passes(tmp_path: Path) -> None:
    """Dropping the enum restriction from a schema is widening, not breaking.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    del new["components"]["schemas"]["Widget"]["properties"]["flavor"]["enum"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 0


def test_enum_narrowing_still_fails(tmp_path: Path) -> None:
    """Narrowing an enum restriction is still reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    new["components"]["schemas"]["Widget"]["properties"]["flavor"]["enum"] = ["a"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "enum values removed" in result.stdout


def test_nested_required_property_fails(tmp_path: Path) -> None:
    """A nested property of an existing request object becoming required fails.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetInput"]["properties"]["metadata"] = {
        "type": "object",
        "properties": {"tag": {"type": "string"}},
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["WidgetInput"]["properties"]["metadata"]["required"] = ["tag"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout
    assert "metadata" in result.stdout


def test_nested_required_property_in_array_items_fails(tmp_path: Path) -> None:
    """A nested required property inside array items is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetInput"]["properties"]["metadata"] = {
        "type": "object",
        "properties": {
            "tags": {
                "type": "array",
                "items": {"type": "object", "properties": {"key": {"type": "string"}}},
            },
        },
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["WidgetInput"]["properties"]["metadata"]["properties"]["tags"]["items"]["required"] = [
        "key"
    ]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout


def test_response_media_type_removed_fails(tmp_path: Path) -> None:
    """Dropping a previously present response media type is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    new = _base_spec()
    del new["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]
    result = _run(tmp_path, _base_spec(), new)
    assert result.returncode == 1
    assert "media type application/json removed" in result.stdout


def test_nullable_object_nested_required_fails(tmp_path: Path) -> None:
    """A required entry inside a nullable object branch is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetInput"]["properties"]["metadata"] = {
        "anyOf": [
            {"type": "object", "properties": {"tag": {"type": "string"}}},
            {"type": "null"},
        ],
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["WidgetInput"]["properties"]["metadata"]["anyOf"][0]["required"] = ["tag"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout
    assert "metadata" in result.stdout


def test_nullable_array_items_nested_required_fails(tmp_path: Path) -> None:
    """A required entry inside a nullable array's object items is reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetInput"]["properties"]["metadata"] = {
        "anyOf": [
            {
                "type": "array",
                "items": {"type": "object", "properties": {"key": {"type": "string"}}},
            },
            {"type": "null"},
        ],
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["WidgetInput"]["properties"]["metadata"]["anyOf"][0]["items"]["required"] = ["key"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout


def test_sibling_required_beside_anyof_fails(tmp_path: Path) -> None:
    """A required sibling beside anyOf is preserved and reported.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    base["components"]["schemas"]["WidgetInput"]["properties"]["metadata"] = {
        "anyOf": [{"type": "object"}, {"type": "null"}],
        "properties": {"tag": {"type": "string"}},
    }
    new = copy.deepcopy(base)
    new["components"]["schemas"]["WidgetInput"]["properties"]["metadata"]["required"] = ["tag"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "request body properties became required" in result.stdout
    assert "metadata" in result.stdout


def test_nullable_response_field_removed_fails(tmp_path: Path) -> None:
    """A response schema wrapped in nullable anyOf still reports field removals.

    Args:
        tmp_path: Pytest temporary directory.
    """
    base = _base_spec()
    schema = base["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    original = copy.deepcopy(schema)
    schema.clear()
    schema["anyOf"] = [original, {"type": "null"}]
    new = copy.deepcopy(base)
    del new["components"]["schemas"]["Widget"]["properties"]["id"]
    result = _run(tmp_path, base, new)
    assert result.returncode == 1
    assert "response field removed" in result.stdout


def test_nullable_response_unchanged_passes(tmp_path: Path) -> None:
    """Identical nullable response schemas produce no findings.

    Args:
        tmp_path: Pytest temporary directory.
    """
    spec = _base_spec()
    schema = spec["paths"]["/api/v1/widgets"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    original = copy.deepcopy(schema)
    schema.clear()
    schema["anyOf"] = [original, {"type": "null"}]
    result = _run(tmp_path, copy.deepcopy(spec), spec)
    assert result.returncode == 0
