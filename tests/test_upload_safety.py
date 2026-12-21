"""Regression tests for scan upload symlink rejection and Gateway upload caps."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from apme_engine.daemon.chunked_fs import _should_include, build_scan_bundle
from apme_engine.daemon.engine_upload import (
    SESSION_MAX_UPLOAD_BYTES_DEFAULT,
    SESSION_MAX_UPLOAD_FILES_DEFAULT,
    session_max_upload_bytes,
    session_max_upload_files,
)


class _UploadWebSocket:
    """Minimal WebSocket mock for upload message tests."""

    def __init__(self, messages: list[dict[str, object]]) -> None:
        """Store messages in reverse for pop-order receive semantics.

        Args:
            messages: Incoming messages in delivery order.
        """
        self._incoming = list(reversed(messages))
        self.sent: list[dict[str, object]] = []

    async def receive_json(self) -> dict[str, object]:
        """Return the next queued message.

        Returns:
            Next message dictionary.

        Raises:
            Exception: When no queued messages remain.
        """
        if not self._incoming:
            raise Exception("No more messages")  # noqa: TRY002
        return self._incoming.pop()

    async def send_json(self, data: dict[str, object]) -> None:
        """Record a sent JSON payload.

        Args:
            data: Message sent to the client.
        """
        self.sent.append(data)


def _file_message(path: str, content: bytes) -> dict[str, object]:
    """Build a base64 file upload WebSocket message.

    Args:
        path: Relative upload path.
        content: Raw file bytes.

    Returns:
        JSON-serializable file message.
    """
    return {"type": "file", "path": path, "content": base64.b64encode(content).decode()}


def test_scan_bundle_skips_symlink_file_and_directory(tmp_path: Path) -> None:
    """Symlinked files and directories are not uploaded from a scanned repo.

    Args:
        tmp_path: Pytest temporary directory.
    """
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret"
    secret.write_text("TOP-SECRET-HOST-FILE\n")
    outside_dir = outside / "dir"
    outside_dir.mkdir()
    (outside_dir / "host.yml").write_text("HOST-SECRET-YAML\n")

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    (repo / "leaked.yml").symlink_to(secret)
    (repo / "internal-alias.yml").symlink_to(repo / "play.yml")
    (repo / "linked-dir").symlink_to(outside_dir, target_is_directory=True)

    bundle = build_scan_bundle(repo)
    paths = {f.path for f in bundle.files}
    assert paths == {"play.yml"}
    assert all(b"TOP-SECRET" not in f.content for f in bundle.files)
    assert all(b"HOST-SECRET" not in f.content for f in bundle.files)


def test_should_include_rejects_symlink_file(tmp_path: Path) -> None:
    """The include filter rejects a symlinked file entry directly.

    Args:
        tmp_path: Pytest temporary directory.
    """
    outside = tmp_path / "secret.yml"
    outside.write_text("- hosts: all\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    link = repo / "leaked.yml"
    link.symlink_to(outside)

    assert _should_include(link, repo) is False


def test_read_file_beneath_rejects_symlink_components(tmp_path: Path) -> None:
    """The no-follow reader rejects final and intermediate symlinks at open.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _read_file_beneath

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret = outside_dir / "secret.yml"
    secret.write_text("TOP-SECRET\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "linked").symlink_to(outside_dir, target_is_directory=True)
    (repo / "leaked.yml").symlink_to(secret)

    with pytest.raises(OSError):
        _read_file_beneath(repo, Path("linked/secret.yml"))
    with pytest.raises(OSError):
        _read_file_beneath(repo, Path("leaked.yml"))


def test_scan_bundle_rejects_direct_symlink_file_target(tmp_path: Path) -> None:
    """A directly supplied symlink file target is rejected, not dereferenced.

    Args:
        tmp_path: Pytest temporary directory.
    """
    secret = tmp_path / "outside" / "secret"
    secret.parent.mkdir()
    secret.write_text("TOP-SECRET\n")
    link = tmp_path / "leaked.yml"
    link.symlink_to(secret)

    with pytest.raises(ValueError, match="symlink"):
        build_scan_bundle(link)


def test_scan_bundle_rejects_symlinked_path_components(tmp_path: Path) -> None:
    """Direct targets reached through a symlinked directory are rejected.

    Args:
        tmp_path: Pytest temporary directory.
    """
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    secret = outside_dir / "secret.yml"
    secret.write_text("- hosts: all\n")
    link_dir = tmp_path / "linked"
    link_dir.symlink_to(outside_dir, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        build_scan_bundle(link_dir)
    with pytest.raises(ValueError, match="symlink"):
        build_scan_bundle(link_dir / "secret.yml")


def test_scan_bundle_rejects_symlink_in_multi_target_list(tmp_path: Path) -> None:
    """A symlink target beside a directory target cannot escape containment.

    Args:
        tmp_path: Pytest temporary directory.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    secret = tmp_path / "secret.yml"
    secret.write_text("TOP-SECRET\n")
    leak = repo / "leaked.yml"
    leak.symlink_to(secret)

    with pytest.raises(ValueError, match="symlink"):
        build_scan_bundle([repo, leak])


def test_scan_bundle_rejects_symlink_swap_before_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A file swapped for a symlink after filtering is skipped on read.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    secret = tmp_path / "outside.yml"
    secret.write_text("TOP-SECRET\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    play = repo / "play.yml"
    play.write_text("- hosts: all\n")

    original = chunked_fs._should_include
    swapped = False

    def swap_after_include(path: Path, root: Path, ignore_patterns: list[str] | None = None) -> bool:
        """Swap the file for a symlink right after the include check.

        Args:
            path: Candidate file path.
            root: Project root path.
            ignore_patterns: Optional ignore patterns.

        Returns:
            Original include decision.
        """
        nonlocal swapped
        result = original(path, root, ignore_patterns)
        if result and path == play and not swapped:
            play.unlink()
            play.symlink_to(secret)
            swapped = True
        return result

    monkeypatch.setattr(chunked_fs, "_should_include", swap_after_include)

    bundle = build_scan_bundle(repo)
    assert swapped is True
    assert bundle.files == []


def test_scan_bundle_rejects_explicit_target_swapped_during_resolution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A target swapped for a symlink while resolving fails the no-follow open.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    secret = tmp_path / "outside.yml"
    secret.write_text("TOP-SECRET\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    play = repo / "play.yml"
    play.write_text("- hosts: all\n")

    real_open = os.open
    swapped = False

    def swapping_open(
        path: str | os.PathLike[str],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        """Swap the target for a symlink just before the final open.

        Args:
            path: Path passed to os.open.
            flags: Open flags.
            mode: Optional creation mode.
            dir_fd: Optional directory descriptor.

        Returns:
            Open file descriptor.
        """
        nonlocal swapped
        if not swapped and path == "play.yml" and dir_fd is not None:
            play.unlink()
            play.symlink_to(secret)
            swapped = True
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(chunked_fs, "_require_safe_traversal_support", lambda: None)
    monkeypatch.setattr(os, "open", swapping_open)
    with pytest.raises(ValueError, match="symlink"):
        chunked_fs.build_scan_bundle(play)
    assert swapped is True


def test_scan_bundle_fails_when_no_follow_traversal_unsupported(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hosts without O_NOFOLLOW report a scan error instead of an empty bundle.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    monkeypatch.setattr(chunked_fs, "_O_NOFOLLOW", 0)
    with pytest.raises(OSError, match="No-follow directory traversal is not supported"):
        chunked_fs.build_scan_bundle(repo)


def test_scan_bundle_fails_without_search_directory_handles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hosts without search-only directory handles report a scan error.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    monkeypatch.setattr(chunked_fs, "_O_PATH", 0)
    monkeypatch.setattr(chunked_fs, "_O_SEARCH", 0)
    monkeypatch.setattr(chunked_fs, "_O_EXEC", 0)
    with pytest.raises(OSError, match="Search-permission directory traversal is not supported"):
        chunked_fs.build_scan_bundle(repo)


def test_scan_bundle_reports_oversized_apmeignore(tmp_path: Path) -> None:
    """An oversized ignore policy raises instead of silently dropping all rules.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import MAX_FILE_SIZE, build_scan_bundle

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "private.yml").write_text("- hosts: all\n")
    with open(repo / ".apmeignore", "wb") as handle:
        handle.truncate(MAX_FILE_SIZE + 1)

    with pytest.raises(OSError, match="exceeds maximum size"):
        build_scan_bundle(repo)


def test_scan_bundle_rejects_symlinked_apmeignore(tmp_path: Path) -> None:
    """A symlinked ignore policy fails the scan instead of losing exclusions.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import errno as errno_module

    from apme_engine.daemon.chunked_fs import build_scan_bundle

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "private.yml").write_text("- hosts: all\n")
    outside = tmp_path / "outside-policy"
    outside.write_text("private.yml\n")
    (repo / ".apmeignore").symlink_to(outside)

    with pytest.raises(OSError) as excinfo:
        build_scan_bundle(repo)
    assert excinfo.value.errno == errno_module.ELOOP


def test_scan_bundle_rejects_dangling_symlinked_apmeignore(tmp_path: Path) -> None:
    """A dangling-symlink policy fails the scan instead of dropping exclusions.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import errno as errno_module

    from apme_engine.daemon.chunked_fs import build_scan_bundle

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "private.yml").write_text("- hosts: all\n")
    (repo / ".apmeignore").symlink_to(tmp_path / "gone-policy")

    with pytest.raises(OSError) as excinfo:
        build_scan_bundle(repo)
    assert excinfo.value.errno == errno_module.ELOOP


def test_scan_bundle_rejects_symlinked_scope_apmeignore(tmp_path: Path) -> None:
    """A symlinked per-target ignore policy fails the multi-target scan.

    Args:
        tmp_path: Pytest temporary directory.
    """
    import errno as errno_module

    from apme_engine.daemon.chunked_fs import build_scan_bundle

    repo_a = tmp_path / "proj-a"
    repo_b = tmp_path / "proj-b"
    repo_a.mkdir()
    repo_b.mkdir()
    (repo_a / "play.yml").write_text("- hosts: all\n")
    (repo_b / "private.yml").write_text("- hosts: all\n")
    outside = tmp_path / "outside-policy"
    outside.write_text("private.yml\n")
    (repo_b / ".apmeignore").symlink_to(outside)

    with pytest.raises(OSError) as excinfo:
        build_scan_bundle([repo_a, repo_b])
    assert excinfo.value.errno == errno_module.ELOOP


def test_scan_bundle_rejects_non_regular_apmeignore(tmp_path: Path) -> None:
    """A present ignore policy that is not a regular file fails the scan.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    (repo / ".apmeignore").mkdir()

    with pytest.raises(OSError, match="not a regular file"):
        build_scan_bundle(repo)


def test_scan_bundle_rejects_undecodable_apmeignore(tmp_path: Path) -> None:
    """An ignore policy with invalid UTF-8 fails the scan instead of being dropped.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import build_scan_bundle

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "private.yml").write_text("- hosts: all\n")
    (repo / ".apmeignore").write_bytes(b"private.yml\n\xff\xfe\n")

    with pytest.raises(OSError, match="not valid UTF-8"):
        build_scan_bundle(repo)


def test_open_file_beneath_rejects_changed_root_identity(tmp_path: Path) -> None:
    """A root opened under a different identity than recorded fails the read.

    An ancestor of the scan root replaced after resolution redirects the
    by-path root reopen; the recorded ``(st_dev, st_ino)`` identity detects
    the swap.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _open_file_beneath, _stat_identity

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    identity = _stat_identity(repo)
    swapped = (identity[0], identity[1] + 1)

    with pytest.raises(OSError, match="moved or was replaced"):
        _open_file_beneath(repo, Path("play.yml"), root_identity=swapped)


def test_read_file_beneath_passes_root_identity(tmp_path: Path) -> None:
    """Reads verify the recorded root identity before returning contents.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _read_file_beneath, _stat_identity

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    identity = _stat_identity(repo)
    assert _read_file_beneath(repo, Path("play.yml"), root_identity=identity) == b"- hosts: all\n"
    with pytest.raises(OSError, match="moved or was replaced"):
        _read_file_beneath(repo, Path("play.yml"), root_identity=(identity[0], identity[1] + 1))


def test_scan_bundle_pins_root_identity_for_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan records the root identity after resolution and reads verify it.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_engine.daemon import chunked_fs

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "play.yml").write_text("- hosts: all\n")
    real_identity = chunked_fs._stat_identity(repo)
    monkeypatch.setattr(
        chunked_fs,
        "_stat_identity",
        lambda path: (real_identity[0], real_identity[1] + 1),
    )

    with pytest.raises(OSError, match="moved or was replaced"):
        chunked_fs.build_scan_bundle(repo)


def test_scan_bundle_rejects_fifo_target_without_blocking(tmp_path: Path) -> None:
    """FIFO targets fail fast instead of blocking resolution or reads.

    Args:
        tmp_path: Pytest temporary directory.
    """
    from apme_engine.daemon.chunked_fs import _read_file_beneath

    repo = tmp_path / "repo"
    repo.mkdir()
    fifo = repo / "pipe.yml"
    os.mkfifo(fifo)

    with pytest.raises(OSError, match="Not a directory or regular file"):
        build_scan_bundle(fifo)
    with pytest.raises(OSError, match="not a regular file"):
        _read_file_beneath(repo, Path("pipe.yml"))


def test_scan_bundle_allows_search_only_parent_directory(tmp_path: Path) -> None:
    """Search-only parents remain scannable without requiring read permission.

    Args:
        tmp_path: Pytest temporary directory.
    """
    shared = tmp_path / "shared"
    repo = shared / "repo"
    repo.mkdir(parents=True)
    play = repo / "play.yml"
    play.write_text("- hosts: all\n")
    shared.chmod(0o111)
    try:
        file_bundle = build_scan_bundle(play)
        dir_bundle = build_scan_bundle(repo)
        assert [f.path for f in file_bundle.files] == ["play.yml"]
        assert [f.path for f in dir_bundle.files] == ["play.yml"]
    finally:
        shared.chmod(0o755)


async def test_gateway_upload_file_cap_enforced_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploads over the configured file cap are rejected before writing.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_FILES", "2")
    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"a"),
            _file_message("b.yml", b"b"),
            _file_message("c.yml", b"c"),
        ]
    )

    with pytest.raises(ValueError, match=r"file limit exceeded: 3 files \(max 2\)"):
        await _collect_uploads(ws, tmp_path)

    assert (tmp_path / "a.yml").exists()
    assert (tmp_path / "b.yml").exists()
    assert not (tmp_path / "c.yml").exists()


async def test_gateway_upload_default_2000_file_cap_enforced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """More than the default 2000 files is rejected before writing the last.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.delenv("APME_SESSION_MAX_UPLOAD_FILES", raising=False)
    assert session_max_upload_files() == SESSION_MAX_UPLOAD_FILES_DEFAULT == 2000
    messages: list[dict[str, object]] = [{"type": "start", "options": {}}]
    messages.extend(_file_message(f"f{i}.yml", b"x") for i in range(2001))
    ws = _UploadWebSocket(messages)

    with pytest.raises(ValueError, match=r"file limit exceeded: 2001 files \(max 2000\)"):
        await _collect_uploads(ws, tmp_path)

    assert (tmp_path / "f1999.yml").exists()
    assert not (tmp_path / "f2000.yml").exists()


async def test_gateway_upload_byte_cap_enforced_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Uploads over the aggregate byte cap are rejected before writing.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", "10")
    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"12345"),
            _file_message("b.yml", b"678901"),
        ]
    )

    with pytest.raises(ValueError, match=r"size limit exceeded: 11 bytes \(max 10 bytes\)"):
        await _collect_uploads(ws, tmp_path)

    assert (tmp_path / "a.yml").read_bytes() == b"12345"
    assert not (tmp_path / "b.yml").exists()


async def test_gateway_upload_malformed_base64_length_rejected_before_decode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Over-limit malformed base64 is rejected before the decoder runs.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", "5")
    oversized_prefix = base64.b64encode(b"x" * 100).decode()
    malformed = oversized_prefix[:-1]
    assert len(malformed) % 4 != 0
    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            {"type": "file", "path": "a.yml", "content": malformed},
            {"type": "files_done"},
        ]
    )

    with patch("apme_gateway.session_client.base64.b64decode") as decode:
        with pytest.raises(ValueError, match="No files received"):
            await _collect_uploads(ws, tmp_path)
        decode.assert_not_called()

    errors = [m for m in ws.sent if m["type"] == "error"]
    assert len(errors) == 1
    assert "Invalid base64 content" in str(errors[0]["message"])


async def test_gateway_upload_replacement_accounting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicate paths replace accounting instead of double-counting.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_FILES", "1")
    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", "10")
    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"12345678"),
            _file_message("a.yml", b"1234567890"),
            {"type": "files_done"},
        ]
    )
    await _collect_uploads(ws, tmp_path)
    assert (tmp_path / "a.yml").read_bytes() == b"1234567890"

    ws2 = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"12345678"),
            _file_message("a.yml", b"1234567890"),
            _file_message("b.yml", b"x"),
        ]
    )
    with pytest.raises(ValueError, match=r"file limit exceeded: 2 files \(max 1\)"):
        await _collect_uploads(ws2, tmp_path)
    assert not (tmp_path / "b.yml").exists()


async def test_gateway_upload_rejected_replacement_does_not_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An over-cap replacement leaves the previously written file intact.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import _collect_uploads

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", "10")
    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"12345678"),
            _file_message("a.yml", b"12345678901"),
        ]
    )

    with pytest.raises(ValueError, match=r"size limit exceeded: 11 bytes \(max 10 bytes\)"):
        await _collect_uploads(ws, tmp_path)

    assert (tmp_path / "a.yml").read_bytes() == b"12345678"


async def test_gateway_upload_cap_violation_returns_clean_ws_error_and_cleans_up(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """handle_session sends a clean error and removes the upload temp directory.

    Args:
        tmp_path: Pytest temporary directory.
        monkeypatch: Pytest monkeypatch fixture.
    """
    from apme_gateway.session_client import handle_session

    monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", "5")
    monkeypatch.setattr(
        "apme_gateway._galaxy_inject.load_galaxy_server_defs",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        "apme_gateway.session_client._load_scan_rule_configs",
        AsyncMock(return_value=[]),
    )
    created_dirs: list[Path] = []
    base = tmp_path / "upload"
    base.mkdir()

    def tracking_mkdtemp(**kwargs: str) -> str:
        """Create and record the Gateway upload temp directory.

        Args:
            **kwargs: Forwarded to ``tempfile.mkdtemp``.

        Returns:
            Created directory path string.
        """
        d = Path(str(base / f"dir{len(created_dirs)}"))
        d.mkdir()
        created_dirs.append(d)
        return str(d)

    ws = _UploadWebSocket(
        [
            {"type": "start", "options": {}},
            _file_message("a.yml", b"123456"),
        ]
    )
    with (
        patch("apme_gateway.session_client.tempfile.mkdtemp", side_effect=tracking_mkdtemp),
        patch("apme_gateway.session_client.grpc.aio.insecure_channel") as channel_fn,
    ):
        await handle_session(ws, "localhost:50051")
        channel_fn.assert_not_called()

    errors = [m for m in ws.sent if m["type"] == "error"]
    assert len(errors) == 1
    assert "size limit exceeded" in str(errors[0]["message"])
    assert len(created_dirs) == 1
    assert not created_dirs[0].exists()
    assert not (base / "dir0" / "a.yml").exists()


def test_upload_limits_defaults_and_safe_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid or non-positive env values fall back to safe defaults.

    Args:
        monkeypatch: Pytest monkeypatch fixture.
    """
    monkeypatch.delenv("APME_SESSION_MAX_UPLOAD_BYTES", raising=False)
    monkeypatch.delenv("APME_SESSION_MAX_UPLOAD_FILES", raising=False)
    assert session_max_upload_bytes() == SESSION_MAX_UPLOAD_BYTES_DEFAULT == 256 * 1024 * 1024
    assert session_max_upload_files() == SESSION_MAX_UPLOAD_FILES_DEFAULT == 2000

    for raw in ("0", "-5", "not-a-number", ""):
        monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_BYTES", raw)
        monkeypatch.setenv("APME_SESSION_MAX_UPLOAD_FILES", raw)
        assert session_max_upload_bytes() == SESSION_MAX_UPLOAD_BYTES_DEFAULT
        assert session_max_upload_files() == SESSION_MAX_UPLOAD_FILES_DEFAULT
