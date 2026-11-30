"""Classification and construction of gRPC ``HealthResponse.status`` strings.

The base health contract (``proto/apme/v1/common.proto``) documents
``status`` as ``ok``, ``ok (diagnostic)``, or an error description.
Binary-backed optional validators append a parenthesized diagnostic to
successful probes — Gitleaks returns ``ok (gitleaks v8.30.1)`` and Dep
Audit returns ``ok (pip-audit 2.10.0)`` — so the tool version is
preserved in CLI and JSON output. The diagnostic is a single
balanced parenthesis group without nested parentheses.

Consumers must classify success through :func:`status_is_ok` instead of
comparing against ``"ok"`` directly; an exact comparison reports healthy
validators as failed (issue #936). Producers that embed raw tool output
in a diagnostic must build the status through :func:`ok_status` so the
emitted string always satisfies :func:`status_is_ok`, no matter what the
underlying tool printed.
"""

from __future__ import annotations

import re

# ``ok`` or ``ok (…diagnostic…): case/whitespace tolerant, nothing else.
# The diagnostic must be one balanced parenthesis group with no nested
# parentheses, so malformed statuses (``ok (x))``, ``ok ((x))``, a second
# group) and failures ("unhealthy", "error: …", "gitleaks exited 2",
# "pip-audit not available: …") never match. Control characters are
# rejected separately in :func:`status_is_ok`.
_OK_STATUS_RE = re.compile(r"^ok(?:\s*\([^()]*\))?$")


def status_is_ok(status: str | None) -> bool:
    """Return whether a health status string reports a healthy service.

    Accepts the base contract ``ok`` plus the established diagnostic form
    ``ok (…)``. Surrounding whitespace and letter case are ignored.
    Statuses are single-line printable strings; embedded newlines, tabs,
    or terminal control sequences are malformed, not healthy.

    Args:
        status: Raw ``HealthResponse.status`` value; ``None`` or empty
            counts as unhealthy.

    Returns:
        True when the status indicates a healthy service.
    """
    text = (status or "").strip().lower()
    if not text.isprintable():
        return False
    return _OK_STATUS_RE.fullmatch(text) is not None


def ok_status(detail: str) -> str:
    """Build an ``ok (…)`` health status from raw diagnostic text.

    Producers embedding tool output (version strings and the like) must
    use this helper so every emitted status satisfies
    :func:`status_is_ok` regardless of what the tool printed: only the
    first line is kept, non-printable characters become spaces, and
    parentheses become square brackets (they would otherwise break the
    single balanced diagnostic group). Emitters of a plain success with
    no diagnostic can keep returning ``"ok"`` directly.

    Args:
        detail: Raw diagnostic text (for example a tool name plus its
            version-command output).

    Returns:
        Healthy status string with a sanitized single-line diagnostic.
    """
    text = (detail or "").strip()
    first_line = text.splitlines()[0] if text else ""
    cleaned = "".join(ch if ch.isprintable() else " " for ch in first_line)
    cleaned = cleaned.replace("(", "[").replace(")", "]").strip()
    return f"ok ({cleaned})"
