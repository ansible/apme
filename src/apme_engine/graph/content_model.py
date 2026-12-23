"""Content graph model types, nodes, violations, and defaults helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, ClassVar, cast

import networkx as nx  # type: ignore[import-untyped]

from apme_engine.graph.types import ViolationDict, YAMLDict, YAMLValue
from apme_engine.graph.yaml_utils import yaml_shape_name
from apme_engine.rule_ids import normalize_rule_id
from apme_engine.violation_identity import diagnostic_discriminator

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap as _CommentedMap

_PLAY_TASK_SECTIONS: tuple[str, ...] = ("pre_tasks", "tasks", "post_tasks", "handlers")


class GraphState:
    """Mutable state shared by the ContentGraph mixins.

    The annotations document the attributes initialized by
    ``GraphCoreMixin.__init__`` so mypy can type-check each mixin method.

    Attributes:
        g: Backing directed multigraph of content nodes and edges.
        scan_base: Filesystem root node ``file_path`` values are relative to
            (empty when unknown).
        scan_files: Uploaded file contents keyed by scan-base-relative POSIX
            path.  Runtime-only transport data for validators (never
            serialized); None when the scan tree is read from disk.
    """

    g: nx.MultiDiGraph
    scan_base: str
    scan_files: Mapping[str, bytes] | None
    _dirty_nodes: set[str]
    _execution_successors_cache: dict[str, set[str]] | None
    _transform_groups: list[TransformGroup]
    _transform_groups_by_member: dict[str, list[TransformGroup]]
    _transform_groups_by_owner: dict[str, list[TransformGroup]]
    _next_transform_group_id: int
    _content_revision: int

    # Cross-mixin methods are declared here with their real signatures so the
    # mixin modules can type-check against each other without an ``Any`` escape.
    # Concrete implementations live in GraphCoreMixin/GraphViolationMixin/etc.
    def get_node(self, node_id: str) -> ContentNode | None:
        """Return a node by id.

        Args:
            node_id: Graph node identifier.

        Returns:
            Node snapshot, or None.
        """
        return None

    def nodes(self, node_type: NodeType | None = None) -> Iterator[ContentNode]:
        """Iterate nodes, optionally filtered by type.

        Args:
            node_type: Optional node type filter.

        Returns:
            Iterator of matching content nodes.
        """
        return iter(())

    def _mark_content_changed(self) -> None:
        """Advance the content revision counter."""
        return None

    def approve_pending(self, node_id: str | None = None, *, source_filter: str | None = None) -> int:
        """Approve pending transforms.

        Args:
            node_id: Optional node filter.
            source_filter: Optional transform source filter.

        Returns:
            Number of approved entries.
        """
        return 0

    def approve_pending_review(self, node_id: str) -> int:
        """Approve pending-review violations on a node.

        Args:
            node_id: Graph node identifier.

        Returns:
            Number of approved records.
        """
        return 0

    def decline_pending_review(self, node_id: str) -> int:
        """Decline pending-review violations on a node.

        Args:
            node_id: Graph node identifier.

        Returns:
            Number of declined records.
        """
        return 0

    def register_transform_edits(
        self,
        owner_id: str,
        edits: Mapping[str, TransformNodeEdit],
        *,
        source: str = "deterministic",
        depends_on_ai: bool | None = None,
        extra_dependencies: Iterable[int] = (),
    ) -> TransformGroup:
        """Record node edits produced by one transform invocation.

        Args:
            owner_id: Node the transform was invoked for.
            edits: Mapping of node ID to edit snapshots.
            source: Transform source.
            depends_on_ai: Whether edits build on unapproved AI snapshots.
            extra_dependencies: Additional earlier group IDs.

        Returns:
            Registered transform group.
        """
        return cast(TransformGroup, None)

    def _reindex_transform_groups(self) -> None:
        """Rebuild transform-group indexes."""
        return None

    def transform_groups_for_owner(self, owner_id: str) -> list[TransformGroup]:
        """Return transform groups owned by a node.

        Args:
            owner_id: Owner node identifier.

        Returns:
            Matching transform groups.
        """
        return []

    def transform_groups_containing(self, node_id: str) -> list[TransformGroup]:
        """Return transform groups containing a node edit.

        Args:
            node_id: Member node identifier.

        Returns:
            Matching transform groups.
        """
        return []

    def apply_approval_decisions(self, decisions: Mapping[str, bool]) -> tuple[set[str], set[str]]:
        """Apply acceptance/rejection decisions to nodes and coupled edits.

        Args:
            decisions: Mapping of node ID to acceptance decision.

        Returns:
            Approved and rejected node-id sets.
        """
        return set(), set()

    def _blocked_approval_groups(self, source_filter: str) -> set[int]:
        """Return transform groups blocked by unapproved prerequisites.

        Args:
            source_filter: Transform source filter.

        Returns:
            Blocked group IDs.
        """
        return set()

    def _replay_group_subset(
        self,
        touching: list[TransformGroup],
        node_id: str,
        group_ids: set[int],
        base_text: str,
        indent_depth: int,
    ) -> str:
        """Replay selected transform groups onto base YAML.

        Args:
            touching: Groups touching the node.
            node_id: Target node identifier.
            group_ids: Selected group IDs.
            base_text: Base YAML text.
            indent_depth: YAML indentation depth.

        Returns:
            Replayed YAML text.
        """
        return ""

    def is_positional_edge(self, source_id: str, target_id: str, edge_type: object) -> bool:
        """Return whether an edge carries structural ancestry.

        Args:
            source_id: Parent/source node ID.
            target_id: Child/target node ID.
            edge_type: Edge type value.

        Returns:
            True for positional edges.
        """
        return False

    def _restore_transform_group(
        self,
        *,
        group_id: int,
        owner_id: str,
        node_ids: list[str],
        source: str,
        depends_on_ai: bool,
        depends_on_groups: tuple[int, ...] = (),
    ) -> None:
        """Restore a serialized transform coupling group.

        Args:
            group_id: Group identifier.
            owner_id: Owner node identifier.
            node_ids: Member node identifiers.
            source: Transform source.
            depends_on_ai: Whether group builds on AI edits.
            depends_on_groups: Prerequisite group IDs.
        """
        return None

    def register_transform_group(self, node_ids: Iterable[str]) -> None:
        """Record a node-only transform coupling group.

        Args:
            node_ids: Node identifiers modified by the same transform.
        """
        return None


class NodeType(str, Enum):
    """Content unit types tracked in the graph.

    Attributes:
        PLAYBOOK: Top-level playbook file.
        PLAY: Play within a playbook.
        ROLE: Role definition or directory.
        TASKFILE: Task file (standalone or under a role).
        TASK: Executable task.
        HANDLER: Handler task.
        BLOCK: Block with nested tasks.
        MODULE: Module invocation metadata.
        MODULE_UTILS: Collection module_utils Python unit.
        FILTER_PLUGIN: Jinja filter plugin.
        ACTION_PLUGIN: Action plugin.
        LOOKUP_PLUGIN: Lookup plugin.
        VARS_FILE: Variables file node.
        COLLECTION: Collection metadata node.
        RULEBOOK: EDA rulebook file.
        RULESET: Ruleset within an EDA rulebook (analogous to PLAY).
    """

    PLAYBOOK = "playbook"
    PLAY = "play"
    ROLE = "role"
    TASKFILE = "taskfile"
    TASK = "task"
    HANDLER = "handler"
    BLOCK = "block"
    MODULE = "module"
    MODULE_UTILS = "module_utils"
    FILTER_PLUGIN = "filter_plugin"
    ACTION_PLUGIN = "action_plugin"
    LOOKUP_PLUGIN = "lookup_plugin"
    VARS_FILE = "vars_file"
    COLLECTION = "collection"
    RULEBOOK = "rulebook"
    RULESET = "ruleset"


# Node types that carry Python plugin source. Code-quality rules (line count,
# type hints) apply to every one of them, not just MODULE.
PYTHON_PLUGIN_NODE_TYPES: frozenset[NodeType] = frozenset(
    {
        NodeType.MODULE,
        NodeType.MODULE_UTILS,
        NodeType.FILTER_PLUGIN,
        NodeType.ACTION_PLUGIN,
        NodeType.LOOKUP_PLUGIN,
    }
)

# Plugin entry points are loaded by Ansible and should stay small. Shared
# helpers under ``module_utils`` are the recommended destination for large
# implementation code, so the file-size rule does not apply to them.
PLUGIN_ENTRY_NODE_TYPES: frozenset[NodeType] = PYTHON_PLUGIN_NODE_TYPES - {NodeType.MODULE_UTILS}


class EdgeType(str, Enum):
    """Relationship types between content nodes.

    Attributes:
        IMPORT: Static import (e.g. import_tasks, import_playbook).
        INCLUDE: Dynamic include.
        NOTIFY: Task notifies a handler by name.
        LISTEN: Handler listens for a notify topic.
        DEPENDENCY: Role or meta dependency.
        DATA_FLOW: Producer register/set_fact to consumer.
        RESCUE: Block rescue section edge.
        ALWAYS: Block always section edge.
        INVOKES: Caller invokes callee (e.g. module).
        PY_IMPORTS: Python import relationship.
        VARS_INCLUDE: Scope pulls in a vars file.
        CONTAINS: Parent structurally contains child.
    """

    IMPORT = "import"
    INCLUDE = "include"
    NOTIFY = "notify"
    LISTEN = "listen"
    DEPENDENCY = "dependency"
    DATA_FLOW = "data_flow"
    RESCUE = "rescue"
    ALWAYS = "always"
    INVOKES = "invokes"
    PY_IMPORTS = "py_imports"
    VARS_INCLUDE = "vars_include"
    CONTAINS = "contains"


# Base edge-type values that carry positional (structural) ancestry.
# Static role dependencies also carry positional ancestry when the parent
# is a PLAY or ROLE and the child is a ROLE; see ``is_positional_edge``.
_POSITIONAL_EDGE_VALUES = frozenset(
    {
        EdgeType.CONTAINS.value,
        EdgeType.INCLUDE.value,
        EdgeType.IMPORT.value,
    }
)


class NodeScope(str, Enum):
    """Ownership scope for violations and remediation eligibility.

    Attributes:
        OWNED: Primary project content under the scan root.
        REFERENCED: External or transitive content loaded for context.
    """

    OWNED = "owned"
    REFERENCED = "referenced"


# ---------------------------------------------------------------------------
# NodeIdentity
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeIdentity:
    """Stable identifier derived from a node's structural position.

    Identity is assigned once at parse time and never changes, even as
    line numbers shift through formatting or remediation.  Two parses of
    identical content produce identical identities.

    The ``path`` is the YAML-path-style string that uniquely identifies
    the node within the project.  Examples::

        site.yml                                  # playbook
        site.yml/plays[0]                         # first play
        site.yml/plays[0]/tasks[2]                # third task in first play
        site.yml/plays[0]/handlers[0]             # first handler
        roles/webserver/tasks/main.yml            # taskfile
        roles/webserver/tasks/main.yml/tasks[1]   # second task in that file

    Attributes:
        path: YAML-path-style unique location string.
        node_type: Kind of content this identity refers to.
    """

    path: str
    node_type: NodeType

    def __str__(self) -> str:
        """Return the YAML-path string.

        Returns:
            This identity's ``path`` value.
        """
        return self.path

    @property
    def parent_path(self) -> str | None:
        """Return the parent's path, or None if this is a root node."""
        sep = self.path.rfind("/")
        if sep <= 0:
            return None
        return self.path[:sep]


# ---------------------------------------------------------------------------
# NodeState — immutable snapshot at a pipeline phase (ADR-044 Phase 3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeState:
    """Immutable snapshot of a node's YAML content at a pipeline phase.

    Recorded at scan and transform boundaries during the convergence loop.
    Each ``ContentNode`` accumulates an ordered ``progression`` of these
    snapshots, enabling snippet accuracy and remediation attribution.

    Violation tracking is **not** stored here — it lives in the
    ``ContentNode.violation_ledger`` (see ``ViolationRecord``).

    Attributes:
        id: Unique identifier for this progression entry
            (``"{node_id}@{seq}"`` where *seq* is the monotonic
            progression index).  Used as ``Proposal.id`` in the
            UI and referenced back in ``ApprovalRequest``.
        pass_number: Convergence pass (0 = initial scan).
        phase: Pipeline phase (``"original"``, ``"scanned"``,
            ``"transformed"``, ``"ai_transformed"``).
        yaml_lines: Raw YAML text for this node at this point in time.
        content_hash: SHA-256 hex digest of ``yaml_lines``.
        timestamp: ISO 8601 UTC timestamp when the snapshot was taken.
        approved: Whether this entry has been approved.  All entries
            start pending (``False``).  Deterministic transforms are
            auto-approved via ``ContentGraph.approve_pending()`` after
            convergence; AI transforms await human approval.
        source: UI metadata indicating how the transform was produced
            (e.g. ``"deterministic"``, ``"ai"``).  The graph never
            inspects this field for logic.
        resolved_fields: Typed field snapshot used to restore this state's
            fields on rollback, preserving values that cannot be reconstructed
            from ``yaml_lines`` (for example, normalized module arguments or
            fields resolved through external YAML aliases).
    """

    id: str
    pass_number: int
    phase: str
    yaml_lines: str
    content_hash: str
    timestamp: str
    approved: bool = False
    source: str = ""
    resolved_fields: dict[str, object] | None = None


# ---------------------------------------------------------------------------
# ViolationRecord — mutable violation lifecycle (ADR-044 violation ledger)
# ---------------------------------------------------------------------------

ViolationKey = tuple[str, str] | tuple[str, str, str]
"""Node/rule identity, with a diagnostic discriminator for argspec findings."""


@dataclass
class ViolationRecord:
    """Mutable record tracking a single violation's lifecycle on a node.

    The violation ledger on each ``ContentNode`` is the single source
    of truth for violation status.

    Status transitions::

        open ──→ fixed          (deterministic transform, auto-approved)
          │
          ├──→ pending_review (deterministic transform, interactive Gate 1)
          │         │
          │         ├──→ fixed    (user approved)
          │         └──→ declined (user rejected)
          │
          ├──→ ai_abstained     (AI attempted but could not produce a fix)
          │
          └──→ proposed         (AI fix applied, pending human review)
                  │
                  ├──→ fixed    (user approved)
                  │
                  └──→ declined (user rejected, violation restored)

    Attributes:
        key: Node/rule identity, plus an argspec diagnostic discriminator.
        violation: Original violation dict from the validator.
        status: ``"open"``, ``"fixed"``, ``"pending_review"``, ``"proposed"``,
            ``"declined"``, or ``"ai_abstained"``.
        fixed_by: How the violation was resolved
            (``"deterministic"``, ``"ai"``, or ``None``).
        fixed_in_pass: Convergence pass that resolved the violation.
        discovered_in_pass: Convergence pass that first detected it.
        ai_reason: Why the AI could not fix this violation (``ai_abstained`` only).
        ai_suggestion: Manual remediation guidance from the AI (``ai_abstained`` only).
        ai_triage_skipped: Whether the user excluded the finding from AI triage.
    """

    key: ViolationKey
    violation: ViolationDict
    status: str = "open"
    fixed_by: str | None = None
    fixed_in_pass: int | None = None
    discovered_in_pass: int = 0
    ai_reason: str | None = None
    ai_suggestion: str | None = None
    ai_triage_skipped: bool = False


def _violation_key(v: ViolationDict) -> ViolationKey:
    """Derive a ``ViolationKey`` from a violation dict.

    The rule ID is normalized with the canonical
    :func:`~apme_engine.rule_ids.normalize_rule_id` so ledger keys agree
    with remediation routing (leaf module — no import cycle).

    Args:
        v: Violation dict with ``path`` and ``rule_id`` entries.

    Returns:
        Node/rule tuple, with a third component for distinct argspec diagnostics.
    """
    key = (str(v.get("path", "")), normalize_rule_id(str(v.get("rule_id", ""))))
    discriminator = diagnostic_discriminator(v)
    return (*key, discriminator) if discriminator else key


def _content_hash(text: str) -> str:
    """Compute SHA-256 hex digest of a text string.

    Args:
        text: Input string (typically ``yaml_lines``).

    Returns:
        Hex digest string.
    """
    return hashlib.sha256(text.encode()).hexdigest()


def _detect_indent(text: str) -> int:
    """Count leading spaces on the first non-blank line.

    Args:
        text: YAML text fragment.

    Returns:
        Number of leading spaces (0 for root-level content).
    """
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped:
            return len(line) - len(stripped)
    return 0


def _reindent(text: str, target: int) -> str:
    """Shift every line so the first content line starts at *target* spaces.

    Blank lines are passed through unchanged.

    Args:
        text: YAML text to re-indent.
        target: Desired leading-space count for the first content line.

    Returns:
        Re-indented text.
    """
    current = _detect_indent(text)
    delta = target - current
    if delta == 0:
        return text
    lines = text.splitlines(keepends=True)
    result: list[str] = []
    for line in lines:
        if not line.strip():
            result.append(line)
        elif delta > 0:
            result.append(" " * delta + line)
        else:
            remove = min(-delta, len(line) - len(line.lstrip()))
            result.append(line[remove:])
    return "".join(result)


class SpliceConflictError(ValueError):
    """Independent graph edits conflict when assembled against their source baseline."""


# ---------------------------------------------------------------------------
# Transform edit tracking
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class TransformNodeEdit:
    """Snapshot and replay callbacks for one node edited by a transform.

    Attributes:
        before_yaml: Node YAML before this transform was applied.
        after_yaml: Node YAML after this transform was applied.
        mutators: Ordered mapping mutators that reproduce this edit from a
            compatible YAML mapping. Empty when the edit can only be replayed
            as a full replacement with ``after_yaml``.
        folded_group_ids: Later transform group IDs whose accepted mutator
            effects have been folded into ``mutators`` so the rewrite survives
            replay on a changed base.
    """

    before_yaml: str
    after_yaml: str
    mutators: tuple[Callable[[_CommentedMap], bool], ...] = ()
    folded_group_ids: tuple[int, ...] = ()


@dataclass(slots=True)
class TransformGroup:
    """One transform invocation and the node edits it produced.

    Groups are intentionally not merged transitively: two independent
    transforms that touch the same side-effect node remain separate so a
    decision on one does not silently approve or reject the other.

    Attributes:
        group_id: Monotonic identifier used for decision bookkeeping.
        owner_id: Node the transform was invoked for.
        edits: Per-node edits keyed by node ID.
        source: Transform source (``"deterministic"`` or ``"ai"``).
        depends_on_ai: Whether this edit was applied on top of an
            unapproved AI snapshot and must revert if that AI edit reverts.
        depends_on_groups: Earlier transform group IDs whose changes are
            embedded in a full-snapshot edit and whose rejection must also
            reject this group.
    """

    group_id: int
    owner_id: str
    edits: dict[str, TransformNodeEdit]
    source: str = "deterministic"
    depends_on_ai: bool = False
    depends_on_groups: tuple[int, ...] = ()

    def node_ids(self) -> tuple[str, ...]:
        """Return the IDs of all nodes edited by this transform.

        Returns:
            Tuple of node IDs in insertion order.
        """
        return tuple(self.edits)


@dataclass(frozen=True, slots=True)
class CoupledNodeChange:
    """A side-effect node change belonging to an owner proposal.

    Attributes:
        node_id: Graph node identifier of the side-effect node.
        file_path: Source file containing the side-effect node.
        before_yaml: Side-effect node YAML before the transform group.
        after_yaml: Side-effect node YAML after the transform group.
    """

    node_id: str
    file_path: str
    before_yaml: str
    after_yaml: str


# ---------------------------------------------------------------------------
# ContentNode
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ContentNode:
    """Snapshot of a content unit's data at a point in time.

    Mutable only during graph construction; treat as read-only afterward.

    Attributes:
        identity: Stable node identity (path + type).
        file_path: Source file for this unit.
        line_start: Starting line in ``file_path`` (0 if unknown).
        line_end: Ending line in ``file_path`` (0 if unknown).
        name: Display name from YAML when present.
        module: Declared Ansible module name.
        module_options: Raw module arguments from YAML.
        resolved_module_options: Normalized module arguments when known.
        options: Task/play options (when, tags, etc.).
        schema_errors: Structural loading errors preserved for schema rules.
        variables: Inline vars dict for this scope.
        become: Become settings at this scope.
        when_expr: When condition string or list.
        tags: Declared tags.
        loop: Loop expression or iterable.
        loop_control: Loop control options dict.
        register: Variable name registered from task output.
        set_facts: Facts set by set_fact-style tasks.
        notify: Handler names notified by this task.
        listen: Listen topics for handlers.
        environment: Task environment dict.
        no_log: Whether no_log is set.
        ignore_errors: Whether errors are ignored.
        changed_when: changed_when expression.
        failed_when: failed_when expression.
        delegate_to: delegate_to target string.
        yaml_lines: Raw YAML source fragment for this node's span.
        indent_depth: Leading spaces on the first content line of ``yaml_lines``.
        role_fqcn: Role FQCN when this node is role-related.
        default_variables: Role defaults mapping.
        role_variables: Role vars mapping.
        role_metadata: Role meta/main.yml contents (galaxy_info, dependencies, etc.).
        collection_namespace: Declaring collection namespace.
        collection_name: Declaring collection name.
        collection_metadata: Parsed ``galaxy.yml`` contents for COLLECTION nodes.
        collection_meta_runtime: Parsed ``meta/runtime.yml`` for COLLECTION nodes.
        collection_files: File paths within the collection root.
        module_line_count: Line count of the plugin ``.py`` file (MODULE nodes).
        module_functions_without_return_type: Function names lacking ``-> type``
            return annotations (MODULE nodes).
        annotations: Annotator payloads (risk, module hints, etc.).
        scope: Owned vs referenced content classification.
        state: Current ``NodeState`` snapshot (most recent entry in progression).
        progression: Ordered list of ``NodeState`` snapshots across pipeline phases.
        violation_ledger: Mutable violation lifecycle records keyed by
            node/rule identity, with a discriminator for argspec diagnostics.
            Single source of truth for violation status and attribution.
        collections_in_play: Collection search order in scope for task nodes.
        unresolved_role_refs: Role references from a play's ``roles`` list that
            could not be resolved to a role node, each with ``name``,
            ``line``, ``role_index``, and the entry ``yaml`` when locatable
            (PLAY nodes).
        MAX_PROGRESSION: Upper bound on progression length per node (class-level).
    """

    identity: NodeIdentity

    # Source location
    file_path: str = ""
    line_start: int = 0
    line_end: int = 0

    # Content extracted from YAML
    name: str | None = None
    module: str = ""
    module_options: YAMLDict = field(default_factory=dict)
    resolved_module_options: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)
    schema_errors: list[YAMLDict] = field(default_factory=list)
    variables: YAMLDict = field(default_factory=dict)

    # Ansible-specific attributes
    become: YAMLDict | None = None
    when_expr: str | list[str] | None = None
    tags: list[str] = field(default_factory=list)
    loop: YAMLValue | None = None
    loop_control: YAMLDict | None = None
    register: str | None = None
    set_facts: YAMLDict = field(default_factory=dict)
    notify: list[str] = field(default_factory=list)
    listen: list[str] = field(default_factory=list)
    environment: YAMLDict | None = None
    no_log: bool | None = None
    ignore_errors: bool | None = None
    changed_when: YAMLValue | None = None
    failed_when: YAMLValue | None = None
    delegate_to: str | None = None

    # Raw YAML source
    yaml_lines: str = ""
    indent_depth: int = 0

    # Role metadata
    role_fqcn: str = ""
    default_variables: YAMLDict = field(default_factory=dict)
    role_variables: YAMLDict = field(default_factory=dict)
    role_metadata: YAMLDict = field(default_factory=dict)

    # Collection metadata
    collection_namespace: str = ""
    collection_name: str = ""
    collection_metadata: YAMLDict = field(default_factory=dict)
    collection_meta_runtime: YAMLDict = field(default_factory=dict)
    collection_files: list[str] = field(default_factory=list)

    # Module / plugin metadata (MODULE nodes)
    module_line_count: int = 0
    module_functions_without_return_type: list[str] = field(default_factory=list)

    # Annotations from risk/module annotators
    annotations: list[object] = field(default_factory=list)

    # Scope
    scope: NodeScope = NodeScope.OWNED

    # Progression (ADR-044 Phase 3) — temporal YAML state tracking
    state: NodeState | None = None
    progression: list[NodeState] = field(default_factory=list)

    # Violation ledger — single source of truth for violation lifecycle
    violation_ledger: dict[ViolationKey, ViolationRecord] = field(default_factory=dict)

    # Task-level Ansible search context for short module names.
    collections_in_play: list[str] = field(default_factory=list)

    # Play-level role references that resolved to no role node.
    unresolved_role_refs: list[YAMLDict] = field(default_factory=list)

    @property
    def node_type(self) -> NodeType:
        """Return the node's type from its identity."""
        return self.identity.node_type

    @property
    def node_id(self) -> str:
        """Return the node's stable string identifier."""
        return str(self.identity)

    @property
    def effective_module_options(self) -> YAMLDict:
        """Return task arguments with Ansible's task-level ``args`` applied.

        Ansible treats the task-level ``args`` mapping as lower priority than
        arguments specified directly in the module mapping. Return a fresh
        mapping so callers can normalize the two sources without changing the
        node's authored data.
        """
        task_args = self.options.get("args")
        effective_options = dict(task_args) if isinstance(task_args, dict) else {}
        effective_options.update(self.module_options)
        return effective_options

    MAX_PROGRESSION: ClassVar[int] = 20

    def record_state(
        self,
        pass_number: int,
        phase: str,
        source: str = "",
    ) -> NodeState:
        """Record a progression snapshot at the current pipeline phase.

        Creates a ``NodeState`` from the node's current ``yaml_lines``,
        appends it to ``progression``, and sets ``state`` to the new entry.

        Violation tracking is handled separately via the
        ``violation_ledger`` — this method only captures YAML content.

        If progression already contains ``MAX_PROGRESSION`` entries the
        oldest intermediate entry is dropped to prevent unbounded growth.
        The original baseline and last approved snapshot are retained for source
        splicing and rollback.

        Args:
            pass_number: Convergence pass (0 = initial scan).
            phase: Pipeline phase (``"original"``, ``"scanned"``,
                ``"transformed"``, ``"ai_transformed"``).
            source: How the transform was produced (e.g.
                ``"deterministic"``, ``"ai"``).  UI metadata only.

        Returns:
            The newly created ``NodeState``.
        """
        from apme_engine.graph.yaml_fields import _capture_resolved_fields

        seq = len(self.progression)
        resolved_fields = _capture_resolved_fields(self)
        ns = NodeState(
            id=f"{self.node_id}@{seq}",
            pass_number=pass_number,
            phase=phase,
            yaml_lines=self.yaml_lines,
            content_hash=_content_hash(self.yaml_lines),
            timestamp=datetime.now(UTC).isoformat(),
            source=source,
            resolved_fields=resolved_fields,
        )
        if len(self.progression) >= self.MAX_PROGRESSION:
            last_approved = next(
                (index for index in range(len(self.progression) - 1, -1, -1) if self.progression[index].approved),
                0,
            )
            self.progression.pop(2 if last_approved == 1 else 1)
        self.progression.append(ns)
        self.state = ns
        return ns

    def _refresh_play_schema_errors(self, parsed: Mapping[str, object], previous_yaml: str) -> None:
        """Drop or regenerate play structure errors after an accepted YAML edit.

        Loader-generated ``schema_errors`` describe the play's original YAML.
        Once an edit replaces a malformed task section with a sequence (or
        removes it), keeping the old diagnostic would make L095 report a play
        that is already fixed. A section that is still malformed keeps exactly
        one diagnostic refreshed to its current shape so unrelated edits do not
        hide it. A section absent from the edited fragment keeps its existing
        error unless the same fragment contained it before the edit: fragments
        that cover only the play header cannot say anything about a section
        they never included, while a full-play replacement that drops a section
        means the section no longer exists.

        Args:
            parsed: Top-level mapping parsed from the node's new YAML text.
            previous_yaml: YAML text of the node before this edit.
        """
        if self.node_type is not NodeType.PLAY:
            return
        # Local imports: yaml_sanitize imports this module at load time.
        from apme_engine.graph.yaml_sanitize import (  # noqa: PLC0415
            _EXTERNAL_ALIAS_PLACEHOLDER,
            _parse_yaml_for_update,
        )

        previous_parsed = _parse_yaml_for_update(previous_yaml) if previous_yaml and self.schema_errors else None
        refreshed: list[YAMLDict] = []
        seen: set[str] = set()
        for error in self.schema_errors:
            section = error.get("section")
            if isinstance(section, str) and section in parsed:
                value = parsed[section]
                if value == _EXTERNAL_ALIAS_PLACEHOLDER:
                    # The alias was sanitized to a placeholder; its real shape
                    # is unknown, so keep the existing diagnostic.
                    refreshed.append(error)
                    continue
                if value is None or isinstance(value, list):
                    continue
                # Still malformed after the edit: keep exactly one diagnostic,
                # refreshed to the fragment's current shape (and any source
                # line already attached to it) instead of dropping it.
                if section not in seen:
                    refreshed.append(
                        {
                            **error,
                            "section": section,
                            "message": f"{section} must be a sequence, got {yaml_shape_name(value)}",
                        }
                    )
                    seen.add(section)
                continue
            elif (
                isinstance(section, str)
                and isinstance(previous_parsed, Mapping)
                and section in previous_parsed
                and previous_parsed[section] != _EXTERNAL_ALIAS_PLACEHOLDER
            ):
                # The edited fragment used to contain this section, so its
                # absence now means the edit removed it.
                continue
            refreshed.append(error)
        for section in _PLAY_TASK_SECTIONS:
            value = parsed.get(section)
            if value is None or value == _EXTERNAL_ALIAS_PLACEHOLDER or isinstance(value, list) or section in seen:
                continue
            refreshed.append(
                {
                    "section": section,
                    "message": f"{section} must be a sequence, got {yaml_shape_name(value)}",
                }
            )
        self.schema_errors = refreshed

    def update_from_yaml(self, yaml_text: str) -> bool:
        """Rebuild typed fields from modified YAML text.

        Called after a transform serializes a modified ``CommentedMap``
        back to text.  Updates ``yaml_lines`` and re-extracts all
        content fields that graph rules evaluate.

        Primarily for TASK, HANDLER, and BLOCK nodes.  Play/role/
        playbook nodes have additional fields that are not extractable
        from a single YAML mapping; for PLAY nodes the preserved
        structural ``schema_errors`` are refreshed when their sections
        appear in the edited fragment.

        Fragments that reference anchors defined outside the fragment
        cannot be parsed standalone. For those, fall back to parsing a
        sanitized copy and apply only fields explicitly present without
        external-alias placeholders, preserving already-resolved fields
        from external aliases and merges. The update is declined when a
        top-level external alias is added or changed so its resolved value
        cannot be recomputed, when an edit removes an explicit override from
        a mapping that still relies on an unresolved external merge, when a
        module replacement's arguments cannot be fully resolved, or when a
        removed ``no_log`` cannot be distinguished from protection still
        supplied by a remaining external merge.

        Args:
            yaml_text: New YAML text for this node's span.

        Returns:
            True when the update was applied, False when it was declined.
        """
        from apme_engine.graph.yaml_fields import (
            _apply_parsed_fields,
            _apply_sanitized_parsed_fields,
            _changed_alias_sources,
            _module_key_from_parsed,
            _removed_merge_overrides,
        )
        from apme_engine.graph.yaml_sanitize import (
            _parse_yaml_for_update,
            _sanitize_external_aliases,
            _top_level_external_alias_names,
        )

        previous_yaml = self.yaml_lines
        self.yaml_lines = yaml_text
        parsed = _parse_yaml_for_update(yaml_text)
        if parsed is not None:
            _apply_parsed_fields(self, parsed)
            self._refresh_play_schema_errors(parsed, previous_yaml)
            return True

        sanitized = _sanitize_external_aliases(yaml_text)
        if sanitized is None:
            return True
        parsed = _parse_yaml_for_update(sanitized.text)
        if parsed is None:
            return True

        previous_aliases = _top_level_external_alias_names(previous_yaml)
        current_aliases = _top_level_external_alias_names(yaml_text)
        if any(previous_aliases.get(key) != alias for key, alias in current_aliases.items()):
            self.yaml_lines = previous_yaml
            return False

        previous_sanitized = _sanitize_external_aliases(previous_yaml)
        previous_parsed = _parse_yaml_for_update(
            previous_sanitized.text if previous_sanitized is not None else previous_yaml
        )
        if _changed_alias_sources(previous_sanitized, sanitized, previous_parsed):
            self.yaml_lines = previous_yaml
            return False
        if previous_parsed is not None and _removed_merge_overrides(
            previous_parsed,
            parsed,
            sanitized.external_merge_paths,
        ):
            self.yaml_lines = previous_yaml
            return False

        previous_has_no_log_key = previous_parsed is not None and "no_log" in previous_parsed
        removed_explicit_no_log = previous_has_no_log_key and "no_log" not in parsed
        removed_merge_no_log = (
            not previous_has_no_log_key
            and previous_sanitized is not None
            and () in previous_sanitized.external_merge_paths
            and "no_log" not in parsed
            and () not in sanitized.external_merge_paths
        )
        removed_no_log = removed_explicit_no_log or removed_merge_no_log
        if removed_no_log and () in sanitized.external_merge_paths:
            self.yaml_lines = previous_yaml
            return False

        previous_module_key = _module_key_from_parsed(previous_parsed) if previous_parsed is not None else None
        previous_keys = (
            frozenset(str(key) for key in previous_parsed if isinstance(key, str))
            if previous_parsed is not None
            else frozenset()
        )
        preserve_merge_derived = (
            previous_sanitized is not None
            and () in previous_sanitized.merge_aliases
            and previous_sanitized.merge_aliases.get(()) == sanitized.merge_aliases.get(())
        )
        if not _apply_sanitized_parsed_fields(
            self,
            parsed,
            sanitized.external_merge_paths,
            clear_no_log=removed_no_log,
            previous_module_key=previous_module_key,
            previous_keys=previous_keys,
            preserve_merge_derived=preserve_merge_derived,
        ):
            self.yaml_lines = previous_yaml
            return False
        self._refresh_play_schema_errors(parsed, previous_yaml)
        return True


# ---------------------------------------------------------------------------
# ContentGraph
# ---------------------------------------------------------------------------


detect_indent = _detect_indent
