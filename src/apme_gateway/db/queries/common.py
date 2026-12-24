"""Gateway database queries: common domain."""

from __future__ import annotations

import logging
import math
from typing import Any

from sqlalchemy import ColumnElement

from apme_gateway.db import get_in_clause_chunk_size
from apme_gateway.db.models import (
    Violation,
)

logger = logging.getLogger("apme_gateway.db.queries")

_SEVERITY_WEIGHTS: dict[str, int] = {
    "critical": 20,
    "error": 10,
    "high": 6,
    "medium": 3,
    "low": 1,
    "info": 0,
}

_HEALTH_DECAY_RATE = 150

_HEALTH_DECAY_RATE = 150

# Prefix of the placeholder session a live proposal stub uses until
# ``ReportFixCompleted`` rewrites the scan row with the engine session hash
# (ADR-062 Phase 2). A scan still carrying it has no persisted snapshot yet.
LIVE_SCAN_SESSION_PREFIX = "op-"


def is_live_scan_stub(session_id: str | None) -> bool:
    """Return whether a scan row is still an unfinished live proposal stub.

    Args:
        session_id: Scan row's session identifier.

    Returns:
        True while the row carries the ``op-<scan_id>`` placeholder session.
    """
    return str(session_id or "").startswith(LIVE_SCAN_SESSION_PREFIX)


def _chunked_not_in(column: ColumnElement[Any], ids: set[int]) -> ColumnElement[bool]:
    """Build a NOT IN exclusion filter safe for the active dialect's bind limit.

    For sets within a single chunk, produces a single ``column NOT IN (...)``
    clause with bound parameters. For larger sets, inlines the integer PKs as
    SQL literals in a single ``NOT IN (...)`` clause — no bind parameters and
    no compound selects — to stay within bind-parameter limits.

    Args:
        column: SQLAlchemy column to filter.
        ids: Set of integer PKs to exclude.

    Returns:
        SQLAlchemy boolean expression.
    """
    if not ids:
        from sqlalchemy import true  # noqa: PLC0415

        return true()
    id_list = sorted(ids)
    bind_limit = get_in_clause_chunk_size()
    if len(id_list) <= bind_limit:
        return column.not_in(id_list)
    from sqlalchemy import literal_column  # noqa: PLC0415

    return column.not_in([literal_column(str(pk)) for pk in id_list])


def compute_health_score(violations: list[Violation]) -> int:
    """Compute a 0-100 health score from a set of violations.

    Uses exponential decay so the score degrades gradually rather than
    immediately hitting zero for any non-trivial project.

    Args:
        violations: Violation rows from a single scan.

    Returns:
        Integer score clamped to 0-100.
    """
    if not violations:
        return 100
    penalty = sum(_SEVERITY_WEIGHTS.get(v.level, 1) for v in violations)
    return max(0, round(100 * math.exp(-penalty / _HEALTH_DECAY_RATE)))
