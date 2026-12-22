"""Session upload ingress: path normalization, hashing, and append with caps.

Extracted from :mod:`apme_engine.daemon.engine_server` so upload admission
has a focused owner and test target. Behavior-preserving move: per-session
aggregate caps (``APME_SESSION_MAX_UPLOAD_BYTES`` /
``APME_SESSION_MAX_UPLOAD_FILES``) are enforced before mutating any state and
shared with the Gateway WebSocket upload path.
"""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections.abc import Mapping
from typing import cast

from apme.v1.common_pb2 import File
from apme.v1.engine_pb2 import ScanChunk
from apme_engine.config_env import get_env_int
from apme_engine.daemon.session import SessionState

_DEPENDENCY_FILES_FIELD = "dependency_files"


def dependency_upload_files(chunk: ScanChunk) -> list[File]:
    """Access the additive field absent from the legacy partial protobuf hints.

    Args:
        chunk: Upload message.

    Returns:
        Repeated dependency files.
    """
    return cast(list[File], getattr(chunk, _DEPENDENCY_FILES_FIELD))


# Per-session aggregate upload caps enforced in _session_upload_append and
# _accumulate_chunks (PE-35), and mirrored by the Gateway WebSocket upload
# path. Parsed safely: env typos fall back to defaults with a warning instead
# of crashing the daemon at import or inverting a guard.
SESSION_MAX_UPLOAD_BYTES_DEFAULT = 256 * 1024 * 1024
SESSION_MAX_UPLOAD_FILES_DEFAULT = 2000


def session_max_upload_bytes() -> int:
    """Return the per-session aggregate upload byte limit.

    Reads ``APME_SESSION_MAX_UPLOAD_BYTES`` using the shared safe parser so
    invalid, non-positive, or non-integer values fall back to the default.

    Returns:
        Positive maximum upload bytes per session.
    """
    return get_env_int("APME_SESSION_MAX_UPLOAD_BYTES", SESSION_MAX_UPLOAD_BYTES_DEFAULT, min_value=1)


def session_max_upload_files() -> int:
    """Return the per-session aggregate upload file-count limit.

    Reads ``APME_SESSION_MAX_UPLOAD_FILES`` using the shared safe parser so
    invalid, non-positive, or non-integer values fall back to the default.

    Returns:
        Positive maximum upload file count per session.
    """
    return get_env_int("APME_SESSION_MAX_UPLOAD_FILES", SESSION_MAX_UPLOAD_FILES_DEFAULT, min_value=1)


_SESSION_MAX_UPLOAD_BYTES = session_max_upload_bytes()
_SESSION_MAX_UPLOAD_FILES = session_max_upload_files()


def _normalize_upload_path(path: str) -> str:
    """Normalize an upload path to a session-relative posix key.

    Upload keys must match materialized file paths: posix-style separators,
    no leading slash, ``.``/``..`` collapsed. Paths escaping the session
    root are rejected so ``original_files`` keys always match the files
    written by ``write_chunked_fs``.

    Args:
        path: Raw ``File.path`` from an upload chunk.

    Returns:
        Normalized relative posix path.

    Raises:
        ValueError: If the path is empty or escapes the session root.
    """
    posix = path.replace("\\", "/").lstrip("/")
    normalized = posixpath.normpath(posix)
    if not normalized or normalized == "." or normalized == ".." or normalized.startswith("../"):
        raise ValueError(f"Upload path escapes session root or is empty: {path!r}")
    return normalized


def validate_dependency_path(path: str) -> str:
    """Validate dependency layout and identifiers before filesystem access.

    Args:
        path: Uploaded dependency path.

    Returns:
        Normalized dependency path.

    Raises:
        ValueError: Invalid collection, role or install layout.
    """
    if "\0" in path:
        raise ValueError("Invalid dependency install path")
    normalized = _normalize_upload_path(path)
    parts = normalized.split("/")
    collection = (
        parts[0] == "ansible_collections"
        and len(parts) >= 4
        and all(re.fullmatch(r"[a-z][a-z0-9_]*", part) for part in parts[1:3])
    )
    role = parts[0] == "roles" and len(parts) >= 3 and re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", parts[1])
    if not (collection or role):
        raise ValueError("Invalid dependency install path")
    return normalized


def _hash_upload_files(files: Mapping[str, bytes]) -> str:
    """SHA-256 over sorted ``(path, content)`` pairs for payload comparison.

    Args:
        files: Normalized path-to-content mapping (e.g. ``original_files``).

    Returns:
        Hex digest identifying the exact payload bytes.
    """
    digest = hashlib.sha256()
    for path in sorted(files):
        encoded = path.encode("utf-8")
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)
        digest.update(len(files[path]).to_bytes(8, "big"))
        digest.update(files[path])
    return digest.hexdigest()


hash_upload_files = _hash_upload_files


def _hash_upload_chunk(chunk: ScanChunk) -> str:
    """Hash a chunk's payload with the same normalize+dedup as append.

    The digest covers only this chunk's files — not the accumulated
    session payload. Compare retried terminal chunks against the
    terminal-chunk hash captured at seal time
    (``SessionState.upload_sealed_chunk_hash``), never against the
    full-payload ``upload_sealed_hash``.

    Args:
        chunk: Upload chunk carrying ``File`` entries.

    Returns:
        Hex digest of the chunk payload.

    Raises:
        ValueError: If a path escapes the session root.
    """  # noqa: DOC502 -- the raise lives in _normalize_upload_path
    staged: dict[str, bytes] = {}
    for f in chunk.files:
        staged[_normalize_upload_path(f.path)] = f.content  # type: ignore[attr-defined]
    for f in dependency_upload_files(chunk):
        staged[".git-dependencies/" + _normalize_upload_path(f.path)] = f.content
    return _hash_upload_files(staged)


def _session_upload_append(session: SessionState, chunk: ScanChunk) -> None:
    """Append upload chunk files using normalized session-relative keys.

    Paths are normalized with :func:`_normalize_upload_path` — the same
    helper applied on the materialization path — so ``original_files``
    keys always match materialized files. Per-session aggregate caps
    (``APME_SESSION_MAX_UPLOAD_BYTES`` / ``APME_SESSION_MAX_UPLOAD_FILES``)
    are enforced before mutating any state.

    Args:
        session: Active session whose ``original_files``/``working_files``
            receive the uploaded content.
        chunk: Upload chunk carrying ``File`` entries.

    Raises:
        ValueError: If the session already processed its terminal chunk
            (post-seal uploads are rejected — start a new session), if a
            path escapes the session root, or if an aggregate upload cap
            would be exceeded.
    """
    if session.upload_sealed:
        raise ValueError("Session upload already processed: start a new session for additional files")
    if any(_normalize_upload_path(f.path).startswith(".git-dependencies/") for f in chunk.files):  # type: ignore[attr-defined]
        raise ValueError("Reserved dependency upload path")
    staged = [(_normalize_upload_path(f.path), f.content) for f in chunk.files]  # type: ignore[attr-defined]
    for f in dependency_upload_files(chunk):
        path = validate_dependency_path(f.path)
        staged.append((".git-dependencies/" + path, f.content))
    existing = dict(session.original_files)
    existing.update({".git-dependencies/" + p: c for p, c in session.dependency_files.items()})
    # One chunk may repeat a path (e.g. `a.yml` + `./a.yml` normalize
    # alike): last copy wins, accounted once so byte math stays exact.
    deduped: dict[str, bytes] = {}
    for path, content in staged:
        deduped[path] = content
    staged = list(deduped.items())
    new_keys = {path for path, _ in staged} - set(existing)
    file_total = len(existing) + len(new_keys)
    if file_total > _SESSION_MAX_UPLOAD_FILES:
        raise ValueError(f"Session upload file limit exceeded: {file_total} files (max {_SESSION_MAX_UPLOAD_FILES})")
    current_bytes = sum(len(content) for content in existing.values())
    replaced_bytes = sum(len(existing[path]) for path, _ in staged if path in existing)
    incoming_bytes = sum(len(content) for _, content in staged)
    byte_total = current_bytes - replaced_bytes + incoming_bytes
    if byte_total > _SESSION_MAX_UPLOAD_BYTES:
        raise ValueError(
            f"Session upload size limit exceeded: {byte_total} bytes (max {_SESSION_MAX_UPLOAD_BYTES} bytes)"
        )
    for path, content in staged:
        if path.startswith(".git-dependencies/"):
            session.dependency_files[path.removeprefix(".git-dependencies/")] = content
            continue
        session.original_files[path] = content
        session.working_files[path] = content
