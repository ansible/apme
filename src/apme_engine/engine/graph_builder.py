"""GraphBuilder — constructs a ContentGraph from parsed project definitions (ADR-059).

Extracted from content_graph.py.  This module lives in engine/ because
it depends on ARI model types (Task, Play, Role, etc.).  The
ContentGraph data structure lives in apme_engine.graph.
"""

from __future__ import annotations

import copy
import os
import re
from typing import TYPE_CHECKING, cast

from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
    as_str_list,
    detect_indent,
)
from apme_engine.graph.types import YAMLDict

from . import logger

if TYPE_CHECKING:
    from .models import (
        Collection,
        Module,
        ObjectList,
        Play,
        Playbook,
        Role,
        RoleInPlay,
        Task,
        TaskFile,
    )

_JINJA_VAR = re.compile(r"\{\{.*?\}\}")
_TASKFILE_INSTANCE_TYPES = frozenset({NodeType.TASKFILE, NodeType.TASK, NodeType.HANDLER, NodeType.BLOCK})


def _has_template(value: str) -> bool:
    """Return True if the string contains Jinja2 template syntax.

    Args:
        value: String to inspect (e.g. task file path or argument).

    Returns:
        ``True`` if ``value`` contains ``{{`` (likely templating).
    """
    return "{{" in value


class GraphBuilder:
    """Constructs a ``ContentGraph`` from parsed project definitions.

    Consumes ``root_definitions`` and ``ext_definitions`` dicts produced
    by the project parser.  After ``.build()`` completes, ``resolve_failures``
    is populated with resolution bookkeeping.  ``extra_requirements`` is
    reserved for future use and currently remains empty.
    """

    def __init__(
        self,
        root_definitions: dict[str, object],
        ext_definitions: dict[str, object],
        *,
        scan_root: str = "",
    ) -> None:
        """Create a builder for graph construction from project definition maps.

        Args:
            root_definitions: Primary project definitions from the project parser.
            ext_definitions: External/referenced definitions merged after roots.
            scan_root: Optional filesystem root for path normalization (reserved).
        """
        self._root_defs = root_definitions
        self._ext_defs = ext_definitions
        self._scan_root = scan_root
        self._graph = ContentGraph()
        self._graph.scan_base = scan_root
        self._visited: set[str] = set()
        self._object_by_key: dict[str, object] = {}
        self._pending_role_dependencies: list[tuple[str, YAMLDict, int]] = []
        # Role references from tasks/handlers are wired after every role node
        # exists so a role built early cannot bind to a same-named role from
        # another subtree. Entries: (task nid, executable, edge type, options,
        # dynamic, conditional, referencing file).
        self._pending_role_task_refs: list[tuple[str, str, EdgeType, YAMLDict, bool, bool, str]] = []
        self._role_context_by_node: dict[str, str] = {}
        self._role_context_owner_by_node: dict[str, str] = {}
        self._role_instances: dict[str, dict[str, str]] = {}
        self._instance_node_ids: set[str] = set()

        self.extra_requirements: list[dict[str, object]] = []
        self.resolve_failures: dict[str, dict[str, int]] = {
            "module": {},
            "role": {},
            "taskfile": {},
        }

    def build(self) -> ContentGraph:
        """Build and return the ContentGraph.

        Builds a key-to-object lookup from all loaded definitions, then processes playbooks, roles, and
        taskfiles.  String keys in child lists (``Playbook.plays``,
        ``Play.tasks``, ``TaskFile.tasks``, etc.) are resolved through this
        lookup.

        Returns:
            Fully wired ``ContentGraph`` instance.
        """
        from .models import ObjectList, Role, TaskFile

        root_loaded = _load_all_definitions(self._root_defs)
        ext_loaded = _load_all_definitions(self._ext_defs)

        # Build flat key → object lookup for string-key resolution.
        types = ["collections", "roles", "taskfiles", "modules", "playbooks", "plays", "tasks"]
        for type_key in types:
            for loaded in (root_loaded, ext_loaded):
                obj_list = loaded.get(type_key, ObjectList())
                if isinstance(obj_list, ObjectList):
                    for item in obj_list.items:
                        if hasattr(item, "key") and item.key:
                            self._object_by_key[item.key] = item

        # Register handler taskfiles (handlers are stored on Role objects
        # but excluded from the flat definitions dict by the project loader).
        roles_list = root_loaded.get("roles", ObjectList())
        if isinstance(roles_list, ObjectList):
            for obj in roles_list.items:
                if not isinstance(obj, Role):
                    continue
                for h in obj.handlers:
                    if isinstance(h, TaskFile) and h.key:
                        self._object_by_key[h.key] = h
                        for task in h.tasks:
                            if hasattr(task, "key") and task.key:
                                self._object_by_key[task.key] = task

        self._build_from_loaded(root_loaded, NodeScope.OWNED)
        self._build_from_loaded(ext_loaded, NodeScope.REFERENCED)
        # Shared task files can be reached by multiple playbooks whose role
        # resolution contexts differ. Split them into per-caller instances
        # before wiring deferred role references.
        self._instantiate_shared_taskfiles()
        # Root plays are built before external role nodes exist, so a play can
        # record a role as unresolved that an external definition later
        # provides.  Reconcile against the completed role graph.
        self._reconcile_unresolved_role_refs()

        for parent_id, options, position in self._pending_role_dependencies:
            name = options.get("role", options.get("name", ""))
            parent_node = self._graph.get_node(parent_id)
            from_file = (parent_node.file_path if parent_node is not None else "") or ""
            target_id = (
                self._resolve_role_nid_by_name(
                    name,
                    from_file=from_file,
                    playbook_dir=self._role_context_by_node.get(parent_id),
                )
                if isinstance(name, str)
                else None
            )
            if target_id:
                target_id = self._bind_role_instance(target_id, parent_id)
                self._add_role_invocation_edge(parent_id, target_id, EdgeType.DEPENDENCY, options, position=position)

        # Resolve import_role/include_role references last: while roles are
        # being built, a same-named role from another subtree may not have a
        # node yet, and the global fallback would bind to the wrong one.
        for nid, executable, edge_type, options, dynamic, conditional, from_file in self._pending_role_task_refs:
            role_nid = self._resolve_role_nid_by_name(
                executable,
                from_file=from_file,
                playbook_dir=self._role_context_by_node.get(nid),
            )
            if role_nid:
                role_nid = self._bind_role_instance(role_nid, nid)
                self._add_role_invocation_edge(
                    nid,
                    role_nid,
                    edge_type,
                    options,
                    dynamic=dynamic,
                    conditional=conditional,
                )
            else:
                self.resolve_failures["role"][executable] = self.resolve_failures["role"].get(executable, 0) + 1
        self._wire_notify_listen()
        self._wire_data_flow()

        return self._graph

    def _resolve_key(self, key: str, expected_type: type | None = None) -> object | None:
        """Resolve a definition key string to the actual definition object.

        Args:
            key: Definition key string (e.g. ``play playbook:site.yml#play:[0]``).
            expected_type: If set, only return the object when it matches.

        Returns:
            The definition object, or ``None`` if not found or wrong type.
        """
        obj = self._object_by_key.get(key)
        if obj is None:
            return None
        if expected_type is not None and not isinstance(obj, expected_type):
            return None
        return obj

    def _build_from_loaded(
        self,
        loaded: dict[str, ObjectList],
        scope: NodeScope,
    ) -> None:
        """Process loaded definitions (playbooks, roles, taskfiles).

        Args:
            loaded: Output of ``load_all_definitions`` (playbooks, roles, taskfiles lists).
            scope: Whether nodes are owned project content or referenced externals.
        """
        from .models import Collection, ObjectList, Playbook, Role, TaskFile

        collections = loaded.get("collections", ObjectList())
        if isinstance(collections, ObjectList):
            for item in collections.items:
                if isinstance(item, Collection):
                    self._build_collection(item, scope)

        roles = loaded.get("roles", ObjectList())
        if isinstance(roles, ObjectList):
            for item in roles.items:
                if isinstance(item, Role):
                    self._build_role(item, scope)

        playbooks = loaded.get("playbooks", ObjectList())
        if isinstance(playbooks, ObjectList):
            for item in playbooks.items:
                if isinstance(item, Playbook):
                    self._build_playbook(item, scope)

        taskfiles = loaded.get("taskfiles", ObjectList())
        if isinstance(taskfiles, ObjectList):
            for item in taskfiles.items:
                if isinstance(item, TaskFile):
                    self._build_taskfile(item, scope=scope)

    # -- Collection ---------------------------------------------------------

    def _build_collection(self, coll: Collection, scope: NodeScope) -> str:
        """Build a COLLECTION graph node from a parsed Collection object.

        Normalizes the parser's raw data structures:

        - ``coll.metadata`` may be ``MANIFEST.json`` (galaxy.yml fields nested
          under ``collection_info``) or a flat ``galaxy.yml`` dict.  We store
          the raw dict as ``collection_metadata`` and extract ``namespace``/
          ``name`` from whichever level they appear.
        - ``coll.files`` may be ``FILES.json`` (a dict with a ``files`` list
          of ``{"name": ...}`` entries) or a flat list/dict of paths.  We
          normalize to a flat ``list[str]`` of relative paths.
        - ``coll.meta_runtime`` is already parsed ``meta/runtime.yml``.

        Args:
            coll: Parsed collection object.
            scope: Ownership scope for the created node.

        Returns:
            Collection node id.
        """
        coll_name = getattr(coll, "name", "") or ""
        coll_path = getattr(coll, "path", "") or coll_name
        identity = NodeIdentity(path=coll_path, node_type=NodeType.COLLECTION)
        nid = identity.path

        if nid in self._visited:
            return nid
        self._visited.add(nid)

        metadata = _safe_dict(getattr(coll, "metadata", {}))
        meta_runtime = _safe_dict(getattr(coll, "meta_runtime", {}))
        collection_files = _normalize_collection_files(getattr(coll, "files", {}))

        ci = metadata.get("collection_info", {})
        if isinstance(ci, dict) and ci:
            ns = ci.get("namespace", "") or ""
            name = ci.get("name", "") or coll_name
        else:
            ns = metadata.get("namespace", "") or ""
            name = metadata.get("name", "") or coll_name

        node = ContentNode(
            identity=identity,
            file_path=coll_path,
            name=coll_name or None,
            collection_namespace=str(ns),
            collection_name=str(name),
            collection_metadata=metadata,
            collection_meta_runtime=meta_runtime,
            collection_files=collection_files,
            scope=scope,
        )
        self._graph.add_node(node)

        from .models import Module

        collection_root = self._collection_root(coll)
        for mod_or_key in getattr(coll, "modules", []) or []:
            mod: Module | None = None
            if isinstance(mod_or_key, Module):
                mod = mod_or_key
            elif isinstance(mod_or_key, str):
                resolved = self._resolve_key(mod_or_key, Module)
                mod = cast("Module", resolved) if resolved else None
            if mod is not None:
                mod_nid = self._build_module(mod, scope, search_root=collection_root)
                self._graph.add_edge(nid, mod_nid, EdgeType.CONTAINS)

        for rel_path in collection_files:
            plugin_type = _plugin_node_type(rel_path)
            if plugin_type is None:
                continue
            plugin_path = _resolve_collection_file(collection_root, rel_path)
            if plugin_path is None:
                logger.warning(f"skipping collection file outside the collection root: {rel_path}")
                continue
            plugin_nid = self._build_plugin_file(rel_path, plugin_path, scope, plugin_type)
            self._graph.add_edge(nid, plugin_nid, EdgeType.CONTAINS)

        return nid

    def _collection_root(self, coll: Collection) -> str:
        """Resolve the filesystem root of a parsed collection.

        Prefers the absolute source directory recorded by the loader. Falls
        back to ``Collection.path``, which is relative to the scan root (or
        empty when the collection itself is the scan target).

        Args:
            coll: Parsed collection object.

        Returns:
            Absolute (or best-known) collection root directory.
        """
        abs_path = getattr(coll, "abs_path", "") or ""
        if abs_path:
            return abs_path
        coll_path = getattr(coll, "path", "") or ""
        if not coll_path:
            return self._scan_root
        if os.path.isabs(coll_path):
            return coll_path
        if self._scan_root:
            return os.path.join(self._scan_root, coll_path)
        return coll_path

    def _build_plugin_file(
        self,
        rel_path: str,
        plugin_path: str,
        scope: NodeScope,
        node_type: NodeType,
    ) -> str:
        """Build a Python plugin node (filter, lookup, action, module_utils).

        Args:
            rel_path: Path of the plugin file relative to the collection root.
            plugin_path: Resolved filesystem path of the plugin file, which
                the caller has verified is inside the collection root.
            scope: Ownership scope for the created node.
            node_type: Plugin node type derived from the plugin directory.

        Returns:
            Plugin node id.
        """
        abs_path = plugin_path
        display_path = rel_path
        if self._scan_root:
            try:
                display_path = os.path.relpath(abs_path, self._scan_root)
            except ValueError:
                display_path = rel_path

        identity = NodeIdentity(path=display_path, node_type=node_type)
        nid = identity.path
        if nid in self._visited:
            return nid
        self._visited.add(nid)

        line_count, funcs_missing_return = _analyze_python_file(abs_path)
        node = ContentNode(
            identity=identity,
            file_path=display_path,
            name=os.path.basename(rel_path) or None,
            module_line_count=line_count,
            module_functions_without_return_type=funcs_missing_return,
            scope=scope,
        )
        self._graph.add_node(node)
        return nid

    def _build_module(self, mod: Module, scope: NodeScope, search_root: str = "") -> str:
        """Build a MODULE graph node from a parsed Module object.

        Reads the plugin ``.py`` file (if accessible) to populate
        ``module_line_count`` and ``module_functions_without_return_type``
        for L089/L090 rules.

        Args:
            mod: Parsed module object.
            scope: Ownership scope for the created node.
            search_root: Directory that relative ``defined_in`` paths are
                resolved against (usually the collection root).

        Returns:
            Module node id.
        """
        mod_name = getattr(mod, "fqcn", "") or getattr(mod, "name", "") or ""
        defined_in = getattr(mod, "defined_in", "") or ""
        identity = NodeIdentity(path=defined_in or mod_name, node_type=NodeType.MODULE)
        nid = identity.path

        if nid in self._visited:
            return nid
        self._visited.add(nid)

        resolved_path = defined_in
        if defined_in and not os.path.isabs(defined_in) and not os.path.isfile(defined_in):
            # A collection loaded on its own keeps paths relative to the
            # collection root, while the same collection vendored in a project
            # keeps project-relative paths. Try both roots.
            for base in (search_root, self._scan_root):
                if not base:
                    continue
                candidate = os.path.join(base, defined_in)
                if os.path.isfile(candidate):
                    resolved_path = candidate
                    break

        line_count, funcs_missing_return = _analyze_python_file(resolved_path)

        node = ContentNode(
            identity=identity,
            file_path=defined_in,
            name=mod_name or None,
            module_line_count=line_count,
            module_functions_without_return_type=funcs_missing_return,
            scope=scope,
        )
        self._graph.add_node(node)
        return nid

    # -- Playbook -----------------------------------------------------------

    def _build_playbook(self, pb: Playbook, scope: NodeScope) -> str:
        """Build graph nodes for a playbook and its plays.

        Args:
            pb: Parsed playbook object.
            scope: Ownership scope for created nodes.

        Returns:
            Playbook node id (its path identity).
        """
        from .models import Play

        file_path = getattr(pb, "defined_in", "") or ""
        identity = NodeIdentity(path=file_path, node_type=NodeType.PLAYBOOK)
        nid = identity.path

        if nid in self._visited:
            return nid
        self._visited.add(nid)

        node = ContentNode(
            identity=identity,
            file_path=file_path,
            name=getattr(pb, "name", "") or os.path.basename(file_path),
            variables=_safe_dict(getattr(pb, "variables", {})),
            options=_safe_dict(getattr(pb, "options", {})),
            scope=scope,
        )
        self._graph.add_node(node)

        for i, play_or_key in enumerate(pb.plays):
            play: Play | None = None
            if isinstance(play_or_key, Play):
                play = play_or_key
            elif isinstance(play_or_key, str):
                resolved = self._resolve_key(play_or_key, Play)
                play = cast("Play", resolved) if resolved else None
            if play is None:
                continue

            if play.import_playbook:
                imported_nid = self._handle_import_playbook(play, nid, file_path, i, scope)
                if imported_nid:
                    continue

            play_nid = self._build_play(play, nid, file_path, i, scope, file_content=pb.yaml_lines)
            self._graph.add_edge(nid, play_nid, EdgeType.CONTAINS, position=i)

        return nid

    def _handle_import_playbook(
        self, play: Play, parent_nid: str, parent_file: str, position: int, scope: NodeScope
    ) -> str | None:
        """Handle import_playbook directive — creates an import edge.

        Args:
            play: Play declaring ``import_playbook``.
            parent_nid: Containing playbook node id.
            parent_file: Filesystem path of the parent playbook.
            position: Index among parent's children for edge ordering.
            scope: Ownership scope for a stub imported playbook node if created.

        Returns:
            Target playbook node id, or ``None`` if no import path.
        """
        import_path = play.import_playbook
        if not import_path:
            return None
        parent_dir = os.path.dirname(parent_file)
        resolved_path = os.path.normpath(os.path.join(parent_dir, import_path))
        target_nid = resolved_path
        if target_nid not in self._graph.g:
            target_identity = NodeIdentity(path=resolved_path, node_type=NodeType.PLAYBOOK)
            target_node = ContentNode(
                identity=target_identity,
                file_path=resolved_path,
                name=os.path.basename(resolved_path),
                scope=scope,
            )
            self._graph.add_node(target_node)
        self._graph.add_edge(parent_nid, target_nid, EdgeType.IMPORT, position=position)
        return target_nid

    # -- Play ---------------------------------------------------------------

    def _build_play(
        self,
        play: Play,
        playbook_nid: str,
        file_path: str,
        play_index: int,
        scope: NodeScope,
        *,
        file_content: str = "",
    ) -> str:
        """Build graph nodes for a play and its children.

        Args:
            play: Parsed play object.
            playbook_nid: Parent playbook node id.
            file_path: Playbook file path on disk.
            play_index: Zero-based index in ``pb.plays``.
            scope: Ownership scope for created nodes.
            file_content: Full playbook file text for extracting the
                play header YAML.

        Returns:
            Play node id (YAML-path identity under the playbook).
        """
        play_path = f"{file_path}/plays[{play_index}]"
        identity = NodeIdentity(path=play_path, node_type=NodeType.PLAY)
        nid = identity.path

        line_start, line_end = _extract_lines(play)
        if line_start == 0 and file_content:
            # ``play_index`` is the position among retained plays; the loader
            # may skip malformed plays, so use the play's original YAML index
            # for source-line lookup when it is known.
            source_index = (
                play.index if isinstance(getattr(play, "index", None), int) and play.index >= 0 else play_index
            )
            line_start, line_end = _find_play_lines(file_content, source_index)

        play_options = dict(_safe_dict(getattr(play, "options", {})))
        schema_errors = _play_schema_errors(play, file_content, line_start, line_end)
        module_defaults = getattr(play, "module_defaults", {})
        if module_defaults:
            play_options["module_defaults"] = module_defaults

        when_raw = play_options.get("when")
        when_expr: str | list[str] | None
        if isinstance(when_raw, str):
            when_expr = when_raw
        elif isinstance(when_raw, list):
            when_expr = [str(x) for x in when_raw]
        else:
            when_expr = None

        environment_raw = play_options.get("environment")
        environment: YAMLDict | None = environment_raw if isinstance(environment_raw, dict) else None

        no_log_raw = play_options.get("no_log")
        no_log = no_log_raw if isinstance(no_log_raw, bool) else None

        ignore_errors_raw = play_options.get("ignore_errors")
        ignore_errors = ignore_errors_raw if isinstance(ignore_errors_raw, bool) else None

        node = ContentNode(
            identity=identity,
            file_path=file_path,
            line_start=line_start,
            line_end=line_end,
            name=getattr(play, "name", None),
            variables=_safe_dict(getattr(play, "variables", {})),
            options=play_options,
            schema_errors=schema_errors,
            become=_extract_become(play),
            when_expr=when_expr,
            tags=as_str_list(play_options.get("tags")),
            environment=environment,
            no_log=no_log,
            ignore_errors=ignore_errors,
            scope=scope,
        )
        self._graph.add_node(node)

        self._build_play_children(play, nid, file_path, play_index, scope)

        if file_content and line_start > 0:
            node.yaml_lines = _extract_play_header(file_content, line_start, line_end, self._graph, nid)
            node.indent_depth = detect_indent(node.yaml_lines)
        node.unresolved_role_refs = self._collect_unresolved_role_refs(play, file_content, line_start, line_end)

        return nid

    def _build_play_children(
        self,
        play: Play,
        nid: str,
        file_path: str,
        play_index: int,
        scope: NodeScope,
    ) -> None:
        """Wire vars_files, task sections, static roles, and handlers under a play.

        Args:
            play: Play model to decompose.
            nid: Node ID of the play.
            file_path: Normalized path of the defining file.
            play_index: Position of the play within its playbook.
            scope: Namespace for node IDs created while wiring.
        """
        from .models import RoleInPlay, Task

        position = 0

        # vars_files
        for vf in getattr(play, "vars_files", []) or []:
            if isinstance(vf, str):
                vf_path = os.path.normpath(os.path.join(os.path.dirname(file_path), vf))
                vf_nid = self._ensure_vars_file(vf_path, scope)
                self._graph.add_edge(nid, vf_nid, EdgeType.VARS_INCLUDE, position=position)
                position += 1

        def build_task_list(task_list_attr: str) -> None:
            """Build one play task section at the current execution position.

            Args:
                task_list_attr: Play attribute containing the ordered tasks.
            """
            nonlocal position
            task_list = getattr(play, task_list_attr, []) or []
            for task_or_key in task_list:
                task_obj: Task | None = None
                if isinstance(task_or_key, Task):
                    task_obj = task_or_key
                elif isinstance(task_or_key, str):
                    resolved = self._resolve_key(task_or_key, Task)
                    task_obj = cast("Task", resolved) if resolved else None
                if task_obj is not None:
                    task_nid = self._build_task(task_obj, nid, file_path, play_index, position, scope)
                    key = self._graph.add_edge(nid, task_nid, EdgeType.CONTAINS, position=position)
                    self._graph.g[nid][task_nid][key]["play_section"] = task_list_attr
                    position += 1

        # Ansible executes pre_tasks before static roles, then regular tasks
        # and post_tasks. Keep edge positions in that semantic order so role
        # provenance can see values registered by pre_tasks.
        build_task_list("pre_tasks")

        # Static roles
        for rip_or_key in getattr(play, "roles", []) or []:
            if isinstance(rip_or_key, RoleInPlay):
                role_nid = self._resolve_role_nid(rip_or_key, from_file=file_path)
                if role_nid:
                    self._add_role_invocation_edge(
                        nid, role_nid, EdgeType.DEPENDENCY, _safe_dict(rip_or_key.options), position=position
                    )
                    position += 1

        build_task_list("tasks")
        build_task_list("post_tasks")

        # handlers
        handler_list = getattr(play, "handlers", []) or []
        for h_idx, handler_or_key in enumerate(handler_list):
            handler_obj: Task | None = None
            if isinstance(handler_or_key, Task):
                handler_obj = handler_or_key
            elif isinstance(handler_or_key, str):
                resolved = self._resolve_key(handler_or_key, Task)
                handler_obj = cast("Task", resolved) if resolved else None
            if handler_obj is not None:
                h_nid = self._build_handler(handler_obj, nid, file_path, play_index, h_idx, scope)
                key = self._graph.add_edge(nid, h_nid, EdgeType.CONTAINS, position=position)
                self._graph.g[nid][h_nid][key]["play_section"] = "handlers"
                position += 1

    # -- Task ---------------------------------------------------------------

    def _build_task(
        self,
        task: Task,
        parent_nid: str,
        file_path: str,
        play_index: int,
        position: int,
        scope: NodeScope,
        *,
        path_prefix: str = "",
    ) -> str:
        """Build a task node and wire executable edges.

        Args:
            task: Parsed task object.
            parent_nid: Immediate parent node id (play, block, or taskfile).
            file_path: Source file path for location metadata.
            play_index: Play index when under a play (used for line context).
            position: Sibling index for default path when ``path_prefix`` is empty.
            scope: Ownership scope for the new node.
            path_prefix: Override identity path (for nested block children).

        Returns:
            New task or block node id.
        """
        if not path_prefix:
            path_prefix = f"{parent_nid}/tasks[{position}]"

        is_block = bool(getattr(task, "module", "") == "" and _has_block_children(task))
        node_type = NodeType.BLOCK if is_block else NodeType.TASK
        identity = NodeIdentity(path=path_prefix, node_type=node_type)
        nid = identity.path

        line_start, line_end = _extract_lines(task)
        raw_options = _safe_dict(getattr(task, "options", {}))
        module_options = _safe_dict(getattr(task, "module_options", {}))

        # Strip block/rescue/always from node options — children are
        # already wired as graph edges via _wire_block_children().
        # Keeping Task objects here would cause JSON serialization
        # failures downstream.
        options = {k: v for k, v in raw_options.items() if k not in ("block", "rescue", "always")}

        when_raw = raw_options.get("when")
        when_expr: str | list[str] | None
        if isinstance(when_raw, str):
            when_expr = when_raw
        elif isinstance(when_raw, list):
            when_expr = [str(x) for x in when_raw]
        else:
            when_expr = None

        loop_control_raw = raw_options.get("loop_control")
        loop_control: YAMLDict | None = loop_control_raw if isinstance(loop_control_raw, dict) else None

        register_raw = raw_options.get("register")
        register = register_raw if isinstance(register_raw, str) else None

        environment_raw = raw_options.get("environment")
        environment: YAMLDict | None = environment_raw if isinstance(environment_raw, dict) else None

        no_log_raw = raw_options.get("no_log")
        no_log = no_log_raw if isinstance(no_log_raw, bool) else None

        ignore_errors_raw = raw_options.get("ignore_errors")
        ignore_errors = ignore_errors_raw if isinstance(ignore_errors_raw, bool) else None

        delegate_raw = raw_options.get("delegate_to")
        delegate_to = delegate_raw if isinstance(delegate_raw, str) else None

        exec_type = getattr(task, "executable_type", None)

        node = ContentNode(
            identity=identity,
            file_path=file_path,
            line_start=line_start,
            line_end=line_end,
            name=getattr(task, "name", None),
            module=getattr(task, "module", "") or "",
            module_options=module_options,
            options=options,
            variables=_safe_dict(getattr(task, "variables", {})),
            collections_in_play=[str(name) for name in (getattr(task, "collections_in_play", []) or [])],
            become=_extract_become(task),
            when_expr=when_expr,
            tags=as_str_list(options.get("tags")),
            loop=options.get("loop")
            or next(
                (options[k] for k in options if k.startswith("with_")),
                None,
            ),
            loop_control=loop_control,
            register=register,
            set_facts=_safe_dict(getattr(task, "set_facts", {})),
            notify=as_str_list(options.get("notify")),
            environment=environment,
            no_log=no_log,
            ignore_errors=ignore_errors,
            changed_when=options.get("changed_when"),
            failed_when=options.get("failed_when"),
            yaml_lines=getattr(task, "yaml_lines", "") or "",
            indent_depth=detect_indent(getattr(task, "yaml_lines", "") or ""),
            delegate_to=delegate_to,
            scope=scope,
        )
        self._graph.add_node(node)

        # Block children (rescue, always, block tasks)
        if is_block:
            self._wire_block_children(task, nid, file_path, play_index, scope)

        self._wire_task_executable(task, nid, node, file_path, exec_type, scope)
        return nid

    def _wire_task_executable(
        self,
        task: Task,
        nid: str,
        node: ContentNode,
        file_path: str,
        exec_type: object,
        scope: NodeScope,
    ) -> None:
        """Wire import/include/role edges for a task's executable target.

        Args:
            task: Task model whose executable is being wired.
            nid: Node ID of the task.
            node: Task's node in the graph.
            file_path: Normalized path of the defining file.
            exec_type: ExecutableType of the target (module-specific value).
            scope: Namespace for node IDs created while wiring.
        """
        from .models import ExecutableType

        executable = getattr(task, "executable", "") or ""
        if not executable or not exec_type:
            return
        is_dynamic = _has_template(executable)
        if exec_type == ExecutableType.TASKFILE_TYPE:
            is_import = getattr(task, "module", "") in ("ansible.builtin.import_tasks", "import_tasks")
            edge_type = EdgeType.IMPORT if is_import else EdgeType.INCLUDE
            resolved = self._resolve_taskfile_path(executable, file_path)
            if resolved:
                if resolved not in self._graph.g:
                    self._ensure_taskfile_node(resolved, scope)
                self._graph.add_edge(
                    nid,
                    resolved,
                    edge_type,
                    dynamic=is_dynamic,
                    conditional=node.when_expr is not None,
                    when_expr=str(node.when_expr) if node.when_expr else None,
                )
            else:
                self.resolve_failures["taskfile"][executable] = self.resolve_failures["taskfile"].get(executable, 0) + 1
        elif exec_type == ExecutableType.ROLE_TYPE:
            is_import = getattr(task, "module", "") in ("ansible.builtin.import_role", "import_role")
            edge_type = EdgeType.IMPORT if is_import else EdgeType.INCLUDE
            # Defer resolution until all role nodes exist (see build()).
            self._pending_role_task_refs.append(
                (
                    nid,
                    executable,
                    edge_type,
                    _safe_dict(node.effective_module_options),
                    is_dynamic,
                    node.when_expr is not None,
                    file_path,
                )
            )

    def _build_handler(
        self,
        task: Task,
        parent_nid: str,
        file_path: str,
        play_index: int,
        handler_index: int,
        scope: NodeScope,
    ) -> str:
        """Build a handler node.

        Args:
            task: Parsed handler task object.
            parent_nid: Containing play or role node id.
            file_path: Source file path.
            play_index: Play index when the parent is a play.
            handler_index: Index in the play's ``handlers`` list.
            scope: Ownership scope for the handler node.

        Returns:
            Handler node id.
        """
        path_prefix = f"{parent_nid}/handlers[{handler_index}]"
        identity = NodeIdentity(path=path_prefix, node_type=NodeType.HANDLER)
        nid = identity.path

        line_start, line_end = _extract_lines(task)
        options = _safe_dict(getattr(task, "options", {}))
        no_log_raw = options.get("no_log")
        no_log = no_log_raw if isinstance(no_log_raw, bool) else None

        node = ContentNode(
            identity=identity,
            file_path=file_path,
            line_start=line_start,
            line_end=line_end,
            name=getattr(task, "name", None),
            module=getattr(task, "module", "") or "",
            module_options=_safe_dict(getattr(task, "module_options", {})),
            options=options,
            collections_in_play=[str(name) for name in (getattr(task, "collections_in_play", []) or [])],
            notify=as_str_list(options.get("notify")),
            listen=as_str_list(options.get("listen")),
            no_log=no_log,
            yaml_lines=getattr(task, "yaml_lines", "") or "",
            indent_depth=detect_indent(getattr(task, "yaml_lines", "") or ""),
            scope=scope,
        )
        self._graph.add_node(node)
        return nid

    # -- Block children (rescue / always) -----------------------------------

    def _wire_block_children(
        self,
        task: Task,
        block_nid: str,
        file_path: str,
        play_index: int,
        scope: NodeScope,
    ) -> None:
        """Wire block → rescue and block → always edges.

        Args:
            task: Block task whose ``options`` hold nested task lists.
            block_nid: Node id of the block.
            file_path: Source file path for nested task construction.
            play_index: Play index for nested task construction.
            scope: Ownership scope for child tasks.
        """
        from .models import Task as TaskModel

        options = _safe_dict(getattr(task, "options", {}))

        for section, edge_type in [("rescue", EdgeType.RESCUE), ("always", EdgeType.ALWAYS)]:
            section_tasks = options.get(section)
            if not isinstance(section_tasks, list):
                continue
            for i, child_or_key in enumerate(section_tasks):
                child_task: TaskModel | None = None
                if isinstance(child_or_key, TaskModel):
                    child_task = child_or_key
                elif isinstance(child_or_key, str):
                    resolved = self._resolve_key(child_or_key, TaskModel)
                    child_task = cast(TaskModel, resolved) if resolved else None
                if child_task is not None:
                    child_path = f"{block_nid}/{section}[{i}]"
                    child_nid = self._build_task(
                        child_task, block_nid, file_path, play_index, i, scope, path_prefix=child_path
                    )
                    self._graph.add_edge(block_nid, child_nid, EdgeType.CONTAINS, position=i)
                    self._graph.add_edge(block_nid, child_nid, edge_type, position=i)

        block_tasks = options.get("block")
        if isinstance(block_tasks, list):
            from .models import Task as TaskModel

            for i, child_or_key in enumerate(block_tasks):
                child_task_b: TaskModel | None = None
                if isinstance(child_or_key, TaskModel):
                    child_task_b = child_or_key
                elif isinstance(child_or_key, str):
                    resolved = self._resolve_key(child_or_key, TaskModel)
                    child_task_b = cast(TaskModel, resolved) if resolved else None
                if child_task_b is not None:
                    child_path = f"{block_nid}/block[{i}]"
                    child_nid = self._build_task(
                        child_task_b, block_nid, file_path, play_index, i, scope, path_prefix=child_path
                    )
                    self._graph.add_edge(block_nid, child_nid, EdgeType.CONTAINS, position=i)

    # -- Role ---------------------------------------------------------------

    def _build_role(self, role: Role, scope: NodeScope) -> str:
        """Build graph nodes for a role.

        Args:
            role: Parsed role object.
            scope: Ownership scope for role and child nodes.

        Returns:
            Role node id (role path / ``defined_in`` identity).
        """
        from .models import Task, TaskFile

        role_fqcn = getattr(role, "fqcn", "") or getattr(role, "name", "") or ""
        defined_in = getattr(role, "defined_in", "") or ""
        role_path = defined_in or f"roles/{role_fqcn}"
        identity = NodeIdentity(path=role_path, node_type=NodeType.ROLE)
        nid = identity.path

        if nid in self._visited:
            return nid
        self._visited.add(nid)

        raw_metadata = getattr(role, "metadata", None)
        role_metadata = _safe_dict(raw_metadata) if isinstance(raw_metadata, dict) else {}

        node = ContentNode(
            identity=identity,
            file_path=defined_in,
            name=role_fqcn,
            role_fqcn=role_fqcn,
            default_variables=_safe_dict(getattr(role, "default_variables", {})),
            role_variables=_safe_dict(getattr(role, "variables", {})),
            role_metadata=role_metadata,
            scope=scope,
        )
        self._graph.add_node(node)

        # Taskfiles in this role
        position = 0
        for tf_or_key in getattr(role, "taskfiles", []) or []:
            tf_obj: TaskFile | None = None
            if isinstance(tf_or_key, TaskFile):
                tf_obj = tf_or_key
            elif isinstance(tf_or_key, str):
                resolved = self._resolve_key(tf_or_key, TaskFile)
                tf_obj = cast("TaskFile", resolved) if resolved else None
            if tf_obj is not None:
                tf_nid = self._build_taskfile(tf_obj, parent_nid=nid, scope=scope)
                if tf_nid:
                    self._add_role_taskfile_edge(nid, tf_nid, "tasks", role_path, position)
                    position += 1

        # Handlers
        for h_idx, handler_or_key in enumerate(getattr(role, "handlers", []) or []):
            handler: TaskFile | Task | None = None
            if isinstance(handler_or_key, TaskFile | Task):
                handler = handler_or_key
            elif isinstance(handler_or_key, str):
                resolved = self._resolve_key(handler_or_key)
                handler = resolved if isinstance(resolved, TaskFile | Task) else None
            if isinstance(handler, TaskFile):
                h_nid = self._build_taskfile(handler, parent_nid=nid, scope=scope, is_handler_file=True)
                if h_nid:
                    self._add_role_taskfile_edge(nid, h_nid, "handlers", role_path, position)
                    position += 1
            elif isinstance(handler, Task):
                h_nid = self._build_handler(handler, nid, defined_in, 0, h_idx, scope)
                self._graph.add_edge(nid, h_nid, EdgeType.CONTAINS, position=position)
                position += 1

        # Role defaults and vars as vars_file nodes
        if node.default_variables:
            defaults_path = os.path.join(role_path, "defaults/main.yml")
            vf_nid = self._ensure_vars_file(defaults_path, scope, node.default_variables)
            self._graph.add_edge(nid, vf_nid, EdgeType.VARS_INCLUDE, position=position)
            position += 1

        if node.role_variables:
            vars_path = os.path.join(role_path, "vars/main.yml")
            vf_nid = self._ensure_vars_file(vars_path, scope, node.role_variables)
            self._graph.add_edge(nid, vf_nid, EdgeType.VARS_INCLUDE, position=position)
            position += 1

        # Role dependencies
        dependencies = getattr(role, "dependency", {})
        role_dependencies = dependencies.get("roles", []) if isinstance(dependencies, dict) else dependencies
        if isinstance(role_dependencies, list):
            for index, dependency in enumerate(role_dependencies):
                options = {"role": dependency} if isinstance(dependency, str) else dependency
                if isinstance(options, dict):
                    # Role dependencies run before the body. Reserve negative
                    # positions for them without shifting task/handler inventory
                    # positions or the static role positions on a play.
                    self._pending_role_dependencies.append((nid, _safe_dict(options), index - len(role_dependencies)))

        return nid

    def _add_role_invocation_edge(
        self,
        source: str,
        target: str,
        edge_type: EdgeType,
        options: YAMLDict,
        *,
        position: int = 0,
        dynamic: bool = False,
        conditional: bool = False,
    ) -> None:
        """Retain role defaults and entry selectors on each individual call edge.

        Args:
            source: Calling play, task, or role.
            target: Shared role definition node.
            edge_type: Role dependency, import, or include relationship.
            options: Raw role invocation options.
            position: Call position among siblings.
            dynamic: Whether role resolution depends on templates.
            conditional: Whether the invocation has a condition.
        """
        key = self._graph.add_edge(
            source, target, edge_type, position=position, dynamic=dynamic, conditional=conditional
        )
        names = (
            ("module_defaults",)
            if edge_type == EdgeType.DEPENDENCY
            else ("module_defaults", "tasks_from", "handlers_from")
        )
        self._graph.g[source][target][key]["role_invocation"] = {
            name: options[name] for name in names if name in options
        }
        if edge_type == EdgeType.DEPENDENCY:
            # Static role entries are deduplicated at execution: two identical
            # invocations of one role run once unless the role allows
            # duplicates. Keep the full options so execution-order analysis
            # can tell identical entries apart from parameterized repeats.
            self._graph.g[source][target][key]["role_invocation_options"] = dict(options)

    def _add_role_taskfile_edge(self, role: str, taskfile: str, section: str, role_path: str, position: int) -> None:
        """Distinguish role file inventory from the entry point selected by a call.

        Args:
            role: Role definition node ID.
            taskfile: Inventoried task or handler file node ID.
            section: Role tasks or handlers directory.
            role_path: Role source directory.
            position: File position in the inventory.
        """
        key = self._graph.add_edge(role, taskfile, EdgeType.CONTAINS, position=position)
        self._graph.g[role][taskfile][key].update(
            role_section=section, role_file=os.path.relpath(taskfile, os.path.join(role_path, section))
        )

    # -- TaskFile -----------------------------------------------------------

    def _build_taskfile(
        self,
        tf: TaskFile,
        *,
        parent_nid: str = "",
        scope: NodeScope = NodeScope.OWNED,
        is_handler_file: bool = False,
    ) -> str:
        """Build graph nodes for a taskfile and its tasks.

        Args:
            tf: Parsed task file object.
            parent_nid: Optional parent role/play node for containment edges from caller.
            scope: Ownership scope for the taskfile and tasks.
            is_handler_file: If True, children are built as handlers not play tasks.

        Returns:
            Taskfile node id (``defined_in`` path).
        """
        from .models import Task

        defined_in = getattr(tf, "defined_in", "") or ""
        identity = NodeIdentity(path=defined_in, node_type=NodeType.TASKFILE)
        nid = identity.path

        if nid in self._visited:
            return nid
        self._visited.add(nid)

        node = ContentNode(
            identity=identity,
            file_path=defined_in,
            name=os.path.basename(defined_in) if defined_in else "",
            variables=_safe_dict(getattr(tf, "variables", {})),
            scope=scope,
        )
        self._graph.add_node(node)

        for i, task_or_key in enumerate(getattr(tf, "tasks", []) or []):
            task_obj: Task | None = None
            if isinstance(task_or_key, Task):
                task_obj = task_or_key
            elif isinstance(task_or_key, str):
                resolved = self._resolve_key(task_or_key, Task)
                task_obj = cast("Task", resolved) if resolved else None
            if task_obj is not None:
                if is_handler_file:
                    child_nid = self._build_handler(task_obj, nid, defined_in, 0, i, scope)
                else:
                    child_path = f"{nid}/tasks[{i}]"
                    child_nid = self._build_task(task_obj, nid, defined_in, 0, i, scope, path_prefix=child_path)
                self._graph.add_edge(nid, child_nid, EdgeType.CONTAINS, position=i)

        return nid

    # -- Helpers ------------------------------------------------------------

    def _ensure_vars_file(self, path: str, scope: NodeScope, variables: YAMLDict | None = None) -> str:
        """Get or create a vars_file node.

        Args:
            path: Normalized path used as node identity.
            scope: Ownership scope for a newly created node.
            variables: Optional variable snapshot stored on the node.

        Returns:
            Vars-file node id (same as ``path``).
        """
        nid = path
        if nid not in self._graph.g:
            identity = NodeIdentity(path=path, node_type=NodeType.VARS_FILE)
            node = ContentNode(
                identity=identity,
                file_path=path,
                name=os.path.basename(path),
                variables=variables or {},
                scope=scope,
            )
            self._graph.add_node(node)
        return nid

    def _ensure_taskfile_node(self, path: str, scope: NodeScope) -> str:
        """Create a minimal taskfile node if not already present.

        Args:
            path: Taskfile path used as node identity.
            scope: Ownership scope for a newly created stub node.

        Returns:
            Taskfile node id (same as ``path``).
        """
        nid = path
        if nid not in self._graph.g:
            identity = NodeIdentity(path=path, node_type=NodeType.TASKFILE)
            node = ContentNode(
                identity=identity,
                file_path=path,
                name=os.path.basename(path),
                scope=scope,
            )
            self._graph.add_node(node)
        return nid

    def _resolve_taskfile_path(self, reference: str, from_file: str) -> str:
        """Resolve a relative taskfile reference to a normalized path.

        Args:
            reference: Path as written in the task (may be relative).
            from_file: YAML file containing the reference.

        Returns:
            ``os.path.normpath`` of ``reference`` resolved from ``from_file``'s directory.
        """
        parent_dir = os.path.dirname(from_file)
        resolved = os.path.normpath(os.path.join(parent_dir, reference))
        return resolved

    def _resolve_role_nid(self, rip: RoleInPlay, from_file: str = "") -> str | None:
        """Resolve a RoleInPlay to a role node ID.

        Args:
            rip: Role-in-play declaration from a play's ``roles`` list.
            from_file: Path of the playbook declaring the role. Used to prefer
                the role directory adjacent to that playbook.

        Returns:
            Matching role node id if already present in the graph, else ``None``.
        """
        name = getattr(rip, "name", "") or ""
        if not from_file:
            from_file = getattr(rip, "defined_in", "") or ""
        playbook_dir = os.path.dirname(os.path.normpath(from_file)) if from_file else ""
        return self._resolve_role_nid_by_name(name, from_file=from_file, playbook_dir=playbook_dir)

    def _collect_unresolved_role_refs(
        self,
        play: Play,
        file_content: str,
        play_line_start: int,
        play_line_end: int,
    ) -> list[YAMLDict]:
        """Record role references in ``play.roles`` that resolve to no role node.

        Args:
            play: Parsed play whose ``roles`` list is inspected.
            file_content: Full playbook file text (used for source lookup).
            play_line_start: 1-based first line of the play (0 when unknown).
            play_line_end: 1-based last line of the play (0 when unknown).

        Returns:
            One mapping per unresolved reference with ``name``, ``line``,
            ``role_index``, and the entry ``yaml`` when it can be located.
        """
        from .models import RoleInPlay

        entry_spans, roles_line = _role_entry_spans(file_content, play_line_start, play_line_end)
        file_lines = file_content.splitlines() if file_content else []
        refs: list[YAMLDict] = []
        for rip_or_key in getattr(play, "roles", []) or []:
            if not isinstance(rip_or_key, RoleInPlay):
                continue
            if self._resolve_role_nid(rip_or_key) is not None:
                continue
            name = getattr(rip_or_key, "name", "") or ""
            role_index = getattr(rip_or_key, "role_index", -1)
            span = entry_spans.get(role_index)
            if span is not None:
                line, end_line = span
            else:
                line = roles_line or play_line_start
                end_line = line
            ref: YAMLDict = {"name": name, "line": line, "role_index": role_index}
            if 0 < line <= len(file_lines):
                ref["yaml"] = "\n".join(file_lines[line - 1 : end_line])
            refs.append(ref)
        return refs

    def _reconcile_unresolved_role_refs(self) -> None:
        """Drop play-level role references resolved by external definitions.

        Playbooks are built before referenced role nodes in ``build()``, so
        collection can see a role as missing that is supplied later through
        ``ext_definitions``.  Re-check each recorded reference against the
        completed role graph and keep only the genuinely missing ones.
        """
        for node in self._graph.nodes(NodeType.PLAY):
            if not node.unresolved_role_refs:
                continue
            remaining: list[YAMLDict] = []
            for ref in node.unresolved_role_refs:
                name = ref.get("name", "")
                if isinstance(name, str) and self._resolve_role_nid_by_name(name) is not None:
                    continue
                remaining.append(ref)
            node.unresolved_role_refs = remaining

    def _playbook_dir_for_owner(self, owner_id: str) -> str | None:
        """Return the playbook directory for a playbook owner node.

        Args:
            owner_id: Owner root node id from context collection.

        Returns:
            Playbook directory, or ``None`` for non-playbook owners.
        """
        node = self._graph.get_node(owner_id)
        if node is None or node.node_type != NodeType.PLAYBOOK or not node.file_path:
            return None
        return os.path.dirname(os.path.normpath(node.file_path))

    def _collect_context_owners(self) -> dict[str, set[str]]:
        """Map graph nodes to the playbook or standalone roots that reach them.

        Traversal follows graph edges and the deferred role references and
        role dependencies that are not wired yet. Unlike the old taskfile-only
        walk, playbook ownership continues through role nodes so role-internal
        references can be bound in the calling playbook's context. Roles with
        no playbook caller remain standalone roots; unowned taskfiles remain
        standalone roots too.

        Returns:
            Node id -> set of root node ids that reach it.
        """
        pending_refs_by_source: dict[str, list[tuple[str, str, EdgeType, YAMLDict, bool, bool, str]]] = {}
        for entry in self._pending_role_task_refs:
            pending_refs_by_source.setdefault(entry[0], []).append(entry)
        pending_deps_by_role: dict[str, list[YAMLDict]] = {}
        for parent_id, options, _position in self._pending_role_dependencies:
            pending_deps_by_role.setdefault(parent_id, []).append(options)

        owners: dict[str, set[str]] = {}

        def walk(root_id: str, start_ids: list[str]) -> None:
            stack = [(nid, root_id) for nid in start_ids]
            while stack:
                nid, owner = stack.pop()
                seen = owners.setdefault(nid, set())
                if owner in seen:
                    continue
                seen.add(owner)
                node = self._graph.get_node(nid)
                playbook_dir = self._playbook_dir_for_owner(owner)
                stack.extend((target, owner) for target, _attrs in self._graph.edges_from(nid))
                for entry in pending_refs_by_source.get(nid, []):
                    executable = entry[1]
                    from_file = entry[6]
                    if not isinstance(executable, str):
                        continue
                    target_id = self._resolve_role_nid_by_name(
                        executable,
                        from_file=from_file,
                        playbook_dir=playbook_dir,
                    )
                    if target_id:
                        stack.append((target_id, owner))
                if node is not None and node.node_type == NodeType.ROLE:
                    for options in pending_deps_by_role.get(nid, []):
                        name = options.get("role", options.get("name", ""))
                        if not isinstance(name, str) or not name:
                            continue
                        target_id = self._resolve_role_nid_by_name(
                            name,
                            from_file=node.file_path or "",
                            playbook_dir=playbook_dir,
                        )
                        if target_id:
                            stack.append((target_id, owner))

        playbook_roots = sorted(node.node_id for node in self._graph.nodes(NodeType.PLAYBOOK))
        for root_id in playbook_roots:
            walk(root_id, [root_id])
        for node in sorted(self._graph.nodes(NodeType.ROLE), key=lambda item: item.node_id):
            if node.node_id not in owners:
                walk(node.node_id, [node.node_id])
        for node in sorted(self._graph.nodes(NodeType.TASKFILE), key=lambda item: item.node_id):
            if node.node_id not in owners:
                walk(node.node_id, [node.node_id])
        return owners

    def _role_subtree_node_ids(self, role_id: str) -> set[str]:
        """Return the role node and its descendants without crossing roles.

        Args:
            role_id: Role node id to traverse.

        Returns:
            Role subtree node ids, including ``role_id``.
        """
        subtree = {role_id}
        stack = [role_id]
        while stack:
            nid = stack.pop()
            for target, _attrs in self._graph.edges_from(nid):
                node = self._graph.get_node(target)
                if node is None:
                    continue
                if target != role_id and node.node_type in (NodeType.PLAYBOOK, NodeType.ROLE):
                    continue
                if target not in subtree:
                    subtree.add(target)
                    stack.append(target)
        return subtree

    def _bind_role_instance(self, role_id: str, source_id: str) -> str:
        """Map a resolved role node to the instance for a reference's caller.

        Args:
            role_id: Base role node id returned by name resolution.
            source_id: Node containing the role reference.

        Returns:
            Role instance for the caller's owning context, or ``role_id``.
        """
        mapping = self._role_instances.get(role_id)
        if not mapping:
            return role_id
        owner = self._role_context_owner_by_node.get(source_id)
        if owner in mapping:
            return mapping[owner]
        playbook_dir = self._role_context_by_node.get(source_id)
        if playbook_dir is not None:
            for candidate_owner, instance_id in mapping.items():
                if self._playbook_dir_for_owner(candidate_owner) == playbook_dir:
                    return instance_id
        return role_id

    def _instantiate_shared_taskfiles(self) -> None:
        """Create per-context role and taskfile instances before wiring refs.

        A role or task file reached from more than one playbook can resolve an
        internal role reference differently in each caller's context. Role
        nodes are shared by design, so a conflicting role subtree is split
        per owning context; shared task files outside roles get the same
        treatment. Incoming edges are rewired to the matching instance and
        each instance's deferred role references are resolved with that
        caller's playbook directory.

        This runs after definitions are built and before deferred role edges
        are wired.
        """
        owners = self._collect_context_owners()

        pending_refs_by_source: dict[str, list[tuple[str, str, EdgeType, YAMLDict, bool, bool, str]]] = {}
        for entry in self._pending_role_task_refs:
            pending_refs_by_source.setdefault(entry[0], []).append(entry)
        pending_deps_by_role: dict[str, list[YAMLDict]] = {}
        for parent_id, options, _position in self._pending_role_dependencies:
            pending_deps_by_role.setdefault(parent_id, []).append(options)

        role_nodes = sorted(self._graph.nodes(NodeType.ROLE), key=lambda item: item.node_id)
        role_subtrees = {node.node_id: self._role_subtree_node_ids(node.node_id) for node in role_nodes}
        role_owners = {node.node_id: sorted(owners.get(node.node_id, set())) for node in role_nodes}

        def resolve_task_ref_target(
            entry: tuple[str, str, EdgeType, YAMLDict, bool, bool, str], owner: str
        ) -> str | None:
            executable = entry[1]
            if not isinstance(executable, str):
                return None
            return self._resolve_role_nid_by_name(
                executable,
                from_file=entry[6],
                playbook_dir=self._playbook_dir_for_owner(owner),
            )

        def resolve_role_dep_target(options: YAMLDict, role_node: ContentNode, owner: str) -> str | None:
            name = options.get("role", options.get("name", ""))
            if not isinstance(name, str) or not name:
                return None
            return self._resolve_role_nid_by_name(
                name,
                from_file=role_node.file_path or "",
                playbook_dir=self._playbook_dir_for_owner(owner),
            )

        # Find role subtrees whose internal bindings differ across callers.
        # Propagate: a role referencing a context-split role is split too.
        variant_roles: set[str] = set()
        changed = True
        while changed:
            changed = False
            for role_node in role_nodes:
                role_id = role_node.node_id
                if role_id in variant_roles:
                    continue
                owners_for_role = role_owners.get(role_id, [])
                if len(owners_for_role) <= 1:
                    continue
                conflict = False
                for nid in role_subtrees[role_id]:
                    for entry in pending_refs_by_source.get(nid, []):
                        targets = {resolve_task_ref_target(entry, owner) for owner in owners_for_role}
                        if len(targets) > 1 or any(target in variant_roles for target in targets if target):
                            conflict = True
                            break
                    if conflict:
                        break
                if not conflict:
                    for options in pending_deps_by_role.get(role_id, []):
                        targets = {resolve_role_dep_target(options, role_node, owner) for owner in owners_for_role}
                        if len(targets) > 1 or any(target in variant_roles for target in targets if target):
                            conflict = True
                            break
                if conflict:
                    variant_roles.add(role_id)
                    changed = True

        instances: dict[str, dict[str, str]] = {}
        role_instances: dict[str, dict[str, str]] = {}

        def ensure_instance(nid: str, owner: str) -> str:
            mapping = instances.setdefault(nid, {})
            if owner in mapping:
                return mapping[owner]
            node = self._graph.get_node(nid)
            if node is None:
                return nid
            if not mapping:
                mapping[owner] = nid
                return nid
            clone_path = f"{nid}#{owner}"
            clone_node = copy.deepcopy(node)
            clone_node.identity = NodeIdentity(path=clone_path, node_type=node.node_type)
            self._graph.add_node(clone_node)
            self._visited.add(clone_path)
            self._instance_node_ids.add(clone_path)
            mapping[owner] = clone_path
            return clone_path

        for role_id in sorted(variant_roles):
            subtree = sorted(role_subtrees[role_id])
            role_mapping: dict[str, str] = {}
            for owner in role_owners[role_id]:
                for nid in subtree:
                    instance_id = ensure_instance(nid, owner)
                    if nid == role_id:
                        role_mapping[owner] = instance_id
            role_instances[role_id] = role_mapping
        self._role_instances = role_instances

        # Map every pending role reference to each taskfile ancestor that
        # contains it (including parent taskfiles that include it).
        refs_by_tf: dict[str, list[tuple[str, str, str]]] = {}
        for nid, executable, _edge_type, _options, _dynamic, _conditional, from_file in self._pending_role_task_refs:
            seen: set[str] = set()
            stack = [nid]
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                cur_node = self._graph.get_node(cur)
                if cur_node is None or cur_node.node_type in (NodeType.PLAYBOOK, NodeType.ROLE):
                    continue
                if cur_node.node_type == NodeType.TASKFILE:
                    refs_by_tf.setdefault(cur, []).append((nid, executable, from_file))
                stack.extend(source for source, _attrs in self._graph.edges_to(cur))

        # A shared taskfile needs per-caller instances only if a role
        # reference inside it resolves differently across its owner roots.
        # A taskfile already split as part of a role subtree still needs
        # completion when callers outside that role also reach it; clone its
        # subtree for those missing owners without disturbing the role's
        # existing per-owner bindings.
        conflict_taskfiles: set[str] = set()
        for tf_id, refs in refs_by_tf.items():
            tf_owners = sorted(owners.get(tf_id, set()))
            if len(tf_owners) <= 1:
                continue
            existing_owners = instances.get(tf_id)
            if existing_owners is not None:
                if any(owner not in existing_owners for owner in tf_owners):
                    conflict_taskfiles.add(tf_id)
                continue
            for _ref_nid, executable, from_file in refs:
                targets = {
                    self._resolve_role_nid_by_name(
                        executable,
                        from_file=from_file,
                        playbook_dir=self._playbook_dir_for_owner(owner),
                    )
                    for owner in tf_owners
                }
                if len(targets) > 1 or any(target in variant_roles for target in targets if target):
                    conflict_taskfiles.add(tf_id)
                    break

        nodes_to_clone: set[str] = set()
        for tf_id in sorted(conflict_taskfiles):
            stack = [tf_id]
            seen_tf: set[str] = set()
            while stack:
                nid = stack.pop()
                if nid in seen_tf:
                    continue
                seen_tf.add(nid)
                node = self._graph.get_node(nid)
                if node is None or node.node_type in (NodeType.PLAYBOOK, NodeType.ROLE):
                    continue
                if node.node_type in _TASKFILE_INSTANCE_TYPES and len(owners.get(nid, set())) > 1:
                    nodes_to_clone.add(nid)
                stack.extend(target for target, _attrs in self._graph.edges_from(nid))

        for nid in sorted(nodes_to_clone):
            node_owners = sorted(owners.get(nid, set()))
            if len(node_owners) <= 1:
                continue
            for owner in node_owners:
                ensure_instance(nid, owner)

        if instances:

            def node_owner_ids(nid: str) -> set[str]:
                owned = owners.get(nid)
                if owned:
                    return set(owned)
                node = self._graph.get_node(nid)
                if node is not None and node.node_type in (NodeType.PLAYBOOK, NodeType.ROLE):
                    return {nid}
                return set()

            original_edges = list(self._graph.g.edges(keys=True, data=True))
            removes: list[tuple[str, str, int]] = []
            adds: list[tuple[str, str, dict[str, object]]] = []
            for source_id, target_id, key, attrs in original_edges:
                if source_id not in instances and target_id not in instances:
                    continue
                source_owners = sorted(node_owner_ids(source_id))
                if not source_owners:
                    continue
                desired: list[tuple[str, str]] = []
                for owner in source_owners:
                    src = instances.get(source_id, {}).get(owner, source_id)
                    tgt = instances[target_id].get(owner, target_id) if target_id in instances else target_id
                    if (src, tgt) not in desired:
                        desired.append((src, tgt))
                if (source_id, target_id) not in desired:
                    removes.append((source_id, target_id, key))
                for src, tgt in desired:
                    if (src, tgt) != (source_id, target_id):
                        adds.append((src, tgt, dict(attrs)))
            for source_id, target_id, key in removes:
                if self._graph.g.has_edge(source_id, target_id) and key in self._graph.g[source_id][target_id]:
                    self._graph.g.remove_edge(source_id, target_id, key)
            for source_id, target_id, attrs in adds:
                self._graph.g.add_edge(source_id, target_id, **attrs)
            if removes or adds:
                self._graph._execution_successors_cache = None

        expanded_refs: list[tuple[str, str, EdgeType, YAMLDict, bool, bool, str]] = []
        for entry in self._pending_role_task_refs:
            nid = entry[0]
            if nid in instances:
                for owner in sorted(instances[nid]):
                    ref_nid = instances[nid][owner]
                    expanded_refs.append((ref_nid, *entry[1:]))
                    playbook_dir = self._playbook_dir_for_owner(owner)
                    if playbook_dir is not None:
                        self._role_context_by_node[ref_nid] = playbook_dir
                    self._role_context_owner_by_node[ref_nid] = owner
            else:
                expanded_refs.append(entry)
                node_owners = sorted(owners.get(nid, set()))
                if node_owners:
                    owner = node_owners[0]
                    playbook_dir = self._playbook_dir_for_owner(owner)
                    if playbook_dir is not None:
                        self._role_context_by_node[nid] = playbook_dir
                    self._role_context_owner_by_node[nid] = owner
        self._pending_role_task_refs = expanded_refs

        expanded_deps: list[tuple[str, YAMLDict, int]] = []
        for parent_id, options, position in self._pending_role_dependencies:
            if parent_id in instances:
                for owner in sorted(instances[parent_id]):
                    parent_instance = instances[parent_id][owner]
                    expanded_deps.append((parent_instance, options, position))
                    playbook_dir = self._playbook_dir_for_owner(owner)
                    if playbook_dir is not None:
                        self._role_context_by_node[parent_instance] = playbook_dir
                    self._role_context_owner_by_node[parent_instance] = owner
            else:
                expanded_deps.append((parent_id, options, position))
                node_owners = sorted(owners.get(parent_id, set()))
                if node_owners:
                    owner = node_owners[0]
                    playbook_dir = self._playbook_dir_for_owner(owner)
                    if playbook_dir is not None:
                        self._role_context_by_node[parent_id] = playbook_dir
                    self._role_context_owner_by_node[parent_id] = owner
        self._pending_role_dependencies = expanded_deps

    def _playbook_dir_for_file(self, from_file: str, _seen: set[str] | None = None) -> str | None:
        """Return the unique playbook directory reaching a source file.

        Used only as a fallback for callers that did not supply an explicit
        owner context. When several playbooks reach a shared task file there
        is no single unambiguous directory, so ``None`` is returned; shared
        taskfile instances carry their own context instead.

        Args:
            from_file: Source file that contains or reaches a role reference.
            _seen: Unused compatibility parameter retained for private callers.

        Returns:
            The playbook's directory (possibly ``""`` for a root playbook) when
            exactly one playbook reaches the file, else ``None``.
        """
        if not from_file:
            return None
        norm = os.path.normpath(from_file)
        playbook_dirs: set[str] = set()
        visited: set[str] = set()
        stack = [norm]
        while stack:
            current = stack.pop()
            if current in visited:
                continue
            visited.add(current)
            node = self._graph.get_node(current)
            if node is not None and node.node_type == NodeType.PLAYBOOK:
                playbook_dirs.add(os.path.dirname(current))
                continue
            if node is None:
                continue
            if node.node_type != NodeType.TASKFILE:
                continue
            for source_id, _attrs in self._graph.edges_to(current):
                source = self._graph.get_node(source_id)
                if source is None or source.node_type == NodeType.ROLE:
                    continue
                source_file = source.file_path or ""
                if source_file:
                    stack.append(os.path.normpath(source_file))
        if len(playbook_dirs) == 1:
            return next(iter(playbook_dirs))
        return None

    @staticmethod
    def _role_search_dirs(from_file: str, playbook_dir: str | None = None) -> list[str]:
        """Return candidate role directories for a file, in resolution order.

        Inside a role, the calling playbook's ``roles/`` directory is searched
        first when known, followed by the task file's own ``roles/`` directory
        and the role's enclosing ``roles/`` directory. Each playbook that
        reaches a role gets its own role-internal binding so this first entry
        is caller-specific. Outside a role, the importing playbook's
        ``<playbook_dir>/roles`` directory comes first, followed by the task
        file's directory and ancestor ``roles/`` directories as fallbacks,
        matching ansible-core 2.21.2's ``RoleDefinition._load_role_path``
        order.

        Args:
            from_file: Path of the file containing the role reference.
            playbook_dir: Directory of the playbook that reaches the file.

        Returns:
            Ordered, de-duplicated role search directories.
        """
        if not from_file:
            return []
        parent = os.path.dirname(os.path.normpath(from_file))
        search_dirs: list[str] = []
        current = parent
        enclosing_roles = ""
        while True:
            if os.path.basename(current) == "roles":
                enclosing_roles = current
                break
            parent_dir = os.path.dirname(current)
            if parent_dir == current:
                break
            current = parent_dir
        if enclosing_roles:
            if playbook_dir is not None:
                search_dirs.append(os.path.join(playbook_dir, "roles"))
            search_dirs.extend((os.path.join(parent, "roles"), enclosing_roles))
            return list(dict.fromkeys(search_dirs))
        if playbook_dir is not None:
            search_dirs.append(os.path.join(playbook_dir, "roles"))
        current = parent
        while True:
            search_dirs.append(os.path.join(current, "roles"))
            parent_dir = os.path.dirname(current)
            if parent_dir == current:
                break
            current = parent_dir
        return list(dict.fromkeys(search_dirs))

    @staticmethod
    def _role_name_matches(node: ContentNode, name: str) -> bool:
        """Return True when a role node answers to the given reference name.

        Args:
            node: Role graph node.
            name: Role name or FQCN as referenced from YAML.

        Returns:
            True for an exact FQCN, exact role name, or matching short name.
        """
        if node.role_fqcn == name or node.name == name:
            return True
        basename = node.role_fqcn.rsplit(".", 1)[-1] if "." in node.role_fqcn else node.role_fqcn
        return basename == name

    def _resolve_role_nid_near_file(
        self,
        name: str,
        from_file: str,
        playbook_dir: str | None = None,
    ) -> str | None:
        """Resolve a role name to the role defined closest to the referencing file.

        Args:
            name: Role name or FQCN as referenced from YAML.
            from_file: Path of the file containing the role reference.
            playbook_dir: Directory of the playbook that reaches the file.

        Returns:
            Role node id when a role matching ``name`` lives in one of the
            search directories for ``from_file``, else ``None``.
        """
        candidates = [
            node
            for node in self._graph.nodes(NodeType.ROLE)
            if node.node_id not in self._instance_node_ids and self._role_name_matches(node, name)
        ]
        if not candidates:
            return None
        if playbook_dir is None:
            playbook_dir = self._playbook_dir_for_file(from_file)
        short_name = name.rsplit(".", 1)[-1] if "." in name else name
        for search_dir in self._role_search_dirs(from_file, playbook_dir=playbook_dir):
            for role_dir_name in dict.fromkeys((name, short_name)):
                role_path = os.path.normpath(os.path.join(search_dir, role_dir_name))
                for node in candidates:
                    node_path = os.path.normpath(node.file_path or node.node_id)
                    if node_path == role_path or node_path == os.path.join(role_path, os.path.basename(role_path)):
                        return node.node_id
        return None

    def _resolve_role_nid_by_name(
        self,
        name: str,
        from_file: str = "",
        playbook_dir: str | None = None,
    ) -> str | None:
        """Resolve a role name to an existing role node ID.

        Args:
            name: Role name or FQCN as referenced from YAML.
            from_file: Path of the file containing the role reference. When
                given, a role defined next to that file wins over a same-named
                role from another subtree.
            playbook_dir: Directory of the playbook that reaches the file.
                Used for task files outside a role.

        Returns:
            Role node id if a role node matches by FQCN, name, or short name.
        """
        if not name:
            return None
        if from_file:
            contextual = self._resolve_role_nid_near_file(name, from_file, playbook_dir=playbook_dir)
            if contextual:
                return contextual
        for node in self._graph.nodes(NodeType.ROLE):
            if node.node_id in self._instance_node_ids:
                continue
            if self._role_name_matches(node, name):
                return node.node_id
        return None

    def _wire_notify_listen(self) -> None:
        """Create notify edges from tasks/handlers to handler nodes.

        Scans all handler nodes for names and ``listen`` topics, then links
        tasks and handlers that reference those names via ``notify``.
        """
        handlers_by_name: dict[str, list[str]] = {}
        handlers_by_listen: dict[str, list[str]] = {}

        for node in self._graph.nodes():
            if node.node_type == NodeType.HANDLER:
                if node.name:
                    handlers_by_name.setdefault(node.name, []).append(node.node_id)
                for topic in node.listen:
                    handlers_by_listen.setdefault(topic, []).append(node.node_id)

        for node in self._graph.nodes():
            if node.node_type not in (NodeType.TASK, NodeType.HANDLER):
                continue
            for handler_name in node.notify:
                targets = handlers_by_name.get(handler_name, [])
                for target_id in targets:
                    self._graph.add_edge(node.node_id, target_id, EdgeType.NOTIFY)
                listen_targets = handlers_by_listen.get(handler_name, [])
                for target_id in listen_targets:
                    self._graph.add_edge(node.node_id, target_id, EdgeType.LISTEN)

    def _wire_data_flow(self) -> None:
        """Create data_flow edges for register → consumers.

        Uses topological order to map ``register`` and ``set_facts`` producers
        to later tasks that reference those names in ``when`` or module args.
        """
        registered: dict[str, str] = {}
        set_fact_producers: dict[str, str] = {}

        for nid in self._graph.topological_order():
            node = self._graph.get_node(nid)
            if node is None:
                continue
            if node.register:
                registered[node.register] = nid
            for fact_name in node.set_facts:
                set_fact_producers[fact_name] = nid

        for nid in self._graph.topological_order():
            node = self._graph.get_node(nid)
            if node is None:
                continue
            referenced_vars = _extract_variable_references(node)
            for var_name in referenced_vars:
                producer = registered.get(var_name) or set_fact_producers.get(var_name)
                if producer and producer != nid:
                    self._graph.add_edge(producer, nid, EdgeType.DATA_FLOW)

            if node.register:
                registered[node.register] = nid
            for fact_name in node.set_facts:
                set_fact_producers[fact_name] = nid


# ---------------------------------------------------------------------------
# Definition loading
# ---------------------------------------------------------------------------


def _safe_object_list(v: object) -> list[object]:
    """Coerce a value to a list of model objects for definition loading.

    Accepts ``ObjectList``, plain ``list``, or returns empty list.

    Args:
        v: Value that may be ObjectList, list, or other.

    Returns:
        List of items suitable for definition registration.
    """
    from .models import CallObject, Object, ObjectList

    if isinstance(v, ObjectList):
        return list(v.items)
    if isinstance(v, list):
        return [x for x in v if isinstance(x, Object | CallObject)]
    return []


def _load_single_definition(defs: dict[str, object], key: str) -> ObjectList:
    """Load an ``ObjectList`` for one definition type key.

    Args:
        defs: Definitions dict keyed by type (e.g. ``roles``, ``tasks``).
        key: Type key to load.

    Returns:
        ``ObjectList`` containing items for that key.
    """
    from .models import CallObject, Object, ObjectList

    obj_list = ObjectList()
    items = _safe_object_list(defs.get(key, []))
    for item in items:
        if isinstance(item, Object | CallObject):
            obj_list.add(item)
    return obj_list


_DEFINITION_TYPES = ["collections", "roles", "taskfiles", "modules", "playbooks", "plays", "tasks"]


def _load_all_definitions(definitions: dict[str, object]) -> dict[str, ObjectList]:
    """Load all definition types from a project definitions structure.

    Normalizes the input (handles ``mappings`` wrapper vs flat dict),
    then merges per-artifact definitions into a single ``ObjectList``
    per type key.

    Args:
        definitions: Root definitions dict from project loader output.

    Returns:
        Dict mapping type keys to merged ``ObjectList`` instances.
    """
    from .models import ObjectList

    _definitions: dict[str, object] = {}
    _definitions = {"root": definitions} if "mappings" in definitions else definitions
    loaded: dict[str, ObjectList] = {}
    for type_key in _DEFINITION_TYPES:
        loaded[type_key] = ObjectList()
    for _, definitions_per_artifact in _definitions.items():
        defs_raw = definitions_per_artifact.get("definitions", {}) if isinstance(definitions_per_artifact, dict) else {}
        defs = defs_raw if isinstance(defs_raw, dict) else {}
        for type_key in _DEFINITION_TYPES:
            obj_list = _load_single_definition(defs, type_key)
            if type_key not in loaded:
                loaded[type_key] = obj_list
            else:
                loaded[type_key].merge(obj_list)
    return loaded


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------


def _analyze_python_file(path: str) -> tuple[int, list[str]]:
    """Read a Python file and extract line count + functions missing return types.

    Uses ``ast.parse`` for reliable function-signature analysis.  Returns
    ``(0, [])`` when the file is unreadable or unparseable.

    Args:
        path: Filesystem path to a ``.py`` file.

    Returns:
        Tuple of ``(line_count, functions_without_return_type)``.
    """
    import ast

    if not path or not os.path.isfile(path):
        return 0, []

    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            source = fh.read()
    except OSError:
        return 0, []

    line_count = len(source.splitlines())

    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError:
        return line_count, []

    missing: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.returns is None:
            missing.append(node.name)

    return line_count, missing


_PLUGIN_DIR_NODE_TYPES: tuple[tuple[str, NodeType], ...] = (
    ("plugins/filter/", NodeType.FILTER_PLUGIN),
    ("plugins/lookup/", NodeType.LOOKUP_PLUGIN),
    ("plugins/action/", NodeType.ACTION_PLUGIN),
    ("plugins/module_utils/", NodeType.MODULE_UTILS),
)


def _plugin_node_type(rel_path: str) -> NodeType | None:
    """Classify a collection-relative Python file as a plugin node type.

    Only plugin directories that are not already covered by the module loader
    are classified here; ``plugins/modules`` and ``library`` stay MODULE nodes.

    Args:
        rel_path: Path relative to the collection root.

    Returns:
        Plugin ``NodeType``, or None when the file is not a plugin entry.
    """
    norm = rel_path.replace("\\", "/").lstrip("./")
    if not norm.endswith(".py"):
        return None
    if os.path.basename(norm).startswith("__"):
        return None
    for prefix, node_type in _PLUGIN_DIR_NODE_TYPES:
        if norm.startswith(prefix):
            return node_type
    return None


def _resolve_collection_file(collection_root: str, rel_path: str) -> str | None:
    """Resolve a collection-relative file, rejecting escapes from the root.

    ``FILES.json`` is collection-controlled input, so ``rel_path`` may be
    absolute, contain ``..`` segments, or point through a symlink outside the
    collection. Resolve the candidate and require it to stay under the
    resolved collection root before it is read.

    Args:
        collection_root: Filesystem root of the collection.
        rel_path: Path of the file relative to the collection root.

    Returns:
        Resolved absolute file path, or None when it escapes the root or is
        not a regular file.
    """
    if not collection_root or not rel_path or os.path.isabs(rel_path):
        return None
    try:
        root = os.path.realpath(collection_root)
        candidate = os.path.realpath(os.path.join(root, rel_path))
        if os.path.commonpath([root, candidate]) != root:
            return None
    except (OSError, ValueError):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate


def _normalize_collection_files(files_raw: object) -> list[str]:
    """Normalize the parser's ``Collection.files`` into a flat list of relative paths.

    ``FILES.json`` is a dict like ``{"files": [{"name": "...", ...}, ...], "format": 1}``.
    A source-tree collection may instead have a plain list of strings or a dict
    whose keys are paths.  We handle all variants.

    Args:
        files_raw: The raw ``Collection.files`` value from the parsed collection.

    Returns:
        Sorted list of relative file-path strings.
    """
    if not files_raw:
        return []

    if isinstance(files_raw, dict):
        entries = files_raw.get("files", None)
        if isinstance(entries, list):
            paths: list[str] = []
            for entry in entries:
                if isinstance(entry, dict):
                    n = entry.get("name")
                    if isinstance(n, str):
                        paths.append(n)
                elif isinstance(entry, str):
                    paths.append(entry)
            return sorted(paths)
        return sorted(str(k) for k in files_raw if k != "format")

    if isinstance(files_raw, list):
        return sorted(str(f) for f in files_raw)

    return []


def _safe_dict(v: object) -> YAMLDict:
    """Return ``v`` if it is a dict, otherwise an empty dict.

    Args:
        v: Arbitrary value from project or YAML parsing.

    Returns:
        ``v`` when it is a ``dict``, else ``{}``.
    """
    return cast(YAMLDict, v) if isinstance(v, dict) else {}


def _find_play_lines(file_content: str, play_index: int) -> tuple[int, int]:
    """Derive 1-based line range for the nth play from playbook YAML.

    Scans for top-level list items which correspond to individual plays in a
    standard playbook. The root sequence may be indented; nested task lists
    are ignored because they are indented deeper than the first sequence item.

    Args:
        file_content: Full playbook file text.
        play_index: Zero-based play index in the source document.

    Returns:
        ``(start, end)`` 1-based line numbers, or ``(0, 0)`` if the
        play index cannot be located.
    """
    lines = file_content.splitlines()
    play_starts: list[int] = []
    root_indent: int | None = None
    sequence_item = re.compile(r"^(\s*)-(?:\s|$)")
    for i, line in enumerate(lines):
        match = sequence_item.match(line)
        if match is None:
            continue
        indent = len(match.group(1))
        if root_indent is None:
            root_indent = indent
        if indent == root_indent:
            play_starts.append(i + 1)

    if play_index < 0 or play_index >= len(play_starts):
        return 0, 0

    start = play_starts[play_index]
    end = play_starts[play_index + 1] - 1 if play_index + 1 < len(play_starts) else len(lines)
    return start, end


_PLAY_ROLES_KEY = re.compile(r"^(?P<marker>-\s+)?roles:(?P<value>.*)$")


def _role_entry_spans(
    file_content: str,
    play_line_start: int,
    play_line_end: int,
) -> tuple[dict[int, tuple[int, int]], int]:
    """Map play ``roles`` entry indexes to their 1-based source line spans.

    Block-style entries get their own ``(start, end)`` span, including when
    the ``-`` items share the indent of the ``roles:`` key (unindented
    sequence style) and when the ``roles:`` key follows the play list marker
    (``- roles:``).  Flow-style declarations (``roles: [foo, bar]``) have no
    per-entry lines, so the mapping is empty and callers attribute every
    entry to the ``roles:`` line returned separately.

    Args:
        file_content: Full playbook file text.
        play_line_start: 1-based first line of the play (0 when unknown).
        play_line_end: 1-based last line of the play (0 when unknown).

    Returns:
        Tuple of entry index to ``(start, end)`` span mapping and the
        1-based line of the ``roles:`` key (0 when the block is absent).
    """
    if not file_content or play_line_start < 1:
        return {}, 0

    file_lines = file_content.splitlines()
    end = play_line_end if play_line_end >= play_line_start else len(file_lines)
    play_lines = file_lines[play_line_start - 1 : end]

    # The play-level ``roles:`` key has the smallest key column; a task-level
    # or nested ``roles:`` is indented further.  The key may follow the play
    # list marker (``- roles:``), so measure the column of ``roles`` itself.
    candidates: list[tuple[int, int, re.Match[str]]] = []
    for index, line in enumerate(play_lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _PLAY_ROLES_KEY.match(stripped)
        if match is None:
            continue
        indent = len(line) - len(line.lstrip())
        candidates.append((indent + len(match.group("marker") or ""), index, match))
    if not candidates:
        return {}, 0
    roles_indent, roles_index, roles_match = min(candidates, key=lambda candidate: (candidate[0], candidate[1]))
    roles_line = play_line_start + roles_index

    inline_value = roles_match.group("value").split("#", 1)[0].strip()
    if inline_value:
        # Flow-style list: every entry lives on the roles declaration line.
        return {}, roles_line

    # Collect the roles block by hand: ``find_child_yaml_block`` closes the
    # block at the first line sharing the ``roles:`` indent, which is the
    # first entry itself in unindented sequence style.
    item_indent: int | None = None
    block_end = roles_index + 1  # exclusive
    for offset in range(roles_index + 1, len(play_lines)):
        raw = play_lines[offset]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        is_item = stripped == "-" or stripped.startswith("- ")
        if item_indent is None:
            if not is_item or indent < roles_indent:
                break
            item_indent = indent
        elif indent < item_indent or (indent == item_indent and not is_item):
            break
        block_end = offset + 1
    if item_indent is None:
        return {}, roles_line

    spans: dict[int, tuple[int, int]] = {}
    entry_start: int | None = None
    for offset in range(roles_index + 1, block_end):
        raw = play_lines[offset]
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if indent == item_indent and (stripped == "-" or stripped.startswith("- ")):
            if entry_start is not None:
                spans[len(spans)] = (play_line_start + entry_start, play_line_start + offset - 1)
            entry_start = offset
    if entry_start is not None:
        spans[len(spans)] = (play_line_start + entry_start, play_line_start + block_end - 1)
    return spans, roles_line


def _find_play_key_line(file_content: str, line_start: int, line_end: int, key: str) -> int:
    """Locate the 1-based source line of a top-level play key.

    Args:
        file_content: Full playbook file text.
        line_start: 1-based start line of the play.
        line_end: 1-based end line of the play.
        key: Play key to locate (e.g. ``tasks``).

    Returns:
        The key's line number, or ``line_start`` when it cannot be located.
    """
    if not file_content or line_start < 1:
        return line_start
    lines = file_content.splitlines()
    end = min(line_end or len(lines), len(lines))
    key_re = re.compile(rf"""^["']?{re.escape(key)}["']?\s*:""")
    key_indent: int | None = None
    for index in range(line_start - 1, end):
        # Replace only the sequence dash so keys after it keep their source
        # column (``-   hosts:`` and its siblings ``    tasks:`` align).
        normalized = re.sub(r"^(\s*)-(?=\s)", lambda match: match.group(1) + " ", lines[index], count=1)
        stripped = normalized.strip()
        if not stripped or stripped.startswith("#") or stripped == "---" or stripped == "-":
            continue
        indent = len(normalized) - len(normalized.lstrip())
        if key_indent is None:
            key_indent = indent
        if indent == key_indent and key_re.match(stripped):
            return index + 1
    return line_start


def _play_schema_errors(
    play: object,
    file_content: str,
    line_start: int,
    line_end: int,
) -> list[YAMLDict]:
    """Return play loading schema errors with source line numbers attached.

    Args:
        play: Parsed ``Play`` model that may expose ``schema_errors``.
        file_content: Full playbook file text for line lookup.
        line_start: 1-based start line of the play.
        line_end: 1-based end line of the play.

    Returns:
        Schema error dicts carrying the loader's section and message plus a
        ``line`` when the key can be located in the source.
    """
    raw_errors = getattr(play, "schema_errors", None)
    if not isinstance(raw_errors, list):
        return []
    errors: list[YAMLDict] = []
    for raw in raw_errors:
        if not isinstance(raw, dict):
            continue
        error = cast(YAMLDict, dict(raw))
        section = error.get("section")
        if isinstance(section, str) and "line" not in error:
            error["line"] = _find_play_key_line(file_content, line_start, line_end, section)
        errors.append(error)
    return errors


def _extract_play_header(
    file_content: str,
    play_line_start: int,
    play_line_end: int,
    graph: ContentGraph,
    play_nid: str,
) -> str:
    """Extract the play header YAML (structural keys, without child bodies).

    Returns the lines from ``play_line_start`` up to (but not including)
    the first child node's start line.  If the play has no children with
    valid line numbers, the full play span is returned.

    Args:
        file_content: Full playbook file text.
        play_line_start: 1-based start line of the play.
        play_line_end: 1-based end line of the play.
        graph: ContentGraph (children already added).
        play_nid: Play node ID to query children from.

    Returns:
        Play header YAML string.
    """
    if not file_content or play_line_start < 1:
        return ""

    file_lines = file_content.splitlines(keepends=True)

    first_child_line = 0
    for child in graph.children(play_nid):
        if child.line_start > 0 and (first_child_line == 0 or child.line_start < first_child_line):
            first_child_line = child.line_start

    end = play_line_end if play_line_end > 0 else len(file_lines)
    if first_child_line > play_line_start:
        end = first_child_line - 1

    header = "".join(file_lines[play_line_start - 1 : end])
    return header.rstrip("\n") + "\n" if header.strip() else ""


def _extract_lines(obj: object) -> tuple[int, int]:
    """Extract start and end line numbers from a parsed object.

    Args:
        obj: Model instance that may expose ``line_num_in_file``.

    Returns:
        ``(start, end)`` line numbers, or ``(0, 0)`` if unavailable.
    """
    line_num = getattr(obj, "line_num_in_file", None)
    if isinstance(line_num, list | tuple) and len(line_num) >= 2:
        return int(line_num[0]), int(line_num[1])
    return 0, 0


def _extract_become(obj: object) -> YAMLDict | None:
    """Extract become info as a dict.

    Args:
        obj: Model instance that may expose ``become`` (dict or object).

    Returns:
        Normalized become mapping, or ``None`` if unset or not convertible.
    """
    become = getattr(obj, "become", None)
    if become is None:
        return None
    if isinstance(become, dict):
        return cast(YAMLDict, become)
    if hasattr(become, "__dict__"):
        return cast(
            YAMLDict,
            {k: v for k, v in become.__dict__.items() if not k.startswith("_")},
        )
    return None


def _has_block_children(task: object) -> bool:
    """Check if a task object has block/rescue/always children.

    Args:
        task: Task model whose ``options`` may list nested tasks.

    Returns:
        ``True`` if any of ``block``, ``rescue``, or ``always`` is a non-empty list.
    """
    options = _safe_dict(getattr(task, "options", {}))
    return any(isinstance(options.get(k), list) for k in ("block", "rescue", "always"))


def _extract_variable_references(node: ContentNode) -> set[str]:
    """Extract Jinja2 variable names from a node's content.

    Args:
        node: Task-like node with ``when_expr`` and ``module_options`` strings.

    Returns:
        Set of simple identifier names referenced in Jinja (best-effort).
    """
    refs: set[str] = set()
    texts: list[str] = []

    if node.when_expr:
        if isinstance(node.when_expr, list):
            texts.extend(str(w) for w in node.when_expr)
        else:
            texts.append(str(node.when_expr))

    for v in node.module_options.values():
        if isinstance(v, str):
            texts.append(v)

    for match in _JINJA_VAR.findall(" ".join(texts)):
        cleaned = match.strip("{} ").split("|")[0].split(".")[0].strip()
        if cleaned and cleaned.isidentifier():
            refs.add(cleaned)

    return refs
