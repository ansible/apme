"""Build chunked file bundles from a local path for streaming RPCs."""

import errno
import fnmatch
import os
import stat
import uuid
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from apme.v1.common_pb2 import File, GalaxyServerDef
from apme.v1.engine_pb2 import RuleConfig, ScanChunk, ScanOptions

# Max bytes per ScanChunk message to stay under typical gRPC max message size (e.g. 4 MiB).
CHUNK_MAX_BYTES = 1024 * 1024  # 1 MiB

# Skip these dirs when walking (same kind of ignores as many linters)
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".tox", "htmlcov", ".github", "archives"}

SKIP_FILENAMES = {".travis.yml", ".travis.yaml"}

# Max file size to include (bytes); skip binary-ish or huge files
MAX_FILE_SIZE = 2 * 1024 * 1024  # 2 MiB

_O_NOFOLLOW = int(getattr(os, "O_NOFOLLOW", 0))
_O_DIRECTORY = int(getattr(os, "O_DIRECTORY", 0))
_O_NONBLOCK = int(getattr(os, "O_NONBLOCK", 0))
_O_CLOEXEC = int(getattr(os, "O_CLOEXEC", 0))
_O_PATH = int(getattr(os, "O_PATH", 0))
_O_SEARCH = int(getattr(os, "O_SEARCH", 0))
_O_EXEC = int(getattr(os, "O_EXEC", 0))


# Extensions we care about for Ansible (include these; exclude or skip binary)
TEXT_EXTENSIONS = {
    ".yml",
    ".yaml",
    ".json",
    ".j2",
    ".jinja",
    ".jinja2",
    ".md",
    ".py",
    ".sh",
    ".cfg",
    ".ini",
    ".toml",
    ".yml.sample",
    ".yaml.sample",
    ".tf",
    ".tfvars",
}


def _load_apmeignore(root: Path, root_identity: tuple[int, int] | None = None) -> list[str]:
    """Load ignore patterns from a .apmeignore file in the project root.

    Each non-blank, non-comment line is a glob pattern matched against the
    relative path (directories match with a trailing ``/``).

    Args:
        root: Project root directory containing the .apmeignore file.
        root_identity: Expected ``(st_dev, st_ino)`` of *root* recorded when
            the scan root was resolved, verified during the read.

    Returns:
        List of glob pattern strings. An absent policy returns an empty
        list.

    Raises:
        OSError: If the ignore policy is a symlink, is not a regular file,
            cannot be decoded as UTF-8, or exceeds the maximum supported
            size. A present policy that cannot be applied fails the scan
            instead of continuing without its exclusions; this also covers
            a policy swapped to any symlink (including a dangling one)
            before the read, which no-follow traversal rejects at open
            time. Only a missing policy is treated as absent.
    """
    ignore_file = root / ".apmeignore"
    try:
        text = _read_file_beneath(root, Path(".apmeignore"), root_identity=root_identity).decode("utf-8")
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise OSError(f"Ignore policy is not valid UTF-8: {ignore_file}") from exc
    patterns: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            patterns.append(stripped)
    return patterns


def _matches_ignore(rel_path: str, patterns: list[str]) -> bool:
    """Return True if rel_path matches any of the ignore patterns.

    Args:
        rel_path: Relative file path to check.
        patterns: Glob patterns from .apmeignore.

    Returns:
        True if the path matches at least one pattern.
    """
    rel_parts = Path(rel_path).parts
    for pat in patterns:
        is_dir_pattern = pat.endswith("/")
        normalized = pat.rstrip("/") if is_dir_pattern else pat

        if is_dir_pattern:
            dir_parts = Path(normalized).parts
            if len(rel_parts) >= len(dir_parts) and rel_parts[: len(dir_parts)] == dir_parts:
                return True

        if fnmatch.fnmatch(rel_path, pat):
            return True
        if "/" in pat and fnmatch.fnmatch(rel_path, normalized):
            return True

        for part in rel_parts:
            if fnmatch.fnmatch(part, normalized):
                return True
    return False


def _should_include(path: Path, root: Path, ignore_patterns: list[str] | None = None) -> bool:
    """Determine if a file should be included in the scan based on size, dirs, extensions.

    Args:
        path: Absolute path to the file.
        root: Project root path for relative path checks.
        ignore_patterns: Optional list of glob patterns from .apmeignore.

    Returns:
        True if the file should be included, False otherwise.
    """
    if path.is_symlink() or not path.is_file():
        return False
    try:
        if path.stat().st_size > MAX_FILE_SIZE:
            return False
    except (OSError, RuntimeError):
        return False
    if not _is_contained_without_symlinks(path, root):
        return False
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    parts = rel.parts
    if any(p in SKIP_DIRS for p in parts):
        return False
    if path.name in SKIP_FILENAMES:
        return False
    if ignore_patterns and _matches_ignore(str(rel), ignore_patterns):
        return False
    # Include known text extensions; include files with no extension (e.g. playbook)
    suffix = path.suffix.lower()
    if suffix in TEXT_EXTENSIONS:
        return True
    # Ansible template sources below templates/ may carry any suffix (or none).
    if "templates" in parts[:-1]:
        return True
    if path.name in ("playbook", "main", "meta", "handlers", "tasks", "vars", "defaults"):
        return True
    # Inventory and vars files are commonly extensionless (``hosts``,
    # ``inventory``, ``group_vars/all``, ``host_vars/h``) and L034 reads them
    # from the uploaded scan snapshot.
    if suffix == "":
        if path.name in ("inventory", "hosts"):
            return True
        if any(part in ("group_vars", "host_vars") for part in parts[:-1]):
            return True
    # Include small text files under roles/ and playbooks/
    return bool("roles" in parts or "playbooks" in parts or suffix in (".yml", ".yaml", ".j2"))


@dataclass
class _ScanBundle:
    """Intermediate container for collected files and scan metadata.

    Attributes:
        scan_id: Unique scan identifier.
        project_root: Logical project root name.
        files: Collected File proto messages.
        options: Scan options (ansible version, collection specs, etc.).
        session_id: Session ID for venv reuse.
    """

    scan_id: str
    project_root: str
    files: list[File] = field(default_factory=list)
    options: ScanOptions = field(default_factory=ScanOptions)
    session_id: str = ""


def _require_safe_traversal_support() -> None:
    """Require dir_fd and ``O_NOFOLLOW`` support before filesystem traversal.

    Raises:
        OSError: If the platform cannot open each path component without
            following symbolic links.
    """
    if not _O_NOFOLLOW or not _O_DIRECTORY or os.open not in os.supports_dir_fd:
        raise OSError("No-follow directory traversal is not supported on this platform")
    if not (_O_PATH or _O_SEARCH or _O_EXEC):
        raise OSError("Search-permission directory traversal is not supported on this platform")


def _search_open_flags() -> int:
    """Return no-follow entry flags that need search rather than read permission.

    Returns:
        Open flags using ``O_PATH``/``O_SEARCH``/``O_EXEC``, plus non-blocking
        mode so special files cannot stall resolution.
    """
    return os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC | (_O_PATH or _O_SEARCH or _O_EXEC)


def _directory_open_flags() -> int:
    """Return no-follow directory-handle flags requiring only search permission.

    Returns:
        Open flags for known directory handles during path traversal.
    """
    return _search_open_flags() | _O_DIRECTORY


def _resolve_target_nofollow(original: str | Path) -> Path:
    """Resolve a target by opening every component without following symlinks.

    The returned canonical path is derived from the same component-by-component
    open used for symlink validation, so a target swapped for a symlink cannot
    redirect resolution to a different filesystem entry.

    Args:
        original: Raw target path.

    Returns:
        Canonical absolute target path.

    Raises:
        OSError: If no-follow traversal is unsupported, the target or a parent
            is missing, a component is not a directory, or opening fails.
        ValueError: If any path component is a symbolic link.
    """
    _require_safe_traversal_support()
    raw = Path(original)
    if raw.is_absolute():
        start = Path(raw.anchor)
        canonical_parts = list(start.parts)
        walk_parts = list(raw.parts[1:])
    else:
        start = Path.cwd()
        canonical_parts = list(start.parts)
        walk_parts = list(raw.parts)
    walk_parts = [part for part in walk_parts if part not in ("", ".")]
    entry_flags = _search_open_flags()
    dir_flags = _directory_open_flags()
    dir_fd = os.open(start, dir_flags)
    try:
        for index, part in enumerate(walk_parts):
            last = index == len(walk_parts) - 1
            if part == "..":
                next_fd = os.open("..", dir_flags, dir_fd=dir_fd)
                os.close(dir_fd)
                dir_fd = next_fd
                if len(canonical_parts) > 1:
                    canonical_parts.pop()
                continue
            fd = os.open(part, entry_flags, dir_fd=dir_fd)
            try:
                mode = os.fstat(fd).st_mode
            except OSError:
                os.close(fd)
                raise
            if stat.S_ISLNK(mode):
                os.close(fd)
                raise ValueError(f"Target is or contains a symlink: {original}")
            if last:
                os.close(fd)
                if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                    msg = f"Not a directory or regular file: {original}"
                    raise OSError(errno.EINVAL, msg)
                canonical_parts.append(part)
                continue
            if not stat.S_ISDIR(mode):
                os.close(fd)
                msg = f"Not a directory: {original}"
                raise OSError(errno.ENOTDIR, msg)
            os.close(dir_fd)
            dir_fd = fd
            canonical_parts.append(part)
        return Path(*canonical_parts)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError(f"Target is or contains a symlink: {original}") from exc
        raise
    finally:
        os.close(dir_fd)


def _is_contained_without_symlinks(path: Path, root: Path) -> bool:
    """Return whether *path* is lexically under *root* with no symlinks.

    Checks every component below *root* and verifies the resolved target
    remains inside the resolved root, rejecting both symlink entries and
    paths whose resolved location escapes the scan root.

    Args:
        path: Candidate path inside the scan root.
        root: Scan root directory.

    Returns:
        True if the path is contained and no component is a symlink.
    """
    try:
        rel = path.relative_to(root)
    except ValueError:
        return False
    if not rel.parts:
        return False
    current = root
    for part in rel.parts:
        current = current / part
        try:
            if current.is_symlink():
                return False
        except OSError:
            return False
    try:
        resolved = path.resolve()
        resolved_root = root.resolve()
    except (OSError, RuntimeError):
        return False
    return resolved == resolved_root or resolved_root in resolved.parents


def _stat_identity(path: Path) -> tuple[int, int]:
    """Return the ``(st_dev, st_ino)`` identity of a directory.

    Args:
        path: Directory whose identity is recorded.

    Returns:
        Device and inode numbers identifying the directory instance.
    """
    st = os.stat(path)
    return (st.st_dev, st.st_ino)


def _open_file_beneath(root: Path, rel: Path, root_identity: tuple[int, int] | None = None) -> int:
    """Open a regular file below *root* without following symlinks.

    Walks components relative to an open directory descriptor using
    ``O_NOFOLLOW`` so every component at and below *root* is resolved at
    open time; a symlink swapped in after an earlier check cannot redirect
    the read. Components *above* *root* are only covered when
    *root_identity* is supplied: the root directory is reopened by pathname
    on every call, so an ancestor replaced by a symlink would otherwise
    redirect the open, and the recorded ``(st_dev, st_ino)`` identity is
    verified against the opened descriptor to detect that swap.

    Args:
        root: Canonical scan root directory.
        rel: Relative path with one or more components.
        root_identity: Expected ``(st_dev, st_ino)`` of *root* recorded when
            the scan root was resolved, or None to skip the check.

    Returns:
        Open read-only file descriptor for the target regular file.

    Raises:
        OSError: If no-follow directory traversal is unsupported, the scan
            root moved or was replaced (when *root_identity* is given), any
            component is a symlink, or the target is not a regular file.
        ValueError: If *rel* has no path components.
    """
    parts = rel.parts
    if not parts:
        raise ValueError("Relative path must have at least one component")
    _require_safe_traversal_support()
    dir_flags = _directory_open_flags()
    file_flags = os.O_RDONLY | _O_NOFOLLOW | _O_NONBLOCK | _O_CLOEXEC
    dir_fd = os.open(root, dir_flags)
    try:
        if root_identity is not None and _stat_identity_fd(dir_fd) != root_identity:
            raise OSError(
                errno.ESTALE,
                f"Scan root moved or was replaced during the scan: {root}",
            )
        for part in parts[:-1]:
            next_fd = os.open(part, dir_flags, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = next_fd
        file_fd = os.open(parts[-1], file_flags, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    try:
        is_regular = stat.S_ISREG(os.fstat(file_fd).st_mode)
    except OSError:
        os.close(file_fd)
        raise
    if not is_regular:
        os.close(file_fd)
        raise OSError("Target is not a regular file")
    return file_fd


def _stat_identity_fd(fd: int) -> tuple[int, int]:
    """Return the ``(st_dev, st_ino)`` identity of an open descriptor.

    Args:
        fd: Open file descriptor for the directory.

    Returns:
        Device and inode numbers identifying the directory instance.
    """
    st = os.fstat(fd)
    return (st.st_dev, st.st_ino)


def _read_file_beneath(
    root: Path,
    rel: Path,
    max_bytes: int = MAX_FILE_SIZE,
    root_identity: tuple[int, int] | None = None,
) -> bytes:
    """Read a file below *root* without following symlinks.

    The file is opened via :func:`_open_file_beneath`, then size-checked and
    read from the same descriptor so the checked object is the one read.

    Args:
        root: Canonical scan root directory.
        rel: Relative path to read.
        max_bytes: Maximum allowed file size in bytes.
        root_identity: Expected ``(st_dev, st_ino)`` of *root* recorded when
            the scan root was resolved, verified before the read.

    Returns:
        File contents.

    Raises:
        OSError: If the file cannot be opened safely or exceeds *max_bytes*.
    """
    fd = _open_file_beneath(root, rel, root_identity=root_identity)
    try:
        if os.fstat(fd).st_size > max_bytes:
            raise OSError(errno.EFBIG, f"File exceeds maximum size: more than {max_bytes} bytes")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            chunk = os.read(fd, min(remaining, 65536))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        content = b"".join(chunks)
        if len(content) > max_bytes:
            raise OSError(errno.EFBIG, f"File exceeds maximum size: more than {max_bytes} bytes")
        return content
    finally:
        os.close(fd)


def resolve_common_base(resolved: list[Path]) -> Path:
    """Return the common ancestor directory for pre-resolved targets.

    Single-source helper for CLI ``common_scan_base`` and daemon
    ``build_scan_bundle`` so scan paths and write confinement cannot drift.
    Anchors are the directory itself, or the parent for files.

    Args:
        resolved: Pre-resolved absolute target paths (non-empty).

    Returns:
        Absolute path to the common base directory.

    Raises:
        FileNotFoundError: If targets span filesystem roots.
    """
    if len(resolved) == 1:
        single = resolved[0]
        return single.parent if single.is_file() else single
    anchors = [str(p.parent if p.is_file() else p) for p in resolved]
    try:
        return Path(os.path.commonpath(anchors)).resolve()
    except ValueError as e:
        raise FileNotFoundError(f"Targets share no common path: {e}") from e


def _resolve_targets(
    raw_targets: list[str | Path],
) -> tuple[list[Path], Path]:
    """Normalize raw targets to resolved paths plus common base.

    Args:
        raw_targets: Raw target values (non-empty, strings or Paths).

    Returns:
        Tuple of (resolved absolute targets, common base directory).

    Raises:
        FileNotFoundError: If a target is missing or spans roots.
        ValueError: If a target is or contains a symbolic link, or escapes
            the common scan root.
    """
    targets: list[Path] = []
    for original in raw_targets:
        try:
            targets.append(_resolve_target_nofollow(original))
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Target does not exist: {original}") from exc
    root = resolve_common_base(targets)
    for original, target in zip(raw_targets, targets, strict=False):
        if target != root and root not in target.parents:
            raise ValueError(f"Target escapes scan root via symlink: {original}")
    return targets, root


def _walk_target(target: Path, scope: Path) -> Iterator[tuple[Path, Path]]:
    """Yield ``(path, scope)`` pairs for one target subtree.

    Symlink targets and symlink file/directory entries are skipped.

    Args:
        target: Resolved file or directory target.
        scope: Per-target scope (parent for files, self for dirs).

    Yields:
        tuple[Path, Path]: Candidate path and originating scope.
    """
    if target.is_symlink():
        return
    if target.is_file():
        yield target, scope
        return
    for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not (Path(dirpath) / d).is_symlink()]
        for name in filenames:
            candidate = Path(dirpath) / name
            if candidate.is_symlink():
                continue
            yield candidate, scope


def _is_excluded(
    rel_str: str,
    scope_rel: str | None,
    scoped_pats: list[str] | None,
    cli_excludes: list[str],
    target_scope_rels: list[str],
) -> bool:
    """Apply CLI-exclude and per-target ignore checks for one candidate.

    Bundle-root ``.apmeignore`` is owned by ``_should_include``; this helper
    covers the remaining two scopes so root patterns are matched once.

    Args:
        rel_str: Bundle-relative path string.
        scope_rel: Path string relative to originating scope (or None).
        scoped_pats: Originating scope ``.apmeignore`` patterns (or None).
        cli_excludes: CLI ``--exclude`` patterns.
        target_scope_rels: Path strings relative to each target scope.

    Returns:
        True when the file must be skipped.
    """
    if cli_excludes:
        if _matches_ignore(rel_str, cli_excludes):
            return True
        for target_rel in target_scope_rels:
            if _matches_ignore(target_rel, cli_excludes):
                return True
    return scoped_pats is not None and scope_rel is not None and _matches_ignore(scope_rel, scoped_pats)


def build_scan_bundle(
    target_path: str | Path | Sequence[str | Path],
    scan_id: str | None = None,
    project_root_name: str = "project",
    ansible_core_version: str | None = None,
    collection_specs: list[str] | None = None,
    session_id: str = "",
    galaxy_servers: list[GalaxyServerDef] | None = None,
    rule_configs: Iterable[RuleConfig] | None = None,
    skip_collection_health: bool = False,
    skip_dep_audit: bool = False,
    rescan_deps: bool = False,
    exclude_patterns: Sequence[str] | None = None,
) -> _ScanBundle:
    """Walk target_path (file, directory, or list of files/directories) and collect files.

    Paths in File messages are relative to the project root (target_path if dir, else parent).
    With multiple targets, paths are relative to the common ancestor directory.

    Args:
        target_path: File, directory, or list of files/directories to scan.
        scan_id: Optional scan identifier.
        project_root_name: Name for project root in the request.
        ansible_core_version: Optional Ansible core version.
        collection_specs: Optional list of collection specifiers.
        session_id: Session ID for venv reuse across scans.
        galaxy_servers: Optional Galaxy server definitions (ADR-045).
        rule_configs: Optional per-rule overrides (ADR-041), e.g. from ``.apme/rules.yml``.
        skip_collection_health: Disable collection health validator (ADR-051).
        skip_dep_audit: Disable Python CVE audit validator (ADR-051).
        rescan_deps: Bust the collection health findings cache (ADR-051, ``--rescan-deps``).
        exclude_patterns: Optional CLI ``--exclude`` glob patterns (merged with .apmeignore).

    Returns:
        _ScanBundle with files and options populated.
    """
    raw_targets: list[str | Path] = [target_path] if isinstance(target_path, (str, Path)) else list(target_path)
    if not raw_targets:
        raw_targets = ["."]
    _require_safe_traversal_support()
    targets, root = _resolve_targets(raw_targets)
    root_identity = _stat_identity(root)

    to_visit: list[tuple[Path, Path]] = []
    for target in targets:
        scope = target.parent if target.is_file() else target
        to_visit.extend(_walk_target(target, scope))

    # Ignore patterns come in three scopes, matched against different bases:
    # - bundle-root .apmeignore: matched against bundle-relative paths.
    # - per-target .apmeignore (multi-target only): each matched against paths
    #   relative to its own subtree, so a bare pattern in projA never
    #   suppresses an unrelated projB file.
    # - CLI --exclude: matched against bundle-relative paths and paths
    #   relative to each selected target scope.
    root_ignore = _load_apmeignore(root, root_identity=root_identity)
    scoped_ignores: dict[Path, list[str]] = {}
    if len(targets) > 1:
        for target in targets:
            scope = (target.parent if target.is_file() else target).resolve()
            if scope != root:
                scope_identity = _stat_identity(scope)
                scope_pats = _load_apmeignore(scope, root_identity=scope_identity)
                if scope_pats:
                    scoped_ignores[scope] = scope_pats
    cli_excludes = list(exclude_patterns or [])
    target_scopes: list[Path] = []
    for target in targets:
        scope = (target.parent if target.is_file() else target).resolve()
        if scope not in target_scopes:
            target_scopes.append(scope)

    files = []
    seen: set[str] = set()
    for path, scope in to_visit:
        if not _is_contained_without_symlinks(path, root):
            continue
        if not path.is_file():
            continue
        try:
            resolved_path = path.resolve()
        except (OSError, RuntimeError):
            continue
        if str(resolved_path) in seen:
            continue
        try:
            rel = path.relative_to(root)
        except ValueError:
            continue
        rel_str = str(rel)
        scope_key = scope.resolve()
        origin_pats = scoped_ignores.get(scope_key)
        try:
            scope_rel = str(path.relative_to(scope_key))
        except ValueError:
            continue
        target_scope_rels: list[str] = []
        for target_scope in target_scopes:
            try:
                target_scope_rels.append(str(path.relative_to(target_scope)))
            except ValueError:
                continue
        if _is_excluded(rel_str, scope_rel, origin_pats, cli_excludes, target_scope_rels):
            continue
        if not _should_include(path, root, root_ignore):
            continue
        try:
            content = _read_file_beneath(root, rel, root_identity=root_identity)
        except (OSError, RuntimeError, ValueError):
            continue
        if b"\x00" in content[:8192]:
            continue
        seen.add(str(resolved_path))
        files.append(File(path=rel_str, content=content))

    options = ScanOptions()
    if ansible_core_version:
        options.ansible_core_version = ansible_core_version
    if collection_specs:
        options.collection_specs.extend(collection_specs)
    if session_id:
        options.session_id = session_id
    if galaxy_servers:
        options.galaxy_servers.extend(galaxy_servers)
    if rule_configs:
        options.rule_configs.extend(rule_configs)
    if skip_collection_health:
        options.skip_collection_health = True
    if skip_dep_audit:
        options.skip_dep_audit = True
    if rescan_deps:
        options.rescan_deps = True

    resolved_scan_id = scan_id or str(uuid.uuid4())

    return _ScanBundle(
        scan_id=resolved_scan_id,
        project_root=project_root_name,
        files=files,
        options=options,
        session_id=session_id,
    )


def yield_scan_chunks(
    target_path: str | Path | Sequence[str | Path],
    scan_id: str | None = None,
    project_root_name: str = "project",
    ansible_core_version: str | None = None,
    collection_specs: list[str] | None = None,
    chunk_max_bytes: int = CHUNK_MAX_BYTES,
    session_id: str = "",
    galaxy_servers: list[GalaxyServerDef] | None = None,
    rule_configs: Iterable[RuleConfig] | None = None,
    skip_collection_health: bool = False,
    skip_dep_audit: bool = False,
    rescan_deps: bool = False,
    exclude_patterns: Sequence[str] | None = None,
) -> Iterator[ScanChunk]:
    """Yield ScanChunk messages for FixSession/FormatStream so the total request stays under gRPC message limits.

    First chunk includes scan_id, project_root, options; subsequent chunks carry only files.
    Last chunk has last=True.

    Args:
        target_path: File, directory, or list of files/directories to scan.
        scan_id: Optional scan identifier.
        project_root_name: Name for project root.
        ansible_core_version: Optional Ansible core version.
        collection_specs: Optional list of collection specifiers.
        chunk_max_bytes: Max serialized size per chunk (default 1 MiB).
        session_id: Session ID for venv reuse across scans.
        galaxy_servers: Optional Galaxy server definitions (ADR-045).
        rule_configs: Optional per-rule overrides (ADR-041).
        skip_collection_health: Disable collection health validator (ADR-051).
        skip_dep_audit: Disable Python CVE audit validator (ADR-051).
        rescan_deps: Bust the collection health findings cache (ADR-051, ``--rescan-deps``).
        exclude_patterns: Optional CLI ``--exclude`` glob patterns.

    Yields:
        ScanChunk: ScanChunk messages for streaming.
    """
    req = build_scan_bundle(
        target_path,
        scan_id=scan_id,
        project_root_name=project_root_name,
        ansible_core_version=ansible_core_version,
        collection_specs=collection_specs,
        session_id=session_id,
        galaxy_servers=galaxy_servers,
        rule_configs=rule_configs,
        skip_collection_health=skip_collection_health,
        skip_dep_audit=skip_dep_audit,
        rescan_deps=rescan_deps,
        exclude_patterns=exclude_patterns,
    )
    files: list[File] = list(req.files)
    if not files:
        yield ScanChunk(
            scan_id=req.scan_id or "",
            project_root=req.project_root,
            options=req.options,
            files=[],
            last=True,
        )
        return
    opts = req.options
    batch: list[File] = []
    batch_bytes = 0
    first_chunk = True
    for f in files:
        msg_size = len(f.path.encode()) + len(f.content)
        if batch and batch_bytes + msg_size > chunk_max_bytes:
            chunk_kwargs: dict[str, object] = {
                "files": batch,
                "last": False,
            }
            if first_chunk:
                chunk_kwargs["scan_id"] = req.scan_id or ""
                chunk_kwargs["project_root"] = req.project_root
                chunk_kwargs["options"] = opts
            yield ScanChunk(**chunk_kwargs)
            first_chunk = False
            batch = []
            batch_bytes = 0
        batch.append(f)
        batch_bytes += msg_size
    final_kwargs: dict[str, object] = {
        "files": batch,
        "last": True,
    }
    if first_chunk:
        final_kwargs["scan_id"] = req.scan_id or ""
        final_kwargs["project_root"] = req.project_root
        final_kwargs["options"] = opts
    yield ScanChunk(**final_kwargs)
