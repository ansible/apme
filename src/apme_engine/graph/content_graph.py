"""ContentGraph — DAG-backed model for Ansible content (ADR-044, ADR-059).

Shared graph data structure used by both the Engine and the
native validator.  This module has **no** dependency on
``apme_engine.engine`` — the dependency arrow points from engine → graph.

Public API
----------
- ``NodeIdentity`` — stable YAML-path-based ID for a content unit
- ``ContentNode``  — immutable snapshot of a node's content + metadata
- ``ContentGraph`` — top-level graph container with query helpers
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import inspect
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import Enum
from typing import TYPE_CHECKING, ClassVar, Protocol, cast

import networkx as nx  # type: ignore[import-untyped]

from apme_engine.graph.types import RemediationResolution, ViolationDict, YAMLDict, YAMLValue
from apme_engine.rule_ids import normalize_rule_id
from apme_engine.violation_identity import diagnostic_discriminator

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap as _CommentedMap

# ---------------------------------------------------------------------------
# Node and edge type enumerations
# ---------------------------------------------------------------------------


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
    """

    key: ViolationKey
    violation: ViolationDict
    status: str = "open"
    fixed_by: str | None = None
    fixed_in_pass: int | None = None
    discovered_in_pass: int = 0
    ai_reason: str | None = None
    ai_suggestion: str | None = None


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

    def update_from_yaml(self, yaml_text: str) -> bool:
        """Rebuild typed fields from modified YAML text.

        Called after a transform serializes a modified ``CommentedMap``
        back to text.  Updates ``yaml_lines`` and re-extracts all
        content fields that graph rules evaluate.

        Only applicable to TASK, HANDLER, and BLOCK nodes.  Play/role/
        playbook nodes have additional fields that are not extractable
        from a single YAML mapping.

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
        previous_yaml = self.yaml_lines
        self.yaml_lines = yaml_text
        parsed = _parse_yaml_for_update(yaml_text)
        if parsed is not None:
            _apply_parsed_fields(self, parsed)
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
        return True


# ---------------------------------------------------------------------------
# ContentGraph
# ---------------------------------------------------------------------------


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


def _collect_defaults_paths(graph: ContentGraph, node_id: str) -> tuple[list[list[object]], bool]:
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


class ContentGraph:
    """DAG of identified Ansible content nodes and their relationships.

    Backed by a ``networkx.MultiDiGraph`` to support multiple typed edges
    between the same pair of nodes (e.g. a task can both ``import`` a
    taskfile and ``notify`` a handler defined in it).
    """

    def __init__(self) -> None:
        """Initialize an empty content graph."""
        self.g: nx.MultiDiGraph = nx.MultiDiGraph()
        self._dirty_nodes: set[str] = set()
        self._execution_successors_cache: dict[str, set[str]] | None = None

    # -- Serialization (ADR-044 Phase 2 switchover) -------------------------

    def to_dict(self, *, slim: bool = False) -> dict[str, object]:
        """Serialize the graph to a JSON-compatible dict.

        Produces a deterministic representation suitable for transmission
        over gRPC as JSON bytes.  Nodes carry all serializable
        ``ContentNode`` fields (``annotations`` is excluded because its
        elements are not guaranteed to be JSON-safe).  Edges carry typed
        attributes and are sorted by ``(source, target)`` for stability.

        Args:
            slim: When ``True``, strip ``state`` and ``progression``
                from serialized nodes.  Use for validator fan-out where
                only current node fields are needed — avoids transmitting
                per-pass snapshots that validators never read.

        Returns:
            Dict with ``nodes`` and ``edges`` lists plus metadata.
        """
        nodes: list[dict[str, object]] = []
        for nid in sorted(self.g.nodes):
            node = self.get_node(nid)
            if node is not None:
                nodes.append({"id": nid, "data": _node_to_dict(node, slim=slim)})

        edges: list[dict[str, object]] = []
        for src, tgt, data in self.g.edges(data=True):
            edge: dict[str, object] = {
                "source": src,
                "target": tgt,
            }
            edge.update(data)
            edges.append(edge)
        edges.sort(key=lambda e: (str(e["source"]), str(e["target"])))

        return {
            "version": 1,
            "nodes": nodes,
            "edges": edges,
            "execution_edges": self.execution_edges(),
        }

    @classmethod
    def from_dict(cls, d: dict[str, object]) -> ContentGraph:
        """Reconstruct a ContentGraph from a serialized dict.

        Args:
            d: Dict produced by ``to_dict()``.

        Returns:
            A new ``ContentGraph`` with identical topology and node data.

        Raises:
            ValueError: If the dict version is unsupported or the payload
                is malformed (missing keys, unexpected types).
        """
        try:
            version = d.get("version", 0)
            if version != 1:
                msg = f"Unsupported ContentGraph serialization version: {version}"
                raise ValueError(msg)

            graph = cls()
            for raw_node in cast(list[dict[str, object]], d["nodes"]):
                nid = str(raw_node["id"])
                node = _node_from_dict(cast(dict[str, object], raw_node["data"]))
                graph.g.add_node(nid, node=node)

            for raw_edge in cast(list[dict[str, object]], d["edges"]):
                src = str(raw_edge["source"])
                tgt = str(raw_edge["target"])
                attrs = {k: v for k, v in raw_edge.items() if k not in ("source", "target")}
                graph.g.add_edge(src, tgt, **attrs)

        except ValueError:
            raise
        except (KeyError, TypeError, AttributeError) as exc:
            msg = f"Malformed ContentGraph payload: {exc}"
            raise ValueError(msg) from exc

        return graph

    # -- Node operations ----------------------------------------------------

    def add_node(self, node: ContentNode) -> None:
        """Add a node to the graph.

        Args:
            node: The content node to register (indexed by ``node_id``).
        """
        nid = node.node_id
        self.g.add_node(nid, node=node)
        self._execution_successors_cache = None

    def get_node(self, node_id: str) -> ContentNode | None:
        """Return the ContentNode for a given node_id, or None.

        Args:
            node_id: Stable graph identifier (same as ``ContentNode.node_id``).

        Returns:
            The attached ``ContentNode``, or ``None`` if missing.
        """
        data = self.g.nodes.get(node_id)
        if data is None:
            return None
        return cast(ContentNode, data.get("node"))

    def nodes(self, node_type: NodeType | None = None) -> Iterator[ContentNode]:
        """Iterate over all nodes, optionally filtered by type.

        Args:
            node_type: If set, yield only nodes of this type; otherwise yield all.

        Yields:
            ContentNode: Payload for each graph vertex, optionally filtered by ``node_type``.
        """
        for _, data in self.g.nodes(data=True):
            node = cast(ContentNode, data.get("node"))
            if node is None:
                continue
            if node_type is not None and node.node_type != node_type:
                continue
            yield node

    def node_count(self) -> int:
        """Return the number of nodes in the graph.

        Returns:
            Vertex count of the backing ``MultiDiGraph``.
        """
        return int(self.g.number_of_nodes())

    # -- Dirty-node tracking (ADR-044 Phase 3) ------------------------------

    @property
    def dirty_nodes(self) -> frozenset[str]:
        """Return the set of node IDs modified since the last clear.

        Returns:
            Frozen set of node-ID strings.
        """
        return frozenset(self._dirty_nodes)

    def clear_dirty(self) -> None:
        """Reset the dirty-node set (called after a convergence pass)."""
        self._dirty_nodes.clear()

    def apply_yaml(self, node_id: str, yaml_content: str) -> bool:
        """Replace a node's YAML content and mark it dirty.

        This is the public API for callers that already hold
        fully-formed YAML (e.g. AI-generated fixes).  It normalizes
        indentation to match the node's ``indent_depth`` (including
        depth 0, unlike ``apply_transform`` which skips depth 0
        because ruamel already serializes at the correct base indent).

        Returns False (no-op) when the node does not exist or the
        resulting content is identical to the current ``yaml_lines``.

        Args:
            node_id: Graph node identifier.
            yaml_content: New YAML text for the node.

        Returns:
            True if the node content actually changed, False otherwise.
        """
        node = self.get_node(node_id)
        if node is None:
            return False

        text = yaml_content
        if _detect_indent(text) != node.indent_depth:
            text = _reindent(text, node.indent_depth)

        if text == node.yaml_lines:
            return False

        if not node.update_from_yaml(text):
            return False
        self._dirty_nodes.add(node_id)
        return True

    def collect_violations(self) -> list[ViolationDict]:
        """Collect all remaining (open) violations from the graph.

        Delegates to ``query_violations(status="open")``.

        Returns:
            Combined list of ``ViolationDict`` from all nodes.
        """
        return self.query_violations(status="open")

    def collect_step_diffs(self) -> list[dict[str, object]]:
        """Collect per-step content diffs from every node's progression.

        Walks each node's progression and produces a diff record for
        each consecutive pair where ``content_hash`` changed.

        Violation tracking lives in the ``violation_ledger``, not in
        progression snapshots.  The ``violations_removed`` and
        ``violations_added`` fields are omitted — use
        ``query_violations()`` for authoritative violation accounting.

        Returns:
            List of step-diff records, each with ``node_id``,
            ``pass_number``, ``phase``, ``diff``, and ``source``.
        """
        steps: list[dict[str, object]] = []
        for node in self.nodes():
            prog = node.progression
            for i in range(1, len(prog)):
                prev, curr = prog[i - 1], prog[i]
                if prev.content_hash == curr.content_hash:
                    continue
                diff = "".join(
                    difflib.unified_diff(
                        prev.yaml_lines.splitlines(keepends=True),
                        curr.yaml_lines.splitlines(keepends=True),
                        fromfile=f"pass{prev.pass_number}/{node.node_id}",
                        tofile=f"pass{curr.pass_number}/{node.node_id}",
                    )
                )
                steps.append(
                    {
                        "node_id": node.node_id,
                        "pass_number": curr.pass_number,
                        "phase": curr.phase,
                        "source": curr.source,
                        "diff": diff,
                    }
                )
        return steps

    # -- Violation ledger API --------------------------------------------------

    def register_violations(
        self,
        violations: list[ViolationDict],
        pass_number: int,
    ) -> None:
        """Register violations into the ledger of their respective nodes.

        New violations are inserted with ``status="open"``.  Already-open
        violations are no-ops (re-confirmed).  Previously-fixed violations
        that reappear are reopened (regression).

        Args:
            violations: Violation dicts (``path`` must be a graph node ID).
            pass_number: Convergence pass that produced these violations.
        """
        for v in violations:
            node_id = str(v.get("path", ""))
            node = self.get_node(node_id)
            if node is None:
                continue
            key = _violation_key(v)
            existing = node.violation_ledger.get(key)
            if existing is None:
                node.violation_ledger[key] = ViolationRecord(
                    key=key,
                    violation=v,
                    status="open",
                    discovered_in_pass=pass_number,
                )
            elif existing.status == "ai_abstained":
                # Keep abstention; refresh payload only.
                existing.violation = v
            elif existing.status == "declined":
                # Gate 1/2 user rejection is sticky for the session (ADR-062).
                # Do not reopen on rescan or declined Tier 1 is auto-reapplied
                # when the AI gate continues with interactive=False.
                existing.violation = v
            elif existing.status in ("fixed", "pending_review", "proposed"):
                existing.status = "open"
                existing.violation = v
                existing.fixed_by = None
                existing.fixed_in_pass = None
            else:
                existing.violation = v

    def resolve_violations(
        self,
        node_id: str,
        remaining_rule_ids: set[str],
        *,
        fixed_by: str,
        pass_number: int,
        status: str = "fixed",
        remaining_violations: list[ViolationDict] | None = None,
        unassessed_rule_ids: frozenset[str] = frozenset(),
        deferred_sources: frozenset[str] = frozenset(),
    ) -> int:
        """Transition open violations when absent from a rescan.

        For the given node, any open ledger entry whose rule_id is
        **not** in ``remaining_rule_ids`` transitions to *status*. When rescan
        payloads are supplied, distinct argspec diagnostics resolve separately.
        Rules with incomplete assessment retain their open ledger entries.

        Use ``status="fixed"`` for deterministic transforms (auto-approved),
        ``status="pending_review"`` for deterministic transforms awaiting
        Gate 1 approval (interactive), and ``status="proposed"`` for AI
        transforms (pending human review).

        Args:
            node_id: Graph node whose ledger to update.
            remaining_rule_ids: Normalized rule IDs still present
                after the rescan.
            fixed_by: Attribution (``"deterministic"`` or ``"ai"``).
            pass_number: Convergence pass of the resolution.
            status: Target status (``"fixed"`` or ``"proposed"``).
            remaining_violations: Rescan payloads for distinguishing diagnostics
                with the same rule ID; None retains rule-level reconciliation.
            unassessed_rule_ids: Rules that could not assess every invocation
                context on this node, independent of visible findings.
            deferred_sources: Validator ``source`` values whose findings must
                remain open because that validator failed the rescan; ``"*"``
                defers every source.

        Returns:
            Number of violations transitioned.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        remaining_keys = {_violation_key(v) for v in remaining_violations} if remaining_violations is not None else None
        count = 0
        for record in node.violation_ledger.values():
            if record.status != "open":
                continue
            record_source = str(record.violation.get("source") or "")
            if deferred_sources and ("*" in deferred_sources or record_source in deferred_sources):
                continue
            rule_id = record.key[1]
            if rule_id in unassessed_rule_ids:
                continue
            if rule_id not in remaining_rule_ids or (
                len(record.key) == 3 and remaining_keys is not None and record.key not in remaining_keys
            ):
                record.status = status
                record.fixed_by = fixed_by
                record.fixed_in_pass = pass_number
                count += 1
        return count

    def abstain_violations(
        self,
        node_id: str,
        rule_ids: frozenset[str],
        *,
        reasons: dict[str, tuple[str, str]] | None = None,
    ) -> int:
        """Transition ``open`` violations to ``ai_abstained`` on a node.

        Called when the AI attempted violations on this node but could
        not produce a fix (returned ``None`` or ``AISkipped``).

        ``fixed_in_pass`` is intentionally **not** set because
        ``ai_abstained`` is not a resolution — the violation remains
        open for manual review.

        The ``remediation_resolution`` is stamped by
        :meth:`query_violations` at query time based on
        ``ViolationRecord.status`` — no dict mutation here.

        Args:
            node_id: Graph node whose violations to mark.
            rule_ids: Set of normalized rule IDs the AI abstained from.
            reasons: Optional mapping of ``normalized_rule_id`` to
                ``(reason, suggestion)`` from the AI provider.

        Returns:
            Number of violations transitioned to ``ai_abstained``.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        count = 0
        for record in node.violation_ledger.values():
            if record.status != "open":
                continue
            rule_id = record.key[1]
            if rule_id in rule_ids:
                record.status = "ai_abstained"
                if reasons is not None:
                    reason_pair = reasons.get(rule_id)
                    if reason_pair is not None:
                        record.ai_reason, record.ai_suggestion = reason_pair
                count += 1
        return count

    def _transition_violations(
        self,
        node_id: str,
        from_status: str,
        to_status: str,
        *,
        clear_attribution: bool = False,
    ) -> int:
        """Move a node's ledger entries from one status to another.

        Args:
            node_id: Graph node whose violations to transition.
            from_status: Only entries currently in this status move.
            to_status: Status to assign to matching entries.
            clear_attribution: When True, reset ``fixed_by`` and
                ``fixed_in_pass`` on transitioned entries (declines).

        Returns:
            Number of violations transitioned.
        """
        node = self.get_node(node_id)
        if node is None:
            return 0
        count = 0
        for record in node.violation_ledger.values():
            if record.status == from_status:
                record.status = to_status
                if clear_attribution:
                    record.fixed_by = None
                    record.fixed_in_pass = None
                count += 1
        return count

    def approve_pending_review(self, node_id: str) -> int:
        """Promote ``pending_review`` violations to ``fixed`` on a node.

        Called when the user approves a deterministic Gate 1 proposal.

        Args:
            node_id: Graph node whose pending reviews to approve.

        Returns:
            Number of violations promoted.
        """
        return self._transition_violations(node_id, "pending_review", "fixed")

    def decline_pending_review(self, node_id: str) -> int:
        """Transition ``pending_review`` violations to ``declined`` on a node.

        Called when the user rejects a deterministic Gate 1 proposal.

        Args:
            node_id: Graph node whose pending reviews to decline.

        Returns:
            Number of violations declined.
        """
        return self._transition_violations(node_id, "pending_review", "declined", clear_attribution=True)

    def approve_proposed(self, node_id: str) -> int:
        """Promote ``proposed`` violations to ``fixed`` on a node.

        Called when the user approves an AI proposal.

        Args:
            node_id: Graph node whose proposals to approve.

        Returns:
            Number of violations promoted.
        """
        return self._transition_violations(node_id, "proposed", "fixed")

    def decline_proposed(self, node_id: str) -> int:
        """Transition ``proposed`` violations to ``declined`` on a node.

        Called when the user rejects an AI proposal.  The node's YAML
        should already be rolled back via ``reject_node()`` before
        calling this.

        Args:
            node_id: Graph node whose proposals to decline.

        Returns:
            Number of violations declined.
        """
        return self._transition_violations(node_id, "proposed", "declined", clear_attribution=True)

    def decline_open_violations(self, violations: list[ViolationDict]) -> int:
        """Transition matching ``open`` ledger entries to sticky ``declined``.

        Used by AI escalation triage (Skip / not Included) so a Gate 2
        rescan cannot reopen skipped AI-candidates (ADR-062).

        Args:
            violations: Violation dicts identifying ledger rows (``path`` + rule).

        Returns:
            Number of violations declined.
        """
        count = 0
        for v in violations:
            node_id = str(v.get("path", ""))
            node = self.get_node(node_id)
            if node is None:
                continue
            key = _violation_key(v)
            record = node.violation_ledger.get(key)
            if record is not None and record.status == "open":
                record.status = "declined"
                record.fixed_by = None
                record.fixed_in_pass = None
                count += 1
        return count

    def query_violations(
        self,
        *,
        status: str | None = None,
        fixed_by: str | None = None,
    ) -> list[ViolationDict]:
        """Query violations across all nodes with optional filters.

        The ledger ``ViolationRecord.status`` is the single source of
        truth for resolution.  This method stamps
        ``remediation_resolution`` on returned dicts for statuses that
        have a deterministic mapping (``ai_abstained``, ``proposed``,
        ``declined``).  Downstream code should not re-derive resolution
        for these statuses.

        Args:
            status: Filter by status: ``"open"``, ``"fixed"``,
                ``"pending_review"``, ``"proposed"``, ``"declined"``, or
                ``"ai_abstained"`` (``None`` = all).
            fixed_by: Filter by attribution (``None`` = all).

        Returns:
            Flat list of ``ViolationDict`` from matching records.
        """
        _status_resolution: dict[str, RemediationResolution] = {
            "ai_abstained": RemediationResolution.AI_ABSTAINED,
            "proposed": RemediationResolution.AI_PROPOSED,
            "declined": RemediationResolution.USER_REJECTED,
        }
        # pending_review is deterministic Gate 1 only — do not map to AI_PROPOSED.

        result: list[ViolationDict] = []
        for node in self.nodes():
            for record in node.violation_ledger.values():
                if status is not None and record.status != status:
                    continue
                if fixed_by is not None and record.fixed_by != fixed_by:
                    continue
                vdict = dict(record.violation)
                mapped = _status_resolution.get(record.status)
                if mapped is not None and not (record.status == "proposed" and record.fixed_by == "deterministic"):
                    vdict["remediation_resolution"] = mapped
                if record.ai_reason:
                    vdict["ai_reason"] = record.ai_reason
                if record.ai_suggestion:
                    vdict["ai_suggestion"] = record.ai_suggestion
                result.append(vdict)
        return result

    # -- Approval tracking (ADR-044 Phase 3) --------------------------------

    def approve_pending(
        self,
        node_id: str | None = None,
        *,
        source_filter: str | None = None,
    ) -> int:
        """Approve pending progression entries.

        When ``node_id`` is given, only that node's entries are approved.
        When ``None``, entries across the entire graph are approved.

        When ``source_filter`` is set (e.g., ``"deterministic"``), only
        entries whose ``source`` matches the filter **or** whose
        ``source`` is empty (scan entries, initial state) are approved.
        This auto-approves Tier 1 transforms and their associated scan
        snapshots while leaving ``source="ai"`` entries pending.

        Since ``NodeState`` is frozen, each pending entry is replaced
        with a copy that has ``approved=True``.

        Args:
            node_id: Optional node to scope approval to.
            source_filter: When set, skip entries whose non-empty
                ``source`` differs from this value.

        Returns:
            Number of entries approved.
        """
        count = 0
        targets = [self.get_node(node_id)] if node_id else list(self.nodes())
        for node in targets:
            if node is None:
                continue
            for i, entry in enumerate(node.progression):
                if entry.approved:
                    continue
                if source_filter is not None and entry.source and entry.source != source_filter:
                    continue
                node.progression[i] = replace(entry, approved=True)
                count += 1
            if node.progression:
                last_approved = next(
                    (s for s in reversed(node.progression) if s.approved),
                    node.progression[-1],
                )
                node.state = last_approved
        return count

    def approve_node(self, node_id: str) -> bool:
        """Approve all pending entries for a specific node.

        Convenience wrapper around ``approve_pending`` scoped to one node.

        Args:
            node_id: Graph node identifier.

        Returns:
            True if any entries were approved.
        """
        approved = self.approve_pending(node_id) > 0
        # Always promote pending_review ledger rows (interactive Gate 1); do not
        # short-circuit on progression approvals or violations stay stuck.
        promoted = self.approve_pending_review(node_id) > 0
        return approved or promoted

    def reject_node(self, node_id: str) -> bool:
        """Reject unapproved entries and cascade forward.

        Finds the first unapproved progression entry (index *N*) and
        truncates the progression to entries ``0..N-1``.  The node's
        ``yaml_lines`` and typed fields are restored to the last
        approved state.

        When ``N == 0`` (no approved snapshots exist), the baseline
        entry is retained so the node always has at least one
        progression snapshot and ``node.state`` stays consistent.

        Args:
            node_id: Graph node identifier.

        Returns:
            True if any entries were removed.
        """
        node = self.get_node(node_id)
        if node is None:
            return False

        first_unapproved = next(
            (i for i, s in enumerate(node.progression) if not s.approved),
            None,
        )
        if first_unapproved is None:
            return self.decline_pending_review(node_id) > 0

        if first_unapproved == 0:
            restored = node.progression[0]
            restored_entries = [restored]
        else:
            restored_entries = node.progression[:first_unapproved]
            restored = restored_entries[-1]

        if not _restore_node_state(node, restored):
            return False

        self.decline_pending_review(node_id)
        node.progression[:] = restored_entries
        node.state = restored
        return True

    async def apply_transform(
        self,
        node_id: str,
        transform_fn: Callable[[_CommentedMap, ViolationDict], bool | Awaitable[bool]],
        violation: ViolationDict,
    ) -> bool:
        """Apply a node-level transform via an ephemeral CommentedMap.

        Parses ``node.yaml_lines`` into a ruamel ``CommentedMap``,
        invokes the transform, serializes the result back into
        ``node.yaml_lines``, and calls ``node.update_from_yaml()``
        to rebuild typed fields.  The node is marked dirty on success.

        Supports both sync and async transform functions.  Sync
        functions (deterministic transforms) are called directly;
        async functions (e.g. AI transforms) are awaited.

        Args:
            node_id: Graph node identifier.
            transform_fn: ``(CommentedMap, ViolationDict) -> bool``
                or ``async (CommentedMap, ViolationDict) -> bool``.
            violation: Violation dict passed to the transform.

        Returns:
            True if the transform modified the node.
        """
        from ruamel.yaml.comments import CommentedMap, CommentedSeq  # noqa: PLC0415

        from apme_engine.engine.yaml_utils import FormattedYAML  # noqa: PLC0415

        node = self.get_node(node_id)
        if node is None or not node.yaml_lines:
            return False

        frag_config = dict(FormattedYAML.default_config)
        frag_config["explicit_start"] = False
        yaml = FormattedYAML(
            typ="rt",
            pure=True,
            version=(1, 1),
            config=frag_config,  # type: ignore[arg-type]
        )
        try:
            data = yaml.load(node.yaml_lines)
        except Exception:  # noqa: BLE001
            data = None

        anchored_fallback = False
        task: CommentedMap | None = None
        wrapper_seq: CommentedSeq | None = None
        if isinstance(data, CommentedSeq) and len(data) == 1 and isinstance(data[0], CommentedMap):
            task = data[0]
            wrapper_seq = data
        elif isinstance(data, CommentedMap):
            task = data
        if task is None:
            sanitized_fragment = _sanitize_external_aliases(node.yaml_lines)
            if sanitized_fragment is None:
                return False
            try:
                data = yaml.load(sanitized_fragment.text)
            except Exception:  # noqa: BLE001
                return False
            if isinstance(data, CommentedSeq) and len(data) == 1 and isinstance(data[0], CommentedMap):
                task = data[0]
                wrapper_seq = data
            elif isinstance(data, CommentedMap):
                task = data
            if task is None:
                return False
            anchored_fallback = True

        anchored_keys = _anchored_top_level_keys(node.yaml_lines) if not anchored_fallback else frozenset()
        anchored_before = (
            {key: copy.deepcopy(task[key]) for key in anchored_keys if key in task} if anchored_keys else {}
        )
        before_task = copy.deepcopy(task) if anchored_fallback else None

        transform_violation = dict(violation)
        inherited_notify = False
        stack = [node_id]
        seen = {node_id}
        while stack and not inherited_notify:
            current = stack.pop()
            for src, _, data in self.g.in_edges(current, data=True):
                if data.get("edge_type") not in {
                    EdgeType.CONTAINS.value,
                    EdgeType.IMPORT.value,
                    EdgeType.INCLUDE.value,
                }:
                    continue
                if src in seen:
                    continue
                seen.add(src)
                ancestor = self.get_node(src)
                if ancestor is None:
                    continue
                if ancestor.node_type == NodeType.BLOCK and bool(ancestor.notify):
                    inherited_notify = True
                    break
                stack.append(src)
        if inherited_notify:
            transform_violation["_inherited_notify"] = True

        defaults_paths, defaults_overflow = _collect_defaults_paths(self, node_id)
        module_defaults_mode = defaults_overflow or any(
            _defaults_supply_mode(path, node.module) for path in defaults_paths if path
        )
        module_defaults_update_only = defaults_overflow or any(
            _defaults_supply_update_only(path, node.module) for path in defaults_paths if path
        )
        if module_defaults_mode:
            transform_violation["_module_defaults_mode"] = True
        if module_defaults_update_only:
            transform_violation["_module_defaults_update_only"] = True

        result = transform_fn(task, transform_violation)
        applied = await result if inspect.isawaitable(result) else result
        if not applied:
            return False

        if anchored_keys:
            for key in anchored_keys:
                if key not in anchored_before or key not in task:
                    return False
                if type(anchored_before[key]) is not type(task[key]) or anchored_before[key] != task[key]:
                    return False

        if before_task is not None:
            changes = _top_level_scalar_changes(before_task, task)
            if changes is None:
                return False
            new_text = _patch_top_level_scalars(node.yaml_lines, changes, yaml)
            if new_text is None:
                return False
            node.yaml_lines = new_text
            _apply_top_level_scalar_changes(node, changes)
            self._dirty_nodes.add(node_id)
            return True

        if wrapper_seq is not None:
            _preserve_named_anchors(wrapper_seq)
            new_text = yaml.dumps(wrapper_seq)
        else:
            _preserve_named_anchors(task)
            new_text = yaml.dumps(task)

        if node.indent_depth and _detect_indent(new_text) != node.indent_depth:
            new_text = _reindent(new_text, node.indent_depth)

        node.update_from_yaml(new_text)
        self._dirty_nodes.add(node_id)
        return True

    # -- Edge operations ----------------------------------------------------

    def add_edge(
        self,
        source_id: str,
        target_id: str,
        edge_type: EdgeType,
        *,
        conditional: bool = False,
        dynamic: bool = False,
        position: int = 0,
        when_expr: str | None = None,
        tags: list[str] | None = None,
    ) -> int:
        """Add a typed, directed edge between two nodes.

        Args:
            source_id: Tail node id.
            target_id: Head node id.
            edge_type: Relationship kind (import, contains, etc.).
            conditional: Whether the edge is conditional (e.g. ``when``).
            dynamic: Whether the target was resolved from a templated path.
            position: Ordering among sibling edges from the same source.
            when_expr: Serialized ``when`` expression when relevant.
            tags: Tags copied onto the edge for diagnostics.

        Returns:
            The parallel-edge key, for callers that annotate this edge only.
        """
        key: int = self.g.add_edge(
            source_id,
            target_id,
            edge_type=edge_type.value,
            conditional=conditional,
            dynamic=dynamic,
            position=position,
            when_expr=when_expr or "",
            tags=tags or [],
        )
        self._execution_successors_cache = None
        return key

    def edges_from(self, node_id: str, edge_type: EdgeType | None = None) -> list[tuple[str, dict[str, object]]]:
        """Return outgoing edges from a node as (target_id, attrs) pairs.

        Args:
            node_id: Source vertex id.
            edge_type: If set, filter to this edge type only.

        Returns:
            List of ``(target_id, attribute_dict)`` for outgoing edges.
        """
        result: list[tuple[str, dict[str, object]]] = []
        if node_id not in self.g:
            return result
        for _, target, data in self.g.out_edges(node_id, data=True):
            if edge_type is not None and data.get("edge_type") != edge_type.value:
                continue
            result.append((target, dict(data)))
        return result

    def has_edge_from(self, node_id: str, edge_type: EdgeType) -> bool:
        """Check if a node has any outgoing edge of the given type.

        More efficient than ``edges_from`` when only existence is needed,
        as it short-circuits on the first match without building a list
        or copying edge attribute dicts.

        Args:
            node_id: Source vertex id.
            edge_type: Edge type to check for.

        Returns:
            True if at least one matching outgoing edge exists.
        """
        if node_id not in self.g:
            return False
        ev = edge_type.value
        return any(data.get("edge_type") == ev for _, _, data in self.g.out_edges(node_id, data=True))

    def edges_to(self, node_id: str, edge_type: EdgeType | None = None) -> list[tuple[str, dict[str, object]]]:
        """Return incoming edges to a node as (source_id, attrs) pairs.

        Args:
            node_id: Target vertex id.
            edge_type: If set, filter to this edge type only.

        Returns:
            List of ``(source_id, attribute_dict)`` for incoming edges.
        """
        result: list[tuple[str, dict[str, object]]] = []
        if node_id not in self.g:
            return result
        for source, _, data in self.g.in_edges(node_id, data=True):
            if edge_type is not None and data.get("edge_type") != edge_type.value:
                continue
            result.append((source, dict(data)))
        return result

    def is_positional_edge(self, source_id: str, target_id: str, edge_type: object) -> bool:
        """Return whether an edge carries structural ancestry.

        CONTAINS, INCLUDE, and IMPORT edges are positional. A DEPENDENCY edge
        is positional only when it connects a PLAY or ROLE to a ROLE, which
        models statically declared roles without treating other dependencies
        as execution context.

        Args:
            source_id: Parent/source node ID.
            target_id: Child/target node ID.
            edge_type: Edge type value stored on the graph edge.

        Returns:
            True when the edge should participate in positional traversal.
        """
        if isinstance(edge_type, EdgeType):
            edge_value = edge_type.value
        elif isinstance(edge_type, str):
            edge_value = edge_type
        else:
            return False
        if edge_value in _POSITIONAL_EDGE_VALUES:
            return True
        if edge_value != EdgeType.DEPENDENCY.value:
            return False
        source_node = self.get_node(source_id)
        target_node = self.get_node(target_id)
        return (
            source_node is not None
            and source_node.node_type in {NodeType.PLAY, NodeType.ROLE}
            and target_node is not None
            and target_node.node_type == NodeType.ROLE
        )

    def edge_count(self) -> int:
        """Return the number of edges in the graph.

        Returns:
            Edge count of the backing ``MultiDiGraph``.
        """
        return int(self.g.number_of_edges())

    # -- Graph queries ------------------------------------------------------

    def ancestors(self, node_id: str) -> list[ContentNode]:
        """Return ancestor nodes (parent-first, root-last).

        Args:
            node_id: Node whose ``CONTAINS`` chain is walked upward.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        visited: set[str] = set()
        current = node_id
        while True:
            parents = [
                src
                for src, _, data in self.g.in_edges(current, data=True)
                if data.get("edge_type") == EdgeType.CONTAINS.value
            ]
            if not parents:
                break
            parent_id = parents[0]
            if parent_id in visited:
                break
            visited.add(parent_id)
            parent_node = self.get_node(parent_id)
            if parent_node is not None:
                result.append(parent_node)
            current = parent_id
        return result

    def play_scoped_node_ids(self, play_id: str) -> set[str]:
        """Return node IDs reachable through a play's tasks and static roles.

        Traverses ``CONTAINS``, ``INCLUDE``, and ``IMPORT`` edges starting
        from ``play_id`` and follows ``DEPENDENCY`` edges from plays or roles
        only when their targets are roles. Used to disambiguate shared task
        files and scope runtime producers from statically declared roles.

        Args:
            play_id: Play node whose scoped subtree is collected.

        Returns:
            ``play_id`` and all descendant node IDs in the play scope.
        """
        result: set[str] = set()
        seen: set[str] = set()
        stack = [play_id]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            result.add(current)
            for edge_type in (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT):
                for target, _attrs in self.edges_from(current, edge_type):
                    stack.append(target)
            current_node = self.get_node(current)
            if current_node is not None and current_node.node_type in {NodeType.PLAY, NodeType.ROLE}:
                for target, _attrs in self.edges_from(current, EdgeType.DEPENDENCY):
                    target_node = self.get_node(target)
                    if target_node is not None and target_node.node_type == NodeType.ROLE:
                        stack.append(target)
        return result

    def positional_ancestors(
        self,
        node_id: str,
        *,
        play_context_id: str | None = None,
        play_scope: set[str] | None = None,
    ) -> list[ContentNode]:
        """Return positional ancestor nodes from the closest parent outward.

        Like :meth:`ancestors`, walks parent-first toward the root, but also
        follows include/import links and static role dependencies so nested
        role tasks inherit play-level settings such as ``no_log``.

        When ``play_context_id`` is set, disambiguates shared included tasks
        by following only parents within that play's scoped subtree.

        Args:
            node_id: Node whose positional ancestor chain is walked upward.
            play_context_id: Optional play node id used to select the include
                path for shared task files.
            play_scope: Optional precomputed scope for ``play_context_id``.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        visited: set[str] = set()
        current = node_id
        if play_scope is None and play_context_id is not None:
            play_scope = self.play_scoped_node_ids(play_context_id)
        while True:
            parents = sorted(
                src
                for src, _, data in self.g.in_edges(current, data=True)
                if self.is_positional_edge(src, current, data.get("edge_type"))
            )
            if play_scope is not None:
                scoped_parents = [parent for parent in parents if parent in play_scope]
                if not scoped_parents:
                    break
                parents = scoped_parents
            if not parents:
                break
            parent_id = parents[0]
            if parent_id in visited:
                break
            visited.add(parent_id)
            parent_node = self.get_node(parent_id)
            if parent_node is not None:
                result.append(parent_node)
            current = parent_id
        return result

    def play_scoped_positional_ancestors(self, node_id: str, play_scope: set[str]) -> list[ContentNode]:
        """Return merged positional ancestors from all in-scope paths.

        Unlike :meth:`positional_ancestors`, follows every in-scope parent
        edge, including static role dependencies, instead of choosing the
        lexicographically first parent. Ancestors are ordered closest-first;
        same-depth parents are sorted by node id for deterministic conflict
        resolution.

        Args:
            node_id: Node whose in-scope ancestor chain is walked upward.
            play_scope: Precomputed play-scoped node IDs.

        Returns:
            Ancestor ``ContentNode`` instances from immediate parent toward root.
        """
        result: list[ContentNode] = []
        seen: set[str] = set()
        current_level = sorted(
            src
            for src, _, data in self.g.in_edges(node_id, data=True)
            if self.is_positional_edge(src, node_id, data.get("edge_type")) and src in play_scope
        )
        while current_level:
            next_level: list[str] = []
            for parent_id in current_level:
                if parent_id in seen:
                    continue
                seen.add(parent_id)
                parent_node = self.get_node(parent_id)
                if parent_node is not None:
                    result.append(parent_node)
                for src, _, data in self.g.in_edges(parent_id, data=True):
                    if (
                        self.is_positional_edge(src, parent_id, data.get("edge_type"))
                        and src in play_scope
                        and src not in seen
                    ):
                        next_level.append(src)
            current_level = sorted(set(next_level))
        return result

    def positional_ancestor_ids(self, node_id: str) -> set[str]:
        """Return positional ancestor node IDs, including static role parents.

        Unlike :meth:`ancestors`, this walks all positional parent edges
        (not only ``CONTAINS``), so included/imported task files and tasks in
        statically declared roles link back to the enclosing play.

        Args:
            node_id: Node whose positional ancestors are collected.

        Returns:
            Ancestor node IDs reachable through positional edges.
        """
        result: set[str] = set()
        seen: set[str] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            for src, _, data in self.g.in_edges(current, data=True):
                if not self.is_positional_edge(src, current, data.get("edge_type")):
                    continue
                if src in seen:
                    continue
                seen.add(src)
                result.add(src)
                stack.append(src)
        return result

    def children(self, node_id: str) -> list[ContentNode]:
        """Return direct children (nodes with CONTAINS edge from this node).

        Args:
            node_id: Parent node id.

        Returns:
            Child nodes sorted by ``line_start``.
        """
        result: list[ContentNode] = []
        for target, _attrs in self.edges_from(node_id, EdgeType.CONTAINS):
            child = self.get_node(target)
            if child is not None:
                result.append(child)
        result.sort(key=lambda n: n.line_start)
        return result

    def descendants(self, node_id: str) -> set[str]:
        """Return all descendant node IDs (transitive children via any edge).

        Args:
            node_id: Root of the descendant subgraph.

        Returns:
            All reachable node ids, or an empty set if ``node_id`` is absent.
        """
        if node_id not in self.g:
            return set()
        return cast(set[str], nx.descendants(self.g, node_id))

    def structural_descendants(self, node_id: str) -> set[str]:
        """Return descendant node IDs reachable via CONTAINS edges only.

        Unlike :meth:`descendants`, this traverses only structural
        (CONTAINS) edges, excluding DATA_FLOW, NOTIFY, INCLUDE, etc.

        Args:
            node_id: Root of the structural subtree.

        Returns:
            All structurally reachable node ids (excluding *node_id*
            itself), or an empty set if ``node_id`` is absent.
        """
        if node_id not in self.g:
            return set()
        result: set[str] = set()
        stack = [node_id]
        while stack:
            current = stack.pop()
            for target, _attrs in self.edges_from(current, EdgeType.CONTAINS):
                if target not in result:
                    result.add(target)
                    stack.append(target)
        return result

    def subgraph(self, root_id: str) -> ContentGraph:
        """Return a new ContentGraph containing root_id and all descendants.

        Args:
            root_id: Subgraph root; includes this node and its descendants.

        Returns:
            A new ``ContentGraph`` whose backing graph is an induced subgraph copy.
        """
        sub = ContentGraph()
        ids = self.descendants(root_id) | {root_id}
        sub.g = self.g.subgraph(ids).copy()
        return sub

    def topological_order(self) -> list[str]:
        """Return node IDs in topological order (parents before children).

        Returns:
            Topologically sorted ids, or arbitrary node order if the graph has cycles.
        """
        try:
            return list(nx.topological_sort(self.g))
        except nx.NetworkXUnfeasible:
            return list(self.g.nodes)

    def is_acyclic(self) -> bool:
        """Return whether the graph is a directed acyclic graph.

        Returns:
            ``True`` if no directed cycles exist.
        """
        return bool(nx.is_directed_acyclic_graph(self.g))

    # -- Execution-order view -----------------------------------------------

    def execution_edges(self) -> list[dict[str, str]]:
        """Compute the execution-order edge list for the graph.

        Positional edges (CONTAINS, INCLUDE, IMPORT) and static role
        dependency edges are treated as parent-to-child relationships for
        execution flow.
        This ensures ``import_playbook`` entries are threaded inline at
        their declared position alongside regular plays, and
        ``include_tasks``/``import_tasks`` targets appear as children of
        the including task node.

        Returns:
            List of ``{"source": src_id, "target": tgt_id}`` dicts
            representing execution flow transitions.  The list order
            is deterministic (parents sorted lexicographically) but is
            not itself a global topological ordering — each edge
            encodes a local flow dependency.
        """
        children_by_parent: dict[str, list[tuple[str, int, int]]] = {}

        # Rescue/always children are wired with both a CONTAINS edge and
        # a RESCUE/ALWAYS edge.  Collect those pairs so we can exclude
        # the CONTAINS edge from the mainline execution chain.
        rescue_always_pairs: set[tuple[str, str]] = set()
        for src, tgt, data in self.g.edges(data=True):
            if data.get("edge_type") in (EdgeType.RESCUE.value, EdgeType.ALWAYS.value):
                rescue_always_pairs.add((src, tgt))

        for src, tgt, data in self.g.edges(data=True):
            etype = data.get("edge_type", "")
            is_positional = self.is_positional_edge(src, tgt, etype)
            is_role_dependency = etype == EdgeType.DEPENDENCY.value and is_positional
            if is_positional or is_role_dependency:
                if etype == EdgeType.CONTAINS.value and (src, tgt) in rescue_always_pairs:
                    continue
                pos = data.get("position", 0)
                dependency_priority = 0 if is_role_dependency else 1
                children_by_parent.setdefault(src, []).append((tgt, pos, dependency_priority))

        for children in children_by_parent.values():
            children.sort(key=lambda t: (t[1], t[2]))

        def last_exit(node_id: str, visited: set[str] | None = None) -> str:
            if visited is None:
                visited = set()
            if node_id in visited:
                return node_id
            visited.add(node_id)
            ch = children_by_parent.get(node_id)
            if not ch:
                return node_id
            return last_exit(ch[-1][0], visited)

        edges: list[dict[str, str]] = []

        for parent_id in sorted(children_by_parent):
            children = children_by_parent[parent_id]
            if not children:
                continue
            edges.append({"source": parent_id, "target": children[0][0]})
            for i in range(len(children) - 1):
                exit_node = last_exit(children[i][0])
                edges.append({"source": exit_node, "target": children[i + 1][0]})

        return edges

    def execution_successors(self) -> dict[str, set[str]]:
        """Return cached execution-order successors, including block branches.

        The graph's positional execution edges describe mainline ordering.
        This method adds transitions into rescue/always sections and from
        their final tasks to tasks following the enclosing block. Static role
        dependency edges are already included in :meth:`execution_edges`.

        Returns:
            A mapping from each node ID to its possible next execution nodes.
        """
        if self._execution_successors_cache is not None:
            return self._execution_successors_cache

        successors: dict[str, set[str]] = {}
        for edge in self.execution_edges():
            successors.setdefault(edge["source"], set()).add(edge["target"])

        positional_edges = (EdgeType.CONTAINS, EdgeType.INCLUDE, EdgeType.IMPORT)

        def positional_descendants(roots: list[str]) -> set[str]:
            descendants: set[str] = set()
            pending = list(roots)
            while pending:
                current_id = pending.pop()
                if current_id in descendants:
                    continue
                descendants.add(current_id)
                for edge_type in positional_edges:
                    pending.extend(child_id for child_id, _attrs in self.edges_from(current_id, edge_type))
            return descendants

        def positional_leaves(node_ids: set[str]) -> set[str]:
            return {
                node_id
                for node_id in node_ids
                if not any(
                    child_id in node_ids
                    for edge_type in positional_edges
                    for child_id, _attrs in self.edges_from(node_id, edge_type)
                )
            }

        for parent in self.nodes():
            parent_id = parent.node_id
            rescue_children = sorted(
                self.edges_from(parent_id, EdgeType.RESCUE),
                key=lambda item: (item[1].get("position", 0), item[0]),
            )
            always_children = sorted(
                self.edges_from(parent_id, EdgeType.ALWAYS),
                key=lambda item: (item[1].get("position", 0), item[0]),
            )
            if not rescue_children and not always_children:
                continue

            branch_child_ids = {
                child_id
                for branch_type in (EdgeType.RESCUE, EdgeType.ALWAYS)
                for child_id, _attrs in self.edges_from(parent_id, branch_type)
            }
            mainline_children = [
                child_id
                for child_id, _attrs in self.edges_from(parent_id, EdgeType.CONTAINS)
                if child_id not in branch_child_ids
            ]
            mainline_nodes = positional_descendants(mainline_children)
            rescue_nodes = positional_descendants([child_id for child_id, _attrs in rescue_children])

            if rescue_children:
                rescue_first = rescue_children[0][0]
                for source_id in mainline_nodes or {parent_id}:
                    if source_id != rescue_first:
                        successors.setdefault(source_id, set()).add(rescue_first)
                for (previous_id, _), (next_id, _) in zip(rescue_children, rescue_children[1:], strict=False):
                    for source_id in positional_leaves(positional_descendants([previous_id])):
                        successors.setdefault(source_id, set()).add(next_id)

            if always_children:
                always_first = always_children[0][0]
                for source_id in mainline_nodes | rescue_nodes or {parent_id}:
                    if source_id != always_first:
                        successors.setdefault(source_id, set()).add(always_first)
                for (previous_id, _), (next_id, _) in zip(always_children, always_children[1:], strict=False):
                    for source_id in positional_leaves(positional_descendants([previous_id])):
                        successors.setdefault(source_id, set()).add(next_id)

            block_scope = positional_descendants([parent_id])
            following_nodes = {
                target_id
                for source_id in block_scope
                for target_id in successors.get(source_id, set())
                if target_id not in block_scope
            }
            final_children = always_children or rescue_children
            if following_nodes and final_children:
                final_scope = positional_descendants([final_children[-1][0]])
                for exit_id in positional_leaves(final_scope):
                    successors.setdefault(exit_id, set()).update(following_nodes)

        self._execution_successors_cache = successors
        return successors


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
)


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


# ---------------------------------------------------------------------------
# Shared utilities used by both ContentNode and GraphBuilder
# ---------------------------------------------------------------------------


def _as_str_list(v: object) -> list[str]:
    """Coerce a value to a list of strings.

    Args:
        v: Scalar, list, or ``None`` (e.g. YAML ``tags`` / ``notify``).

    Returns:
        List of string values; empty list for ``None``.
    """
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        return [str(x) for x in v]
    return []


# ---------------------------------------------------------------------------
# YAML field extraction for update_from_yaml (ADR-044 Phase 3)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# YAML field extraction for update_from_yaml (ADR-044 Phase 3)
# ---------------------------------------------------------------------------

_TASK_META_KEYS = frozenset(
    {
        "name",
        "when",
        "changed_when",
        "failed_when",
        "register",
        "notify",
        "listen",
        "become",
        "become_user",
        "become_method",
        "become_flags",
        "delegate_to",
        "run_once",
        "connection",
        "ignore_errors",
        "ignore_unreachable",
        "no_log",
        "tags",
        "environment",
        "vars",
        "args",
        "loop",
        "loop_control",
        "with_items",
        "with_dict",
        "with_fileglob",
        "with_subelements",
        "with_sequence",
        "with_nested",
        "with_first_found",
        "block",
        "rescue",
        "always",
        "any_errors_fatal",
        "max_fail_percentage",
        "check_mode",
        "diff",
        "throttle",
        "timeout",
        "retries",
        "delay",
        "until",
        "debugger",
        "module_defaults",
        "collections",
        "action",
        "local_action",
    }
)


class _YamlDumper(Protocol):
    """Minimal serializer interface used for rendering scalar YAML values."""

    def dumps(self, data: YAMLValue) -> str:
        """Serialize a YAML value to text.

        Args:
            data: YAML value to serialize.

        Returns:
            Serialized YAML string.
        """
        ...


_SCALAR_CHANGE_KEYS = frozenset(
    {
        "name",
        "when",
        "become",
        "become_user",
        "become_method",
        "become_flags",
        "register",
        "no_log",
        "ignore_errors",
        "changed_when",
        "failed_when",
        "delegate_to",
    }
)

_BECOME_KEYS = frozenset({"become", "become_user", "become_method", "become_flags"})

_EXTERNAL_ALIAS_PLACEHOLDER = "__apme_external_alias__"


@dataclass(frozen=True)
class _SanitizedFragment:
    """Sanitized YAML fragment and provenance for external aliases and merges.

    Attributes:
        text: YAML text with external aliases and merges replaced by
            parseable placeholders.
        external_merge_paths: Mapping paths that contained a merge key
            resolving to an external anchor. Paths are relative to the
            fragment's top-level task mapping.
        value_aliases: External value aliases keyed by their relative path.
        merge_aliases: External merge aliases keyed by the mapping path
            containing the merge key.
    """

    text: str
    external_merge_paths: frozenset[tuple[str | int, ...]] = frozenset()
    value_aliases: Mapping[tuple[str | int, ...], str] = field(default_factory=dict)
    merge_aliases: Mapping[tuple[str | int, ...], tuple[str, ...]] = field(default_factory=dict)


@dataclass
class _AliasPathFrame:
    """Parser state for resolving an external alias path.

    Attributes:
        kind: Container kind, ``"map"`` or ``"seq"``.
        path: Path of this container relative to the parsed root.
        expecting_key: Whether a mapping frame expects its next key.
        pending_key: Mapping key awaiting its value.
        next_index: Next sequence item index.
        merge_path: Mapping path for a merge-value sequence, if any.
        is_merge_sequence: Whether this sequence is a ``<<`` merge value.
    """

    kind: str
    path: tuple[str | int, ...]
    expecting_key: bool = True
    pending_key: str | None = None
    next_index: int = 0
    merge_path: tuple[str | int, ...] | None = None
    is_merge_sequence: bool = False


def _task_relative_path(path: tuple[str | int, ...]) -> tuple[str | int, ...]:
    """Strip a root list wrapper index from a parsed task path.

    Args:
        path: Parsed YAML path.

    Returns:
        Path relative to the task mapping.
    """
    return path[1:] if path and isinstance(path[0], int) else path


def _external_alias_sources(
    yaml_text: str,
    internal_anchors: set[str],
) -> tuple[dict[tuple[str | int, ...], str], dict[tuple[str | int, ...], tuple[str, ...]]]:
    """Map external alias occurrences to their paths in a task fragment.

    Args:
        yaml_text: Raw YAML task fragment.
        internal_anchors: Anchor names defined within the fragment.

    Returns:
        Tuple of value-alias paths and merge-alias mapping paths.
    """
    from ruamel.yaml.events import (  # noqa: PLC0415
        AliasEvent,
        MappingEndEvent,
        MappingStartEvent,
        ScalarEvent,
        SequenceEndEvent,
        SequenceStartEvent,
    )
    from ruamel.yaml.main import YAML  # noqa: PLC0415

    value_aliases: dict[tuple[str | int, ...], str] = {}
    merge_aliases: dict[tuple[str | int, ...], list[str]] = {}
    frames: list[_AliasPathFrame] = []
    try:
        events = YAML(typ="rt", pure=True).parse(yaml_text)
        for event in events:
            if isinstance(event, MappingStartEvent | SequenceStartEvent):
                is_mapping = isinstance(event, MappingStartEvent)
                child_path: tuple[str | int, ...]
                merge_path: tuple[str | int, ...] | None = None
                if not frames:
                    child_path = ()
                else:
                    parent = frames[-1]
                    if parent.kind == "map":
                        if parent.expecting_key:
                            child_path = (*parent.path, "__key__")
                        else:
                            key = parent.pending_key or ""
                            child_path = (*parent.path, key)
                            parent.expecting_key = True
                            parent.pending_key = None
                            if key == "<<":
                                merge_path = parent.path
                    else:
                        child_path = (*parent.path, parent.next_index)
                        parent.next_index += 1
                        merge_path = parent.merge_path
                is_merge_sequence = not is_mapping and merge_path is not None
                frames.append(
                    _AliasPathFrame(
                        kind="map" if is_mapping else "seq",
                        path=child_path,
                        merge_path=merge_path if is_merge_sequence else None,
                        is_merge_sequence=is_merge_sequence,
                    )
                )
            elif isinstance(event, MappingEndEvent | SequenceEndEvent):
                if frames:
                    frames.pop()
            elif isinstance(event, ScalarEvent):
                if not frames:
                    continue
                frame = frames[-1]
                if frame.kind == "map":
                    if frame.expecting_key:
                        frame.pending_key = str(event.value)
                        frame.expecting_key = False
                    else:
                        frame.expecting_key = True
                        frame.pending_key = None
                else:
                    frame.next_index += 1
            elif isinstance(event, AliasEvent):
                if not frames:
                    continue
                frame = frames[-1]
                anchor = str(event.anchor)
                if frame.kind == "map":
                    if frame.expecting_key:
                        frame.pending_key = f"*{anchor}"
                        frame.expecting_key = False
                        continue
                    key = frame.pending_key or ""
                    frame.expecting_key = True
                    frame.pending_key = None
                    if anchor in internal_anchors:
                        continue
                    if key == "<<":
                        path = _task_relative_path(frame.path)
                        merge_aliases.setdefault(path, []).append(anchor)
                    else:
                        value_aliases[_task_relative_path((*frame.path, key))] = anchor
                else:
                    index = frame.next_index
                    frame.next_index += 1
                    if anchor in internal_anchors:
                        continue
                    if frame.is_merge_sequence and frame.merge_path is not None:
                        path = _task_relative_path(frame.merge_path)
                        merge_aliases.setdefault(path, []).append(anchor)
                    else:
                        value_aliases[_task_relative_path((*frame.path, index))] = anchor
    except Exception:  # noqa: BLE001
        return {}, {}
    return value_aliases, {path: tuple(names) for path, names in merge_aliases.items()}


def _contains_external_alias_placeholder(value: object) -> bool:
    """Return True when a parsed YAML value embeds an external-alias placeholder.

    Args:
        value: Parsed YAML value to inspect.

    Returns:
        True when the value or any nested element is a sanitization
        placeholder for an alias defined outside the fragment.
    """
    if value == _EXTERNAL_ALIAS_PLACEHOLDER:
        return True
    if isinstance(value, dict):
        return any(
            _contains_external_alias_placeholder(key) or _contains_external_alias_placeholder(item)
            for key, item in value.items()
        )
    if isinstance(value, list | tuple):
        return any(_contains_external_alias_placeholder(item) for item in value)
    return False


def _external_merge_paths(sanitized_text: str) -> frozenset[tuple[str | int, ...]]:
    """Return mapping paths that retain an external merge placeholder.

    Args:
        sanitized_text: YAML text produced by replacing external merge
            aliases with empty mappings.

    Returns:
        Mapping paths containing a ``<<`` key whose value is an empty
        mapping placeholder.
    """
    import yaml  # noqa: PLC0415

    try:
        root = yaml.compose(sanitized_text, Loader=yaml.SafeLoader)
    except Exception:  # noqa: BLE001
        return frozenset()
    if root is None:
        return frozenset()
    if isinstance(root, yaml.SequenceNode) and len(root.value) == 1 and isinstance(root.value[0], yaml.MappingNode):
        root = root.value[0]

    paths: set[tuple[str | int, ...]] = set()

    def walk(node: object, path: tuple[str | int, ...]) -> None:
        if isinstance(node, yaml.MappingNode):
            for key_node, value_node in node.value:
                if (
                    isinstance(key_node, yaml.ScalarNode)
                    and key_node.value == "<<"
                    and isinstance(value_node, yaml.MappingNode)
                    and not value_node.value
                ):
                    paths.add(path)
                    continue
                if isinstance(key_node, yaml.ScalarNode):
                    walk(value_node, (*path, str(key_node.value)))
        elif isinstance(node, yaml.SequenceNode):
            for idx, item in enumerate(node.value):
                walk(item, (*path, idx))

    walk(root, ())
    return frozenset(paths)


def _sanitize_external_aliases(yaml_text: str) -> _SanitizedFragment | None:
    """Replace aliases whose anchors are outside this fragment.

    Task fragments extracted from a larger YAML document can reference
    anchors defined in the surrounding play or playbook.  Such fragments
    cannot be parsed standalone.  Replace undefined alias tokens with
    parseable placeholders so a transform can inspect the mapping; callers
    that need to write text back must preserve the original fragment.

    Args:
        yaml_text: Raw YAML fragment.

    Returns:
        Sanitized fragment and merge provenance, or ``None`` if there are
        no external aliases or the fragment cannot be scanned.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AliasToken,
        AnchorToken,
        FlowEntryToken,
        FlowMappingStartToken,
        FlowSequenceStartToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return None

    anchors = {token.value for token in tokens if isinstance(token, AnchorToken)}
    replacements: list[tuple[int, int, str]] = []
    for idx, token in enumerate(tokens):
        if not isinstance(token, AliasToken) or token.value in anchors:
            continue
        prev_idx = idx - 1
        while prev_idx >= 0 and isinstance(
            tokens[prev_idx],
            (AliasToken, FlowSequenceStartToken, FlowMappingStartToken, FlowEntryToken),
        ):
            prev_idx -= 1
        is_merge_value = (
            prev_idx >= 1
            and isinstance(tokens[prev_idx], ValueToken)
            and isinstance(tokens[prev_idx - 1], ScalarToken)
            and tokens[prev_idx - 1].value == "<<"
        )
        placeholder = "{}" if is_merge_value else _EXTERNAL_ALIAS_PLACEHOLDER
        start = token.start_mark.index
        end = token.end_mark.index
        if start is None or end is None:
            return None
        replacements.append((start, end, placeholder))

    if not replacements:
        return None
    sanitized = yaml_text
    for start, end, placeholder in sorted(replacements, reverse=True):
        sanitized = sanitized[:start] + placeholder + sanitized[end:]
    value_aliases, merge_aliases = _external_alias_sources(yaml_text, anchors)
    return _SanitizedFragment(
        text=sanitized,
        external_merge_paths=_external_merge_paths(sanitized),
        value_aliases=value_aliases,
        merge_aliases=merge_aliases,
    )


def _top_level_external_alias_names(yaml_text: str) -> dict[str, str]:
    """Return top-level mapping keys whose value is an external YAML alias.

    Args:
        yaml_text: Raw YAML fragment to inspect.

    Returns:
        Mapping of top-level key to authored alias name for aliases whose
        anchors are defined outside the fragment. Empty when scanning fails.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AliasToken,
        AnchorToken,
        BlockMappingStartToken,
        FlowMappingEndToken,
        FlowMappingStartToken,
        FlowSequenceEndToken,
        FlowSequenceStartToken,
        KeyToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return {}
    internal_anchors = {token.value for token in tokens if isinstance(token, AnchorToken)}
    mapping_start = next(
        (token for token in tokens if isinstance(token, BlockMappingStartToken)),
        None,
    )
    if mapping_start is None or mapping_start.start_mark.column is None:
        return {}
    mapping_indent = mapping_start.start_mark.column

    aliases: dict[str, str] = {}
    flow_depth = 0
    for idx, token in enumerate(tokens):
        if isinstance(token, (FlowMappingStartToken, FlowSequenceStartToken)):
            flow_depth += 1
        elif isinstance(token, (FlowMappingEndToken, FlowSequenceEndToken)):
            flow_depth = max(flow_depth - 1, 0)
        if not isinstance(token, KeyToken) or flow_depth or token.start_mark.column != mapping_indent:
            continue
        if idx + 3 >= len(tokens):
            continue
        key_token = tokens[idx + 1]
        sep_token = tokens[idx + 2]
        value_token = tokens[idx + 3]
        if not (
            isinstance(key_token, ScalarToken)
            and isinstance(sep_token, ValueToken)
            and isinstance(value_token, AliasToken)
        ):
            continue
        if value_token.value in internal_anchors:
            continue
        aliases[str(key_token.value)] = str(value_token.value)
    return aliases


def _top_level_scalar_changes(
    before: Mapping[str, object],
    after: Mapping[str, object],
) -> dict[str, object] | None:
    """Return added or updated top-level scalar keys.

    Only top-level scalar edits can be spliced into raw text without
    re-serializing the fragment and damaging anchors or merge keys.

    Args:
        before: Mapping snapshot before the transform.
        after: Mapping snapshot after the transform.

    Returns:
        Mapping of changed top-level scalar keys, or ``None`` when the
        transform made a change this fallback cannot represent safely.
    """
    if any(key not in after for key in before):
        return None
    changes: dict[str, object] = {}
    for key, new_value in after.items():
        if key in before and type(before[key]) is type(new_value) and before[key] == new_value:
            continue
        if not isinstance(key, str) or isinstance(new_value, dict | list):
            return None
        if key not in _SCALAR_CHANGE_KEYS:
            return None
        changes[key] = new_value
    return changes or None


def _anchored_top_level_keys(yaml_text: str) -> frozenset[str]:
    """Return top-level mapping keys whose values carry YAML anchors.

    Args:
        yaml_text: YAML fragment to inspect.

    Returns:
        Keys whose top-level values define an anchor, or an empty set when
        the fragment cannot be composed.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode  # noqa: PLC0415

    try:
        root = YAML(typ="rt", pure=True).compose(yaml_text)
    except Exception:  # noqa: BLE001
        return frozenset()
    if root is None:
        return frozenset()
    if isinstance(root, SequenceNode):
        if len(root.value) != 1:
            return frozenset()
        root = root.value[0]
    if not isinstance(root, MappingNode):
        return frozenset()

    anchored: set[str] = set()
    for key_node, value_node in root.value:
        if isinstance(key_node, ScalarNode) and getattr(value_node, "anchor", None):
            anchored.add(str(key_node.value))
    return frozenset(anchored)


def _preserve_named_anchors(value: object) -> None:
    """Mark named anchors in a parsed YAML tree to survive serialization.

    The ruamel round-trip constructor does not set ``always_dump`` on named
    mapping and sequence anchors. Without it, dumping a task fragment can
    drop a nested anchor whose matching alias is referenced elsewhere in
    the playbook.

    Args:
        value: Parsed YAML value (mapping, sequence, or scalar) to walk.
    """
    if isinstance(value, dict):
        items = list(value.items())
        for key, item in items:
            _preserve_named_anchors(key)
            _preserve_named_anchors(item)
    elif isinstance(value, list):
        for item in value:
            _preserve_named_anchors(item)
    else:
        return

    anchor = getattr(value, "anchor", None)
    anchor_name = getattr(anchor, "value", None)
    if anchor_name is not None and hasattr(value, "yaml_set_anchor"):
        value.yaml_set_anchor(str(anchor_name), always_dump=True)


def _patch_top_level_scalars(yaml_text: str, changes: dict[str, object], yaml: _YamlDumper) -> str | None:
    """Splice top-level scalar key edits into raw YAML text.

    Uses the task mapping's token positions to derive its actual
    indentation. Flow-style task mappings and replacements of anchored or
    multiline values are refused because they cannot be spliced into raw
    text without changing YAML semantics.

    Args:
        yaml_text: Original raw fragment, preserving anchors and comments.
        changes: Top-level scalar changes to apply.
        yaml: Configured ``FormattedYAML`` serializer used to render values.

    Returns:
        Updated fragment, or ``None`` if any change cannot be represented.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AnchorToken,
        BlockMappingStartToken,
        FlowMappingEndToken,
        FlowMappingStartToken,
        FlowSequenceEndToken,
        FlowSequenceStartToken,
        KeyToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return None

    mapping_start = next(
        (token for token in tokens if isinstance(token, (BlockMappingStartToken, FlowMappingStartToken))),
        None,
    )
    if not isinstance(mapping_start, BlockMappingStartToken):
        return None
    mapping_indent = mapping_start.start_mark.column
    if mapping_indent is None:
        return None

    key_entries: dict[str, list[tuple[int, bool]]] = {}
    anchor_lines: set[int] = set()
    flow_depth = 0
    for idx, token in enumerate(tokens):
        if isinstance(token, (FlowMappingStartToken, FlowSequenceStartToken)):
            flow_depth += 1
        elif isinstance(token, (FlowMappingEndToken, FlowSequenceEndToken)):
            flow_depth = max(flow_depth - 1, 0)
        if isinstance(token, AnchorToken) and token.start_mark.line is not None:
            anchor_lines.add(token.start_mark.line)
        if not isinstance(token, KeyToken) or flow_depth or token.start_mark.column != mapping_indent:
            continue
        if idx + 1 >= len(tokens) or not isinstance(tokens[idx + 1], ScalarToken):
            continue
        key_line = token.start_mark.line
        if key_line is None:
            continue
        single_line = (
            idx + 3 < len(tokens)
            and isinstance(tokens[idx + 2], ValueToken)
            and isinstance(tokens[idx + 3], ScalarToken)
            and tokens[idx + 3].start_mark.line == key_line
            and tokens[idx + 3].end_mark.line == key_line
        )
        key_entries.setdefault(str(tokens[idx + 1].value), []).append((key_line, single_line))

    lines = yaml_text.splitlines(keepends=True)

    rendered: list[tuple[str, str]] = []
    for key, value in changes.items():
        dumped = yaml.dumps({key: cast(YAMLValue, value)})
        if not dumped.endswith("\n") or "\n" in dumped[:-1]:
            return None
        rendered.append((key, dumped[:-1]))

    for key, line_text in rendered:
        matches = key_entries.get(key, [])
        if len(matches) > 1 or any(line in anchor_lines or not single_line for line, single_line in matches):
            return None
        if matches:
            line_idx = matches[0][0]
            if line_idx < 0 or line_idx >= len(lines):
                return None
            original_line = lines[line_idx]
            if original_line.endswith("\r\n"):
                newline = "\r\n"
            elif original_line.endswith("\n"):
                newline = "\n"
            else:
                newline = ""
            lines[line_idx] = original_line[:mapping_indent] + line_text + newline
        else:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += "\n"
            lines.append(" " * mapping_indent + line_text + "\n")

    new_text = "".join(lines)
    sanitized = _sanitize_external_aliases(new_text)
    parsed = _parse_yaml_for_update(new_text if sanitized is None else sanitized.text)
    if parsed is None:
        return None
    return new_text


def _apply_top_level_scalar_changes(node: ContentNode, changes: dict[str, object]) -> None:
    """Update ContentNode typed fields for patched top-level scalar keys.

    Args:
        node: Node whose fragment was edited.
        changes: Applied top-level scalar key changes.
    """
    options = dict(node.options)
    for key, value in changes.items():
        if key == "name":
            node.name = value if isinstance(value, str) else None
        elif key == "when":
            node.when_expr = value if isinstance(value, str) else None
        elif key in {"become", "become_user", "become_method", "become_flags"}:
            become = dict(node.become or {})
            if value is None:
                become.pop(key, None)
            else:
                become[key] = cast(YAMLValue, value)
            node.become = become if become else None
        elif key == "register":
            node.register = value if isinstance(value, str) else None
        elif key == "no_log":
            node.no_log = value if isinstance(value, bool) else None
        elif key == "ignore_errors":
            node.ignore_errors = value if isinstance(value, bool) else None
        elif key == "changed_when":
            node.changed_when = cast(YAMLValue, value)
        elif key == "failed_when":
            node.failed_when = cast(YAMLValue, value)
        elif key == "delegate_to":
            node.delegate_to = value if isinstance(value, str) else None
        if key != "name":
            options[key] = cast(YAMLValue, value)
    node.options = options


def _parse_yaml_for_update(yaml_text: str) -> dict[str, object] | None:
    """Parse a YAML text fragment into a plain dict for field extraction.

    Uses ``yaml.safe_load`` (not ruamel) since we only need values,
    not round-trip fidelity.  Returns ``None`` on parse failure.

    Args:
        yaml_text: Raw YAML string (typically a single task mapping).

    Returns:
        Parsed dict, or ``None`` if the text is unparseable.
    """
    import yaml  # noqa: PLC0415

    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return None

    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        return cast(dict[str, object], data[0])
    if isinstance(data, dict):
        return cast(dict[str, object], data)
    return None


_MISSING_VALUE = object()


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
    for key in parsed:
        if key not in _TASK_META_KEYS:
            module_key = str(key)
            break

    if module_key is not None:
        previous_module = node.module
        previous_module_options = node.module_options
        node.module = module_key
        raw_opts = parsed.get(module_key)
        if isinstance(raw_opts, dict):
            node.module_options = cast(YAMLDict, raw_opts)
        elif raw_opts is not None:
            node.module_options = cast(YAMLDict, {"_raw": raw_opts})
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
