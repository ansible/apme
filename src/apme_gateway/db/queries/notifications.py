"""Gateway database queries: notifications domain."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import cast, overload

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.ext.asyncio import AsyncSession

from apme_gateway.db.models import (
    Notification,
)

logger = logging.getLogger("apme_gateway.db.queries")


@overload
async def insert_notification(
    db: AsyncSession,
    *,
    type: str,
    title: str,
    message: str = "",
    variant: str = "info",
    project_id: str | None = None,
    scan_id: None = None,
    link: str = "",
) -> Notification: ...


@overload
async def insert_notification(
    db: AsyncSession,
    *,
    type: str,
    title: str,
    message: str = "",
    variant: str = "info",
    project_id: str | None = None,
    scan_id: str,
    link: str = "",
) -> Notification | None: ...


async def insert_notification(
    db: AsyncSession,
    *,
    type: str,
    title: str,
    message: str = "",
    variant: str = "info",
    project_id: str | None = None,
    scan_id: str | None = None,
    link: str = "",
) -> Notification | None:
    """Insert a notification once per scan and type.

    For scan-associated notifications, PostgreSQL uses the unique
    ``(scan_id, type)`` index to make concurrent inserts idempotent. A ``None``
    result means a matching notification already exists or won a concurrent
    insert.

    Args:
        db: Active async database session.
        type: Event category.
        title: Short headline.
        message: Body text.
        variant: PatternFly alert variant.
        project_id: Optional project FK.
        scan_id: Optional scan FK.
        link: Client-side route for click-through.

    Returns:
        The new row, or ``None`` when another transaction already inserted it.

    Raises:
        RuntimeError: If an inserted notification cannot be loaded.
    """
    now = datetime.now(tz=UTC).isoformat()
    values = {
        "type": type,
        "title": title,
        "message": message,
        "variant": variant,
        "project_id": project_id,
        "scan_id": scan_id,
        "link": link,
        "created_at": now,
        "read": False,
    }

    if scan_id is not None:
        statement = postgresql_insert(Notification).values(**values)
        if type == "scan_complete" and project_id is not None:
            statement = statement.on_conflict_do_update(
                index_elements=[Notification.scan_id, Notification.type],
                set_={
                    "title": statement.excluded.title,
                    "message": statement.excluded.message,
                    "variant": statement.excluded.variant,
                    "project_id": statement.excluded.project_id,
                    "link": statement.excluded.link,
                    "created_at": statement.excluded.created_at,
                    "read": False,
                },
                where=Notification.project_id.is_(None),
            )
        else:
            statement = statement.on_conflict_do_nothing(index_elements=[Notification.scan_id, Notification.type])
        result = await db.execute(statement.returning(Notification.id))
        notification_id = result.scalar_one_or_none()
        if notification_id is None:
            return None
        notification = cast("Notification | None", await db.get(Notification, notification_id))
        if notification is None:
            raise RuntimeError("Inserted notification could not be loaded")
        return notification

    notif = Notification(**values)
    db.add(notif)
    await db.flush()
    return notif


async def list_notifications(
    db: AsyncSession,
    *,
    limit: int = 50,
    offset: int = 0,
    unread_only: bool = False,
) -> tuple[list[Notification], int]:
    """Return notifications ordered newest-first.

    Args:
        db: Active async database session.
        limit: Page size.
        offset: Row offset.
        unread_only: When True, return only unread notifications.

    Returns:
        Tuple of (notification rows, total count).
    """
    filters = []
    if unread_only:
        filters.append(Notification.read.is_(False))

    count_stmt = select(func.count()).select_from(Notification).where(*filters)
    total = cast(int, (await db.execute(count_stmt)).scalar_one())

    stmt = (
        select(Notification)
        .where(*filters)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    return list(result.scalars().all()), total


async def mark_notification_read(
    db: AsyncSession,
    notification_id: int,
    *,
    read: bool = True,
) -> bool:
    """Set the read flag on a single notification.

    Args:
        db: Active async database session.
        notification_id: PK of the notification.
        read: Target read state.

    Returns:
        True if the row was found and updated.
    """
    stmt = update(Notification).where(Notification.id == notification_id).values(read=read)
    result = await db.execute(stmt)
    await db.commit()
    return bool(result.rowcount)


async def mark_all_notifications_read(db: AsyncSession) -> int:
    """Mark every unread notification as read.

    Args:
        db: Active async database session.

    Returns:
        Number of rows updated.
    """
    stmt = update(Notification).where(Notification.read.is_(False)).values(read=True)
    result = await db.execute(stmt)
    await db.commit()
    return cast(int, result.rowcount)


async def delete_notification(db: AsyncSession, notification_id: int) -> bool:
    """Delete a single notification.

    Args:
        db: Active async database session.
        notification_id: PK of the notification.

    Returns:
        True if the row was found and deleted.
    """
    stmt = select(Notification).where(Notification.id == notification_id)
    result = await db.execute(stmt)
    row = result.scalar_one_or_none()
    if row is None:
        return False
    await db.delete(row)
    await db.commit()
    return True
