"""Shared builders for the RAMClient risk-assessment test modules.

The risk-assessment tests build the same minimal ``Module``, ``Role``, ``TaskFile``,
``Task``, ``Collection``, ``Findings`` and ``RAMClient`` objects in several test modules.
Keeping one copy here means a change to the findings metadata shape is made once.
"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from apme_engine.engine.findings import Findings
from apme_engine.engine.models import Collection, Module, Role, Task, TaskFile, YAMLDict
from apme_engine.engine.risk_assessment_model import RAMClient

__all__ = [
    "build_client",
    "build_collection",
    "build_findings",
    "build_module",
    "build_role",
    "build_task",
    "build_taskfile",
]


def build_module(
    name: str = "mymod",
    fqcn: str = "ns.coll.mymod",
    defined_in: str = "lib/mymod.py",
    collection: str = "ns.coll",
) -> Module:
    """Build a minimal Module for registrar and search tests.

    Args:
        name: Short module name.
        fqcn: Fully qualified module name.
        defined_in: Path where the module is defined.
        collection: Collection the module belongs to.

    Returns:
        Configured Module instance.
    """
    mod = Module(name=name, fqcn=fqcn, collection=collection, defined_in=defined_in)
    mod.key = "module collection:" + collection + "#module:" + fqcn
    return mod


def build_role(
    name: str = "myrole",
    fqcn: str = "ns.coll.myrole",
    defined_in: str = "roles/myrole",
    collection: str = "ns.coll",
) -> Role:
    """Build a minimal Role for registrar and search tests.

    Args:
        name: Role name.
        fqcn: Fully qualified role name.
        defined_in: Path where the role is defined.
        collection: Collection the role belongs to.

    Returns:
        Configured Role instance.
    """
    role = Role(name=name, fqcn=fqcn, defined_in=defined_in, collection=collection)
    role.key = "role collection:" + collection + "#role:" + fqcn
    return role


def build_taskfile(taskfile_key: str = "taskfile collection:ns.coll#taskfile:tasks/main.yml") -> TaskFile:
    """Build a minimal TaskFile with the given key.

    Args:
        taskfile_key: Full taskfile key string.

    Returns:
        Configured TaskFile instance.
    """
    taskfile = TaskFile(name="main.yml", defined_in="tasks/main.yml", key=taskfile_key)
    return taskfile


def build_task(
    task_key: str = "task collection:ns.coll#task:[0]",
    task_name: str = "do thing",
    executable: str = "ns.coll.mymod",
    executable_type: str = "Module",
    defined_in: str = "tasks/main.yml",
) -> Task:
    """Build a minimal Task for search tests.

    Args:
        task_key: Full task key string.
        task_name: Human-readable task name.
        executable: Executable reference (module/role/taskfile).
        executable_type: One of Module, Role, TaskFile, or unknown.
        defined_in: Path where the task is defined.

    Returns:
        Configured Task instance.
    """
    task = Task(name=task_name, executable=executable, executable_type=executable_type, defined_in=defined_in)
    task.key = task_key
    return task


def build_collection(collection_name: str = "ns.coll") -> Collection:
    """Build a minimal Collection with the given name.

    Args:
        collection_name: Collection name.

    Returns:
        Configured Collection instance.
    """
    coll = Collection(name=collection_name)
    coll.key = "collection collection:" + collection_name
    return coll


def build_findings(
    type_name: str = "collection",
    target_name: str = "ns.coll",
    version: str = "1.0.0",
    hash_value: str = "abc123",
) -> Findings:
    """Build Findings with standard metadata and empty definitions.

    Args:
        type_name: Load type string.
        target_name: Target name string.
        version: Target version string.
        hash_value: Target content hash string.

    Returns:
        Findings instance with metadata set.
    """
    meta: YAMLDict = {"type": type_name, "name": target_name, "version": version, "hash": hash_value}
    return Findings(metadata=meta, root_definitions=cast(YAMLDict, {"definitions": {}, "mappings": {}}))


def build_client(root: Path) -> RAMClient:
    """Build a RAMClient rooted at the given directory.

    Args:
        root: Root directory for RAM data files.

    Returns:
        RAMClient with empty indices.
    """
    return RAMClient(root_dir=str(root))
