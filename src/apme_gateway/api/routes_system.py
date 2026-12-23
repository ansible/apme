"""Gateway router: routes_system."""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, HTTPException

from apme_gateway.api.router_common import _to_galaxy_schema
from apme_gateway.api.schemas import (
    AiModelInfo,
    CreateGalaxyServerRequest,
    GalaxyServerSchema,
    UpdateGalaxyServerRequest,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)


router = APIRouter()


@router.get("/ai/models")  # type: ignore[untyped-decorator]
async def list_ai_models() -> list[AiModelInfo]:
    """Return AI models available from the Abbenay daemon via Engine.

    Calls the Engine's ``ListAIModels`` gRPC method and translates the
    response to JSON.  Returns an empty list when Engine or Abbenay is
    unreachable (graceful degradation).

    Returns:
        List of available AI models.
    """
    from apme.v1 import engine_pb2, engine_pb2_grpc  # noqa: PLC0415
    from apme_engine.daemon.grpc_tls import EngineTlsConfigError, aio_engine_channel  # noqa: PLC0415

    engine_addr = os.environ.get("APME_ENGINE_ADDRESS", "").strip() or "127.0.0.1:50051"
    try:
        channel = await aio_engine_channel(engine_addr)
    except EngineTlsConfigError:
        logger.warning(
            "Engine client TLS configuration invalid; cannot list AI models from %s",
            engine_addr,
            exc_info=True,
        )
        return []
    try:
        stub = engine_pb2_grpc.EngineStub(channel)  # type: ignore[no-untyped-call]
        resp = await stub.ListAIModels(engine_pb2.ListAIModelsRequest(), timeout=5)
        models = [AiModelInfo(id=m.id, provider=m.provider, name=m.name) for m in resp.models]
        if not models:
            logger.warning("ListAIModels returned 0 models from Engine at %s", engine_addr)
        return models
    except Exception:
        logger.warning("Failed to fetch AI models from Engine at %s", engine_addr, exc_info=True)
        return []
    finally:
        await channel.close(grace=None)


@router.get("/settings/galaxy-servers")  # type: ignore[untyped-decorator]
async def list_galaxy_servers() -> list[GalaxyServerSchema]:
    """Return all globally configured Galaxy servers.

    Returns:
        List of Galaxy server definitions (tokens masked).
    """
    async with get_session() as db:
        servers = await q.list_galaxy_servers(db)
    return [_to_galaxy_schema(s) for s in servers]


@router.post("/settings/galaxy-servers", status_code=201)  # type: ignore[untyped-decorator]
async def create_galaxy_server(body: CreateGalaxyServerRequest) -> GalaxyServerSchema:
    """Create a new global Galaxy server definition.

    Args:
        body: Galaxy server creation payload.

    Returns:
        Newly created Galaxy server (token masked).

    Raises:
        HTTPException: 409 if a server with the same name already exists.
    """
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    try:
        async with get_session() as db:
            server = await q.create_galaxy_server(
                db,
                name=body.name,
                url=body.url,
                token=body.token,
                auth_url=body.auth_url,
                validate_certs=body.validate_certs,
            )
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"Galaxy server named '{body.name}' already exists",
        ) from None

    from apme_gateway._galaxy_proxy_sync import schedule_push  # noqa: PLC0415

    schedule_push()
    return _to_galaxy_schema(server)


@router.get("/settings/galaxy-servers/{server_id}")  # type: ignore[untyped-decorator]
async def get_galaxy_server(server_id: int) -> GalaxyServerSchema:
    """Fetch a single Galaxy server by ID.

    Args:
        server_id: Primary key.

    Returns:
        Galaxy server definition (token masked).

    Raises:
        HTTPException: 404 if not found.
    """
    async with get_session() as db:
        server = await q.get_galaxy_server(db, server_id)
    if server is None:
        raise HTTPException(status_code=404, detail="Galaxy server not found")
    return _to_galaxy_schema(server)


@router.patch("/settings/galaxy-servers/{server_id}")  # type: ignore[untyped-decorator]
async def update_galaxy_server(
    server_id: int,
    body: UpdateGalaxyServerRequest,
) -> GalaxyServerSchema:
    """Update a Galaxy server definition.

    Args:
        server_id: Primary key.
        body: Fields to update.

    Returns:
        Updated Galaxy server (token masked).

    Raises:
        HTTPException: 400 if no fields provided, 404 if not found,
            409 if the new name conflicts with an existing server.
    """
    from sqlalchemy.exc import IntegrityError  # noqa: PLC0415

    updates: dict[str, str | bool | None] = {}
    if body.name is not None:
        updates["name"] = body.name
    if body.url is not None:
        updates["url"] = body.url
    if body.token is not None:
        updates["token"] = body.token
    if body.auth_url is not None:
        updates["auth_url"] = body.auth_url
    if "validate_certs" in body.model_fields_set:
        updates["validate_certs"] = body.validate_certs
    if not updates:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        async with get_session() as db:
            server = await q.update_galaxy_server(db, server_id, **updates)
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail=f"Galaxy server named '{updates.get('name', '')}' already exists",
        ) from None
    if server is None:
        raise HTTPException(status_code=404, detail="Galaxy server not found")

    from apme_gateway._galaxy_proxy_sync import schedule_push  # noqa: PLC0415

    schedule_push()
    return _to_galaxy_schema(server)


@router.delete("/settings/galaxy-servers/{server_id}", status_code=204)  # type: ignore[untyped-decorator]
async def delete_galaxy_server(server_id: int) -> None:
    """Delete a Galaxy server definition.

    Args:
        server_id: Primary key.

    Raises:
        HTTPException: 404 if not found.
    """
    async with get_session() as db:
        ok = await q.delete_galaxy_server(db, server_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Galaxy server not found")

    from apme_gateway._galaxy_proxy_sync import schedule_push  # noqa: PLC0415

    schedule_push()
