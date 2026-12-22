"""Repository, collection, and metadata models for the engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

from apme_engine.engine.keyutil import set_repository_key
from apme_engine.engine.models import (
    CallObject,
    Collection,
    File,
    Inventory,
    Module,
    Object,
    Playbook,
    Resolvable,
    Role,
    Task,
    TaskFile,
)
from apme_engine.graph.types import YAMLDict, YAMLValue


@dataclass
class Repository(Object, Resolvable):
    """Repository (project root) with playbooks, roles, modules, taskfiles.

    Attributes:
        type: Always "repository".
        name: Repository name.
        path: Repository path.
        key: Unique key for lookup.
        local_key: Local key.
        my_collection_name: Collection name if this is a collection repo.
        playbooks: List of Playbook or keys.
        roles: List of Role or keys.
        target_playbook_path: Target playbook for playbook scan.
        target_taskfile_path: Target taskfile for taskfile scan.
        requirements: Requirements metadata.
        installed_collections_path: Path to installed collections.
        installed_collections: List of Collection or keys.
        installed_roles_path: Path to installed roles.
        installed_roles: List of Role or keys.
        modules: List of Module or keys.
        taskfiles: List of TaskFile or keys.
        inventories: List of Inventory or keys.
        files: List of File or keys.
        version: Version string.
        annotations: Annotation dict.
    """

    type: str = "repository"
    name: str = ""
    path: str = ""
    key: str = ""
    local_key: str = ""

    # if set, this repository is a collection repository
    my_collection_name: str = ""

    playbooks: list[Playbook | str] = field(default_factory=list)
    roles: list[Role | str] = field(default_factory=list)

    # for playbook scan
    target_playbook_path: str = ""

    # for taskfile scan
    target_taskfile_path: str = ""

    requirements: YAMLDict = field(default_factory=dict)

    installed_collections_path: str = ""
    installed_collections: list[Collection | str] = field(default_factory=list)

    installed_roles_path: str = ""
    installed_roles: list[Role | str] = field(default_factory=list)
    modules: list[Module | str] = field(default_factory=list)
    taskfiles: list[TaskFile | str] = field(default_factory=list)

    inventories: list[Inventory | str] = field(default_factory=list)

    files: list[File | str] = field(default_factory=list)

    version: str = ""

    annotations: dict[str, YAMLValue] = field(default_factory=dict)

    def set_key(self) -> None:
        """Set key from repository identity via keyutil."""
        set_repository_key(self)

    def children_to_key(self) -> Repository:
        """Sort modules, playbooks, taskfiles, roles by key and return self.

        Returns:
            Self.
        """
        module_keys = [m.key if isinstance(m, Module) else m for m in self.modules]
        self.modules = cast(list["Module | str"], sorted(module_keys))

        playbook_keys = [p.key if isinstance(p, Playbook) else p for p in self.playbooks]
        self.playbooks = cast(list["Playbook | str"], sorted(playbook_keys))

        taskfile_keys = [tf.key if isinstance(tf, TaskFile) else tf for tf in self.taskfiles]
        self.taskfiles = cast(list["TaskFile | str"], sorted(taskfile_keys))

        role_keys = [r.key if isinstance(r, Role) else r for r in self.roles]
        self.roles = cast(list["Role | str"], sorted(role_keys))
        return self

    @property
    def resolver_targets(self) -> list[Resolvable | str]:
        """Return playbooks, roles, modules, installed_roles, installed_collections.

        Returns:
            List of resolver targets.
        """
        return cast(
            list["Resolvable | str"],
            list(self.playbooks)
            + list(self.roles)
            + list(self.modules)
            + list(self.installed_roles)
            + list(self.installed_collections),
        )


@dataclass
class RepositoryCall(CallObject):
    """Call target for a repository.

    Attributes:
        type: Always "repositorycall".
    """

    type: str = "repositorycall"


# inherit Repository just for convenience
# this is not a Repository but one or multiple Role / Collection
@dataclass
class GalaxyArtifact(Repository):
    """Galaxy artifact (Role or Collection) with search dicts for modules, tasks, etc.

    Attributes:
        type: "Role" or "Collection".
        module_dict: Map from key to Module for lookup.
        task_dict: Map from key to Task for lookup.
        taskfile_dict: Map from key to TaskFile for lookup.
        role_dict: Map from key to Role for lookup.
        playbook_dict: Map from key to Playbook for lookup.
        collection_dict: Map from key to Collection for lookup.
    """

    type: str = ""  # Role or Collection

    # make it easier to search a module
    module_dict: dict[str, Module] = field(default_factory=dict)
    # make it easier to search a task
    task_dict: dict[str, Task] = field(default_factory=dict)
    # make it easier to search a taskfile
    taskfile_dict: dict[str, TaskFile] = field(default_factory=dict)
    # make it easier to search a role
    role_dict: dict[str, Role] = field(default_factory=dict)
    # make it easier to search a playbook
    playbook_dict: dict[str, Playbook] = field(default_factory=dict)
    # make it easier to search a collection
    collection_dict: dict[str, Collection] = field(default_factory=dict)


@dataclass
class ModuleMetadata:
    """Metadata for an Ansible module (fqcn, type, name, version, hash).

    Attributes:
        fqcn: Fully qualified collection name.
        type: Module type.
        name: Module name.
        version: Version string.
        hash: Content hash.
        deprecated: Whether the module is deprecated.
    """

    fqcn: str = ""
    # arguments: list = field(default_factory=list)
    type: str = ""
    name: str = ""
    version: str = ""
    hash: str = ""
    deprecated: bool = False

    @staticmethod
    def from_module(m: Module, metadata: YAMLDict) -> ModuleMetadata:
        """Build ModuleMetadata from a Module and metadata dict.

        Args:
            m: The Module instance.
            metadata: Dict with type, name, version, hash keys.

        Returns:
            ModuleMetadata populated from the module and metadata.
        """
        mm = ModuleMetadata()
        for key in mm.__dict__:
            if hasattr(m, key):
                val = getattr(m, key, None)
                setattr(mm, key, val)

        mm.type = str(metadata.get("type", ""))
        mm.name = str(metadata.get("name", ""))
        mm.version = str(metadata.get("version", ""))
        mm.hash = str(metadata.get("hash", ""))
        return mm

    @staticmethod
    def from_routing(dst: str, metadata: YAMLDict) -> ModuleMetadata:
        """Build ModuleMetadata from routing destination and metadata (deprecated).

        Args:
            dst: FQCN destination.
            metadata: Dict with type, name, version, hash keys.

        Returns:
            ModuleMetadata with deprecated=True.
        """
        mm = ModuleMetadata()
        mm.fqcn = dst
        mm.type = str(metadata.get("type", ""))
        mm.name = str(metadata.get("name", ""))
        mm.version = str(metadata.get("version", ""))
        mm.hash = str(metadata.get("hash", ""))
        mm.deprecated = True
        return mm

    @staticmethod
    def from_dict(d: YAMLDict) -> ModuleMetadata:
        """Build ModuleMetadata from a dict.

        Args:
            d: Dict with fqcn, type, name, version, hash keys.

        Returns:
            ModuleMetadata populated from the dict.
        """
        mm = ModuleMetadata()
        mm.fqcn = str(d.get("fqcn", ""))
        mm.type = str(d.get("type", ""))
        mm.name = str(d.get("name", ""))
        mm.version = str(d.get("version", ""))
        mm.hash = str(d.get("hash", ""))
        return mm

    def __eq__(self, mm: object) -> bool:
        """Compare equality by fqcn, name, type, version, and hash.

        Args:
            mm: Object to compare (must be ModuleMetadata).

        Returns:
            True if equal, False otherwise.
        """
        if not isinstance(mm, ModuleMetadata):
            return False
        return (
            self.fqcn == mm.fqcn
            and self.name == mm.name
            and self.type == mm.type
            and self.version == mm.version
            and self.hash == mm.hash
        )


@dataclass
class RoleMetadata:
    """Metadata for an Ansible role.

    Attributes:
        fqcn: Fully qualified collection name.
        type: Role type.
        name: Role name.
        version: Version string.
        hash: Content hash.
    """

    fqcn: str = ""
    type: str = ""
    name: str = ""
    version: str = ""
    hash: str = ""

    @staticmethod
    def from_role(r: Role, metadata: YAMLDict) -> RoleMetadata:
        """Build RoleMetadata from a Role and metadata dict.

        Args:
            r: The Role instance.
            metadata: Dict with type, name, version, hash keys.

        Returns:
            RoleMetadata populated from the role and metadata.
        """
        rm = RoleMetadata()
        for key in rm.__dict__:
            if hasattr(r, key):
                val = getattr(r, key, None)
                setattr(rm, key, val)

        rm.type = str(metadata.get("type", ""))
        rm.name = str(metadata.get("name", ""))
        rm.version = str(metadata.get("version", ""))
        rm.hash = str(metadata.get("hash", ""))
        return rm

    @staticmethod
    def from_dict(d: YAMLDict) -> RoleMetadata:
        """Build RoleMetadata from a dict.

        Args:
            d: Dict with fqcn, type, name, version, hash keys.

        Returns:
            RoleMetadata populated from the dict.
        """
        rm = RoleMetadata()
        rm.fqcn = str(d.get("fqcn", ""))
        rm.type = str(d.get("type", ""))
        rm.name = str(d.get("name", ""))
        rm.version = str(d.get("version", ""))
        rm.hash = str(d.get("hash", ""))
        return rm

    def __eq__(self, rm: object) -> bool:
        """Compare equality by fqcn, name, type, version, and hash.

        Args:
            rm: Object to compare (must be RoleMetadata).

        Returns:
            True if equal, False otherwise.
        """
        if not isinstance(rm, RoleMetadata):
            return False
        return (
            self.fqcn == rm.fqcn
            and self.name == rm.name
            and self.type == rm.type
            and self.version == rm.version
            and self.hash == rm.hash
        )


@dataclass
class TaskFileMetadata:
    """Metadata for a task file.

    Attributes:
        key: Task file key.
        type: Task file type.
        name: Task file name.
        version: Version string.
        hash: Content hash.
    """

    key: str = ""
    type: str = ""
    name: str = ""
    version: str = ""
    hash: str = ""

    @staticmethod
    def from_taskfile(tf: TaskFile, metadata: YAMLDict) -> TaskFileMetadata:
        """Build TaskFileMetadata from a TaskFile and metadata dict.

        Args:
            tf: The TaskFile instance.
            metadata: Dict with type, name, version, hash keys.

        Returns:
            TaskFileMetadata populated from the task file and metadata.
        """
        tfm = TaskFileMetadata()
        for key in tfm.__dict__:
            if hasattr(tf, key):
                val = getattr(tf, key, None)
                setattr(tfm, key, val)

        tfm.type = str(metadata.get("type", ""))
        tfm.name = str(metadata.get("name", ""))
        tfm.version = str(metadata.get("version", ""))
        tfm.hash = str(metadata.get("hash", ""))
        return tfm

    @staticmethod
    def from_dict(d: YAMLDict) -> TaskFileMetadata:
        """Build TaskFileMetadata from a dict.

        Args:
            d: Dict with key, type, name, version, hash keys.

        Returns:
            TaskFileMetadata populated from the dict.
        """
        tfm = TaskFileMetadata()
        tfm.key = str(d.get("key", ""))
        tfm.type = str(d.get("type", ""))
        tfm.name = str(d.get("name", ""))
        tfm.version = str(d.get("version", ""))
        tfm.hash = str(d.get("hash", ""))
        return tfm

    def __eq__(self, tfm: object) -> bool:
        """Compare equality by key, name, type, version, and hash.

        Args:
            tfm: Object to compare (must be TaskFileMetadata).

        Returns:
            True if equal, False otherwise.
        """
        if not isinstance(tfm, TaskFileMetadata):
            return False
        return (
            self.key == tfm.key
            and self.name == tfm.name
            and self.type == tfm.type
            and self.version == tfm.version
            and self.hash == tfm.hash
        )


@dataclass
class ActionGroupMetadata:
    """Metadata for an action group (module group).

    Attributes:
        group_name: Name of the action group.
        group_modules: List of Module instances in the group.
        type: Group type.
        name: Group name.
        version: Version string.
        hash: Content hash.
    """

    group_name: str = ""
    group_modules: list[Module] = field(default_factory=list)
    type: str = ""
    name: str = ""
    version: str = ""
    hash: str = ""

    @staticmethod
    def from_action_group(
        group_name: str, group_modules: list[Module], metadata: YAMLDict
    ) -> ActionGroupMetadata | None:
        """Build ActionGroupMetadata from group name, modules, and metadata.

        Args:
            group_name: Name of the action group.
            group_modules: List of Module instances.
            metadata: Dict with type, name, version, hash keys.

        Returns:
            ActionGroupMetadata, or None if group_name or group_modules is empty.
        """
        if not group_name:
            return None

        if not group_modules:
            return None

        agm = ActionGroupMetadata()
        agm.group_name = group_name
        agm.group_modules = group_modules
        agm.type = str(metadata.get("type", ""))
        agm.name = str(metadata.get("name", ""))
        agm.version = str(metadata.get("version", ""))
        agm.hash = str(metadata.get("hash", ""))
        return agm

    @staticmethod
    def from_dict(d: YAMLDict) -> ActionGroupMetadata:
        """Build ActionGroupMetadata from a dict.

        Args:
            d: Dict with group_name, group_modules, type, name, version, hash keys.

        Returns:
            ActionGroupMetadata populated from the dict.
        """
        agm = ActionGroupMetadata()
        agm.group_name = str(d.get("group_name", ""))
        agm.group_modules = cast(list["Module"], d.get("group_modules", []))
        agm.type = str(d.get("type", ""))
        agm.name = str(d.get("name", ""))
        agm.version = str(d.get("version", ""))
        agm.hash = str(d.get("hash", ""))
        return agm

    def __eq__(self, agm: object) -> bool:
        """Compare equality by group_name, name, type, version, and hash.

        Args:
            agm: Object to compare (must be ActionGroupMetadata).

        Returns:
            True if equal, False otherwise.
        """
        if not isinstance(agm, ActionGroupMetadata):
            return False
        return (
            self.group_name == agm.group_name
            and self.name == agm.name
            and self.type == agm.type
            and self.version == agm.version
            and self.hash == agm.hash
        )
