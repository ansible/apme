"""Shared infrastructure violation helpers for validator gRPC servicers."""

from __future__ import annotations

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.validate_pb2 import ValidateResponse
from apme_engine.daemon.violation_convert import violation_dict_to_proto
from apme_engine.infra_violation import (
    INFRASTRUCTURE_RULE_IDS,
    PUBLIC_VALIDATOR_ERROR,
    RULE_MISSING_VENV,
    RULE_VALIDATOR_FAILURE,
    infra_violation,
)

__all__ = [
    "INFRASTRUCTURE_RULE_IDS",
    "PUBLIC_VALIDATOR_ERROR",
    "RULE_MISSING_VENV",
    "RULE_VALIDATOR_FAILURE",
    "infra_error_response",
    "infra_violation",
]


def infra_error_response(
    req_id: str,
    logs: list[ProgressUpdate],
    *,
    message: str = PUBLIC_VALIDATOR_ERROR,
    rule_id: str = RULE_VALIDATOR_FAILURE,
    source: str = "",
) -> ValidateResponse:
    """Return a ValidateResponse signalling validator infrastructure failure.

    Args:
        req_id: Request id from the incoming Validate RPC.
        logs: Collected log entries from the request sink.
        message: Client-safe error description (defaults to public constant).
        rule_id: Infrastructure rule id.
        source: Validator that produced the infrastructure failure.

    Returns:
        ValidateResponse with a single infrastructure violation.
    """
    return ValidateResponse(
        violations=[violation_dict_to_proto(infra_violation(message, rule_id=rule_id, source=source))],
        request_id=req_id,
        logs=logs,
    )
