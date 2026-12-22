"""Logging configuration and convenience functions for the APME engine stack."""

from __future__ import annotations

import logging
import sys

_logger: logging.Logger | None = None
_handler: logging.Handler | None = None
_silent: bool = False


class _SilentFilter(logging.Filter):
    """Drop records while the engine logger is silenced.

    Attached only to the handler installed by ``set_logger_channel`` so a
    silent scan suppresses the engine's own stream output without touching
    handlers configured by the embedding application.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Emit the record unless the engine logger is silenced.

        Args:
            record: Log record being processed by the handler.

        Returns:
            True when the record should be written to the stream.
        """
        return not _silent


log_level_map = {
    "error": logging.ERROR,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "debug": logging.DEBUG,
}


def set_logger_channel(channel: str = "") -> bool:
    """Configure the module logger with a channel name and stderr handler.

    Idempotent: if the module logger has already been configured, subsequent
    calls are no-ops. If the underlying stdlib logger (or any ancestor in the
    hierarchy) already has handlers — e.g. configured by the embedding
    application via basicConfig() or dictConfig() — no new handler is added
    and the caller's configuration is preserved.

    Logs are diagnostics, so the default handler writes to stderr; stdout is
    reserved for scan results and other data output (ADR-033). The handler
    carries a ``_SilentFilter`` so ``set_silent(True)`` can suppress it.

    Args:
        channel: Logger name (e.g. module path). Empty for root logger.

    Returns:
        True if this call installed a fresh handler, False if the logger was
        already configured (either by a prior call or by the embedding
        application's hierarchy).
    """
    global _logger, _handler
    if _logger is not None:
        return False
    _logger = logging.getLogger(channel)
    if _logger.hasHandlers():
        return False
    handler = logging.StreamHandler(sys.stderr)
    formatter = logging.Formatter("%(levelname)s:%(name)s:%(message)s")
    handler.setFormatter(formatter)
    handler.addFilter(_SilentFilter())
    _handler = handler
    _logger.addHandler(handler)
    _logger.propagate = False
    return True


def set_silent(silent: bool) -> None:
    """Suppress or restore output from the shim-installed default handler.

    Silent scans must not write log output while scan results are produced
    on stdout. Only the handler installed by ``set_logger_channel`` is
    silenced; handlers configured by the embedding application keep
    receiving records so their configuration is preserved.

    Args:
        silent: True to suppress the default handler's output, False to
            restore it.
    """
    global _silent
    _silent = silent


def is_configured() -> bool:
    """Return whether the module logger has been initialized.

    Returns:
        True if the logger has been set up via set_logger_channel().
    """
    return _logger is not None


def set_log_level(level_str: str = "info") -> None:
    """Set the log level for the module logger.

    Args:
        level_str: Level name: "error", "warning", "info", or "debug".
    """
    global _logger
    level = log_level_map.get(level_str.lower())
    if _logger is not None and level is not None:
        _logger.setLevel(level)


def exception(*args: object, **kwargs: object) -> None:
    """Log an exception with traceback. No-op if logger not configured.

    Args:
        *args: Positional args passed to logger.exception.
        **kwargs: Keyword args passed to logger.exception.
    """
    if _logger is not None:
        _logger.exception(*args, **kwargs)  # type: ignore[arg-type]


def error(*args: object, **kwargs: object) -> None:
    """Log an error message. No-op if logger not configured.

    Args:
        *args: Positional args passed to logger.error.
        **kwargs: Keyword args passed to logger.error.
    """
    if _logger is not None:
        _logger.error(*args, **kwargs)  # type: ignore[arg-type]


def warning(*args: object, **kwargs: object) -> None:
    """Log a warning message. No-op if logger not configured.

    Args:
        *args: Positional args passed to logger.warning.
        **kwargs: Keyword args passed to logger.warning.
    """
    if _logger is not None:
        _logger.warning(*args, **kwargs)  # type: ignore[arg-type]


def info(*args: object, **kwargs: object) -> None:
    """Log an info message. No-op if logger not configured.

    Args:
        *args: Positional args passed to logger.info.
        **kwargs: Keyword args passed to logger.info.
    """
    if _logger is not None:
        _logger.info(*args, **kwargs)  # type: ignore[arg-type]


def debug(*args: object, **kwargs: object) -> None:
    """Log a debug message. No-op if logger not configured.

    Args:
        *args: Positional args passed to logger.debug.
        **kwargs: Keyword args passed to logger.debug.
    """
    if _logger is not None:
        _logger.debug(*args, **kwargs)  # type: ignore[arg-type]
