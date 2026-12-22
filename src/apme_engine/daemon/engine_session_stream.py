"""Engine FixSession stream, upload, and remediation orchestration."""

from __future__ import annotations

from apme_engine.daemon.engine_session_protocol import SessionProtocolMixin
from apme_engine.daemon.engine_session_remediation import SessionRemediationMixin


class EngineSessionStreamMixin(SessionProtocolMixin, SessionRemediationMixin):
    """Combined FixSession protocol and remediation mixin."""
