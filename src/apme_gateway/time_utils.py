"""Time helpers shared by Gateway modules."""

from __future__ import annotations

from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time as an ISO-8601 string.

    Returns:
        ISO-8601 timestamp in UTC.
    """
    return datetime.now(tz=UTC).isoformat()
