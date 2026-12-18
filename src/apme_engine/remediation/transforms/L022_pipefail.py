"""L022: Prepend 'set -o pipefail &&' to compatible shell commands with pipes."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.models import ViolationDict
from apme_engine.remediation.transforms._helpers import get_module_key

_SHELL_MODULES = frozenset(
    {
        "ansible.builtin.shell",
        "ansible.legacy.shell",
        "shell",
    }
)

_PIPEFAIL_SHELLS = frozenset({"bash", "zsh", "ksh", "ksh93", "mksh"})

_JINJA_RE = re.compile(r"\{\{.*?\}\}|\{%.*?%\}", re.DOTALL)
_JINJA_BLOCK_PIPE_RE = re.compile(
    r"\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}.*?\|.*?"
    r"\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}",
    re.DOTALL,
)
_JINJA_BLOCK_RE = re.compile(
    r"\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}.*?"
    r"\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}",
    re.DOTALL,
)
_PIPELINE_RE = re.compile(r"(?<![|>])\|(?![|])")
_CASE_PATTERN_REGION_RE = re.compile(
    r"(?is)(\bcase\b[^\n;]*?\bin\b|;;&?(?:[ \t]*\r?\n[ \t]*)?|;&(?:[ \t]*\r?\n[ \t]*)?)([^)\n;]*?)(\))",
)
_CONTINUED_LIST_OP_RE = re.compile(r"(&&|\|\|)(?:[ \t]*\r?\n[ \t]*)+")
_CONTINUED_PIPE_RE = re.compile(r"\|[ \t]*\r?\n[ \t]*")
_QUOTED_SUBWORD_DQ_RE = re.compile(r'([A-Za-z])"([A-Za-z0-9_-]*)"')
_QUOTED_SUBWORD_SQ_RE = re.compile(r"([A-Za-z])'([A-Za-z0-9_-]*)'")
_SET_OPTION_PREFIX = (
    r"(?:[-+][A-NP-Za-np-z][A-NP-Za-np-z-]*\s+|"
    r"[-+][A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+[^\s;&|]+\s+)*"
)
_SET_QUOTED_OPTION_RE = re.compile(
    r"(?i)(\bset\s+" + _SET_OPTION_PREFIX + r"[-+][A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+)['\"]pipefail['\"]",
)
_SET_PIPEFAIL_CHUNK_RE = re.compile(
    r"^\s*set\s+" + _SET_OPTION_PREFIX + r"([-+])[A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+pipefail\s*$",
)
_PIPEFAIL_DISABLE_HINT_PATTERN = r"\bset\s+" + _SET_OPTION_PREFIX + r"\+[A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+pipefail\b"
_PIPEFAIL_DISABLE_HINT_RE = re.compile(_PIPEFAIL_DISABLE_HINT_PATTERN)
_EVAL_COMMAND_RE = re.compile(
    r"(?:^|[;&|(\n]|\b(?:then|do|else|elif|if)\b)\s*eval(?=\s|$|[;&|)])",
)
_SOURCE_COMMAND_RE = re.compile(
    r"(?:^|[;&|(\n]|\b(?:then|do|else|elif|if)\b)\s*(?:source|\.)(?=\s|$|[;&|)])",
)
_FREEFORM_EXECUTABLE_RE = re.compile(
    r"(?:^|\s)executable\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s'\"]+))",
)
_BACKGROUND_AMP_RE = re.compile(r"(?<![&>|<])&(?!&|>)")
_CHAIN_FALSE_AND_OR_RE = re.compile(r"^\s*false\s*&&[^|\n]*\|\|")
_CHAIN_FALSE_AND_RE = re.compile(r"^\s*false\s*&&[^|\n]*$")
_CHAIN_TRUE_OR_AND_RE = re.compile(r"^\s*true\s*\|\|[^&\n]*&&")
_CHAIN_TRUE_OR_RE = re.compile(r"^\s*true\s*\|\|[^&\n]*$")
_CONTROL_KEYWORD_RE = re.compile(r"\b(?:then|do|else|elif|if)\b\s*")
_FUNCTION_DEF_NAMED_RE = re.compile(
    r"\b(?:function\s+)?([A-Za-z_][\w-]*)\s*(?:\(\))?\s*\{([^{}]*)\}",
    re.DOTALL,
)
_CASE_BLOCK_RE = re.compile(r"\bcase\b.*?\besac\b", re.DOTALL)
_IF_BLOCK_RE = re.compile(r"\bif\b.*?\bfi\b", re.DOTALL)
_LOOP_BLOCK_RE = re.compile(r"\b(?:for|while|until|select)\b.*?\bdone\b", re.DOTALL)
_SHELL_REDIRECTION_RE = re.compile(r"(?:\d*)(?:&>>|&>|>>|>\||<>|>&|<&|<<<|<<|>|<)\s*[^\s;&|<>()]*")
_REDIRECTION_AMP_RE = re.compile(r"&>>?|>&|<&")
_CONTAINING_COMMAND_RE = re.compile(r"(?s)^(.*(?:&&|\|\||[;\n|(){}&]))[^;\n|(){}&]*$")
_UNCLOSED_BLOCK_OPENER_RE = re.compile(r"\b(?:if|for|while|until|select|case)\b")
_BRACE_GROUP_RE = re.compile(r"\{([^{}]*)\}")
_BRACE_COMMAND_SEPARATOR_RE = re.compile(r"([;\n]+)")
_CASE_BLOCK_DISABLE_RE = re.compile(
    r"\bcase\b.*?" + _PIPEFAIL_DISABLE_HINT_PATTERN + r".*?\besac\b",
    re.DOTALL,
)
_IF_BLOCK_DISABLE_RE = re.compile(
    r"\bif\b.*?" + _PIPEFAIL_DISABLE_HINT_PATTERN + r".*?\bfi\b",
    re.DOTALL,
)
_LOOP_BLOCK_DISABLE_RE = re.compile(
    r"\b(?:for|while|until|select)\b.*?" + _PIPEFAIL_DISABLE_HINT_PATTERN + r".*?\bdone\b",
    re.DOTALL,
)
_MAX_SCOPE_DEPTH = 50


def _find_matching_paren(cmd: str, open_index: int) -> int:
    """Find the ``)`` matching a ``(`` at *open_index*.

    Args:
        cmd: Full command text.
        open_index: Index of the opening ``(``.

    Returns:
        Index of the matching ``)``, or ``len(cmd)`` if unterminated.
    """
    depth = 1
    i = open_index + 1
    quote: str | None = None
    while i < len(cmd):
        ch = cmd[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(cmd)


def _find_command_substitution_end(cmd: str, start: int) -> int:
    """Find the ``)`` matching a ``$(`` substitution.

    Args:
        cmd: Full command text.
        start: Index of the ``$`` beginning ``$(``.

    Returns:
        Index of the matching ``)``, or ``len(cmd)`` if unterminated.
    """
    return _find_matching_paren(cmd, start + 1)


def _find_arithmetic_end(cmd: str, start: int) -> int:
    """Find the final ``)`` of a ``$((...))`` arithmetic expansion.

    Args:
        cmd: Full command text.
        start: Index of the ``$`` beginning ``$((``.

    Returns:
        Index of the closing ``)``, or ``len(cmd)`` if unterminated.
    """
    depth = 2
    i = start + 3
    while i < len(cmd):
        ch = cmd[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(cmd)


def _parse_heredoc_delimiter(cmd: str, start: int) -> tuple[int, str, bool, bool] | None:
    """Parse a ``<<`` here-document delimiter beginning at *start*.

    Args:
        cmd: Shell command text.
        start: Index of the first ``<`` in ``<<``.

    Returns:
        Tuple of ``(end_index, delimiter, strip_tabs, quoted)``, or ``None``.
    """
    n = len(cmd)
    j = start + 2
    strip_tabs = False
    if j < n and cmd[j] == "-":
        strip_tabs = True
        j += 1
    while j < n and cmd[j] in " \t":
        j += 1
    if j >= n or cmd[j] in "\n;|&<>()":
        return None
    quote = cmd[j]
    quoted = quote in "'\""
    if quoted:
        j += 1
        begin = j
        while j < n and cmd[j] != quote:
            j += 1
        if j >= n:
            return None
        delim = cmd[begin:j]
        j += 1
    else:
        begin = j
        while j < n and not cmd[j].isspace() and cmd[j] not in ";|&<>()":
            j += 1
        delim = cmd[begin:j]
    if not delim:
        return None
    return j, delim, strip_tabs, quoted


def _find_matching_brace(cmd: str, open_index: int) -> int:
    """Find the ``}`` matching a ``{`` at *open_index*.

    Args:
        cmd: Full command text.
        open_index: Index of the opening ``{``.

    Returns:
        Index of the matching ``}``, or ``len(cmd)`` if unterminated.
    """
    depth = 1
    i = open_index + 1
    quote: str | None = None
    while i < len(cmd):
        ch = cmd[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\":
            i += 2
            continue
        if quote == '"':
            if ch == '"':
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(cmd)


def _collect_substitutions(
    text: str,
    prefix: str,
    body_entries: list[tuple[str, str]],
) -> None:
    """Collect executable command substitutions from a shell text fragment.

    Literal text (including pipeline operators) is ignored; only ``$(...)``
    and backtick bodies are appended so nested pipeline analysis can inspect
    them independently.

    Args:
        text: Shell text fragment to scan.
        prefix: Sanitized enclosing-scope prefix preceding the fragment.
        body_entries: Destination list of ``(body, parent_prefix)`` entries.
    """
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if text.startswith("$((", i):
            end = _find_arithmetic_end(text, i)
            i = end + 1 if end < n else n
            continue
        if text.startswith("$(", i):
            end = _find_command_substitution_end(text, i)
            body_entries.append((text[i + 2 : end], prefix))
            i = end + 1 if end < n else n
            continue
        if ch == "`":
            end = i + 1
            while end < n and text[end] != "`":
                end += 2 if text[end] == "\\" and end + 1 < n else 1
            body_entries.append((text[i + 1 : end], prefix))
            i = end + 1 if end < n else n
            continue
        i += 1


def _containing_command_prefix(prefix: str) -> str:
    """Return the prefix up to the start of the innermost simple command.

    Command substitutions and shell expansions execute before the simple
    command that contains them, so option changes earlier in the same simple
    command must not appear in their inherited state.

    Args:
        prefix: Sanitized shell text before an expansion or nested scope.

    Returns:
        Prefix ending at the last top-level command separator, or an empty
        string when the expansion is in the first command.
    """
    masked = _REDIRECTION_AMP_RE.sub(lambda match: "_" * len(match.group(0)), prefix)
    match = _CONTAINING_COMMAND_RE.match(masked)
    if match is None:
        return ""
    return prefix[: match.end(1)]


def _mask_case_pattern_pipes(code: str) -> str:
    """Replace ``|`` separators in ``case`` pattern lists with spaces.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Code where case pattern alternation pipes no longer look like shell
        pipeline operators while pipelines inside branch bodies remain intact.
    """

    def _replace(match: re.Match[str]) -> str:
        return match.group(1) + match.group(2).replace("|", " ") + match.group(3)

    return _CASE_PATTERN_REGION_RE.sub(_replace, code)


def _split_shell(cmd: str) -> tuple[str, list[tuple[str, str]]]:
    """Sanitize one shell scope while collecting nested shell-scope bodies.

    Pipes in quoted literals, escaped characters, comments, here-document
    bodies, arithmetic expansions, and extglob patterns are masked. Bodies of
    ``$(...)``, backticks, and parenthesized subshells are returned with the
    sanitized parent-scope prefix that precedes them so nested pipelines and
    scope-local pipefail settings can be evaluated independently.

    Args:
        cmd: Shell command text with Jinja already stripped.

    Returns:
        Tuple of sanitized outer-scope code and ``(body, parent_prefix)``
        entries for nested scopes.
    """
    cmd = _QUOTED_SUBWORD_DQ_RE.sub(r"\1\2", cmd)
    cmd = _QUOTED_SUBWORD_SQ_RE.sub(r"\1\2", cmd)
    cmd = _SET_QUOTED_OPTION_RE.sub(r"\1pipefail", cmd)
    out: list[str] = []
    body_entries: list[tuple[str, str]] = []
    pending_heredocs: list[tuple[str, bool, bool]] = []
    i = 0
    n = len(cmd)
    can_start_comment = True
    while i < n:
        ch = cmd[i]
        if ch == "\n" and pending_heredocs:
            heredoc_prefix = _containing_command_prefix("".join(out))
            out.append("\n")
            pos = i + 1
            for delim, strip_tabs, quoted in pending_heredocs:
                body_start = pos
                while pos < n:
                    line_end = cmd.find("\n", pos)
                    line = cmd[pos:] if line_end == -1 else cmd[pos:line_end]
                    candidate = line.lstrip("\t") if strip_tabs else line
                    if candidate.rstrip("\r") == delim:
                        if not quoted:
                            _collect_substitutions(cmd[body_start:pos], heredoc_prefix, body_entries)
                        pos = line_end + 1 if line_end != -1 else n
                        break
                    if line_end == -1:
                        if not quoted:
                            _collect_substitutions(cmd[body_start:n], heredoc_prefix, body_entries)
                        pos = n
                        break
                    pos = line_end + 1
            pending_heredocs.clear()
            i = pos
            can_start_comment = True
            continue
        if ch == "\\":
            out.append(" ")
            nxt = i + 1
            if nxt < n and cmd.startswith("$((", nxt):
                end = _find_arithmetic_end(cmd, nxt)
                i = end + 1 if end < n else n
                can_start_comment = False
                continue
            if nxt < n and cmd.startswith("$(", nxt):
                end = _find_command_substitution_end(cmd, nxt)
                i = end + 1 if end < n else n
                can_start_comment = False
                continue
            if nxt < n and cmd[nxt] == "`":
                end = nxt + 1
                while end < n and cmd[end] != "`":
                    end += 2 if cmd[end] == "\\" and end + 1 < n else 1
                i = end + 1 if end < n else n
                can_start_comment = False
                continue
            nxt_ch = cmd[i + 1] if i + 1 < n else ""
            if nxt_ch != "\n":
                can_start_comment = False
            i += 2 if i + 1 < n else 1
            continue
        if ch == "'":
            can_start_comment = False
            i += 1
            while i < n and cmd[i] != "'":
                i += 1
            i += 1
            out.append(" ")
            continue
        if ch == '"':
            can_start_comment = False
            prefix = _containing_command_prefix("".join(out))
            i += 1
            while i < n and cmd[i] != '"':
                if cmd[i] == "\\":
                    i += 2
                    continue
                if cmd.startswith("$((", i):
                    end = _find_arithmetic_end(cmd, i)
                    i = end + 1 if end < n else n
                    continue
                if cmd.startswith("$(", i):
                    end = _find_command_substitution_end(cmd, i)
                    body_entries.append((cmd[i + 2 : end], prefix))
                    i = end + 1 if end < n else n
                    continue
                if cmd[i] == "`":
                    end = i + 1
                    while end < n and cmd[end] != "`":
                        end += 2 if cmd[end] == "\\" and end + 1 < n else 1
                    body_entries.append((cmd[i + 1 : end], prefix))
                    i = end + 1 if end < n else n
                    continue
                i += 1
            if i < n and cmd[i] == '"':
                i += 1
            out.append(" ")
            continue
        if ch in "?@*+!" and i + 1 < n and cmd[i + 1] == "(":
            can_start_comment = False
            end = _find_matching_paren(cmd, i + 1)
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if cmd.startswith("${", i):
            can_start_comment = False
            end = _find_matching_brace(cmd, i + 1)
            _collect_substitutions(cmd[i + 2 : end], _containing_command_prefix("".join(out)), body_entries)
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if ch == "{":
            prev = i - 1
            saw_newline = False
            while prev >= 0 and cmd[prev] in " \t\r\n":
                if cmd[prev] == "\n":
                    saw_newline = True
                prev -= 1
            prev_char = cmd[prev] if prev >= 0 else ""
            # An uncontinued newline starts a new command even when the
            # previous line ended with a word; only |/& continue the command.
            at_command_pos = prev < 0 or prev_char in ";|&(\n" or (saw_newline and prev_char not in "|&")
            next_char = cmd[i + 1] if i + 1 < n else ""
            if at_command_pos and next_char.isspace():
                end = _find_matching_brace(cmd, i)
                if end < n:
                    after = end + 1
                    while after < n and cmd[after] in " \t\r\n":
                        after += 1
                    stage_after = after < n and cmd[after] == "|" and not cmd.startswith("||", after)
                    stage_before = prev_char == "|" and not (prev > 0 and cmd[prev - 1] == "|")
                    if stage_after or stage_before:
                        can_start_comment = False
                        body_entries.append((cmd[i + 1 : end], _containing_command_prefix("".join(out))))
                        i = end + 1 if end < n else n
                        out.append(" ")
                        continue
        if cmd.startswith("$((", i):
            can_start_comment = False
            end = _find_arithmetic_end(cmd, i)
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if cmd.startswith("$(", i):
            can_start_comment = False
            end = _find_command_substitution_end(cmd, i)
            body_entries.append((cmd[i + 2 : end], _containing_command_prefix("".join(out))))
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if ch == "`":
            can_start_comment = False
            end = i + 1
            while end < n and cmd[end] != "`":
                end += 2 if cmd[end] == "\\" and end + 1 < n else 1
            body_entries.append((cmd[i + 1 : end], _containing_command_prefix("".join(out))))
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if ch == "(":
            can_start_comment = False
            end = _find_matching_paren(cmd, i)
            body_entries.append((cmd[i + 1 : end], _containing_command_prefix("".join(out))))
            i = end + 1 if end < n else n
            out.append(" ")
            continue
        if ch == "#" and can_start_comment:
            while i < n and cmd[i] != "\n":
                i += 1
            continue
        if ch == "<" and cmd.startswith("<<<", i):
            out.append(" ")
            can_start_comment = False
            i += 3
            continue
        if ch == "<" and cmd.startswith("<<", i):
            parsed_heredoc = _parse_heredoc_delimiter(cmd, i)
            if parsed_heredoc is not None:
                end, delim, strip_tabs, quoted = parsed_heredoc
                pending_heredocs.append((delim, strip_tabs, quoted))
                out.append(" ")
                can_start_comment = False
                i = end
                continue
        out.append(ch)
        can_start_comment = ch.isspace() or ch in ";&|"
        i += 1
    return _mask_case_pattern_pipes("".join(out)), body_entries


def _replace_function_calls(code: str, name: str, replacement: str = "set -o pipefail") -> str:
    """Replace command-position calls to *name* with *replacement*.

    Args:
        code: Sanitized shell scope code with function definitions removed.
        name: Function name whose calls should be rewritten for analysis.
        replacement: Shell command inserted at each call site.

    Returns:
        Code where each command-position call to *name* becomes
        *replacement*.
    """
    pattern = re.compile(
        r"(?m)(^|[;&|(\n]|\b(?:then|do|else|elif)\b)([ \t]*)"
        + re.escape(name)
        + r"\b(?:[ \t]+[^\n;&|)]*)?(?=[ \t]*(?:[;&|)\n]|$))"
    )
    return pattern.sub(lambda match: match.group(1) + match.group(2) + replacement, code)


def _resolve_function_definitions(code: str) -> str:
    """Resolve function definitions in command order for pipefail analysis.

    Disabling definitions conservatively count even when not called. Calls to
    a disabling function also record a possible disable at the call site, so a
    later enable before the call cannot erase the disable. Enabling definitions
    only credit calls that appear after the single definition for that name; a
    name defined more than once is not credited because the effective
    definition depends on execution order.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Code with function definitions removed, guaranteed enabling calls
        replaced by ``set -o pipefail``, and calls to disabling functions
        replaced by ``set +o pipefail``.
    """
    matches = list(_FUNCTION_DEF_NAMED_RE.finditer(code))
    if not matches:
        return code
    counts: dict[str, int] = {}
    for match in matches:
        name = match.group(1)
        counts[name] = counts.get(name, 0) + 1
    block_spans = _complete_control_block_spans(code)
    active: set[str] = set()
    disabling: set[str] = set()
    pieces: list[str] = []
    last = 0
    for match in matches:
        segment = code[last : match.start()]
        for name in sorted(active):
            segment = _replace_function_calls(segment, name)
        for name in sorted(disabling):
            segment = _replace_function_calls(segment, name, "set +o pipefail")
        pieces.append(segment)
        name = match.group(1)
        body = match.group(2)
        if _PIPEFAIL_DISABLE_HINT_RE.search(body):
            pieces.append("; set +o pipefail; ")
            active.discard(name)
            disabling.add(name)
        else:
            pieces.append(" ")
            in_block = any(start < match.start() < end for start, end in block_spans) or _in_unclosed_control_block(
                code, match.start()
            )
            before = code[: match.start()].rstrip()
            guarded = before.endswith("&&") or before.endswith("||")
            if counts[name] == 1 and not in_block and not guarded and _pipefail_transition(body) == "enable":
                active.add(name)
            else:
                active.discard(name)
        last = match.end()
    tail = code[last:]
    for name in sorted(active):
        tail = _replace_function_calls(tail, name)
    for name in sorted(disabling):
        tail = _replace_function_calls(tail, name, "set +o pipefail")
    pieces.append(tail)
    return "".join(pieces)


_SHELL_WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")
_BLOCK_OPEN_KINDS = {
    "if": "if",
    "case": "case",
    "for": "loop",
    "while": "loop",
    "until": "loop",
    "select": "loop",
}
_BLOCK_CLOSE_KINDS = {"fi": "if", "esac": "case", "done": "loop"}
_CONTROL_NEXT_COMMAND = frozenset({"then", "do", "else", "elif"})


def _keyword_tokens(code: str) -> list[tuple[int, int, str, bool]]:
    """Return shell words with command-position status.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Tuples of ``(start, end, word, command_position)`` for each word.
        Words following control command introducers count as command position
        while words used as ordinary arguments do not.
    """
    tokens: list[tuple[int, int, str, bool]] = []
    command_pos = True
    last_end = 0
    for match in _SHELL_WORD_RE.finditer(code):
        for ch in code[last_end : match.start()]:
            if ch in ";\n|&({":
                command_pos = True
        word = match.group(0)
        tokens.append((match.start(), match.end(), word, command_pos))
        command_pos = command_pos and (word in _CONTROL_NEXT_COMMAND or word == "if")
        last_end = match.end()
    return tokens


def _complete_control_block_spans(code: str) -> list[tuple[int, int]]:
    """Find top-level complete shell control-block spans.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Sorted ``(start, end)`` spans of complete if/case/loop blocks whose
        closing keyword appears at command position.
    """
    spans: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []
    for start, _end, word, command_pos in _keyword_tokens(code):
        if not command_pos:
            continue
        kind = _BLOCK_OPEN_KINDS.get(word)
        if kind is not None:
            stack.append((kind, start))
            continue
        close_kind = _BLOCK_CLOSE_KINDS.get(word)
        if close_kind is None:
            continue
        if not any(entry_kind == close_kind for entry_kind, _ in stack):
            continue
        while stack and stack[-1][0] != close_kind:
            stack.pop()
        if stack:
            _, open_start = stack.pop()
            if not stack:
                spans.append((open_start, _end))
    return spans


def _in_unclosed_control_block(code: str, position: int) -> bool:
    """Return True when *position* lies inside an unmatched control block.

    Args:
        code: Sanitized shell scope code.
        position: Character offset to classify.

    Returns:
        True when a block opener before *position* has no closer yet.
    """
    stack: list[str] = []
    for start, _end, word, command_pos in _keyword_tokens(code):
        if start >= position:
            break
        if not command_pos:
            continue
        kind = _BLOCK_OPEN_KINDS.get(word)
        if kind is not None:
            stack.append(kind)
            continue
        close_kind = _BLOCK_CLOSE_KINDS.get(word)
        if close_kind is not None and any(kind == close_kind for kind in stack):
            while stack and stack[-1] != close_kind:
                stack.pop()
            if stack:
                stack.pop()
    return bool(stack)


def _neutralize_control_blocks(code: str) -> str:
    """Remove complete control blocks and neutralize unmatched openers.

    Enables inside conditional blocks are not guaranteed, while a disable in a
    block remains a conservative possible loss of protection.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Code with complete blocks replaced by a space or a conservative
        disable, and any unmatched control-block tail removed or neutralized.
    """
    spans = _complete_control_block_spans(code)
    if spans:
        pieces: list[str] = []
        last = 0
        for start, end in spans:
            pieces.append(code[last:start])
            if _PIPEFAIL_DISABLE_HINT_RE.search(code[start:end]):
                pieces.append("; set +o pipefail; ")
            else:
                pieces.append(" ")
            last = end
        pieces.append(code[last:])
        code = "".join(pieces)
    for start, _end, word, command_pos in _keyword_tokens(code):
        if command_pos and word in _BLOCK_OPEN_KINDS:
            prefix = code[:start]
            tail = code[start:]
            if _PIPEFAIL_DISABLE_HINT_RE.search(tail):
                return prefix + "; set +o pipefail; "
            return prefix
    return code


def _guard_brace_body(body: str) -> str:
    """Guard commands in a conditionally executed brace group.

    Args:
        body: Brace-group body text.

    Returns:
        Body where enables are preceded by ``false &&`` so they are never
        treated as unconditional, while possible disables remain reachable in
        the analysis because losing protection must be reported conservatively.
    """
    parts = _BRACE_COMMAND_SEPARATOR_RE.split(body)
    for index in range(0, len(parts), 2):
        command = parts[index]
        if command.strip():
            if _PIPEFAIL_DISABLE_HINT_RE.search(command):
                parts[index] = " set +o pipefail "
            else:
                parts[index] = "false && " + command
    return "".join(parts)


def _neutralize_guarded_brace_groups(code: str) -> str:
    """Flatten brace groups that are guarded by ``&&`` or ``||``.

    An unconditional brace group executes in the current shell and may still
    credit an enable. A group preceded by a list operator only runs when that
    operator reaches it, so its commands keep the guard for analysis.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Code with guarded brace groups flattened and their commands guarded.
    """
    for _ in range(8):
        changed = False

        def _replace(match: re.Match[str]) -> str:
            nonlocal changed
            before = match.string[: match.start()].rstrip()
            if not (before.endswith("&&") or before.endswith("||")):
                return match.group(0)
            changed = True
            return _guard_brace_body(match.group(1))

        updated = _BRACE_GROUP_RE.sub(_replace, code)
        if not changed:
            return code
        code = updated
    return code


def _normalize_pipefail_context(code: str) -> str:
    """Mask non-sequential shell contexts before pipefail checks.

    Args:
        code: Sanitized shell scope code.

    Returns:
        Code where conditional guards and continuations no longer expose
        false command boundaries.
    """
    no_parens = re.sub(r"[()]", "\n", code)
    no_list_cont = _CONTINUED_LIST_OP_RE.sub(r"\1 ", no_parens)
    no_pipe_cont = _CONTINUED_PIPE_RE.sub("| ", no_list_cont)
    unbraced = _resolve_function_definitions(no_pipe_cont)
    closed = _neutralize_control_blocks(unbraced)
    guarded = _neutralize_guarded_brace_groups(closed)
    braced = re.sub(r"[{}]", "\n", guarded)
    return _CONTROL_KEYWORD_RE.sub("x ", braced)


def _normalize_conditional_chain(chunk: str) -> str:
    """Resolve simple unconditional guards in a conditional command chain.

    Args:
        chunk: Command text between top-level ``;`` or newline separators.

    Returns:
        Chunk with short-circuited guards removed and remaining connectors as
        top-level separators.
    """
    normalized = _CHAIN_FALSE_AND_OR_RE.sub("false || ", chunk)
    normalized = _CHAIN_FALSE_AND_RE.sub("false", normalized)
    normalized = _CHAIN_TRUE_OR_AND_RE.sub("true && ", normalized)
    normalized = _CHAIN_TRUE_OR_RE.sub("true", normalized)
    return normalized


def _set_pipefail_sign(command: str) -> str | None:
    """Parse the effective pipefail option sign from a ``set`` command.

    Options are processed in order until ``--`` or the first positional
    argument. A combined form such as ``set -euo pipefail`` is supported, and
    tokens after the option boundary are not treated as options.

    Args:
        command: Redirection-stripped simple command text.

    Returns:
        ``"-"`` for an enabling option, ``"+"`` for a disabling option, or
        ``None`` when the command does not set pipefail.
    """
    if "|" in command:
        return None
    tokens = command.split()
    if not tokens or tokens[0] != "set":
        return None
    sign: str | None = None
    index = 1
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        if not token or token[0] not in "-+":
            break
        option_chars = token[1:]
        if not option_chars:
            index += 1
            continue
        option_index = -1
        for pos, char in enumerate(option_chars):
            if char in "oO":
                option_index = pos
                break
        if option_index == -1:
            index += 1
            continue
        if index + 1 >= len(tokens):
            break
        option_name = tokens[index + 1]
        if option_name == "pipefail":
            sign = token[0]
        index += 2
    return sign


def _chunk_pipefail_effect(chunk: str) -> tuple[str | None, bool]:
    """Return a chunk's unconditional sign and conditional-disable flag.

    Args:
        chunk: Command text between top-level ``;`` or newline separators.

    Returns:
        Tuple of the first simple command's option sign (or ``None``) and
        whether a reachable conditional command disables pipefail.
    """
    foreground = _BACKGROUND_AMP_RE.split(chunk)[-1]
    normalized = _normalize_conditional_chain(foreground)
    first_sign: str | None = None
    conditional_disable = False
    for idx, simple in enumerate(re.split(r"&&|\|\||;", normalized)):
        redirected = bool(_SHELL_REDIRECTION_RE.search(simple))
        cleaned = _SHELL_REDIRECTION_RE.sub(" ", simple).strip()
        sign = _set_pipefail_sign(cleaned)
        if sign is None:
            continue
        if sign == "-" and redirected:
            continue
        if idx == 0:
            first_sign = sign
        elif sign == "+":
            conditional_disable = True
    return first_sign, conditional_disable


def _pipefail_transition(code: str) -> str | None:
    """Return the final ``"enable"``/``"disable"`` transition in *code*.

    Args:
        code: Sanitized shell scope or parent-prefix code.

    Returns:
        Last transition kind, or ``None`` when no guaranteed set occurs.
    """
    context = _normalize_pipefail_context(code)
    transition: str | None = None
    for chunk in re.split(r"[;\n]", context):
        first_sign, conditional_disable = _chunk_pipefail_effect(chunk)
        if first_sign is not None:
            transition = "enable" if first_sign == "-" else "disable"
        if conditional_disable:
            transition = "disable"
    return transition


def _pipefail_context_protected(code: str, inherited: bool) -> bool:
    """Return whether pipefail is enabled after running *code*.

    Args:
        code: Sanitized shell scope or parent-prefix code.
        inherited: Whether pipefail was enabled before *code*.

    Returns:
        True if pipefail is enabled after the final transition in *code*.
    """
    transition = _pipefail_transition(code)
    if transition is None:
        return inherited
    return transition == "enable"


def _has_unconditional_pipefail(code: str) -> bool:
    """Return True when *code* sets pipefail outside conditional guards.

    Args:
        code: Sanitized shell scope or parent-prefix code.

    Returns:
        True if an unconditional ``set -o pipefail`` form is present.
    """
    context = _normalize_pipefail_context(code)
    return any(_chunk_pipefail_effect(chunk)[0] == "-" for chunk in re.split(r"[;\n]", context))


def _outer_pipe_unprotected(code: str, inherited_pipefail: bool) -> bool:
    """Return True when any pipeline in *code* runs without pipefail.

    Args:
        code: Sanitized shell scope code.
        inherited_pipefail: Whether pipefail is enabled on entry.

    Returns:
        True if any pipeline in the scope lacks protection in command order.
    """
    if not _PIPELINE_RE.search(code):
        return False
    segments = _PIPELINE_RE.split(code)
    state = inherited_pipefail
    for idx, segment in enumerate(segments):
        if idx > 0 and not state:
            return True
        if idx == len(segments) - 1:
            break
        context = ("| " + segment.lstrip()) if idx > 0 else segment
        state = _pipefail_context_protected(context + " |", state)
    return False


def _scope_has_pipefail_disable(cmd: str, depth: int = 0) -> bool:
    """Return True when any shell scope contains a pipefail disable command.

    Args:
        cmd: Sanitized shell command text with Jinja already stripped.
        depth: Current nested-scope depth.

    Returns:
        True when any shell scope contains a ``set +o pipefail`` hint,
        conditional or not, or when nesting exceeds the analysis bound.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return True
    outer, body_entries = _split_shell(cmd)
    if _PIPEFAIL_DISABLE_HINT_RE.search(outer):
        return True
    return any(_scope_has_pipefail_disable(body, depth + 1) for body, _prefix in body_entries)


def _scope_has_eval(cmd: str, depth: int = 0) -> bool:
    """Return True when any shell scope invokes the ``eval`` builtin.

    Args:
        cmd: Sanitized shell command text with Jinja already stripped.
        depth: Current nested-scope depth.

    Returns:
        True if an ``eval`` invocation can alter shell option state, or when
        nesting exceeds the analysis bound.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return True
    outer, body_entries = _split_shell(cmd)
    if _EVAL_COMMAND_RE.search(outer):
        return True
    return any(_scope_has_eval(body, depth + 1) for body, _prefix in body_entries)


def _scope_has_source_or_dot(cmd: str, depth: int = 0) -> bool:
    """Return True when any shell scope sources or dots external shell code.

    Args:
        cmd: Sanitized shell command text with Jinja already stripped.
        depth: Current nested-scope depth.

    Returns:
        True if a ``source`` or ``.`` builtin invocation is present in any
        nested shell scope, or when nesting exceeds the analysis bound.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return True
    outer, body_entries = _split_shell(cmd)
    if _SOURCE_COMMAND_RE.search(outer):
        return True
    return any(_scope_has_source_or_dot(body, depth + 1) for body, _prefix in body_entries)


def _scope_has_background_operator(cmd: str, depth: int = 0) -> bool:
    """Return True when any shell scope contains a background ``&`` operator.

    Args:
        cmd: Sanitized shell command text with Jinja already stripped.
        depth: Current nested-scope depth.

    Returns:
        True if a non-logical, non-redirection ``&`` operator is present, or
        when nesting exceeds the analysis bound.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return True
    outer, body_entries = _split_shell(cmd)
    if _BACKGROUND_AMP_RE.search(outer):
        return True
    return any(_scope_has_background_operator(body, depth + 1) for body, _prefix in body_entries)


def _analyze_scope(cmd: str, inherited_pipefail: bool, depth: int = 0) -> tuple[bool, bool, bool]:
    """Analyze one shell scope for pipelines, protection, and content.

    Args:
        cmd: Shell command text.
        inherited_pipefail: True when an enclosing scope configures pipefail.
        depth: Current nested-scope depth.

    Returns:
        Tuple of (has_pipeline, has_unprotected_pipeline, has_content).
        Exceeding the depth bound fails closed by reporting no fixable
        unprotected pipeline.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return True, False, True
    outer, body_entries = _split_shell(cmd)
    outer_has_pipe = bool(_PIPELINE_RE.search(outer))
    unprotected = _outer_pipe_unprotected(outer, inherited_pipefail)
    has_pipe = outer_has_pipe
    has_content = bool(outer.strip())
    for body, prefix in body_entries:
        child_inherited = _pipefail_context_protected(prefix, inherited_pipefail)
        sub_has_pipe, sub_unprotected, sub_has_content = _analyze_scope(body, child_inherited, depth + 1)
        has_pipe = has_pipe or sub_has_pipe
        unprotected = unprotected or sub_unprotected
        has_content = has_content or sub_has_content
    return has_pipe, unprotected, has_content


def _mask_jinja_control_blocks(cmd: str) -> str:
    """Neutralize Jinja control blocks while preserving pipeline visibility.

    Args:
        cmd: Raw shell command text.

    Returns:
        Command text where block contents cannot authorize pipefail protection
        while any pipeline operator inside the block remains visible.
    """
    with_pipe = _JINJA_BLOCK_PIPE_RE.sub(" | ", cmd)
    return _JINJA_BLOCK_RE.sub(" ", with_pipe)


def _analyze_command(cmd: str) -> tuple[bool, bool, bool]:
    """Analyze a shell command, including Jinja-only uninspectable state.

    Args:
        cmd: Raw shell command text.

    Returns:
        Tuple of (has_pipeline, has_unprotected_pipeline, uninspectable).
    """
    had_jinja = bool(_JINJA_RE.search(cmd))
    stripped = _JINJA_RE.sub(" ", _mask_jinja_control_blocks(cmd))
    has_pipe, unprotected, has_content = _analyze_scope(stripped, False)
    return has_pipe, unprotected, had_jinja and not has_content


def _scope_configures_pipefail(cmd: str, depth: int = 0) -> bool:
    """Return True when any shell scope configures the pipefail option.

    Args:
        cmd: Shell command text with Jinja already stripped.
        depth: Current nested-scope depth.

    Returns:
        True if any scope contains an unconditional ``set -o pipefail`` form.
        Exceeding the depth bound fails closed by not crediting protection.
    """
    if depth > _MAX_SCOPE_DEPTH:
        return False
    outer, body_entries = _split_shell(cmd)
    if _has_unconditional_pipefail(outer):
        return True
    return any(_scope_configures_pipefail(body, depth + 1) for body, _prefix in body_entries)


def has_pipeline(cmd: str) -> bool:
    """Return True when *cmd* contains a real shell pipeline operator.

    Pipes inside quoted literals, escaped characters, Jinja filters/blocks,
    shell comments, arithmetic expansions, extglob patterns, and ``||``
    logical-OR operators do not count. Command substitutions and subshells are
    inspected because they execute.

    Args:
        cmd: Shell command text.

    Returns:
        True if a pipeline operator is present.
    """
    has_pipe, _, _ = _analyze_command(cmd)
    return has_pipe


def configures_pipefail(cmd: str, executable: str = "") -> bool:
    """Return True when *cmd* unconditionally configures the pipefail option.

    Arbitrary mentions (for example ``echo pipefail``) do not count. Only an
    unconditional ``set -o pipefail`` inside a shell scope counts; settings
    inside conditional blocks, case branches, loop bodies, or function
    definitions do not count unless a function is called in the same scope.

    Args:
        cmd: Shell command text.
        executable: Accepted for compatibility and ignored; Ansible treats
            ``executable`` as a shell path rather than an option string.

    Returns:
        True if *cmd* configures pipefail as a shell option.
    """
    return _scope_configures_pipefail(_JINJA_RE.sub(" ", cmd))


def _needs_pipefail(cmd: str, executable: str) -> bool:
    """Return True when command text has an unprotected pipeline.

    Commands containing any Jinja expression are uninspectable and are left
    unchanged. The ``executable`` argument is accepted for compatibility and
    ignored because Ansible treats it as a shell path rather than an option
    string.

    Args:
        cmd: Shell command text.
        executable: Effective configured shell executable (ignored).

    Returns:
        True if an unprotected pipeline needs a prepended pipefail option.
    """
    if _JINJA_RE.search(cmd):
        return False
    stripped = _JINJA_RE.sub(" ", _mask_jinja_control_blocks(cmd))
    if _scope_has_pipefail_disable(stripped) or _scope_has_eval(stripped) or _scope_has_source_or_dot(stripped):
        return False
    _, unprotected, uninspectable = _analyze_command(cmd)
    if not unprotected or uninspectable:
        return False
    return not _scope_has_background_operator(stripped)


def _supports_pipefail(executable: str) -> bool:
    """Return True when the explicit shell executable supports pipefail.

    Args:
        executable: Configured shell executable (possibly with options).

    Returns:
        True if the executable basename is a known pipefail-capable shell.
    """
    first = executable.strip().split(None, 1)[0] if executable.strip() else ""
    if not first:
        return False
    name = PurePosixPath(first).name.lower()
    return name in _PIPEFAIL_SHELLS


def _task_executable(task: CommentedMap, module_args: object) -> str:
    """Extract the configured shell executable from module or task args.

    Args:
        task: Task CommentedMap.
        module_args: Module arguments value.

    Returns:
        Executable string, or empty string if not configured.
    """
    if isinstance(module_args, dict):
        executable = module_args.get("executable")
        if isinstance(executable, str) and executable.strip():
            return executable
    elif isinstance(module_args, str):
        match = _FREEFORM_EXECUTABLE_RE.search(module_args)
        if match is not None:
            inline = next((group for group in match.groups() if group is not None), "")
            if inline.strip():
                return inline
    args = task.get("args")
    if isinstance(args, dict):
        executable = args.get("executable")
        if isinstance(executable, str) and executable.strip():
            return executable
    executable = task.get("executable")
    if isinstance(executable, str) and executable.strip():
        return executable
    return ""


def fix_pipefail(task: CommentedMap, violation: ViolationDict) -> bool:
    """Prepend ``set -o pipefail &&`` to a piped compatible shell command.

    Skips quoted pipes, non-pipeline ``||`` operators, arithmetic expansions,
    Jinja-templated commands, pipelines already protected by an unconditional
    earlier or inherited pipefail setting, commands that may disable pipefail
    (including via shell branches, ``eval``, sourced shell code, or disabling
    function definitions whether called or not), and shells whose pipefail
    support cannot be established from an explicit compatible ``executable``
    resolved with Ansible's inline-argument precedence.

    Args:
        task: Task CommentedMap to modify in-place.
        violation: Violation dict with line.

    Returns:
        True if a change was applied.
    """
    module_key = get_module_key(task)
    if module_key is None or module_key not in _SHELL_MODULES:
        return False

    module_args = task.get(module_key)
    executable = _task_executable(task, module_args)

    if isinstance(module_args, str):
        cmd = module_args
        if not _needs_pipefail(cmd, executable):
            return False
        if not _supports_pipefail(executable):
            return False
        task[module_key] = "set -o pipefail && " + cmd

    elif isinstance(module_args, dict):
        cmd = module_args.get("cmd", "")
        if not isinstance(cmd, str):
            return False
        module_executable = module_args.get("executable", "")
        if not isinstance(module_executable, str):
            module_executable = ""
        effective_executable = module_executable or executable
        if not _needs_pipefail(cmd, effective_executable):
            return False
        if not _supports_pipefail(effective_executable):
            return False
        module_args["cmd"] = "set -o pipefail && " + cmd

    else:
        return False

    return True
