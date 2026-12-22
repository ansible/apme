"""Tests for session management and FixSession bidirectional stream (ADR-028)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, patch

from apme.v1.common_pb2 import ProgressUpdate
from apme.v1.engine_pb2 import (
    SessionEvent,
)
from apme_engine.daemon.session import (
    SessionState,
)


async def test_concurrent_replays_share_pending_file_reassessment() -> None:
    """Concurrent resumes run a pending AI continuation only once."""
    from apme_engine.daemon.engine_server import EngineServicer

    session = SessionState(session_id="concurrent-reassessment", status=2)
    session.pending_file_reassessment = "ai"
    entered = asyncio.Event()
    release = asyncio.Event()
    refresh = AsyncMock()
    transitions = 0

    async def reassess(_session: SessionState) -> None:
        entered.set()
        await release.wait()

    async def enter_ai(_self: EngineServicer, current: SessionState) -> AsyncIterator[SessionEvent]:
        nonlocal transitions
        transitions += 1
        current.status = 4
        current.awaiting_ai_triage = True
        yield SessionEvent(progress=ProgressUpdate(message="AI gate"))

    refresh.side_effect = reassess
    servicer = EngineServicer()

    async def replay() -> list[SessionEvent]:
        return [event async for event in servicer._session_replay_state(session)]

    with (
        patch("apme_engine.daemon.engine_server._refresh_session_file_violations", refresh),
        patch.object(EngineServicer, "_session_enter_ai_phase", enter_ai),
    ):
        first = asyncio.create_task(replay())
        await entered.wait()
        second = asyncio.create_task(replay())
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(first, second)
    refresh.assert_awaited_once_with(session)
    assert transitions == 1
    assert not session.pending_file_reassessment
