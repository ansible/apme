"""Argument parsing for all CLI subcommands."""

from __future__ import annotations

import argparse

from apme_engine.cli.suppress_cmd import register_suppress_parser


def _add_session_arg(p: argparse.ArgumentParser) -> None:
    """Add the shared ``--session`` option.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--session",
        default=None,
        help="Session ID for venv reuse; [A-Za-z0-9_-] only (default: hash of project root)",
    )


def _add_ansible_version_arg(p: argparse.ArgumentParser) -> None:
    """Add the shared ansible-core version option.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--ansible-version",
        "--ansible-core-version",
        default=None,
        help="ansible-core version for validation (e.g. 2.18, 2.20)",
    )


def _add_collections_arg(p: argparse.ArgumentParser) -> None:
    """Add the shared collection-spec option.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--collections",
        nargs="*",
        default=None,
        help="Collection specs to make available (e.g. community.general:9.0.0)",
    )


def _add_skip_dep_scan_arg(p: argparse.ArgumentParser) -> None:
    """Add the shared dependency-validator opt-out.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--skip-dep-scan",
        action="store_true",
        default=False,
        help="Disable both dependency validators (collection health + Python audit)",
    )


def _add_skip_collection_scan_arg(p: argparse.ArgumentParser) -> None:
    """Add the collection-health opt-out.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--skip-collection-scan",
        action="store_true",
        default=False,
        help="Disable collection health scanning only",
    )


def _add_skip_python_audit_arg(p: argparse.ArgumentParser) -> None:
    """Add the Python CVE audit opt-out.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--skip-python-audit",
        action="store_true",
        default=False,
        help="Disable Python CVE audit only",
    )


def _add_rescan_deps_arg(p: argparse.ArgumentParser) -> None:
    """Add the dependency rescan cache-bust flag.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--rescan-deps",
        action="store_true",
        default=False,
        help="Force re-scanning installed dependencies, ignoring cached collection-health results (ADR-051)",
    )


def _add_show_suppressed_arg(p: argparse.ArgumentParser) -> None:
    """Add the suppressed-violation display toggle.

    Args:
        p: Parser to register the option on.
    """
    p.add_argument(
        "--show-suppressed",
        action="store_true",
        default=False,
        help="Include suppressed violations in output (ADR-055)",
    )


def _add_check_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``check`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── check ──
    check_p = subparsers.add_parser(
        "check",
        parents=[global_opts],
        help="Check: format + remediate (dry-run) — shows what would change",
        epilog="exit codes: 0 = no violations, 1 = violations found, 2 = error",
    )
    check_p.add_argument("target", nargs="*", default=["."], help="Path(s) to playbook, role, or project")
    check_p.add_argument("--exclude", nargs="*", default=None, help="Glob patterns to skip")
    check_p.add_argument("--diff", action="store_true", help="Show unified diffs of what remediate would change")
    check_output = check_p.add_mutually_exclusive_group()
    check_output.add_argument("--json", action="store_true", help="Output violations as JSON (includes diffs)")
    check_output.add_argument(
        "--sarif", action="store_true", help="Output violations as SARIF 2.1.0 JSON (for GitHub Code Scanning)"
    )
    _add_ansible_version_arg(check_p)
    _add_collections_arg(check_p)
    check_p.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="gRPC timeout in seconds (default: 300)",
    )
    _add_session_arg(check_p)
    _add_skip_dep_scan_arg(check_p)
    _add_skip_collection_scan_arg(check_p)
    _add_skip_python_audit_arg(check_p)
    _add_rescan_deps_arg(check_p)
    _add_show_suppressed_arg(check_p)


def _add_format_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``format`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── format ──
    fmt_p = subparsers.add_parser(
        "format",
        parents=[global_opts],
        help="Normalize YAML formatting (indentation, key order, jinja spacing)",
    )
    fmt_p.add_argument("target", nargs="*", default=["."], help="Path(s) to file or directory")
    fmt_p.add_argument("--apply", action="store_true", help="Write formatted files in place")
    fmt_p.add_argument("--check", action="store_true", help="Exit 1 if files would change (CI mode)")
    fmt_p.add_argument("--exclude", nargs="*", default=None, help="Glob patterns to skip")
    _add_session_arg(fmt_p)


def _add_remediate_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``remediate`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── remediate ──
    remediate_p = subparsers.add_parser(
        "remediate",
        parents=[global_opts],
        help="Remediate: format + auto-fix, writes changes to disk",
        epilog="exit codes: 0 = all clean, 1 = remaining violations, 2 = error",
    )
    remediate_p.add_argument("target", nargs="*", default=["."], help="Path(s) to file or directory")
    remediate_p.add_argument("--exclude", nargs="*", default=None, help="Glob patterns to skip")
    remediate_p.add_argument("--max-passes", type=int, default=5, help="Max convergence passes (default: 5)")
    _add_ansible_version_arg(remediate_p)
    _add_collections_arg(remediate_p)
    remediate_p.add_argument(
        "--timeout",
        type=int,
        default=None,
        help="Optional gRPC timeout cap in seconds (default: server adaptive budget)",
    )
    remediate_p.add_argument(
        "--auto-approve",
        action="store_true",
        default=False,
        help="Approve all proposals (Tier 1 and AI) without prompting (CI mode)",
    )
    remediate_p.add_argument(
        "--interactive",
        action="store_true",
        default=False,
        help="Require approval for Tier 1 deterministic fixes (Option C / ADR-062)",
    )
    remediate_p.add_argument(
        "--ai",
        action="store_true",
        default=False,
        help="Enable Tier 2 AI-assisted remediation",
    )
    remediate_p.add_argument(
        "--model",
        default=None,
        help=("AI model identifier (e.g. 'openai/gpt-4o'); falls back to APME_AI_MODEL env var"),
    )
    remediate_p.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Output structured data payloads as JSON",
    )
    _add_session_arg(remediate_p)
    _add_skip_dep_scan_arg(remediate_p)
    _add_skip_collection_scan_arg(remediate_p)
    _add_skip_python_audit_arg(remediate_p)
    _add_rescan_deps_arg(remediate_p)
    _add_show_suppressed_arg(remediate_p)


def _add_daemon_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``daemon`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── daemon ──
    daemon_p = subparsers.add_parser(
        "daemon",
        parents=[global_opts],
        help="Manage the local APME daemon (start/stop/status)",
    )
    daemon_sub = daemon_p.add_subparsers(dest="daemon_command", required=True)
    daemon_sub.add_parser("start", help="Start the local daemon")
    daemon_sub.add_parser("stop", help="Stop the local daemon")
    daemon_sub.add_parser("status", help="Show daemon status")


def _add_health_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``health-check`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── health-check ──
    health_p = subparsers.add_parser(
        "health-check",
        parents=[global_opts],
        help="Check health of the Engine and all downstream services",
    )
    health_p.add_argument("--timeout", type=float, default=5.0, help="Timeout per check (default: 5s)")
    health_p.add_argument("--json", action="store_true", help="Output as JSON")


def _add_sbom_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser], global_opts: argparse.ArgumentParser
) -> None:
    """Register the ``sbom`` subcommand.

    Args:
        subparsers: Root parser's subcommand registry.
        global_opts: Parser carrying the shared global options, used as a parent.
    """
    # ── sbom ──
    sbom_p = subparsers.add_parser(
        "sbom",
        parents=[global_opts],
        help="Generate SBOM for a project (via Gateway REST API)",
    )
    sbom_p.add_argument("project_id", help="Project identifier (UUID or name)")
    sbom_p.add_argument(
        "--format",
        default="cyclonedx",
        choices=["cyclonedx"],
        help="SBOM output format (default: cyclonedx)",
    )
    sbom_p.add_argument(
        "-o",
        "--output",
        default=None,
        help="Write SBOM to file instead of stdout",
    )
    sbom_p.add_argument(
        "--gateway-url",
        default=None,
        help="Gateway URL (default: $APME_GATEWAY_URL or http://localhost:8080)",
    )


def build_parser() -> argparse.ArgumentParser:
    """Build and return the CLI argument parser.

    Returns:
        Configured ArgumentParser.
    """
    parser = argparse.ArgumentParser(
        description="APME: Ansible Policy & Modernization Engine",
    )
    global_opts = argparse.ArgumentParser(add_help=False)
    global_opts.add_argument(
        "--na",
        "--no-ansi",
        action="store_true",
        default=False,
        dest="no_ansi",
        help="Disable ANSI color output",
    )
    global_opts.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="-v for summary + pipeline logs, -vv for full per-rule breakdown",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    _add_check_parser(subparsers, global_opts)
    _add_format_parser(subparsers, global_opts)
    _add_remediate_parser(subparsers, global_opts)
    _add_daemon_parser(subparsers, global_opts)
    _add_health_parser(subparsers, global_opts)
    _add_sbom_parser(subparsers, global_opts)
    # ── suppress ──
    register_suppress_parser(subparsers, global_opts)

    return parser
