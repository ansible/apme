"""FastAPI application factory for the gateway."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from apme_gateway._galaxy_proxy_sync import reconcile_galaxy_config, stop_pending_push
from apme_gateway.api.abbenay_proxy import router as abbenay_proxy_router
from apme_gateway.api.feedback import router as feedback_router
from apme_gateway.api.operation_router import operation_router, project_scan_router
from apme_gateway.api.router import router
from apme_gateway.db.token_crypto import TokenDecryptionError
from apme_gateway.operation_registry import get_operation_registry


async def _request_validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
    """Report invalid fields without reflecting request values or validator context.

    Args:
        _request: Incoming Gateway request.
        error: Validation failure from FastAPI.

    Returns:
        An HTTP 422 response with field locations and validation messages.
    """
    details = [{key: item[key] for key in ("loc", "type", "msg")} for item in error.errors()]
    return JSONResponse(status_code=422, content={"detail": details})


async def _token_decryption_error(_request: Request, error: TokenDecryptionError) -> JSONResponse:
    """Report undecryptable stored credentials with a recovery path (issue #628).

    The affected row can still be deleted (deletion bypasses decryption),
    so the response says how to recover instead of failing opaque. The
    error message names the affected server IDs when the query layer knows
    them, so operators can identify the broken row even though the list
    endpoint cannot render it.

    Args:
        _request: Incoming Gateway request (unused).
        error: Decryption failure from the token cipher.

    Returns:
        An HTTP 503 response describing how to recover.
    """
    context = str(error).strip()
    detail = (
        "A stored Galaxy server token cannot be decrypted with the active "
        "encryption key. Restore APME_GATEWAY_TOKEN_KEY / "
        "APME_GATEWAY_TOKEN_KEY_FILE, or delete and re-create the affected "
        "server via /api/v1/settings/galaxy-servers."
    )
    if context:
        detail = f"{detail} ({context})"
    return JSONResponse(status_code=503, content={"detail": detail})


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:  # noqa: ARG001
    """Gateway startup/shutdown lifecycle.

    On startup, reconcile Galaxy server configs from the DB to the Galaxy
    Proxy periodically and start the operation registry reaper.
    On shutdown, clean up in-flight operations.

    Args:
        app: The FastAPI application instance (unused, required by lifespan protocol).

    Yields:
        None: Control to the application.
    """
    galaxy_sync = asyncio.create_task(reconcile_galaxy_config())
    get_operation_registry().start_reaper()
    try:
        yield
    finally:
        galaxy_sync.cancel()
        await asyncio.gather(galaxy_sync, return_exceptions=True)
        await stop_pending_push()
        await get_operation_registry().shutdown()


def create_app() -> FastAPI:
    """Build the FastAPI application with all routers registered.

    Returns:
        Configured FastAPI instance.
    """
    app = FastAPI(
        title="APME Gateway",
        description=(
            "Reporting persistence and REST API for projects, activity, "
            "and operations (ADR-020 / ADR-029 / ADR-052). Public contract "
            "under /api/v1 (ADR-060). Abbenay admin HTTP proxy (ADR-070)."
        ),
        version="0.1.0",
        lifespan=_lifespan,
        exception_handlers={
            RequestValidationError: _request_validation_error,
            TokenDecryptionError: _token_decryption_error,
        },
    )
    # Main router first so GET /api/v1/ai/models (Engine) wins over the
    # ADR-070 Abbenay admin catch-all /api/v1/ai/{path}.
    from apme_gateway.api.git_requirements import router as git_requirements_router

    app.include_router(git_requirements_router)
    app.include_router(router)
    app.include_router(feedback_router)
    app.include_router(operation_router)
    app.include_router(project_scan_router)
    app.include_router(abbenay_proxy_router)
    from apme_gateway.api.deprecation import DeprecationHeaderMiddleware

    app.add_middleware(DeprecationHeaderMiddleware)
    from apme_engine.observability.http_middleware import HttpMetricsMiddleware

    app.add_middleware(HttpMetricsMiddleware, service="gateway")
    return app
