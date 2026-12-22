"""Gateway database queries: galaxy domain."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from apme_gateway.db.models import (
    GalaxyServer,
)

logger = logging.getLogger("apme_gateway.db.queries")


async def list_galaxy_servers(db: AsyncSession) -> list[GalaxyServer]:
    """Return all globally configured Galaxy servers ordered by name.

    Args:
        db: Async database session.

    Returns:
        List of GalaxyServer rows.
    """
    result = await db.execute(select(GalaxyServer).order_by(GalaxyServer.name))
    return list(result.scalars().all())


async def get_galaxy_server(db: AsyncSession, server_id: int) -> GalaxyServer | None:
    """Fetch a single Galaxy server by ID.

    Args:
        db: Async database session.
        server_id: Primary key.

    Returns:
        GalaxyServer or None if not found.
    """
    result: GalaxyServer | None = await db.get(GalaxyServer, server_id)
    return result


async def create_galaxy_server(
    db: AsyncSession,
    *,
    name: str,
    url: str,
    token: str = "",
    auth_url: str = "",
    validate_certs: bool | None = None,
) -> GalaxyServer:
    """Insert a new Galaxy server definition.

    Args:
        db: Async database session.
        name: Short label.
        url: Base API URL.
        token: API token (may be empty).
        auth_url: SSO endpoint (may be empty).
        validate_certs: TLS policy, or None to inherit the proxy deployment default.

    Returns:
        The newly created GalaxyServer row.
    """
    now = datetime.now(tz=UTC).isoformat()
    server = GalaxyServer(
        name=name,
        url=url,
        token=token,
        auth_url=auth_url,
        validate_certs=validate_certs,
        created_at=now,
        updated_at=now,
    )
    db.add(server)
    await db.commit()
    await db.refresh(server)
    return server


async def update_galaxy_server(
    db: AsyncSession,
    server_id: int,
    **fields: str | bool | None,
) -> GalaxyServer | None:
    """Update mutable fields on a Galaxy server.

    Args:
        db: Async database session.
        server_id: Primary key.
        **fields: Column values to update (name, url, token, auth_url, validate_certs).

    Returns:
        Updated GalaxyServer or None if not found.
    """
    server: GalaxyServer | None = await db.get(GalaxyServer, server_id)
    if server is None:
        return None
    allowed = {"name", "url", "token", "auth_url", "validate_certs"}
    for key, value in fields.items():
        if key in allowed:
            setattr(server, key, value)
    server.updated_at = datetime.now(tz=UTC).isoformat()
    await db.commit()
    await db.refresh(server)
    return server


async def delete_galaxy_server(db: AsyncSession, server_id: int) -> bool:
    """Delete a Galaxy server by ID.

    Args:
        db: Async database session.
        server_id: Primary key.

    Returns:
        True if a row was deleted, False if not found.
    """
    server = await db.get(GalaxyServer, server_id)
    if server is None:
        return False
    await db.delete(server)
    await db.commit()
    return True
