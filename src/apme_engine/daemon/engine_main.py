"""Run the Engine daemon gRPC server."""

import asyncio
import contextlib
import os
import signal
import sys

import grpc

from apme_engine.daemon.engine_server import serve
from apme_engine.daemon.event_emitter import stop_sinks
from apme_engine.daemon.shutdown import STOP_GRACE_S as STOP_GRACE_S
from apme_engine.daemon.shutdown import gather_stop_tasks


def _install_sigterm_handler(
    server: grpc.aio.Server,
    loop: asyncio.AbstractEventLoop,
) -> list[asyncio.Task[None]]:
    """Stop the server gracefully on SIGTERM so the sink drain can run.

    Without a handler the default SIGTERM action kills the process before
    ``stop_sinks`` can drain in-flight reporting emissions (issue #537).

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
        stop_tasks.append(loop.create_task(server.stop(grace=STOP_GRACE_S), name="engine-stop"))

    with contextlib.suppress(NotImplementedError, RuntimeError):
        loop.add_signal_handler(signal.SIGTERM, _request_stop)
    return stop_tasks


async def _run(listen: str) -> None:
    """Start the Engine daemon server and wait for termination.

    Args:
        listen: Host:port address to bind (e.g. 0.0.0.0:50051).
    """
    server = await serve(listen)
    sys.stderr.write(f"Engine daemon listening on {listen}\n")
    sys.stderr.flush()
    stop_tasks = _install_sigterm_handler(server, asyncio.get_running_loop())
    try:
        await server.wait_for_termination()
    finally:
        # A cancelled stop task is tolerated, but cancellation of this daemon
        # task must still propagate and a real stop failure must surface.  The
        # drain sits in a nested finally so it runs even when that await
        # raises: sinks must be stopped on every shutdown path.
        try:
            await gather_stop_tasks(*stop_tasks)
        finally:
            await stop_sinks()


def main() -> None:
    """Entry point: run Engine daemon gRPC server until interrupted.

    Uses APME_ENGINE_LISTEN for bind address. Exits with code 1 on failure.
    """
    from apme_engine.log_bridge import install_handler
    from apme_engine.observability import setup_otel, shutdown_otel

    install_handler()
    setup_otel(service_name=os.environ.get("OTEL_SERVICE_NAME", "apme-engine"))

    listen = os.environ.get("APME_ENGINE_LISTEN", "0.0.0.0:50051")
    try:
        asyncio.run(_run(listen))
    except Exception:  # noqa: BLE001 — top-level daemon boundary must surface any failure
        sys.stderr.write("Engine daemon failed: [REDACTED]\n")
        sys.stderr.flush()
        sys.exit(1)
    finally:
        shutdown_otel()


if __name__ == "__main__":
    main()
