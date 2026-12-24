"""Static inventory variable resolution for graph rules (ADR-044).

The ContentGraph models playbooks, plays, tasks, roles and vars files, but
Ansible inventory sources are not graph nodes: ``group_vars``/``host_vars``
files are loaded by ansible-inventory before execution.  Rules whose scope is
inventory therefore discover those files on disk, relative to the playbook,
and resolve their precedence statically.

Precedence of inventory variable sources, lowest to highest::

    group_vars/all next to the inventory
    group_vars/all next to the playbook
    group_vars/<group> next to the inventory
    group_vars/<group> next to the playbook
    inline host variables in inventory host entries
    host_vars/<host> next to the inventory
    host_vars/<host> next to the playbook

``all`` is ranked separately because Ansible loads it in its own phase: the
playbook-level ``group_vars/all`` still loses to an inventory-level
``group_vars/<group>``.  Within a location, deeper groups win.  Only
definitions with a statically
comparable scalar value can produce a finding: mappings and lists (which
Ansible merges), Jinja templates and unreadable values (:vault, :unsafe) are
retained as *unknown* evidence instead.  An unknown value never produces a
finding itself, and it suppresses a finding for a lower-precedence definition
when it could be the winning value for a targeted host.
"""

from __future__ import annotations

import ast
import contextlib
import fnmatch
import logging
import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, cast

import yaml

from apme_engine.graph.rule_base import is_templated
from apme_engine.graph.types import YAMLValue

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

logger = logging.getLogger(__name__)

# Common inventory file names, checked in the playbook directory (and its
# parent when the playbook lives under playbooks/ or plays/).
_INVENTORY_FILENAMES = (
    "inventory",
    "inventory.ini",
    "inventory.yml",
    "inventory.yaml",
    "hosts",
    "hosts.ini",
    "hosts.yml",
    "hosts.yaml",
)

# ``group_vars``/``host_vars`` entries may be extensionless, YAML, or JSON
# (JSON is valid YAML and is loaded with the same parser).
_VAR_FILE_SUFFIXES = frozenset({"", ".yml", ".yaml", ".json"})

# ``[group]``, ``[group:children]`` or ``[group:vars]`` in INI inventories.
_INI_SECTION_RE = re.compile(r"^\[([^\]:]+)(?::([A-Za-z_]+))?\]")

_RESERVED_GROUPS = frozenset({"all", "ungrouped"})

# Hard cap on YAML group walks for one inventory file.  Shared aliases are
# memoized by (mapping identity, group name); the budget is a second line of
# defense against untrusted alias graphs.
_MAX_GROUP_WALKS = 10_000

# Hard cap on expanded ``<<`` merge pairs for one YAML mapping and for the
# whole document.  PyYAML materializes merged pairs for every merge reference
# without memoizing them, so stacked aliases double the mapping at each level
# and many mappings can each stay under the per-mapping cap while together
# materializing unbounded pairs.  The budgets bound that expansion before
# construction (see ``_check_merge_budget``).
_MAX_MERGE_PAIRS = 10_000
_MAX_TOTAL_MERGE_PAIRS = _MAX_MERGE_PAIRS

# Bounds for expanding Ansible inventory host ranges such as ``node[01:02]``.
_MAX_HOST_EXPANSION = 10_000
_HOST_RANGE_RE = re.compile(r"\[([^\[\]:]+):([^\[\]:]+)(?::(\d+))?\]")

# Precedence ranks: higher wins.  Ansible loads ``all`` in a separate phase
# (all_plugins_inventory/play) before the remaining groups
# (groups_plugins_inventory/play), so the playbook ``group_vars/all`` still
# loses to an inventory ``group_vars/<group>``.  Group vars rank within their
# tier by group depth; host vars always outrank group vars.
_RANK_INVENTORY_ALL = 0
_RANK_PLAYBOOK_ALL = 1
_RANK_INVENTORY_GROUP = 2
_RANK_PLAYBOOK_GROUP = 3
_RANK_INLINE_HOST = 4
_RANK_INVENTORY_HOST = 5
_RANK_PLAYBOOK_HOST = 6


@dataclass(frozen=True, slots=True)
class InventoryVariable:
    """A single variable definition loaded from an inventory vars file.

    Attributes:
        name: Variable name.
        value: Parsed value.
        file: Path of the defining file, relative to the scan base.
        line: 1-based line of the top-level key.
        source: ``group_vars`` or ``host_vars``.
        entity: Group name for group vars, host name for host vars.
        depth: Group nesting depth (0 for ``all``; unused for host vars).
        origin: ``playbook`` when the file sits beside the playbook,
            ``inventory`` when it sits beside an inventory source.
        inline: True for host variables declared inside an inventory host
            entry rather than a ``host_vars`` file.
        known: False when the value cannot be compared statically (template,
            mapping, list or unreadable value); such a definition is only
            used as uncertain evidence.
    """

    name: str
    value: object
    file: str
    line: int
    source: str
    entity: str
    depth: int = 0
    origin: str = "inventory"
    inline: bool = False
    known: bool = True

    @property
    def precedence(self) -> tuple[int, int]:
        """Return the comparable precedence rank; higher wins.

        Returns:
            ``(6, 0)``/``(5, 0)`` for playbook/inventory host vars, ``(4, 0)``
            for inline host vars, and ``(3, depth)``/``(2, depth)`` for
            playbook/inventory group vars.  ``all`` is special-cased to
            ``(1, 0)``/``(0, 0)`` because Ansible loads it in its own phase.
        """
        if self.source == "host_vars":
            if self.inline:
                return (_RANK_INLINE_HOST, 0)
            if self.origin == "playbook":
                return (_RANK_PLAYBOOK_HOST, 0)
            return (_RANK_INVENTORY_HOST, 0)
        if self.entity == "all":
            if self.origin == "playbook":
                return (_RANK_PLAYBOOK_ALL, 0)
            return (_RANK_INVENTORY_ALL, 0)
        if self.origin == "playbook":
            return (_RANK_PLAYBOOK_GROUP, self.depth)
        return (_RANK_INVENTORY_GROUP, self.depth)


@dataclass(frozen=True, slots=True)
class UnusedOverride:
    """A lower-precedence inventory definition no targeted host can use.

    Attributes:
        variable: Variable name.
        value: Shadowed value.
        file: Path of the shadowed definition, relative to the scan base.
        line: 1-based line of the shadowed definition.
        source: ``group_vars`` or ``host_vars``.
        entity: Group or host that owns the shadowed definition.
        shadowed_by: The higher-precedence winning definition, if known.
    """

    variable: str
    value: object
    file: str
    line: int
    source: str
    entity: str
    shadowed_by: InventoryVariable | None = None

    def to_violation(self) -> dict[str, YAMLValue]:
        """Render the override as a nested violation dict for the scanner.

        Returns:
            Violation dict with file, line, variable, shadowing source and
            an explanatory message.
        """
        source_label = "host_vars" if self.source == "host_vars" else f"group_vars/{self.entity}"
        shadow_label = "a higher-precedence definition"
        if self.shadowed_by is not None:
            winner = self.shadowed_by
            winner_label = "host_vars" if winner.source == "host_vars" else f"group_vars/{winner.entity}"
            shadow_label = f"{winner_label} ({winner.file}:{winner.line})"
        return {
            "file": self.file,
            "line": self.line,
            "variable": self.variable,
            "value": _display_value(self.value),
            "source": self.source,
            "shadowed_by": shadow_label,
            "scope": "inventory",
            "message": (
                f"'{self.variable}' from {source_label} is overridden by "
                f"{shadow_label}; this value is unused for the targeted hosts"
            ),
        }


@dataclass(frozen=True, slots=True)
class InventoryData:
    """Static inventory content plus the vars files discovered beside it.

    Attributes:
        group_children: Parent group -> direct child groups.
        group_hosts: Group -> hosts declared directly in it.
        group_members: Group -> hosts in the group or any descendant.
        depths: Group -> nesting depth below ``all``.
        group_vars: Group -> loaded variable definitions.
        host_vars: Host -> loaded variable definitions.
        opaque_groups: Groups whose vars files could not be read at all
            (for example a fully vault-encrypted file).
        opaque_hosts: Hosts whose vars files could not be read at all.
        base_dir: Scan base directory the file paths are relative to.
    """

    group_children: dict[str, set[str]]
    group_hosts: dict[str, set[str]]
    group_members: dict[str, set[str]]
    depths: dict[str, int]
    group_vars: dict[str, list[InventoryVariable]]
    host_vars: dict[str, list[InventoryVariable]]
    opaque_groups: set[str] = field(default_factory=set)
    opaque_hosts: set[str] = field(default_factory=set)
    base_dir: str = ""

    def all_hosts(self) -> set[str]:
        """Return every host named by the inventory.

        Returns:
            Hosts in the ``all`` group.
        """
        return set(self.group_members.get("all", set()))

    def groups_for_host(self, host: str) -> dict[str, int]:
        """Return the groups containing ``host`` with their nesting depth.

        Args:
            host: Host name to look up.

        Returns:
            Group name -> depth for every group whose membership includes
            the host.
        """
        return {group: self.depths.get(group, 0) for group, members in self.group_members.items() if host in members}

    def host_is_opaque(self, host: str) -> bool:
        """Return whether some of ``host``'s vars content is unreadable.

        Args:
            host: Host name to check.

        Returns:
            True when a host or group vars file applying to the host could
            not be loaded, so its definitions are unknown.
        """
        if host in self.opaque_hosts:
            return True
        return any(group in self.opaque_groups for group in self.groups_for_host(host))

    def definitions_for_host(self, host: str) -> list[InventoryVariable]:
        """Return every inventory variable definition that applies to ``host``.

        Args:
            host: Host name to resolve.

        Returns:
            Group vars for each containing group, followed by host vars.
        """
        result: list[InventoryVariable] = []
        for group in sorted(self.groups_for_host(host)):
            result.extend(self.group_vars.get(group, ()))
        result.extend(self.host_vars.get(host, ()))
        return result


def _resolve(path: str | Path) -> Path:
    """Return an absolute path without requiring it to exist.

    Args:
        path: Path to normalize. Relative paths resolve against the process
            directory, so callers must resolve their own base first.

    Returns:
        Absolute path.
    """
    try:
        return Path(path).expanduser().resolve()
    except OSError:
        return Path(path).expanduser().absolute()


def _absolute_path(path: str | Path, base: Path | None) -> Path | None:
    """Resolve ``path`` against ``base`` without falling back to the process directory.

    Args:
        path: Absolute or base-relative path.
        base: Scan base directory, or None when only an absolute path is usable.

    Returns:
        Absolute path, or None when ``path`` is relative and ``base`` is unset.
    """
    candidate = Path(path).expanduser()
    if candidate.is_absolute():
        return candidate
    if base is None:
        return None
    return base / candidate


def _relative_path(path: Path, base: Path) -> str:
    """Return ``path`` relative to ``base`` in POSIX form.

    Args:
        path: Absolute file path.
        base: Absolute scan base directory.

    Returns:
        Relative path, or the absolute path when it cannot be relativized.
    """
    try:
        return Path(os.path.relpath(_resolve(path), _resolve(base))).as_posix()
    except ValueError:
        return str(path)


class _FileView:
    """Read-only view of the scan tree backed by disk or an uploaded snapshot.

    The native validator runs in its own process (possibly its own
    container) and receives uploaded files instead of the engine's scan
    directory.  When ``files`` is supplied, the uploaded snapshot is
    authoritative: in-memory entries are keyed by scan-base-relative POSIX
    paths, matching ``ContentGraph`` ``file_path`` values, and the disk is
    never consulted, so unrelated or stale disk files cannot affect results.
    When ``files`` is None the view reads the filesystem under ``base``.
    """

    def __init__(self, base: Path, files: Mapping[str, bytes] | None = None) -> None:
        """Create a view over ``base`` backed by ``files`` or disk.

        Args:
            base: Scan base directory.
            files: Uploaded file contents keyed by relative POSIX path, or
                None to read the scan tree from disk.
        """
        self.base = base
        self._authoritative = files is not None
        self._files: dict[str, bytes] = {}
        for raw_key, content in (files or {}).items():
            key = raw_key.replace("\\", "/")
            while key.startswith("./"):
                key = key[2:]
            key = key.lstrip("/")
            if key:
                self._files[key] = content

    def _prefix(self, path: Path) -> str | None:
        """Return the in-memory key prefix for ``path``.

        Args:
            path: Absolute path below the scan base.

        Returns:
            ``""`` for the base itself, ``"dir/"`` for a directory, or None
            when ``path`` is outside the scan base.
        """
        candidate = Path(os.path.normpath(path if path.is_absolute() else self.base / path))
        try:
            relative = candidate.relative_to(self.base).as_posix()
        except ValueError:
            return None
        return f"{relative}/" if relative else ""

    def is_file(self, path: Path) -> bool:
        """Return whether ``path`` is a file in memory or on disk.

        Args:
            path: Path to check.

        Returns:
            True when the path is a known file.
        """
        prefix = self._prefix(path)
        if prefix is not None and prefix.rstrip("/") in self._files:
            return True
        return False if self._authoritative else path.is_file()

    def is_dir(self, path: Path) -> bool:
        """Return whether ``path`` is a directory in memory or on disk.

        Args:
            path: Path to check.

        Returns:
            True when the path is a known directory.
        """
        prefix = self._prefix(path)
        if prefix is not None and any(key.startswith(prefix) for key in self._files):
            return True
        return False if self._authoritative else path.is_dir()

    def list_dir(self, path: Path) -> list[str]:
        """Return the entry names of ``path`` from memory and disk.

        Args:
            path: Directory to list.

        Returns:
            Sorted entry names (files and directories).
        """
        names: set[str] = set()
        prefix = self._prefix(path)
        if prefix is not None:
            for key in self._files:
                if key.startswith(prefix):
                    remainder = key[len(prefix) :]
                    if remainder:
                        names.add(remainder.split("/", 1)[0])
        if not self._authoritative and path.is_dir():
            with contextlib.suppress(OSError):
                names.update(entry.name for entry in path.iterdir())
        return sorted(names)

    def read_text(self, path: Path) -> str:
        """Read ``path`` from memory when present, else from disk.

        Args:
            path: File to read.

        Returns:
            Decoded file content.

        Raises:
            FileNotFoundError: When reading an authoritative uploaded snapshot
                that has no entry for ``path``.
        """
        prefix = self._prefix(path)
        if prefix is not None and prefix.rstrip("/") in self._files:
            return self._files[prefix.rstrip("/")].decode("utf-8", errors="replace")
        if self._authoritative:
            raise FileNotFoundError(path)
        return path.read_text(encoding="utf-8", errors="replace")


def _inventory_roots(playbook: Path) -> list[Path]:
    """Return directories searched for inventory and vars files.

    Args:
        playbook: Absolute path to the playbook being scanned.

    Returns:
        Playbook directory, plus its parent when the playbook lives under
        ``playbooks/`` or ``plays/``.
    """
    roots = [playbook.parent]
    if playbook.parent.name.lower() in ("playbooks", "plays"):
        roots.append(playbook.parent.parent)
    return roots


def _iter_inventory_files(playbook: Path, view: _FileView) -> Iterator[Path]:
    """Find inventory files relative to a playbook.

    Args:
        playbook: Absolute path to the playbook being scanned.
        view: Scan tree to read from.

    Yields:
        Path: Inventory file paths. YAML (``.yml``/``.yaml``) and INI
        (``.ini``) files are always candidates, as are extensionless files
        inside ``inventory``/``inventories`` directories and the common
        extensionless root names ``inventory`` and ``hosts``.
    """
    seen: set[Path] = set()
    for root in _inventory_roots(playbook):
        for subdir in ("inventory", "inventories"):
            inv_dir = root / subdir
            if not view.is_dir(inv_dir):
                continue
            for name in view.list_dir(inv_dir):
                entry = inv_dir / name
                if name.startswith(".") or not view.is_file(entry):
                    continue
                if entry.suffix and entry.suffix.lower() not in (".yml", ".yaml", ".ini"):
                    logger.debug("Skipping non-inventory candidate %s", entry)
                    continue
                if entry in seen:
                    continue
                seen.add(entry)
                yield entry
        for name in _INVENTORY_FILENAMES:
            candidate = root / name
            if view.is_file(candidate) and candidate not in seen:
                seen.add(candidate)
                yield candidate


def _looks_like_ini(text: str) -> bool:
    """Return whether extensionless inventory text is INI.

    Args:
        text: Inventory file content.

    Returns:
        True when a section header line is present.
    """
    for line in text.splitlines()[:20]:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            return True
    return False


def _looks_like_yaml_inventory(data: object) -> bool:
    """Return whether parsed YAML has the shape of a static inventory.

    Args:
        data: Parsed YAML document.

    Returns:
        True when the document has an ``all`` group or at least one
        top-level group with ``hosts``, ``children`` or ``vars``.
    """
    if not isinstance(data, dict) or not data:
        return False
    if "all" in data:
        return True
    return any(
        isinstance(key, str) and isinstance(payload, dict) and bool({"hosts", "children", "vars"} & set(payload))
        for key, payload in data.items()
    )


def _mapping_child(node: yaml.Node, key: str) -> yaml.Node | None:
    """Return the value node for ``key`` in a YAML mapping node.

    Args:
        node: YAML node to inspect.
        key: Mapping key to look up.

    Returns:
        The value node, or None when absent or not a mapping.
    """
    if not isinstance(node, yaml.MappingNode):
        return None
    for key_node, value_node in node.value:
        if isinstance(key_node, yaml.ScalarNode) and key_node.value == key:
            return cast("yaml.Node | None", value_node)
    return None


def _yaml_inline_host_var_lines(text: str) -> dict[str, dict[str, int]]:
    """Return 1-based line numbers for inline host variables.

    The composed node tree is walked with mapping-identity memoization and
    a traversal budget so shared aliases cannot expand exponentially and a
    recursive alias cannot recurse forever.

    Args:
        text: YAML inventory file content.

    Returns:
        Host -> variable name -> line for variables declared under
        ``hosts:`` entries.
    """
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return {}
    lines: dict[str, dict[str, int]] = {}
    visited: set[int] = set()
    budget = _MAX_GROUP_WALKS

    def walk_group(node: object, active: frozenset[int] = frozenset()) -> None:
        nonlocal budget
        if budget <= 0 or not isinstance(node, yaml.MappingNode):
            return
        if id(node) in active or id(node) in visited:
            return
        visited.add(id(node))
        budget -= 1
        next_active = active | {id(node)}
        hosts_node = _mapping_child(node, "hosts")
        if isinstance(hosts_node, yaml.MappingNode):
            for host_key, host_value in hosts_node.value:
                if not isinstance(host_key, yaml.ScalarNode):
                    continue
                host_lines = lines.setdefault(host_key.value, {})
                if isinstance(host_value, yaml.MappingNode):
                    for var_key, _var_value in host_value.value:
                        if isinstance(var_key, yaml.ScalarNode):
                            host_lines[var_key.value] = var_key.start_mark.line + 1
        children_node = _mapping_child(node, "children")
        if isinstance(children_node, yaml.MappingNode):
            for _child_name, child_value in children_node.value:
                walk_group(child_value, next_active)

    if isinstance(root, yaml.MappingNode):
        all_node = _mapping_child(root, "all")
        if all_node is not None:
            walk_group(all_node)
        for key_node, value_node in root.value:
            if isinstance(key_node, yaml.ScalarNode) and key_node.value == "all":
                continue
            walk_group(value_node)
    return lines


@dataclass
class _YamlWalk:
    """Mutable state for one YAML inventory walk.

    Attributes:
        children: Parent group -> child groups.
        hosts: Group -> direct hosts.
        inline: Host -> inline ``(name, value, line)`` entries.
        host_lines: Host -> variable -> line from the composed YAML tree.
        visited: Mapping identity and group name pairs already walked.
        budget: Remaining group walks for this file.
    """

    children: dict[str, set[str]]
    hosts: dict[str, set[str]]
    inline: dict[str, list[tuple[str, object, int]]]
    host_lines: dict[str, dict[str, int]]
    visited: set[tuple[int, str]] = field(default_factory=set)
    budget: int = _MAX_GROUP_WALKS


def _walk_yaml_group(
    name: str,
    payload: object,
    active: frozenset[int],
    walk: _YamlWalk,
) -> None:
    """Recursively collect groups, hosts and inline vars from one YAML group.

    Args:
        name: Group name being walked.
        payload: Parsed YAML value for the group.
        active: Mapping object ids on the current path (YAML alias cycle guard).
        walk: Shared walk state (memoization, budget, output maps).
    """
    if walk.budget <= 0 or not isinstance(payload, dict) or id(payload) in active:
        return
    key = (id(payload), name)
    if key in walk.visited:
        return
    walk.visited.add(key)
    walk.budget -= 1
    next_active = active | {id(payload)}

    direct_hosts = payload.get("hosts")
    if isinstance(direct_hosts, dict):
        for host, host_payload in direct_hosts.items():
            raw_host = str(host)
            host_names = _expand_host_names(raw_host)
            for host_name in host_names:
                walk.hosts.setdefault(name, set()).add(host_name)
                if isinstance(host_payload, dict):
                    for var_name, value in host_payload.items():
                        if not isinstance(var_name, str):
                            continue
                        line = walk.host_lines.get(raw_host, {}).get(var_name, 1)
                        walk.inline.setdefault(host_name, []).append((var_name, value, line))

    child_groups = payload.get("children")
    if isinstance(child_groups, dict):
        for child, child_payload in child_groups.items():
            child_name = str(child)
            walk.children.setdefault(name, set()).add(child_name)
            _walk_yaml_group(child_name, child_payload, next_active, walk)


def _iter_yaml_nodes(root: yaml.Node) -> Iterator[yaml.Node]:
    """Yield every node reachable from ``root`` exactly once.

    Aliases can make the composed graph cyclic or shared, so nodes are tracked
    by identity instead of by path.

    Args:
        root: Root node of a composed YAML document.

    Yields:
        yaml.Node: Each distinct node in the graph.
    """
    stack = [root]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        if isinstance(node, yaml.MappingNode):
            for key_node, value_node in node.value:
                stack.append(key_node)
                stack.append(value_node)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)


def _merge_expanded_pairs(node: yaml.MappingNode, sizes: dict[int, int]) -> int:
    """Count the pairs a mapping expands to after ``<<`` merges, bounded.

    Uses an iterative post-order walk so a long linear merge chain cannot
    exhaust the Python call stack before the pair budget is checked.

    Args:
        node: Mapping node to size.
        sizes: Memo of already-sized mappings, keyed by node identity.

    Returns:
        Expanded pair count, capped just above ``_MAX_MERGE_PAIRS``.
    """
    cap = _MAX_MERGE_PAIRS + 1

    def own_pairs_and_children(mapping: yaml.MappingNode) -> tuple[int, list[yaml.MappingNode]]:
        own = 0
        children: list[yaml.MappingNode] = []
        for key_node, value_node in mapping.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                merged = value_node.value if isinstance(value_node, yaml.SequenceNode) else [value_node]
                children.extend(item for item in merged if isinstance(item, yaml.MappingNode))
            else:
                own += 1
        return own, children

    node_id = id(node)
    if node_id in sizes:
        return sizes[node_id]
    stack: list[tuple[yaml.MappingNode, bool]] = [(node, False)]
    active: set[int] = set()
    while stack:
        current, expanded = stack.pop()
        current_id = id(current)
        if current_id in sizes:
            continue
        if expanded:
            active.discard(current_id)
            own, children = own_pairs_and_children(current)
            total = own
            for child in children:
                total += sizes.get(id(child), cap)
                if total > _MAX_MERGE_PAIRS:
                    total = cap
                    break
            sizes[current_id] = total
            continue
        if current_id in active:
            # A recursive merge alias cannot be expanded coherently; mark it
            # over budget so every mapping that depends on it is rejected.
            sizes[current_id] = cap
            continue
        active.add(current_id)
        stack.append((current, True))
        _own, children = own_pairs_and_children(current)
        for child in reversed(children):
            if id(child) not in sizes:
                stack.append((child, False))
    return sizes[node_id]


def _check_merge_budget(root: yaml.Node) -> None:
    """Reject a YAML document whose merge expansion exceeds the budget.

    Each mapping is limited to ``_MAX_MERGE_PAIRS`` expanded pairs, and the
    sum across every mapping in the document is limited to
    ``_MAX_TOTAL_MERGE_PAIRS`` so many mappings that each merge a large
    shared mapping cannot materialize an unbounded number of pairs together.

    Args:
        root: Root node of a composed YAML document.

    Raises:
        yaml.YAMLError: When any mapping expands past ``_MAX_MERGE_PAIRS`` or
            the document total expands past ``_MAX_TOTAL_MERGE_PAIRS``.
    """
    sizes: dict[int, int] = {}
    total = 0
    for node in _iter_yaml_nodes(root):
        if not isinstance(node, yaml.MappingNode):
            continue
        expanded = _merge_expanded_pairs(node, sizes)
        if expanded > _MAX_MERGE_PAIRS:
            raise yaml.YAMLError(
                f"YAML merge expansion exceeds {_MAX_MERGE_PAIRS} pairs; refusing to load unbounded aliases"
            )
        total += expanded
        if total > _MAX_TOTAL_MERGE_PAIRS:
            raise yaml.YAMLError(
                f"YAML merge expansion exceeds {_MAX_TOTAL_MERGE_PAIRS} pairs across the document; "
                "refusing to load unbounded aliases"
            )


class _BoundedSafeLoader(yaml.SafeLoader):
    """``SafeLoader`` that refuses unbounded ``<<`` merge expansion.

    Construction otherwise matches ``yaml.safe_load``, including which
    duplicate or merged entry wins for a key.
    """

    def get_single_node(self) -> yaml.Node | None:
        """Compose the document and enforce the merge budget.

        Returns:
            The composed root node, or ``None`` for an empty document.
        """
        node = super().get_single_node()
        if node is not None:
            _check_merge_budget(node)
        return node


def _colon_outside_brackets(text: str) -> int:
    """Count colons in ``text`` that are outside square brackets.

    Args:
        text: Host declaration fragment.

    Returns:
        Number of colons not enclosed by ``[...]``.
    """
    depth = 0
    count = 0
    for char in text:
        if char == "[":
            depth += 1
        elif char == "]" and depth:
            depth -= 1
        elif char == ":" and depth == 0:
            count += 1
    return count


def _strip_host_port(declaration: str) -> str:
    """Remove an Ansible host port suffix and bracketed IPv6 delimiters.

    Args:
        declaration: Host declaration from YAML or INI inventory.

    Returns:
        Host name without a ``:port`` suffix.  ``node[01:02]`` keeps its
        range syntax because the colon is inside brackets.
    """
    host = declaration.strip()
    bracketed = re.fullmatch(r"\[([0-9A-Fa-f:.]+)\](?::\d+)?", host)
    if bracketed and ":" in bracketed.group(1):
        return bracketed.group(1)
    match = re.match(r"^(?P<host>.+):(?P<port>\d+)$", host)
    if match and _colon_outside_brackets(match.group("host")) == 0:
        host = match.group("host")
    return host


def _expand_range_token(start: str, end: str, stride_text: str | None) -> list[str]:
    """Expand one ``[start:end]`` range token like Ansible inventory does.

    Args:
        start: Range start (decimal digits or a single letter).
        end: Range end (decimal digits or a single letter).
        stride_text: Optional decimal stride.

    Returns:
        Expanded values in declaration order.

    Raises:
        ValueError: When the range is invalid or expands past the safety cap.
    """
    stride = int(stride_text) if stride_text is not None else 1
    if stride <= 0:
        raise ValueError(f"invalid host range stride {stride_text!r}")
    if start.isdigit() and end.isdigit():
        first = int(start)
        last = int(end)
        step = stride if last >= first else -stride
        count = abs(last - first) // stride + 1
        if count > _MAX_HOST_EXPANSION:
            raise ValueError(f"host range expands to more than {_MAX_HOST_EXPANSION} hosts")
        stop = last + 1 if step > 0 else last - 1
        values = range(first, stop, step)
        if len(start) > 1 and start.startswith("0") and len(start) == len(end):
            width = len(start)
            result = [f"{value:0{width}d}" for value in values]
        else:
            result = [str(value) for value in values]
    elif len(start) == 1 and len(end) == 1 and start.isalpha() and end.isalpha():
        first = ord(start)
        last = ord(end)
        step = stride if last >= first else -stride
        count = abs(last - first) // stride + 1
        if count > _MAX_HOST_EXPANSION:
            raise ValueError(f"host range expands to more than {_MAX_HOST_EXPANSION} hosts")
        stop = last + 1 if step > 0 else last - 1
        result = [chr(value) for value in range(first, stop, step)]
    else:
        raise ValueError(f"unsupported host range [{start}:{end}]")
    return result


def _expand_host_names(declaration: str) -> list[str]:
    """Normalize one inventory host declaration to Ansible host names.

    Strips ``:port`` suffixes and expands bracket ranges such as
    ``node[01:02]`` or ``web[1:3].example.com``.

    Args:
        declaration: Host declaration from YAML or INI inventory.

    Returns:
        One or more concrete host names.

    Raises:
        ValueError: When the declaration uses unsupported range syntax or
            expands past the safety cap.
    """
    cleaned = _strip_host_port(declaration)
    if not cleaned:
        raise ValueError("empty host declaration")
    if cleaned.startswith("[") and cleaned.endswith("]") and ":" in cleaned[1:-1]:
        return [cleaned[1:-1]]

    names = [cleaned]
    for _ in range(4):
        changed = False
        expanded: list[str] = []
        for name in names:
            match = _HOST_RANGE_RE.search(name)
            if match is None:
                expanded.append(name)
                continue
            changed = True
            values = _expand_range_token(match.group(1), match.group(2), match.group(3))
            if len(expanded) + len(values) > _MAX_HOST_EXPANSION:
                raise ValueError(f"host declaration expands to more than {_MAX_HOST_EXPANSION} hosts")
            for value in values:
                expanded.append(name[: match.start()] + value + name[match.end() :])
        if not changed:
            names = expanded
            break
        if len(expanded) > _MAX_HOST_EXPANSION:
            raise ValueError(f"host declaration expands to more than {_MAX_HOST_EXPANSION} hosts")
        names = expanded
    else:
        if any(_HOST_RANGE_RE.search(name) for name in names):
            raise ValueError(f"too many nested host ranges in {declaration!r}")

    if any("[" in name or "]" in name for name in names):
        raise ValueError(f"unsupported host range syntax in {declaration!r}")
    if any(not name for name in names):
        raise ValueError(f"empty host name expanded from {declaration!r}")
    return names


def _parse_yaml_inventory(
    text: str,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, list[tuple[str, object, int]]]]:
    """Parse a YAML inventory into group relationships, hosts and inline vars.

    Args:
        text: YAML inventory file content.

    Returns:
        Tuple of (parent group -> children, group -> direct hosts,
        host -> inline ``(name, value, line)`` entries). Empty when the file
        is not a static YAML inventory.
    """
    try:
        data = yaml.load(text, Loader=_BoundedSafeLoader)
    except yaml.YAMLError as exc:
        logger.warning("Inventory YAML could not be parsed: %s", exc)
        return {}, {}, {}
    if not isinstance(data, dict):
        return {}, {}, {}
    if "plugin" in data:
        # Dynamic inventory plugin configuration; groups are computed at runtime.
        return {}, {}, {}
    if not _looks_like_yaml_inventory(data):
        logger.debug("Skipping YAML file that does not look like an inventory")
        return {}, {}, {}

    try:
        walk = _YamlWalk(children={}, hosts={}, inline={}, host_lines=_yaml_inline_host_var_lines(text))
        all_group = data.get("all")
        if isinstance(all_group, dict):
            _walk_yaml_group("all", all_group, frozenset(), walk)
            top_level = {key: value for key, value in data.items() if key != "all"}
        else:
            top_level = data

        for key, payload in top_level.items():
            if not isinstance(key, str) or not isinstance(payload, dict):
                continue
            walk.children.setdefault("all", set()).add(key)
            _walk_yaml_group(key, payload, frozenset(), walk)
    except ValueError as exc:
        logger.warning("Inventory YAML host declaration could not be expanded: %s", exc)
        return {}, {}, {}
    return walk.children, walk.hosts, walk.inline


def _parse_ini_value(value: str) -> object:
    """Decode an INI host value the way ansible-core does.

    Ansible applies ``ast.literal_eval`` to inline host values and keeps the
    raw string when it is not a Python literal.

    Args:
        value: Raw text after ``=``.

    Returns:
        The decoded literal, or ``value`` when it cannot be decoded.
    """
    try:
        return ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return value


def _parse_ini_inventory(
    text: str,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, list[tuple[str, object, int]]]]:
    """Parse an INI inventory into group relationships, hosts and inline vars.

    Host lines are tokenized with shell-style quoting and comment handling,
    and each value is decoded with ``ast.literal_eval``, matching
    ansible-core's INI inventory parser.

    Args:
        text: INI inventory file content.

    Returns:
        Tuple of (parent group -> children, group -> direct hosts,
        host -> inline ``(name, value, line)`` entries).
    """
    children: dict[str, set[str]] = {}
    hosts: dict[str, set[str]] = {}
    inline: dict[str, list[tuple[str, object, int]]] = {}
    group = "all"
    section = "hosts"
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith(("#", ";")):
            continue
        match = _INI_SECTION_RE.match(line)
        if match:
            group = match.group(1).strip()
            kind = (match.group(2) or "hosts").strip()
            section = kind if kind in ("children", "vars") else "hosts"
            children.setdefault(group, set())
            hosts.setdefault(group, set())
            continue
        if section == "vars":
            continue
        if section == "children":
            tokens = line.split()
            if tokens:
                children.setdefault(group, set()).add(tokens[0])
            continue
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError as exc:
            logger.warning("Inventory host line %d could not be parsed: %s", lineno, exc)
            continue
        if not tokens:
            continue
        try:
            host_names = _expand_host_names(tokens[0])
        except ValueError as exc:
            logger.warning("Inventory host line %d could not be expanded: %s", lineno, exc)
            return {}, {}, {}
        for host in host_names:
            hosts.setdefault(group, set()).add(host)
            for token in tokens[1:]:
                var_name, separator, raw_value = token.partition("=")
                if separator and var_name:
                    inline.setdefault(host, []).append((var_name, _parse_ini_value(raw_value), lineno))
    return children, hosts, inline


def _normalize_groups(children: dict[str, set[str]], hosts: dict[str, set[str]]) -> None:
    """Add implicit ``all``/``ungrouped`` membership, in place.

    Args:
        children: Parent -> children map to normalize.
        hosts: Group -> direct hosts map to normalize.
    """
    children.setdefault("all", set())
    hosts.setdefault("all", set())

    for group, members in list(hosts.items()):
        if group != "all":
            hosts["all"].update(members)

    grouped: set[str] = set()
    for group, members in hosts.items():
        if group not in _RESERVED_GROUPS:
            grouped.update(members)
    ungrouped = set(hosts["all"]) - grouped
    if ungrouped:
        hosts.setdefault("ungrouped", set()).update(ungrouped)
        children.setdefault("all", set()).add("ungrouped")


def _group_depths(children: dict[str, set[str]]) -> dict[str, int]:
    """Compute the nesting depth of every group below ``all``.

    Longest-path depth is used so a group that is both a direct and a nested
    child keeps the precedence of its deepest position.

    Args:
        children: Parent -> children map.

    Returns:
        Group name -> depth (``all`` is 0).
    """
    depths: dict[str, int] = {}

    def assign(group: str, depth: int, active: frozenset[str]) -> None:
        if group in active or depths.get(group, -1) >= depth:
            return
        depths[group] = depth
        for child in children.get(group, ()):
            assign(child, depth + 1, active | {group})

    assign("all", 0, frozenset())
    for group in sorted(children):
        if group not in depths:
            assign(group, 1, frozenset())
    return depths


def _group_members(children: dict[str, set[str]], hosts: dict[str, set[str]]) -> dict[str, set[str]]:
    """Resolve transitive host membership for every group.

    Args:
        children: Parent -> children map.
        hosts: Group -> direct hosts map.

    Returns:
        Group -> hosts in the group or any descendant.
    """
    members: dict[str, set[str]] = {}

    def collect(group: str, active: frozenset[str]) -> set[str]:
        if group in members:
            return members[group]
        if group in active:
            return set()
        result = set(hosts.get(group, ()))
        for child in children.get(group, ()):
            result |= collect(child, active | {group})
        members[group] = result
        return result

    for group in sorted(set(children) | set(hosts)):
        collect(group, frozenset())
    return members


def _iter_dir_vars_files(directory: Path, view: _FileView, seen: set[Path]) -> Iterator[Path]:
    """Yield vars files under a directory-form entry, recursively.

    Ansible loads files from nested extensionless directories inside
    ``group_vars/<entity>/`` or ``host_vars/<entity>/`` (for example
    ``host_vars/h/platform/main.yml``). Hidden entries are skipped and only
    supported vars-file suffixes are yielded.

    Args:
        directory: Directory to walk.
        view: Scan tree to read from.
        seen: Resolved directories already visited (guards symlink cycles).

    Yields:
        Path: Vars files found under ``directory``.
    """
    resolved = _resolve(directory)
    if resolved in seen:
        return
    seen.add(resolved)
    for name in view.list_dir(directory):
        if name.startswith("."):
            continue
        child = directory / name
        if view.is_dir(child) and not child.suffix:
            yield from _iter_dir_vars_files(child, view, seen)
        elif view.is_file(child) and child.suffix.lower() in _VAR_FILE_SUFFIXES:
            yield child


def _iter_vars_entries(directory: Path, view: _FileView) -> Iterator[tuple[str, Path]]:
    """Yield ``(entity, file)`` pairs for a ``group_vars``/``host_vars`` dir.

    Args:
        directory: ``group_vars`` or ``host_vars`` directory.
        view: Scan tree to read from.

    Yields:
        tuple[str, Path]: Entity name (group or host) and one vars file for
            it. Directory-form entries (``group_vars/web/*.yml``) yield one
            pair per contained file, including files in nested extensionless
            directories.
    """
    if not view.is_dir(directory):
        return
    for name in view.list_dir(directory):
        if name.startswith("."):
            continue
        entry = directory / name
        if view.is_file(entry) and entry.suffix.lower() in _VAR_FILE_SUFFIXES:
            yield (entry.stem if entry.suffix else entry.name), entry
        elif view.is_dir(entry):
            for child in _iter_dir_vars_files(entry, view, set()):
                yield entry.name, child


def _collect_vars_paths(
    roots: list[tuple[Path, str]], dirname: str, view: _FileView
) -> dict[str, list[tuple[Path, str]]]:
    """Collect vars files for every group/host under the given roots.

    Args:
        roots: Directories that may contain the vars directory, paired with
            their origin (``playbook`` or ``inventory``).
        dirname: ``group_vars`` or ``host_vars``.
        view: Scan tree to read from.

    Returns:
        Entity name -> ``(vars file, origin)`` pairs, deduplicated by
        resolved path (the first root wins).
    """
    result: dict[str, list[tuple[Path, str]]] = {}
    seen: set[Path] = set()
    for root, origin in roots:
        for entity, path in _iter_vars_entries(root / dirname, view):
            resolved = _resolve(path)
            if resolved in seen:
                continue
            seen.add(resolved)
            result.setdefault(entity, []).append((path, origin))
    return result


def _is_comparable(value: object) -> bool:
    """Return whether a YAML value can be compared statically.

    Args:
        value: Parsed YAML value.

    Returns:
        True for scalars that are not Jinja templates.
    """
    if isinstance(value, dict | list | set | tuple):
        return False
    return not (isinstance(value, str) and is_templated(value))


def _load_var_file(path: Path, view: _FileView) -> tuple[list[tuple[str, object, int, bool]], bool]:
    """Load top-level variables with their line numbers and comparability.

    Values that cannot be constructed (:vault, :unsafe, malformed tags) are
    kept as unknown definitions so they still count as possible winners.
    Top-level YAML merge keys are flattened first, so inherited variables are
    visible just as they are with ``yaml.safe_load``.  A fully encrypted file
    cannot expose its keys at all and is reported as opaque instead.

    Args:
        path: Vars file to load.
        view: Scan tree to read from.

    Returns:
        Tuple of ``(name, value, line, known)`` definitions and whether the
        file content is opaque.
    """
    try:
        text = view.read_text(path)
    except OSError as exc:
        logger.warning("Inventory vars file %s could not be read: %s", path, exc)
        return [], True
    if text.lstrip().startswith("$ANSIBLE_VAULT"):
        logger.debug("Inventory vars file %s is fully encrypted; treating its content as unknown", path)
        return [], True
    try:
        loader = _BoundedSafeLoader(text)
        root = loader.get_single_node()
    except yaml.YAMLError as exc:
        logger.warning("Inventory vars file %s is not valid YAML: %s", path, exc)
        return [], True
    if root is None:
        loader.dispose()
        return [], False
    if not isinstance(root, yaml.MappingNode):
        loader.dispose()
        return [], True

    # Resolve ``<<`` merge keys before reading the top-level pairs, matching
    # yaml.safe_load.  Later duplicate keys still replace earlier ones.
    try:
        loader.flatten_mapping(root)
    except yaml.YAMLError as exc:
        logger.warning("Inventory vars file %s has an invalid merge key: %s", path, exc)
        loader.dispose()
        return [], True

    # Later duplicate keys replace earlier ones, matching yaml.safe_load.
    result: dict[str, tuple[str, object, int, bool]] = {}
    try:
        for key_node, value_node in root.value:
            if not isinstance(key_node, yaml.ScalarNode) or not isinstance(key_node.value, str):
                continue
            name = key_node.value
            if is_templated(name):
                continue
            line = key_node.start_mark.line + 1
            try:
                value = loader.construct_object(value_node, deep=True)
            except yaml.YAMLError:
                value = None
                known = False
            else:
                known = _is_comparable(value)
            result[name] = (name, value, line, known)
    finally:
        loader.dispose()
    return list(result.values()), False


def _load_vars_files(
    paths_by_entity: dict[str, list[tuple[Path, str]]],
    depths: dict[str, int],
    source: str,
    base_dir: Path,
    view: _FileView,
) -> tuple[dict[str, list[InventoryVariable]], set[str]]:
    """Load definitions for each entity from its vars files.

    Args:
        paths_by_entity: Entity name -> ``(vars file, origin)`` pairs.
        depths: Group depths (used for ``group_vars`` precedence).
        source: ``group_vars`` or ``host_vars``.
        base_dir: Scan base directory for reported file paths.
        view: Scan tree to read from.

    Returns:
        Tuple of entity name -> loaded definitions, and the entities whose
        vars content is opaque.
    """
    result: dict[str, list[InventoryVariable]] = {}
    opaque: set[str] = set()
    for entity, paths in sorted(paths_by_entity.items()):
        depth = depths.get(entity, 0) if source == "group_vars" else 0
        for path, origin in paths:
            definitions, is_opaque = _load_var_file(path, view)
            if is_opaque:
                opaque.add(entity)
            for name, value, line, known in definitions:
                result.setdefault(entity, []).append(
                    InventoryVariable(
                        name=name,
                        value=value,
                        file=_relative_path(path, base_dir),
                        line=line,
                        source=source,
                        entity=entity,
                        depth=depth,
                        origin=origin,
                        known=known,
                    )
                )
    return result, opaque


def discover_inventory(
    playbook_path: str, base_dir: str = "", files: Mapping[str, bytes] | None = None
) -> InventoryData | None:
    """Discover inventory and vars files relative to a playbook.

    Relative playbook paths are resolved against ``base_dir`` and never
    against the process working directory.  ``files`` supplies the scan
    tree contents when the caller (the native validator) does not have the
    engine's scan directory on disk; when provided, the uploaded snapshot is
    authoritative and the filesystem is not read.  When several inventory
    sources are found beside the project, the selected one cannot be
    established statically, so no inventory is returned rather than
    combining them.

    Args:
        playbook_path: Path to the playbook being scanned (graph
            ``file_path``, usually relative to the scan base directory).
        base_dir: Scan base directory used to resolve a relative
            ``playbook_path`` and to report relative file paths.
        files: Optional uploaded file contents keyed by scan-base-relative
            POSIX path.

    Returns:
        Parsed inventory, or None when no unambiguous inventory file is
        found.
    """
    base = _resolve(base_dir) if base_dir else None
    playbook = _absolute_path(playbook_path, base)
    if playbook is None:
        logger.debug("Inventory discovery skipped: relative playbook path %r needs a scan base", playbook_path)
        return None
    playbook = _resolve(playbook)
    scan_base = base or playbook.parent
    view = _FileView(scan_base, files)

    inventory_files = list(_iter_inventory_files(playbook, view))
    if not inventory_files:
        return None
    if len(inventory_files) > 1:
        logger.debug(
            "Inventory discovery skipped: %d candidate inventory sources (%s)",
            len(inventory_files),
            ", ".join(str(path) for path in inventory_files),
        )
        return None

    children: dict[str, set[str]] = {}
    hosts: dict[str, set[str]] = {}
    inline_host_vars: dict[str, list[tuple[str, object, int, Path]]] = {}
    for path in inventory_files:
        try:
            text = view.read_text(path)
        except OSError as exc:
            logger.warning("Inventory file %s could not be read: %s", path, exc)
            continue
        if path.suffix.lower() in (".yml", ".yaml") or (path.suffix == "" and not _looks_like_ini(text)):
            parsed_children, parsed_hosts, parsed_inline = _parse_yaml_inventory(text)
        else:
            parsed_children, parsed_hosts, parsed_inline = _parse_ini_inventory(text)
        for group, group_children in parsed_children.items():
            children.setdefault(group, set()).update(group_children)
        for group, group_hosts in parsed_hosts.items():
            hosts.setdefault(group, set()).update(group_hosts)
        for host, entries in parsed_inline.items():
            for name, value, line in entries:
                inline_host_vars.setdefault(host, []).append((name, value, line, path))

    if not children and not hosts:
        return None

    _normalize_groups(children, hosts)
    depths = _group_depths(children)
    members = _group_members(children, hosts)

    # Only the playbook's own directory has playbook origin.  For a playbook
    # under ``playbooks/`` the project root is a filesystem search root for
    # inventory sources, but vars files found there come from the inventory.
    vars_roots = [(playbook.parent, "playbook")]
    vars_roots.extend((path.parent, "inventory") for path in inventory_files)
    group_vars, opaque_groups = _load_vars_files(
        _collect_vars_paths(vars_roots, "group_vars", view), depths, "group_vars", scan_base, view
    )
    host_vars, opaque_hosts = _load_vars_files(
        _collect_vars_paths(vars_roots, "host_vars", view), {}, "host_vars", scan_base, view
    )

    for host, inline_entries in inline_host_vars.items():
        for name, value, line, path in inline_entries:
            host_vars.setdefault(host, []).append(
                InventoryVariable(
                    name=name,
                    value=value,
                    file=_relative_path(path, scan_base),
                    line=line,
                    source="host_vars",
                    entity=host,
                    origin="inventory",
                    inline=True,
                    known=_is_comparable(value),
                )
            )

    return InventoryData(
        group_children=children,
        group_hosts=hosts,
        group_members=members,
        depths=depths,
        group_vars=group_vars,
        host_vars=host_vars,
        opaque_groups=opaque_groups,
        opaque_hosts=opaque_hosts,
        base_dir=str(scan_base),
    )


def _match_pattern(inventory: InventoryData, token: str) -> set[str] | None:
    """Resolve one host pattern token against the inventory.

    Args:
        inventory: Parsed inventory.
        token: Group name, host name, ``all``, or ``*``.

    Returns:
        Matching hosts, or None when the token cannot be resolved
        statically.
    """
    if token in ("all", "*"):
        return inventory.all_hosts()

    matched: set[str] = set()
    found = False
    for group, members in inventory.group_members.items():
        if fnmatch.fnmatchcase(group, token):
            found = True
            matched |= members
    for host in inventory.all_hosts():
        if fnmatch.fnmatchcase(host, token):
            found = True
            matched.add(host)
    return matched if found else None


def resolve_host_pattern(inventory: InventoryData, pattern: object) -> set[str] | None:
    """Resolve a play ``hosts`` value to concrete hosts.

    Supports comma-separated group/host names, globs, ``all``/``*``, ``!``
    exclusions and ``&`` intersections.  Tokens are applied in Ansible's
    order (plain patterns, then intersections, then exclusions).  Returns
    None for patterns that cannot be resolved statically (templates,
    bracket ranges, ``group:children`` style selectors, or unknown names)
    so callers stay silent rather than guessing.

    Args:
        inventory: Parsed inventory.
        pattern: Raw ``hosts`` option value (string or list of strings).

    Returns:
        Targeted host names, or None when unresolvable.
    """
    if isinstance(pattern, str):
        tokens = [token.strip() for token in pattern.split(",")]
    elif isinstance(pattern, list | tuple):
        tokens = [str(token).strip() for token in pattern]
    else:
        return None
    tokens = [token for token in tokens if token]
    if not tokens:
        return None

    included: set[str] | None = None
    intersections: list[set[str]] = []
    excluded: set[str] = set()
    for raw_token in tokens:
        token = raw_token
        negate = token.startswith("!")
        if negate:
            token = token[1:]
        intersect = token.startswith("&")
        if intersect:
            token = token[1:]
        if not token or is_templated(token) or ":" in token or "[" in token or "]" in token:
            return None
        matched = _match_pattern(inventory, token)
        if matched is None:
            return None
        if intersect:
            intersections.append(matched)
        elif negate:
            excluded |= matched
        else:
            included = set(matched) if included is None else included | matched

    if included is None:
        # Ansible treats an intersection/exclusion-only pattern as starting
        # from ``all``.
        included = inventory.all_hosts()
    for matched in intersections:
        included &= matched
    return included - excluded


def _same_value(left: object, right: object) -> bool:
    """Compare two scalar values type-aware.

    Args:
        left: First value.
        right: Second value.

    Returns:
        True when the values have the same type and compare equal (``True``
        and ``1`` are different).
    """
    return _value_key(left) == _value_key(right)


def _value_key(value: object) -> str:
    """Return a stable identity for a scalar value.

    Args:
        value: Scalar value.

    Returns:
        Type-aware string key (``1`` and ``True`` stay distinct).
    """
    return f"{type(value).__name__}:{value!r}"


def _display_value(value: object) -> YAMLValue:
    """Render a scalar value for a violation dict.

    Args:
        value: Scalar value.

    Returns:
        The value itself when it is a YAML scalar, else its repr.
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return repr(value)


def _definition_key(definition: InventoryVariable) -> tuple[str, int, str, str]:
    """Return the identity of one definition location.

    Args:
        definition: Definition to identify.

    Returns:
        Tuple of file, line, variable name and entity.
    """
    return (definition.file, definition.line, definition.name, definition.entity)


def _index_by_name(definitions: list[InventoryVariable]) -> dict[str, list[InventoryVariable]]:
    """Group definitions by variable name, preserving definition order.

    Args:
        definitions: Definitions loaded for one host.

    Returns:
        Variable name -> definitions of that name.
    """
    index: dict[str, list[InventoryVariable]] = {}
    for definition in definitions:
        index.setdefault(definition.name, []).append(definition)
    return index


def unused_inventory_overrides(inventory: InventoryData, hosts: set[str]) -> list[UnusedOverride]:
    """Find inventory overrides that no targeted host can use.

    A definition is reported only when, for every targeted host that loads
    it, a strictly higher-precedence definition wins with a different
    effective value.  Equal values, ambiguous same-depth winners, unknown
    winning values, opaque vars files and hosts where the definition still
    wins are all left alone.

    Args:
        inventory: Parsed inventory with vars files.
        hosts: Hosts targeted by the playbook.

    Returns:
        Unused overrides sorted by file, line and variable name.
    """
    host_names = sorted(hosts)
    definitions_by_host = {host: inventory.definitions_for_host(host) for host in host_names}
    index_by_host = {host: _index_by_name(definitions) for host, definitions in definitions_by_host.items()}
    names = sorted({name for index in index_by_host.values() for name in index})

    findings: list[UnusedOverride] = []
    for name in names:
        states: dict[tuple[str, int, str, str], _ShadowState] = {}
        ambiguous = False
        for host in host_names:
            matching = index_by_host[host].get(name, [])
            if not matching:
                continue
            top = max(definition.precedence for definition in matching)
            top_definitions = [definition for definition in matching if definition.precedence == top]
            for definition in matching:
                states.setdefault(_definition_key(definition), _ShadowState(definition=definition)).present += 1
            if inventory.host_is_opaque(host) or any(not definition.known for definition in top_definitions):
                # The winning value is unknown: no lower definition can be
                # proven unused for this host.
                for definition in matching:
                    if definition.precedence < top:
                        states[_definition_key(definition)].uncertain += 1
                continue
            if len({_value_key(definition.value) for definition in top_definitions}) > 1:
                # Same-depth groups disagree; Ansible's merge order decides and
                # we cannot reproduce it statically.
                ambiguous = True
                break
            winner = top_definitions[0]
            for definition in matching:
                if definition.precedence < top and not _same_value(definition.value, winner.value):
                    state = states[_definition_key(definition)]
                    state.shadowed += 1
                    if state.winner is None:
                        state.winner = winner
        if ambiguous:
            continue
        for state in states.values():
            if state.definition.known and state.present and state.shadowed == state.present and state.uncertain == 0:
                findings.append(
                    UnusedOverride(
                        variable=state.definition.name,
                        value=state.definition.value,
                        file=state.definition.file,
                        line=state.definition.line,
                        source=state.definition.source,
                        entity=state.definition.entity,
                        shadowed_by=state.winner,
                    )
                )

    findings.sort(key=lambda finding: (finding.file, finding.line, finding.variable))
    return findings


@dataclass
class _ShadowState:
    """Aggregate shadowing evidence for one definition location.

    Attributes:
        definition: The definition being tracked.
        present: Number of targeted hosts that load it.
        shadowed: Number of those hosts where a higher-precedence,
            differently-valued definition wins.
        uncertain: Number of those hosts where an unknown value could win.
        winner: First observed higher-precedence definition.
    """

    definition: InventoryVariable
    present: int = 0
    shadowed: int = 0
    uncertain: int = 0
    winner: InventoryVariable | None = None
