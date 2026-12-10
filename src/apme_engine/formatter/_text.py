from __future__ import annotations

import re

from ._common import (
    _BARE_JINJA_LINE_RE,
    _FREE_FORM_LINE_RE,
    _JINJA_PIPE_RE,
    JINJA_NORMALIZE_RE,
)


def _normalize_jinja_pipes(inner: str) -> str:
    """Normalize pipe operator spacing inside a Jinja expression.

    Ensures single ``|`` operators (Jinja filters) have exactly one space
    on each side.  Does not touch ``||`` (logical or).

    Args:
        inner: Inner content of a ``{{ ... }}`` expression (already stripped).

    Returns:
        Inner content with normalized pipe spacing.
    """
    parts = _JINJA_PIPE_RE.split(inner)
    return " | ".join(part.strip() for part in parts)


def _normalize_jinja(match: re.Match[str]) -> str:
    """Normalize ``{{ foo }}`` spacing: braces and filter pipes.

    Args:
        match: Regex match for Jinja expression with optional inner spacing.

    Returns:
        Normalized Jinja string with correct spacing.
    """
    inner: str = match.group(2).strip()
    if not inner:
        return "{{ }}"
    inner = _normalize_jinja_pipes(inner)
    return "{{ " + inner + " }}"


def _normalize_bare_jinja_pipes(text: str) -> str:
    """Normalize ``|`` filter spacing in bare-Jinja keys like ``when:``.

    Ansible evaluates ``when:`` values as Jinja without ``{{ }}``, so
    ``foo|bool`` should become ``foo | bool``.  Only applies to known
    keys that take Jinja expressions, to avoid touching values in other
    contexts (e.g. shell pipes).

    Args:
        text: Raw YAML text to process.

    Returns:
        Text with normalized pipe spacing in bare-Jinja keys.
    """
    lines = text.split("\n")
    changed = False
    for i, line in enumerate(lines):
        m = _BARE_JINJA_LINE_RE.match(line)
        if m is None:
            continue
        value = m.group("value")
        new_value = _JINJA_PIPE_RE.sub(
            lambda pm, _v=value: (
                ("" if pm.start() > 0 and _v[pm.start() - 1] == " " else " ")
                + "|"
                + ("" if pm.end() < len(_v) and _v[pm.end()] == " " else " ")
            ),
            value,
        )
        if new_value != value:
            lines[i] = m.group("prefix") + new_value
            changed = True
    if not changed:
        return text
    return "\n".join(lines)


def _fix_jinja_spacing(text: str) -> str:
    text = JINJA_NORMALIZE_RE.sub(_normalize_jinja, text)
    text = _normalize_bare_jinja_pipes(text)
    return text


def _fix_tabs(text: str) -> str:
    return text.replace("\t", "  ")


def _quote_free_form_args(text: str) -> str:
    """Quote free-form module arguments that contain YAML-unsafe characters.

    Runs before ``yaml.load()`` to prevent parse failures on lines like::

        ansible.builtin.shell: cat /etc/passwd | cut -d: -f1

    The colon inside the value is valid for Ansible but invalid YAML.
    This wraps such values in double quotes so ruamel can parse the file.

    Args:
        text: Raw YAML content.

    Returns:
        Text with free-form values quoted where necessary.
    """
    lines = text.split("\n")
    changed = False
    for i, line in enumerate(lines):
        m = _FREE_FORM_LINE_RE.match(line)
        if m is None:
            continue
        value = m.group("value")
        if value.startswith(('"', "'")):
            continue
        if ":" not in value:
            continue
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        lines[i] = f'{m.group("indent")}{m.group("module")}: "{escaped}"'
        changed = True
    if not changed:
        return text
    return "\n".join(lines)
