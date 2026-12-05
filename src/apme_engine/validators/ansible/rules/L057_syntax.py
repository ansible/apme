"""L057: Syntax check via ansible-playbook --syntax-check."""

import configparser
import errno
import json
import os
import posixpath
import re
import shlex
import subprocess
import tempfile
from collections import defaultdict, deque
from collections.abc import Mapping
from pathlib import Path
from typing import cast

import yaml

from apme_engine.molecule import MoleculeAssessmentLimitError, molecule_runtime_exclusions
from apme_engine.validators.ansible.rules.M001_M004_introspect import _trusts_project_code

RULE_ID = "L057"

_MAX_SOURCE_BYTES = 1024 * 1024
_MAX_YAML_NODES = 50_000
_MAX_YAML_DEPTH = 128
_MAX_IMPORT_FILES = 4096
_MAX_IMPORT_BYTES = 32 * 1024 * 1024
_MAX_IMPORT_NODES = 200_000
_IMPORT_TASKS = frozenset({"import_tasks", "ansible.builtin.import_tasks", "ansible.legacy.import_tasks"})
_IMPORT_PLAYS = frozenset({"import_playbook", "ansible.builtin.import_playbook", "ansible.legacy.import_playbook"})
_IMPORT_ROLES = frozenset({"import_role", "ansible.builtin.import_role", "ansible.legacy.import_role"})
_TASK_SECTIONS = frozenset({"tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"})

_TASK_DIRS = {"tasks", "handlers"}
_PLAY_KEYS = frozenset(
    {
        "hosts",
        "tasks",
        "pre_tasks",
        "post_tasks",
        "handlers",
        "roles",
        *_IMPORT_PLAYS,
    }
)
_PLAY_MARKER = re.compile(
    r"^(?:-\s+| {0,2})(?:hosts|tasks|pre_tasks|post_tasks|handlers|roles|"
    r"(?:ansible\.(?:builtin|legacy)\.)?import_playbook)\s*:",
    re.MULTILINE,
)
# Superset of the keys a play can be recognized by: quoted keys, flow style, and
# explicit key syntax all still contain the bare word, so a document without any
# of them cannot be a playbook and never needs parsing.
_PLAY_TOKENS = re.compile(r"\b(?:hosts|tasks|pre_tasks|post_tasks|handlers|roles|import_playbook)\b")

_PLAY_STRUCTURE_PATTERNS = (
    "is not a valid attribute for a play",
    "hosts is not set",
    "a play is missing",
    "playbook must be a list of plays",
)


class _BoundedLoader(yaml.SafeLoader):
    """Compose inert YAML with limits enforced before recursive allocation."""

    def __init__(self, source: str, limit: int) -> None:
        """Initialize per-document traversal limits.

        Args:
            source: Untrusted YAML source, already bounded in size.
            limit: Remaining node allowance for this document.
        """
        super().__init__(source)
        self.nodes = 0
        self.depth = 0
        self.limit = limit

    def compose_node(self, parent: yaml.Node | None, index: object) -> yaml.Node:
        """Charge nodes and nesting before composing children or aliases.

        Args:
            parent: Parent YAML node.
            index: Mapping key or sequence offset supplied by PyYAML.

        Returns:
            An inert YAML node retaining aliases without expanding them.

        Raises:
            yaml.YAMLError: If composition exceeds its assessment limits.
        """
        self.nodes += 1
        if self.nodes > self.limit or self.depth >= _MAX_YAML_DEPTH:
            raise yaml.YAMLError("Static import assessment exceeds YAML limits")
        self.depth += 1
        try:
            return cast(yaml.Node, super().compose_node(parent, cast(int, index)))
        finally:
            self.depth -= 1


def _load_yaml(source: str, budget: list[int] | None = None) -> yaml.Node | None:
    """Parse bounded YAML without constructing tagged objects.

    Args:
        source: Unrendered YAML source.
        budget: Optional shared remaining node allowance for import assessment.

    Returns:
        Composed document, or None for an empty document.

    Raises:
        yaml.YAMLError: If source or parsing exceeds assessment limits.
    """
    if len(source.encode("utf-8")) > _MAX_SOURCE_BYTES:
        raise yaml.YAMLError("Static import source exceeds assessment limits")
    loader = _BoundedLoader(source, min(_MAX_YAML_NODES, budget[0]) if budget is not None else _MAX_YAML_NODES)
    try:
        return loader.get_single_node()
    finally:
        if budget is not None:
            budget[0] = max(0, budget[0] - loader.nodes)
        loader.dispose()


def _static_imports(source: str, budget: list[int], task_imports: set[str] | None = None) -> tuple[set[str], bool]:
    """Collect static imports only from executable YAML scopes.

    Args:
        source: Playbook or task-file YAML, with tags left inert.
        budget: Shared node allowance across all imported files.
        task_imports: Optional output set identifying task imports, whose relative
            resolution can depend on an invoking include stack.

    Returns:
        Literal import targets and whether any import cannot be assessed.
    """
    imports: set[str] = set()
    unknown = False
    mappings: dict[int, dict[str, yaml.Node]] = {}
    active: set[int] = set()
    remaining = _MAX_YAML_NODES

    def entries(node: yaml.Node | None) -> dict[str, yaml.Node]:
        """Read effective mappings with bounded, memoized YAML merge handling.

        Args:
            node: Mapping node, possibly containing merge aliases.

        Returns:
            Effective keys and their source nodes.

        Raises:
            yaml.YAMLError: If merges cycle or exceed the work allowance.
        """
        nonlocal remaining
        if not isinstance(node, yaml.MappingNode):
            return {}
        if id(node) in active:
            raise yaml.YAMLError("Cyclic static import mapping")
        if id(node) in mappings:
            return mappings[id(node)]
        active.add(id(node))
        result: dict[str, yaml.Node] = {}
        for key, value in node.value:
            if isinstance(key, yaml.ScalarNode) and key.value == "<<":
                layers = value.value if isinstance(value, yaml.SequenceNode) else [value]
                for layer in reversed(layers):
                    merged = entries(layer)
                    remaining -= len(merged)
                    if remaining < 0:
                        raise yaml.YAMLError("Static import merges exceed assessment limits")
                    result.update(merged)
        remaining -= len(node.value)
        if remaining < 0:
            raise yaml.YAMLError("Static import mappings exceed assessment limits")
        result.update(
            (key.value, value) for key, value in node.value if isinstance(key, yaml.ScalarNode) and key.value != "<<"
        )
        active.remove(id(node))
        mappings[id(node)] = result
        return result

    def words_args(words: list[str]) -> dict[str, yaml.Node]:
        """Normalize literal key/value arguments and free-form filenames.

        Args:
            words: Shell-split argument words; no shell or template is evaluated.

        Returns:
            Normalized arguments with free-form words assigned to _raw_params.
        """
        result: dict[str, yaml.Node] = {}
        raw: list[str] = []
        for word in words:
            if "=" in word:
                key, value = word.split("=", 1)
                result[key] = yaml.ScalarNode("tag:yaml.org,2002:str", value)
            else:
                raw.append(word)
        if raw:
            result["_raw_params"] = yaml.ScalarNode("tag:yaml.org,2002:str", " ".join(raw))
        return result

    def arguments(value: yaml.Node | None) -> dict[str, yaml.Node]:
        """Normalize direct argument mappings or scalar key/value syntax.

        Args:
            value: Module arguments before task-level args are merged.

        Returns:
            Literal argument nodes.
        """
        nonlocal unknown
        if value is None or value.tag == "tag:yaml.org,2002:null":
            return {}
        if isinstance(value, yaml.MappingNode):
            return dict(entries(value))
        if isinstance(value, yaml.ScalarNode) and value.tag == "tag:yaml.org,2002:str":
            if any(marker in value.value for marker in ("{{", "{%", "{#", "\\")):
                unknown = True
                return {}
            if "=" not in value.value and not any(quote in value.value for quote in ("'", '"')):
                # Ansible preserves raw filename spacing (including trailing
                # and repeated spaces) after removing leading separator spaces.
                return {"_raw_params": yaml.ScalarNode("tag:yaml.org,2002:str", value.value.lstrip(" "))}
            return words_args(shlex.split(value.value))
        unknown = True
        return {}

    def target(direct: dict[str, yaml.Node], args: yaml.Node | None = None) -> None:
        """Apply Ansible's direct-argument and raw-parameter precedence.

        Args:
            direct: Normalized direct arguments, which override task-level args.
            args: Lower-priority task-level argument mapping.
        """
        nonlocal unknown
        values = dict(entries(args))
        if args is not None and not isinstance(args, yaml.MappingNode) and args.tag != "tag:yaml.org,2002:null":
            unknown = True
        values.update(direct)
        raw = values.get("_raw_params")
        raw_empty = (
            raw is None
            or raw.tag == "tag:yaml.org,2002:null"
            or (
                isinstance(raw, yaml.ScalarNode)
                and (
                    not raw.value
                    or (raw.tag == "tag:yaml.org,2002:bool" and raw.value.lower() in {"false", "no", "off"})
                )
            )
        )
        selected = values.get("file") if raw_empty else raw
        if isinstance(selected, yaml.ScalarNode) and selected.tag == "tag:yaml.org,2002:str" and selected.value:
            imports.add(selected.value)
            if task_imports is not None:
                task_imports.add(selected.value)
        else:
            unknown = True

    try:
        document = _load_yaml(source, budget)
        pending = list(document.value) if isinstance(document, yaml.SequenceNode) else [document]
        seen: set[int] = set()
        while pending:
            scope = pending.pop()
            if scope is None or id(scope) in seen:
                continue
            seen.add(id(scope))
            values = entries(scope)
            if _IMPORT_ROLES.intersection(values) or (
                "roles" in values
                and values["roles"].tag != "tag:yaml.org,2002:null"
                and not (isinstance(values["roles"], yaml.SequenceNode) and not values["roles"].value)
            ):
                # Static roles load tasks, handlers and dependencies. Without
                # a complete role invocation index their closure is unknown.
                unknown = True
            for action in _IMPORT_PLAYS:
                if action in values:
                    value = values[action]
                    if isinstance(value, yaml.ScalarNode) and value.tag == "tag:yaml.org,2002:str" and value.value:
                        imports.add(value.value)
                    else:
                        unknown = True
            for action in _IMPORT_TASKS:
                if action in values:
                    target(arguments(values[action]), values.get("args"))
            for action_key in ("action", "local_action"):
                action_node = values.get(action_key)
                if isinstance(action_node, yaml.MappingNode):
                    action_args = entries(action_node)
                    module = action_args.get("module")
                    if isinstance(module, yaml.ScalarNode):
                        if "\\" in module.value:
                            unknown = True
                            continue
                        words = shlex.split(module.value)
                        if words and words[0] in _IMPORT_TASKS:
                            direct = {key: value for key, value in action_args.items() if key not in {"module", "args"}}
                            tail = module.value.lstrip(" ")[len(words[0]) :].lstrip(" ")
                            direct.update(arguments(yaml.ScalarNode("tag:yaml.org,2002:str", tail)))
                            direct.update(arguments(action_args.get("args")))
                            target(direct, values.get("args"))
                        elif words and words[0] in _IMPORT_ROLES:
                            unknown = True
                elif isinstance(action_node, yaml.ScalarNode):
                    if "\\" in action_node.value:
                        unknown = True
                        continue
                    words = shlex.split(action_node.value)
                    if words and words[0] in _IMPORT_TASKS:
                        tail = action_node.value.lstrip(" ")[len(words[0]) :].lstrip(" ")
                        target(arguments(yaml.ScalarNode("tag:yaml.org,2002:str", tail)), values.get("args"))
                    elif words and words[0] in _IMPORT_ROLES:
                        unknown = True
            for section in _TASK_SECTIONS:
                child = values.get(section)
                if isinstance(child, yaml.SequenceNode):
                    pending.extend(child.value)
        return imports, unknown
    except (yaml.YAMLError, ValueError, RecursionError):
        return imports, True


def _is_symlink_cycle(path: Path) -> bool:
    """Return True if the path resolves through an unresolvable symlink cycle.

    ``Path.resolve()`` raised ``RuntimeError`` for symlink cycles before Python
    3.13 and silently returns the looping path afterwards, which would let an
    unknown import masquerade as a resolved dependency. ``stat()`` still reports
    ``ELOOP`` for the cycle on every supported interpreter.

    Args:
        path: Candidate import target.

    Returns:
        True if the path is a symbolic link that loops on itself.
    """
    try:
        path.stat()
    except OSError as error:
        return error.errno == errno.ELOOP
    return False


def _excluded_importers(
    playbooks: list[Path], root: Path, static_paths: frozenset[str], files: Mapping[str, bytes]
) -> tuple[set[str], set[str]]:
    """Propagate static-only exclusions backwards over a bounded import graph.

    Args:
        playbooks: Runtime candidates found on disk.
        root: Uploaded project root.
        static_paths: Scenario playbooks and their Native-discovered imports.
        files: Complete uploaded snapshot used for dependency reads.

    Returns:
        Excluded paths and paths whose closure could not be assessed completely.
    """
    scenario_dirs = {
        posixpath.dirname(name) for name in files if posixpath.basename(name) in {"molecule.yml", "molecule.yaml"}
    }
    if not static_paths and not scenario_dirs:
        return set(), set()
    lexical_root = root.absolute()
    root = root.resolve()
    parents: dict[str, set[str]] = defaultdict(set)
    blocked = set(static_paths)
    incomplete: set[str] = set()
    imported_task_files: set[str] = set()
    relative_task_sources: set[str] = set()
    entrypoints = {path.absolute().relative_to(lexical_root).as_posix() for path in playbooks}
    pending = deque(sorted(entrypoints))
    visited: set[str] = set()
    remaining_bytes = _MAX_IMPORT_BYTES
    budget = [_MAX_IMPORT_NODES]

    def scenario_content(name: str) -> bool:
        """Check indexed ancestors without scanning every scenario per import.

        Args:
            name: Normalized project-relative file path.

        Returns:
            Whether a parent directory contains scenario configuration.
        """
        directory = posixpath.dirname(name)
        while directory:
            if directory in scenario_dirs:
                return True
            directory = posixpath.dirname(directory)
        return "" in scenario_dirs

    while pending:
        name = pending.popleft()
        if name in visited:
            continue
        visited.add(name)
        if name in blocked or scenario_content(name):
            blocked.add(name)
            continue
        source = files.get(name)
        if source is None:
            incomplete.add(name)
            continue
        materialized = (root / name).resolve()
        if not materialized.is_relative_to(root):
            incomplete.add(name)
            continue
        materialized_name = materialized.relative_to(root).as_posix()
        if materialized_name in static_paths or scenario_content(materialized_name):
            blocked.add(name)
            continue
        remaining_bytes -= len(source)
        if len(visited) > _MAX_IMPORT_FILES or remaining_bytes < 0 or len(source) > _MAX_SOURCE_BYTES:
            incomplete.add(name)
            continue
        task_imports: set[str] = set()
        targets, unknown = _static_imports(source.decode("utf-8", errors="replace"), budget, task_imports)
        if unknown:
            incomplete.add(name)
        for raw in targets:
            if any(marker in raw for marker in ("{{", "{%", "{#", "$", "~", "\\")):
                incomplete.add(name)
                continue
            if raw in task_imports and not Path(raw).is_absolute():
                relative_task_sources.add(name)
                # Ansible resolves nested task imports using the invoking
                # include stack, not necessarily this file's physical parent.
                # Even an existing sibling or ancestor is insufficient proof.
                if name not in entrypoints:
                    incomplete.add(name)
            try:
                candidate = Path(raw) if Path(raw).is_absolute() else root / posixpath.dirname(name) / raw
                if _is_symlink_cycle(candidate):
                    incomplete.add(name)
                    continue
                candidate = candidate.resolve()
            except (OSError, RuntimeError, ValueError):
                incomplete.add(name)
                continue
            if not candidate.is_relative_to(root):
                incomplete.add(name)
                continue
            dependency = candidate.relative_to(root).as_posix()
            dependencies = {dependency}
            if dependency not in files and not Path(raw).is_absolute():
                if raw in task_imports:
                    incomplete.add(name)
                # Ansible can fall back to enclosing include/playbook bases.
                # Shared files lack invocation metadata here, so inspect each
                # existing ancestor candidate rather than guessing one base.
                directory = posixpath.dirname(name)
                while directory:
                    directory = posixpath.dirname(directory)
                    try:
                        fallback_path = root / directory / raw
                        if _is_symlink_cycle(fallback_path):
                            incomplete.add(name)
                            continue
                        fallback = fallback_path.resolve()
                    except (OSError, RuntimeError, ValueError):
                        incomplete.add(name)
                        continue
                    if fallback.is_relative_to(root):
                        fallback_name = fallback.relative_to(root).as_posix()
                        if fallback_name in files:
                            dependencies.add(fallback_name)
                if len(dependencies) == 1 and re.fullmatch(r"\w+\.\w+\.\w+(?:\.\w+)*", raw):
                    # Collection-qualified imports need unavailable loader context.
                    incomplete.add(name)
                    continue
            for dependency in dependencies:
                parents[dependency].add(name)
                if raw in task_imports:
                    imported_task_files.add(dependency)
                if dependency in files or dependency in static_paths or scenario_content(dependency):
                    pending.append(dependency)
    # Candidate discovery is heuristic: a task file can also look like a
    # playbook. An incoming task-import edge still makes its relative imports
    # caller-dependent, even if it was parsed earlier as a candidate.
    incomplete.update(imported_task_files & relative_task_sources)
    for excluded in (blocked, incomplete):
        pending.extend(excluded)
        while pending:
            for parent in parents.get(pending.popleft(), ()):
                if parent not in excluded:
                    excluded.add(parent)
                    pending.append(parent)
    return blocked | incomplete, incomplete


def _is_task_file(path: Path) -> bool:
    """Return True if the file lives in a tasks/ or handlers/ directory.

    Args:
        path: File path to check.

    Returns:
        True if the file's immediate parent directory matches a known task directory.
    """
    return path.parent.name in _TASK_DIRS


def _is_play_structure_error(stderr: str) -> bool:
    """Return True if the error is about play structure (expected for task files).

    Args:
        stderr: Captured stderr from ansible-playbook --syntax-check.

    Returns:
        True if the error matches a known play-structure pattern.
    """
    lower = stderr.lower()
    return any(p in lower for p in _PLAY_STRUCTURE_PATTERNS)


def _find_playbooks(root: Path) -> list[Path]:
    """Return paths to YAML files that look like playbooks.

    Args:
        root: Root directory to search.

    Returns:
        List of paths to playbook-like YAML files.
    """
    # Candidate detection is a text prefilter first; only documents that could
    # contain a play are parsed.
    playbooks = []
    resolved_root = root.resolve()
    for ext in ("*.yml", "*.yaml"):
        for path in sorted(root.rglob(ext)):
            if not path.is_file() or not path.resolve().is_relative_to(resolved_root):
                continue
            try:
                with path.open("rb") as stream:
                    text = stream.read(_MAX_SOURCE_BYTES + 1).decode("utf-8", errors="replace")
                if _looks_like_playbook(text):
                    playbooks.append(path)
            except OSError:
                pass
    return playbooks


def _looks_like_playbook(text: str) -> bool:
    """Recognize runtime syntax candidates without confusing config with plays.

    BaseLoader treats Ansible YAML tags as inert data. A document without any
    play key token is rejected before parsing, so scanning a project is dominated
    by the file read rather than by a full YAML load per file. Malformed
    candidates with play markers are retained so the syntax checker can
    diagnose them.
    Import-only playbooks are candidates too; dispatch separately excludes
    Molecule content so those files receive static Native checks instead.

    Args:
        text: YAML document source.

    Returns:
        Whether the document is a playbook or a malformed playbook candidate.
    """
    if not _PLAY_TOKENS.search(text):
        return False
    try:
        document = _load_yaml(text)
    except (yaml.YAMLError, RecursionError):
        return bool(_PLAY_MARKER.search(text))
    if isinstance(document, yaml.MappingNode):
        return any(isinstance(key, yaml.ScalarNode) and key.value == "hosts" for key, _ in document.value)
    plays = document.value if isinstance(document, yaml.SequenceNode) else [document]
    return any(
        isinstance(play, yaml.MappingNode)
        and any(isinstance(key, yaml.ScalarNode) and key.value in _PLAY_KEYS for key, _ in play.value)
        for play in plays
    )


def _molecule_directories(root: Path) -> frozenset[Path]:
    """Collect directories holding Molecule scenario configuration once per run.

    Args:
        root: Uploaded project root.

    Returns:
        Directories containing a scenario config file.
    """
    return frozenset(
        path.parent for name in ("molecule.yml", "molecule.yaml") for path in root.rglob(name) if path.is_file()
    )


def _is_molecule_content(path: Path, molecule_dirs: frozenset[Path]) -> bool:
    """Identify scenario content that must receive only static file checks.

    Args:
        path: Candidate playbook.
        molecule_dirs: Scenario directories discovered under the project root.

    Returns:
        Whether an ancestor contains Molecule config.
    """
    return any(directory in molecule_dirs for directory in path.parents)


_MAX_CONFIG_BYTES = 64 * 1024
# Only these [defaults] settings are carried from a project ansible.cfg into the
# isolated configuration; anything else (plugin paths, inventory, callbacks)
# can make Ansible import project Python during --syntax-check.
_CARRIED_PATH_KEYS = (
    ("roles_path", ("roles_path",)),
    ("collections_path", ("collections_path", "collections_paths")),
)
_UNSAFE_PATH_CHARS = frozenset("~$%;#")


def _project_search_paths(root: Path) -> tuple[dict[str, list[str]], list[str]]:
    """Read role and collection search paths from the project ansible.cfg.

    Ansible reads ``ansible.cfg`` from the working directory, which L057 sets to
    the project root. Relative entries resolve against that directory, as
    Ansible does. Entries that would expand (``~``, ``$VAR``), would change
    meaning when rewritten (``%``, ``;``, ``#``), or resolve outside the project
    are dropped.

    Args:
        root: Uploaded project root.

    Returns:
        Carried settings mapped to absolute in-project paths, and the names of
        settings that had at least one entry dropped.
    """
    config_path = root / "ansible.cfg"
    carried: dict[str, list[str]] = {}
    dropped: list[str] = []
    try:
        if not config_path.is_file() or config_path.stat().st_size > _MAX_CONFIG_BYTES:
            return carried, dropped
        text = config_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return carried, dropped
    parser = configparser.ConfigParser(interpolation=None, strict=False, inline_comment_prefixes=(";",))
    try:
        parser.read_string(text)
    except configparser.Error:
        return carried, dropped
    if not parser.has_section("defaults"):
        return carried, dropped
    resolved_root = root.resolve()
    for setting, spellings in _CARRIED_PATH_KEYS:
        raw = next((parser.get("defaults", key) for key in spellings if parser.has_option("defaults", key)), None)
        if raw is None:
            continue
        kept: list[str] = []
        lossy = False
        for entry in re.split(r"[:\n]", raw):
            entry = entry.strip()
            if not entry:
                continue
            if _UNSAFE_PATH_CHARS.intersection(entry) or any(ord(char) < 32 for char in entry):
                lossy = True
                continue
            resolved = (config_path.parent / entry).resolve()
            if resolved != resolved_root and not resolved.is_relative_to(resolved_root):
                lossy = True
                continue
            kept.append(str(resolved))
        if lossy:
            dropped.append(setting)
        if kept:
            carried[setting] = kept
    return carried, dropped


def _write_isolated_config(directory: Path, carried: Mapping[str, list[str]]) -> Path:
    """Write the configuration L057 runs Ansible with instead of the project's.

    Args:
        directory: Private temporary directory owned by this check.
        carried: In-project search paths kept from the project configuration.

    Returns:
        Path of the written ``ansible.cfg``.
    """
    lines = ["[defaults]"]
    lines.extend(f"{setting} = {os.pathsep.join(paths)}" for setting, paths in carried.items())
    config = directory / "ansible.cfg"
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return config


def _is_role_directory(directory: Path) -> bool:
    """Return whether a directory is a role that cannot be a playbook basedir.

    Ansible adds ``<basedir>/*_plugins`` for every playbook it loads, including
    ``import_playbook`` targets of any name; a role's plugin directories are
    only added when the role is used. A directory under ``roles/`` qualifies
    only when none of its top-level files, hidden or not and whatever their
    extension, could be loaded as a playbook.

    Args:
        directory: Directory containing a ``*_plugins`` subdirectory.

    Returns:
        True when the directory is a role without top-level playbook candidates.
    """
    if directory.parent.name != "roles":
        return False
    try:
        entries = list(directory.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            if entry.is_dir():
                continue
            with entry.open("rb") as stream:
                data = stream.read(_MAX_SOURCE_BYTES + 1)
        except OSError:
            return False
        if len(data) > _MAX_SOURCE_BYTES or _looks_like_playbook(data.decode("utf-8", errors="replace")):
            return False
    return True


def _collection_has_python_plugins(collection: Path) -> bool:
    """Return whether a project-local collection ships Python plugin code.

    Args:
        collection: ``ansible_collections/<namespace>/<name>`` directory.

    Returns:
        True when any ``.py`` file exists under the collection ``plugins`` tree.
    """
    plugins = collection / "plugins"
    try:
        return plugins.is_dir() and next(plugins.rglob("*.py"), None) is not None
    except OSError:
        return True


def _project_python_sources(root: Path) -> list[str]:
    """Find project Python that ansible-playbook could import while parsing.

    ``ansible-playbook`` adds every ``*_plugins`` directory next to a playbook,
    or next to an imported playbook, to its plugin search path regardless of
    ``ansible.cfg``, and imports some of them during ``--syntax-check``. It also
    adds ``<playbook dir>/collections`` to the collection search path, so a
    lookup or filter from a project-local collection runs when a templated
    import is resolved.

    Args:
        root: Uploaded project root.

    Returns:
        Sorted project-relative paths of plugin directories and collections.
    """
    found: list[str] = []
    for current, dirnames, _files in os.walk(root, followlinks=False):
        directory = Path(current)
        plugin_dirs = [name for name in dirnames if name.endswith("_plugins")]
        if plugin_dirs and not _is_role_directory(directory):
            found.extend((directory / name).relative_to(root).as_posix() for name in plugin_dirs)
        if directory.name == "ansible_collections":
            found.extend(
                collection.relative_to(root).as_posix()
                for namespace in sorted(directory.iterdir())
                if namespace.is_dir()
                for collection in sorted(namespace.iterdir())
                if collection.is_dir() and _collection_has_python_plugins(collection)
            )
    return sorted(found)


def run(
    venv_root: Path,
    root_dir: Path,
    env_extra: dict[str, str] | None = None,
    file_snapshot: Mapping[str, bytes] | None = None,
    **_kwargs: object,
) -> list[dict[str, object]]:
    """Run runtime syntax checks on ordinary playbooks under root_dir.

    Molecule scenario content is assessed statically by Native: syntax-check
    can evaluate project lookups and requires Molecule execution context.

    Unless the administrator sets ``APME_ANSIBLE_TRUST_PROJECT_CODE``, Ansible
    runs with a private ``ansible.cfg`` that carries only in-project
    ``roles_path`` and ``collections_path`` entries, and projects with
    playbook-adjacent ``*_plugins`` directories or project-local collections
    with Python plugins are not syntax-checked.

    Args:
        venv_root: Path to ansible venv root.
        root_dir: Root directory containing playbooks.
        env_extra: Optional extra environment variables.
        file_snapshot: Uploaded bytes for complete static scenario exclusions.
        **_kwargs: Ignored keyword arguments.

    Returns:
        List of violation dicts.
    """
    ansible_playbook = venv_root / "bin" / "ansible-playbook"
    violations: list[dict[str, object]] = []

    if not ansible_playbook.exists():
        violations.append(
            {
                "rule_id": RULE_ID,
                "severity": "error",
                "message": f"ansible-playbook not found: {ansible_playbook}",
                "file": "",
                "line": 1,
                "path": "",
                "scope": "playbook",
            }
        )
        return violations

    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)

    if _trusts_project_code(env_extra):
        return _run_checks(ansible_playbook, venv_root, root_dir, env, file_snapshot, [])

    python_sources = _project_python_sources(root_dir)
    if python_sources:
        shown = ", ".join(python_sources[:5]) + (", ..." if len(python_sources) > 5 else "")
        return [
            {
                "rule_id": RULE_ID,
                "severity": "error",
                "file": "",
                "line": 1,
                "path": "",
                "scope": "playbook",
                "message": "Runtime syntax checks were skipped: ansible-playbook could import project Python "
                f"from playbook-adjacent plugin directories or project collections ({shown})",
            }
        ]

    carried, dropped = _project_search_paths(root_dir)
    notices: list[dict[str, object]] = [
        {
            "rule_id": RULE_ID,
            "severity": "info",
            "file": "ansible.cfg",
            "line": 1,
            "path": "",
            "scope": "playbook",
            "message": f"{setting} entries outside the project were ignored for runtime syntax checks",
        }
        for setting in dropped
    ]
    with tempfile.TemporaryDirectory(prefix="apme-l057-") as isolated:
        # Never let the project ansible.cfg configure the Ansible that checks it.
        env["ANSIBLE_CONFIG"] = str(_write_isolated_config(Path(isolated), carried))
        return _run_checks(ansible_playbook, venv_root, root_dir, env, file_snapshot, notices)


def _run_checks(
    ansible_playbook: Path,
    venv_root: Path,
    root_dir: Path,
    env: dict[str, str],
    file_snapshot: Mapping[str, bytes] | None,
    notices: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Run the role-path probe and per-playbook syntax checks.

    Args:
        ansible_playbook: ansible-playbook executable in the venv.
        venv_root: Path to ansible venv root.
        root_dir: Root directory containing playbooks.
        env: Prepared subprocess environment.
        file_snapshot: Uploaded bytes for complete static scenario exclusions.
        notices: Informational findings appended to the result.

    Returns:
        List of violation dicts.
    """  # noqa: DOC501, DOC503 -- invalid probe output is caught below
    violations: list[dict[str, object]] = []
    git_roles = sorted(venv_root.glob("lib/python*/site-packages/roles"))
    if git_roles:
        # Ask this Ansible runtime to resolve its configuration before appending
        # dependency paths; an env override alone would discard ansible.cfg.
        try:
            resolved = subprocess.run(
                [
                    str(venv_root / "bin/python"),
                    "-I",
                    "-c",
                    "import json; from ansible import constants as C; print(json.dumps(C.DEFAULT_ROLES_PATH))",
                ],
                capture_output=True,
                text=True,
                cwd=str(root_dir),
                timeout=30,
                env=env,
            )
            paths = json.loads(resolved.stdout)
            if resolved.returncode != 0 or not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError("Invalid Ansible role paths")
        except (subprocess.TimeoutExpired, OSError, ValueError):
            return [
                {
                    "rule_id": RULE_ID,
                    "severity": "error",
                    "message": "Unable to resolve Ansible role search paths",
                    "file": "",
                    "line": 1,
                    "path": "",
                    "scope": "playbook",
                }
            ]
        env["ANSIBLE_ROLES_PATH"] = os.pathsep.join([*paths, *(str(path) for path in git_roles)])

    molecule_dirs = _molecule_directories(root_dir)
    static_paths: frozenset[str] = frozenset()
    advisory: dict[str, object] | None = None
    if file_snapshot is not None:
        try:
            static_paths, closure_incomplete, closure_truncated = molecule_runtime_exclusions(file_snapshot)
        except MoleculeAssessmentLimitError:
            closure_incomplete = closure_truncated = True
        if closure_truncated:
            return [
                {
                    "rule_id": RULE_ID,
                    "severity": "error",
                    "file": "",
                    "line": 1,
                    "path": "",
                    "scope": "playbook",
                    "message": "Molecule runtime exclusions are incomplete; runtime syntax checks were skipped",
                }
            ]
        if closure_incomplete:
            # Identified scenario playbooks stay excluded; only references that
            # need runtime context were left unresolved, so the remaining
            # playbooks are still checked and reported as ordinary playbooks.
            advisory = {
                "rule_id": RULE_ID,
                "severity": "info",
                "file": "",
                "line": 1,
                "path": "",
                "scope": "playbook",
                "message": "Molecule references needing runtime context were not resolved statically; "
                "playbooks outside scenario directories were syntax-checked as ordinary playbooks",
            }
    elif molecule_dirs:
        return [
            {
                "rule_id": RULE_ID,
                "severity": "error",
                "file": "",
                "line": 1,
                "path": "",
                "scope": "playbook",
                "message": "Molecule runtime exclusions require the complete uploaded snapshot; "
                "runtime syntax checks were skipped",
            }
        ]

    playbooks = _find_playbooks(root_dir)
    excluded, incomplete = (
        _excluded_importers(playbooks, root_dir, static_paths, file_snapshot)
        if file_snapshot is not None
        else (set(), set())
    )
    for playbook_path in playbooks:
        rel_path = (
            playbook_path.relative_to(root_dir).as_posix() if root_dir in playbook_path.parents else str(playbook_path)
        )
        if rel_path in incomplete:
            violations.append(
                {
                    "rule_id": RULE_ID,
                    "severity": "error",
                    "file": rel_path,
                    "line": 1,
                    "path": "",
                    "scope": "playbook",
                    "message": "Runtime syntax assessment is incomplete: the static import or role closure "
                    "could not be established safely; syntax-check was skipped",
                }
            )
            continue
        if rel_path in static_paths or rel_path in excluded or _is_molecule_content(playbook_path, molecule_dirs):
            continue
        try:
            result = subprocess.run(
                [str(ansible_playbook), "--syntax-check", str(playbook_path)],
                capture_output=True,
                text=True,
                cwd=str(root_dir),
                timeout=60,
                env=env,
            )
        except subprocess.TimeoutExpired:
            violations.append(
                {
                    "rule_id": RULE_ID,
                    "severity": "error",
                    "message": "ansible-playbook --syntax-check timed out",
                    "file": rel_path,
                    "line": 1,
                    "path": "",
                    "scope": "playbook",
                }
            )
            continue

        if result.returncode != 0:
            stderr = (result.stderr or result.stdout or "").strip()
            if _is_task_file(playbook_path) and _is_play_structure_error(stderr):
                continue
            line = 1
            line_match = re.search(r"\bline\s+(\d+)\b", stderr, re.I)
            if line_match:
                line = int(line_match.group(1))
            violations.append(
                {
                    "rule_id": RULE_ID,
                    "severity": "error",
                    "message": stderr or "syntax check failed",
                    "file": rel_path,
                    "line": line,
                    "path": "",
                    "scope": "playbook",
                }
            )

    if advisory is not None:
        violations.append(advisory)
    violations.extend(notices)
    return violations
