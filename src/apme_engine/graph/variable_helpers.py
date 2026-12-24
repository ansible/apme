"""Shared Jinja variable-extraction and sensitivity helpers for graph rules.

Root-level Jinja reference extraction (``collect_timed_strings``, ``extract_jinja_refs``,
``extract_bare_refs``) is used by L039 and R402.  L110 keeps a local
path-aware extractor (``_extract_jinja_vars``) because it must match dotted
paths such as ``vault.db_password``; the shared extractors intentionally return
root identifiers only.

``no_log_true_in_scope`` is shared by L110 and R404.  Sensitivity name/value
checks (``var_looks_sensitive``, ``value_looks_sensitive``) live in
``apme_engine.graph.sensitivity`` and are imported directly by L110/R404.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from apme_engine.graph.content_graph import (
    ContentGraph,
    NodeType,
)
from apme_engine.graph.sensitivity import var_looks_sensitive

try:
    from jinja2 import Environment as _JinjaEnvironment  # type: ignore[import-not-found]
    from jinja2 import nodes as _jinja_nodes
    from jinja2.exceptions import TemplateSyntaxError as _JinjaTemplateSyntaxError  # type: ignore[import-not-found]

    _JINJA_ENV = _JinjaEnvironment()
except ImportError:  # pragma: no cover - jinja2 ships with ansible-core
    _JINJA_ENV = None
    _jinja_nodes = None
    _JinjaTemplateSyntaxError = None

TASK_TYPES: frozenset[NodeType] = frozenset({NodeType.TASK, NodeType.HANDLER})

_JINJA_VAR_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_JINJA_DOTTED_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)")
_JINJA_ATTR_RE = re.compile(r"\[['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]")
_DOTTED_PATH_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)+)\b")
_BARE_BRACKET_PATH_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*\[['\"]([a-zA-Z_][a-zA-Z0-9_]*)['\"]\]")
_BARE_IDENT_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\b")

_JINJA_BUILTINS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "in",
        "is",
        "if",
        "else",
        "elif",
        "for",
        "import",
        "as",
        "with",
        "bool",
        "true",
        "false",
        "True",
        "False",
        "none",
        "None",
        "null",
        "Null",
        "int",
        "float",
        "string",
        "list",
        "dict",
        "length",
        "lower",
        "upper",
        "default",
        "defined",
        "undefined",
        "sameas",
        "mapping",
        "iterable",
        "sequence",
        "number",
        "match",
        "search",
        "regex",
        "select",
        "reject",
        "map",
        "sort",
        "join",
        "first",
        "last",
        "min",
        "max",
        "abs",
        "round",
        "trim",
        "replace",
        "split",
        "unique",
        "flatten",
        "combine",
        "mandatory",
        "ternary",
        "from_json",
        "from_yaml",
        "to_json",
        "to_yaml",
        "to_nice_json",
        "to_nice_yaml",
        "to_datetime",
        "to_uuid",
        "b64encode",
        "b64decode",
        "hash",
        "type_debug",
        "ipaddr",
        "ipv4",
        "ipv6",
        "basename",
        "dirname",
        "realpath",
        "relpath",
        "expanduser",
        "expandvars",
        "fileglob",
        "splitext",
        "win_basename",
        "win_dirname",
        "win_splitdrive",
        "regex_replace",
        "regex_search",
        "regex_findall",
        "regex_escape",
        "password_hash",
        "comment",
        "subelements",
        "product",
        "zip",
        "zip_longest",
        "json_query",
        "items2dict",
        "dict2items",
        "groupby",
        "selectattr",
        "rejectattr",
        "extract",
        "symmetric_difference",
        "difference",
        "intersect",
        "union",
        "community",
        "succeeded",
        "failed",
        "changed",
        "skipped",
        "success",
        "failure",
        "unreachable",
        "human_readable",
        "human_to_bytes",
        "shuffle",
        "log",
        "pow",
        "root",
        "urlsplit",
        "urlencode",
        "ansible_native",
        "checksum",
        "strftime",
        "wordcount",
        "xmlattr",
        "namespace",
        "range",
        "lipsum",
        "cycler",
        "joiner",
        "recursive",
        "caller",
        "varargs",
        "kwargs",
    }
)

_QUOTED_STRING_RE = re.compile(r"""(?:'[^']*'|"[^"]*")""")
_DOTTED_ATTR_RE = re.compile(r"\.([a-zA-Z_][a-zA-Z0-9_]*)")
_PIPE_FILTER_RE = re.compile(r"\|\s*([a-zA-Z_][a-zA-Z0-9_]*)")
_KEYWORD_ARG_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*=(?!=)")
_STATEMENT_KEYWORD_RE = re.compile(r"^\s*-?\s*([a-zA-Z_][a-zA-Z0-9_]*)")
_FOR_IN_RE = re.compile(r"\bin\b")
_IMPORT_AS_RE = re.compile(r"\bas\b")
_FROM_IMPORT_RE = re.compile(r"\bimport\b")
_WITH_TARGET_RE = re.compile(r"(?:^|,)\s*[a-zA-Z_][a-zA-Z0-9_]*\s*=")
_INCLUDE_MODIFIER_RE = re.compile(r"\b(?:ignore\s+missing|with(?:out)?\s+context)\b")
_MACRO_SIGNATURE_RE = re.compile(r"\s*[a-zA-Z_][a-zA-Z0-9_]*\s*\((.*)\)\s*$", re.DOTALL)
_CALL_TARGET_RE = re.compile(r"\s*\(([^)]*)\)")
_JINJA_OPENER_RE = re.compile(r"\{[{%#]")

# Jinja tags that open a new name scope.  Names bound inside the scope are not
# visible after its closing tag, so the extractor restores the outer bindings.
_SCOPE_OPENERS: frozenset[str] = frozenset({"for", "with", "macro", "call", "filter", "block"})
_SCOPE_CLOSERS: frozenset[str] = frozenset({"endfor", "endwith", "endmacro", "endcall", "endfilter", "endblock"})
_SCOPE_CLOSER_TO_OPENER: dict[str, str] = {
    "endfor": "for",
    "endwith": "with",
    "endmacro": "macro",
    "endcall": "call",
    "endfilter": "filter",
    "endblock": "block",
}


def _split_top_level(text: str) -> list[str]:
    """Split on top-level commas, ignoring commas inside brackets.

    Args:
        text: Comma-separated text, possibly containing bracketed groups.

    Returns:
        The comma-separated parts with surrounding whitespace preserved.
    """
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(depth - 1, 0)
        if char == "," and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


def _find_jinja_close(text: str, start: int, close: str) -> int:
    """Find a Jinja closing delimiter outside quoted strings and nested braces.

    Args:
        text: Template text being scanned.
        start: Index just after the opening delimiter.
        close: Closing delimiter to find (``}}`` or ``%}``).

    Returns:
        Index of the closing delimiter, or ``-1`` when it is missing.
    """
    quote: str | None = None
    brace_depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in {"'", '"'}:
            quote = char
            index += 1
            continue
        if brace_depth == 0 and text.startswith(close, index):
            return index
        if char == "{":
            brace_depth += 1
        elif char == "}" and brace_depth > 0:
            brace_depth -= 1
        index += 1
    return -1


def _iter_jinja_tokens(text: str) -> Iterator[tuple[str, str]]:
    """Yield Jinja tokens as ``(kind, body)`` pairs.

    ``kind`` is ``expression`` for ``{{ ... }}`` or ``statement`` for
    ``{% ... %}``.  Closing delimiters inside quoted strings or nested
    mapping braces do not end a token, so ``{{ "}}" ~ play_hosts }}`` and
    ``{{ {'a': {}} | combine({'b': play_hosts}) }}`` stay whole, and
    ``{# ... #}`` comments are skipped entirely.

    Args:
        text: Template text that may contain Jinja tokens.

    Yields:
        tuple[str, str]: Token kind and the body between its delimiters.
    """
    position = 0
    while position < len(text):
        match = _JINJA_OPENER_RE.search(text, position)
        if match is None:
            return
        opener = match.group(0)
        if opener == "{{":
            closer, kind = "}}", "expression"
        elif opener == "{%":
            closer, kind = "%}", "statement"
        else:
            closer, kind = "#}", "comment"
        body_start = match.start() + len(opener)
        end = text.find(closer, body_start) if kind == "comment" else _find_jinja_close(text, body_start, closer)
        if kind != "comment":
            yield kind, text[body_start:] if end == -1 else text[body_start:end]
        if end == -1:
            return
        position = end + len(closer)


def _target_names(text: str) -> set[str]:
    """Return identifiers bound by a Jinja loop or assignment target list.

    Args:
        text: Target text such as ``host`` or ``a, b``.

    Returns:
        Bound identifier names, excluding Jinja keywords.
    """
    return {name for name in _BARE_IDENT_RE.findall(text) if name not in _JINJA_BUILTINS}


def _imported_names(text: str) -> set[str]:
    """Return names bound by a Jinja ``from ... import`` tail.

    Each imported item binds its alias when one is given
    (``name as alias``) and its original name otherwise.

    Args:
        text: Import tail such as ``play_hosts as hosts, other``.

    Returns:
        Bound identifier names.
    """
    names: set[str] = set()
    for item in _split_top_level(text.strip().strip("()")):
        name = _IMPORT_AS_RE.split(item)[-1].strip()
        if _BARE_IDENT_RE.fullmatch(name):
            names.add(name)
    return names


def _statement_effects(body: str) -> tuple[list[str], set[str], list[str], set[str]]:
    """Split a Jinja ``{% ... %}`` statement into reads and bound names.

    Jinja statements mix control keywords, loop/assignment targets, and
    expressions. Only the expression part can read variables, so the tag
    keyword and any bound targets are separated from it. Tags with no
    expression (``else``, ``endif``, ``endfor``, ``raw``, ...) produce no
    reads.

    Args:
        body: Statement body between ``{%`` and ``%}``.

    Returns:
        Tuple of (expressions read before binding, names bound by the
        statement, expressions read after binding, names retained after the
        statement's scope closes). A loop's filter clause reads after its
        target is bound, while its iterable reads before. A macro name stays
        bound in the enclosing scope even though its parameters do not.
    """
    match = _STATEMENT_KEYWORD_RE.match(body)
    if match is None:
        return [], set(), [], set()
    keyword = match.group(1)
    rest = body[match.end() :].strip()
    if rest.endswith("-"):
        rest = rest[:-1].strip()
    if keyword in {"if", "elif", "do", "extends"}:
        return [rest], set(), [], set()
    if keyword in {"include", "import", "from"}:
        rest = _INCLUDE_MODIFIER_RE.sub(" ", rest).strip()
        if keyword == "include":
            return [rest], set(), [], set()
        if keyword == "import":
            as_match = _IMPORT_AS_RE.search(rest)
            if as_match is None:
                return [rest], set(), [], set()
            return [rest[: as_match.start()]], _target_names(rest[as_match.end() :]), [], set()
        import_match = _FROM_IMPORT_RE.search(rest)
        if import_match is None:
            return [rest], set(), [], set()
        return [rest[: import_match.start()]], _imported_names(rest[import_match.end() :]), [], set()
    if keyword == "for":
        in_match = _FOR_IN_RE.search(rest)
        if in_match is None:
            return [], _target_names(rest), [], set()
        targets = _target_names(rest[: in_match.start()])
        tail = rest[in_match.end() :].strip()
        filter_match = re.search(r"\sif\s", tail)
        if filter_match is None:
            return [tail], targets, [], set()
        return [tail[: filter_match.start()]], targets, [tail[filter_match.end() :]], set()
    if keyword == "set":
        target, sep, expression = rest.partition("=")
        if not sep:
            return [], set(), [], set()
        target = target.strip()
        if "." in target:
            # ``set ns.attr = ...`` reads the existing root object.
            return [target.split(".", 1)[0], expression], set(), [], set()
        return [expression], _target_names(target), [], set()
    if keyword == "with":
        targets = {m.group(1) for m in re.finditer(r"(?:^|,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*=", rest)}
        return [_WITH_TARGET_RE.sub(" ", rest)], targets, [], set()
    if keyword == "macro":
        signature = _MACRO_SIGNATURE_RE.match(rest)
        if signature is None:
            return [], _target_names(rest), [], set()
        params = _split_top_level(signature.group(1))
        defaults = [part.split("=", 1)[1] for part in params if "=" in part]
        targets = {part.split("=", 1)[0].strip() for part in params if part.split("=", 1)[0].strip()}
        macro_name = rest.split("(", 1)[0].strip()
        retained: set[str] = set()
        if macro_name:
            targets.add(macro_name)
            retained.add(macro_name)
        return defaults, targets, [], retained
    if keyword == "call":
        target_match = _CALL_TARGET_RE.match(rest)
        if target_match is None:
            return [rest], set(), [], set()
        return [rest[target_match.end() :]], _target_names(target_match.group(1)), [], set()
    return [], set(), [], set()


def extract_jinja_refs(texts: list[str]) -> set[str]:
    """Extract variable identifiers from Jinja expressions and statements.

    Parses each complete ``{{ ... }}`` body with the same bare-expression
    extractor used for ``when`` / ``changed_when`` so filter arguments
    (for example ``default(fallback)``) and multiline expressions are
    included. ``{% ... %}`` statement bodies contribute references from
    their expression part only, so loop and assignment targets are not
    reported as reads. Tokens are walked in order and names bound by an
    earlier statement in the same text are not re-reported; reads before
    the binding still are. Bindings are scoped to their Jinja block, so a
    loop or macro target does not hide reads after its closing tag, and a
    conditional assignment only hides later reads when every branch binds
    the name. Closing delimiters inside quoted strings or nested mapping
    braces do not truncate an expression.

    Args:
        texts: Strings that may contain Jinja expressions or statements.

    Returns:
        Set of variable names referenced in the Jinja expressions.
    """
    refs: set[str] = set()
    for text in texts:
        bound: set[str] = set()
        scopes: list[tuple[set[str], set[str]]] = []
        if_frames: list[tuple[set[str], set[str] | None, bool]] = []
        block_stack: list[str] = []
        for kind, token in _iter_jinja_tokens(text):
            if kind == "expression":
                refs.update(extract_bare_refs([token]) - bound)
                continue
            keyword_match = _STATEMENT_KEYWORD_RE.match(token)
            keyword = keyword_match.group(1) if keyword_match is not None else ""
            before, targets, after, retained = _statement_effects(token)
            if keyword == "if":
                for read in before:
                    refs.update(extract_bare_refs([read]) - bound)
                if_frames.append((bound.copy(), None, False))
                block_stack.append("if")
                continue
            if keyword in {"elif", "else"} and block_stack and block_stack[-1] == "if":
                entry, merged, has_else = if_frames[-1]
                merged = bound if merged is None else merged & bound
                bound = entry.copy()
                if keyword == "elif":
                    for read in before:
                        refs.update(extract_bare_refs([read]) - bound)
                    if_frames[-1] = (entry, merged, has_else)
                else:
                    if_frames[-1] = (entry, merged, True)
                continue
            if keyword == "endif" and block_stack and block_stack[-1] == "if":
                block_stack.pop()
                entry, merged, has_else = if_frames.pop()
                merged = bound if merged is None else merged & bound
                if not has_else:
                    merged &= entry
                bound = merged
                continue
            if keyword in _SCOPE_CLOSERS:
                if block_stack and block_stack[-1] == _SCOPE_CLOSER_TO_OPENER[keyword]:
                    block_stack.pop()
                    if scopes:
                        bound, retained = scopes.pop()
                        bound.update(retained)
                continue
            for read in before:
                refs.update(extract_bare_refs([read]) - bound)
            if keyword in _SCOPE_OPENERS:
                scopes.append((bound.copy(), retained))
                block_stack.append(keyword)
                bound.update(targets)
                if keyword == "for":
                    # ``loop`` is supplied only inside a loop body.
                    bound.add("loop")
            else:
                bound.update(targets)
            for read in after:
                refs.update(extract_bare_refs([read]) - bound)
    return refs


def extract_default_guarded_refs(
    templates: list[str],
    bare_expressions: list[str] | None = None,
) -> set[str]:
    """Return identifiers whose every reference is protected by a Jinja ``default`` filter.

    A reference is protected when it is the value consumed by a ``default``
    filter (``optional | default('fallback')``, also spelled ``d``) without an
    intermediate filter or operation evaluating it first.  Arguments of the
    filter are evaluated eagerly, so identifiers used there stay exposed.
    ``templates`` are parsed as full Jinja templates so statement-level uses
    (``{% if flag %}``, ``{% for x in items %}``) are classified alongside
    ``{{ ... }}`` expressions.  A template that cannot be parsed exposes every
    reference found by the legacy extractor.  ``bare_expressions`` (``when`` /
    ``changed_when``) are implicit Jinja, so text outside embedded ``{{ ... }}``
    blocks is classified too.

    Args:
        templates: Jinja template strings (``{{ ... }}`` and ``{% ... %}``).
        bare_expressions: Strings evaluated wholly as Jinja expressions.

    Returns:
        Names referenced at least once and never outside a ``default`` input.
    """
    if _JINJA_ENV is None or _jinja_nodes is None or _JinjaTemplateSyntaxError is None:
        return set()
    guarded: set[str] = set()
    exposed: set[str] = set()
    for text in templates:
        _collect_default_guarded_template_names(text, guarded, exposed)
    for text in bare_expressions or []:
        _collect_bare_default_guarded_names(text, guarded, exposed)
    return guarded - exposed


def _collect_default_guarded_template_names(text: str, guarded: set[str], exposed: set[str]) -> None:
    """Classify identifiers in one full Jinja template as guarded or exposed.

    Malformed templates cannot be proven guarded, so every reference found by
    the legacy ``{{ ... }}`` extractor is recorded as exposed.  This keeps a
    malformed statement or expression from being excused by another use of the
    same name under ``default``.

    Args:
        text: Jinja template text, including ``{% ... %}`` statements.
        guarded: Accumulator for identifiers seen only under a ``default`` input.
        exposed: Accumulator for identifiers seen outside one.
    """
    if not text or _JINJA_ENV is None or _jinja_nodes is None or _JinjaTemplateSyntaxError is None:
        return
    try:
        template = _JINJA_ENV.parse(text)
    except _JinjaTemplateSyntaxError:
        exposed.update(extract_jinja_refs([text]))
        return
    _walk_default_guarded_names(template, protected=False, guarded=guarded, exposed=exposed)


def _collect_bare_default_guarded_names(text: str, guarded: set[str], exposed: set[str]) -> None:
    """Classify one bare Jinja expression, including text around ``{{ }}`` blocks.

    Args:
        text: Implicit-Jinja expression (``when`` / ``changed_when``).
        guarded: Accumulator for identifiers seen only under a ``default`` input.
        exposed: Accumulator for identifiers seen outside one.
    """
    blocks = list(_JINJA_VAR_RE.finditer(text))
    if not blocks:
        _collect_default_guarded_names(text.strip(), guarded, exposed)
        return
    placeholders: set[str] = set()
    for match in blocks:
        _collect_default_guarded_names(match.group(1).strip(), guarded, exposed)
    parts: list[str] = []
    last = 0
    for index, match in enumerate(blocks):
        placeholder = f"_apme_template_block_{index}"
        placeholders.add(placeholder)
        parts.append(text[last : match.start()])
        parts.append(f" {placeholder} ")
        last = match.end()
    parts.append(text[last:])
    _collect_default_guarded_names("".join(parts).strip(), guarded, exposed)
    guarded.difference_update(placeholders)
    exposed.difference_update(placeholders)


def _collect_default_guarded_names(expression: str, guarded: set[str], exposed: set[str]) -> None:
    """Classify identifiers in one Jinja expression as guarded or exposed.

    Malformed expressions cannot be proven guarded, so the legacy extractor's
    references are recorded as exposed.

    Args:
        expression: Jinja expression without ``{{ }}`` delimiters.
        guarded: Accumulator for identifiers seen only under a ``default`` input.
        exposed: Accumulator for identifiers seen outside one.
    """
    if not expression or _JINJA_ENV is None or _jinja_nodes is None or _JinjaTemplateSyntaxError is None:
        return
    try:
        template = _JINJA_ENV.parse("{{ " + expression + " }}")
    except _JinjaTemplateSyntaxError:
        exposed.update(extract_bare_refs([expression]))
        return
    _walk_default_guarded_names(template, protected=False, guarded=guarded, exposed=exposed)


def _walk_default_guarded_names(
    node: object,
    *,
    protected: bool,
    guarded: set[str],
    exposed: set[str],
) -> None:
    """Walk a Jinja AST marking names reached directly through a ``default`` input.

    Only a name (or a nested ``default``) that reaches ``default`` without an
    intermediate filter or operation stays protected; anything evaluated first
    is exposed.

    Args:
        node: Current Jinja AST node.
        protected: Whether the node is the direct input of a ``default`` filter.
        guarded: Accumulator for protected identifiers.
        exposed: Accumulator for unprotected identifiers.
    """
    if _jinja_nodes is None:
        return
    if not isinstance(node, _jinja_nodes.Node):
        return
    if isinstance(node, _jinja_nodes.Filter) and node.name.split(".")[-1] in {"default", "d"}:
        _walk_default_guarded_names(node.node, protected=True, guarded=guarded, exposed=exposed)
        for arg in node.args:
            _walk_default_guarded_names(arg, protected=False, guarded=guarded, exposed=exposed)
        for kwarg in node.kwargs:
            _walk_default_guarded_names(kwarg.value, protected=False, guarded=guarded, exposed=exposed)
        if node.dyn_args is not None:
            _walk_default_guarded_names(node.dyn_args, protected=False, guarded=guarded, exposed=exposed)
        if node.dyn_kwargs is not None:
            _walk_default_guarded_names(node.dyn_kwargs, protected=False, guarded=guarded, exposed=exposed)
        return
    if isinstance(node, _jinja_nodes.Name):
        # Store/param targets (``{% set x = ... %}``, loop variables) bind a
        # name instead of reading it, so only load contexts are references.
        if getattr(node, "ctx", "load") == "load":
            (guarded if protected else exposed).add(node.name)
        return
    if isinstance(node, (_jinja_nodes.Getattr, _jinja_nodes.Getitem)):
        # Ansible's undefined value self-propagates through attribute and item
        # access, so the object side keeps an enclosing default's protection.
        _walk_default_guarded_names(node.node, protected=protected, guarded=guarded, exposed=exposed)
        if isinstance(node, _jinja_nodes.Getitem):
            _walk_default_guarded_names(node.arg, protected=False, guarded=guarded, exposed=exposed)
        return
    for child in node.iter_child_nodes():
        _walk_default_guarded_names(child, protected=False, guarded=guarded, exposed=exposed)


def sensitive_root_refs(texts: list[str]) -> set[str]:
    """Return root identifiers whose Jinja usage includes a sensitive path.

    Captures dotted access (``vault.db_password``) and bracket keys
    (``credentials['token']``) in addition to simple variable names.

    Args:
        texts: Strings that may contain ``{{ ... }}`` expressions.

    Returns:
        Root variable names that should be redacted in audit output.
    """
    roots: set[str] = set()
    for text in texts:
        for match in _JINJA_DOTTED_VAR_RE.finditer(text):
            path = match.group(1)
            if var_looks_sensitive(path):
                roots.add(path.split(".")[0].split("[")[0])
        for block_match in _JINJA_VAR_RE.finditer(text):
            block_content = block_match.group(1)
            for dotted_match in _DOTTED_PATH_RE.finditer(block_content):
                path = dotted_match.group(1)
                if var_looks_sensitive(path):
                    roots.add(path.split(".")[0].split("[")[0])
            for attr_match in _JINJA_ATTR_RE.finditer(block_content):
                if var_looks_sensitive(attr_match.group(1)):
                    root = block_content.split("|")[0].split(".")[0].split("[")[0].strip()
                    if root and root.isidentifier():
                        roots.add(root)
    return roots


def sensitive_roots_from_bare(texts: list[str]) -> set[str]:
    """Return root identifiers referenced via sensitive dotted/bare expressions.

    Args:
        texts: Bare Jinja expression strings (``when``, ``changed_when``, etc.).

    Returns:
        Root variable names that should be redacted in audit output.
    """
    roots: set[str] = set()
    for text in texts:
        for match in _DOTTED_PATH_RE.finditer(text):
            path = match.group(1)
            if var_looks_sensitive(path):
                roots.add(path.split(".")[0].split("[")[0])
        for match in _BARE_BRACKET_PATH_RE.finditer(text):
            root = match.group(1)
            key = match.group(2)
            if var_looks_sensitive(key) or var_looks_sensitive(f"{root}.{key}"):
                roots.add(root)
    return roots


def extract_bare_refs(texts: list[str]) -> set[str]:
    """Extract identifiers from bare Jinja expressions (no ``{{ }}``).

    Used for ``when``, ``changed_when``, ``failed_when`` which are
    implicitly Jinja — Ansible evaluates them as expressions without
    requiring ``{{ }}`` wrappers.

    Strips quoted strings, dotted attribute names, Jinja filter names
    (identifiers following ``|``), and keyword argument names (identifiers
    before ``=``) before extraction so that ``'RedHat'``, ``.rc``,
    ``| to_datetime``, and ``var=`` are not treated as variables. Attribute
    and filter spans are removed positionally, so ``item.play_hosts`` does
    not hide a standalone ``play_hosts`` read in the same expression.

    Args:
        texts: Bare expression strings.

    Returns:
        Set of identifier names minus Jinja builtins/operators.
    """
    refs: set[str] = set()
    for text in texts:
        stripped = _QUOTED_STRING_RE.sub("", text)
        stripped = _DOTTED_ATTR_RE.sub(" ", stripped)
        stripped = _PIPE_FILTER_RE.sub(" ", stripped)
        stripped = _KEYWORD_ARG_RE.sub(" ", stripped)
        for ident in _BARE_IDENT_RE.findall(stripped):
            if ident not in _JINJA_BUILTINS and not ident[0].isdigit():
                refs.add(ident)
    return refs


def when_strings(when_expr: str | list[str] | None) -> list[str]:
    """Normalize ``when_expr`` to non-empty string conditions.

    Args:
        when_expr: Raw when value from a content node.

    Returns:
        Stripped string conditions, skipping blanks and non-strings.
    """
    if when_expr is None:
        return []
    if isinstance(when_expr, str):
        s = when_expr.strip()
        return [s] if s else []
    return [x.strip() for x in when_expr if isinstance(x, str) and x.strip()]


def collect_timed_strings(
    node: object,
    *,
    include_loop: bool = True,
    include_task_variables: bool = True,
) -> tuple[list[str], list[str], list[str]]:
    """Gather string fields split by evaluation timing (pre-task vs post-task).

    Args:
        node: A ContentNode (duck-typed to avoid circular import in tests).
        include_loop: When False, skip ``loop`` expressions (L039 avoids
            flagging loop iteration sources as undefined uses).
        include_task_variables: When False, skip task-level ``variables``.

    Returns:
        Tuple of (pre_task_templates, pre_task_bare, post_task_bare).
        Pre-task fields are evaluated before the task result exists.
        ``changed_when`` and ``failed_when`` are post-task and may reference
        ``register``.
    """
    pre_templates: list[str] = []
    pre_bare: list[str] = []
    post_bare: list[str] = []

    when_expr = getattr(node, "when_expr", None)
    if when_expr:
        if isinstance(when_expr, list):
            pre_bare.extend(str(w) for w in when_expr)
        else:
            pre_bare.append(str(when_expr))

    name = getattr(node, "name", None)
    if isinstance(name, str):
        pre_templates.append(name)

    mo = getattr(node, "module_options", None)
    if isinstance(mo, dict):
        _collect_dict_strings(mo, pre_templates)

    for attr in ("changed_when", "failed_when"):
        val = getattr(node, attr, None)
        if isinstance(val, str):
            post_bare.append(val)
        elif isinstance(val, list):
            post_bare.extend(str(v) for v in val)

    env = getattr(node, "environment", None)
    if isinstance(env, dict):
        _collect_dict_strings(env, pre_templates)

    loop = getattr(node, "loop", None)
    if include_loop:
        if isinstance(loop, str):
            pre_templates.append(loop)
        elif isinstance(loop, list):
            pre_templates.extend(str(item) for item in loop)

    variables = getattr(node, "variables", None)
    if include_task_variables and isinstance(variables, dict):
        _collect_dict_strings(variables, pre_templates)

    return pre_templates, pre_bare, post_bare


def _collect_value_strings(v: object, out: list[str]) -> None:
    """Recursively collect string leaves from a nested mapping or sequence.

    Args:
        v: Value that may contain strings, mappings, or lists.
        out: Accumulator list for discovered strings.
    """
    if isinstance(v, str):
        out.append(v)
    elif isinstance(v, dict):
        _collect_dict_strings(v, out)
    elif isinstance(v, list):
        for item in v:
            _collect_value_strings(item, out)


def _collect_dict_strings(d: dict[str, object], out: list[str]) -> None:
    """Recursively collect string values from a nested dict.

    Args:
        d: Dictionary to traverse.
        out: Accumulator list for discovered strings.
    """
    for v in d.values():
        _collect_value_strings(v, out)


def _sorted_positional_parent_ids(graph: ContentGraph, node_id: str) -> list[str]:
    """Return sorted positional parent node IDs for ``node_id``.

    Args:
        graph: ContentGraph for the scan.
        node_id: Node whose incoming positional edges are collected.

    Returns:
        Parent node IDs sorted lexicographically.
    """
    return sorted(
        src
        for src, _, data in graph.g.in_edges(node_id, data=True)
        if graph.is_positional_edge(src, node_id, data.get("edge_type"))
    )


def enclosing_play_ids(graph: ContentGraph, node_id: str) -> list[str]:
    """Return enclosing PLAY node IDs via positional edges, sorted.

    Follows CONTAINS, INCLUDE, and IMPORT edges upward, so shared task
    files included from multiple plays report every enclosing play
    (unlike ``ancestors()``, which is CONTAINS-only).

    Args:
        graph: ContentGraph for the scan.
        node_id: Task or handler node id.

    Returns:
        Sorted enclosing play node IDs (empty when the node sits outside
        any play, e.g. orphan task files scanned standalone).
    """
    result: list[str] = []
    for ancestor_id in graph.positional_ancestor_ids(node_id):
        ancestor = graph.get_node(ancestor_id)
        if ancestor is not None and ancestor.node_type == NodeType.PLAY:
            result.append(ancestor_id)
    return sorted(result)


def _no_log_play_scoped_paths(
    graph: ContentGraph,
    node_id: str,
    play_scope: set[str],
    *,
    require_all: bool,
) -> bool:
    """Walk in-scope ancestor paths with one body, quantified by ``require_all``.

    Shared implementation behind :func:`_no_log_any_play_scoped_path`
    (``require_all=False``: redaction, where hiding on any protected path is
    safe) and :func:`_no_log_all_play_scoped_paths` (``require_all=True``:
    suppression, where execution via any unprotected path still leaks).

    Protection results are memoized by node ID within the current play scope
    so diamond include graphs do not enumerate exponentially many paths.
    Cycle detection uses a separate in-progress set, not the result cache.

    Args:
        graph: ContentGraph for the scan.
        node_id: Task or handler node id.
        play_scope: Precomputed play-scoped node IDs.
        require_all: True requires every in-scope path protected (L110);
            False accepts any protected path (R402 redaction).

    Returns:
        True when the in-scope ancestor paths resolve ``no_log`` to true
        under the ``require_all`` quantifier.
    """
    quant = all if require_all else any
    cache: dict[str, bool] = {}
    in_progress: set[str] = set()

    def evaluate(current_id: str) -> bool:
        if current_id in cache:
            return cache[current_id]
        if current_id in in_progress:
            return False

        node = graph.get_node(current_id)
        if node is None:
            cache[current_id] = False
            return False
        if node.no_log is False:
            cache[current_id] = False
            return False
        if node.no_log is True:
            cache[current_id] = True
            return True

        scoped_parents = [parent for parent in _sorted_positional_parent_ids(graph, current_id) if parent in play_scope]
        if not scoped_parents:
            cache[current_id] = False
            return False

        in_progress.add(current_id)
        try:
            result = quant(evaluate(parent) for parent in scoped_parents)
        finally:
            in_progress.discard(current_id)
        cache[current_id] = result
        return result

    scoped_parents = [parent for parent in _sorted_positional_parent_ids(graph, node_id) if parent in play_scope]
    if not scoped_parents:
        return False
    return quant(evaluate(parent) for parent in scoped_parents)


def _no_log_any_play_scoped_path(graph: ContentGraph, node_id: str, play_scope: set[str]) -> bool:
    """Return True when any ancestor path within ``play_scope`` has effective no_log.

    Shared included tasks can have multiple include parents within one play.
    Redact when any in-scope path inherits ``no_log: true``.

    Args:
        graph: ContentGraph for the scan.
        node_id: Task or handler node id.
        play_scope: Precomputed play-scoped node IDs.

    Returns:
        True when any in-scope ancestor path resolves ``no_log`` to true.
    """
    return _no_log_play_scoped_paths(graph, node_id, play_scope, require_all=False)


def _no_log_all_play_scoped_paths(graph: ContentGraph, node_id: str, play_scope: set[str]) -> bool:
    """Return True when every ancestor path within ``play_scope`` is protected.

    Unlike :func:`_no_log_any_play_scoped_path` (suitable for redaction,
    where hiding on any protected path is safe), protection claims for
    suppression (L110) require ALL in-scope execution paths to inherit
    ``no_log: true`` — execution via any unprotected path still leaks.
    An explicit ``no_log: false`` anywhere on a path unprotects it, and a
    path reaching the scope edge without an explicit ``true`` is unprotected.

    Args:
        graph: ContentGraph for the scan.
        node_id: Task or handler node id.
        play_scope: Precomputed play-scoped node IDs.

    Returns:
        True when all in-scope ancestor paths resolve ``no_log`` to true.
    """
    return _no_log_play_scoped_paths(graph, node_id, play_scope, require_all=True)


def no_log_true_in_scope(
    graph: ContentGraph,
    node_id: str,
    *,
    play_context_id: str | None = None,
    play_scope: set[str] | None = None,
    require_all_paths: bool = False,
) -> bool:
    """Return True if no_log is effectively True at this node.

    Ansible allows more-specific scopes to override inherited keywords. A task
    with no_log: false can opt out of a block/play with no_log: true. We walk
    the chain from the task outward (closest to farthest) and return on the
    first explicit no_log setting.

    When ``play_context_id`` is set, only positional ancestors within that play
    are considered. By default ``no_log`` is true when any in-scope path
    inherits it (safe for redaction: R402). Pass ``require_all_paths=True``
    when claiming protection for suppression (L110): execution via any
    unprotected path still leaks, so every in-scope path must inherit it.
    Without a play context, all positional ancestor paths in the graph are
    considered with the same any/all semantics.

    Args:
        graph: ContentGraph for the scan.
        node_id: Task or handler node id.
        play_context_id: Optional play node id used to resolve ``no_log`` for
            shared included task files reached from multiple plays.
        play_scope: Optional precomputed play scope for ``play_context_id``.
        require_all_paths: Require all in-scope paths protected (L110).

    Returns:
        True when no_log is effectively true at this scope.
    """
    node = graph.get_node(node_id)
    if node is None:
        return False
    if node.no_log is False:
        return False
    if node.no_log is True:
        return True
    if play_context_id is not None:
        scope = play_scope if play_scope is not None else graph.play_scoped_node_ids(play_context_id)
        if require_all_paths:
            return _no_log_all_play_scoped_paths(graph, node_id, scope)
        return _no_log_any_play_scoped_path(graph, node_id, scope)
    scope = graph.positional_ancestor_ids(node_id)
    if require_all_paths:
        return _no_log_all_play_scoped_paths(graph, node_id, scope)
    return _no_log_any_play_scoped_path(graph, node_id, scope)
