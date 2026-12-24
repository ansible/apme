"""Keep distinct M023 follow_redirects values through output and ledger keys."""

from __future__ import annotations

from apme_engine.cli.output import deduplicate_violations
from apme_engine.daemon.engine_scan import _deduplicate_violations
from apme_engine.graph.content_model import _violation_key
from apme_engine.graph.types import ViolationDict
from apme_engine.violation_identity import diagnostic_discriminator


def test_m023_distinct_values_survive_deduplication_and_ledger_identity() -> None:
    """Mixed yes/no findings on one task keep separate dedup and ledger keys."""
    base: ViolationDict = {
        "rule_id": "M023",
        "file": "site.yml",
        "line": 12,
        "path": "site.yml/plays[0]/tasks[0]",
        "scope": "task",
    }
    yes: ViolationDict = {
        **base,
        "message": "follow_redirects: 'yes' (string) is deprecated in 2.22; use true/false boolean",
    }
    no: ViolationDict = {
        **base,
        "message": "follow_redirects: 'no' (string) is deprecated in 2.22; use true/false boolean",
    }
    assert diagnostic_discriminator(yes) != diagnostic_discriminator(no)
    assert _violation_key(yes) != _violation_key(no)
    repeated = [yes, no, dict(yes), dict(no)]
    assert _deduplicate_violations(repeated) == [yes, no]
    assert deduplicate_violations(repeated) == [yes, no]
