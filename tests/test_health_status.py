"""Tests for health status classification (issue #936)."""

from __future__ import annotations

import pytest

from apme_engine.daemon.health_status import ok_status, status_is_ok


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


@pytest.mark.parametrize(
    "detail",
    [
        "gitleaks v8.30.1",
        "pip-audit 2.10.0",
        "8.18.0 (Ubuntu 24.04)\nWARNING: rules cache is stale",
        "2.7.0 (warning: audit DB old)\nsecond line",
        "v1\nv2\nv3",
        "((nested))",
        "a\tb",
        "\x1b[31mred\x1b[0m",
        "\u202ereversed",
        "   ",
        "",
    ],
)  # type: ignore[untyped-decorator]
def test_ok_status_round_trips_through_classifier(detail: str) -> None:
    """Every status built by :func:`ok_status` classifies as healthy.

    Producers embed raw tool output (version commands can print banners,
    multi-line output, or parentheses); the helper must normalize it so
    the emitted status always passes :func:`status_is_ok`.

    Args:
        detail: Raw diagnostic text to embed.
    """
    assert status_is_ok(ok_status(detail)) is True


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("gitleaks v8.30.1", "ok (gitleaks v8.30.1)"),
        ("8.18.0 (Ubuntu 24.04)\nWARNING: stale", "ok (8.18.0 [Ubuntu 24.04])"),
        ("  v1\tv2  ", "ok (v1 v2)"),
        ("", "ok ()"),
    ],
)  # type: ignore[untyped-decorator]
def test_ok_status_sanitizes_detail(detail: str, expected: str) -> None:
    """The diagnostic keeps only the first line, printable, bracketed.

    Args:
        detail: Raw diagnostic text to embed.
        expected: Expected emitted status string.
    """
    assert ok_status(detail) == expected
