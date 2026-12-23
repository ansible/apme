"""Stable diagnostic identities shared by output deduplication and the ledger."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import TYPE_CHECKING

from packaging.utils import canonicalize_name

from apme_engine.rule_ids import normalize_rule_id

if TYPE_CHECKING:
    from apme_engine.engine.models import ViolationDict

_ARGSPEC_MODULE = re.compile(
    r"^(?P<prefix>Unsupported parameters for |"
    r"Missing required parameter '[^']+' for |"
    r"Choice for parameter '[^']+' of |"
    r"Elements value for option '[^']+' of |"
    r"One of the following is required for |"
    r"Parameters are mutually exclusive for |"
    r"Parameters must be used together for )"
    r"\S+?(?P<suffix>: .*| is not one of: .*| is not a valid .*|)$",
    re.DOTALL,
)


def diagnostic_discriminator(violation: Mapping[str, object]) -> str:
    """Distinguish diagnostics sharing a source and rule.

    L058/L059 can report coverage warnings and several argument errors for
    different invocations of one task. Severity overrides and module spelling
    changes during FQCN remediation do not change the diagnostic's identity.
    L095 distinguishes multiple structural diagnostics reported from one play
    node. Molecule L115-L119 findings distinguish YAML paths and diagnostic
    messages, including separate keys in one flow mapping. M023 distinguishes
    separate follow_redirects values reported on one task by their message.
    M040 and L094 distinguish multiple matches on a single source line. L038
    distinguishes separate play-level role references, including entries from
    different plays that share a line, while task-level findings keep the
    legacy identity. L111 distinguishes inventory findings that share one
    playbook node but name different files or groups. R200 distinguishes
    Python package advisories without a source line. Other rules retain their
    existing per-node, per-rule identity.

    Args:
        violation: Finding whose rule and diagnostic identify its kind.

    Returns:
        Stable diagnostic discriminator, or an empty legacy discriminator.
    """
    rule_id = normalize_rule_id(str(violation.get("rule_id", "")))
    if rule_id in {"R901", "R902"}:
        source = str(violation.get("source") or "")
        message = str(violation.get("message") or "")
        infra_identity = json.dumps([source, message], ensure_ascii=False)
        return hashlib.sha256(infra_identity.encode("utf-8")).hexdigest()
    if rule_id == "R200":
        package = canonicalize_name(str(violation.get("dep_package") or ""))
        version = str(violation.get("dep_installed_version") or "")
        advisory = str(violation.get("cve_id") or violation.get("message") or "")
        return json.dumps([package, version, advisory], ensure_ascii=False)
    if rule_id in {"M040", "L094"}:
        return str(violation.get("path") or "")
    if rule_id == "L038":
        role = str(violation.get("role") or "")
        if not role:
            # Task-level L038 findings keep their legacy per-node identity.
            return ""
        identity = [
            str(violation.get("path") or ""),
            role,
            violation.get("line"),
            str(violation.get("role_index", "")),
        ]
        return json.dumps(identity, ensure_ascii=False)
    if rule_id in {"L095", "L115", "L116", "L117", "L118", "L119", "M023"}:
        identity = [str(violation.get("path") or ""), str(violation.get("message") or "")]
        return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    if rule_id == "L111":
        inventory_identity = [
            str(violation.get("file") or ""),
            str(violation.get("line") or ""),
            str(violation.get("message") or ""),
        ]
        return hashlib.sha256(json.dumps(inventory_identity, ensure_ascii=False).encode("utf-8")).hexdigest()
    if rule_id not in {"L058", "L059"}:
        return ""
    message = str(violation.get("message") or "")
    diagnostic = _ARGSPEC_MODULE.sub(r"\g<prefix><module>\g<suffix>", message)
    return hashlib.sha256(diagnostic.encode("utf-8")).hexdigest()


def deduplicate_violations(violations: list[ViolationDict]) -> list[ViolationDict]:
    """Remove duplicate findings while preserving distinct diagnostics.

    Args:
        violations: List of violation dicts (may contain duplicates).

    Returns:
        Deduplicated list preserving first occurrence order.
    """
    seen: set[tuple[str, str, str | int | tuple[int, ...] | bool | None, str]] = set()
    out: list[ViolationDict] = []
    for v in violations:
        line: str | int | list[int] | tuple[int, ...] | bool | None = v.get("line")
        if isinstance(line, list | tuple):
            line = tuple(line)
        dedup_key = (str(v.get("rule_id", "")), str(v.get("file", "")), line, diagnostic_discriminator(v))
        if dedup_key not in seen:
            seen.add(dedup_key)
            out.append(v)
    return out
