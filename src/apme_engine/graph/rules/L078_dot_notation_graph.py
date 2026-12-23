"""GraphRule L078: detect dot notation for dict access in Jinja; prefer bracket notation.

Graph-aware port of ``L078_dot_notation.py``.

Dot access in Jinja is attribute-first and item-second: ``config.color`` reads
the ``color`` key when ``config`` is a dictionary, but the same syntax is also
how genuine object attributes and methods are reached.  The rule therefore
inspects the Jinja expressions in a task (``{{ ... }}`` / ``{% ... %}`` blocks
and implicit expressions such as ``when``, an ``assert`` module's ``that`` or a
``debug`` module's ``var``)
and reports dotted chains whose attributes are read as values.  Attribute
segments that are invoked as methods (``name.upper()``), Ansible's ``loop``
object, and the first attribute of Jinja ``namespace()`` objects are genuine
object attributes, not dictionary keys, and are exempt.
"""

import re
from dataclasses import dataclass

import yaml

from apme_engine.graph.content_graph import ContentGraph, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict, YAMLList

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

# Opening delimiters of ``{{ expression }}``, ``{% statement %}`` and
# ``{# comment #}`` blocks.
_JINJA_OPEN = re.compile(r"\{\{|\{%|\{#")
# ``raw`` blocks emit their content literally, so nothing inside is an expression.
_JINJA_RAW_OPEN = re.compile(r"\{%[-+]?\s*raw\s*[-+]?%\}")
_JINJA_RAW_CLOSE = re.compile(r"\{%[-+]?\s*endraw\s*[-+]?%\}")
_QUOTED_STRING = re.compile(r"""('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")""")
# Filter names follow ``|`` and may be FQCNs (``| ansible.builtin.bool``).
_FILTER_NAME = re.compile(r"\|\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")
# Test names follow ``is`` (optionally ``is not``) and may be FQCNs too.
_TEST_NAME = re.compile(r"\bis\s+(?:not\s+)?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)")
_SET_BINDING = re.compile(r"\bset\s+([A-Za-z_]\w*)\s*=")
_ROOT_NAME = re.compile(r"[A-Za-z_]\w*")
_SEGMENT_NAME = re.compile(r"\w+")
# A mapping key with its indentation, including an optional sequence marker.
_KEY_VALUE = re.compile(r"^(?P<prefix>[ \t]*(?:-[ \t]+)?)(?P<key>[A-Za-z_][\w.-]*)\s*:\s*(?P<value>.*)$")
# Task keywords whose values are implicit Jinja conditions (no ``{{ }}``).
_CONDITION_KEYS = frozenset({"when", "changed_when", "failed_when", "until"})
# Module names whose ``that`` argument is a list of implicit conditions.
_ASSERT_MODULES = frozenset({"assert", "ansible.builtin.assert", "ansible.legacy.assert"})
# Module names whose ``var`` argument is evaluated as an expression.
_DEBUG_MODULES = frozenset({"debug", "ansible.builtin.debug", "ansible.legacy.debug"})
# ``key=value`` argument in a short-form module call.
_INLINE_ARG = re.compile(r"(?:^|\s)(?P<key>[A-Za-z_]\w*)=(?P<value>.+?)(?=\s+[A-Za-z_]\w*=|$)")
# Block scalar indicators, with optional chomping and indentation modifiers.
_BLOCK_SCALAR = re.compile(r"^[|>](?:[+-]?[1-9]?|[1-9]?[+-]?)$")
_BLOCK_SCALAR_HEADER = re.compile(r"(?:^|:\s*|-[ \t]+)[|>](?:[+-]?[1-9]?|[1-9]?[+-]?)\s*$")

# Roots that are known non-mapping objects/scalars: dot access on them reaches
# a real attribute (or is an error), not a dictionary key.  ``loop`` is the
# Ansible LoopContext object, whose attributes (``index``, ``first`` ...) are
# only reachable with dot notation.
_NON_DICT_ROOTS = frozenset(
    {
        "loop",
        "omit",
        # scalar / list magic variables
        "inventory_hostname",
        "inventory_hostname_short",
        "inventory_dir",
        "inventory_file",
        "playbook_dir",
        "role_path",
        "ansible_play_hosts",
        "ansible_play_batch",
        "ansible_play_hosts_all",
        "ansible_run_tags",
        "ansible_skip_tags",
        "ansible_inventory_sources",
        "ansible_limit",
        "ansible_loop_var",
        "ansible_check_mode",
        "ansible_diff_mode",
        "ansible_forks",
        "ansible_verbosity",
        "ansible_config_file",
        "ansible_play_name",
        "ansible_play_role_names",
        "ansible_parent_role_names",
        "ansible_role_name",
        "ansible_collection_name",
        "ansible_dependent_role_names",
        "ansible_search_path",
        "ansible_playbook_python",
    }
)


class _AnsibleLoader(yaml.SafeLoader):
    """Safe YAML loader that tolerates Ansible-specific local tags."""


def _construct_ansible_tag(loader: yaml.Loader, tag_suffix: str, node: yaml.Node) -> object:
    """Construct a value for an Ansible-specific YAML tag.

    Args:
        loader: Loader constructing the document.
        tag_suffix: Tag text after the leading ``!``.
        node: Node carrying the tagged value.

    Returns:
        The node's constructed scalar, sequence or mapping value, or ``None``
        for ``!unsafe`` nodes (Ansible does not template their text).
    """
    if tag_suffix == "unsafe":
        # Ansible does not template !unsafe values, so their text is not scanned.
        return None
    if isinstance(node, yaml.ScalarNode):
        return loader.construct_scalar(node)
    if isinstance(node, yaml.SequenceNode):
        return loader.construct_sequence(node)
    if isinstance(node, yaml.MappingNode):
        return loader.construct_mapping(node)
    return None


_AnsibleLoader.add_multi_constructor("!", _construct_ansible_tag)


def _without_raw(text: str, *, in_expression: bool = False) -> str:
    """Remove Jinja ``raw`` blocks, whose content is emitted literally.

    ``raw`` markers are recognized only outside Jinja strings and comments, so
    a literal ``'{% raw %}'`` inside an expression does not hide what follows.
    Quote tracking applies only inside Jinja tags (or throughout an expression
    body passed with ``in_expression=True``), so shell quotes in plain task
    text do not hide a real ``raw`` block.  Each opener is paired with the next
    ``endraw`` marker and the search resumes after the matched block, so every
    character is visited a constant number of times.  Text after an opener
    without a matching end marker is literal and is dropped with it.

    Args:
        text: Jinja source text or an expression body.
        in_expression: Whether ``text`` is already the body of a Jinja block.

    Returns:
        Text with every ``raw`` block and its delimiters removed.
    """
    pieces: list[str] = []
    index = 0
    segment_start = 0
    quote = ""
    in_tag = in_expression
    closer = ""
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if in_tag and closer and text.startswith(closer, index):
            in_tag = False
            index += len(closer)
            continue
        if text.startswith("{#", index):
            closing_comment = text.find("#}", index + 2)
            if closing_comment == -1:
                break
            index = closing_comment + 2
            continue
        if char == "{":
            opening = _JINJA_RAW_OPEN.match(text, index)
            if opening is not None:
                pieces.append(text[segment_start:index])
                closing = _JINJA_RAW_CLOSE.search(text, opening.end())
                if closing is None:
                    # An unterminated ``raw`` block makes the rest of the text literal.
                    return "".join(pieces)
                index = closing.end()
                segment_start = index
                continue
            if not in_tag and text.startswith(("{{", "{%"), index):
                closer = "}}" if text[index + 1] == "{" else "%}"
                in_tag = True
                index += 2
                continue
        elif in_tag and char in "'\"" and _quote_starts_scalar(text, index):
            quote = char
        index += 1
    pieces.append(text[segment_start:])
    return "".join(pieces)


def _jinja_blocks(text: str) -> list[str]:
    """Return Jinja expression and statement bodies found in text.

    Jinja comments and ``raw`` blocks are skipped, and the closing delimiter is
    only honoured outside quoted strings, so a literal ``"}}"`` or a
    comment-shaped string such as ``'{#'`` inside an expression does not
    truncate it.

    Args:
        text: YAML source with YAML comments removed.

    Returns:
        Expression and statement bodies with the delimiters removed.
    """
    text = _without_raw(text)
    blocks: list[str] = []
    index = 0
    while True:
        opening = _JINJA_OPEN.search(text, index)
        if opening is None:
            break
        if opening.group(0) == "{#":
            closing_comment = text.find("#}", opening.end())
            if closing_comment == -1:
                break
            index = closing_comment + 2
            continue
        closer = "}}" if opening.group(0) == "{{" else "%}"
        position = opening.end()
        quote = ""
        depth = 0
        while position < len(text):
            char = text[position]
            if quote:
                if char == "\\":
                    position += 2
                    continue
                if char == quote:
                    quote = ""
            elif char in "'\"":
                quote = char
            elif closer == "}}" and char == "{":
                depth += 1
            elif closer == "}}" and char == "}" and depth > 0:
                depth -= 1
            elif text.startswith(closer, position):
                break
            position += 1
        if position >= len(text):
            break
        blocks.append(text[opening.end() : position])
        index = position + len(closer)
    return blocks


def _quote_starts_scalar(text: str, index: int) -> bool:
    """Return whether a quote at ``index`` can open a YAML quoted scalar.

    A quote directly after a word character is an apostrophe inside a plain
    scalar (``Don't``), not the start of a quoted scalar.

    Args:
        text: Line or scalar text containing the quote.
        index: Index of the quote character.

    Returns:
        True when the quote should open a quoted scalar.
    """
    if index == 0:
        return True
    previous = text[index - 1]
    return not (previous.isalnum() or previous == "_")


def _strip_comment_stateful(value: str, quote: str = "", escaped: bool = False) -> tuple[str, str, bool]:
    """Remove a YAML comment, carrying quote state across lines.

    Args:
        value: YAML scalar or line text.
        quote: Quote character still open from previous lines, if any.
        escaped: Whether the previous character was an escape in a double quote.

    Returns:
        Tuple of the remaining text, the open quote character, and escape state.
    """
    for index, char in enumerate(value):
        if escaped:
            escaped = False
        elif char == "\\" and quote == '"':
            escaped = True
        elif quote:
            if char == quote:
                if quote == "'" and index + 1 < len(value) and value[index + 1] == "'":
                    # A doubled single quote escapes one quote inside the scalar.
                    escaped = True
                else:
                    quote = ""
        elif char in ("'", '"') and _quote_starts_scalar(value, index):
            quote = char
        elif char == "#" and (index == 0 or value[index - 1].isspace()):
            return value[:index].strip(), quote, escaped
    return (value if quote else value.strip()), quote, escaped


def _strip_yaml_comments(yaml_lines: str) -> str:
    """Remove YAML comments while preserving quoted and block-scalar content.

    Args:
        yaml_lines: Raw YAML source fragment.

    Returns:
        The fragment with comment text removed.
    """
    lines: list[str] = []
    block_indent: int | None = None
    quote = ""
    escaped = False
    for line in yaml_lines.splitlines():
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                lines.append(line)
                continue
            block_indent = None
        content, quote, escaped = _strip_comment_stateful(line, quote, escaped)
        lines.append(content)
        if not quote and _BLOCK_SCALAR_HEADER.search(content):
            block_indent = indent
    return "\n".join(lines)


def _decoded_strings(yaml_lines: str) -> list[str] | None:
    """Return every string in a parsed YAML fragment.

    Parsing first decodes YAML quoting and escapes, so Jinja delimiters and
    quotes inside a scalar are seen exactly as Ansible sees them.

    Args:
        yaml_lines: Raw YAML source fragment.

    Returns:
        Decoded string keys and values, or ``None`` when the fragment cannot be parsed.
    """
    try:
        loaded: object = yaml.load(yaml_lines, Loader=_AnsibleLoader)
    except yaml.YAMLError:
        return None
    strings: list[str] = []
    pending: list[object] = [loaded]
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            strings.append(value)
        elif isinstance(value, (dict, list, tuple)):
            # YAML aliases can make a container reference itself or be shared;
            # expand each container once so cyclic input terminates.
            if id(value) in visited:
                continue
            visited.add(id(value))
            if isinstance(value, dict):
                pending.extend(value.keys())
                pending.extend(value.values())
            else:
                pending.extend(value)
    return strings


def _jinja_expressions(yaml_lines: str) -> list[str]:
    """Return Jinja expression bodies found in a task's YAML source.

    The fragment is parsed as YAML when possible so quoted scalars are scanned
    after decoding; unparsable fragments fall back to scanning the source with
    YAML comments removed.

    Args:
        yaml_lines: Raw YAML source fragment for the node.

    Returns:
        Expression and statement bodies with the delimiters removed.
    """
    decoded = _decoded_strings(yaml_lines)
    if decoded is None:
        return _jinja_blocks(_strip_yaml_comments(yaml_lines))
    return [block for value in decoded for block in _jinja_blocks(value)]


def _strip_comment(value: str) -> str:
    """Remove a trailing YAML comment while preserving quoted ``#`` characters.

    Args:
        value: YAML scalar text, possibly with a trailing comment.

    Returns:
        Text before the comment marker, stripped.
    """
    text, _, _ = _strip_comment_stateful(value)
    return text.strip()


def _unquote_scalar(value: str) -> str:
    """Decode a fully quoted YAML scalar, leaving anything else unchanged.

    Args:
        value: YAML scalar text, possibly wrapped in quotes.

    Returns:
        The scalar's string value.
    """
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        try:
            loaded = yaml.safe_load(value)
        except yaml.YAMLError:
            return value
        if isinstance(loaded, str):
            return loaded
    return value


def _condition_items(value: str) -> list[str]:
    """Split a condition value into individual condition strings.

    A scalar is decoded from YAML quoting; a single-line flow sequence
    (``["a.b", "c.d"]``) is parsed into its string items so quoted items are
    still scanned.

    Args:
        value: Condition value text.

    Returns:
        Condition strings.
    """
    if value.startswith("[") and value.endswith("]"):
        try:
            loaded = yaml.safe_load(value)
        except yaml.YAMLError:
            return [_unquote_scalar(value)]
        if isinstance(loaded, list):
            return [item for item in loaded if isinstance(item, str)]
    return [_unquote_scalar(value)]


def _condition_strings(value: object) -> list[str]:
    """Return condition strings from a decoded module option value.

    Args:
        value: Decoded scalar or sequence of condition strings.

    Returns:
        Condition strings.
    """
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def _flow_depth(text: str) -> int:
    """Return the net flow-collection nesting depth of text.

    Args:
        text: Flow-style YAML or Jinja fragment.

    Returns:
        Open brace/bracket depth after scanning, ignoring quoted text.
    """
    depth = 0
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth = max(depth - 1, 0)
        index += 1
    return depth


def _inline_module_expressions(
    lines: list[str],
    index: int,
    value: str,
    option: str,
) -> tuple[list[str], int]:
    """Return implicit expressions from an inline module option.

    Supports flow-style mappings (``{that: ...}``, optionally spanning several
    lines) and ``key=value`` shorthand (``that="..."``).

    Args:
        lines: Lines of the task's YAML source fragment.
        index: Index of the first line after the module key.
        value: Inline module value text with any trailing comment removed.
        option: Module option name to extract (``that`` or ``var``).

    Returns:
        Tuple of expressions and the index of the first unconsumed line.
    """
    if not value:
        return [], index
    if value.startswith("{"):
        text = value
        depth = _flow_depth(text)
        while depth > 0 and index < len(lines):
            line = lines[index]
            index += 1
            stripped = _strip_comment(line)
            if not stripped:
                continue
            text += " " + stripped
            depth = _flow_depth(text)
        try:
            loaded = yaml.load(text, Loader=_AnsibleLoader)
        except yaml.YAMLError:
            loaded = None
        if isinstance(loaded, dict):
            return _condition_strings(loaded.get(option)), index
        return [], index
    for argument in _INLINE_ARG.finditer(value):
        if argument.group("key") != option:
            continue
        raw = _unquote_scalar(argument.group("value").strip())
        return _condition_items(raw), index
    return [], index


def _task_key_column(lines: list[str]) -> int:
    """Return the indentation column of a task's top-level keys.

    Task-level keys are the least indented mapping keys in the fragment;
    nested module arguments and data are indented further.

    Args:
        lines: Lines of the task's YAML source fragment.

    Returns:
        Column of the first top-level key, or ``0`` when none is found.
    """
    columns = [len(match.group("prefix")) for line in lines if (match := _KEY_VALUE.match(line)) is not None]
    return min(columns) if columns else 0


def _condition_expressions(lines: list[str], index: int, key_column: int, value: str) -> tuple[list[str], int]:
    """Collect expressions from one condition value and its continuation lines.

    Inline scalars are joined across continuation lines, block scalars keep
    their lines, and block sequences may place items at the key's own column.

    Args:
        lines: Lines of the task's YAML source fragment.
        index: Index of the first line after the condition key.
        key_column: Indentation column of the condition key.
        value: Text after the key's colon with any trailing comment removed.

    Returns:
        Tuple of expressions and the index of the first unconsumed line.
    """
    block = bool(value) and _BLOCK_SCALAR.match(value) is not None
    expressions: list[str] = []
    if block:
        block_lines: list[str] = []
        while index < len(lines):
            line = lines[index]
            stripped = _strip_comment(line)
            if not stripped:
                index += 1
                continue
            if len(line) - len(line.lstrip()) <= key_column:
                break
            index += 1
            block_lines.append(stripped)
        # A block scalar is one condition; keep its lines together so an
        # access split across a line boundary is still seen as one chain.
        return (["\n".join(block_lines)] if block_lines else []), index
    if value:
        parts = [value]
        while index < len(lines):
            line = lines[index]
            stripped = _strip_comment(line)
            if not stripped:
                index += 1
                continue
            if len(line) - len(line.lstrip()) <= key_column:
                break
            index += 1
            parts.append(stripped)
        return _condition_items(" ".join(parts)), index
    while index < len(lines):
        line = lines[index]
        stripped = _strip_comment(line)
        if not stripped:
            index += 1
            continue
        indent = len(line) - len(line.lstrip())
        is_item = stripped.startswith("- ")
        if indent < key_column or (indent == key_column and not is_item):
            break
        index += 1
        expressions.extend(_condition_items(stripped[2:].strip() if is_item else stripped))
    return expressions, index


def _implicit_expressions(yaml_lines: str) -> list[str]:
    """Return implicit-Jinja condition expressions from YAML source.

    Only condition keys at the task's top level are considered, so nested
    module data that happens to use a condition-like key is ignored.  The
    ``that`` argument of an ``assert`` module and the ``var`` argument of a
    ``debug`` module are also scanned, in block, inline-mapping and ``k=v``
    forms, including options nested under a task-level ``args`` mapping.
    Handles scalar, quoted, list and block-scalar forms.

    Args:
        yaml_lines: Raw YAML source fragment for the node.

    Returns:
        Expression strings without YAML list markers or wrapping quotes.
    """
    expressions: list[str] = []
    lines = yaml_lines.splitlines()
    key_column = _task_key_column(lines)
    assert_indent: int | None = None
    debug_indent: int | None = None
    block_indent: int | None = None
    index = 0
    while index < len(lines):
        line = lines[index]
        indent = len(line) - len(line.lstrip())
        if block_indent is not None:
            if not line.strip() or indent > block_indent:
                index += 1
                continue
            block_indent = None
        match = _KEY_VALUE.match(line)
        index += 1
        if match is None:
            continue
        key_indent = len(match.group("prefix"))
        key = match.group("key")
        value = _strip_comment(match.group("value"))
        if (
            assert_indent is not None
            and key_indent <= assert_indent
            and not (key == "args" and key_indent == assert_indent)
        ):
            assert_indent = None
        if (
            debug_indent is not None
            and key_indent <= debug_indent
            and not (key == "args" and key_indent == debug_indent)
        ):
            debug_indent = None
        if key in _ASSERT_MODULES and key_indent == key_column:
            if not value:
                assert_indent = key_indent
                continue
            found, index = _inline_module_expressions(lines, index, value, "that")
            expressions.extend(found)
            continue
        if key == "args" and assert_indent is not None and key_indent >= assert_indent:
            if value:
                found, index = _inline_module_expressions(lines, index, value, "that")
                expressions.extend(found)
            continue
        if key == "that" and assert_indent is not None and key_indent > assert_indent:
            found, index = _condition_expressions(lines, index, key_indent, value)
            expressions.extend(found)
            continue
        if key in _DEBUG_MODULES and key_indent == key_column:
            if not value:
                debug_indent = key_indent
                continue
            found, index = _inline_module_expressions(lines, index, value, "var")
            expressions.extend(found)
            continue
        if key == "args" and debug_indent is not None and key_indent >= debug_indent:
            if value:
                found, index = _inline_module_expressions(lines, index, value, "var")
                expressions.extend(found)
            continue
        if key == "var" and debug_indent is not None and key_indent > debug_indent:
            found, index = _condition_expressions(lines, index, key_indent, value)
            expressions.extend(found)
            continue
        if key in _CONDITION_KEYS and key_indent == key_column:
            found, index = _condition_expressions(lines, index, key_indent, value)
            expressions.extend(found)
            continue
        if _BLOCK_SCALAR_HEADER.search(_strip_comment(line)):
            block_indent = indent
    return expressions


def _namespace_roots(expressions: list[str]) -> frozenset[str]:
    """Return roots whose every ``set`` binding is a Jinja ``namespace()``.

    A name reassigned to a non-namespace value is not exempt, so a mapping
    stored in a former namespace is still checked for dictionary access.

    Args:
        expressions: Jinja expression and statement bodies in the task.

    Returns:
        Names bound only to ``namespace()`` objects.
    """
    bindings: dict[str, bool] = {}
    for expression in expressions:
        for binding in _SET_BINDING.finditer(expression):
            name = binding.group(1)
            is_namespace = expression[binding.end() :].lstrip().startswith("namespace(")
            bindings[name] = bindings.get(name, True) and is_namespace
    return frozenset(name for name, only_namespace in bindings.items() if only_namespace)


def _matching_bracket(text: str, open_index: int) -> int | None:
    """Return the index of the ``]`` matching the ``[`` at ``open_index``.

    Args:
        text: Source text containing the bracket.
        open_index: Index of the opening ``[``.

    Returns:
        Index of the matching ``]``, or ``None`` when it is unbalanced.
    """
    depth = 0
    quote = ""
    index = open_index
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
        elif char in "'\"":
            quote = char
        elif char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _skip_whitespace(text: str, index: int) -> int:
    """Return the index of the first non-whitespace character at or after ``index``.

    Args:
        text: Source text to inspect.
        index: Position to start from.

    Returns:
        Position of the next non-whitespace character, or ``len(text)``.
    """
    while index < len(text) and text[index].isspace():
        index += 1
    return index


def _chain_segments(expression: str, start: int) -> list[tuple[str, str, int]]:
    """Return the attribute and subscript segments of a chain.

    Jinja permits whitespace around the ``.`` and ``[`` access tokens, so it is
    skipped while walking the chain but is not part of any segment.

    Args:
        expression: Source text containing the chain.
        start: Index just after the chain's root name.

    Returns:
        Segments as ``(kind, value, end)`` tuples, where kind is
        ``"attribute"`` or ``"subscript"`` and end is the segment's end index.
    """
    segments: list[tuple[str, str, int]] = []
    position = start
    while position < len(expression):
        position = _skip_whitespace(expression, position)
        if position >= len(expression):
            break
        if expression[position] == ".":
            attribute = _SEGMENT_NAME.match(expression, _skip_whitespace(expression, position + 1))
            if attribute is None:
                break
            segments.append(("attribute", attribute.group(0), attribute.end()))
            position = attribute.end()
        elif expression[position] == "[":
            close = _matching_bracket(expression, position)
            if close is None:
                break
            segments.append(("subscript", expression[position + 1 : close], close + 1))
            position = close + 1
        else:
            break
    return segments


def _dict_access_chains(expression: str, namespaces: frozenset[str] = frozenset()) -> list[str]:
    """Return dotted chains that read dictionary keys in one Jinja expression.

    Quoted literals, filter names and test names are ignored before matching.
    A chain is truncated at its first invoked method so
    ``result.stdout.split(',')`` still reports ``result.stdout`` while
    ``name.upper()`` reports nothing.  Subscripts are matched with balanced
    brackets, kept in the reported chain, and their bodies are scanned too, so
    ``users[item.name]`` reports ``item.name``.  The first attribute of a
    namespace is exempt, but deeper attributes are checked as dictionary keys.

    Args:
        expression: Jinja expression or statement body.
        namespaces: Roots bound to Jinja ``namespace()`` objects in this task.

    Returns:
        Dotted chains with at least one non-invoked attribute segment.
    """
    expression = _without_raw(expression, in_expression=True)
    masked_spans = [match.span() for match in _QUOTED_STRING.finditer(expression)]
    masked_spans.extend(match.span(1) for match in _FILTER_NAME.finditer(expression))
    masked_spans.extend(match.span(1) for match in _TEST_NAME.finditer(expression))

    def masked(position: int) -> bool:
        return any(start <= position < end for start, end in masked_spans)

    chains: list[str] = []
    position = 0
    while True:
        root = _ROOT_NAME.search(expression, position)
        if root is None:
            break
        if masked(root.start()):
            position = root.end()
            continue
        segments = _chain_segments(expression, root.end())
        if not segments:
            position = root.end()
            continue
        for kind, value, _ in segments:
            if kind == "subscript":
                chains.extend(_dict_access_chains(value, namespaces))
        position = segments[-1][2]
        root_name = root.group(0)
        if root_name in _NON_DICT_ROOTS:
            continue
        namespace = root_name in namespaces
        parts = [root_name]
        last_dotted = ""
        for kind, value, end in segments:
            if kind == "subscript":
                parts.append("[" + value + "]")
                continue
            after = _skip_whitespace(expression, end)
            if after < len(expression) and expression[after] == "(":
                # Method invocation: a genuine object attribute.
                break
            parts.append("." + value)
            if namespace:
                # Only the namespace object's own attribute is exempt.
                namespace = False
            else:
                last_dotted = "".join(parts)
        if last_dotted:
            chains.append(last_dotted)
    return chains


@dataclass
class DotNotationGraphRule(GraphRule):
    """Rule for detecting dot notation in Jinja dict access.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
    """

    rule_id: str = "L078"
    description: str = "Use bracket notation for dict key access in Jinja"
    enabled: bool = True
    name: str = "DotNotation"
    version: str = "v0.0.2"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.CODING,)

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match task or handler nodes.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True when the node is a task or handler.
        """
        node = graph.get_node(node_id)
        if node is None:
            return False
        return node.node_type in _TASK_TYPES

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Check for dot notation dict access in Jinja and return result.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult with ``found_patterns`` / ``message`` when violated, else pass.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None
        yaml_lines = getattr(node, "yaml_lines", "") or ""
        expressions = _jinja_expressions(yaml_lines) + _implicit_expressions(yaml_lines)
        frozen_namespaces = _namespace_roots(expressions)
        found = sorted(
            {chain for expression in expressions for chain in _dict_access_chains(expression, frozen_namespaces)}
        )
        verdict = len(found) > 0
        detail: YAMLDict | None = None
        if found:
            patterns: YAMLList = []
            patterns.extend(found)
            detail = {
                "found_patterns": patterns,
                "message": "use bracket notation (e.g. item['key']) instead of dot notation",
            }
        return GraphRuleResult(
            verdict=verdict,
            detail=detail,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
