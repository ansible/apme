"""In-process coordination between scan persistence and operation finalization.

The Gateway's ``ReportingServicer`` persists a scan after the Engine emits
``FixCompleted``. Project-operation finalization waits for that row to exist.
Both run in the same Gateway process, so an ``asyncio.Event`` per scan avoids
polling the database while retaining a timeout for failed reporting.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict

_MAX_RECENT = 1024
_events: dict[str, asyncio.Event] = {}
_recently_persisted: OrderedDict[str, None] = OrderedDict()


def mark_scan_persisted(scan_id: str) -> None:
    """Signal waiters that ``scan_id`` has been committed.

    Args:
        scan_id: Persisted scan identifier.
    """
    _recently_persisted[scan_id] = None
    _recently_persisted.move_to_end(scan_id)
    while len(_recently_persisted) > _MAX_RECENT:
        _recently_persisted.popitem(last=False)
    event = _events.pop(scan_id, None)
    if event is not None:
        event.set()


async def wait_for_scan_persisted(scan_id: str, timeout: float) -> None:
    """Wait until ``scan_id`` is reported persisted, or time out.

    Args:
        scan_id: Scan identifier to wait for.
        timeout: Maximum seconds to wait; raises ``TimeoutError`` on expiry.
    """
    if scan_id in _recently_persisted:
        return
    event = _events.setdefault(scan_id, asyncio.Event())
    # Re-check after registering: a concurrent commit may have completed
    # between the recent-set check above and event creation.
    if scan_id in _recently_persisted:
        _events.pop(scan_id, None)
        return
    try:
        async with asyncio.timeout(timeout):
            await event.wait()
    finally:
        if _events.get(scan_id) is event:
            _events.pop(scan_id, None)
