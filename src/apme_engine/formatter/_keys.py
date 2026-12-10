from __future__ import annotations

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from ._common import (
    _BLOCK_BODY_KEYS,
    _COMMAND_MODULES,
    _FORMAT_META_KEYS,
    _KV_RE,
    _TASK_KEY_SET,
    TASK_KEY_ORDER,
)


def _reorder_task_keys(data: object) -> None:
    """Reorder keys in task mappings so name comes first, then action, then meta keys.

    Args:
        data: CommentedSeq, CommentedMap, or nested structure with tasks.
    """
    if isinstance(data, CommentedSeq):
        for item in data:
            _reorder_task_keys(item)
    elif isinstance(data, CommentedMap):
        if "tasks" in data:
            _reorder_task_keys(data["tasks"])
        if "pre_tasks" in data:
            _reorder_task_keys(data["pre_tasks"])
        if "post_tasks" in data:
            _reorder_task_keys(data["post_tasks"])
        if "handlers" in data:
            _reorder_task_keys(data["handlers"])
        if "block" in data:
            _reorder_task_keys(data["block"])
        if "rescue" in data:
            _reorder_task_keys(data["rescue"])
        if "always" in data:
            _reorder_task_keys(data["always"])
        if "roles" in data:
            _reorder_task_keys(data["roles"])

        _reorder_single_task(data)


def _reorder_single_task(mapping: CommentedMap) -> None:
    """Reorder a single task/play CommentedMap: name first, then action, then known keys, then rest.

    For block tasks, ``block``/``rescue``/``always`` are treated as the action
    body and placed after metadata keys (matching ansible-lint key-order).

    Args:
        mapping: CommentedMap for a task or play block.
    """
    keys = list(mapping.keys())
    if len(keys) <= 1:
        return

    has_name = "name" in keys
    if not has_name:
        return

    is_block_task = "block" in keys

    action_key = None
    for k in keys:
        if k not in _TASK_KEY_SET and k != "name":
            action_key = k
            break

    desired: list[str] = []
    if has_name:
        desired.append("name")
    if action_key:
        desired.append(action_key)

    for k in TASK_KEY_ORDER:
        if k in keys and k != "name":
            if is_block_task and k in _BLOCK_BODY_KEYS:
                continue
            desired.append(k)

    if is_block_task:
        for k in ("block", "rescue", "always"):
            if k in keys:
                desired.append(k)

    for k in keys:
        if k not in desired:
            desired.append(k)

    if desired == keys:
        return

    items = [(k, mapping[k]) for k in desired]

    mapping.clear()
    for k, v in items:
        mapping[k] = v


def _find_closing_quote(s: str, quote_char: str) -> int:
    """Return index of the unescaped closing quote in *s*, or -1.

    Args:
        s: String starting with the opening quote character.
        quote_char: The quote character to match (``"`` or ``'``).

    Returns:
        Index of the closing quote, or -1 if not found.
    """
    i = 1
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            i += 2
            continue
        if s[i] == quote_char:
            return i
        i += 1
    return -1


def _parse_kv_string(value: str) -> CommentedMap | None:
    """Parse an old-style ``key=value key2=value2`` string into a CommentedMap.

    Handles quoted values (double and single quotes) and values containing
    spaces/Jinja expressions.

    Args:
        value: String containing key=value pairs (e.g. ``name="foo" gid="bar"``).

    Returns:
        CommentedMap with parsed key-value pairs, or None if the string
        doesn't look like key=value pairs.
    """
    if "=" not in value:
        return None

    result = CommentedMap()
    remaining = value.strip()

    while remaining:
        m = _KV_RE.match(remaining)
        if m is None:
            return None

        key = m.group(1)
        remaining = remaining[m.end() :]

        if remaining.startswith('"') or remaining.startswith("'"):
            quote_char = remaining[0]
            end = _find_closing_quote(remaining, quote_char)
            if end == -1:
                return None
            val = remaining[1:end]
            remaining = remaining[end + 1 :].lstrip()
        elif remaining.startswith("{{"):
            end = remaining.find("}}")
            if end == -1:
                return None
            val = remaining[: end + 2]
            remaining = remaining[end + 2 :].lstrip()
        else:
            parts = remaining.split(None, 1)
            val = parts[0]
            remaining = parts[1] if len(parts) > 1 else ""

        result[key] = val

    return result if len(result) > 0 else None


def _expand_inline_kv_args(data: object) -> None:
    """Walk task mappings and expand old-style ``module: key=val key2=val2`` to dict form.

    Skips command/shell/raw/script modules whose string value is a command,
    not key=value pairs.

    Args:
        data: CommentedSeq, CommentedMap, or nested structure with tasks.
    """
    if isinstance(data, CommentedSeq):
        for item in data:
            _expand_inline_kv_args(item)
    elif isinstance(data, CommentedMap):
        for task_list_key in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            if task_list_key in data:
                _expand_inline_kv_args(data[task_list_key])

        _expand_single_task_kv(data)


def _expand_single_task_kv(mapping: CommentedMap) -> None:
    """Expand key=value string on a module key to a proper YAML mapping.

    Args:
        mapping: CommentedMap for a single task.
    """
    module_key = None
    for k in mapping:
        if k not in _FORMAT_META_KEYS:
            module_key = k
            break

    if module_key is None:
        return

    if module_key in _COMMAND_MODULES:
        return

    value = mapping.get(module_key)
    if not isinstance(value, str) or "=" not in value:
        return

    parsed = _parse_kv_string(value)
    if parsed is not None and len(parsed) > 0:
        mapping[module_key] = parsed


def _force_task_block_style(data: object) -> None:
    """Expand task/play containers and tags so graph nodes have distinct lines.

    Args:
        data: CommentedSeq, CommentedMap, or nested structure with tasks.
    """
    if isinstance(data, CommentedSeq):
        if data:
            data.fa.set_block_style()
        for item in data:
            _force_task_block_style(item)
    elif isinstance(data, CommentedMap):
        if data:
            data.fa.set_block_style()
        tags = data.get("tags")
        if isinstance(tags, CommentedSeq) and tags.fa.flow_style():
            tags.fa.set_block_style()

        for nested_key in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            if nested_key in data:
                _force_task_block_style(data[nested_key])
