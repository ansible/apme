"""Unit tests for daemon runtime modules with prior coverage gaps."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import grpc
import pytest


def _make_fake_servers() -> tuple[MagicMock, list[MagicMock]]:
    """Build a fake engine server plus validator servers.

    Returns:
        Tuple of engine server mock and list of validator server mocks.
    """
    engine_server = MagicMock()
    engine_server.wait_for_termination = AsyncMock(return_value=None)
    others = [MagicMock() for _ in range(6)]
    return engine_server, others


def test_check_grpc_health_rpc_error() -> None:
    """grpc.RpcError degrades to ok False with details."""

    class _RpcError(grpc.RpcError):
        def code(self) -> grpc.StatusCode:
            """Return unavailable code.

            Returns:
                Unavailable status code.
            """
            return grpc.StatusCode.UNAVAILABLE

        def details(self) -> str:
            """Return details string.

            Returns:
                Details string.
            """
            return "unavailable"

    from apme_engine.daemon import health_check

    channel = MagicMock()
    stub = MagicMock()
    stub.Health.side_effect = _RpcError()
    with patch("apme_engine.daemon.health_check.grpc.insecure_channel", return_value=channel):
        result = health_check.check_grpc_health("127.0.0.1:1", lambda _ch: stub, timeout=0.1)
    assert result["ok"] is False
    assert result["error"] == "unavailable"


def test_check_grpc_health_generic_error() -> None:
    """Generic exceptions degrade to ok False."""
    from apme_engine.daemon import health_check

    channel = MagicMock()
    stub = MagicMock()
    stub.Health.side_effect = ValueError("bad stub")
    with patch("apme_engine.daemon.health_check.grpc.insecure_channel", return_value=channel):
        result = health_check.check_grpc_health("127.0.0.1:1", lambda _ch: stub, timeout=0.1)
    assert result["ok"] is False
    assert "bad stub" in str(result["error"])


def test_check_http_health_http_error() -> None:
    """httpx.HTTPError maps to ok False."""
    import httpx

    from apme_engine.daemon import health_check

    with patch("apme_engine.daemon.health_check.httpx.Client", side_effect=httpx.ConnectError("refused")):
        result = health_check.check_http_health("http://127.0.0.1:8765", timeout=0.1)
    assert result["ok"] is False


def test_check_http_health_generic_error() -> None:
    """Generic exceptions map to ok False."""
    from apme_engine.daemon import health_check

    with patch("apme_engine.daemon.health_check.httpx.Client", side_effect=ValueError("bad client")):
        result = health_check.check_http_health("http://127.0.0.1:8765", timeout=0.1)
    assert result["ok"] is False


def test_check_http_health_success_ok() -> None:
    """HTTP 200 with ok body maps to ok True."""
    from apme_engine.daemon import health_check

    resp = MagicMock(status_code=200, text='{"status": "ok"}')
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.get.return_value = resp
    with patch("apme_engine.daemon.health_check.httpx.Client", return_value=client):
        result = health_check.check_http_health("http://127.0.0.1:8765", timeout=0.1)
    assert result["ok"] is True


def test_run_health_checks_uses_env_and_explicit(monkeypatch: pytest.MonkeyPatch) -> None:
    """Explicit args win; env vars override derived defaults.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import health_check

    seen: dict[str, str] = {}

    def _fake_grpc(addr: str, _factory: object, _timeout: float = 1.0, **_kwargs: object) -> dict[str, object]:
        seen.setdefault("grpc", addr)
        return {"ok": True, "status": "ok", "error": None, "latency_ms": 1.0}

    def _fake_http(url: str, _timeout: float = 1.0) -> dict[str, object]:
        seen["http"] = url
        return {"ok": True, "status": "ok", "error": None, "latency_ms": 1.0}

    monkeypatch.setenv("NATIVE_GRPC_ADDRESS", "10.0.0.1:50055")
    monkeypatch.delenv("OPA_GRPC_ADDRESS", raising=False)
    monkeypatch.delenv("ANSIBLE_GRPC_ADDRESS", raising=False)
    monkeypatch.delenv("APME_GALAXY_PROXY_URL", raising=False)
    with (
        patch.object(health_check, "check_grpc_health", side_effect=_fake_grpc),
        patch.object(health_check, "check_http_health", side_effect=_fake_http),
    ):
        results = health_check.run_health_checks("127.0.0.1:50051", opa_addr="9.9.9.9:50054", timeout=0.1)
    assert set(results) == {"engine", "native", "opa", "ansible", "galaxy_proxy"}
    assert seen["http"].startswith("http://")


def test_chunked_load_ignore_missing_returns_empty(tmp_path: Path) -> None:
    """Missing .apmeignore yields no patterns.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _load_apmeignore

    assert _load_apmeignore(tmp_path) == []


def test_chunked_load_ignore_parses_patterns(tmp_path: Path) -> None:
    """Comments and blanks are skipped.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _load_apmeignore

    (tmp_path / ".apmeignore").write_text("# comment\n\n*.log\nbuild/\n")
    assert _load_apmeignore(tmp_path) == ["*.log", "build/"]


def test_chunked_load_ignore_oserror_fails_scan(tmp_path: Path) -> None:
    """Unreadable .apmeignore fails the scan instead of dropping exclusions.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _load_apmeignore

    (tmp_path / ".apmeignore").write_text("*.log\n")
    with (
        patch("apme_engine.daemon.chunked_fs._read_file_beneath", side_effect=OSError("denied")),
        pytest.raises(OSError, match="denied"),
    ):
        _load_apmeignore(tmp_path)


def test_chunked_matches_ignore_branches() -> None:
    """Directory, glob, nested, part, and miss patterns behave."""
    from apme_engine.daemon.chunked_fs import _matches_ignore

    assert _matches_ignore("build/out.yml", ["build/"]) is True
    assert _matches_ignore("a.log", ["*.log"]) is True
    assert _matches_ignore("roles/x/tasks.yml", ["roles/*/tasks.yml"]) is True
    assert _matches_ignore("roles/x/tasks.yml", ["tasks.yml"]) is True
    assert _matches_ignore("play.yml", ["*.log", "build/"]) is False


def test_chunked_should_include_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Size, skip dirs, skip files, and extension gates filter correctly.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    root = tmp_path / "proj"
    root.mkdir()
    good = root / "play.yml"
    good.write_text("- hosts: all\n")
    assert chunked_fs._should_include(good, root) is True

    assert chunked_fs._should_include(root, root) is False

    monkeypatch.setattr(chunked_fs, "MAX_FILE_SIZE", 1)
    big = root / "big.yml"
    big.write_bytes(b"x" * 10)
    assert chunked_fs._should_include(big, root) is False
    monkeypatch.setattr(chunked_fs, "MAX_FILE_SIZE", 2 * 1024 * 1024)

    git_file = root / ".git" / "x.yml"
    git_file.parent.mkdir(parents=True, exist_ok=True)
    git_file.write_text("x\n")
    assert chunked_fs._should_include(git_file, root) is False

    travis = root / ".travis.yml"
    travis.write_text("x\n")
    assert chunked_fs._should_include(travis, root) is False

    assert chunked_fs._should_include(root / "other.txt", root) is False

    roles_txt = root / "roles" / "r" / "notes.txt"
    roles_txt.parent.mkdir(parents=True, exist_ok=True)
    roles_txt.write_text("hi\n")
    assert chunked_fs._should_include(roles_txt, root) is True

    assert chunked_fs._should_include(Path("/elsewhere/x.yml"), root) is False

    outside = tmp_path / "elsewhere" / "x.yml"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text("x\n")
    assert chunked_fs._should_include(outside, root) is False

    ignored = root / "skipme.yml"
    ignored.write_text("x\n")
    assert chunked_fs._should_include(ignored, root, ["skipme.yml"]) is False

    hosts = root / "hosts"
    hosts.write_text("[web]\nh\n")
    assert chunked_fs._should_include(hosts, root) is True
    inventory_file = root / "inventory"
    inventory_file.write_text("[web]\nh\n")
    assert chunked_fs._should_include(inventory_file, root) is True
    group_all = root / "group_vars" / "all"
    group_all.parent.mkdir(parents=True, exist_ok=True)
    group_all.write_text("color: blue\n")
    assert chunked_fs._should_include(group_all, root) is True
    host_var = root / "host_vars" / "h"
    host_var.parent.mkdir(parents=True, exist_ok=True)
    host_var.write_text("color: green\n")
    assert chunked_fs._should_include(host_var, root) is True
    extensionless_other = root / "notes"
    extensionless_other.write_text("x\n")
    assert chunked_fs._should_include(extensionless_other, root) is False


def test_chunked_should_include_stat_oserror(tmp_path: Path) -> None:
    """Stat failures exclude the file.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon import chunked_fs

    root = tmp_path / "proj"
    root.mkdir()
    target = MagicMock()
    target.is_file.return_value = True
    target.stat.side_effect = OSError("denied")
    target.relative_to.return_value = Path("a.yml")
    target.name = "a.yml"
    target.suffix = ".yml"
    assert chunked_fs._should_include(target, root) is False


def test_chunked_should_include_named_and_noext(tmp_path: Path) -> None:
    """Bare playbook names and no-extension roles files are included.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _should_include

    root = tmp_path / "proj"
    root.mkdir()
    named = root / "playbook"
    named.write_text("- hosts: all\n")
    assert _should_include(named, root) is True


def test_chunked_build_bundle_missing_raises(tmp_path: Path) -> None:
    """Nonexistent target raises FileNotFoundError.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    with pytest.raises(FileNotFoundError):
        build_scan_bundle(tmp_path / "nope")


def test_chunked_build_bundle_file_and_dir(tmp_path: Path) -> None:
    """Single-file and directory walks collect text and skip binary.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    single = tmp_path / "play.yml"
    single.write_text("- hosts: all\n")
    bundle = build_scan_bundle(single, scan_id="s1")
    assert bundle.scan_id == "s1"
    assert len(bundle.files) == 1

    root = tmp_path / "proj"
    (root / "roles" / "r").mkdir(parents=True)
    (root / "play.yml").write_text("- hosts: all\n")
    (root / "bin.dat").write_bytes(b"\x00\x01\x02binary")
    (root / "bad.yml").write_bytes(b"\x00\x01\x02binary")
    (root / ".git" / "x.yml").parent.mkdir(parents=True, exist_ok=True)
    (root / ".git" / "x.yml").write_text("skip\n")
    bundle2 = build_scan_bundle(root)
    paths = sorted(f.path for f in bundle2.files)
    assert "play.yml" in paths
    assert "bin.dat" not in paths
    assert "bad.yml" not in paths
    assert bundle2.scan_id != ""


def test_chunked_build_bundle_options(tmp_path: Path) -> None:
    """Options fields populate from kwargs.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme.v1.common_pb2 import GalaxyServerDef
    from apme.v1.engine_pb2 import RuleConfig
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    target = tmp_path / "play.yml"
    target.write_text("- hosts: all\n")
    bundle = build_scan_bundle(
        target,
        ansible_core_version="2.20",
        collection_specs=["ns.coll"],
        session_id="sess-1",
        galaxy_servers=[GalaxyServerDef(url="https://g.example")],
        rule_configs=[RuleConfig(rule_id="L001")],
        skip_collection_health=True,
        skip_dep_audit=True,
    )
    assert bundle.options.ansible_core_version == "2.20"
    assert list(bundle.options.collection_specs) == ["ns.coll"]
    assert bundle.options.session_id == "sess-1"
    assert bundle.options.skip_collection_health is True
    assert bundle.options.skip_dep_audit is True


def test_chunked_yield_empty_and_single(tmp_path: Path) -> None:
    """Empty bundle yields one terminal chunk; single file carries metadata.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import yield_scan_chunks

    root = tmp_path / "empty"
    root.mkdir()
    (root / "notes.txt").write_text("hello\n")
    chunks = list(yield_scan_chunks(root, scan_id="e1"))
    assert len(chunks) == 1
    assert chunks[0].last is True

    single = tmp_path / "one.yml"
    single.write_text("- hosts: all\n")
    chunks2 = list(yield_scan_chunks(single, scan_id="s2"))
    assert len(chunks2) == 1
    assert chunks2[0].scan_id == "s2"
    assert chunks2[0].last is True


def test_chunked_yield_splits_batches(tmp_path: Path) -> None:
    """Tiny chunk budget forces first/middle/last batch boundaries.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import yield_scan_chunks

    root = tmp_path / "proj"
    root.mkdir()
    for i in range(4):
        (root / f"p{i}.yml").write_text(f"- hosts: all #{i} " + "x" * 200 + "\n")
    chunks = list(yield_scan_chunks(root, scan_id="multi", chunk_max_bytes=100))
    assert len(chunks) >= 3
    assert chunks[0].scan_id == "multi"
    assert chunks[-1].last is True
    assert all(c.last is False for c in chunks[:-1])


def test_chunked_build_bundle_multi_target(tmp_path: Path) -> None:
    """Multiple targets merge into one bundle with common-root-relative paths.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    proj = tmp_path / "proj"
    (proj / "playbooks").mkdir(parents=True)
    (proj / "roles").mkdir(parents=True)
    (proj / "playbooks" / "a.yml").write_text("- hosts: all\n")
    (proj / "roles" / "b.yml").write_text("- hosts: all\n")
    bundle = build_scan_bundle(
        [proj / "playbooks", proj / "roles"],
        scan_id="m1",
    )
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["playbooks/a.yml", "roles/b.yml"]


def test_chunked_build_bundle_multi_target_missing(tmp_path: Path) -> None:
    """A missing entry in a multi-target list raises FileNotFoundError.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    ok = tmp_path / "ok.yml"
    ok.write_text("- hosts: all\n")
    with pytest.raises(FileNotFoundError):
        build_scan_bundle([ok, tmp_path / "nope.yml"])


def test_chunked_build_bundle_exclude_patterns(tmp_path: Path) -> None:
    """CLI --exclude patterns filter files alongside .apmeignore.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle, yield_scan_chunks

    root = tmp_path / "proj"
    (root / "tests").mkdir(parents=True)
    (root / "vendor").mkdir(parents=True)
    (root / "site.yml").write_text("- hosts: all\n")
    (root / "tests" / "t.yml").write_text("- hosts: all\n")
    (root / "vendor" / "lib.yml").write_text("- hosts: all\n")

    bundle = build_scan_bundle(root, exclude_patterns=["tests/", "vendor/*"])
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["site.yml"]

    chunks = list(yield_scan_chunks([root], exclude_patterns=["tests/", "vendor/*"]))
    assert sum(len(chunk.files) for chunk in chunks) == 1


def test_cli_targets_normalize_and_common_base(tmp_path: Path) -> None:
    """Target normalization accepts str/list; common base resolves correctly.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.cli._project_root import common_scan_base, normalize_targets

    assert normalize_targets(None) == ["."]
    assert normalize_targets("") == ["."]
    assert normalize_targets([]) == ["."]
    assert normalize_targets("playbooks/") == ["playbooks/"]
    assert normalize_targets(["a", "b"]) == ["a", "b"]

    single_dir = tmp_path / "proj"
    single_dir.mkdir()
    assert common_scan_base([str(single_dir)]) == single_dir.resolve()

    single_file = tmp_path / "play.yml"
    single_file.write_text("- hosts: all\n")
    assert common_scan_base([str(single_file)]) == tmp_path.resolve()

    (tmp_path / "pb").mkdir()
    (tmp_path / "rl").mkdir()
    base = common_scan_base([str(tmp_path / "pb"), str(tmp_path / "rl")])
    assert base == tmp_path.resolve()


def test_cli_parser_multi_target_and_exclude() -> None:
    """check/remediate/format accept multiple targets; check/remediate accept --exclude."""
    from apme_engine.cli.parser import build_parser

    parser = build_parser()
    args = parser.parse_args(["check", "playbooks/", "roles/", "--exclude", "tests/", "vendor/*"])
    assert args.target == ["playbooks/", "roles/"]
    assert args.exclude == ["tests/", "vendor/*"]

    args = parser.parse_args(["remediate", "a.yml", "--exclude", "tests/"])
    assert args.target == ["a.yml"]
    assert args.exclude == ["tests/"]

    args = parser.parse_args(["format", "a.yml", "b.yml"])
    assert args.target == ["a.yml", "b.yml"]

    args = parser.parse_args(["check"])
    assert args.target == ["."]
    assert args.exclude is None


def test_cli_parser_targets_before_exclude() -> None:
    """Targets-first ordering keeps positionals out of --exclude's greedy list."""
    from apme_engine.cli.parser import build_parser

    parser = build_parser()
    args = parser.parse_args(["check", ".", "--exclude", "tests/", "vendor/*"])
    assert args.target == ["."]
    assert args.exclude == ["tests/", "vendor/*"]
    args = parser.parse_args(["check", "--exclude", "tests/", "--", "playbooks/"])
    assert args.target == ["playbooks/"]
    assert args.exclude == ["tests/"]


def test_chunked_build_bundle_dedups_overlapping_targets(tmp_path: Path) -> None:
    """Duplicate and overlapping targets emit each file once.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    proj = tmp_path / "proj"
    (proj / "sub").mkdir(parents=True)
    (proj / "a.yml").write_text("- hosts: all\n")
    (proj / "sub" / "b.yml").write_text("- hosts: all\n")
    bundle = build_scan_bundle([proj, proj, proj / "a.yml"], scan_id="d1")
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["a.yml", "sub/b.yml"]


def test_chunked_build_bundle_merges_per_target_ignores(tmp_path: Path) -> None:
    """Each target subtree's .apmeignore applies in multi-target scans.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    proj_a = tmp_path / "projA"
    proj_b = tmp_path / "projB"
    (proj_a / "gen").mkdir(parents=True)
    (proj_b).mkdir(parents=True)
    (proj_a / "keep.yml").write_text("- hosts: all\n")
    (proj_a / "gen" / "skip.yml").write_text("- hosts: all\n")
    (proj_a / ".apmeignore").write_text("gen/\n")
    (proj_b / "other.yml").write_text("- hosts: all\n")
    bundle = build_scan_bundle([proj_a, proj_b])
    paths = sorted(f.path for f in bundle.files)
    assert "projA/keep.yml" in paths
    assert "projB/other.yml" in paths
    assert not [p for p in paths if p.startswith("projA/gen/")]


def test_chunked_per_target_ignore_does_not_leak_across_targets(tmp_path: Path) -> None:
    """A bare pattern in one target's .apmeignore must not suppress siblings.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    proj_a = tmp_path / "projA"
    proj_b = tmp_path / "projB"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "keep.yml").write_text("- hosts: all\n")
    (proj_a / ".apmeignore").write_text("keep.yml\n")
    (proj_b / "keep.yml").write_text("- hosts: all\n")
    (proj_b / "other.yml").write_text("- hosts: all\n")
    bundle = build_scan_bundle([proj_a, proj_b])
    paths = sorted(f.path for f in bundle.files)
    assert "projA/keep.yml" not in paths
    assert "projB/keep.yml" in paths
    assert "projB/other.yml" in paths


def test_chunked_cli_exclude_matches_target_relative_glob(tmp_path: Path) -> None:
    """--exclude globs match paths relative to each selected target scope.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    service = tmp_path / "repo" / "service"
    other = tmp_path / "repo" / "other"
    (service / "generated").mkdir(parents=True)
    other.mkdir(parents=True)
    (service / "generated" / "x.yml").write_text("- hosts: all\n")
    (service / "keep.yml").write_text("- hosts: all\n")
    (other / "keep.yml").write_text("- hosts: all\n")
    bundle = build_scan_bundle(
        [service, other],
        exclude_patterns=["generated/*.yml"],
    )
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["other/keep.yml", "service/keep.yml"]


def test_chunked_identical_ignore_pattern_kept_per_target(tmp_path: Path) -> None:
    """Target-local .apmeignore patterns are kept even when root has the same text.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    root = tmp_path / "repo"
    proj = root / "service"
    other = root / "other"
    (proj / "generated").mkdir(parents=True)
    other.mkdir(parents=True)
    (proj / "generated" / "skip.yml").write_text("- hosts: all\n")
    (proj / "keep.yml").write_text("- hosts: all\n")
    (other / "keep.yml").write_text("- hosts: all\n")
    (root / ".apmeignore").write_text("generated/\n")
    (proj / ".apmeignore").write_text("generated/\n")
    bundle = build_scan_bundle([proj, other])
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["other/keep.yml", "service/keep.yml"]


def test_chunked_overlapping_targets_use_originating_scope_ignore(tmp_path: Path) -> None:
    """Nested target ignores do not suppress files selected by a parent target.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    proj = tmp_path / "proj"
    nested = proj / "nested"
    nested.mkdir(parents=True)
    (proj / "a.yml").write_text("- hosts: all\n")
    (nested / "b.yml").write_text("- hosts: all\n")
    (nested / ".apmeignore").write_text("b.yml\n")
    bundle = build_scan_bundle([proj, nested / "b.yml"])
    paths = sorted(f.path for f in bundle.files)
    assert paths == ["a.yml", "nested/b.yml"]


def test_common_scan_base_guards(tmp_path: Path) -> None:
    """Empty, string, and single inputs resolve without raising.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.cli._project_root import common_scan_base

    assert common_scan_base([]) == Path(".").resolve()
    assert common_scan_base("whatever-missing") == Path("whatever-missing").resolve()
    single = tmp_path / "one.yml"
    single.write_text("- hosts: all\n")
    assert common_scan_base([str(single)]) == tmp_path.resolve()


def test_path_within_targets_file_and_dir(tmp_path: Path) -> None:
    """Selected files and directory descendants are authorized write scopes.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.cli._project_root import path_within_targets

    selected_dir = tmp_path / "selected"
    selected_dir.mkdir()
    child = selected_dir / "child.yml"
    child.write_text("- hosts: all\n")
    sibling = tmp_path / "sibling.yml"
    sibling.write_text("- hosts: all\n")
    assert path_within_targets([str(selected_dir)], child)
    assert not path_within_targets([str(selected_dir)], sibling)
    assert path_within_targets([str(sibling)], sibling)
    assert not path_within_targets([str(sibling)], child)


def test_common_scan_base_cross_drive_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Targets on separate filesystem roots raise FileNotFoundError.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import pytest

    from apme_engine.cli._project_root import common_scan_base

    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()

    def _fail_commonpath(_paths: list[str]) -> str:
        raise ValueError("different drives")

    monkeypatch.setattr("apme_engine.daemon.chunked_fs.os.path.commonpath", _fail_commonpath)
    with pytest.raises(FileNotFoundError, match="Targets share no common path"):
        common_scan_base([str(a), str(b)])


def test_resolve_within_base_rejects_escape(tmp_path: Path) -> None:
    """Absolute and parent-escaping bundle paths are rejected.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import pytest

    from apme_engine.cli._project_root import resolve_within_base

    assert resolve_within_base(tmp_path, "sub/a.yml") == (tmp_path.resolve() / "sub/a.yml").resolve()
    with pytest.raises(ValueError):
        resolve_within_base(tmp_path, "/etc/passwd")
    with pytest.raises(ValueError):
        resolve_within_base(tmp_path, "../escape.yml")


def test_chunked_build_bundle_cross_drive_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """build_scan_bundle maps commonpath ValueError to FileNotFoundError (finding #15).

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    import pytest

    from apme_engine.daemon.chunked_fs import build_scan_bundle

    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()

    def _fail_commonpath(_paths: list[str]) -> str:
        raise ValueError("different drives")

    monkeypatch.setattr("apme_engine.daemon.chunked_fs.os.path.commonpath", _fail_commonpath)
    with pytest.raises(FileNotFoundError, match="Targets share no common path"):
        build_scan_bundle([str(a), str(b)])


def test_grpc_sink_start_immediate_available() -> None:
    """First probe success skips retries but still starts health loop."""
    from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

    async def _run() -> GrpcReportingSink:
        sink = GrpcReportingSink("127.0.0.1:50051")
        channel = MagicMock()
        channel.close = AsyncMock(return_value=None)

        async def _fake_probe() -> None:
            sink._available = True

        with (
            patch("apme_engine.daemon.sinks.grpc_reporting.grpc.aio.insecure_channel", return_value=channel),
            patch("apme_engine.daemon.sinks.grpc_reporting.reporting_pb2_grpc.ReportingStub", return_value=MagicMock()),
            patch.object(GrpcReportingSink, "_probe", new=AsyncMock(side_effect=_fake_probe)),
            patch("apme_engine.daemon.sinks.grpc_reporting.asyncio.sleep", new=AsyncMock()),
        ):
            await sink.start()
            assert sink._health_task is not None
            await sink.stop()
            return sink

    # Bind helper before patching (closure above references it at call time).
    sink = asyncio.run(_run())
    assert sink._available is True


def test_grpc_sink_start_retries_then_warns() -> None:
    """Persistent probe failure warns and still launches the health loop."""
    from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

    async def _run() -> bool:
        sink = GrpcReportingSink("127.0.0.1:50051")
        channel = MagicMock()
        channel.close = AsyncMock(return_value=None)
        with (
            patch("apme_engine.daemon.sinks.grpc_reporting.grpc.aio.insecure_channel", return_value=channel),
            patch("apme_engine.daemon.sinks.grpc_reporting.reporting_pb2_grpc.ReportingStub", return_value=MagicMock()),
            patch.object(GrpcReportingSink, "_probe", new=AsyncMock(return_value=None)),
            patch("apme_engine.daemon.sinks.grpc_reporting.asyncio.sleep", new=AsyncMock(return_value=None)),
        ):
            await sink.start()
            task_ok = sink._health_task is not None
            await sink.stop()
            return task_ok and sink._available is False

    assert asyncio.run(_run()) is True


def test_grpc_sink_stop_without_resources() -> None:
    """Stop with no task/channel is a no-op."""

    async def _run() -> None:
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        await sink.stop()

    asyncio.run(_run())


def test_grpc_sink_stop_cancels_task() -> None:
    """Stop cancels the health loop and closes the channel."""

    async def _run() -> None:
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        channel = MagicMock()
        channel.close = AsyncMock(return_value=None)

        async def _never() -> None:
            await asyncio.sleep(60)

        sink._channel = channel
        sink._health_task = asyncio.ensure_future(_never())
        await asyncio.sleep(0)
        await sink.stop()
        channel.close.assert_awaited_once()

    asyncio.run(_run())


def test_grpc_sink_on_fix_no_stub_returns() -> None:
    """Missing stub drops the event silently."""

    async def _run() -> None:
        from apme.v1 import reporting_pb2
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        await sink.on_fix_completed(reporting_pb2.FixCompletedEvent(scan_id="s"))

    asyncio.run(_run())


def test_grpc_sink_on_fix_success_recovers() -> None:
    """Successful delivery flips a down endpoint back to available."""

    async def _run() -> None:
        from apme.v1 import reporting_pb2
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        sink._stub = MagicMock()
        sink._stub.ReportFixCompleted = AsyncMock(return_value=MagicMock())
        sink._available = False
        await sink.on_fix_completed(reporting_pb2.FixCompletedEvent(scan_id="s"))
        assert sink._available is True

    asyncio.run(_run())


def test_grpc_sink_on_fix_failure_marks_down() -> None:
    """Delivery failure marks the endpoint unavailable."""

    async def _run() -> None:
        from apme.v1 import reporting_pb2
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        sink._stub = MagicMock()
        sink._stub.ReportFixCompleted = AsyncMock(side_effect=RuntimeError("down"))
        sink._available = True
        await sink.on_fix_completed(reporting_pb2.FixCompletedEvent(scan_id="s"))
        assert sink._available is False

    asyncio.run(_run())


def test_grpc_sink_register_rules_branches() -> None:
    """Register covers no-stub, recovery, and failure paths."""

    async def _run() -> None:
        from apme.v1 import reporting_pb2
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        assert await sink.register_rules(reporting_pb2.RegisterRulesRequest()) is None

        stub = MagicMock()
        stub.RegisterRules = AsyncMock(return_value=MagicMock())
        sink._stub = stub
        sink._available = False
        resp = await sink.register_rules(reporting_pb2.RegisterRulesRequest())
        assert resp is not None
        assert sink._available is True

        stub.RegisterRules = AsyncMock(side_effect=RuntimeError("down"))
        sink._available = True
        assert await sink.register_rules(reporting_pb2.RegisterRulesRequest()) is None
        assert sink._available is False

    asyncio.run(_run())


def test_grpc_sink_probe_success_failure_cancelled() -> None:
    """Probe sets available, clears on error, and re-raises cancel."""

    async def _run() -> None:
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        sink._channel = MagicMock()
        sink._available = False
        with patch(
            "grpc_health.v1.health_pb2_grpc.HealthStub",
            return_value=MagicMock(Check=AsyncMock(return_value=MagicMock())),
        ):
            await sink._probe()
        assert sink._available is True

        sink._available = True
        with patch(
            "grpc_health.v1.health_pb2_grpc.HealthStub",
            return_value=MagicMock(Check=AsyncMock(side_effect=RuntimeError("down"))),
        ):
            await sink._probe()
        assert sink._available is False

        with (
            patch(
                "grpc_health.v1.health_pb2_grpc.HealthStub",
                return_value=MagicMock(Check=AsyncMock(side_effect=asyncio.CancelledError())),
            ),
            pytest.raises(asyncio.CancelledError),
        ):
            await sink._probe()

    asyncio.run(_run())


def test_grpc_sink_health_loop_probes_once() -> None:
    """Health loop sleeps then probes; cancellation stops it."""

    async def _run() -> None:
        from apme_engine.daemon.sinks.grpc_reporting import GrpcReportingSink

        sink = GrpcReportingSink("127.0.0.1:50051")
        calls: list[str] = []

        async def _fake_probe() -> None:
            calls.append("probe")
            raise asyncio.CancelledError

        sink._probe = _fake_probe  # type: ignore[method-assign]
        with (
            patch("apme_engine.daemon.sinks.grpc_reporting.asyncio.sleep", new=AsyncMock(return_value=None)),
            pytest.raises(asyncio.CancelledError),
        ):
            await sink._health_loop()
        assert calls == ["probe"]

    asyncio.run(_run())


def test_ansible_extract_task_nodes_branches() -> None:
    """Non-taskcall shapes are skipped; taskcalls are collected."""
    from apme_engine.engine.models import YAMLDict
    from apme_engine.validators.ansible import _extract_task_nodes

    assert _extract_task_nodes(None) == []
    assert _extract_task_nodes({"hierarchy": "nope"}) == []
    assert _extract_task_nodes({"hierarchy": ["nope"]}) == []
    assert _extract_task_nodes({"hierarchy": [{"nodes": "nope"}]}) == []
    task: YAMLDict = {"type": "taskcall", "module": "debug"}
    other: YAMLDict = {"type": "play", "name": "p"}
    payload: YAMLDict = {"hierarchy": [{"nodes": [task, other, "str"]}]}
    assert _extract_task_nodes(payload) == [task]


def test_ansible_build_lookup_branches() -> None:
    """Empty, corrupt, and misshapen graph payloads yield empty lookup."""
    import json as _json

    from apme_engine.validators.ansible import build_node_lookup

    assert build_node_lookup(b"") == {}
    assert build_node_lookup(b"not-json{{{") == {}
    assert build_node_lookup(_json.dumps({"nodes": "nope"}).encode()) == {}
    assert build_node_lookup(_json.dumps({"nodes": ["x"]}).encode()) == {}
    assert build_node_lookup(_json.dumps({"nodes": [{"id": "", "data": {}}]}).encode()) == {}
    assert (
        build_node_lookup(
            _json.dumps({"nodes": [{"id": "n1", "data": {"file_path": "", "line_start": 1, "line_end": 2}}]}).encode()
        )
        == {}
    )
    assert (
        build_node_lookup(
            _json.dumps(
                {"nodes": [{"id": "n1", "data": {"file_path": "a.yml", "line_start": "x", "line_end": 2}}]}
            ).encode()
        )
        == {}
    )
    assert (
        build_node_lookup(
            _json.dumps(
                {"nodes": [{"id": "n1", "data": {"file_path": "a.yml", "line_start": 0, "line_end": 0}}]}
            ).encode()
        )
        == {}
    )
