"""Inline ``# noqa:`` parsing for YAML source fragments.

Kept separate from the scanner so rules and graph construction can inspect
suppression comments on individual entries without importing the scanner.
"""

from __future__ import annotations

import re

_NOQA_RE = re.compile(r"(?:^|\s)#\s*noqa:\s*([A-Za-z0-9_,\t ]+)")
_QUOTED_RE = re.compile(r""""[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'""")


def parse_noqa(yaml_lines: str) -> frozenset[str]:
    """Extract suppressed rule IDs from ``# noqa:`` comments in YAML.

    Supports both single-rule (``# noqa: R108``) and multi-rule
    (``# noqa: R108, L026``) forms.  Rule IDs are normalized to
    uppercase.  Only the first whitespace-delimited token of each
    comma-separated entry is treated as a rule ID, so trailing
    justification text (``# noqa: L068 intentional``, ``# noqa: L068 lola``,
    or ``# noqa: R114 - why trusted``) does not poison the ID.

    Strips simple single- and double-quoted strings before matching
    so that ``# noqa:`` inside typical quoted scalars is ignored.
    YAML's escaped single-quote (``''``) is not handled — this is a
    best-effort heuristic for the common case.

    Args:
        yaml_lines: Raw YAML text for a node.

    Returns:
        Frozen set of suppressed rule IDs (empty if none found).
    """
    suppressed: set[str] = set()
    for line in yaml_lines.splitlines():
        stripped = _QUOTED_RE.sub("", line)
        for match in _NOQA_RE.finditer(stripped):
            for part in match.group(1).split(","):
                token = part.strip().split(None, 1)[0] if part.strip() else ""
                rid = token.upper()
                if rid:
                    suppressed.add(rid)
    return frozenset(suppressed)
