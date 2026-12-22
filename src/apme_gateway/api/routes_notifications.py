"""Gateway router: routes_notifications."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse, StreamingResponse

from apme_gateway.api.schemas import (
    NotificationSchema,
    PaginatedResponse,
)
from apme_gateway.db import get_session
from apme_gateway.db import queries as q

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/notifications")  # type: ignore[untyped-decorator]
async def list_notifications_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    unread_only: bool = Query(default=False),
) -> PaginatedResponse:
    """Return notifications ordered newest-first.

    Args:
        limit: Page size.
        offset: Row offset.
        unread_only: When True, return only unread notifications.

    Returns:
        Paginated list of notifications.
    """
    async with get_session() as db:
        rows, total = await q.list_notifications(db, limit=limit, offset=offset, unread_only=unread_only)
    items = [
        NotificationSchema(
            id=n.id,
            type=n.type,
            title=n.title,
            message=n.message,
            variant=n.variant,
            project_id=n.project_id,
            scan_id=n.scan_id,
            link=n.link,
            created_at=n.created_at,
            read=n.read,
        )
        for n in rows
    ]
    return PaginatedResponse(total=total, limit=limit, offset=offset, items=items)


@router.patch("/notifications/{notification_id}/read")  # type: ignore[untyped-decorator]
async def mark_notification_read_endpoint(notification_id: int) -> JSONResponse:
    """Mark a single notification as read.

    Args:
        notification_id: Notification PK.

    Returns:
        JSON acknowledgement.

    Raises:
        HTTPException: 404 if notification not found.
    """
    async with get_session() as db:
        ok = await q.mark_notification_read(db, notification_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Notification not found")
    return JSONResponse(content={"ok": True})


@router.post("/notifications/read-all")  # type: ignore[untyped-decorator]
async def mark_all_notifications_read_endpoint() -> JSONResponse:
    """Mark all unread notifications as read.

    Returns:
        JSON with the count of updated rows.
    """
    async with get_session() as db:
        count = await q.mark_all_notifications_read(db)
    return JSONResponse(content={"updated": count})


@router.delete("/notifications/{notification_id}", status_code=204)  # type: ignore[untyped-decorator]
async def delete_notification_endpoint(notification_id: int) -> None:
    """Delete a single notification.

    Args:
        notification_id: Notification PK.

    Raises:
        HTTPException: 404 if notification not found.
    """
    async with get_session() as db:
        ok = await q.delete_notification(db, notification_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Notification not found")


@router.get("/notifications/stream")  # type: ignore[untyped-decorator]
async def notification_stream() -> StreamingResponse:
    """SSE stream for real-time notification delivery.

    Clients connect with ``EventSource`` and receive JSON notification
    payloads as ``data:`` lines.  The connection stays open until the
    client disconnects.  A keep-alive comment is sent every 15 seconds
    to prevent proxy/CDN idle-timeout disconnects.

    Returns:
        Streaming SSE response.
    """
    from apme_gateway.notifications import sse_event_stream, subscribe, unsubscribe  # noqa: PLC0415

    queue = subscribe()

    async def _stream() -> AsyncIterator[str]:
        stream = sse_event_stream(queue)

        async def _next_chunk() -> str:
            return await anext(stream)

        pending_chunk: asyncio.Task[str] | None = None
        try:
            while True:
                if pending_chunk is None:
                    pending_chunk = asyncio.create_task(_next_chunk())
                done, _ = await asyncio.wait({pending_chunk}, timeout=15.0)
                if pending_chunk not in done:
                    yield ": keep-alive\n\n"
                    continue
                try:
                    chunk = pending_chunk.result()
                except StopAsyncIteration:
                    break
                pending_chunk = None
                yield chunk
        except asyncio.CancelledError:
            pass
        finally:
            if pending_chunk is not None:
                pending_chunk.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                    await pending_chunk
            with contextlib.suppress(Exception):
                await stream.aclose()
            unsubscribe(queue)

    return StreamingResponse(
        _stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
