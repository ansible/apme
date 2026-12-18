"""L025: Capitalize task/play name and keep notify references in sync."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING
from weakref import WeakKeyDictionary

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from apme_engine.engine.models import ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.graph.content_graph import ContentNode, NodeScope, NodeType
from apme_engine.graph.variable_helpers import enclosing_play_ids

if TYPE_CHECKING:
    from apme_engine.graph.content_graph import ContentGraph, TransformEditContext

ScopeKey = tuple[object, ...]


@dataclass
class _NotifyScopeIndex:
    """Cached handler and notify lookup tables for one notification scope.

    Attributes:
        scope_ids: Sorted graph node IDs in the scope.
        handler_ids_by_name: Handler node IDs indexed by handler name.
        handler_ids_by_topic: Handler node IDs indexed by ``listen`` topic.
        approved_handler_ids_by_name: Handler node IDs indexed by approved
            handler name.
        approved_handler_ids_by_topic: Handler node IDs indexed by approved
            ``listen`` topic.
        notify_holders: Node IDs indexed by each string in their ``notify``.
        approved_notify_holders: Node IDs indexed by each string in their
            approved-state ``notify``.
        has_templated_notify: Whether any notify entry in the scope contains
            a Jinja expression.
        revision: Graph content revision this index reflects.
    """

    scope_ids: tuple[str, ...]
    handler_ids_by_name: dict[str, set[str]]
    handler_ids_by_topic: dict[str, set[str]]
    approved_handler_ids_by_name: dict[str, set[str]]
    approved_handler_ids_by_topic: dict[str, set[str]]
    notify_holders: dict[str, set[str]]
    approved_notify_holders: dict[str, set[str]]
    has_templated_notify: bool
    revision: int


_SCOPE_CACHES: WeakKeyDictionary[ContentGraph, dict[ScopeKey, _NotifyScopeIndex]] = WeakKeyDictionary()


def _index_add(mapping: dict[str, set[str]], key: str, node_id: str) -> None:
    """Add a node ID to a cached lookup entry.

    Args:
        mapping: Lookup table from name/topic to node IDs.
        key: Name or topic key.
        node_id: Node ID to add.
    """
    if key:
        mapping.setdefault(key, set()).add(node_id)


def _index_remove(mapping: dict[str, set[str]], key: str, node_id: str) -> None:
    """Remove a node ID from a cached lookup entry.

    Args:
        mapping: Lookup table from name/topic to node IDs.
        key: Name or topic key.
        node_id: Node ID to remove.
    """
    nodes = mapping.get(key)
    if nodes is None:
        return
    nodes.discard(node_id)
    if not nodes:
        mapping.pop(key, None)


def _capitalize_name(name: str) -> str:
    """Apply L025's casing rule to a task or play name.

    Args:
        name: Original task/play name.

    Returns:
        Capitalized name.
    """
    sep = " | "
    if sep in name:
        idx = name.rfind(sep) + len(sep)
        prefix_part = name[:idx]
        rest = name[idx:]
        return prefix_part + rest[0].upper() + rest[1:] if rest else name[0].upper() + name[1:]
    return name[0].upper() + name[1:]


def _notify_entries_from_yaml(yaml_text: str) -> list[str]:
    """Extract string ``notify`` entries from a YAML fragment.

    Args:
        yaml_text: Task/handler YAML text.

    Returns:
        List of string notify entries, or an empty list when absent/unparseable.
    """
    if not yaml_text.strip():
        return []
    try:
        data = FormattedYAML(typ="rt", pure=True, version=(1, 1)).load(yaml_text)
    except Exception:  # noqa: BLE001
        return []
    mapping: object = data
    if isinstance(data, list):
        mapping = next((item for item in data if isinstance(item, CommentedMap)), None)
    if not isinstance(mapping, CommentedMap):
        return []
    notify = mapping.get("notify")
    if isinstance(notify, str):
        return [notify]
    if isinstance(notify, list | CommentedSeq):
        return [entry for entry in notify if isinstance(entry, str)]
    return []


def _notify_names_from_yaml(yaml_text: str) -> set[str]:
    """Extract string ``notify`` entries from a YAML fragment.

    Args:
        yaml_text: Task/handler YAML text.

    Returns:
        Set of string notify entries, or empty when absent/unparseable.
    """
    return set(_notify_entries_from_yaml(yaml_text))


def _notify_contains_template(yaml_text: str) -> bool:
    """Return whether a YAML fragment has a templated ``notify`` entry.

    Both scalar and list forms are inspected for Jinja expression markers.

    Args:
        yaml_text: Task/handler YAML text.

    Returns:
        True when any string notify entry contains a Jinja expression.
    """
    return any("{{" in entry or "{%" in entry for entry in _notify_entries_from_yaml(yaml_text))


def _notify_rewrite_safe_from_yaml(yaml_text: str, replacement_keys: set[str]) -> bool:
    """Return whether matching ``notify`` entries can be rewritten in YAML.

    Args:
        yaml_text: Task/handler YAML text.
        replacement_keys: Notify strings that would be replaced.

    Returns:
        True when matching entries are absent or can be rewritten safely.
    """
    if not yaml_text.strip():
        return True
    try:
        data = FormattedYAML(typ="rt", pure=True, version=(1, 1)).load(yaml_text)
    except Exception:  # noqa: BLE001
        return False
    mapping: object = data
    if isinstance(data, list):
        mapping = next((item for item in data if isinstance(item, CommentedMap)), None)
    if not isinstance(mapping, CommentedMap):
        return False
    notify = mapping.get("notify")
    if isinstance(notify, list | CommentedSeq):
        matches = any(isinstance(entry, str) and entry in replacement_keys for entry in notify)
        return not (matches and any(not isinstance(entry, str) for entry in notify))
    return True


def _approved_yaml_for_node(node: ContentNode) -> str:
    """Return the node's last approved YAML snapshot, or earliest baseline.

    Args:
        node: Node whose approved snapshot is requested.

    Returns:
        Approved YAML text when available; otherwise the first progression
        snapshot or the node's current YAML.
    """
    if node.progression:
        approved = next(
            (state for state in reversed(node.progression) if state.approved),
            node.progression[0],
        )
        return approved.yaml_lines
    return node.yaml_lines


def _handler_name_listen_from_yaml(yaml_text: str) -> tuple[str | None, list[str]]:
    """Extract handler name and listen topics from a YAML fragment.

    Args:
        yaml_text: Handler YAML text.

    Returns:
        Tuple of handler name (or None) and listen topic strings.
    """
    if not yaml_text.strip():
        return None, []
    try:
        data = FormattedYAML(typ="rt", pure=True, version=(1, 1)).load(yaml_text)
    except Exception:  # noqa: BLE001
        return None, []
    mapping: object = data
    if isinstance(data, list):
        mapping = next((item for item in data if isinstance(item, CommentedMap)), None)
    if not isinstance(mapping, CommentedMap):
        return None, []
    name_raw = mapping.get("name")
    name = name_raw if isinstance(name_raw, str) else None
    listen_raw = mapping.get("listen")
    if isinstance(listen_raw, str):
        return name, [listen_raw]
    if isinstance(listen_raw, list | CommentedSeq):
        return name, [entry for entry in listen_raw if isinstance(entry, str)]
    return name, []


def _has_malformed_notify_match(mapping: CommentedMap, old_names: set[str]) -> bool:
    """Return whether a matching notify list contains non-string entries.

    Args:
        mapping: Task/handler CommentedMap to inspect.
        old_names: Notify strings that would be rewritten.

    Returns:
        True when ``notify`` is a list containing a matching entry and a
        non-string entry, so it cannot be rewritten safely.
    """
    notify = mapping.get("notify")
    if not isinstance(notify, list | CommentedSeq):
        return False
    matches_old = any(isinstance(entry, str) and entry in old_names for entry in notify)
    return matches_old and any(not isinstance(entry, str) for entry in notify)


def _replace_notify(mapping: CommentedMap, replacements: dict[str, str]) -> bool:
    """Replace exact ``notify`` entries using a replacement table.

    Handles both the scalar string form and the sequence form while
    preserving the original field shape. A malformed list containing a
    matching entry is left untouched.

    Args:
        mapping: Task/handler CommentedMap to modify in-place.
        replacements: Mapping from matching notify text to replacement.

    Returns:
        True when at least one notify entry was updated.
    """
    notify = mapping.get("notify")
    if isinstance(notify, str):
        replacement = replacements.get(notify)
        if replacement is None:
            return False
        mapping["notify"] = replacement
        return True
    if isinstance(notify, list | CommentedSeq):
        if _has_malformed_notify_match(mapping, set(replacements)):
            return False
        changed = False
        for index, entry in enumerate(notify):
            if isinstance(entry, str) and entry in replacements:
                notify[index] = replacements[entry]
                changed = True
        return changed
    return False


def _containing_play_ids(graph: ContentGraph, node_id: str) -> set[str]:
    """Return play IDs containing a node, treating a play as containing itself.

    Args:
        graph: Graph containing the node.
        node_id: Node identifier.

    Returns:
        Enclosing play node identifiers.
    """
    node = graph.get_node(node_id)
    if node is not None and node.node_type == NodeType.PLAY:
        return {node_id}
    return set(enclosing_play_ids(graph, node_id))


def _notify_scope_key(graph: ContentGraph, node_id: str) -> ScopeKey:
    """Return a stable cache key for a node's notification scope.

    Args:
        graph: Graph containing the node being renamed.
        node_id: Node identifier being renamed.

    Returns:
        Cache key identifying the play(s) or role/taskfile container scope.
    """
    node = graph.get_node(node_id)
    if node is not None and node.node_type == NodeType.PLAY:
        return ("play", node_id)
    play_ids = tuple(sorted(enclosing_play_ids(graph, node_id)))
    if play_ids:
        return ("plays", play_ids)
    container_id: str | None = None
    for ancestor in graph.ancestors(node_id):
        if ancestor.node_type in (NodeType.PLAY, NodeType.ROLE):
            container_id = ancestor.node_id
            break
        if ancestor.node_type == NodeType.TASKFILE and container_id is None:
            container_id = ancestor.node_id
    if container_id is not None:
        container_node = graph.get_node(container_id)
        if container_node is not None and container_node.node_type == NodeType.ROLE:
            role_play_ids = tuple(sorted(enclosing_play_ids(graph, container_id)))
            if role_play_ids:
                return ("plays", role_play_ids)
        return ("container", container_id)
    return ("node", node_id)


def _build_scope_index(
    graph: ContentGraph,
    node_id: str,
    key: ScopeKey,
) -> _NotifyScopeIndex:
    """Build a notification scope index from the current graph.

    Args:
        graph: Graph containing the scope.
        node_id: Node requesting the scope index.
        key: Cache key returned by :func:`_notify_scope_key`.

    Returns:
        Newly built scope index.
    """
    kind = key[0]
    scope_ids: set[str] = set()
    if kind == "play":
        scope_ids.update(graph.play_scoped_node_ids(str(key[1])))
    elif kind == "plays":
        play_keys = key[1]
        if isinstance(play_keys, tuple):
            for play_id in play_keys:
                scope_ids.update(graph.play_scoped_node_ids(str(play_id)))
    elif kind == "container":
        container_id = str(key[1])
        scope_ids.update(graph.play_scoped_node_ids(container_id))
        container_node = graph.get_node(container_id)
        if container_node is not None and container_node.node_type == NodeType.ROLE:
            for play_id in enclosing_play_ids(graph, container_id):
                scope_ids.update(graph.play_scoped_node_ids(play_id))
    scope_ids.add(node_id)
    handler_ids_by_name: dict[str, set[str]] = {}
    handler_ids_by_topic: dict[str, set[str]] = {}
    approved_handler_ids_by_name: dict[str, set[str]] = {}
    approved_handler_ids_by_topic: dict[str, set[str]] = {}
    notify_holders: dict[str, set[str]] = {}
    approved_notify_holders: dict[str, set[str]] = {}
    has_templated_notify = False
    for scope_id in scope_ids:
        candidate = graph.get_node(scope_id)
        if candidate is None:
            continue
        approved_yaml = _approved_yaml_for_node(candidate)
        if not has_templated_notify and (
            _notify_contains_template(candidate.yaml_lines)
            or _notify_contains_template(approved_yaml)
            or any("{{" in name or "{%" in name for name in candidate.notify)
        ):
            has_templated_notify = True
        if candidate.node_type == NodeType.HANDLER:
            if candidate.name:
                _index_add(handler_ids_by_name, candidate.name, scope_id)
            for topic in candidate.listen:
                _index_add(handler_ids_by_topic, topic, scope_id)
            approved_name, approved_listen = _handler_name_listen_from_yaml(approved_yaml)
            if approved_name:
                _index_add(approved_handler_ids_by_name, approved_name, scope_id)
            for topic in approved_listen:
                _index_add(approved_handler_ids_by_topic, topic, scope_id)
        for notify_name in candidate.notify:
            _index_add(notify_holders, notify_name, scope_id)
        for notify_name in _notify_names_from_yaml(approved_yaml):
            _index_add(approved_notify_holders, notify_name, scope_id)
    return _NotifyScopeIndex(
        scope_ids=tuple(sorted(scope_ids)),
        handler_ids_by_name=handler_ids_by_name,
        handler_ids_by_topic=handler_ids_by_topic,
        approved_handler_ids_by_name=approved_handler_ids_by_name,
        approved_handler_ids_by_topic=approved_handler_ids_by_topic,
        notify_holders=notify_holders,
        approved_notify_holders=approved_notify_holders,
        has_templated_notify=has_templated_notify,
        revision=graph.content_revision,
    )


def _notify_scope_index(graph: ContentGraph, node_id: str) -> _NotifyScopeIndex:
    """Return a cached notification scope index, rebuilding if stale.

    Args:
        graph: Graph containing the scope.
        node_id: Node requesting the scope index.

    Returns:
        Scope index matching the graph's current content revision.
    """
    key = _notify_scope_key(graph, node_id)
    cache = _SCOPE_CACHES.setdefault(graph, {})
    index = cache.get(key)
    if index is None or index.revision != graph.content_revision:
        index = _build_scope_index(graph, node_id, key)
        cache[key] = index
    return index


def _handler_role_qualifiers(graph: ContentGraph, node: ContentNode) -> set[str]:
    """Return short and FQCN role names qualifying a handler.

    Args:
        graph: Graph containing the handler.
        node: Handler ContentNode.

    Returns:
        Role names usable as ``"<role> : <handler>"`` notify prefixes.
    """
    raw_names: list[str] = []
    if node.role_fqcn:
        raw_names.append(node.role_fqcn.strip())
    for ancestor in graph.ancestors(node.node_id):
        if ancestor.node_type == NodeType.ROLE:
            raw = (ancestor.role_fqcn or ancestor.name or "").strip()
            if raw:
                raw_names.append(raw)
            break
    qualifiers: set[str] = set()
    for raw in raw_names:
        if not raw:
            continue
        qualifiers.add(raw)
        qualifiers.add(raw.rsplit(".", 1)[-1])
    return qualifiers


def _notify_replacements(
    graph: ContentGraph,
    node: ContentNode,
    old_name: str,
    new_name: str,
    *,
    is_handler: bool,
) -> dict[str, str]:
    """Build notify replacement table for a task/handler rename.

    Args:
        graph: Graph containing the renamed node.
        node: Node being renamed.
        old_name: Original name.
        new_name: Capitalized replacement name.
        is_handler: Whether the renamed node is a handler.

    Returns:
        Mapping of matching notify entry text to replacement text.
    """
    replacements = {old_name: new_name}
    if is_handler:
        for qualifier in _handler_role_qualifiers(graph, node):
            replacements[f"{qualifier} : {old_name}"] = f"{qualifier} : {new_name}"
    return replacements


def _apply_graph_rename(
    old_name: str,
    new_name: str,
    session: TransformEditContext,
) -> bool:
    """Rename a node and update matching notify references transactionally.

    Handler renames update matching notify references in their play/role
    scope. Non-handler renames leave notify entries alone when the old name
    resolves to an actual handler name or listen topic, since rewriting them
    would retarget the handler. Unsafe renames (duplicate handler names,
    shared listen topics, cross-play shared taskfiles, or read-only
    references) are skipped entirely.

    Args:
        old_name: Original name.
        new_name: Capitalized name.
        session: Graph edit context providing scoped transactional access.

    Returns:
        True if the rename and all matching notify updates were staged;
        False when a reference cannot be corrected safely.
    """
    graph = session.graph
    current = graph.get_node(session.node_id)
    if current is None or current.scope != NodeScope.OWNED:
        return False

    scope_index = _notify_scope_index(graph, session.node_id)
    session.restrict_to(scope_index.scope_ids)
    is_handler = current.node_type == NodeType.HANDLER
    if is_handler and scope_index.has_templated_notify:
        return False
    handler_names = scope_index.handler_ids_by_name
    handler_listens = scope_index.handler_ids_by_topic
    approved_handler_names = scope_index.approved_handler_ids_by_name
    approved_handler_listens = scope_index.approved_handler_ids_by_topic
    replacements = _notify_replacements(
        graph,
        current,
        old_name,
        new_name,
        is_handler=is_handler,
    )
    replacement_keys = set(replacements)
    collision_names = replacement_keys | set(replacements.values())
    name_maps = (handler_names, approved_handler_names)
    listen_maps = (handler_listens, approved_handler_listens)

    if is_handler:
        for name in collision_names:
            if any(any(other_id != session.node_id for other_id in name_map.get(name, ())) for name_map in name_maps):
                return False
            if any(
                any(other_id != session.node_id for other_id in listen_map.get(name, ())) for listen_map in listen_maps
            ):
                return False
        rewrite_notify = True
    else:
        # A notify matching a real handler name/listen topic targets that
        # handler, not this task/block/play. Renaming the non-handler node
        # must not rewrite those notifications or retarget dangling ones onto
        # a handler that now shares the capitalized name.
        rewrite_notify = not any(
            name_map.get(name) or listen_map.get(name)
            for name in collision_names
            for name_map in name_maps
            for listen_map in listen_maps
        )

    target_ids: list[str] = []
    if rewrite_notify:
        current_play_ids = _containing_play_ids(graph, session.node_id)
        target_ids = sorted(
            {candidate_id for key in replacement_keys for candidate_id in scope_index.notify_holders.get(key, ())}
        )
        for candidate_id in target_ids:
            candidate = graph.get_node(candidate_id)
            if candidate is None:
                continue
            if candidate.scope != NodeScope.OWNED:
                return False
            candidate_play_ids = _containing_play_ids(graph, candidate.node_id)
            if candidate_play_ids - current_play_ids:
                return False
    target_id_set = set(target_ids)

    dependency_ids: set[int] = set()
    if rewrite_notify:
        current_holders = {node_id for key in replacement_keys for node_id in scope_index.notify_holders.get(key, ())}
        approved_holders = {
            node_id for key in replacement_keys for node_id in scope_index.approved_notify_holders.get(key, ())
        }

        def _require_pending_dependency(node_id: str) -> bool:
            pending_groups = graph.transform_groups_containing(node_id)
            if not pending_groups:
                return False
            dependency_ids.update(group.group_id for group in pending_groups)
            return True

        for node_id in sorted(approved_holders):
            holder = graph.get_node(node_id)
            if holder is None:
                return False
            approved_yaml = _approved_yaml_for_node(holder)
            if not _notify_rewrite_safe_from_yaml(approved_yaml, replacement_keys):
                if not _require_pending_dependency(node_id):
                    return False
                continue
            if node_id == session.node_id:
                continue
            if node_id not in current_holders and not _require_pending_dependency(node_id):
                return False

    def _update_target(mapping: CommentedMap) -> bool:
        return _replace_notify(mapping, replacements)

    for target_id in target_ids:
        if target_id == session.node_id:
            continue
        if not session.modify_node(target_id, _update_target):
            return False

    current_notify_changed = False

    def _rename_current(mapping: CommentedMap) -> bool:
        nonlocal current_notify_changed
        if rewrite_notify:
            if _has_malformed_notify_match(mapping, replacement_keys):
                return False
            current_notify_changed = _replace_notify(mapping, replacements)
        mapping["name"] = new_name
        return True

    if not session.modify_node(session.node_id, _rename_current):
        return False
    for group_id in sorted(dependency_ids):
        session.depend_on_group(group_id)

    def _update_scope_cache() -> None:
        scope_index.revision = graph.content_revision
        if is_handler:
            _index_remove(scope_index.handler_ids_by_name, old_name, session.node_id)
            _index_add(scope_index.handler_ids_by_name, new_name, session.node_id)
            _index_remove(scope_index.approved_handler_ids_by_name, old_name, session.node_id)
            _index_add(scope_index.approved_handler_ids_by_name, new_name, session.node_id)
        if rewrite_notify:
            for key, replacement in replacements.items():
                old_targets = set(scope_index.notify_holders.get(key, ()))
                for target_id in old_targets:
                    if target_id == session.node_id and not current_notify_changed:
                        continue
                    if target_id not in target_id_set and target_id != session.node_id:
                        continue
                    _index_remove(scope_index.notify_holders, key, target_id)
                    _index_add(scope_index.notify_holders, replacement, target_id)
                    _index_remove(scope_index.approved_notify_holders, key, target_id)
                    _index_add(scope_index.approved_notify_holders, replacement, target_id)

    session.add_commit_callback(_update_scope_cache)
    return True


def fix_name_casing(
    task: CommentedMap,
    violation: ViolationDict,
    session: TransformEditContext | None = None,
) -> bool:
    """Capitalize the first letter of a task or play name.

    When graph context is available, handler renames also update matching
    string and list ``notify`` entries in the same play/role scope so handlers
    are not orphaned. If a matching reference cannot be corrected safely, the
    rename is skipped entirely.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.
        session: Optional graph edit context for scoped notify updates.

    Returns:
        True if a change was applied.
    """
    name = task.get("name")
    if not isinstance(name, str) or not name:
        return False

    capitalized = _capitalize_name(name)
    if capitalized == name:
        return False

    if session is not None:
        return _apply_graph_rename(name, capitalized, session)

    task["name"] = capitalized
    return True
