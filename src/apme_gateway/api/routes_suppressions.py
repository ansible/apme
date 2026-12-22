"""Gateway router: routes_suppressions."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, Query

from apme_gateway.api.router_common import _violation_fingerprint
from apme_gateway.api.schemas import (
    CreateSuppressionRequest,
    SuppressionSchema,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)


router = APIRouter()


@router.post("/suppressions", status_code=201)  # type: ignore[untyped-decorator]
async def create_suppression_endpoint(body: CreateSuppressionRequest) -> SuppressionSchema:
    """Create a suppression (acknowledge a violation).

    When ``original_yaml`` is provided in the request body, the server
    computes the canonical fingerprint (using normalized YAML, matching
    the CLI algorithm). Otherwise it falls back to the caller-supplied
    ``fingerprint_hash``.

    Args:
        body: Suppression creation payload with fingerprint and reason.

    Returns:
        The created suppression record.

    Raises:
        HTTPException: 409 if the suppression already exists for this fingerprint+scope.
    """
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    _VALID_MODES = {"full", "rule_only"}
    if body.fingerprint_mode not in _VALID_MODES:
        detail = (
            f"Invalid fingerprint_mode: {body.fingerprint_mode!r}. Must be one of {sorted(_VALID_MODES)}."
            if body.fingerprint_mode != "rule_module"
            else "fingerprint_mode 'rule_module' is not supported for suppressions because violation rows"
            " do not store resolved module FQCNs, so the suppression could never match. Use 'full' or 'rule_only'."
        )
        raise HTTPException(status_code=422, detail=detail)

    if body.original_yaml is not None:
        if body.fingerprint_mode == "full" and not body.original_yaml.strip():
            raise HTTPException(
                status_code=422,
                detail="original_yaml must not be empty/whitespace for 'full' mode"
                " (collides with rule_only fingerprint)",
            )
        try:
            fingerprint = _violation_fingerprint(
                body.rule_id,
                body.original_yaml,
                mode=body.fingerprint_mode,
                module_fqcn=body.module_fqcn,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        if body.fingerprint_mode == "full":
            rule_only_hash = _violation_fingerprint(body.rule_id, "", mode="rule_only")
            if fingerprint == rule_only_hash:
                raise HTTPException(
                    status_code=422,
                    detail="original_yaml normalizes to empty (e.g. comment-only YAML) in 'full' mode, "
                    "which collides with the rule_only fingerprint. Use fingerprint_mode='rule_only' instead.",
                )
    else:
        fingerprint = body.fingerprint_hash.lower()
        if not fingerprint:
            raise HTTPException(status_code=422, detail="Either original_yaml or fingerprint_hash must be provided")
        if len(fingerprint) != 64 or not all(c in "0123456789abcdef" for c in fingerprint):
            raise HTTPException(status_code=422, detail="fingerprint_hash must be a 64-character hex SHA-256 digest")
        if body.fingerprint_mode == "full":
            rule_only_hash = _violation_fingerprint(body.rule_id, "", mode="rule_only")
            if fingerprint == rule_only_hash:
                raise HTTPException(
                    status_code=422,
                    detail="Supplied fingerprint_hash collides with the rule_only fingerprint for this rule_id. "
                    "Provide non-empty original_yaml for 'full' mode, or use fingerprint_mode='rule_only'.",
                )
        if body.fingerprint_mode == "rule_only":
            expected = _violation_fingerprint(body.rule_id, "", mode="rule_only")
            if fingerprint != expected:
                raise HTTPException(
                    status_code=422,
                    detail="fingerprint_hash does not match the expected rule_only fingerprint for this rule_id. "
                    "Omit fingerprint_hash to let the server compute it, or verify the rule_id is correct.",
                )

    try:
        async with get_session() as db:
            row = await q.create_suppression(
                db,
                fingerprint_hash=fingerprint,
                fingerprint_mode=body.fingerprint_mode,
                rule_id=body.rule_id,
                scope=body.scope,
                reason=body.reason,
            )
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"Suppression already exists for fingerprint '{fingerprint}' in scope '{body.scope}'",
        ) from None
    return SuppressionSchema(
        id=row.id,
        fingerprint_hash=row.fingerprint_hash,
        fingerprint_mode=row.fingerprint_mode,
        rule_id=row.rule_id,
        scope=row.scope,
        reason=row.reason,
        created_by=row.created_by,
        created_at=row.created_at,
    )


@router.get("/suppressions")  # type: ignore[untyped-decorator]
async def list_suppressions_endpoint(
    scope: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
) -> list[SuppressionSchema]:
    """List suppressions, optionally filtered by scope (paginated).

    Args:
        scope: Optional scope filter (``global``, ``project:<uuid>``).
        limit: Maximum number of records to return (1–1000, default 100).
        offset: Number of records to skip for pagination.

    Returns:
        List of suppression records.
    """
    async with get_session() as db:
        rows = await q.list_suppressions(db, scope=scope, limit=limit, offset=offset)
        return [
            SuppressionSchema(
                id=r.id,
                fingerprint_hash=r.fingerprint_hash,
                fingerprint_mode=r.fingerprint_mode,
                rule_id=r.rule_id,
                scope=r.scope,
                reason=r.reason,
                created_by=r.created_by,
                created_at=r.created_at,
            )
            for r in rows
        ]


@router.delete("/suppressions/{suppression_id}", status_code=204)  # type: ignore[untyped-decorator]
async def delete_suppression_endpoint(suppression_id: int) -> None:
    """Delete a suppression (un-acknowledge a violation).

    Args:
        suppression_id: PK of the suppression to remove.

    Raises:
        HTTPException: If the suppression is not found (404).
    """
    async with get_session() as db:
        found = await q.delete_suppression(db, suppression_id)
    if not found:
        raise HTTPException(status_code=404, detail="Suppression not found")
