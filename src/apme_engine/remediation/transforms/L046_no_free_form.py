"""L046: Convert free-form module args to dict form.

Handles two cases:
- Command-family modules (command/shell/raw/script): ``cmd: <value>``.
  Raw modules with an ``executable=<value>`` token emit the remaining
  command under ``cmd`` and the executable under ``args``.
- Other modules with key=value strings: parsed into a YAML mapping
"""

from __future__ import annotations

import re

from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from apme_engine.engine.models import ViolationDict
from apme_engine.remediation.transforms._helpers import get_module_key

_YAML_UNSAFE_RE_CHARS = frozenset(":{}[]|>&*!%#`@,")

_COMMAND_MODULES = frozenset(
    {
        "ansible.builtin.command",
        "ansible.builtin.shell",
        "ansible.builtin.raw",
        "ansible.builtin.script",
        "ansible.legacy.command",
        "ansible.legacy.shell",
        "ansible.legacy.raw",
        "command",
        "shell",
        "raw",
        "script",
    }
)

_RAW_MODULES = frozenset(
    {
        "ansible.builtin.raw",
        "ansible.legacy.raw",
        "raw",
    }
)

_KV_RE = re.compile(r"(\w+)=")


def _find_closing_quote(s: str, quote_char: str) -> int:
    """Return index of the unescaped closing quote in *s*, or -1.

    Args:
        s: String that includes the opening quote character as the first character.
        quote_char: The quote character to match.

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
    """Parse ``key=value key2=value2`` into a CommentedMap.

    Args:
        value: String containing key=value pairs.

    Returns:
        CommentedMap with parsed pairs, or None if not parseable.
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

        if remaining.startswith(('"', "'")):
            quote_char = remaining[0]
            end = _find_closing_quote(remaining, quote_char)
            if end == -1:
                return None
            val = remaining[1:end]
            remaining = remaining[end + 1 :].lstrip()
        else:
            parts = remaining.split(None, 1)
            val = parts[0]
            remaining = parts[1] if len(parts) > 1 else ""

        result[key] = val

    return result if len(result) > 0 else None


_JINJA_DELIMITERS = {"{%": "%}", "{{": "}}", "{#": "#}"}
_SHELL_OPERATOR_CHARS = frozenset(";|&<>()")
_DOUBLE_QUOTE_ESCAPES = frozenset('"\\')
_UNQUOTED_ESCAPES = frozenset(" \t'\"\\;|&<>()")
_RAW_EXECUTABLE_KEY = "executable"
_TRAILING_CONTINUATION_RE = re.compile(r"(?<!\\)((?:\\\\)*)\\\r?\n[ \t]*$")


def _line_continuation_len(value: str, index: int) -> int:
    """Return the length of a line continuation at *index*, or zero.

    Args:
        value: String being scanned.
        index: Current character index.

    Returns:
        Number of characters to skip for a line continuation, or zero when
        no continuation starts at the index.
    """
    if value.startswith("\\\r\n", index):
        return 3
    if value.startswith("\\\n", index):
        return 2
    return 0


def _match_jinja_opener(value: str, index: int) -> tuple[str, str] | None:
    """Return the matching Jinja opener/closer pair starting at *index*.

    Args:
        value: String being scanned.
        index: Current character index.

    Returns:
        ``(opener, closer)`` tuple when a Jinja delimiter starts at *index*,
        otherwise None.
    """
    for opener, closer in _JINJA_DELIMITERS.items():
        if value.startswith(opener, index):
            return opener, closer
    return None


def _find_jinja_end(value: str, start: int, closer: str) -> int | None:
    """Return the index just past a Jinja closer, or None.

    Quotes inside the Jinja expression are skipped so a closing delimiter
    inside a quoted string does not terminate the expression early.

    Args:
        value: String being scanned.
        start: Index immediately after the Jinja opener.
        closer: Closing delimiter to locate.

    Returns:
        Index just past the closing delimiter, or None when unterminated.
    """
    quote: str | None = None
    brace_depth = 0
    i = start
    length = len(value)
    while i < length:
        ch = value[i]
        if quote is not None:
            if ch == "\\" and i + 1 < length:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        if value.startswith(closer, i) and brace_depth == 0:
            return i + len(closer)
        if closer == "}}":
            if ch == "{":
                brace_depth += 1
            elif ch == "}" and brace_depth > 0:
                brace_depth -= 1
        i += 1
    return None


def _tokenize_command(value: str) -> list[tuple[int, int, str]]:
    """Split a command string into whitespace-delimited tokens with positions.

    Whitespace inside quotes or Jinja expressions does not split a token.
    Backslash escapes the next character outside single quotes.

    Args:
        value: Command string to tokenize.

    Returns:
        List of ``(start, end, token_text)`` tuples.
    """
    tokens: list[tuple[int, int, str]] = []
    i = 0
    length = len(value)
    while i < length:
        while i < length:
            if value[i].isspace():
                i += 1
                continue
            continuation = _line_continuation_len(value, i)
            if continuation:
                i += continuation
                continue
            break
        if i >= length:
            break

        start = i
        quote: str | None = None
        while i < length:
            ch = value[i]
            jinja = _match_jinja_opener(value, i)
            if jinja is not None:
                opener, closer = jinja
                jinja_end = _find_jinja_end(value, i + len(opener), closer)
                i = jinja_end if jinja_end is not None else length
                continue
            if quote is not None:
                if quote == '"' and ch == "\\" and i + 1 < length:
                    i += 2
                    continue
                if ch == quote:
                    quote = None
                i += 1
                continue
            if ch in ('"', "'"):
                quote = ch
                i += 1
                continue
            if ch == "\\" and i + 1 < length:
                continuation = _line_continuation_len(value, i)
                if continuation:
                    i += continuation
                    continue
                i += 2
                continue
            if ch.isspace():
                break
            i += 1

        tokens.append((start, i, value[start:i]))
    return tokens


def _has_unquoted_shell_operator(value: str) -> bool:
    """Return whether *value* contains an unquoted shell operator character.

    Shell operators embedded in an ``executable=`` token indicate malformed
    or ambiguous free-form input that must not be split into an executable
    path. Operators inside quotes or Jinja expressions are ignored.

    Args:
        value: Token value to inspect (text after ``executable=``).

    Returns:
        True when an unquoted shell operator character is present.
    """
    quote: str | None = None
    i = 0
    length = len(value)
    while i < length:
        ch = value[i]
        jinja = _match_jinja_opener(value, i)
        if jinja is not None:
            opener, closer = jinja
            jinja_end = _find_jinja_end(value, i + len(opener), closer)
            i = jinja_end if jinja_end is not None else length
            continue
        if quote is not None:
            if quote == '"' and ch == "\\" and i + 1 < length:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < length:
            i += 2
            continue
        if ch in _SHELL_OPERATOR_CHARS:
            return True
        i += 1
    return False


def _decode_command_value(raw: str) -> str | None:
    """Decode a shell-style command-token value while preserving content.

    Matching surrounding quotes are removed. Backslashes inside single quotes
    are preserved literally; double quotes decode quote, backslash, and
    line-continuation escapes. Jinja expressions are kept verbatim.
    Unrecognized backslash sequences are preserved so paths are not corrupted.

    Args:
        raw: Raw token value after the ``executable=`` prefix.

    Returns:
        Decoded executable value, or None when quotes or Jinja are unbalanced.
    """
    result: list[str] = []
    quote: str | None = None
    i = 0
    length = len(raw)
    while i < length:
        ch = raw[i]
        jinja = _match_jinja_opener(raw, i)
        if jinja is not None:
            opener, closer = jinja
            end = _find_jinja_end(raw, i + len(opener), closer)
            if end is None:
                return None
            result.append(raw[i:end])
            i = end
            continue
        if quote == "'":
            if ch == "'":
                quote = None
            else:
                result.append(ch)
            i += 1
            continue
        if quote == '"':
            if ch == "\\" and i + 1 < length:
                next_ch = raw[i + 1]
                if next_ch == "\n":
                    i += 2
                    continue
                if next_ch in _DOUBLE_QUOTE_ESCAPES:
                    result.append(next_ch)
                    i += 2
                    continue
                result.append(ch)
                i += 1
                continue
            if ch == '"':
                quote = None
            else:
                result.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < length:
            continuation = _line_continuation_len(raw, i)
            if continuation:
                i += continuation
                continue
            next_ch = raw[i + 1]
            if next_ch in _UNQUOTED_ESCAPES:
                result.append(next_ch)
                i += 2
                continue
            result.append(ch)
            i += 1
            continue
        if ch in ('"', "'"):
            quote = ch
            i += 1
            continue
        result.append(ch)
        i += 1
    if quote is not None:
        return None
    return "".join(result)


def _rstrip_separator_whitespace(value: str) -> str:
    """Strip trailing separator whitespace while keeping escaped spaces.

    A space or tab escaped by an odd number of backslashes is part of the
    preceding shell token rather than a separator, so it must be preserved.

    Args:
        value: String whose trailing separator whitespace should be removed.

    Returns:
        String with trailing unescaped separator whitespace removed.
    """
    end = len(value)
    while end > 0:
        ch = value[end - 1]
        if not ch.isspace():
            break
        if ch in " \t":
            backslashes = 0
            index = end - 2
            while index >= 0 and value[index] == "\\":
                backslashes += 1
                index -= 1
            if backslashes % 2 == 1:
                break
        end -= 1
    return value[:end]


def _remove_command_token(value: str, start: int, end: int) -> str:
    """Remove a token span while preserving multiline command structure.

    Args:
        value: Command string containing the token.
        start: Start index of the token.
        end: End index of the token.

    Returns:
        Command string with the token removed and surrounding separators
        normalized to a single separator, preserving trailing line breaks
        when present.
    """
    prefix = value[:start]
    suffix = value[end:]
    if not prefix.strip():
        return suffix.lstrip()
    prefix_clean = prefix
    while True:
        without_continuation = _TRAILING_CONTINUATION_RE.sub(r"\1", prefix_clean)
        if without_continuation == prefix_clean:
            break
        prefix_clean = without_continuation
    prefix_trimmed = _rstrip_separator_whitespace(prefix_clean)
    if not suffix.strip():
        trailing = suffix.lstrip(" \t")
        return prefix_trimmed + trailing

    before_ws = prefix_clean[len(prefix_trimmed) :]
    after_ws = suffix[: len(suffix) - len(suffix.lstrip())]
    if "\n" in after_ws:
        separator = after_ws.lstrip(" \t")
    elif "\n" in before_ws:
        separator = before_ws.lstrip(" \t")
    else:
        separator = " "
    return f"{prefix_trimmed}{separator}{suffix.lstrip()}"


def _split_raw_executable(value: str) -> tuple[str, str | None] | None:
    """Split an inline ``executable=`` token out of a raw command string.

    Ansible parses ``executable=`` as a raw module argument rather than
    command text. When the token repeats, the last value wins and all valid
    tokens are removed from the command. Tokens whose value contains an
    unquoted shell operator are left untouched as command text.

    Args:
        value: Free-form raw module argument string.

    Returns:
        Tuple of the remaining command string and the extracted executable
        value (or None when no ``executable=`` token is present). Returns None
        when an executable value has unbalanced quotes or Jinja delimiters,
        leaving the malformed task unchanged.
    """
    executable: str | None = None
    for _, _, token in _tokenize_command(value):
        key, separator, raw_value = token.partition("=")
        if not separator or key != _RAW_EXECUTABLE_KEY:
            continue
        if _has_unquoted_shell_operator(raw_value):
            continue
        decoded = _decode_command_value(raw_value)
        if decoded is None:
            return None
        executable = decoded
    if executable is None:
        return value, None

    while True:
        span: tuple[int, int] | None = None
        for start, end, token in _tokenize_command(value):
            key, separator, raw_value = token.partition("=")
            if not separator or key != _RAW_EXECUTABLE_KEY:
                continue
            if _has_unquoted_shell_operator(raw_value):
                continue
            span = (start, end)
        if span is None:
            break
        value = _remove_command_token(value, span[0], span[1])
    return value, executable


def _quote_if_unsafe(value: str) -> str | DoubleQuotedScalarString:
    """Double-quote a scalar when it contains YAML-unsafe characters.

    Args:
        value: Scalar string to emit.

    Returns:
        Original string, or a DoubleQuotedScalarString when quoting is needed.
    """
    if any(c in value for c in _YAML_UNSAFE_RE_CHARS):
        return DoubleQuotedScalarString(value)
    return value


def fix_free_form(task: CommentedMap, violation: ViolationDict) -> bool:
    """Convert free-form module args to dict form.

    For command-family modules: ``command: echo hi`` -> ``command: {cmd: echo hi}``
    For raw modules with ``executable=``: ``raw: /script.sh executable=/bin/bash``
    -> ``raw: {cmd: /script.sh, args: {executable: /bin/bash}}``
    For other modules: ``stat: path=/tmp`` -> ``stat: {path: /tmp}``

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.

    Returns:
        True if a change was applied.
    """
    module_key = get_module_key(task)
    if module_key is None:
        return False

    module_args = task.get(module_key)
    if not isinstance(module_args, str):
        return False

    if module_key in _COMMAND_MODULES:
        if module_key in _RAW_MODULES:
            split = _split_raw_executable(module_args)
            if split is None:
                return False
            command, executable = split
            if executable is not None:
                raw_args = CommentedMap()
                raw_args["executable"] = _quote_if_unsafe(executable)
                new_args = CommentedMap()
                new_args["cmd"] = _quote_if_unsafe(command)
                new_args["args"] = raw_args
                task[module_key] = new_args
                return True
        task[module_key] = CommentedMap({"cmd": _quote_if_unsafe(module_args)})
        return True

    parsed = _parse_kv_string(module_args)
    if parsed is not None and len(parsed) > 0:
        task[module_key] = parsed
        return True

    return False
