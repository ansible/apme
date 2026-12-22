"""State shared by the Engine gRPC servicer mixins."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from apme_engine.daemon.session import SessionStore
from apme_engine.venv_manager.session import VenvSessionManager


class EngineServicerState:
    """Mutable attributes initialized by the original EngineServicer class.

    Kept as a shared base so each mixin can be type-checked independently.
    """

    _venv_mgr: VenvSessionManager | None = None
    _galaxy_proxy_cfg_lock: asyncio.Lock | None = None
    _session_store: SessionStore | None = None

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any:  # type: ignore[explicit-any]
            """Declare cross-mixin methods for static type checking only.

            Args:
                name: Attribute or method name looked up on the composed servicer.

            Returns:
                The resolved mixin member.
            """
            ...
