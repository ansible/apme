"""Engine data models: load metadata, objects, annotations, and hierarchy metadata."""

from __future__ import annotations

import builtins
import contextlib
import json
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, cast

import jsonpickle
from rapidfuzz.distance import Levenshtein
from ruamel.yaml.scalarstring import DoubleQuotedScalarString


def _plain_table(headers: list[str], rows: list[list[str]]) -> str:
    """Column-aligned plain text table (no ANSI, no external deps).

    Args:
        headers: Column header strings.
        rows: Row data as lists of cell strings.

    Returns:
        Formatted multi-line table string.
    """
    num_cols = len(headers)
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if i < num_cols:
                widths[i] = max(widths[i], len(cell))
    lines = ["  ".join(h.ljust(widths[i]) for i, h in enumerate(headers))]
    lines.append("  ".join("-" * w for w in widths))
    for row in rows:
        cells = [(row[i] if i < len(row) else "").ljust(widths[i]) for i in range(num_cols)]
        lines.append("  ".join(cells))
    return "\n".join(lines)


plain_table = _plain_table


# ADR-059: Shared types now live in apme_engine.graph.types.
# Re-exported here so all existing consumers continue to work.
# Explicit ``as X`` form makes mypy treat these as public re-exports.
from apme_engine.graph.types import RemediationClass as RemediationClass  # noqa: E402
from apme_engine.graph.types import RemediationResolution as RemediationResolution  # noqa: E402
from apme_engine.graph.types import RuleScope as RuleScope  # noqa: E402
from apme_engine.graph.types import ViolationDict as ViolationDict  # noqa: E402
from apme_engine.graph.types import YAMLDict as YAMLDict  # noqa: E402
from apme_engine.graph.types import YAMLList as YAMLList  # noqa: E402
from apme_engine.graph.types import YAMLScalar as YAMLScalar  # noqa: E402
from apme_engine.graph.types import YAMLValue as YAMLValue  # noqa: E402

from . import yaml as ariyaml  # noqa: E402
from .finder import (  # noqa: E402
    identify_lines_with_jsonpath,
)
from .keyutil import (  # noqa: E402
    set_call_object_key,
    set_collection_key,
    set_file_key,
    set_module_key,
    set_play_key,
    set_playbook_key,
    set_role_key,
    set_task_key,
    set_taskfile_key,
)
from .utils import (  # noqa: E402
    parse_bool,
    recursive_copy_dict,
)


class PlaybookFormatError(Exception):
    """Raised when playbook structure or format is invalid."""


class TaskFormatError(Exception):
    """Raised when task structure or format is invalid."""


class JSONSerializable:
    """Mixin for classes that can serialize to and from JSON via jsonpickle."""

    def dump(self) -> str:
        """Return JSON string representation.

        Returns:
            JSON string from to_json().

        """
        return self.to_json()

    def to_json(self) -> str:
        """Serialize this instance to a JSON string.

        Returns:
            JSON-encoded string via jsonpickle.

        """
        return str(jsonpickle.encode(self, make_refs=False))

    @classmethod
    def from_json(cls: type[JSONSerializable], json_str: str) -> JSONSerializable:
        """Deserialize an instance from a JSON string.

        Args:
            json_str: JSON-encoded string from to_json().

        Returns:
            New instance populated from the JSON.

        """
        instance = cls()
        loaded: object = jsonpickle.decode(json_str)
        if hasattr(loaded, "__dict__"):
            instance.__dict__.update(loaded.__dict__)
        return instance


class Resolver(Protocol):
    """Protocol for objects that apply resolution to Resolvable targets."""

    def apply(self, target: Resolvable) -> None:
        """Apply resolution to a single Resolvable target.

        Args:
            target: The Resolvable to resolve.

        """
        ...


class Resolvable:
    """Mixin for objects that can be resolved by a Resolver (e.g. resolve keys, refs)."""

    def resolve(self, resolver: Resolver) -> None:
        """Apply resolver to this instance and recursively to resolver_targets.

        Args:
            resolver: Resolver with an apply() method.

        Raises:
            ValueError: If resolver has no apply() method or apply is not callable.

        """
        if not hasattr(resolver, "apply"):
            raise ValueError("this resolver does not have apply() method")
        if not callable(resolver.apply):
            raise ValueError("resolver.apply is not callable")

        # apply resolver for this instance
        resolver.apply(self)

        # call resolve() for children recursively
        targets = self.resolver_targets
        if targets is None:
            return
        for t in targets:
            if isinstance(t, str):
                continue
            t.resolve(resolver)

        # apply resolver again here
        # because some attributes was not set at first
        resolver.apply(self)
        return

    @property
    def resolver_targets(self) -> list[Resolvable | str] | None:
        """Return child Resolvable objects; str entries are skipped.

        Returns:
            List of child Resolvable instances, or None.

        Raises:
            NotImplementedError: Subclasses must implement this property.

        """
        raise NotImplementedError


class LoadType:
    """Constants for load target types (project, collection, role, playbook, taskfile).

    Attributes:
        PROJECT: Project load type.
        COLLECTION: Collection load type.
        ROLE: Role load type.
        PLAYBOOK: Playbook load type.
        TASKFILE: Taskfile load type.
        UNKNOWN: Unknown load type.
    """

    PROJECT = "project"
    COLLECTION = "collection"
    ROLE = "role"
    PLAYBOOK = "playbook"
    TASKFILE = "taskfile"
    UNKNOWN = "unknown"


@dataclass
class Load(JSONSerializable):
    """Load metadata for a project, collection, role, playbook, or taskfile scan target.

    Attributes:
        target_name: Human-readable name of the load target.
        target_type: One of project, collection, role, playbook, taskfile.
        path: Filesystem path to the target.
        loader_version: Version of the loader that produced this load.
        playbook_yaml: Raw YAML of playbook content when applicable.
        playbook_only: Whether only playbook content was loaded.
        taskfile_yaml: Raw YAML of taskfile content when applicable.
        taskfile_only: Whether only taskfile content was loaded.
        base_dir: Base directory for the load.
        include_test_contents: Whether to include test content in the load.
        yaml_label_list: Labels assigned to YAML files.
        timestamp: When the load was produced.
        roles: List of role paths.
        playbooks: List of playbook paths.
        taskfiles: List of taskfile paths.
        modules: List of module paths.
        files: List of other file paths.
    """

    target_name: str = ""
    target_type: str = ""
    path: str = ""
    loader_version: str = ""
    playbook_yaml: str = ""
    playbook_only: bool = False
    taskfile_yaml: str = ""
    taskfile_only: bool = False
    base_dir: str = ""
    include_test_contents: bool = False
    yaml_label_list: list[str] = field(default_factory=list)
    timestamp: str = ""

    # the following variables are list of paths; not object
    roles: list[str] = field(default_factory=list)
    playbooks: list[str] = field(default_factory=list)
    taskfiles: list[str] = field(default_factory=list)
    modules: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


@dataclass
class Object(JSONSerializable):
    """Base object with type and key; used for playbook/role/task/module specs.

    Attributes:
        type: Kind of object (e.g. module, role, playbook).
        key: Unique key for lookup and resolution.
    """

    type: str = ""
    key: str = ""


@dataclass
class ObjectList(JSONSerializable):
    """List of Object/CallObject with key-indexed dict for lookup.

    Attributes:
        items: Ordered list of Object or CallObject instances.
    """

    items: list[Object | CallObject] = field(default_factory=list)
    _dict: dict[str, Object | CallObject] = field(default_factory=dict)

    def dump(self, fpath: str = "") -> str:
        """Return JSON string; optionally write to fpath.

        Args:
            fpath: Optional path to write JSON to disk.

        Returns:
            Newline-separated JSON string.

        """
        return self.to_json(fpath=fpath)

    def to_json(self, fpath: str = "") -> str:
        """Serialize items to newline-separated JSON; optionally write to fpath.

        Args:
            fpath: Optional path to write JSON to disk.

        Returns:
            Newline-separated JSON string.

        """
        lines: list[str] = [jsonpickle.encode(obj, make_refs=False) for obj in self.items]
        json_str = "\n".join(lines)
        if fpath != "":
            Path(fpath).write_text(json_str)
        return json_str

    def to_one_line_json(self) -> str:
        """Serialize items to a single JSON string.

        Returns:
            Single-line JSON string of all items.

        """
        return str(jsonpickle.encode(self.items, make_refs=False))

    @classmethod
    def from_json(cls: type[ObjectList], json_str: str = "", fpath: str = "") -> ObjectList:
        """Load instance from JSON string or from file at fpath.

        Args:
            json_str: Newline-separated JSON string.
            fpath: Path to read JSON from (used if json_str is empty).

        Returns:
            ObjectList populated from the JSON.

        """
        instance = cls()
        if fpath != "":
            json_str = Path(fpath).read_text()
        lines: list[str] = json_str.splitlines()
        items: list[object] = [jsonpickle.decode(obj_str) for obj_str in lines]
        instance.items = [cast(Object, obj) for obj in items]
        instance._update_dict()
        return instance

    def add(self, obj: Object | CallObject, update_dict: bool = True) -> None:
        """Append an item and optionally update the key index.

        Args:
            obj: Object or CallObject to add.
            update_dict: Whether to add the item to the key index immediately.

        """
        self.items.append(obj)
        if update_dict:
            self._add_dict_item(obj)
        return

    def merge(self, obj_list: ObjectList) -> None:
        """Extend this list with items from another ObjectList.

        Args:
            obj_list: ObjectList whose items to append.

        Raises:
            ValueError: If obj_list is not an ObjectList instance.

        """
        if not isinstance(obj_list, ObjectList):
            raise ValueError(f"obj_list must be an instance of ObjectList, but got {type(obj_list).__name__}")
        self.items.extend(obj_list.items)
        self._update_dict()
        return

    def find_by_attr(self, key: str, val: YAMLValue) -> list[Object | CallObject]:
        """Return items whose attribute key equals val.

        Args:
            key: Attribute name to check.
            val: Expected value.

        Returns:
            Matching items.

        """
        found = [obj for obj in self.items if obj.__dict__.get(key, None) == val]
        return found

    def find_by_type(self, type_name: str) -> list[Object | CallObject]:
        """Return items whose type attribute equals type_name.

        Args:
            type_name: Type string to match.

        Returns:
            Matching items.

        """
        return [obj for obj in self.items if hasattr(obj, "type") and obj.type == type_name]

    def find_by_key(self, key: str) -> Object | CallObject | None:
        """Return the item with the given key or None.

        Args:
            key: Unique key to look up.

        Returns:
            Matching item or None.

        """
        return self._dict.get(key, None)

    def contains(self, key: str = "", obj: Object | None = None) -> bool:
        """Return True if an item with the given key (or obj.key) exists.

        Args:
            key: Key string to search for.
            obj: Alternatively, an Object whose key is used.

        Returns:
            True if found.

        """
        if obj is not None:
            key = obj.key
        return self.find_by_key(key) is not None

    def update_dict(self) -> None:
        """Rebuild the key index from items."""
        self._update_dict()

    def _update_dict(self) -> None:
        """Rebuild _dict from current items."""
        for obj in self.items:
            self._dict[obj.key] = obj

    def _add_dict_item(self, obj: Object | CallObject) -> None:
        """Add a single item to the key index.

        Args:
            obj: Item to index.

        """
        self._dict[obj.key] = obj

    @property
    def resolver_targets(self) -> list[Object | CallObject]:
        """Return items for resolver traversal.

        Returns:
            The items list.

        """
        return self.items


@dataclass
class CallObject(JSONSerializable):
    """Object representing a call (e.g. module call) with spec, caller, depth, node_id.

    Attributes:
        type: Kind of call (e.g. modulecall, rolecall).
        key: Unique key for this call.
        called_from: Key of the caller (parent call).
        spec: The Object spec being invoked.
        depth: Depth in the call tree.
        node_id: Dot-separated node id in the tree.
    """

    type: str = ""
    key: str = ""
    called_from: str = ""
    spec: Object = field(default_factory=Object)
    depth: int = -1
    node_id: str = ""

    @classmethod
    def from_spec(cls: builtins.type[CallObject], spec: Object, caller: CallObject | None, index: int) -> CallObject:
        """Build a CallObject from a spec, optional caller, and index (for node_id).

        Args:
            spec: The Object spec being called.
            caller: Parent CallObject, or None if root.
            index: Sibling index for node_id computation.

        Returns:
            New CallObject linked to spec and caller.

        """
        instance = cls()
        instance.spec = spec
        caller_key = "None"
        depth = 0
        node_id = "0"
        if caller:
            instance.called_from = caller.key
            caller_key = caller.key
            depth = caller.depth + 1
            index_str = "0"
            if index >= 0:
                index_str = str(index)
            node_id = caller.node_id + "." + index_str
        instance.depth = depth
        instance.node_id = node_id
        instance.key = set_call_object_key(cls.__name__, spec.key, caller_key)
        return instance


@dataclass
class File:
    """Represents a file (playbook, task, vars) with path, body, label, and annotations.

    Attributes:
        type: Always "file".
        name: File path or name.
        key: Unique key for lookup.
        local_key: Local key within role/collection.
        role: Role name if file belongs to a role.
        collection: Collection name if file belongs to a collection.
        body: Raw file content.
        data: Parsed YAML/value when applicable.
        encrypted: Whether content is encrypted.
        error: Error message if load failed.
        label: Classification (playbook, taskfile, others).
        defined_in: Path where this file is defined.
        annotations: Map of annotation key to value.
    """

    type: str = "file"
    name: str = ""
    key: str = ""
    local_key: str = ""
    role: str = ""
    collection: str = ""

    body: str = ""
    data: YAMLValue | None = None
    encrypted: bool = False
    error: str = ""
    label: str = ""
    defined_in: str = ""

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from name/role/collection via keyutil."""
        set_file_key(self)

    def children_to_key(self) -> File:
        """Return self (File has no keyed children).

        Returns:
            This File instance.

        """
        return self

    @property
    def resolver_targets(self) -> None:
        """No child targets to resolve."""
        return None


@dataclass
class ModuleArgument:
    """Ansible module argument metadata (name, type, default, required, etc.).

    Attributes:
        name: Argument name.
        type: Argument type (e.g. str, list).
        elements: Type of list elements when type is list.
        default: Default value.
        required: Whether the argument is required.
        description: Help text for the argument.
        choices: Allowed values when constrained.
        aliases: Alternative names for this argument.
    """

    name: str = ""
    type: str | None = None
    elements: str | None = None
    default: YAMLValue = None
    required: bool = False
    description: str = ""
    choices: list[YAMLScalar] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)

    def available_keys(self) -> list[str]:
        """Return name plus aliases for matching user-provided keys.

        Returns:
            List of valid key strings for this argument.

        """
        keys = [self.name]
        if self.aliases:
            keys.extend(self.aliases)
        return keys


@dataclass
class Module(Object, Resolvable):
    """Ansible module spec: FQCN, args, documentation, defined_in.

    Attributes:
        type: Always "module".
        name: Short or FQCN name.
        fqcn: Fully qualified collection name.
        key: Unique key for lookup.
        local_key: Local key within collection/role.
        collection: Collection name.
        role: Role name if from a role.
        documentation: Module DOCUMENTATION string.
        examples: Module EXAMPLES string.
        arguments: List of ModuleArgument.
        defined_in: Path to the module file.
        builtin: Whether this is a builtin module.
        used_in: List of paths where this module is used (resolved later).
        annotations: Map of annotation key to value.
    """

    type: str = "module"
    name: str = ""
    fqcn: str = ""
    key: str = ""
    local_key: str = ""
    collection: str = ""
    role: str = ""
    documentation: str = ""
    examples: str = ""
    arguments: list[ModuleArgument] = field(default_factory=list)
    defined_in: str = ""
    builtin: bool = False
    used_in: list[str] = field(default_factory=list)  # resolved later

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from name/collection via keyutil."""
        set_module_key(self)

    def children_to_key(self) -> Module:
        """Return self (Module has no keyed children).

        Returns:
            This Module instance.

        """
        return self

    @property
    def resolver_targets(self) -> None:
        """No child targets to resolve."""
        return None


@dataclass
class ModuleCall(CallObject, Resolvable):
    """Call object for a module invocation.

    Attributes:
        type: Always "modulecall".

    """

    type: str = "modulecall"


@dataclass
class Collection(Object, Resolvable):
    """Collection spec: playbooks, taskfiles, roles, modules, metadata.

    Attributes:
        type: Always "collection".
        name: Collection name (namespace.name).
        path: Path to the collection root.
        key: Unique key for lookup.
        local_key: Local key.
        metadata: Collection metadata dict.
        meta_runtime: Runtime meta dict.
        files: Files dict.
        playbooks: List of Playbook or key.
        taskfiles: List of TaskFile or key.
        roles: List of Role or key.
        modules: List of Module or key.
        dependency: Dependency info.
        requirements: Requirements info.
        annotations: Map of annotation key to value.
        variables: Variables dict.
        options: Options dict.
    """

    type: str = "collection"
    name: str = ""
    path: str = ""
    key: str = ""
    local_key: str = ""
    metadata: YAMLDict = field(default_factory=dict)
    meta_runtime: YAMLDict = field(default_factory=dict)
    files: YAMLDict = field(default_factory=dict)
    playbooks: list[Playbook | str] = field(default_factory=list)
    taskfiles: list[TaskFile | str] = field(default_factory=list)
    roles: list[Role | str] = field(default_factory=list)
    modules: list[Module | str] = field(default_factory=list)
    dependency: YAMLDict = field(default_factory=dict)
    requirements: YAMLDict = field(default_factory=dict)

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    variables: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key and sort playbooks/taskfiles/roles/modules by key."""
        set_collection_key(self)

    def children_to_key(self) -> Collection:
        """Sort child refs by key and return self.

        Returns:
            This Collection instance with children sorted.

        """
        module_keys = [m.key if isinstance(m, Module) else m for m in self.modules]
        self.modules = cast(list["Module | str"], sorted(module_keys))

        playbook_keys = [p.key if isinstance(p, Playbook) else p for p in self.playbooks]
        self.playbooks = cast(list["Playbook | str"], sorted(playbook_keys))

        role_keys = [r.key if isinstance(r, Role) else r for r in self.roles]
        self.roles = cast(list["Role | str"], sorted(role_keys))

        taskfile_keys = [tf.key if isinstance(tf, TaskFile) else tf for tf in self.taskfiles]
        self.taskfiles = cast(list["TaskFile | str"], sorted(taskfile_keys))
        return self

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Playbooks, taskfiles, roles, modules (may be keys until resolved).

        Returns:
            Combined list of child objects or key strings.

        """
        return cast(
            list["Resolvable | str"],
            list(self.playbooks) + list(self.taskfiles) + list(self.roles) + list(self.modules),
        )


@dataclass
class CollectionCall(CallObject, Resolvable):
    """Call object for a collection invocation.

    Attributes:
        type: Always "collectioncall".

    """

    type: str = "collectioncall"


@dataclass
class VariablePrecedence:
    """Variable precedence level (name and order for Ansible precedence).

    Attributes:
        name: Precedence level name (e.g. role_defaults).
        order: Numeric order for comparison; higher wins.

    """

    name: str = ""
    order: int = -1

    def __str__(self) -> str:
        """Return precedence name.

        Returns:
            The name string.

        """
        return self.name

    def __repr__(self) -> str:
        """Return precedence name.

        Returns:
            The name string.

        """
        return self.name

    def __eq__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if orders are equal, NotImplemented if types differ.

        """
        if not isinstance(__o, VariablePrecedence):
            return NotImplemented
        return self.order == __o.order

    def __ne__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if orders differ.

        """
        return not self.__eq__(__o)

    def __lt__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if self.order < __o.order.

        """
        if not isinstance(__o, VariablePrecedence):
            return NotImplemented
        return self.order < __o.order

    def __le__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if self.order <= __o.order.

        """
        if not isinstance(__o, VariablePrecedence):
            return NotImplemented
        return self.__lt__(__o) or self.__eq__(__o)

    def __gt__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if self.order > __o.order.

        """
        return not self.__le__(__o)

    def __ge__(self, __o: object) -> bool:
        """Compare by order.

        Args:
            __o: Other object to compare.

        Returns:
            True if self.order >= __o.order.

        """
        return not self.__lt__(__o)


class VariableType:
    """Ansible variable precedence types (command line, role defaults, play vars, etc.).

    Attributes:
        Unknown: Unknown variable type.
        CommandLineValues: Command line values precedence.
        RoleDefaults: Role defaults precedence.
        InventoryFileOrScriptGroupVars: Inventory group vars precedence.
        InventoryGroupVarsAll: Inventory group vars all precedence.
        PlaybookGroupVarsAll: Playbook group vars all precedence.
        InventoryGroupVarsAny: Inventory group vars any precedence.
        PlaybookGroupVarsAny: Playbook group vars any precedence.
        InventoryFileOrScriptHostVars: Inventory host vars precedence.
        InventoryHostVarsAny: Inventory host vars any precedence.
        PlaybookHostVarsAny: Playbook host vars any precedence.
        HostFacts: Host facts precedence.
        PlayVars: Play vars precedence.
        PlayVarsPrompt: Play vars prompt precedence.
        PlayVarsFiles: Play vars files precedence.
        RoleVars: Role vars precedence.
        BlockVars: Block vars precedence.
        TaskVars: Task vars precedence.
        IncludeVars: Include vars precedence.
        SetFacts: Set facts precedence.
        RegisteredVars: Registered vars precedence.
        RoleParams: Role params precedence.
        IncludeParams: Include params precedence.
        ExtraVars: Extra vars precedence.
        LoopVars: Loop vars precedence.
    """

    # When resolving variables, sometimes find unknown variables (e.g. undefined variable)
    # so we consider it as one type of variable
    Unknown = VariablePrecedence("unknown", -100)
    # Variable Precedence
    # https://docs.ansible.com/ansible/latest/playbook_guide
    #     /playbooks_variables.html#understanding-variable-precedence
    CommandLineValues = VariablePrecedence("command_line_values", 1)
    RoleDefaults = VariablePrecedence("role_defaults", 2)
    InventoryFileOrScriptGroupVars = VariablePrecedence("inventory_file_or_script_group_vars", 3)
    InventoryGroupVarsAll = VariablePrecedence("inventory_group_vars_all", 4)
    PlaybookGroupVarsAll = VariablePrecedence("playbook_group_vars_all", 5)
    InventoryGroupVarsAny = VariablePrecedence("inventory_group_vars_any", 6)
    PlaybookGroupVarsAny = VariablePrecedence("playbook_group_vars_any", 7)
    InventoryFileOrScriptHostVars = VariablePrecedence("inventory_file_or_script_host_vars", 8)
    InventoryHostVarsAny = VariablePrecedence("inventory_host_vars_any", 9)
    PlaybookHostVarsAny = VariablePrecedence("playbook_host_vars_any", 10)
    HostFacts = VariablePrecedence("host_facts", 11)
    PlayVars = VariablePrecedence("play_vars", 12)
    PlayVarsPrompt = VariablePrecedence("play_vars_prompt", 13)
    PlayVarsFiles = VariablePrecedence("play_vars_files", 14)
    RoleVars = VariablePrecedence("role_vars", 15)
    BlockVars = VariablePrecedence("block_vars", 16)
    TaskVars = VariablePrecedence("task_vars", 17)
    IncludeVars = VariablePrecedence("include_vars", 18)
    # we deal with set_facts and registered_vars separately
    # because the expression in a fact will be evaluated everytime it is used
    SetFacts = VariablePrecedence("set_facts", 19)
    RegisteredVars = VariablePrecedence("registered_vars", 20)
    RoleParams = VariablePrecedence("role_params", 21)
    IncludeParams = VariablePrecedence("include_params", 22)
    ExtraVars = VariablePrecedence("extra_vars", 23)
    # vars defined in `loop` cannot be overridden by the vars above
    # so we put this as a highest precedence var type
    LoopVars = VariablePrecedence("loop_vars", 24)


immutable_var_types = [VariableType.LoopVars]


@dataclass
class Variable:
    """Single variable with name, value, precedence type, setter, used_in.

    Attributes:
        name: Variable name.
        value: Resolved or raw value.
        type: Variable precedence (e.g. role_defaults, play_vars).
        elements: Nested variables when value is structured.
        setter: Task or location that set this variable.
        used_in: Task or location where this variable is used.
    """

    name: str = ""
    value: YAMLValue = None
    type: VariablePrecedence | None = None
    elements: list[Variable] = field(default_factory=list)
    setter: str | None = None
    used_in: str | None = None

    @property
    def is_mutable(self) -> bool:
        """True if this variable can be overridden (not loop/immutable).

        Returns:
            True if the variable precedence allows override.

        """
        return self.type not in immutable_var_types if self.type else True


@dataclass
class VariableDict:
    """Map variable name to list of Variable (by precedence)."""

    _dict: dict[str, list[Variable]] = field(default_factory=dict)

    @staticmethod
    def print_table(data: dict[str, list[Variable]]) -> str:
        """Format variable data as a table string.

        Args:
            data: Map from variable name to list of Variable by precedence.

        Returns:
            Formatted table string.

        """
        d = VariableDict(_dict=data)
        type_labels: list[VariablePrecedence] = []
        found_type_label_names: list[str] = []
        for v_list in d._dict.values():
            for v in v_list:
                if not v.type or v.type.name in found_type_label_names:
                    continue
                type_labels.append(v.type)
                found_type_label_names.append(v.type.name)
        type_labels = sorted(type_labels, key=lambda x: x.order, reverse=True)

        headers = ["NAME", *(t.name.upper() for t in type_labels)]
        rows: list[list[str]] = []
        for v_name in d._dict:
            v_list = d._dict[v_name]
            row: list[str] = [v_name]
            for t in type_labels:
                cell_value: YAMLValue = "-"
                for v in v_list:
                    if v.type != t:
                        continue
                    cell_value = v.value
                    if isinstance(cell_value, str) and cell_value == "":
                        cell_value = '""'
                row.append(str(cell_value))
            rows.append(row)
        return _plain_table(headers, rows)


class ArgumentsType:
    """Argument container type: simple, list, or dict.

    Attributes:
        SIMPLE: Simple argument type.
        LIST: List argument type.
        DICT: Dict argument type.
    """

    SIMPLE = "simple"
    LIST = "list"
    DICT = "dict"


@dataclass
class Arguments:
    """Task/module arguments: raw, vars, resolved/templated value, mutability.

    Attributes:
        type: One of simple, list, dict.
        raw: Raw argument value (pre-resolution).
        vars: List of Variable referenced in the value.
        resolved: Whether the value has been resolved.
        templated: Resolved/templated value when applicable.
        is_mutable: Whether the value contains mutable variable refs.
    """

    type: str = ArgumentsType.SIMPLE
    raw: YAMLValue = None
    vars: list[Variable] = field(default_factory=list)
    resolved: bool = False
    templated: YAMLValue = None
    is_mutable: bool = False

    def get(self, key: str = "") -> Arguments | None:
        """Return a sub-Arguments for the given key (or self if key is empty).

        Args:
            key: Sub-key into the raw dict; empty returns self-level.

        Returns:
            Sub-Arguments or None if key is not present.

        """
        sub_raw: YAMLValue = None
        sub_templated: YAMLValue = None
        if key == "":
            sub_raw = self.raw
            sub_templated = self.templated
        else:
            if isinstance(self.raw, dict):
                sub_raw = self.raw.get(key, None)
                if self.templated and isinstance(self.templated, list | tuple):
                    first: YAMLValue = self.templated[0]
                    sub_templated = first.get(key, None) if isinstance(first, dict) else self.templated
            else:
                sub_raw = self.raw
                sub_templated = self.templated
        if not sub_raw:
            return None

        _vars: list[Variable] = []
        sub_type = ArgumentsType.SIMPLE
        if isinstance(sub_raw, str):
            for v in self.vars:
                if v.name in sub_raw:
                    _vars.append(v)
        elif isinstance(sub_raw, list):
            sub_type = ArgumentsType.LIST
        elif isinstance(sub_raw, dict):
            sub_type = ArgumentsType.DICT
        is_mutable = False
        for v in _vars:
            if v.is_mutable:
                is_mutable = True
                break

        return Arguments(
            type=sub_type,
            raw=sub_raw,
            vars=_vars,
            resolved=self.resolved,
            templated=sub_templated,
            is_mutable=is_mutable,
        )


class LocationType:
    """Location kind: file, dir, or url.

    Attributes:
        FILE: File location type.
        DIR: Directory location type.
        URL: URL location type.
    """

    FILE = "file"
    DIR = "dir"
    URL = "url"


@dataclass
class Location:
    """Path/URL location with optional variable refs.

    Attributes:
        type: One of file, dir, url.
        value: Path or URL string.
        vars: Variables referenced in the value.
    """

    type: str = ""
    value: str = ""
    vars: list[Variable] = field(default_factory=list)

    _args: Arguments | None = None

    def __post_init__(self) -> None:
        """Populate value and vars from _args if provided."""
        if self._args:
            self.value = str(self._args.raw) if self._args.raw is not None else ""
            self.vars = self._args.vars

    @property
    def is_mutable(self) -> bool:
        """True if location has variable refs.

        Returns:
            True if vars is non-empty.

        """
        return len(self.vars) > 0

    @property
    def is_empty(self) -> bool:
        """True if type and value are empty.

        Returns:
            True if both type and value are falsy.

        """
        return not self.type and not self.value

    def is_inside(self, loc: Location) -> bool:
        """Return True if this location is inside the given location.

        Args:
            loc: Outer location to check against.

        Returns:
            True if this location's path starts with loc's path.

        Raises:
            ValueError: If loc is not a Location instance.

        """
        if not isinstance(loc, Location):
            raise ValueError(f"is_inside() expect Location but given {type(loc)}")
        return loc.contains(self)

    def contains(self, target: Location | list[Location], any_mode: bool = False, all_mode: bool = True) -> bool:
        """Return True if target path is under this location; list uses any_mode or all_mode.

        Args:
            target: Single Location or list of Locations.
            any_mode: If True, return True when any target is contained.
            all_mode: If True (default), return True only when all targets are contained.

        Returns:
            True if target(s) satisfy the containment check.

        Raises:
            ValueError: If target is invalid type or mode is invalid.

        """
        if isinstance(target, list):
            if any_mode:
                return self.contains_any(target_list=target)
            elif all_mode:
                return self.contains_all(target_list=target)
            else:
                raise ValueError('contains() must be run in either "any" or "all" mode')

        else:
            if not isinstance(target, Location):
                raise ValueError(f"contains() expect Location or list of Location, but given {type(target)}")

        my_path = self.value
        target_path = target.value
        return bool(target_path.startswith(my_path))

    def contains_any(self, target_list: list[Location]) -> bool:
        """Return True if this location contains any of the targets.

        Args:
            target_list: Locations to check.

        Returns:
            True if at least one target is contained.

        """
        return any(self.contains(target) for target in target_list)

    def contains_all(self, target_list: list[Location]) -> bool:
        """Return True if this location contains all of the targets.

        Args:
            target_list: Locations to check.

        Returns:
            True if every target is contained.

        """
        count = 0
        for target in target_list:
            if self.contains(target):
                count += 1
        return count == len(target_list)


# ExecutableType moved to apme_engine.graph.types (ADR-059); re-exported above.


@dataclass
class BecomeInfo:
    """Become (privilege escalation) options: enabled, user, method, flags.

    Attributes:
        enabled: Whether become is enabled.
        become: Raw become value.
        user: become_user value.
        method: become_method (e.g. sudo).
        flags: become_flags.
    """

    enabled: bool = False
    become: str = ""
    user: str = ""
    method: str = ""
    flags: str = ""

    @staticmethod
    def from_options(options: YAMLDict) -> BecomeInfo | None:
        """Build BecomeInfo from play/task options dict; None if no become key.

        Args:
            options: Dict of play/task options.

        Returns:
            BecomeInfo instance or None if no become key.

        """
        if "become" in options:
            become = options.get("become", "")
            enabled = False
            with contextlib.suppress(Exception):
                enabled = parse_bool(become)
            user = str(options.get("become_user", ""))
            method = str(options.get("become_method", ""))
            flags = str(options.get("become_flags", ""))
            return BecomeInfo(enabled=enabled, user=user, method=method, flags=flags)
        return None


@dataclass
class Task(Object, Resolvable):
    """Single task: module, options, become, variables, yaml_lines, jsonpath, etc.

    Attributes:
        type: Always "task".
        name: Task name (optional).
        module: Module FQCN or short name.
        index: Task index in the play.
        play_index: Play index.
        defined_in: Path to the file defining this task.
        key: Unique key for lookup.
        local_key: Local key within role/collection.
        role: Role name if in a role.
        collection: Collection name.
        become: Privilege escalation info.
        variables: Variables available to the task.
        module_defaults: Module defaults applied.
        registered_variables: Registered vars from previous tasks.
        set_facts: Set_fact vars from this task.
        loop: Loop config.
        options: Task-level options (when, tags, etc.).
        module_options: Module argument dict.
        executable: Executable name (module/role/taskfile).
        executable_type: One of Module, Role, TaskFile.
        collections_in_play: Collections in scope.
        yaml_lines: Raw YAML fragment for this task.
        line_num_in_file: [begin, end] line numbers.
        jsonpath: Jsonpath to this task in the playbook.
        resolved_name: FQCN or path after resolution.
        possible_candidates: List of (fqcn, defined_in_path) for resolution.
        module_info: Resolved module metadata.
        include_info: Include role/taskfile metadata.
    """

    type: str = "task"
    name: str | None = ""
    module: str = ""
    index: int = -1
    play_index: int = -1
    defined_in: str = ""
    key: str = ""
    local_key: str = ""
    role: str = ""
    collection: str = ""
    become: BecomeInfo | None = None
    variables: YAMLDict = field(default_factory=dict)
    module_defaults: YAMLDict = field(default_factory=dict)
    registered_variables: YAMLDict = field(default_factory=dict)
    set_facts: YAMLDict = field(default_factory=dict)
    loop: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)
    module_options: YAMLDict = field(default_factory=dict)
    executable: str = ""
    executable_type: str = ""
    collections_in_play: list[str] = field(default_factory=list)

    yaml_lines: str = ""
    line_num_in_file: list[int] = field(default_factory=list)  # [begin, end]
    jsonpath: str = ""

    # FQCN for Module and Role. Or a file path for TaskFile.  resolved later
    resolved_name: str = ""
    # candidates of resovled_name — (fqcn, defined_in_path)
    possible_candidates: list[tuple[str, str]] = field(default_factory=list)

    # embed these data when module/role/taskfile are resolved
    module_info: YAMLDict = field(default_factory=dict)
    include_info: YAMLDict = field(default_factory=dict)

    def set_yaml_lines(
        self,
        fullpath: str = "",
        yaml_lines: str = "",
        task_name: str = "",
        module_name: str = "",
        module_options: YAMLValue | None = None,
        task_options: YAMLValue | None = None,
        previous_task_line: int = -1,
        jsonpath: str = "",
    ) -> None:
        """Set yaml_lines and line_num_in_file from file or jsonpath/task match.

        Args:
            fullpath: Path to the file containing the task.
            yaml_lines: Raw YAML string (used if fullpath not provided).
            task_name: Task name to match in the YAML.
            module_name: Module FQCN or short name to match.
            module_options: Module args dict or string to match.
            task_options: Task-level options for reconstruction.
            previous_task_line: Skip lines before this line number (1-based).
            jsonpath: Jsonpath to locate the task block directly.
        """
        if jsonpath:
            found_yaml, line_num = identify_lines_with_jsonpath(fpath=fullpath, yaml_str=yaml_lines, jsonpath=jsonpath)
            if found_yaml and line_num:
                self.yaml_lines = found_yaml
                self.line_num_in_file = list(line_num)
                return

        if not task_name and not module_options:
            return

        lines: list[str] = []
        lines = yaml_lines.splitlines() if yaml_lines else Path(fullpath).read_text().splitlines()

        # search candidates that match either of the following conditions
        #   - task name is included in the line
        #   - if module name is included,
        #       - if module option is string, it is included
        #       - if module option is dict, at least one key is included
        candidate_line_nums = []
        for i, line in enumerate(lines):
            # skip lines until `previous_task_line` if provided
            if previous_task_line > 0 and i <= previous_task_line - 1:
                continue

            if task_name:
                if task_name in line:
                    candidate_line_nums.append(i)
            elif f"{module_name}:" in line:
                if isinstance(module_options, str):
                    if module_options in line:
                        candidate_line_nums.append(i)
                elif isinstance(module_options, dict):
                    option_matched = False
                    for key in module_options:
                        if i + 1 < len(lines) and f"{key}:" in lines[i + 1]:
                            option_matched = True
                            break
                    if option_matched:
                        candidate_line_nums.append(i)
        if not candidate_line_nums:
            return

        # get task yaml_lines for each candidate
        candidate_blocks = []
        for candidate_line_num in candidate_line_nums:
            _yaml_lines, _line_num_in_file = self._find_task_block(lines, candidate_line_num)
            if _yaml_lines and _line_num_in_file:
                candidate_blocks.append((_yaml_lines, _line_num_in_file))

        if not candidate_blocks:
            return

        reconstructed_yaml = ""
        best_yaml_lines = ""
        best_line_num_in_file = []
        sorted_candidates = []
        if len(candidate_blocks) == 1:
            best_yaml_lines = candidate_blocks[0][0]
            best_line_num_in_file = candidate_blocks[0][1]
        else:
            # reconstruct yaml from the task data to calculate similarity (edit distance) later
            reconstructed_data: list[YAMLDict] = [{}]
            if task_name:
                reconstructed_data[0]["name"] = task_name
            reconstructed_data[0][module_name] = module_options
            if isinstance(task_options, dict):
                for key, val in task_options.items():
                    if key not in reconstructed_data[0]:
                        reconstructed_data[0][key] = val

            with contextlib.suppress(Exception):
                reconstructed_yaml = ariyaml.dump(cast(YAMLValue, reconstructed_data))

            # find best match by edit distance
            if reconstructed_yaml:

                def remove_comment_lines(s: str) -> str:
                    """Strip lines starting with # from a YAML string.

                    Args:
                        s: Multi-line string.

                    Returns:
                        String with comment lines removed.

                    """
                    lines = s.splitlines()
                    updated = []
                    for line in lines:
                        if line.strip().startswith("#"):
                            continue
                        updated.append(line)
                    return "\n".join(updated)

                def calc_dist(s1: str, s2: str) -> int:
                    """Compute Levenshtein distance between two YAML strings (comments stripped).

                    Args:
                        s1: First YAML string.
                        s2: Second YAML string.

                    Returns:
                        Integer edit distance.

                    """
                    us1 = remove_comment_lines(s1)
                    us2 = remove_comment_lines(s2)
                    dist = int(Levenshtein.distance(us1, us2))
                    return dist

                r = reconstructed_yaml
                sorted_candidates = sorted(candidate_blocks, key=lambda x: calc_dist(r, x[0]))
                best_yaml_lines = sorted_candidates[0][0]
                best_line_num_in_file = sorted_candidates[0][1]
            else:
                # give up here if yaml reconstruction failed
                # use the first candidate
                best_yaml_lines = candidate_blocks[0][0]
                best_line_num_in_file = candidate_blocks[0][1]

        self.yaml_lines = best_yaml_lines
        self.line_num_in_file = best_line_num_in_file
        return

    def _find_task_block(self, yaml_lines: list[str], start_line_num: int) -> tuple[str | None, list[int] | None]:
        """Extract the task block (YAML fragment and [begin, end] line numbers) starting at start_line_num.

        Args:
            yaml_lines: List of YAML source lines.
            start_line_num: Zero-based line index where the task starts.

        Returns:
            Tuple of (YAML fragment string, [begin, end] line numbers) or (None, None).
        """
        if not yaml_lines:
            return None, None

        if start_line_num < 0:
            return None, None

        lines = yaml_lines
        found_line = lines[start_line_num]
        is_top_of_block = found_line.replace(" ", "").startswith("-")
        begin_line_num = start_line_num
        indent_of_block = -1
        if is_top_of_block:
            indent_of_block = len(found_line.split("-")[0])
        else:
            found = False
            found_line = ""
            _indent_of_block = -1
            parts = found_line.split(" ")
            for i, p in enumerate(parts):
                if p != "":
                    break
                _indent_of_block = i + 1
            for _ in range(len(lines)):
                index = begin_line_num
                _line = lines[index]
                is_top_of_block = _line.replace(" ", "").startswith("-")
                if is_top_of_block:
                    _indent = len(_line.split("-")[0])
                    if _indent < _indent_of_block:
                        found = True
                        found_line = _line
                        break
                begin_line_num -= 1
                if begin_line_num < 0:
                    break
            if not found:
                return None, None
            indent_of_block = len(found_line.split("-")[0])
        index = begin_line_num + 1
        end_found = False
        end_line_num = -1
        for _ in range(len(lines)):
            if index >= len(lines):
                break
            _line = lines[index]
            is_top_of_block = _line.replace(" ", "").startswith("-")
            is_when_at_same_indent = _line.replace(" ", "").startswith("when")
            if is_top_of_block or is_when_at_same_indent:
                if is_top_of_block:
                    _indent = len(_line.split("-")[0])
                elif is_when_at_same_indent:
                    _indent = len(_line.split("when")[0])
                if _indent <= indent_of_block:
                    end_found = True
                    end_line_num = index - 1
                    break
            else:
                _indent = len(_line) - len(_line.lstrip())
                if _indent <= indent_of_block:
                    end_found = True
                    end_line_num = index - 1
                    break
            index += 1
            if index >= len(lines):
                end_found = True
                end_line_num = index
                break

        if not end_found:
            return None, None
        if begin_line_num < 0 or end_line_num > len(lines) or begin_line_num > end_line_num:
            return None, None

        result_yaml = "\n".join(lines[begin_line_num : end_line_num + 1])
        line_num_in_file = [begin_line_num + 1, end_line_num + 1]
        return result_yaml, line_num_in_file

    def yaml(self, original_module: str = "", use_yaml_lines: bool = True) -> str:
        """Return task as YAML string; preserves comments/indent when use_yaml_lines and parseable.

        Args:
            original_module: Original module key when renaming module.
            use_yaml_lines: If True, use yaml_lines when parseable; else build from spec.

        Returns:
            Task as YAML string.
        """
        task_data_wrapper: list[YAMLDict] | None = None
        task_data: YAMLDict | None = None
        if use_yaml_lines:
            try:
                loaded: object = ariyaml.load(self.yaml_lines)
                task_data_wrapper = cast(list[YAMLDict], loaded) if loaded else None
                task_data = task_data_wrapper[0] if task_data_wrapper else None
            except Exception:
                pass

            if not task_data:
                return self.yaml_lines
        else:
            task_data_wrapper = []
            task_data = {}

        is_local_action = "local_action" in self.options

        # task name
        if self.name:
            task_data["name"] = self.name
        elif "name" in task_data:
            task_data.pop("name")

        if not is_local_action:
            # module name
            if original_module:
                mo = deepcopy(task_data[original_module])
                task_data[self.module] = mo
            elif self.module and self.module not in task_data:
                task_data[self.module] = self.module_options

            # module options
            if isinstance(self.module_options, dict):
                current_mo = task_data[self.module]
                # if the module options was an old style inline parameter in YAML,
                # we can ignore them here because it is parsed as self.module_options
                if not isinstance(current_mo, dict):
                    current_mo = {}
                old_keys = list(current_mo.keys())
                new_keys = list(self.module_options.keys())
                for old_key in old_keys:
                    if old_key not in new_keys:
                        current_mo.pop(old_key)
                recursive_copy_dict(self.module_options, current_mo)
                task_data[self.module] = current_mo

        # task options
        if isinstance(self.options, dict):
            current_to = task_data
            old_keys = list(current_to.keys())
            new_keys = list(self.options.keys())
            for old_key in old_keys:
                if old_key in ["name", self.module]:
                    continue
                if old_key not in new_keys:
                    current_to.pop(old_key)
            options_without_name = {k: v for k, v in self.options.items() if k != "name"}
            if is_local_action:
                new_la_opt: YAMLDict = {}
                new_la_opt["module"] = self.module
                recursive_copy_dict(self.module_options, new_la_opt)
                options_without_name["local_action"] = new_la_opt
                recursive_copy_dict(options_without_name, current_to)
        wrapper = task_data_wrapper if task_data_wrapper is not None else []
        if len(wrapper) == 0:
            wrapper.append(current_to)
        else:
            wrapper[0] = current_to
        new_yaml = str(ariyaml.dump(cast(YAMLValue, wrapper)))
        return new_yaml

    def formatted_yaml(self) -> str:
        """Build YAML from task spec (name, module, options); loses original comments/indent.

        Returns:
            Task as formatted YAML string.
        """
        task_data: YAMLDict = {}
        if self.name:
            task_data["name"] = self.name
        if self.module:
            task_data[self.module] = self.module_options
        for key, val in self.options.items():
            if key == "name":
                continue
            task_data[key] = val
        task_data = cast(YAMLDict, self.str2double_quoted_scalar(task_data))
        data = [task_data]
        return str(ariyaml.dump(cast(YAMLValue, data)))

    def str2double_quoted_scalar(self, v: YAMLValue) -> YAMLValue:
        """Recursively wrap string values in DoubleQuotedScalarString for ruamel output.

        Args:
            v: Dict, list, or string value to process.

        Returns:
            Same structure with string values wrapped in DoubleQuotedScalarString.
        """
        if isinstance(v, dict):
            for key, val in v.items():
                new_val = self.str2double_quoted_scalar(val)
                v[key] = new_val
        elif isinstance(v, list):
            for i, val in enumerate(v):
                new_val = self.str2double_quoted_scalar(val)
                v[i] = new_val
        elif isinstance(v, str):
            v = DoubleQuotedScalarString(v)
        else:
            pass
        return v

    def set_key(self, parent_key: str = "", parent_local_key: str = "") -> None:
        """Set key from task identity and parent via keyutil.

        Args:
            parent_key: Key of the parent object.
            parent_local_key: Local key of the parent within role/collection.
        """
        set_task_key(self, parent_key, parent_local_key)

    def children_to_key(self) -> Task:
        """Return self (Task has no keyed children).

        Returns:
            Self.
        """
        return self

    @property
    def defined_vars(self) -> YAMLDict:
        """Merge variables, registered_variables, and set_facts.

        Returns:
            Merged dict of variables available to the task.
        """
        d_vars = self.variables
        d_vars.update(self.registered_variables)
        d_vars.update(self.set_facts)
        return d_vars

    @property
    def tags(self) -> YAMLValue:
        """Return tags from options.

        Returns:
            Tags value or None.
        """
        return self.options.get("tags", None)

    @property
    def when(self) -> YAMLValue:
        """Return when from options.

        Returns:
            When condition value or None.
        """
        return self.options.get("when", None)

    @property
    def action(self) -> str:
        """Return executable (module/role/taskfile name).

        Returns:
            Executable name.
        """
        return self.executable

    @property
    def resolved_action(self) -> str:
        """Return resolved_name (FQCN or path after resolution).

        Returns:
            Resolved FQCN or path.
        """
        return self.resolved_name

    @property
    def line_number(self) -> list[int]:
        """Return [begin, end] line numbers in file.

        Returns:
            List of [begin, end] line numbers (1-based).
        """
        return self.line_num_in_file

    @property
    def id(self) -> str:
        """Return stable id from defined_in, index, play_index.

        Returns:
            JSON string with path, index, play_index.
        """
        return json.dumps(
            {
                "path": self.defined_in,
                "index": self.index,
                "play_index": self.play_index,
            }
        )

    @property
    def resolver_targets(self) -> None:
        """No child targets to resolve."""
        return None


@dataclass
class MutableContent:
    """Mutable task YAML wrapper: edit task spec and regenerate YAML."""

    _yaml: str = ""
    _task_spec: Task | None = None

    def _require_task_spec(self) -> Task:
        """Return _task_spec or raise if missing.

        Returns:
            The task spec.

        Raises:
            ValueError: If _task_spec is None.
        """
        if self._task_spec is None:
            raise ValueError("MutableContent has no task spec")
        return self._task_spec

    @staticmethod
    def from_task_spec(task_spec: Task) -> MutableContent:
        """Build MutableContent from a Task (copy of spec, yaml_lines as _yaml).

        Args:
            task_spec: Task to wrap for editing.

        Returns:
            MutableContent instance.
        """
        mc = MutableContent(
            _yaml=task_spec.yaml_lines,
            _task_spec=deepcopy(task_spec),
        )
        return mc

    def set_task_name(self, task_name: str) -> MutableContent:
        """Set task name and refresh _yaml; return self for chaining.

        Args:
            task_name: New task name.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        spec.name = task_name
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def get_task_name(self) -> str | None:
        """Return current task name or None.

        Returns:
            Task name or None.
        """
        return self._task_spec.name if self._task_spec else None

    def omit_task_name(self) -> MutableContent:
        """Clear task name and refresh _yaml; return self for chaining.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        spec.name = None
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def set_module_name(self, module_name: str) -> MutableContent:
        """Set module (FQCN) and refresh _yaml; return self for chaining.

        Args:
            module_name: New module FQCN.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        original_module = deepcopy(spec.module)
        spec.module = module_name
        self._yaml = spec.yaml(original_module=original_module)
        spec.yaml_lines = self._yaml
        return self

    def replace_key(self, old_key: str, new_key: str) -> MutableContent:
        """Replace a task option key and refresh _yaml.

        Args:
            old_key: Existing option key.
            new_key: New option key.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        if old_key in spec.options:
            value = spec.options[old_key]
            spec.options.pop(old_key)
            spec.options[new_key] = value
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def replace_value(self, old_value: str, new_value: str) -> MutableContent:
        """Replace a task option value and refresh _yaml.

        Args:
            old_value: Value to match.
            new_value: Replacement value.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        original_new_value = deepcopy(new_value)
        need_restore = False
        keys_to_be_restored = []
        if isinstance(new_value, str):
            new_value = DoubleQuotedScalarString(new_value)
            need_restore = True
        for k, v in spec.options.items():
            if type(v).__name__ != type(old_value).__name__:
                continue
            if v != old_value:
                continue
            spec.options[k] = new_value
            keys_to_be_restored.append(k)
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        if need_restore:
            for k, _ in spec.options.items():
                if k in keys_to_be_restored:
                    spec.options[k] = original_new_value
        return self

    def remove_key(self, key: str) -> MutableContent:
        """Remove a task option key and refresh _yaml.

        Args:
            key: Option key to remove.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        if key in spec.options:
            spec.options.pop(key)
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def set_new_module_arg_key(self, key: str, value: YAMLValue) -> MutableContent:
        """Add or set a module argument and refresh _yaml.

        Args:
            key: Module argument key.
            value: Module argument value.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        original_value = deepcopy(value)
        need_restore = False
        if isinstance(value, str):
            value = DoubleQuotedScalarString(value)
            need_restore = True
        spec.module_options[key] = value
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        if need_restore:
            spec.module_options[key] = original_value
        return self

    def remove_module_arg_key(self, key: str) -> MutableContent:
        """Remove a module argument and refresh _yaml.

        Args:
            key: Module argument key to remove.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        if key in spec.module_options:
            spec.module_options.pop(key)
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def replace_module_arg_key(self, old_key: str, new_key: str) -> MutableContent:
        """Replace a module argument key and refresh _yaml.

        Args:
            old_key: Existing module argument key.
            new_key: New module argument key.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        if old_key in spec.module_options:
            value = spec.module_options[old_key]
            spec.module_options.pop(old_key)
            spec.module_options[new_key] = value
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        return self

    def replace_module_arg_value(
        self, key: str = "", old_value: YAMLValue = None, new_value: YAMLValue = None
    ) -> MutableContent:
        """Replace a module argument value and refresh _yaml.

        Args:
            key: Module argument key (optional; if empty, match all keys).
            old_value: Value to match.
            new_value: Replacement value.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        original_new_value = deepcopy(new_value)
        need_restore = False
        keys_to_be_restored = []
        if isinstance(new_value, str):
            new_value = DoubleQuotedScalarString(new_value)
            need_restore = True
        for k in spec.module_options:
            # if `key` is specified, skip other keys
            if key and k != key:
                continue
            value = spec.module_options[k]
            if type(value).__name__ == type(old_value).__name__ and value == old_value:
                spec.module_options[k] = new_value
                keys_to_be_restored.append(k)
        self._yaml = spec.yaml()
        spec.yaml_lines = self._yaml
        if need_restore:
            for k in spec.module_options:
                if k in keys_to_be_restored:
                    spec.module_options[k] = original_new_value
        return self

    def replace_with_dict(self, new_dict: YAMLDict) -> MutableContent:
        """Replace the entire task spec with a new dict and refresh _yaml.

        Args:
            new_dict: New task block dict.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        from .model_loader import load_task

        yaml_lines = ariyaml.dump([new_dict])
        new_task = load_task(
            path=spec.defined_in,
            index=spec.index,
            task_block_dict=cast(dict[str, object], new_dict),
            task_jsonpath=spec.jsonpath,
            role_name=spec.role,
            collection_name=spec.collection,
            collections_in_play=spec.collections_in_play,
            play_index=spec.play_index,
            yaml_lines=yaml_lines,
        )
        self._yaml = yaml_lines
        self._task_spec = new_task
        return self

    def replace_module_arg_with_dict(self, new_dict: YAMLDict) -> MutableContent:
        """Replace the entire module arguments dict and refresh _yaml.

        Args:
            new_dict: New module arguments dict.

        Returns:
            Self for chaining.
        """
        spec = self._require_task_spec()
        spec.module_options = new_dict
        self._yaml = spec.yaml()
        return self

    # this keeps original contents like comments, indentation
    # and quotes for string as much as possible
    def yaml(self) -> str:
        """Return current YAML string (preserves comments, indentation, quotes).

        Returns:
            Current YAML string.
        """
        return self._yaml

    # this makes a yaml from task contents such as spec.module,
    # spec.options, spec.module_options in a fixed format
    # NOTE: this will lose comments and indentations in the original YAML
    def formatted_yaml(self) -> str:
        """Return formatted YAML from task spec (may lose comments/indentation).

        Returns:
            Formatted YAML string from task spec.
        """
        return self._require_task_spec().formatted_yaml()


@dataclass
class TaskFile(Object, Resolvable):
    """Task file (tasks/main.yml, etc.) with tasks and metadata.

    Attributes:
        type: Always "taskfile".
        name: Task file name.
        defined_in: Path to the file.
        key: Unique key for lookup.
        local_key: Local key within role/collection.
        tasks: List of Task or task keys.
        role: Role name if in a role.
        collection: Collection name.
        yaml_lines: Raw YAML content.
        used_in: Paths where this task file is used.
        annotations: Annotation dict.
        variables: Variables available.
        module_defaults: Module defaults.
        options: Task file options.
        task_loading: Task loading metadata.
    """

    type: str = "taskfile"
    name: str = ""
    defined_in: str = ""
    key: str = ""
    local_key: str = ""
    tasks: list[Task | str] = field(default_factory=list)
    # role name of this task file
    # this might be empty because a task file can be defined out of roles
    role: str = ""
    collection: str = ""

    yaml_lines: str = ""

    used_in: list[str] = field(default_factory=list)  # resolved later

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    variables: YAMLDict = field(default_factory=dict)
    module_defaults: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)

    task_loading: YAMLDict = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from task file identity via keyutil."""
        set_taskfile_key(self)

    def children_to_key(self) -> TaskFile:
        """Sort tasks by key and return self.

        Returns:
            Self.
        """
        task_keys = [t.key if isinstance(t, Task) else t for t in self.tasks]
        self.tasks = cast(list["Task | str"], sorted(task_keys))
        return self

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Return list of tasks as resolver targets.

        Returns:
            List of tasks.
        """
        return list(self.tasks)


@dataclass
class Role(Object, Resolvable):
    """Ansible role with playbooks, task files, handlers, modules.

    Attributes:
        type: Always "role".
        name: Role name.
        defined_in: Path to the role.
        key: Unique key for lookup.
        local_key: Local key within collection.
        fqcn: Fully qualified collection name.
        metadata: Role metadata.
        collection: Collection name.
        playbooks: List of Playbook or keys.
        taskfiles: List of TaskFile or keys.
        handlers: List of Task handlers.
        modules: List of Module or keys.
        dependency: Role dependencies.
        requirements: Requirements metadata.
        source: Collection/scm/galaxy source.
        annotations: Annotation dict.
        default_variables: Default variables.
        variables: Variables.
        loop: Loop config.
        options: Role options.
    """

    type: str = "role"
    name: str = ""
    defined_in: str = ""
    key: str = ""
    local_key: str = ""
    fqcn: str = ""
    metadata: YAMLDict = field(default_factory=dict)
    collection: str = ""
    playbooks: list[Playbook | str] = field(default_factory=list)
    # 1 role can have multiple task yamls
    taskfiles: list[TaskFile | str] = field(default_factory=list)
    handlers: list[Task] = field(default_factory=list)
    # roles/xxxx/library/zzzz.py can be called as module zzzz
    modules: list[Module | str] = field(default_factory=list)
    dependency: YAMLDict = field(default_factory=dict)
    requirements: YAMLDict = field(default_factory=dict)

    source: str = ""  # collection/scm repo/galaxy

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    default_variables: YAMLDict = field(default_factory=dict)
    variables: YAMLDict = field(default_factory=dict)
    # key: loop_var (default "item"), value: list/dict of item value
    loop: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from role identity via keyutil."""
        set_role_key(self)

    def children_to_key(self) -> Role:
        """Sort modules, playbooks, taskfiles by key and return self.

        Returns:
            Self.
        """
        module_keys = [m.key if isinstance(m, Module) else m for m in self.modules]
        self.modules = cast(list["Module | str"], sorted(module_keys))

        playbook_keys = [p.key if isinstance(p, Playbook) else p for p in self.playbooks]
        self.playbooks = cast(list["Playbook | str"], sorted(playbook_keys))

        taskfile_keys = [tf.key if isinstance(tf, TaskFile) else tf for tf in self.taskfiles]
        self.taskfiles = cast(list["TaskFile | str"], sorted(taskfile_keys))
        return self

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Return taskfiles and modules as resolver targets.

        Returns:
            List of taskfiles and modules.
        """
        return cast(list["Resolvable | str"], list(self.taskfiles) + list(self.modules))


@dataclass
class RoleInPlay(Object, Resolvable):
    """Role reference within a play (roles: block).

    Attributes:
        type: Always "roleinplay".
        name: Role name.
        options: Role options.
        defined_in: Path to the playbook.
        role_index: Index in the roles list.
        play_index: Play index.
        role: Role name.
        collection: Collection name.
        resolved_name: Resolved FQCN.
        possible_candidates: Resolution candidates.
        annotations: Annotation dict.
        collections_in_play: Collections in scope.
        role_info: Resolved role metadata.
    """

    type: str = "roleinplay"
    name: str = ""
    options: YAMLDict = field(default_factory=dict)
    defined_in: str = ""
    role_index: int = -1
    play_index: int = -1

    role: str = ""
    collection: str = ""

    resolved_name: str = ""  # resolved later
    # candidates of resovled_name — (fqcn, defined_in_path)
    possible_candidates: list[tuple[str, str]] = field(default_factory=list)

    annotations: dict[str, YAMLValue] = field(default_factory=dict)
    collections_in_play: list[str] = field(default_factory=list)

    # embed this data when role is resolved
    role_info: YAMLDict = field(default_factory=dict)

    @property
    def resolver_targets(self) -> None:
        """No child targets to resolve.

        Returns:
            None.
        """
        return None


@dataclass
class Play(Object, Resolvable):
    """Ansible play with tasks, roles, handlers.

    Attributes:
        type: Always "play".
        name: Play name.
        defined_in: Path to the playbook.
        index: Play index.
        key: Unique key for lookup.
        local_key: Local key.
        role: Role name.
        collection: Collection name.
        import_module: Import module.
        import_playbook: Import playbook path.
        pre_tasks: Pre-tasks list.
        tasks: Tasks list.
        post_tasks: Post-tasks list.
        handlers: Handlers list.
        roles: RoleInPlay list.
        module_defaults: Module defaults.
        options: Play options.
        collections_in_play: Collections in scope.
        become: Privilege escalation.
        variables: Variables.
        vars_files: Vars file paths.
        jsonpath: Jsonpath to play.
        task_loading: Task loading metadata.
    """

    type: str = "play"
    name: str = ""
    defined_in: str = ""
    index: int = -1
    key: str = ""
    local_key: str = ""

    role: str = ""
    collection: str = ""
    import_module: str = ""
    import_playbook: str = ""
    pre_tasks: list[Task | str] = field(default_factory=list)
    tasks: list[Task | str] = field(default_factory=list)
    post_tasks: list[Task | str] = field(default_factory=list)
    handlers: list[Task | str] = field(default_factory=list)
    # not actual Role, but RoleInPlay defined in this playbook
    roles: list[RoleInPlay | str] = field(default_factory=list)
    module_defaults: YAMLValue = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)
    collections_in_play: list[str] = field(default_factory=list)
    become: BecomeInfo | None = None
    variables: YAMLDict = field(default_factory=dict)
    vars_files: list[str] = field(default_factory=list)

    jsonpath: str = ""

    task_loading: YAMLDict = field(default_factory=dict)

    def set_key(self, parent_key: str = "", parent_local_key: str = "") -> None:
        """Set key from play identity and parent via keyutil.

        Args:
            parent_key: Key of the parent object.
            parent_local_key: Local key of the parent.
        """
        set_play_key(self, parent_key, parent_local_key)

    def children_to_key(self) -> Play:
        """Sort pre_tasks, tasks, post_tasks, handlers by key and return self.

        Returns:
            Self.
        """
        pre_task_keys = [t.key if isinstance(t, Task) else t for t in self.pre_tasks]
        self.pre_tasks = cast(list["Task | str"], sorted(pre_task_keys))

        task_keys = [t.key if isinstance(t, Task) else t for t in self.tasks]
        self.tasks = cast(list["Task | str"], sorted(task_keys))

        post_task_keys = [t.key if isinstance(t, Task) else t for t in self.post_tasks]
        self.post_tasks = cast(list["Task | str"], sorted(post_task_keys))

        handler_task_keys = [t.key if isinstance(t, Task) else t for t in self.handlers]
        self.handlers = cast(list["Task | str"], sorted(handler_task_keys))
        return self

    @property
    def id(self) -> str:
        """Return stable id from defined_in and index.

        Returns:
            JSON string with path and index.
        """
        return json.dumps({"path": self.defined_in, "index": self.index})

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Return pre_tasks, tasks, and roles as resolver targets.

        Returns:
            List of pre_tasks, tasks, and roles.
        """
        return cast(
            list["Resolvable | str"],
            list(self.pre_tasks) + list(self.tasks) + list(self.roles),
        )


@dataclass
class Playbook(Object, Resolvable):
    """Ansible playbook with plays.

    Attributes:
        type: Always "playbook".
        name: Playbook name.
        defined_in: Path to the file.
        key: Unique key for lookup.
        local_key: Local key.
        yaml_lines: Raw YAML content.
        role: Role name.
        collection: Collection name.
        plays: List of Play or keys.
        used_in: Paths where this playbook is used.
        annotations: Annotation dict.
        variables: Variables.
        options: Playbook options.
    """

    type: str = "playbook"
    name: str = ""
    defined_in: str = ""
    key: str = ""
    local_key: str = ""

    yaml_lines: str = ""

    role: str = ""
    collection: str = ""

    plays: list[Play | str] = field(default_factory=list)

    used_in: list[str] = field(default_factory=list)  # resolved later

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    variables: YAMLDict = field(default_factory=dict)
    options: YAMLDict = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from playbook identity via keyutil."""
        set_playbook_key(self)

    def children_to_key(self) -> Playbook:
        """Sort plays by key and return self.

        Returns:
            Self.
        """
        play_keys = [play.key if isinstance(play, Play) else play for play in self.plays]
        self.plays = cast(list["Play | str"], sorted(play_keys))
        return self

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Return plays or roles+tasks as resolver targets.

        Returns:
            List of plays or roles and tasks.
        """
        if "plays" in self.__dict__:
            return cast(list["Resolvable | str"], self.plays)
        return cast(
            list["Resolvable | str"],
            list(getattr(self, "roles", [])) + list(getattr(self, "tasks", [])),
        )


class InventoryType:
    """Constants for inventory types (group_vars, host_vars).

    Attributes:
        GROUP_VARS_TYPE: Group vars inventory type.
        HOST_VARS_TYPE: Host vars inventory type.
        UNKNOWN_TYPE: Unknown inventory type.
    """

    GROUP_VARS_TYPE = "group_vars"
    HOST_VARS_TYPE = "host_vars"
    UNKNOWN_TYPE = ""


@dataclass
class Inventory(JSONSerializable):
    """Inventory (group_vars, host_vars) with variables.

    Attributes:
        type: Always "inventory".
        name: Inventory name.
        defined_in: Path to the inventory file.
        inventory_type: One of group_vars, host_vars.
        group_name: Group name when inventory_type is group_vars.
        host_name: Host name when inventory_type is host_vars.
        variables: Variables dict.
    """

    type: str = "inventory"
    name: str = ""
    defined_in: str = ""
    inventory_type: str = ""
    group_name: str = ""
    host_name: str = ""
    variables: YAMLDict = field(default_factory=dict)


# ADR-059: Severity, RuleTag, RuleMetadata now live in apme_engine.graph.types.
# Re-exported here so all existing consumers continue to work.
from apme_engine.engine.metadata_models import ActionGroupMetadata as ActionGroupMetadata  # noqa: E402
from apme_engine.engine.metadata_models import GalaxyArtifact as GalaxyArtifact  # noqa: E402
from apme_engine.engine.metadata_models import ModuleMetadata as ModuleMetadata  # noqa: E402
from apme_engine.engine.metadata_models import Repository as Repository  # noqa: E402
from apme_engine.engine.metadata_models import RepositoryCall as RepositoryCall  # noqa: E402
from apme_engine.engine.metadata_models import RoleMetadata as RoleMetadata  # noqa: E402
from apme_engine.engine.metadata_models import TaskFileMetadata as TaskFileMetadata  # noqa: E402
from apme_engine.engine.risk_models import Annotation as Annotation  # noqa: E402
from apme_engine.engine.risk_models import AnnotationCondition as AnnotationCondition  # noqa: E402
from apme_engine.engine.risk_models import AnnotationDetail as AnnotationDetail  # noqa: E402
from apme_engine.engine.risk_models import AttributeCondition as AttributeCondition  # noqa: E402
from apme_engine.engine.risk_models import CommandExecDetail as CommandExecDetail  # noqa: E402
from apme_engine.engine.risk_models import DefaultRiskType as DefaultRiskType  # noqa: E402
from apme_engine.engine.risk_models import FileChangeDetail as FileChangeDetail  # noqa: E402
from apme_engine.engine.risk_models import FindCondition as FindCondition  # noqa: E402
from apme_engine.engine.risk_models import FunctionCondition as FunctionCondition  # noqa: E402
from apme_engine.engine.risk_models import InboundTransferDetail as InboundTransferDetail  # noqa: E402
from apme_engine.engine.risk_models import KeyConfigChangeDetail as KeyConfigChangeDetail  # noqa: E402
from apme_engine.engine.risk_models import NetworkTransferDetail as NetworkTransferDetail  # noqa: E402
from apme_engine.engine.risk_models import OutboundTransferDetail as OutboundTransferDetail  # noqa: E402
from apme_engine.engine.risk_models import PackageInstallDetail as PackageInstallDetail  # noqa: E402
from apme_engine.engine.risk_models import RiskAnnotation as RiskAnnotation  # noqa: E402
from apme_engine.engine.risk_models import RiskAnnotationList as RiskAnnotationList  # noqa: E402
from apme_engine.engine.risk_models import RiskType as RiskType  # noqa: E402
from apme_engine.engine.risk_models import VariableAnnotation as VariableAnnotation  # noqa: E402
from apme_engine.engine.risk_models import _convert_to_bool as _convert_to_bool  # noqa: E402
from apme_engine.engine.risk_models import _RiskAnnotationChecker as _RiskAnnotationChecker  # noqa: E402
from apme_engine.engine.risk_models import filter_annotations_by_type as filter_annotations_by_type  # noqa: E402
from apme_engine.engine.risk_models import get_annotations_after as get_annotations_after  # noqa: E402
from apme_engine.engine.risk_models import search_risk_annotations as search_risk_annotations  # noqa: E402
from apme_engine.graph.types import ExecutableType as ExecutableType  # noqa: E402
from apme_engine.graph.types import RuleMetadata as RuleMetadata  # noqa: E402
from apme_engine.graph.types import RuleTag as RuleTag  # noqa: E402
from apme_engine.graph.types import Severity as Severity  # noqa: E402
