"""Shutdown timing policy shared by daemon entry points (issue #537).

Daemon shutdown has two bounded phases: stopping the servers (grace for
active RPCs and proxy requests) and draining already-scheduled reporting
emissions.  A process that waits for a daemon to exit must allow both phases
before force-killing it, otherwise an in-flight best-effort report is lost.

The gRPC server and the Galaxy Proxy are asked to stop together, so their
grace periods overlap and the total budget only needs the longer one.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

import grpc

#: Grace given to active RPCs when a gRPC server is stopped for shutdown.
#: Session streams get a chance to finish; anything still running afterwards
#: is cancelled so shutdown stays bounded.
STOP_GRACE_S = 10.0

#: Grace given to the Galaxy Proxy (Uvicorn) to finish active requests.
#: Requested at the same time as the gRPC server stop, so it overlaps
#: ``STOP_GRACE_S`` rather than extending the total shutdown budget.
PROXY_STOP_GRACE_S = STOP_GRACE_S

#: Upper bound for draining scheduled reporting emissions.  Must cover the
#: longest reporting RPC deadline (the streamed path, 120 s; ADR-020).
EMIT_DRAIN_TIMEOUT_S = 120.0

#: Margin on top of both phases before a waiting parent force-kills.
FORCE_KILL_MARGIN_S = 10.0

#: Total time a parent allows for a daemon to shut down gracefully.
SHUTDOWN_TIMEOUT_S = STOP_GRACE_S + EMIT_DRAIN_TIMEOUT_S + FORCE_KILL_MARGIN_S


async def gather_stop_tasks(*tasks: asyncio.Task[object]) -> None:
    """Await shutdown tasks, tolerating cancellation but not failures.

    Plain ``await task`` propagates cancellation of the daemon itself, but
    suppressing ``CancelledError`` around it hides that cancellation.
    ``asyncio.gather(..., return_exceptions=True)`` fixes the second problem
    yet hides real stop failures.  Shielding each task keeps both behaviors:
    a task cancelled during shutdown is routine, cancellation of the caller
    still propagates, and any other exception is re-raised.

    Args:
        *tasks: Stop tasks created by the shutdown path.

    Raises:
        asyncio.CancelledError: When the caller is cancelled; a task's own
            cancellation is tolerated.
    """
    for task in tasks:
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise


def install_sigterm_handler(
    server: grpc.aio.Server,
    loop: asyncio.AbstractEventLoop,
) -> list[asyncio.Task[None]]:
    """Stop the server gracefully on SIGTERM.

    Without a handler the default SIGTERM action kills the process before
    ``stop_sinks`` can drain in-flight reporting emissions (issue #537).  A
    process that runs as PID 1 in a container has no default action at all:
    it ignores SIGTERM until the runtime kills it.

    Args:
        server: Serving gRPC server to stop.
        loop: Running event loop that owns the signal handler.

    Returns:
        Strong references to the stop tasks created by the handler.
    """
    stop_tasks: list[asyncio.Task[None]] = []

    def _request_stop() -> None:
        if stop_tasks:
            return
        stop_tasks.append(loop.create_task(server.stop(grace=STOP_GRACE_S), name="grpc-stop"))

    with contextlib.suppress(NotImplementedError, RuntimeError):
        loop.add_signal_handler(signal.SIGTERM, _request_stop)
    return stop_tasks


async def serve_until_stopped(server: grpc.aio.Server) -> None:
    """Wait for a gRPC server to terminate, stopping it gracefully on SIGTERM.

    Args:
        server: Serving gRPC server.
    """
    stop_tasks = install_sigterm_handler(server, asyncio.get_running_loop())
    try:
        await server.wait_for_termination()
    finally:
        await gather_stop_tasks(*stop_tasks)
