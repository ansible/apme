"""Inspect template source content for dynamic date expressions."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from apme_engine.engine.models import ViolationDict
from apme_engine.graph.severity import get_severity, severity_to_label
from apme_engine.graph.types import RuleScope

RULE_ID = "L094"

_MESSAGE = "Do not put dynamic dates in templates; breaks change detection."

#: Start of a dynamic date expression. Identifier boundaries keep unrelated
#: names such as ``my_now`` or ``my_strftime`` from matching, while dotted
#: attribute and method access (``vars.ansible_date_time``,
#: ``value.strftime``, ``ansible_facts.date_time``) still does. ``now`` is
#: completed by :func:`_iter_dynamic_date_offsets`, which requires a closing
#: parenthesis inside the same expression; the forward search for it is
#: charged once because the scan resumes past that parenthesis.
_DYNAMIC_DATE = re.compile(
    r"(?<!\w)ansible_date_time(?!\w)"
    r"|(?<!\w)ansible_facts\s*(?:\.\s*date_time\b|\[\s*['\"]date_time['\"]\s*\])"
    r"|(?<!\w)now\s*\("
    r"|(?<!\w)strftime\b"
    r"|(?<!\w)(?:lookup|query)\s*\(\s*['\"](?:ansible\.(?:builtin|legacy)\.)?pipe['\"]"
    r"\s*,\s*['\"]date(?:\s[^'\"]*)?['\"]",
    re.IGNORECASE,
)

_TEMPLATE_SUFFIXES = frozenset({".j2", ".jinja", ".jinja2"})
_TEMPLATE_DIR = "templates"

#: Anything that can begin Jinja markup. Scanning for the earliest opener in
#: one pass keeps the walk linear in the template size.
_JINJA_OPENER = re.compile(r"\{[{%#]")
#: ``endraw`` accepts Jinja's ``-``/``+`` whitespace control on either side.
_RAW_END = re.compile(r"\{%[-+]?\s*endraw\s*[-+]?%\}")

#: Maximum brace nesting tracked while locating a ``}}`` closer. Deeper
#: nesting aborts the scan so adversarial templates cannot expand its state;
#: real Jinja expressions nest far below this bound.
_MAX_BRACE_DEPTH = 256
_BRACE_DEPTH_MASK = (1 << (_MAX_BRACE_DEPTH + 1)) - 1

#: Upper bound on the serialized L094 diagnostic output for one upload. The
#: Native response is a single gRPC message, so unbounded findings could
#: exceed the engine's receive limit and lose every finding in the scan.
_DIAGNOSTIC_BUDGET_BYTES = 256 * 1024
#: Serialized bytes charged per finding beyond its excerpt and upload path:
#: message, position, metadata, and JSON structure.
_FINDING_OVERHEAD_BYTES = 512
#: Bytes reserved so the terminal incomplete-assessment notice always fits.
_NOTICE_RESERVE_BYTES = 2048
#: Longest upload path prefix the suppression notice echoes before measuring.
_MAX_NOTICE_PATH_CHARS = 180
#: Serialized byte budget for the upload path echoed by the suppression
#: notice. ``json.dumps(ensure_ascii=True)`` expands one code point to at most
#: a twelve-byte surrogate-pair escape, so the path is measured rather than
#: assumed to fit from its character count.
_NOTICE_PATH_BUDGET_BYTES = 1024
#: Marker appended when the notice's upload path is truncated.
_PATH_TRUNCATION_MARKER = "<truncated>"
_EXCERPT_OMITTED = "<source line omitted: L094 diagnostic byte budget exceeded>"
#: Maximum Jinja openers parsed for one upload file. Per-opener bookkeeping is
#: proportional to the opener count, so a dense template could otherwise
#: amplify memory far beyond its size before the diagnostic budget applies.
_MAX_TEMPLATE_OPENERS = 1_000_000
_EXCERPT_PARSING_OMITTED = "<source line omitted: L094 template parsing limit exceeded>"


def _json_size(value: str) -> int:
    """Measure a string in its most expanded serialized form.

    Args:
        value: Excerpt or upload path text.

    Returns:
        JSON-escaped length in bytes, which upper-bounds the UTF-8 protobuf
        and non-escaping JSON transports.
    """
    return len(json.dumps(value, ensure_ascii=True))


def _notice_file(path: str) -> str:
    """Bound the upload path echoed by the suppression notice.

    Args:
        path: Upload path of the first suppressed finding.

    Returns:
        The full path when its escaped form fits the path budget, else a
        prefix with an explicit truncation marker, trimmed until the escaped
        form fits.
    """
    if _json_size(path) <= _NOTICE_PATH_BUDGET_BYTES:
        return path
    prefix = path[:_MAX_NOTICE_PATH_CHARS]
    while prefix and _json_size(prefix + _PATH_TRUNCATION_MARKER) > _NOTICE_PATH_BUDGET_BYTES:
        prefix = prefix[:-1]
    return prefix + _PATH_TRUNCATION_MARKER


def _is_template(path: str) -> bool:
    """Return True when an upload path is template source.

    Args:
        path: Relative upload path.

    Returns:
        True for Jinja template suffixes or any file below a
        ``templates/`` directory (Ansible template sources are not
        required to carry a suffix).
    """
    source = PurePosixPath(path)
    return source.suffix.lower() in _TEMPLATE_SUFFIXES or _TEMPLATE_DIR in source.parts[:-1]


def _expression_end_offsets(text: str, starts: list[int], closer: str) -> dict[int, int]:
    """Find Jinja statement closers outside quoted strings for many starts.

    Used for ``%}``, where only the quote state can hide the delimiter. The
    closing delimiter is the first *closer* at or after a start offset that is
    reached outside a quoted string, or ``-1`` when the construct is
    unterminated. Scanning the suffix separately for every opener is
    quadratic when a quote never closes, so the first closer reachable from
    each position in each quote state is memoized in one backward pass
    instead.

    Args:
        text: Template source.
        starts: Offsets just past an opening delimiter expecting *closer*.
        closer: Closing delimiter (``}}`` or ``%}``).

    Returns:
        Mapping from each start offset to the offset of *closer*, or ``-1``
        when no closer is reachable outside quotes.
    """
    results = dict.fromkeys(starts, -1)
    # First closer reachable from the positions one and two steps ahead, per
    # quote state: normal, single-quoted, double-quoted. The final character
    # is unreachable because a two-character closer cannot start there.
    normal_next = single_next = double_next = -1
    single_next2 = double_next2 = -1
    for index in range(len(text) - 2, -1, -1):
        char = text[index]
        if text.startswith(closer, index):
            normal = index
        elif char == "'":
            normal = single_next
        elif char == '"':
            normal = double_next
        else:
            normal = normal_next
        if char == "\\":
            # A backslash inside a quoted string skips the next character.
            single = single_next2
            double = double_next2
        elif char == "'":
            single = normal_next
            double = double_next
        elif char == '"':
            single = single_next
            double = normal_next
        else:
            single = single_next
            double = double_next
        if index in results:
            results[index] = normal
        single_next2, double_next2 = single_next, double_next
        normal_next, single_next, double_next = normal, single, double
    return results


def _braced_expression_matches(text: str, starts: list[int]) -> set[int]:
    """Return the ``{{`` starts that reach a ``}}`` at brace depth zero.

    Nested dictionary literals and similar constructs produce ``}}`` before
    the variable block really closes, so a closer only counts when the
    unquoted brace depth is zero. A depth bitset per quote state is computed
    backward: bit ``d`` is set when entering a position at depth ``d``
    eventually reaches a closer at depth zero. The bitsets are shifted as the
    scan crosses ``{``/``}``, so one pass answers every start regardless of
    how many share the suffix. Nesting deeper than
    :data:`_MAX_BRACE_DEPTH` is treated as unterminated to keep the state
    bounded on adversarial input.

    Args:
        text: Template source.
        starts: Offsets just past a ``{{`` opener.

    Returns:
        The subset of *starts* whose body closes outside quoted strings with
        zero brace depth.
    """
    wanted = set(starts)
    matches: set[int] = set()
    mask = _BRACE_DEPTH_MASK
    # Bitsets for the positions one and two steps ahead, per quote state:
    # normal, single-quoted, double-quoted.
    normal_next = single_next = double_next = 0
    single_next2 = double_next2 = 0
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if char == "'":
            normal = single_next
        elif char == '"':
            normal = double_next
        elif char == "{":
            # Entering depth d requires a closer from depth d + 1.
            normal = normal_next >> 1
        elif char == "}":
            # A closer at depth zero stays at zero; deeper states unwind.
            normal = ((normal_next << 1) | (normal_next & 1)) & mask
        else:
            normal = normal_next
        if text.startswith("}}", index):
            normal |= 1
        if char == "\\":
            # A backslash inside a quoted string skips the next character.
            single = single_next2
            double = double_next2
        elif char == "'":
            single = normal_next
            double = double_next
        elif char == '"':
            single = single_next
            double = normal_next
        else:
            single = single_next
            double = double_next
        if index in wanted and normal & 1:
            matches.add(index)
        single_next2, double_next2 = single_next, double_next
        normal_next, single_next, double_next = normal, single, double
    return matches


def _braced_expression_end(text: str, start: int) -> int:
    """Return the offset of the ``}}`` closing the ``{{`` body at *start*.

    Mirrors :func:`_braced_expression_matches`: quoted strings hide delimiters
    and braces nest. It is only called for starts that pass the backward
    check, and successive calls cover disjoint bodies, so the total forward
    work stays linear in the template size.

    Args:
        text: Template source.
        start: Offset just past a ``{{`` opener.

    Returns:
        Offset of the closing ``}}``, or ``-1`` when the body exceeds
        :data:`_MAX_BRACE_DEPTH`.
    """
    index = start
    depth = 0
    quote = ""
    last = len(text) - 1
    while index < last:
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if depth == 0 and text.startswith("}}", index):
            return index
        if char in "'\"":
            quote = char
        elif char == "{":
            depth += 1
            if depth > _MAX_BRACE_DEPTH:
                return -1
        elif char == "}" and depth > 0:
            depth -= 1
        index += 1
    return -1


def _iter_expression_bodies(text: str) -> Iterator[tuple[int, int]]:
    """Yield the offsets of Jinja expression and statement bodies.

    Comments and raw blocks are skipped, so expressions they contain are
    never yielded. An unterminated opener is treated as plain text and the
    scan resumes after it, keeping later, well-formed constructs visible.

    Args:
        text: Decoded template source.

    Yields:
        tuple[int, int]: ``(start, end)`` offsets of the text between
        ``{{``/``{%`` and their closing delimiters.
    """
    starts: dict[str, list[int]] = {"}}": [], "%}": []}
    for candidate in _JINJA_OPENER.finditer(text):
        start = candidate.start()
        if text.startswith("{{", start):
            starts["}}"].append(start + 2)
        elif text.startswith("{%", start):
            starts["%}"].append(start + 2)
    braced_matches = _braced_expression_matches(text, starts["}}"]) if starts["}}"] else set()
    statement_ends = _expression_end_offsets(text, starts["%}"], "%}") if starts["%}"] else {}
    position = 0
    length = len(text)
    comment_close_possible = True
    # First "#}" at or after a cached offset. Reused while it stays ahead of
    # the next comment opener, so an unmatched "{#" cannot rescan the suffix.
    comment_end = -1
    while position < length:
        opener = _JINJA_OPENER.search(text, position)
        if opener is None:
            return
        start = opener.start()
        if text.startswith("{#", start):
            if not comment_close_possible:
                position = start + 2
                continue
            if comment_end < start + 2:
                comment_end = text.find("#}", start + 2)
            if comment_end < 0:
                comment_close_possible = False
                position = start + 2
            else:
                position = comment_end + 2
            continue
        if text.startswith("{{", start):
            closer = "}}"
            end = _braced_expression_end(text, start + 2) if start + 2 in braced_matches else -1
        else:
            closer = "%}"
            end = statement_ends.get(start + 2, -1)
        if end < 0:
            position = start + 2
            continue
        if closer == "%}" and text[start + 2 : end].strip("+- \t\r\n") == "raw":
            raw_end = _RAW_END.search(text, end + 2)
            if raw_end is None:
                return
            position = raw_end.end()
            continue
        yield start + 2, end
        position = end + 2


def _string_mask(text: str) -> bytearray:
    """Mark characters that belong to Jinja string literals.

    Args:
        text: Expression or statement body.

    Returns:
        One byte per character: 1 inside a quoted literal (including its
        quotes), 0 otherwise. Length is preserved so offsets stay aligned
        with the source.
    """
    mask = bytearray(len(text))
    index = 0
    length = len(text)
    while index < length:
        quote = text[index]
        if quote not in "'\"":
            index += 1
            continue
        start = index
        index += 1
        while index < length:
            char = text[index]
            if char == "\\":
                index += 2
                continue
            index += 1
            if char == quote:
                break
        for position in range(start, min(index, length)):
            mask[position] = 1
    return mask


_SUBSCRIPT_WHITESPACE = " \t\r\n"


def _is_subscript_key(body: str, start: int, end: int) -> bool:
    """Return True when a string literal is used as a subscript key.

    Args:
        body: Expression or statement body.
        start: Offset of the first character inside the literal.
        end: Offset just past the last character inside the literal.

    Returns:
        True when the literal is quoted and sits between ``[`` and ``]``
        indexing a preceding expression, as in ``vars[ 'ansible_date_time' ]``:
        Jinja evaluates such a key instead of emitting it as text. A list
        literal such as ``[ 'ansible_date_time' ]`` is not a key and returns
        False. Whitespace is allowed around the literal and before ``[``.
    """
    if start < 2 or end >= len(body):
        return False
    quote = body[start - 1]
    if quote not in "'\"" or body[end] != quote:
        return False
    open_bracket = start - 2
    while open_bracket >= 0 and body[open_bracket] in _SUBSCRIPT_WHITESPACE:
        open_bracket -= 1
    close_bracket = end + 1
    while close_bracket < len(body) and body[close_bracket] in _SUBSCRIPT_WHITESPACE:
        close_bracket += 1
    if open_bracket < 0 or body[open_bracket] != "[" or close_bracket >= len(body) or body[close_bracket] != "]":
        return False
    receiver = open_bracket - 1
    while receiver >= 0 and body[receiver] in _SUBSCRIPT_WHITESPACE:
        receiver -= 1
    if receiver < 0:
        return False
    return body[receiver].isalnum() or body[receiver] == "_" or body[receiver] in ")]}'\""


def _iter_dynamic_date_offsets(body: str, strings: bytearray) -> Iterator[int]:
    """Yield the offsets of dynamic date expressions in one body.

    Args:
        body: Expression or statement body.
        strings: Per-character string-literal mask from :func:`_string_mask`.

    Yields:
        int: Offset of each expression Jinja evaluates. Matches inside
        string literals are skipped unless the literal indexes a mapping,
        and ``now`` counts only when a closing parenthesis follows in the
        same body.
    """
    last_paren = body.rfind(")")
    position = 0
    while True:
        match = _DYNAMIC_DATE.search(body, position)
        if match is None:
            return
        start = match.start()
        matched = match.group().casefold()
        if strings[start]:
            if matched == "ansible_date_time" and _is_subscript_key(body, start, match.end()):
                yield start
            position = match.end()
            continue
        if matched.startswith("now"):
            if start >= last_paren:
                position = match.end()
                continue
            close = body.find(")", match.end())
            if close < 0:
                position = match.end()
                continue
            position = close + 1
            yield start
        else:
            position = match.end()
            yield start


class _LineIndex:
    """Map increasing source offsets to 1-based lines and columns."""

    def __init__(self, text: str) -> None:
        """Initialize the index for *text*.

        Args:
            text: Full decoded source.
        """
        self._text = text
        self._position = 0
        self._line = 1
        self._line_start = 0
        self._excerpts: dict[int, str] = {}

    def locate(self, offset: int) -> tuple[int, int, str]:
        """Return the line number, column, and line text at *offset*.

        Offsets must be queried in non-decreasing order so each newline is
        counted once.

        Args:
            offset: Absolute character offset in the source.

        Returns:
            ``(line number, 0-based column, line text)`` for *offset*.
        """
        while True:
            newline = self._text.find("\n", self._position, offset)
            if newline < 0:
                break
            self._line += 1
            self._line_start = newline + 1
            self._position = newline + 1
        self._position = offset
        excerpt = self._excerpts.get(self._line)
        if excerpt is None:
            end = self._text.find("\n", self._line_start)
            if end < 0:
                end = len(self._text)
            excerpt = self._text[self._line_start : end]
            self._excerpts[self._line] = excerpt
        return self._line, offset - self._line_start, excerpt


def _incomplete_notice(
    severity: str,
    path: str,
    line_no: int,
    column: int,
    message: str,
    excerpt: str,
) -> ViolationDict:
    """Build one bounded incomplete-assessment finding.

    Args:
        severity: Rule severity label.
        path: Upload path of the first affected file.
        line_no: 1-based line of the first suppressed finding or file.
        column: 0-based column of the first suppressed finding or file.
        message: Explanation of what was omitted.
        excerpt: Placeholder replacing the source line.

    Returns:
        A finding whose variable fields are bounded by the notice reserve.
    """
    return {
        "rule_id": RULE_ID,
        "severity": severity,
        "message": message,
        "file": _notice_file(path),
        "line": line_no,
        "path": f"$[{line_no}][{column}]",
        "original_yaml": excerpt,
        "scope": RuleScope.TASK.value,
        "remediation_class": "manual-review",
        "source": "native",
    }


def validate_template_dates(files: Mapping[str, bytes]) -> list[ViolationDict]:
    """Report dynamic date expressions in uploaded template source.

    Args:
        files: Source files keyed by their relative upload paths.

    Returns:
        One finding per evaluated dynamic date expression, positioned at its
        source line and column. Serialized diagnostic output for one upload is
        bounded by a byte budget: once exhausted, the remaining expressions are
        summarized by one incomplete-assessment notice. Files with more Jinja
        openers than the parsing limit are skipped with a similar notice.
    """
    findings: list[ViolationDict] = []
    severity = severity_to_label(get_severity(RULE_ID))
    remaining = _DIAGNOSTIC_BUDGET_BYTES - _NOTICE_RESERVE_BYTES
    first_suppressed: tuple[str, int, int] | None = None
    suppressed = 0
    first_unparsed: str | None = None
    unparsed_files = 0
    for path, content in files.items():
        if not _is_template(path):
            continue
        text = content.decode("utf-8", errors="replace")
        if text.count("{{") + text.count("{%") + text.count("{#") > _MAX_TEMPLATE_OPENERS:
            unparsed_files += 1
            if first_unparsed is None:
                first_unparsed = path
            continue
        lines = _LineIndex(text)
        path_charge = _json_size(path)
        excerpt_charges: dict[int, int] = {}
        for body_start, body_end in _iter_expression_bodies(text):
            body = text[body_start:body_end]
            strings = _string_mask(body)
            for offset in _iter_dynamic_date_offsets(body, strings):
                line_no, column, line = lines.locate(body_start + offset)
                excerpt_charge = excerpt_charges.get(line_no)
                if excerpt_charge is None:
                    if len(line) + 2 + path_charge + _FINDING_OVERHEAD_BYTES > remaining:
                        # JSON escaping never shrinks a line: the minimum charge
                        # already exceeds the budget, so do not serialize it.
                        excerpt_charge = len(line) + 2
                    else:
                        excerpt_charge = _json_size(line)
                    excerpt_charges[line_no] = excerpt_charge
                charge = excerpt_charge + path_charge + _FINDING_OVERHEAD_BYTES
                if charge > remaining:
                    suppressed += 1
                    if first_suppressed is None:
                        first_suppressed = (path, line_no, column)
                    continue
                remaining -= charge
                findings.append(
                    {
                        "rule_id": RULE_ID,
                        "severity": severity,
                        "message": _MESSAGE,
                        "file": path,
                        "line": line_no,
                        "path": f"$[{line_no}][{column}]",
                        "original_yaml": line,
                        "scope": RuleScope.TASK.value,
                        "remediation_class": "manual-review",
                        "source": "native",
                    }
                )
    if first_suppressed is not None:
        path, line_no, column = first_suppressed
        findings.append(
            _incomplete_notice(
                severity,
                path,
                line_no,
                column,
                (
                    "L094 diagnostic output exceeded its byte budget for this upload;"
                    f" the assessment is incomplete with {suppressed} further findings suppressed."
                ),
                _EXCERPT_OMITTED,
            )
        )
    if first_unparsed is not None:
        findings.append(
            _incomplete_notice(
                severity,
                first_unparsed,
                1,
                0,
                (
                    "L094 template parsing limit exceeded for this upload;"
                    f" the assessment is incomplete for {unparsed_files} file(s) with more than"
                    f" {_MAX_TEMPLATE_OPENERS} Jinja openers."
                ),
                _EXCERPT_PARSING_OMITTED,
            )
        )
    return findings
