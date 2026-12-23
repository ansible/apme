"""YAML field extraction and reconciliation helpers for content nodes."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import cast

from apme_engine.graph.content_model import ContentNode as ContentNode
from apme_engine.graph.content_model import NodeState as NodeState
from apme_engine.graph.module_options import local_action_options, parse_file_module_options
from apme_engine.graph.types import YAMLDict, YAMLValue
from apme_engine.graph.yaml_sanitize import _BECOME_KEYS as _BECOME_KEYS
from apme_engine.graph.yaml_sanitize import _MISSING_VALUE as _MISSING_VALUE
from apme_engine.graph.yaml_sanitize import _TASK_META_KEYS as _TASK_META_KEYS
from apme_engine.graph.yaml_sanitize import _as_str_list as _as_str_list
from apme_engine.graph.yaml_sanitize import _contains_external_alias_placeholder as _contains_external_alias_placeholder
from apme_engine.graph.yaml_sanitize import _SanitizedFragment as _SanitizedFragment


def _lookup_path(root: object, path: tuple[str | int, ...]) -> object:
    """Return the value at a parsed YAML path.

    Args:
        root: Parsed YAML value to traverse.
        path: Sequence of string mapping keys and integer sequence indices.

    Returns:
        Value at the path, or ``_MISSING_VALUE`` when the path is absent.
    """
    value = root
    for step in path:
        if isinstance(value, Mapping):
            if step not in value:
                return _MISSING_VALUE
            value = value[step]
        elif isinstance(value, list) and isinstance(step, int):
            if step < 0 or step >= len(value):
                return _MISSING_VALUE
            value = value[step]
        else:
            return _MISSING_VALUE
    return value


def _mapping_at_path(root: object, path: tuple[str | int, ...]) -> Mapping[object, object] | None:
    """Return the mapping at a mapping path from a parsed YAML fragment.

    Args:
        root: Parsed YAML value to traverse.
        path: Sequence of string mapping keys and integer sequence indices.

    Returns:
        Mapping at the path, or ``None`` when the path is absent or not a
        mapping.
    """
    value = _lookup_path(root, path)
    return value if isinstance(value, Mapping) else None


def _changed_alias_sources(
    previous_sanitized: _SanitizedFragment | None,
    sanitized: _SanitizedFragment,
    previous_parsed: Mapping[str, object] | None,
) -> bool:
    """Return True when an edit changes or adds an unresolvable alias source.

    Args:
        previous_sanitized: Sanitized previous fragment, or None when the
            previous fragment had no external aliases.
        sanitized: Sanitized new fragment.
        previous_parsed: Parsed previous fragment.

    Returns:
        True when a new or changed alias cannot be resolved from the
        previously resolved fields.
    """
    previous_value_aliases = previous_sanitized.value_aliases if previous_sanitized is not None else {}
    previous_merge_aliases = previous_sanitized.merge_aliases if previous_sanitized is not None else {}
    for path, alias in sanitized.value_aliases.items():
        previous_alias = previous_value_aliases.get(path)
        if previous_alias is not None:
            if previous_alias != alias:
                return True
            continue
        if previous_parsed is not None and _lookup_path(previous_parsed, path) is not _MISSING_VALUE:
            return True
    return any(previous_merge_aliases.get(path) != aliases for path, aliases in sanitized.merge_aliases.items())


def _removed_merge_overrides(
    previous_parsed: Mapping[str, object],
    new_parsed: Mapping[str, object],
    merge_paths: frozenset[tuple[str | int, ...]],
) -> bool:
    """Return True when an edit drops an explicit override from a merged mapping.

    Sanitizing an external merge removes the merged keys from the parsed
    fragment. Previously resolved entries at that path are only valid while
    the edit keeps every explicit key (or removes the merge altogether).
    Removing an explicit override while the merge remains could expose a
    different merged value that cannot be resolved from the fragment alone.

    Args:
        previous_parsed: Parsed sanitized mapping before the edit.
        new_parsed: Parsed sanitized mapping after the edit.
        merge_paths: Mapping paths that still contain an external merge.

    Returns:
        True when an explicit key was removed at a remaining merge path.
    """
    for path in merge_paths:
        old_mapping = _mapping_at_path(previous_parsed, path)
        if old_mapping is None:
            continue
        new_mapping = _mapping_at_path(new_parsed, path)
        if new_mapping is None:
            if old_mapping:
                return True
            continue
        if any(key not in new_mapping for key in old_mapping):
            return True
    return False


def _overlay_external_merges(
    new_value: object,
    old_value: object,
    merge_paths: frozenset[tuple[str | int, ...]],
    path: tuple[str | int, ...],
) -> object:
    """Preserve resolved mapping entries at external merge provenance paths.

    Args:
        new_value: Value parsed from the sanitized fragment.
        old_value: Previously resolved value for this path, or ``_MISSING_VALUE``.
        merge_paths: Mapping paths that contained an external merge.
        path: Current mapping path relative to the task mapping.

    Returns:
        Value with previously resolved entries preserved where an external
        merge was sanitized away.
    """
    if path in merge_paths:
        if not isinstance(old_value, dict):
            return new_value
        merged: dict[object, object] = copy.deepcopy(old_value)
        if isinstance(new_value, dict):
            for key, item in new_value.items():
                child_old = old_value.get(key, _MISSING_VALUE)
                merged[key] = _overlay_external_merges(item, child_old, merge_paths, (*path, key))
        return merged
    if isinstance(new_value, dict) and isinstance(old_value, dict):
        overlayed: dict[object, object] = {}
        for key, item in new_value.items():
            child_old = old_value.get(key, _MISSING_VALUE)
            overlayed[key] = _overlay_external_merges(item, child_old, merge_paths, (*path, key))
        return overlayed
    return new_value


def _preserved_field_value(node: ContentNode, key: str) -> object:
    """Return the node's current resolved value for a top-level YAML key.

    Args:
        node: ContentNode whose typed fields to read.
        key: Top-level task mapping key.

    Returns:
        Current resolved value, or ``_MISSING_VALUE`` when unavailable.
    """
    if key == "name":
        return node.name
    if key == "when":
        return node.when_expr
    if key == "vars":
        return node.variables
    if key == "become":
        return node.become
    if key == "tags":
        return node.tags
    if key == "loop":
        return node.loop
    if key == "loop_control":
        return node.loop_control
    if key == "register":
        return node.register
    if key == "environment":
        return node.environment
    if key == "no_log":
        return node.no_log
    if key == "ignore_errors":
        return node.ignore_errors
    if key == "changed_when":
        return node.changed_when
    if key == "failed_when":
        return node.failed_when
    if key == "delegate_to":
        return node.delegate_to
    if key == "notify":
        return node.notify
    if key == "listen":
        return node.listen
    return node.options.get(key, _MISSING_VALUE)


def _capture_resolved_fields(node: ContentNode) -> dict[str, object]:
    """Snapshot typed fields for a node whose YAML cannot be reparsed standalone.

    Args:
        node: ContentNode whose typed fields to snapshot.

    Returns:
        Dictionary of copied typed field values.
    """
    return {
        "module": node.module,
        "module_options": copy.deepcopy(node.module_options),
        "resolved_module_options": copy.deepcopy(node.resolved_module_options),
        "set_facts": copy.deepcopy(node.set_facts),
        "name": node.name,
        "when_expr": copy.deepcopy(node.when_expr),
        "variables": copy.deepcopy(node.variables),
        "become": copy.deepcopy(node.become),
        "tags": copy.deepcopy(node.tags),
        "loop": copy.deepcopy(node.loop),
        "loop_control": copy.deepcopy(node.loop_control),
        "register": node.register,
        "environment": copy.deepcopy(node.environment),
        "no_log": node.no_log,
        "ignore_errors": node.ignore_errors,
        "changed_when": copy.deepcopy(node.changed_when),
        "failed_when": copy.deepcopy(node.failed_when),
        "delegate_to": node.delegate_to,
        "notify": copy.deepcopy(node.notify),
        "listen": copy.deepcopy(node.listen),
        "options": copy.deepcopy(node.options),
        "schema_errors": copy.deepcopy(node.schema_errors),
    }


def _restore_node_state(node: ContentNode, state: NodeState) -> bool:
    """Restore a node's YAML and typed fields from a progression snapshot.

    Args:
        node: ContentNode to restore in place.
        state: Progression snapshot to restore from.

    Returns:
        True when typed fields were restored, or False when a legacy snapshot
        without ``resolved_fields`` could not be reparsed.
    """
    if state.resolved_fields is None:
        return node.update_from_yaml(state.yaml_lines)
    fields = state.resolved_fields
    node.yaml_lines = state.yaml_lines
    node.module = cast(str, fields["module"])
    node.module_options = cast(YAMLDict, fields["module_options"])
    node.resolved_module_options = cast(YAMLDict, fields["resolved_module_options"])
    node.set_facts = cast(YAMLDict, fields["set_facts"])
    node.name = cast(str | None, fields["name"])
    node.when_expr = cast(str | list[str] | None, fields["when_expr"])
    node.variables = cast(YAMLDict, fields["variables"])
    node.become = cast(YAMLDict | None, fields["become"])
    node.tags = cast(list[str], fields["tags"])
    node.loop = cast(YAMLValue, fields["loop"])
    node.loop_control = cast(YAMLDict | None, fields["loop_control"])
    node.register = cast(str | None, fields["register"])
    node.environment = cast(YAMLDict | None, fields["environment"])
    node.no_log = cast(bool | None, fields["no_log"])
    node.ignore_errors = cast(bool | None, fields["ignore_errors"])
    node.changed_when = cast(YAMLValue, fields["changed_when"])
    node.failed_when = cast(YAMLValue, fields["failed_when"])
    node.delegate_to = cast(str | None, fields["delegate_to"])
    node.notify = cast(list[str], fields["notify"])
    node.listen = cast(list[str], fields["listen"])
    node.options = cast(YAMLDict, fields["options"])
    node.schema_errors = cast(list[YAMLDict], fields.get("schema_errors", []))
    return True


def _reconcile_sanitized_value(
    new_value: object,
    old_value: object,
    merge_paths: frozenset[tuple[str | int, ...]],
    path: tuple[str | int, ...],
) -> object:
    """Reconcile a sanitized parsed value with its previously resolved value.

    Known entries in the sanitized mapping take effect while entries that
    still contain external-alias placeholders retain their previous resolved
    values. Mappings with external merge provenance preserve resolved
    entries unless a known edit replaces them.

    Args:
        new_value: Parsed value from the sanitized fragment.
        old_value: Previously resolved value for this path, or
            ``_MISSING_VALUE``.
        merge_paths: Mapping paths that contained an external merge.
        path: Current mapping path relative to the task mapping.

    Returns:
        Reconciled value, or ``_MISSING_VALUE`` when an alias placeholder has
        no previously resolved value to preserve.
    """
    if isinstance(new_value, dict):
        if path in merge_paths:
            if not isinstance(old_value, dict):
                return _reconcile_mapping_entries(new_value, _MISSING_VALUE, merge_paths, path)
            merged: dict[object, object] = copy.deepcopy(old_value)
            for key, item in new_value.items():
                if _contains_external_alias_placeholder(key):
                    continue
                child_old = old_value.get(key, _MISSING_VALUE)
                resolved = _reconcile_sanitized_value(item, child_old, merge_paths, (*path, key))
                if resolved is not _MISSING_VALUE:
                    merged[key] = resolved
            return merged
        return _reconcile_mapping_entries(new_value, old_value, merge_paths, path)
    if _contains_external_alias_placeholder(new_value):
        return copy.deepcopy(old_value) if old_value is not _MISSING_VALUE else _MISSING_VALUE
    return new_value


def _reconcile_mapping_entries(
    new_value: Mapping[object, object],
    old_value: object,
    merge_paths: frozenset[tuple[str | int, ...]],
    path: tuple[str | int, ...],
) -> dict[object, object]:
    """Reconcile mapping entries while preserving unresolved alias values.

    Args:
        new_value: Sanitized mapping to reconcile.
        old_value: Previously resolved mapping, or ``_MISSING_VALUE``.
        merge_paths: Mapping paths that contained an external merge.
        path: Current mapping path relative to the task mapping.

    Returns:
        Mapping with known edits applied and unresolved alias entries
        retained from the previous resolved mapping.
    """
    resolved_map: dict[object, object] = {}
    for key, item in new_value.items():
        if _contains_external_alias_placeholder(key):
            continue
        child_old = old_value.get(key, _MISSING_VALUE) if isinstance(old_value, dict) else _MISSING_VALUE
        path_key = key if isinstance(key, str | int) else str(key)
        resolved = _reconcile_sanitized_value(item, child_old, merge_paths, (*path, path_key))
        if resolved is not _MISSING_VALUE:
            resolved_map[key] = resolved
    return resolved_map


def _preserved_become_member(node: ContentNode, key: str) -> object:
    """Return the previously resolved value for a become* key.

    Args:
        node: ContentNode whose current resolved fields to inspect.
        key: One of ``become``, ``become_user``, ``become_method``,
            or ``become_flags``.

    Returns:
        Copied resolved value, or ``_MISSING_VALUE`` when unavailable.
    """
    options = node.options
    if isinstance(options, dict) and options.get(key) is not None:
        return copy.deepcopy(options[key])
    become = node.become
    if isinstance(become, dict) and become.get(key) is not None:
        return copy.deepcopy(become[key])
    return _MISSING_VALUE


def _module_key_from_parsed(parsed: Mapping[str, object]) -> str | None:
    """Return the module key from a parsed task mapping.

    Args:
        parsed: Parsed YAML task mapping.

    Returns:
        First non-metadata key without an external-alias placeholder, or
        ``None`` when no module key is present.
    """
    return next(
        (
            key
            for key in parsed
            if isinstance(key, str) and key not in _TASK_META_KEYS and not _contains_external_alias_placeholder(key)
        ),
        None,
    )


def _apply_sanitized_parsed_fields(
    node: ContentNode,
    parsed: dict[str, object],
    merge_paths: frozenset[tuple[str | int, ...]] = frozenset(),
    *,
    clear_no_log: bool = False,
    previous_module_key: str | None = None,
    previous_keys: frozenset[str] = frozenset(),
    preserve_merge_derived: bool = False,
) -> bool:
    """Update typed fields from a sanitized external-alias fragment.

    Sanitization replaces external aliases with placeholders and external
    merges with empty mappings.  Fields present in the parsed result with
    placeholders retain their already-resolved values, while explicit
    top-level edits and deletions take effect. Mappings with an external
    merge keep their resolved entries unless explicitly replaced by a mapping
    without merge provenance.

    Args:
        node: ContentNode to update in place.
        parsed: Parsed YAML dict from a sanitized fragment.
        merge_paths: Mapping paths that contained an external merge.
        clear_no_log: Whether a ``no_log`` source was removed without a
            task-level external merge that could still supply protection.
        previous_module_key: Module key from the previous fragment, used to
            distinguish module replacements from initial module assignment.
        previous_keys: Top-level keys explicitly present in the previous
            fragment.
        preserve_merge_derived: Whether an unchanged top-level external merge
            can still supply fields absent from the parsed fragment.

    Returns:
        True when fields were applied, or False when a module replacement
        has unresolved arguments and the update must be declined.
    """
    module_key = _module_key_from_parsed(parsed)
    module_value = parsed.get(module_key) if module_key is not None else None
    module_has_alias = module_key is not None and (
        _contains_external_alias_placeholder(module_value)
        or any(path and path[0] == module_key for path in merge_paths)
    )
    module_applicable = module_key is not None and (
        not module_has_alias or (isinstance(module_value, dict) and module_key == node.module)
    )

    effective: dict[str, object] = {}
    for key, value in parsed.items():
        if not isinstance(key, str):
            continue
        if _contains_external_alias_placeholder(key):
            continue
        if key == module_key:
            if not module_applicable:
                continue
            if isinstance(value, dict):
                resolved_module = _reconcile_sanitized_value(
                    value,
                    node.module_options if module_key == node.module else _MISSING_VALUE,
                    merge_paths,
                    (key,),
                )
                if resolved_module is _MISSING_VALUE:
                    module_applicable = False
                    continue
                effective[key] = resolved_module
            elif not _contains_external_alias_placeholder(value):
                effective[key] = value
            else:
                module_applicable = False
            continue
        if _contains_external_alias_placeholder(value):
            if key in _BECOME_KEYS:
                preserved_member = _preserved_become_member(node, key)
                if preserved_member is not _MISSING_VALUE:
                    effective[key] = preserved_member
            continue
        if any(path and path[0] == key for path in merge_paths):
            value = _overlay_external_merges(
                value,
                _preserved_field_value(node, key),
                merge_paths,
                (key,),
            )
        effective[key] = value

    baseline_module = previous_module_key or node.module
    if module_key is not None and baseline_module and module_key != baseline_module and not module_applicable:
        return False

    preserved_module_fields = (
        node.module,
        node.module_options,
        node.resolved_module_options,
        node.set_facts,
    )
    preserved_name = node.name
    preserved_when_expr = node.when_expr
    preserved_variables = node.variables
    preserved_become = node.become
    preserved_tags = node.tags
    preserved_loop = node.loop
    preserved_loop_control = node.loop_control
    preserved_register = node.register
    preserved_environment = node.environment
    preserved_no_log = node.no_log
    preserved_ignore_errors = node.ignore_errors
    preserved_changed_when = node.changed_when
    preserved_failed_when = node.failed_when
    preserved_delegate_to = node.delegate_to
    preserved_notify = node.notify
    preserved_listen = node.listen
    preserved_options = dict(node.options)

    def should_restore(key: str) -> bool:
        if key in parsed:
            return True
        if key in previous_keys:
            return False
        return preserve_merge_derived

    _apply_parsed_fields(node, effective)
    if not module_applicable:
        (
            node.module,
            node.module_options,
            node.resolved_module_options,
            node.set_facts,
        ) = preserved_module_fields

    if "name" not in effective and should_restore("name"):
        node.name = preserved_name
    if "when" not in effective and should_restore("when"):
        node.when_expr = preserved_when_expr
    if "vars" not in effective and should_restore("vars"):
        node.variables = preserved_variables
    if not any(key in effective for key in _BECOME_KEYS):
        if isinstance(preserved_become, dict):
            restored_become = {
                become_key: become_value
                for become_key, become_value in preserved_become.items()
                if isinstance(become_key, str) and should_restore(become_key)
            }
            node.become = restored_become if restored_become else None
        else:
            node.become = preserved_become
    if "tags" not in effective and should_restore("tags"):
        node.tags = preserved_tags
    loop_keys = {
        key
        for key in (*parsed.keys(), *previous_keys)
        if isinstance(key, str) and (key == "loop" or key.startswith("with_"))
    }
    if (
        "loop" not in effective
        and not any(key.startswith("with_") for key in effective)
        and (should_restore("loop") or any(should_restore(key) for key in loop_keys))
    ):
        node.loop = preserved_loop
    if "loop_control" not in effective and should_restore("loop_control"):
        node.loop_control = preserved_loop_control
    if "register" not in effective and should_restore("register"):
        node.register = preserved_register
    if "environment" not in effective and should_restore("environment"):
        node.environment = preserved_environment
    if "no_log" not in effective and not clear_no_log and should_restore("no_log"):
        node.no_log = preserved_no_log
    if "ignore_errors" not in effective and should_restore("ignore_errors"):
        node.ignore_errors = preserved_ignore_errors
    if "changed_when" not in effective and should_restore("changed_when"):
        node.changed_when = preserved_changed_when
    if "failed_when" not in effective and should_restore("failed_when"):
        node.failed_when = preserved_failed_when
    if "delegate_to" not in effective and should_restore("delegate_to"):
        node.delegate_to = preserved_delegate_to
    if "notify" not in effective and should_restore("notify"):
        node.notify = preserved_notify
    if "listen" not in effective and should_restore("listen"):
        node.listen = preserved_listen

    options = dict(node.options)
    for key, value in preserved_options.items():
        if key in effective:
            continue
        if clear_no_log and key == "no_log":
            continue
        if key in _BECOME_KEYS and any(become_key in effective for become_key in _BECOME_KEYS):
            continue
        if not isinstance(key, str) or not should_restore(key):
            continue
        options[key] = value
    node.options = options
    return True


def _apply_parsed_fields(node: ContentNode, parsed: dict[str, object]) -> None:
    """Update a ContentNode's typed fields from a parsed YAML dict.

    Mirrors the field extraction logic in ``GraphBuilder._build_task``
    but operates on a plain dict instead of a parsed object.

    Args:
        node: ContentNode to update in place.
        parsed: Parsed YAML dict (single task/handler mapping).
    """
    module_key = None
    raw_opts = None
    for key in parsed:
        if key not in _TASK_META_KEYS:
            module_key = str(key)
            raw_opts = parsed[key]
            break
    if module_key is None:
        local_action = local_action_options(cast(YAMLValue, parsed.get("local_action")))
        if local_action is not None:
            module_key, raw_opts = local_action

    if module_key is not None:
        previous_module = node.module
        previous_module_options = node.module_options
        node.module = module_key
        if isinstance(raw_opts, dict):
            node.module_options = cast(YAMLDict, raw_opts)
        elif raw_opts is not None:
            parsed_options = parse_file_module_options(module_key, cast(YAMLValue, raw_opts))
            node.module_options = parsed_options or cast(YAMLDict, {"_raw": raw_opts})
        else:
            node.module_options = {}
        if node.module != previous_module or node.module_options != previous_module_options:
            node.resolved_module_options = {}

    node.name = parsed.get("name") if isinstance(parsed.get("name"), str) else None  # type: ignore[assignment]

    when_raw = parsed.get("when")
    if isinstance(when_raw, str):
        node.when_expr = when_raw
    elif isinstance(when_raw, list):
        node.when_expr = [str(x) for x in when_raw]
    else:
        node.when_expr = None

    node.variables = cast(YAMLDict, parsed["vars"]) if isinstance(parsed.get("vars"), dict) else {}

    become_user = parsed.get("become_user")
    become_val = parsed.get("become")
    become_method = parsed.get("become_method")
    become_flags = parsed.get("become_flags")
    if any(v is not None for v in (become_val, become_user, become_method, become_flags)):
        node.become = cast(
            YAMLDict,
            {
                k: v
                for k, v in [
                    ("become", become_val),
                    ("become_user", become_user),
                    ("become_method", become_method),
                    ("become_flags", become_flags),
                ]
                if v is not None
            },
        )
    else:
        node.become = None

    node.tags = _as_str_list(parsed.get("tags"))

    loop_val = parsed.get("loop") or next(
        (parsed[k] for k in parsed if k.startswith("with_")),
        None,
    )
    node.loop = cast(YAMLValue, loop_val)

    loop_ctrl = parsed.get("loop_control")
    node.loop_control = cast(YAMLDict, loop_ctrl) if isinstance(loop_ctrl, dict) else None

    register_raw = parsed.get("register")
    node.register = register_raw if isinstance(register_raw, str) else None

    env_raw = parsed.get("environment")
    node.environment = cast(YAMLDict, env_raw) if isinstance(env_raw, dict) else None

    no_log_raw = parsed.get("no_log")
    node.no_log = no_log_raw if isinstance(no_log_raw, bool) else None

    ignore_raw = parsed.get("ignore_errors")
    node.ignore_errors = ignore_raw if isinstance(ignore_raw, bool) else None

    node.changed_when = cast(YAMLValue, parsed.get("changed_when"))
    node.failed_when = cast(YAMLValue, parsed.get("failed_when"))

    delegate_raw = parsed.get("delegate_to")
    node.delegate_to = delegate_raw if isinstance(delegate_raw, str) else None

    node.notify = _as_str_list(parsed.get("notify"))
    node.listen = _as_str_list(parsed.get("listen"))

    # set_facts: for set_fact modules, extract variable names from module args
    _SET_FACT_MODULES = frozenset(  # noqa: N806
        {"ansible.builtin.set_fact", "ansible.legacy.set_fact", "set_fact"},
    )
    if module_key in _SET_FACT_MODULES and isinstance(node.module_options, dict):
        node.set_facts = cast(
            YAMLDict,
            {k: v for k, v in node.module_options.items() if k != "cacheable"},
        )
    else:
        node.set_facts = {}

    # Rebuild generic options so node.options stays consistent with the YAML.
    # Mirrors GraphBuilder._build_task: exclude name, module key, and
    # block-structure keys.
    _BLOCK_KEYS = frozenset({"block", "rescue", "always"})  # noqa: N806
    options: dict[str, object] = {}
    for key, value in parsed.items():
        if key == "name" or key == module_key or key in _BLOCK_KEYS:
            continue
        options[key] = value
    node.options = cast(YAMLDict, options)
