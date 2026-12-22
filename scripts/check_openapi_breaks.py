#!/usr/bin/env python3
"""Fail when a committed Gateway OpenAPI artifact drops existing contract surface.

Compares two ``docs/user/api/openapi.v1.json`` documents (base vs new) and reports
**breaking changes under ``/api/v1``** per ADR-060:

- an endpoint (path + method) or response status code was removed
- a required request parameter was added, made required, or removed
- the required request body was removed
- a request-body object property was made required
- a response-body property was removed or changed type
- an enum value was removed from a response schema

Additive changes (new endpoints, new optional fields / parameters, new
status codes, new enum values) are not reported. This is a smoke-level
guard for the ADR-060 contract — not a full semantic diff — and it
resolves local ``$ref`` references and ``allOf`` compositions only.
Parameters are compared effectively: path-item-level ``parameters`` apply to
every operation under the path, with operation-level entries overriding
them by ``(in, name)``.

Usage: ``check_openapi_breaks.py BASE_JSON NEW_JSON``
Exit codes: 0 = no breaking changes, 1 = breaking changes found, 2 = usage error.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import TypedDict, cast

_MAX_DEPTH = 8

type JsonObject = dict[str, JsonValue]
type JsonValue = JsonObject | list[JsonValue] | str | int | float | bool | None


class _Shape(TypedDict):
    type: object
    properties: dict[str, JsonValue]
    required: set[str]


def _load(path: str) -> JsonObject:
    try:
        data: object = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: cannot read {path}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if not isinstance(data, dict):
        print(f"error: {path} does not contain a JSON object", file=sys.stderr)
        raise SystemExit(2)
    return cast(JsonObject, data)


def _resolve_ref(doc: JsonObject, node: object, depth: int = 0) -> object:
    if depth > _MAX_DEPTH or not isinstance(node, dict):
        return node
    ref = node.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return node
    target: object = doc
    for part in ref[2:].split("/"):
        if isinstance(target, dict):
            target = target.get(part)
        else:
            return node
    return _resolve_ref(doc, target, depth + 1)


def _as_dict(value: object) -> JsonObject:
    return cast(JsonObject, value) if isinstance(value, dict) else {}


def _as_list(value: object) -> list[JsonValue]:
    return cast(list[JsonValue], value) if isinstance(value, list) else []


def _object_shape(doc: JsonObject, node: object, depth: int = 0) -> _Shape:
    """Merge an object schema (after $ref/allOf resolution) into one shape.

    Args:
        doc: The full OpenAPI document, used to resolve local ``$ref`` pointers.
        node: The schema node to normalize.
        depth: Recursion depth guard for nested allOf compositions.

    Returns:
        Mapping with ``type``, merged ``properties`` and merged ``required``.
    """
    node = _resolve_ref(doc, node, depth)
    if not isinstance(node, dict):
        return {"type": "object", "properties": {}, "required": set()}
    properties: dict[str, JsonValue] = dict(_as_dict(node.get("properties")))
    required: set[str] = {str(item) for item in _as_list(node.get("required"))}
    for part in _as_list(node.get("allOf")):
        sub = _object_shape(doc, part, depth + 1)
        properties.update(sub["properties"])
        required |= sub["required"]
    return {"type": node.get("type", "object"), "properties": properties, "required": required}


def _type_signature(doc: JsonObject, node: object, depth: int = 0) -> object:
    """Return a hashable type signature for a schema node.

    Args:
        doc: The full OpenAPI document, used to resolve local ``$ref`` pointers.
        node: The schema node to fingerprint.
        depth: Composition depth guard for recursive ``allOf`` / ``items`` chains.

    Returns:
        A hashable signature (``object``, ``enum``, a type name, or a nested tuple).
    """
    if depth > _MAX_DEPTH:
        return None
    node = _resolve_ref(doc, _unwrap_nullable_anyof(_resolve_ref(doc, node)))
    if not isinstance(node, dict):
        return None
    node_type = node.get("type")
    if isinstance(node_type, list):
        node_type = sorted(str(item) for item in node_type)
    if node_type == "array":
        return ("array", _type_signature(doc, node.get("items"), depth + 1))
    if node_type == "object" or "properties" in node:
        return "object"
    if node_type is None and node.get("enum"):
        return "enum"
    if node_type is None and _as_list(node.get("allOf")):
        # No declared type or object shape. Derive the signature from the
        # composition instead of unconditionally classifying as "object":
        # declared scalar constraints (e.g. ``string`` + ``maxLength``) must
        # keep their declared type, and $ref-only object compositions resolve
        # to "object" so ``_object_shape`` can compare them.
        for part in _as_list(node.get("allOf")):
            part_signature = _type_signature(doc, part, depth + 1)
            if part_signature is not None:
                return part_signature
        return None
    return node_type


def _find_type_changes(
    base: object, new: object, doc_base: JsonObject, doc_new: JsonObject, path: str, depth: int, findings: list[str]
) -> None:
    if depth > _MAX_DEPTH:
        return
    base_resolved = _resolve_ref(doc_base, _unwrap_nullable_anyof(_resolve_ref(doc_base, base)))
    new_resolved = _resolve_ref(doc_new, _unwrap_nullable_anyof(_resolve_ref(doc_new, new)))
    # Enum membership is only meaningful when the node declares an enum list.
    # Dropping the enum restriction from the new schema is widening, not
    # narrowing, so it is not reported (an explicitly empty enum still is).
    base_enum = base_resolved.get("enum") if isinstance(base_resolved, dict) else None
    new_enum = new_resolved.get("enum") if isinstance(new_resolved, dict) else None
    if isinstance(base_enum, list) and isinstance(new_enum, list):
        removed = {str(item) for item in base_enum} - {str(item) for item in new_enum}
        if removed:
            findings.append(f"enum values removed at {path}: {sorted(removed)}")
    base_type = _type_signature(doc_base, base)
    new_type = _type_signature(doc_new, new)
    if base_type != new_type:
        findings.append(f"field type changed at {path}: {base_type} -> {new_type}")
        return
    if not isinstance(base_resolved, dict) or not isinstance(new_resolved, dict):
        return
    if base_type == "object":
        base_shape = _object_shape(doc_base, base_resolved, depth)
        new_shape = _object_shape(doc_new, new_resolved, depth)
        new_props = new_shape["properties"]
        for name, base_prop in base_shape["properties"].items():
            if name not in new_props:
                findings.append(f"response field removed at {path}.{name}")
                continue
            _find_type_changes(base_prop, new_props[name], doc_base, doc_new, f"{path}.{name}", depth + 1, findings)
        return
    if isinstance(base_type, tuple):  # array
        _find_type_changes(
            base_resolved.get("items"),
            new_resolved.get("items"),
            doc_base,
            doc_new,
            f"{path}[]",
            depth + 1,
            findings,
        )


def _iter_operations(doc: JsonObject) -> Iterator[tuple[tuple[str, str], JsonObject, JsonObject]]:
    for path, item in _as_dict(doc.get("paths")).items():
        path_item = _as_dict(item)
        if not path_item:
            continue
        for method, operation in path_item.items():
            if method.lower() in {"get", "post", "put", "patch", "delete", "options", "head", "trace"} and isinstance(
                operation,
                dict,
            ):
                yield (path, method.lower()), path_item, operation


def _parameter_key(param: JsonObject) -> tuple[str, str]:
    return (str(param.get("in", "")), str(param.get("name", "")))


def _resolve_parameters(doc: JsonObject, raw: object) -> list[JsonObject]:
    params: list[JsonObject] = []
    for entry in _as_list(raw):
        param = _as_dict(_resolve_ref(doc, entry))
        if param:
            params.append(param)
    return params


def _effective_parameters(doc: JsonObject, path_item: JsonObject, operation: JsonObject) -> list[JsonObject]:
    """Merge path-item-level and operation-level parameters.

    Path-item ``parameters`` apply to every operation under the path;
    operation-level entries override them by ``(in, name)``.

    Args:
        doc: The full OpenAPI document, used to resolve local ``$ref`` pointers.
        path_item: The OpenAPI path item object holding path-level parameters.
        operation: The operation object whose parameters are merged on top.

    Returns:
        The effective parameter list with path-level entries overridden by
        operation-level entries sharing the same ``(in, name)`` key.
    """
    merged: dict[tuple[str, str], JsonObject] = {}
    for raw in (path_item.get("parameters"), operation.get("parameters")):
        for param in _resolve_parameters(doc, raw):
            merged[_parameter_key(param)] = param
    return list(merged.values())


def _check_parameters(
    base_path_item: JsonObject,
    base_op: JsonObject,
    new_path_item: JsonObject,
    new_op: JsonObject,
    base_doc: JsonObject,
    new_doc: JsonObject,
    path: str,
    method: str,
    findings: list[str],
) -> None:
    base_params = _effective_parameters(base_doc, base_path_item, base_op)
    new_params = _effective_parameters(new_doc, new_path_item, new_op)
    base_by_key = {_parameter_key(p): p for p in base_params}
    new_by_key = {_parameter_key(p): p for p in new_params}
    for key, base_param in base_by_key.items():
        new_param = new_by_key.get(key)
        if new_param is None:
            if base_param.get("required"):
                findings.append(f"required {key[0]} parameter removed at {method.upper()} {path}: {key[1]}")
            continue
        if not base_param.get("required") and new_param.get("required"):
            findings.append(f"optional parameter became required at {method.upper()} {path} {key[0]}: {key[1]}")
    for key, new_param in new_by_key.items():
        if new_param.get("required") and key not in base_by_key:
            findings.append(f"new required {key[0]} parameter added at {method.upper()} {path}: {key[1]}")


def _unwrap_nullable_anyof(node: object) -> object:
    """Unwrap an ``anyOf`` with exactly one non-null branch.

    Mirrors the nullable-object idiom (``anyOf: [<schema>, {"type": "null"}]``)
    used for optional request bodies. Direct objects, direct arrays, and
    pure-null wrappers are returned unchanged.

    Args:
        node: The schema node to inspect.

    Returns:
        The single non-null branch when present, otherwise ``node``.
    """
    if not isinstance(node, dict):
        return node
    branches = _as_list(node.get("anyOf"))
    if not branches:
        return node

    def _is_null_branch(branch: object) -> bool:
        if not isinstance(branch, dict):
            return False
        branch_type = branch.get("type")
        if isinstance(branch_type, str):
            return branch_type == "null"
        if isinstance(branch_type, list):
            return {str(item) for item in branch_type} == {"null"}
        return False

    non_null = [branch for branch in branches if not _is_null_branch(branch)]
    if len(non_null) != 1 or not isinstance(non_null[0], dict):
        return non_null[0] if len(non_null) == 1 else node
    # Preserve applicable sibling constraints (``properties``, ``required``)
    # from the wrapping schema; both combine with the selected branch.
    merged = dict(non_null[0])
    for key, value in node.items():
        if key == "anyOf":
            continue
        if key == "properties" and isinstance(value, dict):
            branch_properties = merged.get("properties")
            combined_properties = dict(branch_properties) if isinstance(branch_properties, dict) else {}
            combined_properties.update(value)
            merged["properties"] = combined_properties
        elif key == "required":
            merged["required"] = list(dict.fromkeys(_as_list(merged.get("required")) + _as_list(value)))
        else:
            merged.setdefault(key, value)
    return merged


def _find_nested_required_changes(
    base: object,
    new: object,
    doc_base: JsonObject,
    doc_new: JsonObject,
    path: str,
    depth: int,
    findings: list[str],
) -> None:
    """Detect newly required properties in existing request-object subtrees.

    Traverses existing (present in the base schema) object properties and
    array items with bounded recursion, resolving local ``$ref`` references
    and ``allOf`` compositions like the response-side comparison. Newly
    added optional properties remain compatible, so only subtrees that exist
    in the base document are visited.

    Args:
        base: The base schema node to traverse.
        new: The new schema node to compare against.
        doc_base: The full base OpenAPI document for ``$ref`` resolution.
        doc_new: The full new OpenAPI document for ``$ref`` resolution.
        path: Dotted path prefix used in findings.
        depth: Recursion depth guard.
        findings: Findings accumulator.
    """
    if depth > _MAX_DEPTH:
        return
    base_resolved = _resolve_ref(doc_base, _unwrap_nullable_anyof(_resolve_ref(doc_base, base)))
    new_resolved = _resolve_ref(doc_new, _unwrap_nullable_anyof(_resolve_ref(doc_new, new)))
    if not isinstance(base_resolved, dict) or not isinstance(new_resolved, dict):
        return
    if base_resolved.get("type") == "array":
        _find_nested_required_changes(
            base_resolved.get("items"),
            new_resolved.get("items"),
            doc_base,
            doc_new,
            f"{path}[]",
            depth + 1,
            findings,
        )
        return
    base_shape = _object_shape(doc_base, base_resolved, depth)
    new_shape = _object_shape(doc_new, new_resolved, depth)
    added = new_shape["required"] - base_shape["required"]
    if added:
        findings.append(f"request body properties became required at {path}: {sorted(added)}")
    for name, base_prop in base_shape["properties"].items():
        new_prop = new_shape["properties"].get(name)
        if new_prop is None:
            continue  # Removed properties are reported by the response-side comparison.
        _find_nested_required_changes(base_prop, new_prop, doc_base, doc_new, f"{path}.{name}", depth + 1, findings)


def _check_request_body(
    base_op: JsonObject,
    new_op: JsonObject,
    base_doc: JsonObject,
    new_doc: JsonObject,
    path: str,
    method: str,
    findings: list[str],
) -> None:
    base_body_raw = base_op.get("requestBody")
    new_body_raw = new_op.get("requestBody")
    if base_body_raw is None:
        return
    base_body = _as_dict(_resolve_ref(base_doc, base_body_raw))
    new_body = _as_dict(_resolve_ref(new_doc, new_body_raw)) if new_body_raw is not None else {}
    if not base_body:
        return
    if not new_body:
        if base_body.get("required"):
            findings.append(f"required request body removed at {method.upper()} {path}")
        return
    base_content = _as_dict(base_body.get("content"))
    new_content = _as_dict(new_body.get("content"))
    for content_type, base_media_raw in base_content.items():
        base_media = _as_dict(base_media_raw)
        new_media = _as_dict(new_content.get(content_type))
        if not base_media or not new_media:
            continue
        base_shape = _object_shape(base_doc, _resolve_ref(base_doc, base_media.get("schema")))
        new_shape = _object_shape(new_doc, _resolve_ref(new_doc, new_media.get("schema")))
        added_required = new_shape["required"] - base_shape["required"]
        if added_required:
            findings.append(
                f"request body properties became required at {method.upper()} {path} "
                f"({content_type}): {sorted(added_required)}"
            )
        prefix = f"{method.upper()} {path} ({content_type})"
        for name, base_prop in base_shape["properties"].items():
            new_prop = new_shape["properties"].get(name)
            if new_prop is None:
                continue
            _find_nested_required_changes(base_prop, new_prop, base_doc, new_doc, f"{prefix}.{name}", 0, findings)


def _check_responses(
    base_op: JsonObject,
    new_op: JsonObject,
    base_doc: JsonObject,
    new_doc: JsonObject,
    path: str,
    method: str,
    findings: list[str],
) -> None:
    base_responses = _as_dict(base_op.get("responses"))
    new_responses = _as_dict(new_op.get("responses"))
    for code, base_response_raw in base_responses.items():
        if code not in new_responses:
            findings.append(f"response status code {code} removed at {method.upper()} {path}")
            continue
        base_response = _as_dict(_resolve_ref(base_doc, base_response_raw))
        new_response = _as_dict(_resolve_ref(new_doc, new_responses[code]))
        new_content = _as_dict(new_response.get("content"))
        for content_type, base_media_raw in _as_dict(base_response.get("content")).items():
            base_media = _as_dict(base_media_raw)
            new_media = _as_dict(new_content.get(content_type))
            if not base_media:
                continue
            if not new_media:
                findings.append(
                    f"response content media type {content_type} removed at {method.upper()} {path} response {code}"
                )
                continue
            base_schema = _resolve_ref(base_doc, base_media.get("schema"))
            new_schema = _resolve_ref(new_doc, new_media.get("schema"))
            _find_type_changes(
                base_schema,
                new_schema,
                base_doc,
                new_doc,
                f"{method.upper()} {path} response {code} ({content_type}) body",
                0,
                findings,
            )


def main(argv: list[str] | None = None) -> int:
    """Run the break-diff; return 0 (clean), 1 (breaking) or 2 (usage).

    Args:
        argv: CLI arguments; defaults to ``sys.argv[1:]``.

    Returns:
        Exit code for the process.
    """
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    base_doc = _load(args[0])
    new_doc = _load(args[1])
    findings: list[str] = []
    base_paths = _as_dict(new_doc.get("paths"))
    for (path, method), base_path_item, base_op in _iter_operations(base_doc):
        new_item = _as_dict(base_paths.get(path))
        new_op_raw = new_item.get(method)
        if not isinstance(new_op_raw, dict):
            findings.append(f"endpoint removed at {method.upper()} {path}")
            continue
        new_op = new_op_raw
        _check_parameters(base_path_item, base_op, new_item, new_op, base_doc, new_doc, path, method, findings)
        _check_request_body(base_op, new_op, base_doc, new_doc, path, method, findings)
        _check_responses(base_op, new_op, base_doc, new_doc, path, method, findings)
    if findings:
        print(f"Breaking changes detected ({len(findings)}) — these require an /api/v2 bump (ADR-060):")
        for finding in findings:
            print(f"  - {finding}")
        return 1
    print("No breaking changes detected against the base artifact.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
