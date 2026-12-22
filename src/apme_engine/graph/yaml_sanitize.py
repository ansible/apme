"""YAML parsing, alias sanitization, and scalar patching helpers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol, cast

from apme_engine.graph.types import YAMLValue

if TYPE_CHECKING:
    pass

from apme_engine.graph.content_model import ContentNode as ContentNode
from apme_engine.graph.content_model import NodeState as NodeState


def _as_str_list(v: object) -> list[str]:
    """Coerce a value to a list of strings.

    Args:
        v: Scalar, list, or ``None`` (e.g. YAML ``tags`` / ``notify``).

    Returns:
        List of string values; empty list for ``None``.
    """
    if v is None:
        return []
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        return [str(x) for x in v]
    return []


_TASK_META_KEYS = frozenset(
    {
        "name",
        "when",
        "changed_when",
        "failed_when",
        "register",
        "notify",
        "listen",
        "become",
        "become_user",
        "become_method",
        "become_flags",
        "delegate_to",
        "run_once",
        "connection",
        "ignore_errors",
        "ignore_unreachable",
        "no_log",
        "tags",
        "environment",
        "vars",
        "args",
        "loop",
        "loop_control",
        "with_items",
        "with_dict",
        "with_fileglob",
        "with_subelements",
        "with_sequence",
        "with_nested",
        "with_first_found",
        "block",
        "rescue",
        "always",
        "any_errors_fatal",
        "max_fail_percentage",
        "check_mode",
        "diff",
        "throttle",
        "timeout",
        "retries",
        "delay",
        "until",
        "debugger",
        "module_defaults",
        "collections",
        "action",
        "local_action",
    }
)


class _YamlDumper(Protocol):
    """Minimal serializer interface used for rendering scalar YAML values."""

    def dumps(self, data: YAMLValue) -> str:
        """Serialize a YAML value to text.

        Args:
            data: YAML value to serialize.

        Returns:
            Serialized YAML string.
        """
        ...


_SCALAR_CHANGE_KEYS = frozenset(
    {
        "name",
        "when",
        "become",
        "become_user",
        "become_method",
        "become_flags",
        "register",
        "no_log",
        "ignore_errors",
        "changed_when",
        "failed_when",
        "delegate_to",
    }
)

_BECOME_KEYS = frozenset({"become", "become_user", "become_method", "become_flags"})

_EXTERNAL_ALIAS_PLACEHOLDER = "__apme_external_alias__"


@dataclass(frozen=True)
class _SanitizedFragment:
    """Sanitized YAML fragment and provenance for external aliases and merges.

    Attributes:
        text: YAML text with external aliases and merges replaced by
            parseable placeholders.
        external_merge_paths: Mapping paths that contained a merge key
            resolving to an external anchor. Paths are relative to the
            fragment's top-level task mapping.
        value_aliases: External value aliases keyed by their relative path.
        merge_aliases: External merge aliases keyed by the mapping path
            containing the merge key.
    """

    text: str
    external_merge_paths: frozenset[tuple[str | int, ...]] = frozenset()
    value_aliases: Mapping[tuple[str | int, ...], str] = field(default_factory=dict)
    merge_aliases: Mapping[tuple[str | int, ...], tuple[str, ...]] = field(default_factory=dict)


@dataclass
class _AliasPathFrame:
    """Parser state for resolving an external alias path.

    Attributes:
        kind: Container kind, ``"map"`` or ``"seq"``.
        path: Path of this container relative to the parsed root.
        expecting_key: Whether a mapping frame expects its next key.
        pending_key: Mapping key awaiting its value.
        next_index: Next sequence item index.
        merge_path: Mapping path for a merge-value sequence, if any.
        is_merge_sequence: Whether this sequence is a ``<<`` merge value.
    """

    kind: str
    path: tuple[str | int, ...]
    expecting_key: bool = True
    pending_key: str | None = None
    next_index: int = 0
    merge_path: tuple[str | int, ...] | None = None
    is_merge_sequence: bool = False


def _task_relative_path(path: tuple[str | int, ...]) -> tuple[str | int, ...]:
    """Strip a root list wrapper index from a parsed task path.

    Args:
        path: Parsed YAML path.

    Returns:
        Path relative to the task mapping.
    """
    return path[1:] if path and isinstance(path[0], int) else path


def _external_alias_sources(
    yaml_text: str,
    internal_anchors: set[str],
) -> tuple[dict[tuple[str | int, ...], str], dict[tuple[str | int, ...], tuple[str, ...]]]:
    """Map external alias occurrences to their paths in a task fragment.

    Args:
        yaml_text: Raw YAML task fragment.
        internal_anchors: Anchor names defined within the fragment.

    Returns:
        Tuple of value-alias paths and merge-alias mapping paths.
    """
    from ruamel.yaml.events import (  # noqa: PLC0415
        AliasEvent,
        MappingEndEvent,
        MappingStartEvent,
        ScalarEvent,
        SequenceEndEvent,
        SequenceStartEvent,
    )
    from ruamel.yaml.main import YAML  # noqa: PLC0415

    value_aliases: dict[tuple[str | int, ...], str] = {}
    merge_aliases: dict[tuple[str | int, ...], list[str]] = {}
    frames: list[_AliasPathFrame] = []
    try:
        events = YAML(typ="rt", pure=True).parse(yaml_text)
        for event in events:
            if isinstance(event, MappingStartEvent | SequenceStartEvent):
                is_mapping = isinstance(event, MappingStartEvent)
                child_path: tuple[str | int, ...]
                merge_path: tuple[str | int, ...] | None = None
                if not frames:
                    child_path = ()
                else:
                    parent = frames[-1]
                    if parent.kind == "map":
                        if parent.expecting_key:
                            child_path = (*parent.path, "__key__")
                        else:
                            key = parent.pending_key or ""
                            child_path = (*parent.path, key)
                            parent.expecting_key = True
                            parent.pending_key = None
                            if key == "<<":
                                merge_path = parent.path
                    else:
                        child_path = (*parent.path, parent.next_index)
                        parent.next_index += 1
                        merge_path = parent.merge_path
                is_merge_sequence = not is_mapping and merge_path is not None
                frames.append(
                    _AliasPathFrame(
                        kind="map" if is_mapping else "seq",
                        path=child_path,
                        merge_path=merge_path if is_merge_sequence else None,
                        is_merge_sequence=is_merge_sequence,
                    )
                )
            elif isinstance(event, MappingEndEvent | SequenceEndEvent):
                if frames:
                    frames.pop()
            elif isinstance(event, ScalarEvent):
                if not frames:
                    continue
                frame = frames[-1]
                if frame.kind == "map":
                    if frame.expecting_key:
                        frame.pending_key = str(event.value)
                        frame.expecting_key = False
                    else:
                        frame.expecting_key = True
                        frame.pending_key = None
                else:
                    frame.next_index += 1
            elif isinstance(event, AliasEvent):
                if not frames:
                    continue
                frame = frames[-1]
                anchor = str(event.anchor)
                if frame.kind == "map":
                    if frame.expecting_key:
                        frame.pending_key = f"*{anchor}"
                        frame.expecting_key = False
                        continue
                    key = frame.pending_key or ""
                    frame.expecting_key = True
                    frame.pending_key = None
                    if anchor in internal_anchors:
                        continue
                    if key == "<<":
                        path = _task_relative_path(frame.path)
                        merge_aliases.setdefault(path, []).append(anchor)
                    else:
                        value_aliases[_task_relative_path((*frame.path, key))] = anchor
                else:
                    index = frame.next_index
                    frame.next_index += 1
                    if anchor in internal_anchors:
                        continue
                    if frame.is_merge_sequence and frame.merge_path is not None:
                        path = _task_relative_path(frame.merge_path)
                        merge_aliases.setdefault(path, []).append(anchor)
                    else:
                        value_aliases[_task_relative_path((*frame.path, index))] = anchor
    except Exception:  # noqa: BLE001
        return {}, {}
    return value_aliases, {path: tuple(names) for path, names in merge_aliases.items()}


def _contains_external_alias_placeholder(value: object) -> bool:
    """Return True when a parsed YAML value embeds an external-alias placeholder.

    Args:
        value: Parsed YAML value to inspect.

    Returns:
        True when the value or any nested element is a sanitization
        placeholder for an alias defined outside the fragment.
    """
    if value == _EXTERNAL_ALIAS_PLACEHOLDER:
        return True
    if isinstance(value, dict):
        return any(
            _contains_external_alias_placeholder(key) or _contains_external_alias_placeholder(item)
            for key, item in value.items()
        )
    if isinstance(value, list | tuple):
        return any(_contains_external_alias_placeholder(item) for item in value)
    return False


def _external_merge_paths(sanitized_text: str) -> frozenset[tuple[str | int, ...]]:
    """Return mapping paths that retain an external merge placeholder.

    Args:
        sanitized_text: YAML text produced by replacing external merge
            aliases with empty mappings.

    Returns:
        Mapping paths containing a ``<<`` key whose value is an empty
        mapping placeholder.
    """
    import yaml  # noqa: PLC0415

    try:
        root = yaml.compose(sanitized_text, Loader=yaml.SafeLoader)
    except Exception:  # noqa: BLE001
        return frozenset()
    if root is None:
        return frozenset()
    if isinstance(root, yaml.SequenceNode) and len(root.value) == 1 and isinstance(root.value[0], yaml.MappingNode):
        root = root.value[0]

    paths: set[tuple[str | int, ...]] = set()

    def walk(node: object, path: tuple[str | int, ...]) -> None:
        if isinstance(node, yaml.MappingNode):
            for key_node, value_node in node.value:
                if (
                    isinstance(key_node, yaml.ScalarNode)
                    and key_node.value == "<<"
                    and isinstance(value_node, yaml.MappingNode)
                    and not value_node.value
                ):
                    paths.add(path)
                    continue
                if isinstance(key_node, yaml.ScalarNode):
                    walk(value_node, (*path, str(key_node.value)))
        elif isinstance(node, yaml.SequenceNode):
            for idx, item in enumerate(node.value):
                walk(item, (*path, idx))

    walk(root, ())
    return frozenset(paths)


def _sanitize_external_aliases(yaml_text: str) -> _SanitizedFragment | None:
    """Replace aliases whose anchors are outside this fragment.

    Task fragments extracted from a larger YAML document can reference
    anchors defined in the surrounding play or playbook.  Such fragments
    cannot be parsed standalone.  Replace undefined alias tokens with
    parseable placeholders so a transform can inspect the mapping; callers
    that need to write text back must preserve the original fragment.

    Args:
        yaml_text: Raw YAML fragment.

    Returns:
        Sanitized fragment and merge provenance, or ``None`` if there are
        no external aliases or the fragment cannot be scanned.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AliasToken,
        AnchorToken,
        FlowEntryToken,
        FlowMappingStartToken,
        FlowSequenceStartToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return None

    anchors = {token.value for token in tokens if isinstance(token, AnchorToken)}
    replacements: list[tuple[int, int, str]] = []
    for idx, token in enumerate(tokens):
        if not isinstance(token, AliasToken) or token.value in anchors:
            continue
        prev_idx = idx - 1
        while prev_idx >= 0 and isinstance(
            tokens[prev_idx],
            (AliasToken, FlowSequenceStartToken, FlowMappingStartToken, FlowEntryToken),
        ):
            prev_idx -= 1
        is_merge_value = (
            prev_idx >= 1
            and isinstance(tokens[prev_idx], ValueToken)
            and isinstance(tokens[prev_idx - 1], ScalarToken)
            and tokens[prev_idx - 1].value == "<<"
        )
        placeholder = "{}" if is_merge_value else _EXTERNAL_ALIAS_PLACEHOLDER
        start = token.start_mark.index
        end = token.end_mark.index
        if start is None or end is None:
            return None
        replacements.append((start, end, placeholder))

    if not replacements:
        return None
    sanitized = yaml_text
    for start, end, placeholder in sorted(replacements, reverse=True):
        sanitized = sanitized[:start] + placeholder + sanitized[end:]
    value_aliases, merge_aliases = _external_alias_sources(yaml_text, anchors)
    return _SanitizedFragment(
        text=sanitized,
        external_merge_paths=_external_merge_paths(sanitized),
        value_aliases=value_aliases,
        merge_aliases=merge_aliases,
    )


def _top_level_external_alias_names(yaml_text: str) -> dict[str, str]:
    """Return top-level mapping keys whose value is an external YAML alias.

    Args:
        yaml_text: Raw YAML fragment to inspect.

    Returns:
        Mapping of top-level key to authored alias name for aliases whose
        anchors are defined outside the fragment. Empty when scanning fails.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AliasToken,
        AnchorToken,
        BlockMappingStartToken,
        FlowMappingEndToken,
        FlowMappingStartToken,
        FlowSequenceEndToken,
        FlowSequenceStartToken,
        KeyToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return {}
    internal_anchors = {token.value for token in tokens if isinstance(token, AnchorToken)}
    mapping_start = next(
        (token for token in tokens if isinstance(token, BlockMappingStartToken)),
        None,
    )
    if mapping_start is None or mapping_start.start_mark.column is None:
        return {}
    mapping_indent = mapping_start.start_mark.column

    aliases: dict[str, str] = {}
    flow_depth = 0
    for idx, token in enumerate(tokens):
        if isinstance(token, (FlowMappingStartToken, FlowSequenceStartToken)):
            flow_depth += 1
        elif isinstance(token, (FlowMappingEndToken, FlowSequenceEndToken)):
            flow_depth = max(flow_depth - 1, 0)
        if not isinstance(token, KeyToken) or flow_depth or token.start_mark.column != mapping_indent:
            continue
        if idx + 3 >= len(tokens):
            continue
        key_token = tokens[idx + 1]
        sep_token = tokens[idx + 2]
        value_token = tokens[idx + 3]
        if not (
            isinstance(key_token, ScalarToken)
            and isinstance(sep_token, ValueToken)
            and isinstance(value_token, AliasToken)
        ):
            continue
        if value_token.value in internal_anchors:
            continue
        aliases[str(key_token.value)] = str(value_token.value)
    return aliases


def _top_level_scalar_changes(
    before: Mapping[str, object],
    after: Mapping[str, object],
) -> dict[str, object] | None:
    """Return added or updated top-level scalar keys.

    Only top-level scalar edits can be spliced into raw text without
    re-serializing the fragment and damaging anchors or merge keys.

    Args:
        before: Mapping snapshot before the transform.
        after: Mapping snapshot after the transform.

    Returns:
        Mapping of changed top-level scalar keys, or ``None`` when the
        transform made a change this fallback cannot represent safely.
    """
    if any(key not in after for key in before):
        return None
    changes: dict[str, object] = {}
    for key, new_value in after.items():
        if key in before and type(before[key]) is type(new_value) and before[key] == new_value:
            continue
        if not isinstance(key, str) or isinstance(new_value, dict | list):
            return None
        if key not in _SCALAR_CHANGE_KEYS:
            return None
        changes[key] = new_value
    return changes or None


def _anchored_top_level_keys(yaml_text: str) -> frozenset[str]:
    """Return top-level mapping keys whose values carry YAML anchors.

    Args:
        yaml_text: YAML fragment to inspect.

    Returns:
        Keys whose top-level values define an anchor, or an empty set when
        the fragment cannot be composed.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.nodes import MappingNode, ScalarNode, SequenceNode  # noqa: PLC0415

    try:
        root = YAML(typ="rt", pure=True).compose(yaml_text)
    except Exception:  # noqa: BLE001
        return frozenset()
    if root is None:
        return frozenset()
    if isinstance(root, SequenceNode):
        if len(root.value) != 1:
            return frozenset()
        root = root.value[0]
    if not isinstance(root, MappingNode):
        return frozenset()

    anchored: set[str] = set()
    for key_node, value_node in root.value:
        if isinstance(key_node, ScalarNode) and getattr(value_node, "anchor", None):
            anchored.add(str(key_node.value))
    return frozenset(anchored)


def _preserve_named_anchors(value: object) -> None:
    """Mark named anchors in a parsed YAML tree to survive serialization.

    The ruamel round-trip constructor does not set ``always_dump`` on named
    mapping and sequence anchors. Without it, dumping a task fragment can
    drop a nested anchor whose matching alias is referenced elsewhere in
    the playbook.

    Args:
        value: Parsed YAML value (mapping, sequence, or scalar) to walk.
    """
    if isinstance(value, dict):
        items = list(value.items())
        for key, item in items:
            _preserve_named_anchors(key)
            _preserve_named_anchors(item)
    elif isinstance(value, list):
        for item in value:
            _preserve_named_anchors(item)
    else:
        return

    anchor = getattr(value, "anchor", None)
    anchor_name = getattr(anchor, "value", None)
    if anchor_name is not None and hasattr(value, "yaml_set_anchor"):
        value.yaml_set_anchor(str(anchor_name), always_dump=True)


def _patch_top_level_scalars(yaml_text: str, changes: dict[str, object], yaml: _YamlDumper) -> str | None:
    """Splice top-level scalar key edits into raw YAML text.

    Uses the task mapping's token positions to derive its actual
    indentation. Flow-style task mappings and replacements of anchored or
    multiline values are refused because they cannot be spliced into raw
    text without changing YAML semantics.

    Args:
        yaml_text: Original raw fragment, preserving anchors and comments.
        changes: Top-level scalar changes to apply.
        yaml: Configured ``FormattedYAML`` serializer used to render values.

    Returns:
        Updated fragment, or ``None`` if any change cannot be represented.
    """
    from ruamel.yaml.main import YAML  # noqa: PLC0415
    from ruamel.yaml.tokens import (  # noqa: PLC0415
        AnchorToken,
        BlockMappingStartToken,
        FlowMappingEndToken,
        FlowMappingStartToken,
        FlowSequenceEndToken,
        FlowSequenceStartToken,
        KeyToken,
        ScalarToken,
        ValueToken,
    )

    try:
        tokens = list(YAML(typ="rt", pure=True).scan(yaml_text))
    except Exception:  # noqa: BLE001
        return None

    mapping_start = next(
        (token for token in tokens if isinstance(token, (BlockMappingStartToken, FlowMappingStartToken))),
        None,
    )
    if not isinstance(mapping_start, BlockMappingStartToken):
        return None
    mapping_indent = mapping_start.start_mark.column
    if mapping_indent is None:
        return None

    key_entries: dict[str, list[tuple[int, bool]]] = {}
    anchor_lines: set[int] = set()
    flow_depth = 0
    for idx, token in enumerate(tokens):
        if isinstance(token, (FlowMappingStartToken, FlowSequenceStartToken)):
            flow_depth += 1
        elif isinstance(token, (FlowMappingEndToken, FlowSequenceEndToken)):
            flow_depth = max(flow_depth - 1, 0)
        if isinstance(token, AnchorToken) and token.start_mark.line is not None:
            anchor_lines.add(token.start_mark.line)
        if not isinstance(token, KeyToken) or flow_depth or token.start_mark.column != mapping_indent:
            continue
        if idx + 1 >= len(tokens) or not isinstance(tokens[idx + 1], ScalarToken):
            continue
        key_line = token.start_mark.line
        if key_line is None:
            continue
        single_line = (
            idx + 3 < len(tokens)
            and isinstance(tokens[idx + 2], ValueToken)
            and isinstance(tokens[idx + 3], ScalarToken)
            and tokens[idx + 3].start_mark.line == key_line
            and tokens[idx + 3].end_mark.line == key_line
        )
        key_entries.setdefault(str(tokens[idx + 1].value), []).append((key_line, single_line))

    lines = yaml_text.splitlines(keepends=True)

    rendered: list[tuple[str, str]] = []
    for key, value in changes.items():
        dumped = yaml.dumps({key: cast(YAMLValue, value)})
        if not dumped.endswith("\n") or "\n" in dumped[:-1]:
            return None
        rendered.append((key, dumped[:-1]))

    for key, line_text in rendered:
        matches = key_entries.get(key, [])
        if len(matches) > 1 or any(line in anchor_lines or not single_line for line, single_line in matches):
            return None
        if matches:
            line_idx = matches[0][0]
            if line_idx < 0 or line_idx >= len(lines):
                return None
            original_line = lines[line_idx]
            if original_line.endswith("\r\n"):
                newline = "\r\n"
            elif original_line.endswith("\n"):
                newline = "\n"
            else:
                newline = ""
            lines[line_idx] = original_line[:mapping_indent] + line_text + newline
        else:
            if lines and not lines[-1].endswith(("\n", "\r")):
                lines[-1] += "\n"
            lines.append(" " * mapping_indent + line_text + "\n")

    new_text = "".join(lines)
    sanitized = _sanitize_external_aliases(new_text)
    parsed = _parse_yaml_for_update(new_text if sanitized is None else sanitized.text)
    if parsed is None:
        return None
    return new_text


def _apply_top_level_scalar_changes(node: ContentNode, changes: dict[str, object]) -> None:
    """Update ContentNode typed fields for patched top-level scalar keys.

    Args:
        node: Node whose fragment was edited.
        changes: Applied top-level scalar key changes.
    """
    options = dict(node.options)
    for key, value in changes.items():
        if key == "name":
            node.name = value if isinstance(value, str) else None
        elif key == "when":
            node.when_expr = value if isinstance(value, str) else None
        elif key in {"become", "become_user", "become_method", "become_flags"}:
            become = dict(node.become or {})
            if value is None:
                become.pop(key, None)
            else:
                become[key] = cast(YAMLValue, value)
            node.become = become if become else None
        elif key == "register":
            node.register = value if isinstance(value, str) else None
        elif key == "no_log":
            node.no_log = value if isinstance(value, bool) else None
        elif key == "ignore_errors":
            node.ignore_errors = value if isinstance(value, bool) else None
        elif key == "changed_when":
            node.changed_when = cast(YAMLValue, value)
        elif key == "failed_when":
            node.failed_when = cast(YAMLValue, value)
        elif key == "delegate_to":
            node.delegate_to = value if isinstance(value, str) else None
        if key != "name":
            options[key] = cast(YAMLValue, value)
    node.options = options


def _parse_yaml_for_update(yaml_text: str) -> dict[str, object] | None:
    """Parse a YAML text fragment into a plain dict for field extraction.

    Uses ``yaml.safe_load`` (not ruamel) since we only need values,
    not round-trip fidelity.  Returns ``None`` on parse failure.

    Args:
        yaml_text: Raw YAML string (typically a single task mapping).

    Returns:
        Parsed dict, or ``None`` if the text is unparseable.
    """
    import yaml  # noqa: PLC0415

    try:
        data = yaml.safe_load(yaml_text)
    except yaml.YAMLError:
        return None

    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        return cast(dict[str, object], data[0])
    if isinstance(data, dict):
        return cast(dict[str, object], data)
    return None


_MISSING_VALUE = object()
