"""Defaults inheritance helpers for graph nodes.

Extracted from ``content_model`` so the node model stays focused on state
and serialization.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from apme_engine.graph.types import YAMLDict

if TYPE_CHECKING:
    from apme_engine.graph.content_model import GraphState

_DYNAMIC_DEFAULTS_MARKERS = ("{{", "{%", "{#")
# Groups defined by ansible-core runtime metadata only extend external
# collection groups, never built-in file/package modules.
_BUILTIN_EXTERNAL_ACTION_GROUPS = frozenset(
    {"acme", "aws", "azure", "cpm", "docker", "gcp", "k8s", "os", "ovirt", "testgroup", "testlegacy", "vmware"}
)


def _normalize_defaults_layer(layer: object) -> YAMLDict:
    """Normalize a play/task/block module_defaults layer for guard checks.

    Ansible accepts either a mapping or an ordered list of mappings. List
    entries are merged in declaration order, where a later entry replaces an
    earlier entry for the same module/group key.

    Args:
        layer: Raw module_defaults value from a node option or edge.

    Returns:
        Mapping of module/group keys to option mappings.
    """
    if isinstance(layer, dict):
        return cast(YAMLDict, layer)
    if not isinstance(layer, list):
        return {}
    normalized: dict[str, object] = {}
    for entry in layer:
        if isinstance(entry, dict):
            normalized.update(entry)
        elif isinstance(entry, str) and any(marker in entry for marker in _DYNAMIC_DEFAULTS_MARKERS):
            normalized[entry] = {"mode": entry, "update_only": entry}
    return cast(YAMLDict, normalized)


def _defaults_target_module(name: object, module_key: str) -> bool:
    """Return True when a module_defaults entry may target *module_key*.

    Args:
        name: Module, group, or dynamic defaults key from a layer.
        module_key: Task module key.

    Returns:
        True for an exact module name, a legacy/builtin alias, a matching
        group key whose membership cannot be ruled out, or a dynamic key whose
        target cannot be established.
    """
    name_lower = str(name).strip().lower()
    if not name_lower:
        return False
    if any(marker in name_lower for marker in _DYNAMIC_DEFAULTS_MARKERS):
        return True
    module_lower = module_key.strip().lower()
    short_name = module_lower.rsplit(".", 1)[-1]
    accepted = {module_lower, short_name, f"ansible.builtin.{short_name}", f"ansible.legacy.{short_name}"}
    if name_lower in accepted:
        return True
    if not name_lower.startswith("group/"):
        return False
    group_name = name_lower[len("group/") :]
    is_builtin_module = module_lower.startswith(("ansible.builtin.", "ansible.legacy.")) or "." not in module_lower
    return not (is_builtin_module and group_name in _BUILTIN_EXTERNAL_ACTION_GROUPS)


def _defaults_supply_mode(layers: list[object], module_key: str) -> bool:
    """Return True when inherited module_defaults can supply a task mode.

    Args:
        layers: Ordered raw module_defaults layers from enclosing scopes.
        module_key: Task module key.

    Returns:
        True if a layer sets ``mode`` for the module, a matching group, or a
        dynamic defaults key.
    """
    for raw_layer in layers:
        for name, value in _normalize_defaults_layer(raw_layer).items():
            if isinstance(value, dict) and "mode" in value and _defaults_target_module(name, module_key):
                return True
    return False


def _update_only_may_be_enabled(value: object) -> bool:
    """Return True unless a defaults value is explicitly falsey for update_only.

    Args:
        value: ``update_only`` value from an inherited module_defaults layer.

    Returns:
        True when the value is true, dynamic, or otherwise not a known false.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        if any(marker in value for marker in _DYNAMIC_DEFAULTS_MARKERS):
            return True
        return value.strip().lower() not in {"", "false", "no", "off", "0"}
    return True


def _defaults_supply_update_only(layers: list[object], module_key: str) -> bool:
    """Return True when inherited module_defaults may enable ``update_only``.

    Layers from enclosing scopes are listed innermost-first in ``layers``.
    Their effective values are evaluated outermost-first so a nearer layer's
    explicit ``update_only: false`` overrides a more distant ``true``. Within
    one layer, group defaults apply first and an exact module entry overrides
    its group, matching Ansible's resolution order.

    Args:
        layers: Ordered raw module_defaults layers from enclosing scopes.
        module_key: Task module key.

    Returns:
        True if the effective matching layer may leave ``update_only``
        enabled.
    """
    effective: object | None = None
    has_value = False
    for raw_layer in reversed(layers):
        group_value: object | None = None
        has_group_value = False
        module_value: object | None = None
        has_module_value = False
        for name, value in _normalize_defaults_layer(raw_layer).items():
            if not isinstance(value, dict) or "update_only" not in value:
                continue
            if not _defaults_target_module(name, module_key):
                continue
            name_lower = str(name).strip().lower()
            is_group = name_lower.startswith("group/") and not any(
                marker in name_lower for marker in _DYNAMIC_DEFAULTS_MARKERS
            )
            if is_group:
                group_value = value["update_only"]
                has_group_value = True
            else:
                module_value = value["update_only"]
                has_module_value = True
        if has_group_value:
            effective = group_value
            has_value = True
        if has_module_value:
            effective = module_value
            has_value = True
    if not has_value:
        return False
    return _update_only_may_be_enabled(effective)


_DEFAULTS_PATH_LIMIT = 256


def _collect_defaults_paths(graph: GraphState, node_id: str) -> tuple[list[list[object]], bool]:
    """Collect inherited module_defaults layers per positional ancestry path.

    Shared included task files can be reached through several independent
    callers. Merging their layers into one precedence chain lets a nearer
    ``update_only: false`` from one include clear ``update_only: true`` from
    another. Each path is therefore collected separately, innermost-first.

    Args:
        graph: Graph containing the task and its positional ancestry.
        node_id: Node whose inherited defaults paths to collect.

    Returns:
        Tuple of per-path layer lists and whether traversal hit the safety
        limit (callers must then fail closed).
    """
    paths: list[list[object]] = []
    stack: list[tuple[str, list[object], frozenset[str]]] = [(node_id, [], frozenset({node_id}))]
    overflow = False
    steps = 0
    while stack:
        steps += 1
        if len(paths) >= _DEFAULTS_PATH_LIMIT or steps > _DEFAULTS_PATH_LIMIT * 8:
            overflow = True
            break
        current, layers, seen = stack.pop()
        current_layers = list(layers)
        current_node = graph.get_node(current)
        if current_node is not None:
            local_defaults = current_node.options.get("module_defaults")
            if isinstance(local_defaults, dict | list):
                current_layers.append(local_defaults)
            if current_node.module.rsplit(".", 1)[-1] in {"include_tasks", "include_role"}:
                apply_options = current_node.effective_module_options.get("apply")
                if isinstance(apply_options, dict):
                    applied_defaults = apply_options.get("module_defaults")
                    if isinstance(applied_defaults, dict | list):
                        current_layers.append(applied_defaults)
        parents: list[tuple[str, list[object], frozenset[str]]] = []
        for src, _, data in graph.g.in_edges(current, data=True):
            if not graph.is_positional_edge(src, current, data.get("edge_type")):
                continue
            if src in seen:
                continue
            edge_layers = list(current_layers)
            invocation = data.get("role_invocation")
            if isinstance(invocation, dict):
                invocation_defaults = invocation.get("module_defaults")
                if isinstance(invocation_defaults, dict | list):
                    edge_layers.append(invocation_defaults)
            parents.append((src, edge_layers, seen | {src}))
        if not parents:
            paths.append(current_layers)
        else:
            stack.extend(parents)
    return paths, overflow
