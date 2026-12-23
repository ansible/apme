"""Serialization and YAML edit-context helpers for content graph nodes."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol, cast

from apme_engine.graph.types import ViolationDict
from apme_engine.violation_identity import diagnostic_discriminator

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap as _CommentedMap
    from ruamel.yaml.comments import CommentedSeq as _CommentedSeq

    from apme_engine.graph.content_graph import ContentGraph

from apme_engine.graph.content_model import ContentNode as ContentNode
from apme_engine.graph.content_model import NodeIdentity as NodeIdentity
from apme_engine.graph.content_model import NodeScope as NodeScope
from apme_engine.graph.content_model import NodeState as NodeState
from apme_engine.graph.content_model import NodeType as NodeType
from apme_engine.graph.content_model import TransformNodeEdit as TransformNodeEdit
from apme_engine.graph.content_model import ViolationKey as ViolationKey
from apme_engine.graph.content_model import ViolationRecord as ViolationRecord
from apme_engine.graph.content_model import _detect_indent as _detect_indent
from apme_engine.graph.content_model import _reindent as _reindent

# ---------------------------------------------------------------------------
# Node serialization helpers (ADR-044 Phase 2)
# ---------------------------------------------------------------------------

_CONTENT_NODE_SIMPLE_FIELDS: tuple[str, ...] = (
    "file_path",
    "line_start",
    "line_end",
    "name",
    "module",
    "module_options",
    "resolved_module_options",
    "options",
    "schema_errors",
    "variables",
    "become",
    "when_expr",
    "tags",
    "loop",
    "loop_control",
    "register",
    "set_facts",
    "notify",
    "listen",
    "environment",
    "no_log",
    "ignore_errors",
    "changed_when",
    "failed_when",
    "delegate_to",
    "yaml_lines",
    "indent_depth",
    "role_fqcn",
    "default_variables",
    "role_variables",
    "role_metadata",
    "collection_namespace",
    "collection_name",
    "collection_metadata",
    "collection_meta_runtime",
    "collection_files",
    "module_line_count",
    "module_functions_without_return_type",
    "collections_in_play",
    "unresolved_role_refs",
)


class _YAMLWriter(Protocol):
    """Minimal serializer protocol for ruamel YAML fragments."""

    def dumps(self, data: object) -> str:
        """Serialize parsed YAML data back to text.

        Args:
            data: Parsed YAML node.

        Returns:
            Serialized YAML text.
        """
        ...


class _YAMLFragment:
    """Parsed node fragment that round-trips back to indentation-matched YAML."""

    def __init__(
        self,
        task: _CommentedMap,
        wrapper_seq: _CommentedSeq | None,
        writer: _YAMLWriter,
        indent_depth: int,
    ) -> None:
        """Store the parsed fragment and its writer.

        Args:
            task: Task/play mapping inside the fragment.
            wrapper_seq: Single-element sequence wrapper when present.
            writer: Round-trip YAML serializer.
            indent_depth: Indentation depth expected by the owning node.
        """
        self.task = task
        self._wrapper_seq = wrapper_seq
        self._writer = writer
        self._indent_depth = indent_depth

    def dump(self) -> str:
        """Serialize the fragment back to YAML at the node's indentation.

        Returns:
            Serialized YAML fragment text.
        """
        data: object = self._wrapper_seq if self._wrapper_seq is not None else self.task
        text = self._writer.dumps(data)
        if self._indent_depth and _detect_indent(text) != self._indent_depth:
            text = _reindent(text, self._indent_depth)
        return text


def _load_fragment(yaml_lines: str, indent_depth: int) -> _YAMLFragment | None:
    """Parse a single-node YAML fragment with ruamel round-trip.

    Args:
        yaml_lines: Raw YAML text for a graph node.
        indent_depth: Indentation depth expected by the owning node.

    Returns:
        Parsed fragment, or ``None`` when the text is not a single mapping.
    """
    from ruamel.yaml.comments import CommentedMap, CommentedSeq  # noqa: PLC0415

    from apme_engine.graph.yaml_utils import FormattedYAML  # noqa: PLC0415

    frag_config = dict(FormattedYAML.default_config)
    frag_config["explicit_start"] = False
    yaml = FormattedYAML(
        typ="rt",
        pure=True,
        version=(1, 1),
        config=frag_config,  # type: ignore[arg-type]
    )
    try:
        data = yaml.load(yaml_lines)
    except Exception:  # noqa: BLE001
        return None

    task: CommentedMap | None = None
    wrapper_seq: CommentedSeq | None = None
    if isinstance(data, CommentedSeq) and len(data) == 1 and isinstance(data[0], CommentedMap):
        task = data[0]
        wrapper_seq = data
    elif isinstance(data, CommentedMap):
        task = data
    if task is None:
        return None
    return _YAMLFragment(task, wrapper_seq, cast(_YAMLWriter, yaml), indent_depth)


def _accepts_transform_context(
    transform_fn: (
        Callable[[_CommentedMap, ViolationDict], object]
        | Callable[[_CommentedMap, ViolationDict, TransformEditContext], object]
    ),
) -> bool:
    """Return whether a transform callable accepts a third positional argument.

    Args:
        transform_fn: Callable passed to :meth:`ContentGraph.apply_transform`.

    Returns:
        True when the callable declares at least three positional parameters.
    """
    try:
        parameters = inspect.signature(transform_fn).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = [
        param
        for param in parameters
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    return len(positional) >= 3


class TransformEditContext:
    """Transactional edit context for transforms that update related nodes.

    This is a lightweight Tier-1 plumbing context, not the full ADR-044
    ``TransformSession`` approval/ChangeSet model. It gives a transform
    read access to the graph and a staged edit API; staged YAML edits are
    committed only after the owning transform returns ``True``. Returning
    ``False`` discards them so a partially corrected fix never mutates the
    graph. Related nodes are rejected if their scope is not ``OWNED``.
    """

    def __init__(
        self,
        graph: ContentGraph,
        node_id: str,
        task: _CommentedMap,
        owner_before_yaml: str,
    ) -> None:
        """Create a context for one transform invocation.

        Args:
            graph: Graph containing the node being transformed.
            node_id: Node identifier passed to :meth:`ContentGraph.apply_transform`.
            task: Ephemeral CommentedMap parsed from the target node.
            owner_before_yaml: Target node YAML before this transform.
        """
        self._graph = graph
        self._node_id = node_id
        self._task = task
        self._owner_before = owner_before_yaml
        self._staged: dict[str, str] = {}
        self._before: dict[str, str] = {}
        self._mutators: dict[str, list[Callable[[_CommentedMap], bool]]] = {}
        self._allowed_node_ids: frozenset[str] | None = None
        self._commit_callbacks: list[Callable[[], None]] = []
        self._dependencies: set[int] = set()

    @property
    def graph(self) -> ContentGraph:
        """Return the graph for read-only queries.

        Returns:
            The graph being transformed.
        """
        return self._graph

    @property
    def node_id(self) -> str:
        """Return the identifier of the node currently being transformed.

        Returns:
            Target graph node identifier.
        """
        return self._node_id

    def restrict_to(self, node_ids: Iterable[str]) -> None:
        """Restrict subsequent edits to the given node IDs plus the target node.

        Args:
            node_ids: Node IDs the transform is allowed to edit.
        """
        self._allowed_node_ids = frozenset(node_ids) | {self._node_id}

    def add_commit_callback(self, callback: Callable[[], None]) -> None:
        """Register a callback to run after staged edits commit.

        Args:
            callback: Zero-argument callable invoked after graph mutations
                and transform-group registration complete.
        """
        self._commit_callbacks.append(callback)

    def depend_on_group(self, group_id: int) -> None:
        """Declare that this transform depends on an earlier pending group.

        Args:
            group_id: Earlier transform group identifier.
        """
        self._dependencies.add(group_id)

    def modify_node(self, node_id: str, edit_fn: Callable[[_CommentedMap], bool]) -> bool:
        """Stage an edit to a related node, or edit the current node in place.

        Edits are serialized with ruamel round-trip YAML and only applied to
        graph nodes when the transform succeeds and the context commits.
        Multiple edits to the same related node compose on the already-staged
        YAML. Referenced (non-OWNED) nodes are never modified.

        Args:
            node_id: Graph node to modify.
            edit_fn: Mutator receiving the node's CommentedMap and returning
                whether it changed the mapping.

        Returns:
            True when the edit changed the node's YAML (or current mapping).
        """
        if self._allowed_node_ids is not None and node_id not in self._allowed_node_ids:
            return False
        if node_id == self._node_id:
            current = self._graph.get_node(node_id)
            if current is None or current.scope != NodeScope.OWNED:
                return False
            changed = edit_fn(self._task)
            if changed:
                self._mutators.setdefault(node_id, []).append(edit_fn)
            return changed

        node = self._graph.get_node(node_id)
        if node is None or not node.yaml_lines or node.scope != NodeScope.OWNED:
            return False

        source_text = self._staged.get(node_id, node.yaml_lines)
        self._before.setdefault(node_id, node.yaml_lines)
        fragment = _load_fragment(source_text, node.indent_depth)
        if fragment is None or not edit_fn(fragment.task):
            return False

        new_text = fragment.dump()
        if new_text == source_text:
            return False
        if new_text == node.yaml_lines:
            self._staged.pop(node_id, None)
            self._before.pop(node_id, None)
            self._mutators.pop(node_id, None)
            return False
        self._staged[node_id] = new_text
        self._mutators.setdefault(node_id, []).append(edit_fn)
        return True

    def commit(self, owner_after_yaml: str) -> None:
        """Apply staged edits atomically and record replayable edit snapshots.

        Args:
            owner_after_yaml: Target node YAML after this transform.
        """
        edits: dict[str, TransformNodeEdit] = {}
        owner_mutators = tuple(self._mutators.get(self._node_id, ()))
        if owner_after_yaml != self._owner_before or owner_mutators:
            edits[self._node_id] = TransformNodeEdit(
                self._owner_before,
                owner_after_yaml,
                owner_mutators,
            )
        for node_id, text in self._staged.items():
            node = self._graph.get_node(node_id)
            if node is not None:
                if not node.progression:
                    node.record_state(0, "scanned")
                node.update_from_yaml(text)
                self._graph._dirty_nodes.add(node_id)  # noqa: SLF001
            edits[node_id] = TransformNodeEdit(
                self._before.get(node_id, node.yaml_lines if node is not None else ""),
                text,
                tuple(self._mutators.get(node_id, ())),
            )
        if self._staged:
            self._graph._mark_content_changed()  # noqa: SLF001
        if edits:
            self._graph.register_transform_edits(
                self._node_id,
                edits,
                extra_dependencies=self._dependencies,
            )
        for callback in self._commit_callbacks:
            callback()


def _node_state_to_dict(ns: NodeState) -> dict[str, object]:
    """Serialize a NodeState to a JSON-compatible dict.

    Args:
        ns: NodeState snapshot to serialize.

    Returns:
        Plain dict with all NodeState fields.
    """
    d: dict[str, object] = {
        "id": ns.id,
        "pass_number": ns.pass_number,
        "phase": ns.phase,
        "yaml_lines": ns.yaml_lines,
        "content_hash": ns.content_hash,
        "timestamp": ns.timestamp,
        "approved": ns.approved,
        "source": ns.source,
    }
    if ns.resolved_fields is not None:
        d["resolved_fields"] = ns.resolved_fields
    return d


def _node_state_from_dict(d: dict[str, object]) -> NodeState:
    """Reconstruct a NodeState from a serialized dict.

    Args:
        d: Dict produced by ``_node_state_to_dict``.

    Returns:
        Reconstructed frozen NodeState.
    """
    raw_resolved_fields = d.get("resolved_fields")
    resolved_fields = cast(dict[str, object], raw_resolved_fields) if isinstance(raw_resolved_fields, dict) else None
    return NodeState(
        id=str(d.get("id", "")),
        pass_number=int(cast(int, d.get("pass_number", 0))),
        phase=str(d.get("phase", "")),
        yaml_lines=str(d.get("yaml_lines", "")),
        content_hash=str(d.get("content_hash", "")),
        timestamp=str(d.get("timestamp", "")),
        approved=bool(d.get("approved", False)),
        source=str(d.get("source", "")),
        resolved_fields=resolved_fields,
    )


def _violation_record_to_dict(rec: ViolationRecord) -> dict[str, object]:
    """Serialize a ViolationRecord to a JSON-compatible dict.

    Args:
        rec: Violation record to serialize.

    Returns:
        Plain dict with all ViolationRecord fields.
    """
    d: dict[str, object] = {
        "key": list(rec.key),
        "violation": dict(rec.violation),
        "status": rec.status,
        "discovered_in_pass": rec.discovered_in_pass,
    }
    if rec.fixed_by is not None:
        d["fixed_by"] = rec.fixed_by
    if rec.fixed_in_pass is not None:
        d["fixed_in_pass"] = rec.fixed_in_pass
    if rec.ai_reason is not None:
        d["ai_reason"] = rec.ai_reason
    if rec.ai_suggestion is not None:
        d["ai_suggestion"] = rec.ai_suggestion
    if rec.ai_triage_skipped:
        d["ai_triage_skipped"] = True
    return d


def _violation_record_from_dict(d: dict[str, object]) -> ViolationRecord:
    """Reconstruct a ViolationRecord from a serialized dict.

    Args:
        d: Dict produced by ``_violation_record_to_dict``.

    Returns:
        Reconstructed ViolationRecord.
    """
    raw_violation = d.get("violation", {})
    violation: ViolationDict = dict(raw_violation) if isinstance(raw_violation, dict) else {}
    raw_key = d.get("key", ("", ""))
    if isinstance(raw_key, (list, tuple)) and len(raw_key) >= 2:
        key: ViolationKey = (str(raw_key[0]), str(raw_key[1]))
        # Recompute argspec identities so persisted presentation-based keys
        # migrate when severity overrides or module spellings have changed.
        discriminator = diagnostic_discriminator(violation)
        if not discriminator and len(raw_key) >= 3:
            discriminator = str(raw_key[2])
        if discriminator:
            key = (str(raw_key[0]), str(raw_key[1]), discriminator)
    else:
        key = ("", "")
    fixed_in_raw = d.get("fixed_in_pass")
    return ViolationRecord(
        key=key,
        violation=violation,
        status=str(d.get("status", "open")),
        fixed_by=str(d["fixed_by"]) if "fixed_by" in d else None,
        fixed_in_pass=int(cast(int, fixed_in_raw)) if fixed_in_raw is not None else None,
        discovered_in_pass=int(cast(int, d.get("discovered_in_pass", 0))),
        ai_reason=str(d["ai_reason"]) if "ai_reason" in d else None,
        ai_suggestion=str(d["ai_suggestion"]) if "ai_suggestion" in d else None,
        ai_triage_skipped=d.get("ai_triage_skipped") is True,
    )


def _node_to_dict(node: ContentNode, *, slim: bool = False) -> dict[str, object]:
    """Serialize a ContentNode to a JSON-compatible dict.

    Args:
        node: ContentNode to serialize.
        slim: When ``True``, omit ``state`` and ``progression`` fields.

    Returns:
        Dict with identity, scope, and all content fields.  ``node_type``
        is promoted to a top-level convenience field alongside the full
        ``identity`` dict.
    """
    d: dict[str, object] = {
        "identity": {
            "path": node.identity.path,
            "node_type": node.identity.node_type.value,
        },
        "node_type": node.identity.node_type.value,
        "scope": node.scope.value,
    }
    for fname in _CONTENT_NODE_SIMPLE_FIELDS:
        d[fname] = getattr(node, fname)

    if not slim:
        if node.state is not None:
            d["state"] = _node_state_to_dict(node.state)
        if node.progression:
            d["progression"] = [_node_state_to_dict(ns) for ns in node.progression]
        if node.violation_ledger:
            d["violation_ledger"] = [_violation_record_to_dict(rec) for rec in node.violation_ledger.values()]

    return d


def _node_from_dict(d: dict[str, object]) -> ContentNode:
    """Reconstruct a ContentNode from a serialized dict.

    Args:
        d: Dict produced by ``_node_to_dict``.

    Returns:
        Reconstructed ContentNode.
    """
    raw_identity = cast(dict[str, str], d["identity"])
    identity = NodeIdentity(
        path=raw_identity["path"],
        node_type=NodeType(raw_identity["node_type"]),
    )

    kwargs: dict[str, object] = {"identity": identity}
    kwargs["scope"] = NodeScope(cast(str, d.get("scope", "owned")))

    for fname in _CONTENT_NODE_SIMPLE_FIELDS:
        if fname in d:
            kwargs[fname] = d[fname]

    node = ContentNode(**kwargs)  # type: ignore[arg-type]

    raw_state = d.get("state")
    deserialized_state: NodeState | None = None
    if isinstance(raw_state, dict):
        deserialized_state = _node_state_from_dict(cast(dict[str, object], raw_state))

    raw_progression = d.get("progression")
    deserialized_progression: list[NodeState] | None = None
    if isinstance(raw_progression, list):
        deserialized_progression = [
            _node_state_from_dict(cast(dict[str, object], entry))
            for entry in raw_progression
            if isinstance(entry, dict)
        ]

    # Reconcile: progression is source of truth; state == progression[-1].
    if deserialized_progression:
        nid = str(identity.path)
        for i, entry in enumerate(deserialized_progression):
            if not entry.id:
                deserialized_progression[i] = replace(entry, id=f"{nid}@{i}")
        node.progression = deserialized_progression
        node.state = deserialized_progression[-1]
    elif deserialized_state is not None:
        node.state = deserialized_state

    # Restore violation ledger.
    raw_ledger = d.get("violation_ledger")
    if isinstance(raw_ledger, list):
        for entry in raw_ledger:
            if isinstance(entry, dict):
                rec = _violation_record_from_dict(cast(dict[str, object], entry))
                node.violation_ledger[rec.key] = rec

    return node
