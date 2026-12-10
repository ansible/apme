from __future__ import annotations

import difflib
import os
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from apme_engine.engine.finder import (
    TaskfileSourceContext,
    could_be_taskfile,
    role_roots_from_paths,
    taskfile_source_context,
)
from apme_engine.engine.yaml_utils import FormattedYAML

from ._common import (
    _PLAY_KEYS,
    _TASK_LIST_KEYS,
    SKIP_DIRS,
    YAML_EXTENSIONS,
    FormatResult,
)
from ._keys import (
    _expand_inline_kv_args,
    _force_task_block_style,
    _reorder_task_keys,
)
from ._layout import (
    _add_task_spacing,
    _collapse_blank_lines,
    _is_import_playbook_key,
    _strip_task_internal_blanks,
)
from ._text import (
    _fix_jinja_spacing,
    _fix_tabs,
    _quote_free_form_args,
)
from ._version import (
    _normalize_min_ansible_version,
)


def format_content(
    text: str, filename: str = "<stdin>", *, source_context: TaskfileSourceContext | None = None
) -> FormatResult:
    """Format a YAML string.

    Load and dump failures are best-effort: the original content is returned
    unchanged (for example empty flow sequences with preceding comments that
    trip a ruamel.yaml emitter IndexError on dump).

    Args:
        text: Raw YAML content.
        filename: Filename for diff output (default: "<stdin>").
        source_context: Task-source provenance supplied by a directory or upload batch.

    Returns:
        FormatResult with original, formatted, diff.
    """
    original = text

    text = _fix_tabs(text)
    text = _quote_free_form_args(text)

    yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))

    try:
        data = yaml.load(text)
    except Exception as exc:
        return FormatResult(
            path=Path(filename),
            original=original,
            formatted=original,
            changed=False,
            diff="",
            error=f"YAML load failed: {exc}",
        )

    if data is None or not isinstance(data, CommentedMap | CommentedSeq | list | dict):
        return FormatResult(
            path=Path(filename),
            original=original,
            formatted=original,
            changed=False,
            diff="",
        )

    entries = data if isinstance(data, CommentedSeq) else [data]
    has_play_structure = any(
        isinstance(item, CommentedMap)
        and any(
            isinstance(key, str) and (key in _PLAY_KEYS | _TASK_LIST_KEYS | {"roles"} or _is_import_playbook_key(key))
            for key in item
        )
        for item in entries
    )
    if has_play_structure or could_be_taskfile(body=text, data=entries, fpath=filename, source_context=source_context):
        _force_task_block_style(data)

    if isinstance(data, CommentedSeq):
        for item in data:
            _expand_inline_kv_args(item)
            _reorder_task_keys(item)
    elif isinstance(data, CommentedMap):
        _expand_inline_kv_args(data)
        _reorder_task_keys(data)
        _normalize_min_ansible_version(data)

    try:
        formatted = yaml.dumps(data)
        formatted = _fix_jinja_spacing(formatted)
        formatted = _collapse_blank_lines(formatted)
        formatted = _strip_task_internal_blanks(formatted)
        formatted = _add_task_spacing(formatted)
    except Exception as exc:
        return FormatResult(
            path=Path(filename),
            original=original,
            formatted=original,
            changed=False,
            diff="",
            error=f"YAML dump/post-process failed: {exc}",
        )

    changed = formatted != original
    diff = ""
    if changed:
        diff = "".join(
            difflib.unified_diff(
                original.splitlines(keepends=True),
                formatted.splitlines(keepends=True),
                fromfile=f"a/{filename}",
                tofile=f"b/{filename}",
            )
        )

    return FormatResult(
        path=Path(filename),
        original=original,
        formatted=formatted,
        changed=changed,
        diff=diff,
    )


def format_file(path: Path, *, source_context: TaskfileSourceContext | None = None) -> FormatResult:
    """Format a single YAML file on disk.

    Args:
        path: Path to the YAML file.
        source_context: Task-source provenance supplied by a directory batch.

    Returns:
        FormatResult with original, formatted, diff.
    """
    text = path.read_text(encoding="utf-8")
    result = format_content(text, filename=str(path), source_context=source_context)
    result.path = path
    return result


def format_directory(
    root: Path,
    exclude_patterns: list[str] | None = None,
) -> list[FormatResult]:
    """Walk a directory and format all .yml/.yaml files.

    Args:
        root: Root directory to walk.
        exclude_patterns: Optional glob patterns to exclude (e.g. ["vendor/*"]).

    Returns:
        List of FormatResult for each formatted file.
    """
    results: list[FormatResult] = []
    paths: list[Path] = []
    exclude = set(exclude_patterns or [])

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

        rel_dir = Path(dirpath).relative_to(root)
        if any(_matches_glob(str(rel_dir / "*"), pat) for pat in exclude):
            dirnames.clear()
            continue

        for fname in sorted(filenames):
            fpath = Path(dirpath) / fname
            if fpath.suffix not in YAML_EXTENSIONS:
                continue

            rel = fpath.relative_to(root)
            if any(_matches_glob(str(rel), pat) for pat in exclude):
                continue

            paths.append(fpath)

    role_roots = role_roots_from_paths([str(path) for path in paths])
    for path in paths:
        context = taskfile_source_context(str(path), str(root), role_roots)
        results.append(format_file(path, source_context=context))

    return results


def _matches_glob(path_str: str, pattern: str) -> bool:
    """Simple glob matching using fnmatch.

    Args:
        path_str: Path string to match.
        pattern: Glob pattern (e.g. "vendor/*").

    Returns:
        True if path matches pattern.
    """
    import fnmatch

    return fnmatch.fnmatch(path_str, pattern)


def check_idempotent(result: FormatResult) -> bool:
    """Verify that formatting the formatted output produces no further changes.

    Args:
        result: FormatResult from a previous format run.

    Returns:
        True if second format produces no changes.
    """
    second = format_content(result.formatted, filename=str(result.path))
    return not second.changed
