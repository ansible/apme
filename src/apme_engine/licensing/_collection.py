"""Module split from the original oversized source file."""

from __future__ import annotations

import os
from pathlib import Path

from ._common import (
    _MAX_LICENSE_FILE_BYTES,
    _MAX_LICENSE_FILES,
    _SUPPLEMENTAL_RESTRICTIONS,
    _UNVERIFIED_LICENSES,
)
from ._spdx import (
    _collapse,
    canonical_spdx,
    is_spdx_id,
)
from ._text import (
    detect_license_text,
)


def join_licenses(values: list[str]) -> str:
    """Combine several license values into one SPDX-ish expression.

    A list of SPDX identifiers reads as a choice, so it becomes an ``OR``
    expression.  A list that is not fully SPDX cannot express a choice and is
    joined with ``AND`` instead: a consumer is bound by every declared value,
    so joining ````["MIT", "SSPL-1.0", "Custom terms"]`` with commas would let
    the ``MIT`` hint make the whole list look open source.

    Args:
        values: Raw license strings (may be empty, free text, or SPDX ids).

    Returns:
        ``" OR "``-joined canonical identifiers when all values are SPDX
        identifiers, otherwise the ``" AND "``-joined declarations.
    """
    cleaned = [_collapse(value) for value in values if _collapse(value)]
    if not cleaned:
        return ""
    canonical = [canonical_spdx(value) for value in cleaned]
    if all(canonical):
        unique: list[str] = []
        for value in canonical:
            if value not in unique:
                unique.append(value)
        return " OR ".join(unique)
    unique_text: list[str] = []
    for value in cleaned:
        if value not in unique_text:
            unique_text.append(value)
    return " AND ".join(unique_text)


def license_from_collection_files(collection_dir: Path, license_file: str = "") -> str:
    """Derive a collection license from on-disk license files.

    Handles the REUSE/SPDX layout most collections in the ``ansible`` package
    now use: ``MANIFEST.json`` carries ``license: []`` plus a ``license_file``
    (``COPYING``/``LICENSE``) and sometimes an SPDX-named ``LICENSES/``
    directory.  Machine-readable sources win: an SPDX-named ``license_file``
    stem, then ``LICENSES/<id>.txt``, then the body of ``license_file``, and
    finally the file name itself so the reader at least sees where to look.

    ``LICENSES/`` entries describe the licenses *used by files* in the
    collection, not alternatives the consumer may choose between, so they are
    joined with ``AND``: joining them with ``OR`` would let an open-source
    entry hide a ``LicenseRef-`` (source-available) sibling, and would tell
    SBOM consumers they may pick either license.  Only lone identifiers count:
    an expression-shaped file name such as ``MIT OR ISC.txt`` is not verifiable
    from a directory listing, so it marks the listing unverified instead of
    contributing a precedence-sensitive expression.  So does an entry that does
    not name a license at all: ``MIT.txt`` beside ``Commercial License.txt``
    yields an unverified listing, never a lone ``MIT``.

    Collection metadata is untrusted: only regular files whose resolved path
    stays inside *collection_dir* are read, at most ``_MAX_LICENSE_FILE_BYTES``
    of each, and a ``LICENSES/`` directory larger than ``_MAX_LICENSE_FILES``
    entries is not summarized at all, so a traversal path or multi-gigabyte
    symlink cannot exhaust the scan worker and an unverified listing cannot
    hide a restricted license.

    Args:
        collection_dir: Installed collection directory.
        license_file: ``license_file`` value from collection metadata.

    Returns:
        SPDX identifier/expression, file name, or ``""``.
    """
    name = _collapse(license_file)
    root = _collection_root(collection_dir)
    if name and root is not None and _contained_path(root, name) is not None:
        stem_id = canonical_spdx(Path(name).stem)
        if stem_id:
            return stem_id
    if root is not None:
        ids = _licenses_directory_ids(root)
        if ids is None:
            return _UNVERIFIED_LICENSES
        if ids:
            return " AND ".join(ids)
    if name:
        detected = _read_license_body(root, name)
        if detected:
            return detected
        return name
    return ""


def _collection_root(collection_dir: Path) -> Path | None:
    """Resolve an installed collection directory, following symlinks.

    Args:
        collection_dir: Installed collection directory.

    Returns:
        Resolved directory, or None when it cannot be resolved.
    """
    try:
        root = collection_dir.resolve()
    except (OSError, RuntimeError):
        return None
    return root if root.is_dir() else None


def _contained_path(root: Path, relative: str) -> Path | None:
    """Return a path inside *root*, or None when it escapes or is not a file.

    Args:
        root: Resolved collection directory.
        relative: Collection-controlled relative path.

    Returns:
        Resolved regular file inside *root*, or None.
    """
    if not relative or Path(relative).is_absolute():
        return None
    try:
        candidate = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError):
        # `Path.resolve` raises ValueError for a path with an embedded NUL.
        return None
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def _contained_dir(root: Path, name: str) -> Path | None:
    """Return a subdirectory inside *root*, or None when it escapes.

    Args:
        root: Resolved collection directory.
        name: Single directory name, e.g. ``LICENSES``.

    Returns:
        Resolved directory inside *root*, or None.
    """
    try:
        candidate = (root / name).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not candidate.is_relative_to(root) or not candidate.is_dir():
        return None
    return candidate


def _licenses_directory_ids(root: Path) -> list[str] | None:
    """Collect SPDX ids from an ``LICENSES/`` directory.

    A listing larger than ``_MAX_LICENSE_FILES`` is reported as incomplete
    rather than truncated: dropping entries could hide a restricted license
    behind an open-source sibling and make the collection look usable.  For the
    same reason an entry that cannot be identified as a lone SPDX identifier,
    or that resolves outside the collection, makes the whole listing
    unverifiable instead of being skipped.

    Args:
        root: Resolved collection directory.

    Returns:
        Sorted distinct SPDX identifiers, an empty list when there is no usable
        directory, or None when the directory cannot be verified in full.
    """
    spdx_dir = _contained_dir(root, "LICENSES")
    if spdx_dir is None:
        return []
    ids: list[str] = []
    examined = 0
    try:
        with os.scandir(spdx_dir) as entries:
            for entry in entries:
                examined += 1
                if examined > _MAX_LICENSE_FILES:
                    return None
                try:
                    if not entry.is_file() or not Path(entry.path).resolve().is_relative_to(root):
                        return None
                except OSError:
                    return None
                spdx_id = canonical_spdx(Path(entry.name).stem)
                if not spdx_id or not is_spdx_id(spdx_id):
                    # An unidentified or expression-shaped file name
                    # (``Commercial License.txt``, ``MIT OR ISC.txt``) cannot be
                    # verified: skipping it would drop a restricted sibling and
                    # leave the remaining open-source ids looking like the whole
                    # listing, while the directory records only that a file
                    # exists, not how its alternatives relate.
                    return None
                if spdx_id not in ids:
                    ids.append(spdx_id)
    except OSError:
        return None
    return sorted(ids)


def _license_body_value(text: str, detected: str) -> str:
    """Combine a license detected in a body with any supplemental restriction.

    Args:
        text: License text that *detected* was recognized in.
        detected: SPDX identifier recognized in the text, or ``""``.

    Returns:
        SPDX identifier, a restriction display form when only a restriction was
        recognized, or the identifier with the restriction appended (`MIT with
        Commons Clause`) so classification sees both.
    """
    restriction = _supplemental_restriction(text)
    if restriction:
        # A restriction appended to a base license is not a license of its own:
        # keep both so classification does not report the bare grant.
        return f"{detected} with {restriction}" if detected else restriction
    return detected


def _read_license_body(root: Path | None, relative: str) -> str:
    """Detect a license from a bounded read of a collection license file.

    Args:
        root: Resolved collection directory, or None when unresolvable.
        relative: ``license_file`` value from collection metadata.

    Returns:
        SPDX identifier, or ``""`` when the file is unusable or unrecognized.
    """
    if root is None:
        return ""
    candidate = _contained_path(root, relative)
    if candidate is None:
        return ""
    try:
        with candidate.open("rb") as handle:
            # One byte past the limit distinguishes a complete file from a
            # truncated prefix: a restriction can sit beyond the read window,
            # so a partial body would report the grant without it.
            body = handle.read(_MAX_LICENSE_FILE_BYTES + 1)
    except OSError:
        return ""
    if len(body) > _MAX_LICENSE_FILE_BYTES:
        return ""
    text = body.decode("utf-8", errors="replace")
    return _license_body_value(text, detect_license_text(text))


def _supplemental_restriction(text: str) -> str:
    """Return an explicit supplemental restriction named in a license body.

    Only restrictions that are *added to* a base license are detected here.
    The generic proprietary markers cannot be used on a body: BSD boilerplate
    legitimately contains "All rights reserved" and GPL text mentions
    "commercial" without being a commercial license.

    Args:
        text: Decoded license file contents.

    Returns:
        Display form of the restriction (``Commons Clause``), or ``""``.
    """
    lowered = text.lower()
    for marker, display in _SUPPLEMENTAL_RESTRICTIONS:
        if marker in lowered:
            return display
    return ""
