"""GraphRule R103: detect download-then-execute pattern across tasks."""

from __future__ import annotations

import ast
import posixpath
import re
from dataclasses import dataclass

from apme_engine.graph.content_graph import ContentGraph, ContentNode, NodeType
from apme_engine.graph.rule_base import (
    GraphRule,
    GraphRuleResult,
)
from apme_engine.graph.rules._module_risk_mapping import (
    get_risk_profile,
    resolve_field,
)
from apme_engine.graph.sensitivity import redact_urls_in_text
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})

# ``NAME=value`` environment assignment prefix.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

# Versioned Python interpreter names (``python3.11``, ``python2.7``).
_VERSIONED_PYTHON = re.compile(r"^python(\d+(?:\.\d+)*)?[a-z]?$")

# Redirection operators (with an optional file-descriptor prefix) emitted as
# words by the command segmenter.
_REDIRECTION_OPERATOR = re.compile(r"^\d*(?:<<<|<<-|<<|>>|<>|>\||>&|<&|<|>)$")

# Redirection operators that feed a command's standard input.
_STDIN_REDIRECTION = re.compile(r"^0?(?:<|<<<)$")

# Commands that run the command that follows them.
_WRAPPERS = frozenset(
    {
        "chrt",
        "command",
        "doas",
        "env",
        "exec",
        "ionice",
        "nice",
        "nohup",
        "setsid",
        "stdbuf",
        "sudo",
        "time",
        "timeout",
        "xargs",
    }
)

# Wrapper options that consume the next word as their value.
_WRAPPER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "chrt": frozenset({"-p", "-T"}),
    "doas": frozenset({"-u", "-C"}),
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "ionice": frozenset({"-c", "-n", "-p", "-t"}),
    "nice": frozenset({"-n"}),
    "stdbuf": frozenset({"-i", "-o", "-e"}),
    "sudo": frozenset(
        {
            "-u",
            "--user",
            "-g",
            "--group",
            "-p",
            "--prompt",
            "-C",
            "--close-from",
            "-h",
            "--host",
            "-r",
            "--role",
            "-t",
            "--type",
            "-U",
            "--other-user",
            "-T",
            "--command-timeout",
            "-D",
            "--chdir",
        }
    ),
    "timeout": frozenset({"-s", "--signal", "-k", "--kill-after"}),
    "xargs": frozenset({"-n", "-I", "-P", "-d", "-L", "-s", "-a", "-E", "-e"}),
}

# Wrapper options whose operand is itself a command to analyse.
_WRAPPER_COMMAND_OPTIONS: dict[str, frozenset[str]] = {
    "env": frozenset({"-S", "--split-string"}),
}

# Wrappers whose first plain word is not the command.
_WRAPPER_PLAIN_VALUES: dict[str, int] = {"chrt": 1, "timeout": 1}

# Commands that execute their first non-option argument as a script.
_INTERPRETERS = frozenset(
    {
        ".",
        "ash",
        "bash",
        "dash",
        "eval",
        "fish",
        "java",
        "ksh",
        "lua",
        "node",
        "nodejs",
        "perl",
        "php",
        "powershell",
        "pwsh",
        "python",
        "python2",
        "python3",
        "ruby",
        "sh",
        "source",
        "zsh",
    }
)

# Interpreters that read their script from standard input when no script
# operand or command string is supplied.  ``java`` is excluded: it does not
# execute a script piped to its standard input.
_STDIN_EXCLUDED_INTERPRETERS = frozenset({"java"})

# Shell interpreters whose ``-s`` option explicitly reads the script from stdin.
_STDIN_FLAG_INTERPRETERS = frozenset({"ash", "bash", "dash", "fish", "ksh", "sh", "zsh"})

# Launchers that run a command supplied through an option.
_COMMAND_STRING_LAUNCHERS = frozenset({"su", "runuser"})

# ``su``/``runuser`` options that consume a value (not the ``-c`` command).
_SU_VALUE_OPTIONS = frozenset(
    {
        "--group",
        "--shell",
        "--supp-group",
        "--user",
        "--whitelist-environment",
        "-G",
        "-g",
        "-s",
        "-u",
        "-w",
    }
)

# find(1) primaries that execute the command that follows them.
_EXEC_PRIMARIES = frozenset({"-exec", "-execdir", "-ok", "-okdir"})

# Terminators for a find(1) ``-exec`` primary.
_FIND_EXEC_TERMINATORS = frozenset({";", "+"})

# Interpreters whose command strings use shell syntax (or PowerShell syntax
# close enough for command-position matching).
_SHELL_LIKE_INTERPRETERS = frozenset(
    {
        "ash",
        "bash",
        "dash",
        "fish",
        "ksh",
        "powershell",
        "pwsh",
        "sh",
        "zsh",
    }
)

# Python launch APIs whose first argument is a shell command string.
_PYTHON_SHELL_LAUNCHES: dict[str, frozenset[str]] = {
    "asyncio": frozenset({"create_subprocess_shell"}),
    "os": frozenset({"system", "popen"}),
    "subprocess": frozenset({"getoutput", "getstatusoutput"}),
}

# Python launch APIs whose first argument is an argv list or program path.
_PYTHON_ARGV_LAUNCHES: dict[str, frozenset[str]] = {
    "asyncio": frozenset({"create_subprocess_exec"}),
    "pty": frozenset({"spawn"}),
    "subprocess": frozenset({"run", "Popen", "call", "check_call", "check_output"}),
}

# Non-shell interpreters whose command strings execute backtick commands.
_BACKTICK_INTERPRETERS = frozenset({"perl", "ruby", "php"})

# Function-style launch calls in non-shell command strings.
_SCRIPT_CALL_LAUNCHERS: dict[str, frozenset[str]] = {
    "perl": frozenset({"system", "exec", "readpipe"}),
    "php": frozenset({"system", "exec", "shell_exec", "passthru"}),
    "ruby": frozenset({"system", "exec"}),
}

# Pipeline producers whose operands emit file contents when piped onwards.
_FILE_CONTENT_PRODUCERS = frozenset({"cat", "tac", "head", "tail"})

# Pipeline producers that print their command-line operands.
_OPERAND_PRINTING_PRODUCERS = frozenset({"echo", "ls", "printf"})

# Shell control words that never name the command themselves.
_SHELL_KEYWORDS = frozenset(
    {
        "!",
        "$",
        "<<",
        "(",
        ")",
        "{",
        "}",
        "case",
        "coproc",
        "do",
        "done",
        "elif",
        "else",
        "esac",
        "fi",
        "for",
        "function",
        "if",
        "in",
        "select",
        "then",
        "until",
        "while",
    }
)

# Interpreter options whose operand is itself a command string.
_COMMAND_STRING_OPTIONS: dict[str, frozenset[str]] = {
    "ash": frozenset({"-c"}),
    "bash": frozenset({"-c"}),
    "dash": frozenset({"-c"}),
    "fish": frozenset({"-c"}),
    "ksh": frozenset({"-c"}),
    "lua": frozenset({"-e"}),
    "node": frozenset({"-e", "-p"}),
    "nodejs": frozenset({"-e", "-p"}),
    "perl": frozenset({"-e", "-E"}),
    "php": frozenset({"-r"}),
    "powershell": frozenset({"-Command", "-c"}),
    "pwsh": frozenset({"-Command", "-c"}),
    "python": frozenset({"-c"}),
    "python2": frozenset({"-c"}),
    "python3": frozenset({"-c"}),
    "ruby": frozenset({"-e"}),
    "sh": frozenset({"-c"}),
    "zsh": frozenset({"-c"}),
}

# Interpreter options that consume the next word as their value.  Command-string
# options (``-c``) are deliberately absent: their operand is executed and is
# analysed as a nested command instead.
_INTERPRETER_VALUE_OPTIONS: dict[str, frozenset[str]] = {
    "ash": frozenset({"-o"}),
    "bash": frozenset({"-o", "-O", "--rcfile", "--init-file"}),
    "dash": frozenset({"-o"}),
    "fish": frozenset({"-o"}),
    "java": frozenset(
        {
            "--add-exports",
            "--add-modules",
            "--add-opens",
            "--add-reads",
            "--class-path",
            "--enable-native-access",
            "--module-path",
            "--patch-module",
            "--upgrade-module-path",
            "-Xbootclasspath",
            "-Xbootclasspath/a",
            "-Xbootclasspath/p",
            "-agentlib",
            "-agentpath",
            "-classpath",
            "-cp",
            "-d",
            "-javaagent",
            "-module-path",
            "-p",
        }
    ),
    "ksh": frozenset({"-o"}),
    "perl": frozenset({"-I", "-M", "-m"}),
    "php": frozenset({"-d", "-z"}),
    "python3": frozenset({"-W", "-X", "-Q"}),
    "ruby": frozenset({"-I", "-r"}),
    "sh": frozenset({"-o"}),
    "zsh": frozenset({"-o"}),
}

# ``unarchive`` only treats its destination as downloaded content when the
# archive comes from the managed node.
_UNARCHIVE_MODULES = frozenset({"unarchive", "ansible.builtin.unarchive", "ansible.legacy.unarchive"})

# Maximum recursion into quoted command strings (``bash -c "..."``).
_MAX_NESTING = 2


@dataclass(frozen=True)
class _Segment:
    """One simple shell command and its pipeline relationship.

    Attributes:
        words: Command words with quotes and escapes resolved.
        piped: Whether this segment is connected to the previous segment by a
            single ``|`` (or ``|&``) rather than by ``;``, ``&&`` or a newline.
    """

    words: list[str]
    piped: bool = False


@dataclass
class _CommandScan:
    """Result of locating a segment's command word.

    Attributes:
        index: Index of the command word, or ``None`` when no command runs.
        wrapper_paths: Indices of explicit executable paths (containing a
            slash) whose basename is a wrapper command.
        split_commands: Command strings supplied through wrapper options such
            as ``env -S``.
    """

    index: int | None
    wrapper_paths: list[int]
    split_commands: list[str]


def _command_substitution(command: str, index: int) -> tuple[str | None, int]:
    """Return the body and end offset of a ``$(...)`` substitution.

    Args:
        command: Raw command string.
        index: Offset of the ``$`` that starts the substitution.

    Returns:
        ``(body, end)`` where *end* is the offset just past the closing
        parenthesis, or ``(None, index)`` when the substitution is unterminated.
    """
    depth = 1
    cursor = index + 2
    quote: str | None = None
    while cursor < len(command):
        char = command[cursor]
        if quote is not None:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"' and cursor + 1 < len(command):
                cursor += 1
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return command[index + 2 : cursor], cursor + 1
        cursor += 1
    return None, index


def _backtick_substitution(command: str, index: int) -> tuple[str | None, int]:
    """Return the body and end offset of a backtick substitution.

    Args:
        command: Raw command string.
        index: Offset of the opening backtick.

    Returns:
        ``(body, end)`` where *end* is the offset just past the closing
        backtick, or ``(None, index)`` when the substitution is unterminated.
    """
    cursor = index + 1
    while cursor < len(command):
        if command[cursor] == "\\" and cursor + 1 < len(command):
            cursor += 2
            continue
        if command[cursor] == "`":
            return command[index + 1 : cursor], cursor + 1
        cursor += 1
    return None, index


def _heredoc_delimiter(command: str, index: int) -> tuple[str, bool, bool, int] | None:
    r"""Parse a here-document operator and its delimiter word.

    Handles quoted delimiters (``<<'EOF'``, ``<<"EOF"``), escaped delimiters
    (``<<\EOF``) and the tab-stripping ``<<-`` form.

    Args:
        command: Raw command string.
        index: Offset of the first ``<`` in the ``<<`` operator.

    Returns:
        ``(delimiter, strip_tabs, quoted, end)``, or ``None`` when no
        delimiter word follows the operator.  *quoted* is true when any part
        of the delimiter was quoted or escaped, which disables expansion in
        the body.
    """
    cursor = index + 2
    strip_tabs = False
    if cursor < len(command) and command[cursor] == "-":
        strip_tabs = True
        cursor += 1
    while cursor < len(command) and command[cursor] in " \t":
        cursor += 1
    if cursor >= len(command) or command[cursor] in "\n;|&<>()":
        return None
    token: list[str] = []
    quote: str | None = None
    quoted = False
    while cursor < len(command):
        char = command[cursor]
        if quote is not None:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"' and cursor + 1 < len(command):
                cursor += 1
                token.append(command[cursor])
            else:
                token.append(char)
        elif char in "\"'":
            quote = char
            quoted = True
        elif char == "\\" and cursor + 1 < len(command):
            cursor += 1
            token.append(command[cursor])
            quoted = True
        elif char in " \t\n;|&<>()":
            break
        else:
            token.append(char)
        cursor += 1
    delimiter = "".join(token)
    if not delimiter:
        return None
    return delimiter, strip_tabs, quoted, cursor


def _find_heredoc_terminator(
    command: str,
    start: int,
    delimiter: str,
    strip_tabs: bool,
) -> tuple[int, int] | None:
    """Locate the terminator line of a here-document body.

    Args:
        command: Raw command string.
        start: Offset where the body begins.
        delimiter: Delimiter word that ends the body.
        strip_tabs: Whether ``<<-`` semantics (leading tabs) apply.

    Returns:
        ``(body_end, after_terminator)`` or ``None`` when unterminated.
    """
    position = start
    while position <= len(command):
        line_end = command.find("\n", position)
        if line_end < 0:
            line_end = len(command)
            next_position = line_end
        else:
            next_position = line_end + 1
        line = command[position:line_end].rstrip("\r")
        candidate = line.lstrip("\t") if strip_tabs else line
        if candidate == delimiter:
            return position, next_position
        if line_end == len(command):
            return None
        position = next_position
    return None


def _extract_command_substitutions(text: str) -> list[str]:
    """Extract command substitutions from an unquoted here-document body.

    In an unquoted here-document the shell expands ``$(...)`` and backtick
    substitutions even when the body is only read as data.  Other body text
    is left alone.

    Args:
        text: Here-document body text.

    Returns:
        Bodies of the ``$(...)`` and backtick substitutions, in source order.
    """
    bodies: list[str] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\" and index + 1 < len(text):
            index += 2
            continue
        if char == "$" and text.startswith("$(", index):
            body, end = _command_substitution(text, index)
            if body is not None:
                bodies.append(body)
                index = end
                continue
        if char == "`":
            body, end = _backtick_substitution(text, index)
            if body is not None:
                bodies.append(body)
                index = end
                continue
        index += 1
    return bodies


def _pipeline_reads_stdin_interpreter(segments: list[_Segment], consumer_index: int) -> bool:
    """Return whether a here-document consumer pipes into a stdin interpreter.

    Args:
        segments: Parsed command segments.
        consumer_index: Index of the segment that declares the here-document.

    Returns:
        True when the next pipeline stage is an interpreter reading its
        script from standard input.
    """
    return (
        consumer_index + 1 < len(segments)
        and segments[consumer_index + 1].piped
        and _is_stdin_script_interpreter(segments[consumer_index + 1].words)
    )


def _consume_heredocs(
    command: str,
    start: int,
    heredocs: list[tuple[str, bool, bool, list[str]]],
    segments: list[_Segment],
    nested_commands: list[str],
) -> int:
    """Consume here-document bodies and queue executable content as commands.

    A body fed to an interpreter reading a script from stdin (``bash <<EOF``,
    ``sh -s <<EOF``, ``sudo sh -s <<EOF``, or a pipeline such as
    ``cat <<EOF | sh``) is executed as a script and queued for analysis as
    commands.  A body read as data (``cat <<EOF``, ``tee``, a redirect to a
    file) is skipped except for command substitutions in an unquoted body,
    which the shell still executes.  Each body is classified by the command
    that declares its delimiter, not by the last command on the line.

    Args:
        command: Raw command string.
        start: Offset where the first body begins.
        heredocs: ``(delimiter, strip_tabs, quoted, consumer_words)`` tuples
            in source order.  *consumer_words* is the word list of the
            segment that declares the delimiter.
        segments: Segments parsed so far in the declaring command.
        nested_commands: Queue extended with executable body text.

    Returns:
        Offset just past the last terminator line.
    """
    index = start
    for delimiter, strip_tabs, quoted, consumer_words in heredocs:
        terminator = _find_heredoc_terminator(command, index, delimiter, strip_tabs)
        if terminator is None:
            body = command[index:]
            index = len(command)
        else:
            body_start, next_index = terminator
            body = command[index:body_start]
            index = next_index
        consumer_index = next(
            (position for position, segment in enumerate(segments) if segment.words is consumer_words),
            None,
        )
        executes_body = False
        if consumer_index is not None:
            consumer = segments[consumer_index].words
            command_index = _command_word_index(consumer)
            if (
                command_index is not None
                and _is_interpreter(consumer[command_index])
                and _interpreter_reads_stdin(consumer, command_index)
            ) or _pipeline_reads_stdin_interpreter(segments, consumer_index):
                executes_body = True
        if executes_body:
            if body:
                nested_commands.append(body)
        elif not quoted and body:
            nested_commands.extend(_extract_command_substitutions(body))
    return index


def _process_substitution(command: str, index: int) -> tuple[str | None, int]:
    """Return the body and end offset of a ``<( ... )`` or ``>( ... )``.

    Args:
        command: Raw command string.
        index: Offset of the leading ``<`` or ``>``.

    Returns:
        ``(body, end)`` where *end* is the offset just past the closing
        parenthesis, or ``(None, index)`` when unterminated.
    """
    depth = 1
    cursor = index + 2
    quote: str | None = None
    while cursor < len(command):
        char = command[cursor]
        if quote is not None:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"' and cursor + 1 < len(command):
                cursor += 1
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return command[index + 2 : cursor], cursor + 1
        cursor += 1
    return None, index


def _segment_command(command: str) -> tuple[list[_Segment], list[str]]:
    """Split one shell command chunk without recursing into nested commands.

    Nested command substitutions, backtick bodies, process substitutions,
    and executable here-document bodies are returned for iterative analysis
    by :func:`_command_segments`.

    Args:
        command: Raw command chunk.

    Returns:
        Its segments and the nested command chunks to analyse next.
    """
    segments: list[_Segment] = []
    nested_commands: list[str] = []
    words: list[str] = []
    token: list[str] = []
    quote: str | None = None
    pending_heredocs: list[tuple[str, bool, bool, list[str]]] = []
    next_piped = False
    index = 0

    def flush_token() -> None:
        nonlocal token
        if token:
            words.append("".join(token))
            token = []

    def flush_segment() -> None:
        nonlocal words, next_piped
        flush_token()
        if words:
            segments.append(_Segment(words, next_piped))
            words = []
            next_piped = False

    while index < len(command):
        char = command[index]
        if quote is not None:
            if char == quote:
                quote = None
            elif char == "\\" and quote == '"' and index + 1 < len(command):
                index += 1
                token.append(command[index])
            elif quote == '"' and char == "$" and command.startswith("$(", index):
                body, end = _command_substitution(command, index)
                if body is None:
                    token.append(char)
                else:
                    token.append(command[index:end])
                    nested_commands.append(body)
                    index = end
                    continue
            elif quote == '"' and char == "`":
                body, end = _backtick_substitution(command, index)
                if body is None:
                    token.append(char)
                else:
                    token.append(command[index:end])
                    nested_commands.append(body)
                    index = end
                    continue
            else:
                token.append(char)
            index += 1
            continue
        if char in "\"'":
            quote = char
            index += 1
            continue
        if char == "\\" and index + 1 < len(command):
            index += 1
            if command[index] != "\n":
                token.append(command[index])
            index += 1
            continue
        if char == "$" and command.startswith("$(", index):
            body, end = _command_substitution(command, index)
            if body is not None:
                token.append(command[index:end])
                nested_commands.append(body)
                index = end
                continue
        if char == "`":
            body, end = _backtick_substitution(command, index)
            if body is not None:
                token.append(command[index:end])
                nested_commands.append(body)
                index = end
                continue
        if char in "<>" and index + 1 < len(command) and command[index + 1] == "(":
            body, end = _process_substitution(command, index)
            if body is not None:
                token.append(command[index:end])
                nested_commands.append(body)
                index = end
                continue
        if char == "#" and not token:
            comment_end = command.find("\n", index)
            index = len(command) if comment_end < 0 else comment_end
            continue
        if char in " \t\r":
            flush_token()
            index += 1
            continue
        if char == "\n":
            if words or token:
                flush_segment()
            index += 1
            if pending_heredocs:
                index = _consume_heredocs(command, index, pending_heredocs, segments, nested_commands)
                pending_heredocs = []
            continue
        if char == "<" and command.startswith("<<", index) and not command.startswith("<<<", index):
            heredoc = _heredoc_delimiter(command, index)
            if heredoc is not None:
                delimiter, strip_tabs, quoted, after = heredoc
                flush_token()
                words.append("<<")
                pending_heredocs.append((delimiter, strip_tabs, quoted, words))
                index = after
                continue
        if char in "<>" or (char == "&" and index + 1 < len(command) and command[index + 1] == ">"):
            prefix = ""
            if char in "<>" and token and "".join(token).isdigit():
                prefix = "".join(token)
                token = []
            else:
                flush_token()
            if char == "&":
                if command.startswith("&>>", index):
                    operator = "&>>"
                elif command.startswith("&>", index):
                    operator = "&>"
                else:
                    operator = char
            elif command.startswith("<<<", index):
                operator = "<<<"
            elif command.startswith("<<-", index):
                operator = "<<-"
            elif command.startswith("<<", index):
                operator = "<<"
            elif command.startswith(">>", index):
                operator = ">>"
            elif command.startswith("<>", index):
                operator = "<>"
            elif command.startswith(">|", index):
                operator = ">|"
            elif command.startswith(">&", index):
                operator = ">&"
            elif command.startswith("<&", index):
                operator = "<&"
            else:
                operator = char
            words.append(prefix + operator)
            index += len(operator)
            continue
        if char in ";&|":
            if words or token:
                flush_segment()
            if char == "|" and command.startswith("||", index):
                separator = "||"
                index += 2
            elif char == "|" and command.startswith("|&", index):
                separator = "|&"
                index += 2
            elif char == "&" and command.startswith("&&", index):
                separator = "&&"
                index += 2
            else:
                separator = char
                index += 1
            next_piped = separator in {"|", "|&"}
            continue
        if char in "()":
            flush_token()
            words.append(char)
            index += 1
            continue
        if char == "{" and command.startswith(("{{", "{%"), index):
            closer = "}}" if command.startswith("{{", index) else "%}"
            end = command.find(closer, index + 2)
            if end < 0:
                token.append(command[index:])
                index = len(command)
            else:
                token.append(command[index : end + 2])
                index = end + 2
            continue
        token.append(char)
        index += 1
    if words or token:
        flush_segment()
    if pending_heredocs:
        _consume_heredocs(command, len(command), pending_heredocs, segments, nested_commands)
    return segments, nested_commands


def _command_segments(command: str) -> list[_Segment]:
    """Split a shell command into simple-command segments iteratively.

    Segmentation is quote- and escape-aware: a separator inside quotes is
    literal text, a Jinja expression stays in one word even when it contains
    spaces, and unquoted shell comments run to the next newline.  Command
    substitutions (``$(...)``, backticks and process substitutions) are kept
    in their word and their bodies are analysed as separate commands.
    Redirection operators are emitted as separate words, including any
    file-descriptor prefix.  Here-document bodies are analysed when an
    interpreter executes them, or for command substitutions in an unquoted
    data body.  Quotes are stripped from the resulting words.  Nested
    command chunks are processed with a work list instead of recursion, so
    deeply nested input cannot exhaust the Python stack.

    Args:
        command: Raw command string.

    Returns:
        One segment per simple command, preserving whether each segment is
        connected to the previous one by a pipe.
    """
    segments: list[_Segment] = []
    pending_commands = [command]
    position = 0
    while position < len(pending_commands):
        current_segments, nested_commands = _segment_command(pending_commands[position])
        position += 1
        segments.extend(current_segments)
        pending_commands.extend(nested_commands)
    return segments


def _scan_command(words: list[str]) -> _CommandScan:
    """Locate the command word and wrapper metadata in a segment.

    Skips assignments, shell control words (``then``, ``do``, ``!``, ``{``,
    ...), redirections, wrapper commands (``sudo``, ``env``, ``xargs``, ...)
    and the wrappers' own options and option values.  A wrapper invoked
    through an explicit path is retained as an executed command even though
    its basename also acts as a wrapper.  ``command -v``/``-V`` are lookups,
    not executions.  ``env -S`` operands are recorded as nested commands.

    Args:
        words: Words of one simple command.

    Returns:
        Command scan result with the command-word index, explicit wrapper
        path indices and any split command strings.
    """
    index = 0
    wrapper: str | None = None
    plain_values = 0
    case_state: str | None = None
    wrapper_paths: list[int] = []
    split_commands: list[str] = []
    while index < len(words):
        token = words[index]
        if token == "case":
            case_state = "subject"
            index += 1
            continue
        if case_state == "subject":
            # The subject is compared against patterns, never executed.
            case_state = "patterns"
            index += 1
            continue
        if case_state == "patterns":
            index += 1
            if token == ")" or token.endswith(")"):
                case_state = None
            continue
        if token == "<<" or _REDIRECTION_OPERATOR.match(token):
            # Here-document delimiters were consumed by the segmenter; other
            # redirections are followed by their target word.
            index += 1 if token == "<<" else 2
            continue
        if _ASSIGNMENT.match(token):
            index += 1
            continue
        if token in _SHELL_KEYWORDS:
            index += 1
            continue
        name = posixpath.basename(token)
        if name in _WRAPPERS:
            if "/" in token.replace("\\", "/"):
                wrapper_paths.append(index)
            wrapper = name
            plain_values += _WRAPPER_PLAIN_VALUES.get(name, 0)
            index += 1
            continue
        if wrapper is not None and token.startswith("-"):
            if (
                wrapper == "command"
                and not token.startswith("--")
                and len(token) > 1
                and ("v" in token[1:] or "V" in token[1:])
            ):
                return _CommandScan(None, wrapper_paths, split_commands)
            option = token.split("=", 1)[0]
            command_options = _WRAPPER_COMMAND_OPTIONS.get(wrapper, frozenset())
            if option in command_options:
                if "=" in token:
                    value = token.split("=", 1)[1]
                    if value:
                        split_commands.append(value)
                    index += 1
                elif index + 1 < len(words):
                    split_commands.append(words[index + 1])
                    index += 2
                else:
                    index += 1
                continue
            if wrapper == "env" and token.startswith("-S") and len(token) > 2 and "=" not in token:
                split_commands.append(token[2:])
                index += 1
                continue
            index += 1
            if option in _WRAPPER_VALUE_OPTIONS.get(wrapper, frozenset()) and "=" not in token:
                index += 1
            continue
        if plain_values:
            plain_values -= 1
            index += 1
            continue
        return _CommandScan(index, wrapper_paths, split_commands)
    fallback = wrapper_paths[-1] if wrapper_paths else None
    return _CommandScan(fallback, wrapper_paths, split_commands)


def _command_word_index(words: list[str]) -> int | None:
    """Return the index of the word that names the command to run.

    Skips assignments, shell control words (``then``, ``do``, ``!``, ``{``,
    ...), redirections, wrapper commands (``sudo``, ``env``, ``xargs``, ...)
    and the wrappers' own options and option values.

    Args:
        words: Words of one simple command.

    Returns:
        Index of the command word, or ``None`` when the segment is empty.
    """
    return _scan_command(words).index


def _interpreter_name(command: str) -> str:
    """Return the canonical interpreter name for a command word.

    Versioned Python names (``python3.11``, ``python2.7``) map to
    ``python3`` so they share its options and command-string handling.

    Args:
        command: Command word.

    Returns:
        Canonical interpreter name, or the basename itself when not Python.
    """
    name = posixpath.basename(command)
    if _VERSIONED_PYTHON.match(name):
        return "python3"
    return name


def _is_interpreter(command: str) -> bool:
    """Return whether a command word runs a script or command.

    Args:
        command: Command word.

    Returns:
        True for a known interpreter, a versioned Python, or an unresolved
        Jinja template (which may expand to an interpreter).
    """
    name = posixpath.basename(command)
    if _VERSIONED_PYTHON.match(name) or name in _INTERPRETERS:
        return True
    return "{{" in command or "{%" in command


def _interpreter_command_string_index(words: list[str], command_index: int) -> int | None:
    """Return the index of an interpreter's command-string operand.

    Only options that execute their operand as a command (``bash -c``,
    ``python -c``, ``perl -e``, ...) qualify.  Interpreter options that take
    a value are consumed first, and once a script operand is reached a later
    option-looking word belongs to that script and is not a command string.

    Args:
        words: Words of one simple command.
        command_index: Index of the interpreter word in *words*.

    Returns:
        Index of the command-string operand, or ``None``.
    """
    name = _interpreter_name(words[command_index])
    options = _COMMAND_STRING_OPTIONS.get(name, frozenset())
    if not options:
        return None
    value_options = _INTERPRETER_VALUE_OPTIONS.get(name, frozenset())
    candidate = command_index + 1
    while candidate < len(words):
        word = words[candidate]
        if word == "<<" or _REDIRECTION_OPERATOR.match(word):
            candidate += 1 if word == "<<" else 2
            continue
        if word == "--":
            return None
        if not word.startswith("-"):
            return None
        option = word.split("=", 1)[0]
        if option in options and "=" not in word:
            return candidate + 1 if candidate + 1 < len(words) else None
        consumes_value = option in value_options and "=" not in word
        if not consumes_value and not word.startswith("--") and len(word) > 2:
            if any("-" + char in options for char in word[1:]):
                return candidate + 1 if candidate + 1 < len(words) else None
            consumes_value = "-" + word[-1] in value_options
        candidate += 2 if consumes_value else 1
    return None


def _interpreter_script_index(words: list[str], command_index: int) -> int | None:
    """Return the index of an interpreter's script operand.

    Interpreter options that take a value (``bash -o pipefail``,
    ``python -W ignore``, combined forms such as ``-euo pipefail``) are
    consumed before selecting the first non-option word.  A command-string
    option (``bash -c``) and a stdin script option (``bash -s``) mean there
    is no script file operand.  Redirection operators are not script
    operands: ``<`` feeds the script on stdin.

    Args:
        words: Words of one simple command.
        command_index: Index of the interpreter word in *words*.

    Returns:
        Index of the script operand, or ``None`` when the interpreter has no
        script operand or reads it from stdin.
    """
    if _interpreter_command_string_index(words, command_index) is not None:
        return None
    name = _interpreter_name(words[command_index])
    value_options = _INTERPRETER_VALUE_OPTIONS.get(name, frozenset())
    candidate = command_index + 1
    while candidate < len(words):
        word = words[candidate]
        if word == "<<" or _REDIRECTION_OPERATOR.match(word):
            candidate += 1 if word == "<<" else 2
            continue
        if word == "--":
            candidate += 1
            continue
        if word.startswith("-"):
            option = word.split("=", 1)[0]
            if (
                name in _STDIN_FLAG_INTERPRETERS
                and not word.startswith("--")
                and "s" in word[1:]
                and option not in value_options
            ):
                return None
            consumes_value = option in value_options and "=" not in word
            if not consumes_value and not word.startswith("--") and len(word) > 2:
                consumes_value = "-" + word[-1] in value_options
            candidate += 2 if consumes_value else 1
            continue
        return candidate
    return None


def _interpreter_reads_stdin(words: list[str], command_index: int) -> bool:
    """Return whether an interpreter executes a script read from stdin.

    Args:
        words: Words of one simple command.
        command_index: Index of the interpreter word in *words*.

    Returns:
        True when the interpreter has neither a command-string operand nor a
        script-file operand (or uses ``-s`` to force stdin).
    """
    if not _is_interpreter(words[command_index]):
        return False
    if _interpreter_name(words[command_index]) in _STDIN_EXCLUDED_INTERPRETERS:
        return False
    if _interpreter_command_string_index(words, command_index) is not None:
        return False
    return _interpreter_script_index(words, command_index) is None


def _token_is_executed(
    words: list[str],
    index: int,
    command_index: int,
    *,
    wrapper_paths: frozenset[int] = frozenset(),
) -> bool:
    """Return whether the word at *index* is run rather than just read.

    A path is executed when it is the command word, an explicit wrapper path
    before the wrapped command, or the script argument of an interpreter
    (``bash /tmp/x.sh``).  Operands of read-only commands such as ``cat`` or
    ``sha256sum`` are not executed.  Interpreter options that take a value
    (``bash -o pipefail``, ``python -W ignore``) are consumed before the
    script argument is selected, and a stdin redirection to an interpreter
    with no script operand (``bash < /tmp/x.sh``) executes that file.

    Args:
        words: Words of one simple command.
        index: Index of the word that references the downloaded path.
        command_index: Index of the command word in *words*.
        wrapper_paths: Indices of explicit wrapper executable paths.

    Returns:
        True when the referenced word is executed.
    """
    if index == command_index or index in wrapper_paths:
        return True
    if not _is_interpreter(words[command_index]):
        return False
    script_index = _interpreter_script_index(words, command_index)
    if script_index is not None:
        # Only the interpreter's first non-option argument is run; later
        # words are arguments passed to that script.
        return script_index == index
    if _interpreter_command_string_index(words, command_index) is not None:
        return False
    # With no script operand, ``interpreter < file`` runs *file* from stdin.
    return index > 0 and bool(_STDIN_REDIRECTION.match(words[index - 1]))


def _launcher_command_strings(words: list[str], command_index: int) -> list[str]:
    """Return command strings passed to ``su -c`` or ``runuser -c``.

    Args:
        words: Words of one simple command.
        command_index: Index of the command word in *words*.

    Returns:
        Command strings that the launcher executes.
    """
    if posixpath.basename(words[command_index]) not in _COMMAND_STRING_LAUNCHERS:
        return []
    result: list[str] = []
    index = command_index + 1
    while index < len(words):
        token = words[index]
        if token == "--":
            break
        if token.startswith("--command="):
            value = token.split("=", 1)[1]
            if value:
                result.append(value)
            index += 1
            continue
        if token in {"-c", "--command"}:
            if index + 1 < len(words):
                result.append(words[index + 1])
                index += 2
            else:
                index += 1
            continue
        option = token.split("=", 1)[0]
        if option in _SU_VALUE_OPTIONS and "=" not in token:
            index += 2
            continue
        index += 1
    return result


def _find_exec_vectors(words: list[str], command_index: int) -> list[list[str]]:
    """Return the argument vectors of a find command's ``-exec`` primaries.

    Args:
        words: Words of one simple command.
        command_index: Index of the ``find`` command word in *words*.

    Returns:
        One argument vector for each ``-exec``, ``-execdir``, ``-ok`` or
        ``-okdir`` primary, ending before its ``;`` or ``+`` terminator.
    """
    vectors: list[list[str]] = []
    index = command_index + 1
    while index < len(words):
        if words[index] in _EXEC_PRIMARIES:
            index += 1
            vector: list[str] = []
            while index < len(words) and words[index] not in _FIND_EXEC_TERMINATORS:
                vector.append(words[index])
                index += 1
            if index < len(words):
                index += 1
            if vector:
                vectors.append(vector)
            continue
        index += 1
    return vectors


def _is_stdin_script_interpreter(words: list[str]) -> bool:
    """Return whether a command runs a script read from standard input.

    Args:
        words: Words of one simple command.

    Returns:
        True when the command is an interpreter with no script or command
        string operand, so it reads its script from stdin.
    """
    scan = _scan_command(words)
    if scan.index is None:
        return False
    return _is_interpreter(words[scan.index]) and _interpreter_reads_stdin(words, scan.index)


def _redirection_operand_indexes(words: list[str]) -> set[int]:
    """Return the indices of redirection target words.

    Args:
        words: Words of one simple command.

    Returns:
        Indices of words that are operands of a redirection operator rather
        than command arguments.
    """
    result: set[int] = set()
    index = 0
    while index < len(words):
        token = words[index]
        if token == "<<":
            index += 1
            continue
        if _REDIRECTION_OPERATOR.match(token):
            if index + 1 < len(words):
                result.add(index + 1)
            index += 2
            continue
        index += 1
    return result


def _normalized_path(value: str) -> str:
    """Normalize a path for identity comparison.

    Args:
        value: Path-like word or destination.

    Returns:
        Normalized path with forward slashes, or an empty string.
    """
    path = value.strip().replace("\\", "/")
    if not path:
        return ""
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def _token_references_path(token: str, dest: str, *, is_dir: bool) -> bool:
    """Return whether *token* names *dest* or a child of a directory *dest*.

    Args:
        token: One command word.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.

    Returns:
        True when the word identifies the downloaded artifact.
    """
    candidates = [token]
    if "=" in token:
        candidates.append(token.split("=", 1)[1])
    for candidate in candidates:
        normalized = _normalized_path(candidate)
        if not normalized:
            continue
        if normalized == dest:
            if not is_dir:
                return True
        elif is_dir and normalized.startswith(dest + "/"):
            return True
    return False


def _dotted_name(node: ast.expr) -> str | None:
    """Return a dotted attribute name for an AST expression.

    Args:
        node: Expression node to inspect.

    Returns:
        Dotted name, or ``None`` when the expression is not a name chain.
    """
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


def _python_import_bindings(tree: ast.AST) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Collect module aliases and directly imported call names.

    Args:
        tree: Parsed Python module.

    Returns:
        Module alias map and imported-call map.
    """
    module_aliases: dict[str, str] = {}
    imported_calls: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                module_aliases[alias.asname or root] = alias.name if alias.asname else root
        elif isinstance(node, ast.ImportFrom) and node.module:
            for alias in node.names:
                if alias.name != "*":
                    imported_calls[alias.asname or alias.name] = (node.module, alias.name)
    return module_aliases, imported_calls


def _python_call_target(
    function: ast.expr,
    module_aliases: dict[str, str],
    imported_calls: dict[str, tuple[str, str]],
) -> tuple[str, str] | None:
    """Resolve a Python call expression to a module and function name.

    Args:
        function: Called expression.
        module_aliases: Module alias map from imports.
        imported_calls: Directly imported call map.

    Returns:
        ``(module, name)`` for a recognised name chain, or ``None``.
    """
    dotted = _dotted_name(function)
    if dotted is None:
        return None
    parts = dotted.split(".")
    if len(parts) > 1:
        root = parts[0]
        return module_aliases.get(root, root), ".".join(parts[1:])
    name = parts[0]
    if name in imported_calls:
        return imported_calls[name]
    if name in {"system", "popen"}:
        return "os", name
    return None


def _python_string_value(node: ast.expr) -> str | None:
    """Evaluate a Python expression to a string for static command parsing.

    Args:
        node: Expression node.

    Returns:
        The literal or interpolated string with placeholders, or ``None``.
    """
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            else:
                parts.append(" X ")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _python_string_value(node.left)
        right = _python_string_value(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _python_argv_values(node: ast.expr) -> list[str] | None:
    """Extract a literal argv list from a Python expression.

    Args:
        node: Expression node.

    Returns:
        Command words, or ``None`` when the expression is not a literal
        argv list/tuple or string.
    """
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for element in node.elts:
            value = _python_string_value(element)
            if value is None:
                return None
            values.append(value)
        return values
    value = _python_string_value(node)
    return [value] if value is not None else None


def _python_os_exec_spawn_executes_path(
    call: ast.Call,
    attr: str,
    dest: str,
    *,
    is_dir: bool,
    depth: int,
) -> bool:
    """Check ``os.exec*``/``os.spawn*`` calls for execution of *dest*.

    Args:
        call: The call node.
        attr: Canonical function name below ``os``.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.
        depth: Current nesting depth for command-string analysis.

    Returns:
        True when the program or an interpreted script argument runs *dest*.
    """
    start = 1 if attr.startswith("spawn") else 0
    if len(call.args) <= start:
        return False
    program = _python_string_value(call.args[start])
    if program is None:
        return False
    argv_tail: list[str] = []
    remainder = list(call.args[start + 1 :])
    if remainder:
        if isinstance(remainder[0], (ast.List, ast.Tuple)):
            argv = _python_argv_values(remainder[0])
            if argv is not None:
                argv_tail = argv[1:]
        else:
            values: list[str] = []
            for node in remainder:
                value = _python_string_value(node)
                if value is None:
                    break
                values.append(value)
            argv_tail = values[1:]
    return _command_executes_path(
        [program, *argv_tail],
        dest,
        dest_is_dir=is_dir,
        depth=depth,
    )


def _python_call_executes_path(
    call: ast.Call,
    module: str,
    attr: str,
    dest: str,
    *,
    is_dir: bool,
    depth: int,
) -> bool:
    """Check whether a recognised Python launch call runs *dest*.

    Args:
        call: The call node.
        module: Resolved module name.
        attr: Resolved function name.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.
        depth: Current nesting depth for command-string analysis.

    Returns:
        True when the launch call executes the downloaded artifact.
    """
    if attr in _PYTHON_SHELL_LAUNCHES.get(module, frozenset()):
        argument = call.args[0] if call.args else None
        if argument is None:
            argument = next((kw.value for kw in call.keywords if kw.arg == "cmd"), None)
        if argument is None:
            return False
        text = _python_string_value(argument)
        return text is not None and _command_executes_path(
            text,
            dest,
            dest_is_dir=is_dir,
            depth=depth,
        )
    if attr in _PYTHON_ARGV_LAUNCHES.get(module, frozenset()):
        if module == "subprocess":
            argument = call.args[0] if call.args else None
            if argument is None:
                argument = next((kw.value for kw in call.keywords if kw.arg == "args"), None)
            if argument is None:
                return False
            shell = any(
                kw.arg == "shell" and isinstance(kw.value, ast.Constant) and bool(kw.value.value)
                for kw in call.keywords
            )
            if shell:
                text = _python_string_value(argument)
                return text is not None and _command_executes_path(
                    text,
                    dest,
                    dest_is_dir=is_dir,
                    depth=depth,
                )
            argv = _python_argv_values(argument)
            return argv is not None and _command_executes_path(
                argv,
                dest,
                dest_is_dir=is_dir,
                depth=depth,
            )
        if module == "asyncio":
            argv = []
            for argument in call.args:
                value = _python_string_value(argument)
                if value is None:
                    return False
                argv.append(value)
            return bool(argv) and _command_executes_path(
                argv,
                dest,
                dest_is_dir=is_dir,
                depth=depth,
            )
        argument = (
            call.args[0]
            if call.args
            else next(
                (kw.value for kw in call.keywords if kw.arg == "argv"),
                None,
            )
        )
        if argument is None:
            return False
        argv = _python_argv_values(argument)
        return argv is not None and _command_executes_path(
            argv,
            dest,
            dest_is_dir=is_dir,
            depth=depth,
        )
    if module == "os" and (attr.startswith("exec") or attr.startswith("spawn")):
        return _python_os_exec_spawn_executes_path(
            call,
            attr,
            dest,
            is_dir=is_dir,
            depth=depth,
        )
    return False


def _python_source_executes_path(source: str, dest: str, *, is_dir: bool, depth: int) -> bool:
    """Analyse Python command-string source for launch calls that run *dest*.

    Args:
        source: Python source passed to ``-c``.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.
        depth: Current nesting depth for command-string analysis.

    Returns:
        True when a recognised launch call executes the downloaded artifact.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return False
    module_aliases, imported_calls = _python_import_bindings(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        target = _python_call_target(node.func, module_aliases, imported_calls)
        if target is None:
            continue
        module, attr = target
        if _python_call_executes_path(
            node,
            module,
            attr,
            dest,
            is_dir=is_dir,
            depth=depth,
        ):
            return True
    return False


def _backtick_command_bodies(source: str) -> list[str]:
    """Return backtick command bodies outside quoted strings and comments.

    Args:
        source: Non-shell interpreter source.

    Returns:
        Backtick bodies in source order.
    """
    bodies: list[str] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char == "\\" and index + 1 < len(source):
            index += 2
            continue
        if char in "\"'":
            quote = char
            index += 1
            while index < len(source):
                if source[index] == "\\" and index + 1 < len(source):
                    index += 2
                    continue
                if source[index] == quote:
                    index += 1
                    break
                index += 1
            continue
        if char == "#":
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline + 1
            continue
        if char == "`":
            body, end = _backtick_substitution(source, index)
            if body is None:
                index += 1
            else:
                bodies.append(body)
                index = end
            continue
        index += 1
    return bodies


def _parenthesized_content(source: str, open_index: int) -> str | None:
    """Return the content of a balanced parenthesized group.

    Args:
        source: Source text.
        open_index: Offset of the opening ``(``.

    Returns:
        Group content, or ``None`` when the closing parenthesis is missing.
    """
    depth = 0
    quote: str | None = None
    index = open_index
    while index < len(source):
        char = source[index]
        if quote is not None:
            if char == "\\" and index + 1 < len(source):
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[open_index + 1 : index]
        index += 1
    return None


def _split_top_level_arguments(content: str) -> list[str]:
    """Split a call argument list on top-level commas.

    Args:
        content: Text inside call parentheses or after an unparenthesized call.

    Returns:
        Trimmed argument expressions.
    """
    arguments: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(content):
        char = content[index]
        if quote is not None:
            if char == "\\" and index + 1 < len(content):
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'`":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == "," and depth == 0:
            arguments.append(content[start:index].strip())
            start = index + 1
        index += 1
    tail = content[start:].strip()
    if tail:
        arguments.append(tail)
    return arguments


def _script_string_literal(text: str) -> str | None:
    """Return the value of a simple quoted script string literal.

    Args:
        text: Source expression for one argument.

    Returns:
        Unquoted string value, or ``None`` when not a single literal.
    """
    stripped = text.strip()
    if len(stripped) < 2 or stripped[0] not in "\"'" or stripped[-1] != stripped[0]:
        return None
    quote = stripped[0]
    inner = stripped[1:-1]
    value: list[str] = []
    index = 0
    while index < len(inner):
        char = inner[index]
        if char == "\\" and index + 1 < len(inner):
            value.append(inner[index + 1])
            index += 2
            continue
        if char == quote:
            return None
        value.append(char)
        index += 1
    return "".join(value)


def _literal_command_from_arguments(arguments: list[str]) -> str | None:
    """Join literal script call arguments into one command string.

    Args:
        arguments: Argument expressions from a launch call.

    Returns:
        Shell command assembled from leading literal arguments, or ``None``
        when the command itself is not a literal.
    """
    values: list[str] = []
    for argument in arguments:
        value = _script_string_literal(argument)
        if value is None:
            if not values:
                return None
            break
        values.append(value)
    return " ".join(values) if values else None


def _script_call_arguments(source: str, start: int) -> tuple[list[str], int] | None:
    """Parse arguments following a script launch-call name.

    Args:
        source: Non-shell interpreter source.
        start: Offset just past the function name.

    Returns:
        ``(arguments, end)`` for a parenthesized or unparenthesized call, or
        ``None`` when no literal call arguments follow.
    """
    index = start
    while index < len(source) and source[index] in " \t":
        index += 1
    if index >= len(source):
        return None
    if source[index] == "(":
        content = _parenthesized_content(source, index)
        if content is None:
            return None
        return _split_top_level_arguments(content), index + len(content) + 2
    if source[index] not in "\"'":
        return None
    end = index
    depth = 0
    quote: str | None = None
    while end < len(source):
        char = source[end]
        if quote is not None:
            if char == "\\" and end + 1 < len(source):
                end += 2
                continue
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char in ";\n" and depth == 0:
            break
        end += 1
    return _split_top_level_arguments(source[index:end]), end


def _scan_script_launch_commands(source: str, launchers: frozenset[str]) -> list[str]:
    """Extract literal commands passed to script launch functions.

    Args:
        source: Non-shell interpreter source.
        launchers: Function names that execute their command argument.

    Returns:
        Command strings executed by recognised launch calls.
    """
    commands: list[str] = []
    index = 0
    while index < len(source):
        char = source[index]
        if char == "\\" and index + 1 < len(source):
            index += 2
            continue
        if char in "\"'":
            quote = char
            index += 1
            while index < len(source):
                if source[index] == "\\" and index + 1 < len(source):
                    index += 2
                    continue
                if source[index] == quote:
                    index += 1
                    break
                index += 1
            continue
        if char == "`":
            body, end = _backtick_substitution(source, index)
            index = end if body is not None else index + 1
            continue
        if char == "#":
            newline = source.find("\n", index)
            index = len(source) if newline < 0 else newline + 1
            continue
        if char.isalpha() or char == "_":
            start = index
            index += 1
            while index < len(source) and (source[index].isalnum() or source[index] == "_"):
                index += 1
            word = source[start:index]
            previous = source[start - 1] if start > 0 else ""
            if word in launchers and (not previous or previous not in "$>:.\\"):
                parsed = _script_call_arguments(source, index)
                if parsed is not None:
                    arguments, _ = parsed
                    command = _literal_command_from_arguments(arguments)
                    if command is not None:
                        commands.append(command)
            continue
        index += 1
    return commands


def _script_source_executes_path(
    language: str,
    source: str,
    dest: str,
    *,
    is_dir: bool,
    depth: int,
) -> bool:
    """Analyse Perl/Ruby/PHP source for backticks and launch calls.

    Args:
        language: Canonical interpreter name.
        source: Command-string source.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.
        depth: Current nesting depth for command-string analysis.

    Returns:
        True when the source executes the downloaded artifact.
    """
    for body in _backtick_command_bodies(source):
        if _command_executes_path(body, dest, dest_is_dir=is_dir, depth=depth):
            return True
    launchers = _SCRIPT_CALL_LAUNCHERS.get(language, frozenset())
    if not launchers:
        return False
    for command in _scan_script_launch_commands(source, launchers):
        if _command_executes_path(command, dest, dest_is_dir=is_dir, depth=depth):
            return True
    return False


def _interpreter_command_string_executes_path(
    name: str,
    source: str,
    dest: str,
    *,
    is_dir: bool,
    depth: int,
) -> bool:
    """Analyse an interpreter command-string operand in its own language.

    Shell-like interpreters and PowerShell are parsed as shell commands.
    Python uses AST launch-call analysis. Perl, Ruby and PHP use backtick
    and literal launch-call analysis. Other non-shell languages are not
    parsed as shell words.

    Args:
        name: Canonical interpreter name.
        source: Command-string operand.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.
        depth: Current nesting depth for command-string analysis.

    Returns:
        True when the command string executes the downloaded artifact.
    """
    if name in _SHELL_LIKE_INTERPRETERS:
        return _command_executes_path(source, dest, dest_is_dir=is_dir, depth=depth)
    if name in {"python", "python2", "python3"}:
        return _python_source_executes_path(source, dest, is_dir=is_dir, depth=depth)
    if name in _BACKTICK_INTERPRETERS:
        return _script_source_executes_path(name, source, dest, is_dir=is_dir, depth=depth)
    return False


def _producer_positionals(words: list[str]) -> list[str]:
    """Return non-option positional words for a pipeline producer.

    Args:
        words: Producer operand words, excluding the command word.

    Returns:
        Positional operands in source order.
    """
    positionals: list[str] = []
    options_done = False
    for word in words:
        if not options_done and word == "--":
            options_done = True
            continue
        if not options_done and word.startswith("-") and word != "-":
            continue
        positionals.append(word)
    return positionals


def _producer_executes_path(words: list[str], dest: str, *, is_dir: bool) -> bool:
    r"""Return whether a pipeline producer outputs *dest* as a command line.

    File-content producers such as ``cat`` emit the file itself. Operand
    printers such as ``echo``, ``printf`` and ``ls`` only run the artifact
    when the path is the first printed command word, not an argument placed
    after other text (``printf 'echo %s\\n' /tmp/run.sh | sh``).

    Args:
        words: Words of the pipeline producer segment.
        dest: Normalized destination path.
        is_dir: Whether the destination names a directory.

    Returns:
        True when the producer's piped output executes the downloaded path.
    """
    scan = _scan_command(words)
    if scan.index is None:
        return False
    command_name = posixpath.basename(words[scan.index])
    if command_name not in _FILE_CONTENT_PRODUCERS and command_name not in _OPERAND_PRINTING_PRODUCERS:
        return False
    redirection_operands = _redirection_operand_indexes(words)
    operands = [
        word
        for index, word in enumerate(words)
        if index > scan.index and index not in redirection_operands and not _REDIRECTION_OPERATOR.match(word)
    ]
    if command_name in _FILE_CONTENT_PRODUCERS:
        return any(_token_references_path(word, dest, is_dir=is_dir) for word in operands)
    positionals = _producer_positionals(operands)
    if not positionals:
        return False
    if command_name in {"echo", "ls"}:
        return _token_references_path(positionals[0], dest, is_dir=is_dir)
    # printf: a literal format naming the path, or a format that starts with
    # a conversion whose first argument is the path.
    if _token_references_path(positionals[0], dest, is_dir=is_dir):
        return True
    if not positionals[0].startswith("%") or positionals[0].startswith("%%"):
        return False
    return len(positionals) > 1 and _token_references_path(positionals[1], dest, is_dir=is_dir)


def _option_template_unknown(value: object) -> bool:
    """Return whether a raw option value still contains a Jinja template.

    Args:
        value: Raw option value from ``module_options``.

    Returns:
        True when the value is a string with unrendered Jinja syntax.
    """
    return isinstance(value, str) and ("{{" in value or "{%" in value or "{#" in value)


def _option_truthy(value: object) -> bool:
    """Return whether a module option is truthy in Ansible's sense.

    Args:
        value: Raw option value from ``module_options``.

    Returns:
        True for booleans, ``1``/nonzero integers, and the usual YAML/Ansible
        truthy strings.
    """
    if value is True or value == 1:
        return True
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    return False


def _command_text(command: str | list[str]) -> str:
    """Render a command for display.

    Args:
        command: Command string, or command words from a list-valued ``argv``.

    Returns:
        The command as a single string.
    """
    return command if isinstance(command, str) else " ".join(command)


def _command_executes_path(
    command: str | list[str],
    dest: str,
    *,
    dest_is_dir: bool = False,
    depth: int = 0,
) -> bool:
    """Return True when ``command`` executes ``dest``.

    A plain substring check is not enough: a download of ``/tmp/x.sh`` must
    not be attributed to the execution of ``/tmp/x.sh.bak``.  Words are
    compared after path normalization, and only words in an execution
    position count, so ``cat /tmp/x.sh`` is not execution.  Directory
    destinations match a file inside them, never the directory itself.

    Args:
        command: Command string executed by the task, or command words from
            a list-valued ``argv``.
        dest: Destination path of a preceding download.
        dest_is_dir: Whether the inbound module treats ``dest`` as a directory.
        depth: Current nesting depth for quoted command strings.

    Returns:
        True when the destination is executed as a distinct path.
    """
    dest_path = _normalized_path(dest)
    if not dest_path:
        return False
    is_dir = dest_is_dir or dest.endswith(("/", "\\"))
    segments = [_Segment(list(command))] if isinstance(command, list) else _command_segments(command)
    for segment_index, segment in enumerate(segments):
        words = segment.words
        scan = _scan_command(words)
        command_index = scan.index
        if depth < _MAX_NESTING:
            for split_command in scan.split_commands:
                if _command_executes_path(split_command, dest, dest_is_dir=dest_is_dir, depth=depth + 1):
                    return True
        if command_index is None:
            continue
        command_name = posixpath.basename(words[command_index])
        if command_name == "eval":
            # ``eval`` assembles all of its arguments into one command.
            if depth < _MAX_NESTING:
                assembled = " ".join(words[command_index + 1 :])
                if assembled and _command_executes_path(
                    assembled,
                    dest_path,
                    dest_is_dir=is_dir,
                    depth=depth + 1,
                ):
                    return True
            continue
        if depth < _MAX_NESTING:
            if _is_interpreter(words[command_index]):
                operand_index = _interpreter_command_string_index(words, command_index)
                if operand_index is not None and _interpreter_command_string_executes_path(
                    _interpreter_name(words[command_index]),
                    words[operand_index],
                    dest_path,
                    is_dir=is_dir,
                    depth=depth + 1,
                ):
                    return True
            for launcher_command in _launcher_command_strings(words, command_index):
                if _command_executes_path(
                    launcher_command,
                    dest_path,
                    dest_is_dir=is_dir,
                    depth=depth + 1,
                ):
                    return True
        if command_name == "find" and depth < _MAX_NESTING:
            for vector in _find_exec_vectors(words, command_index):
                if _command_executes_path(
                    vector,
                    dest_path,
                    dest_is_dir=is_dir,
                    depth=depth + 1,
                ):
                    return True
        if (
            segment_index + 1 < len(segments)
            and segments[segment_index + 1].piped
            and _is_stdin_script_interpreter(segments[segment_index + 1].words)
            and _producer_executes_path(words, dest_path, is_dir=is_dir)
        ):
            return True
        wrapper_paths = frozenset(scan.wrapper_paths)
        for index, word in enumerate(words):
            if _token_references_path(word, dest_path, is_dir=is_dir) and _token_is_executed(
                words, index, command_index, wrapper_paths=wrapper_paths
            ):
                return True
    return False


@dataclass
class DownloadExecGraphRule(GraphRule):
    """Flag tasks that execute an artifact downloaded by a preceding task.

    Walks preceding task descendants of the enclosing play to find
    inbound-transfer modules.  If the inbound task's ``dest`` path is the
    artifact executed by the current task's command, it is flagged as a
    download-then-execute pattern.  The source URL may be literal or
    templated: executing downloaded content is the risk, not how the URL
    was written.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
        precedence: Evaluation order (after single-task R-rules).
    """

    rule_id: str = "R103"
    description: str = "A downloaded file is executed"
    enabled: bool = True
    name: str = "Download & Exec"
    version: str = "v0.0.1"
    severity: Severity = Severity.HIGH
    tags: tuple[str, ...] = (Tag.NETWORK, Tag.COMMAND)
    precedence: int = 11

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match task/handler nodes that use a command-execution module.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True when the node's module has a ``cmd_exec`` risk profile.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type not in _TASK_TYPES:
            return False
        profile = get_risk_profile(node.module)
        return profile is not None and profile.risk_type == "cmd_exec"

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Check for a preceding inbound transfer whose dest is executed.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult, or None if node is missing.
        """
        node = graph.get_node(node_id)
        if node is None:
            return None

        cmd_profile = get_risk_profile(node.module)
        if cmd_profile is None:
            return None

        mo = node.module_options
        if not isinstance(mo, dict):
            mo = {}

        cmd = resolve_field(mo, cmd_profile, "cmd", keep_list=True)
        if not cmd:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        parent_play = _find_enclosing_play(graph, node_id)
        if parent_play is None:
            return GraphRuleResult(
                verdict=False,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        detail: YAMLDict = {"command": redact_urls_in_text(_command_text(cmd))}

        preceding = _preceding_tasks(graph, parent_play.node_id, node)
        for task_node in preceding:
            sib_profile = get_risk_profile(task_node.module)
            if sib_profile is None or sib_profile.risk_type != "inbound":
                continue

            sib_mo = task_node.module_options
            if not isinstance(sib_mo, dict):
                continue

            # ``unarchive`` copies a controller-local archive unless
            # ``remote_src`` is truthy; only then is the destination downloaded.
            # An unrendered template is unknown, not false, so keep it eligible.
            remote_src = sib_mo.get("remote_src")
            if (
                task_node.module in _UNARCHIVE_MODULES
                and not _option_template_unknown(remote_src)
                and not _option_truthy(remote_src)
            ):
                continue

            sib_dest = resolve_field(sib_mo, sib_profile, "dest")
            if not sib_dest or not _command_executes_path(cmd, sib_dest, dest_is_dir=sib_profile.dest_is_dir):
                continue

            sib_src = resolve_field(sib_mo, sib_profile, "src")
            if sib_src:
                detail["src"] = redact_urls_in_text(sib_src)
            detail["executed_file"] = redact_urls_in_text(sib_dest)
            return GraphRuleResult(
                verdict=True,
                detail=detail,
                node_id=node_id,
                file=(node.file_path, node.line_start),
            )

        return GraphRuleResult(
            verdict=False,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )


def _preceding_tasks(graph: ContentGraph, play_id: str, current: ContentNode) -> list[ContentNode]:
    """Collect all task/handler descendants of *play_id* that precede *current*.

    Walks the full descendant tree so tasks inside ``block:`` scopes are
    included, not just direct children.

    Args:
        graph: The content graph.
        play_id: Node ID of the enclosing play.
        current: The current command-execution node.

    Returns:
        Task/handler nodes with ``line_start`` < ``current.line_start``.
    """
    result: list[ContentNode] = []
    for desc_id in graph.descendants(play_id):
        desc = graph.get_node(desc_id)
        if desc is None or desc.node_type not in _TASK_TYPES:
            continue
        if desc.line_start >= current.line_start:
            continue
        result.append(desc)
    return result


def _find_enclosing_play(graph: ContentGraph, node_id: str) -> ContentNode | None:
    """Walk ancestors to find the nearest PLAY node.

    Args:
        graph: The content graph.
        node_id: Starting node.

    Returns:
        The enclosing play ``ContentNode``, or ``None``.
    """
    for ancestor in graph.ancestors(node_id):
        if ancestor.node_type == NodeType.PLAY:
            return ancestor
    return None
