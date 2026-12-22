"""Gateway router: routes_rules."""

from __future__ import annotations

import logging
from typing import cast

from fastapi import APIRouter, HTTPException, Query

from apme_gateway.api.router_common import _to_rule_detail, _to_rule_list_item
from apme_gateway.api.schemas import (
    RuleConfigPutBody,
    RuleDetailOut,
    RuleListItem,
    RuleStatsOut,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)


router = APIRouter()


@router.get("/rules")  # type: ignore[untyped-decorator]
async def list_rules_endpoint(
    category: str | None = Query(default=None),
    source: str | None = Query(default=None),
    enabled_only: bool = Query(default=False),
) -> list[RuleListItem]:
    """List registered rules with optional filters and resolved config.

    Args:
        category: Filter by rule category.
        source: Filter by validator source.
        enabled_only: If true, only rules enabled by catalog default.

    Returns:
        Rules with default and effective severity labels and override metadata.
    """
    async with get_session() as db:
        rules = await q.list_rules(db, category=category, source=source, enabled_only=enabled_only)
    return [_to_rule_list_item(r) for r in rules]


@router.get("/rules/stats")  # type: ignore[untyped-decorator]
async def rule_stats_endpoint() -> RuleStatsOut:
    """Return summary statistics for the rule catalog.

    Returns:
        Totals grouped by category and source, plus override count.
    """
    async with get_session() as db:
        stats = await q.get_rule_stats(db)
    return RuleStatsOut(
        total=cast(int, stats["total"]),
        by_category=cast(dict[str, int], stats["by_category"]),
        by_source=cast(dict[str, int], stats["by_source"]),
        override_count=cast(int, stats["override_count"]),
    )


@router.get("/rules/{rule_id}")  # type: ignore[untyped-decorator]
async def get_rule_endpoint(rule_id: str) -> RuleDetailOut:
    """Return one rule with override details.

    Args:
        rule_id: Rule identifier (e.g. ``L026``).

    Returns:
        Full rule detail.

    Raises:
        HTTPException: 404 if the rule is not registered.
    """
    async with get_session() as db:
        rule = await q.get_rule(db, rule_id)
    if rule is None:
        raise HTTPException(status_code=404, detail="Rule not found")
    return _to_rule_detail(rule)


@router.put("/rules/{rule_id}/config")  # type: ignore[untyped-decorator]
async def put_rule_config(rule_id: str, body: RuleConfigPutBody) -> RuleDetailOut:
    """Create or update overrides for a rule (partial merge per field).

    Args:
        rule_id: Rule identifier.
        body: Fields to set; omitted keys leave existing override values unchanged.

    Returns:
        Updated rule detail.

    Raises:
        HTTPException: 400 if the body is empty, 404 if the rule does not exist.
    """
    if not body.model_fields_set:
        raise HTTPException(status_code=400, detail="No fields to update")
    async with get_session() as db:
        rule = await q.get_rule(db, rule_id)
        if rule is None:
            raise HTTPException(status_code=404, detail="Rule not found")
        existing_ov = await q.get_rule_override(db, rule_id)
        sev = (
            body.severity_override
            if "severity_override" in body.model_fields_set
            else (existing_ov.severity_override if existing_ov is not None else None)
        )
        en = (
            body.enabled_override
            if "enabled_override" in body.model_fields_set
            else (existing_ov.enabled_override if existing_ov is not None else None)
        )
        if "enforced" in body.model_fields_set:
            enf = False if body.enforced is None else body.enforced
        else:
            enf = existing_ov.enforced if existing_ov is not None else False
        await q.upsert_rule_override(
            db,
            rule_id,
            severity_override=sev,
            enabled_override=en,
            enforced=enf,
        )
        updated = await q.get_rule(db, rule_id)
        if updated is not None:
            await db.refresh(updated, attribute_names=["overrides"])
    if updated is None:
        raise HTTPException(status_code=404, detail="Rule not found")
    return _to_rule_detail(updated)


@router.delete("/rules/{rule_id}/config", status_code=204)  # type: ignore[untyped-decorator]
async def delete_rule_config(rule_id: str) -> None:
    """Remove overrides for a rule (revert to catalog defaults).

    Args:
        rule_id: Rule identifier.

    Raises:
        HTTPException: 404 if the rule does not exist or has no override.
    """
    async with get_session() as db:
        rule = await q.get_rule(db, rule_id)
        if rule is None:
            raise HTTPException(status_code=404, detail="Rule not found")
        ok = await q.delete_rule_override(db, rule_id)
    if not ok:
        raise HTTPException(status_code=404, detail="No override configured for this rule")
