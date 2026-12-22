"""URL label sanitization shared by Galaxy Proxy modules."""

from __future__ import annotations

from urllib.parse import urlsplit


def safe_server_label(raw_url: str) -> str:
    """Return an upstream server label without credentials or URL details.

    Args:
        raw_url: Upstream server URL.

    Returns:
        Host and port label suitable for operational logs.
    """
    parsed = urlsplit(raw_url)
    if not parsed.hostname:
        return "unknown"
    try:
        return f"{parsed.hostname}:{parsed.port}" if parsed.port else parsed.hostname
    except ValueError:
        return "unknown"
