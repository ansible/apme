"""Health-check subcommand: probe Engine aggregate health."""

from __future__ import annotations

import argparse
import json
import sys

import grpc

from apme.v1 import engine_pb2_grpc
from apme.v1.common_pb2 import HealthRequest
from apme_engine.cli.discovery import resolve_engine
from apme_engine.daemon.health_status import status_is_ok

# Cap on the padded width of the status column in text output; longer
# statuses still print in full, they simply extend past the column.
_STATUS_COLUMN_MAX = 32


def _display_text(status: str) -> str:
    """Render a status on a single printable line for text output.

    Non-printable characters (newlines, tabs, terminal control and
    bidi/formatting sequences) become spaces so a raw status can never
    forge or reorder output rows. Uses the same printability rule as
    :func:`apme_engine.daemon.health_status.status_is_ok`; the JSON view
    keeps raw values.

    Args:
        status: Raw status string to render.

    Returns:
        Single-line printable rendering of ``status``.
    """
    return "".join(ch if ch.isprintable() else " " for ch in status)


def run_health_check(args: argparse.Namespace) -> None:
    """Execute the health-check subcommand.

    Args:
        args: Parsed CLI arguments.
    """
    channel, addr = resolve_engine(args)
    stub = engine_pb2_grpc.EngineStub(channel)  # type: ignore[no-untyped-call]

    timeout = getattr(args, "timeout", 5.0)
    try:
        resp = stub.Health(HealthRequest(), timeout=timeout)
    except grpc.RpcError as e:
        if args.json:
            print(json.dumps({"engine": {"status": f"error: {e}", "address": addr}}))
        else:
            sys.stderr.write(f"Engine ({addr}): error - {e}\n")
        sys.exit(1)
    finally:
        channel.close()

    results: dict[str, dict[str, str]] = {
        "engine": {"status": resp.status, "address": addr},
    }
    for svc in resp.downstream:
        results[svc.name] = {"status": svc.status, "address": svc.address}

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        # Text view: statuses render on a single printable line and the
        # padding that aligns the address column is bounded; full detail is
        # preserved (long rows simply extend past the column).
        sanitized = {name: _display_text(info["status"]) for name, info in results.items()}
        longest = max((len(text) for text in sanitized.values()), default=0)
        status_width = max(10, min(longest, _STATUS_COLUMN_MAX))
        for name, info in results.items():
            address = info.get("address", "")
            ok = status_is_ok(info["status"])
            symbol = "\u2714" if ok else "\u2718"
            sys.stdout.write(f"  {symbol} {name:15s} {sanitized[name]:{status_width}s} {address}\n")

    all_ok = all(status_is_ok(info["status"]) for info in results.values())
    if not all_ok:
        sys.exit(1)
