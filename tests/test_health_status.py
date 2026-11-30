"""Tests for health status classification (issue #936)."""

from __future__ import annotations

import pytest

from apme_engine.daemon.health_status import status_is_ok


@pytest.mark.parametrize(
    "status",
    [
        "ok",
        "ok (gitleaks v8.30.1)",
        "ok (pip-audit 2.10.0)",
        "ok ()",
        "OK",
        "  ok\n",
    ],
)  # type: ignore[untyped-decorator]
def test_status_is_ok_accepts_ok_and_diagnostic_suffix(status: str) -> None:
    """``ok`` and the established ``ok (…)`` diagnostic form are healthy.

    Args:
        status: Raw health status string to classify.
    """
    assert status_is_ok(status) is True


@pytest.mark.parametrize(
    "status",
    [
        None,
        "",
        "not ok",
        "unhealthy",
        "down",
        "degraded",
        "oklahoma",
        "ok-but-degraded",
        "ok: partial",
        "ok (diagnostic))",
        "ok ((nested))",
        "ok (a) (b)",
        "ok (a\nb)",
        "ok\n(gitleaks v8.30.1)",
        "ok\x1b[31m",
        "error: health probe timed out",
        "gitleaks exited 2",
        "gitleaks binary not found",
        "pip-audit not available: not found",
        "HTTP 503",
    ],
)  # type: ignore[untyped-decorator]
def test_status_is_ok_rejects_failure_and_malformed_statuses(status: str | None) -> None:
    """Failure, contradictory, and malformed statuses stay unhealthy.

    Malformed shapes include unbalanced/nested parentheses and embedded
    control characters (newlines, terminal escape sequences).

    Args:
        status: Raw health status string to classify.
    """
    assert status_is_ok(status) is False
