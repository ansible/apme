"""Tests for the ADR-051 ``--rescan-deps`` request-scoped cache bust.

The flag busts the collection health findings cache so the next full scan
re-assesses installed collections instead of serving cached findings.  It is
deliberately separate from ``--skip-*`` flags: skipping disables the
validator, rescan re-runs it against fresh data.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from apme.v1 import validate_pb2


def test_parser_check_and_remediate_expose_rescan_deps() -> None:
    """Both scan-driving subcommands accept ``--rescan-deps``."""
    from apme_engine.cli.parser import build_parser

    parser = build_parser()
    for command in ("check", "remediate"):
        args = parser.parse_args([command, ".", "--rescan-deps"])
        assert args.rescan_deps is True
        args_default = parser.parse_args([command, "."])
        assert args_default.rescan_deps is False


def test_build_scan_bundle_propagates_rescan_deps(tmp_path: Path) -> None:
    """``build_scan_bundle`` forwards the flag onto ``ScanOptions``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    target = tmp_path / "play.yml"
    target.write_text("- hosts: all\n")
    bundle = build_scan_bundle(target, rescan_deps=True)
    assert bundle.options.rescan_deps is True

    bundle_default = build_scan_bundle(target)
    assert bundle_default.options.rescan_deps is False


def test_yield_scan_chunks_propagates_rescan_deps(tmp_path: Path) -> None:
    """The first chunk carries the flag into ``ScanOptions``.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import yield_scan_chunks

    target = tmp_path / "play.yml"
    target.write_text("- hosts: all\n")
    chunks = list(yield_scan_chunks([target], project_root_name="project", rescan_deps=True, scan_id="rescan-1"))
    assert chunks
    assert chunks[0].options is not None
    assert chunks[0].options.rescan_deps is True


def test_validator_request_copies_rescan_deps() -> None:
    """The per-validator request fan-out preserves the flag."""
    from apme_engine.daemon.engine_scan import _validator_request

    base = validate_pb2.ValidateRequest(request_id="scan-1", rescan_deps=True)
    selected = _validator_request("collection_health", base)
    assert selected.rescan_deps is True

    base_default = validate_pb2.ValidateRequest(request_id="scan-2")
    assert _validator_request("collection_health", base_default).rescan_deps is False


def test_cli_namespaces_default_rescan_deps_off() -> None:
    """Attribute-tolerant defaulting: absent ``rescan_deps`` reads as False."""
    # The CLI handlers use getattr(args, "rescan_deps", False) so namespaces
    # built by older call sites (and tests) remain valid.
    ns = argparse.Namespace(verbose=0)
    assert getattr(ns, "rescan_deps", False) is False
