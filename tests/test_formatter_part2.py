"""Tests for the YAML formatter."""

import textwrap
from unittest.mock import patch

import pytest

from apme_engine.engine.finder import TaskfileSourceContext
from apme_engine.formatter import (
    FormatResult,
    format_content,
)


def _fmt(text: str, filename: str = "test.yml") -> FormatResult:
    """Format dedented text and return FormatResult.

    Args:
        text: YAML content (will be dedented).
        filename: Optional filename for the formatter.

    Returns:
        FormatResult from format_content.
    """
    return format_content(textwrap.dedent(text), filename=filename)


class TestFormatFilesGuard:
    """Defense-in-depth: EngineServicer._format_files must not abort on one bad file."""

    def test_skips_file_when_format_content_raises(self) -> None:
        """An unexpected format_content exception skips that file and continues."""
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="bad.yml", content=b"---\n# boom\n[]\n")
        good = File(
            path="good.yml",
            content=b"- name: Hello\n  ansible.builtin.debug:\n    msg: hi\n",
        )

        def _raise_on_bad(
            text: str, filename: str = "<stdin>", *, source_context: TaskfileSourceContext | None = None
        ) -> FormatResult:
            if filename == "bad.yml":
                raise IndexError("list index out of range")
            return format_content(text, filename=filename, source_context=source_context)

        with patch("apme_engine.formatter.format_content", side_effect=_raise_on_bad):
            batch = EngineServicer._format_files([bad, good])

        assert all(d.path != "bad.yml" for d in batch.diffs)
        assert len(batch.skipped) == 1
        assert batch.skipped[0][0] == "bad.yml"
        assert "unexpected error" in batch.skipped[0][1]
        assert "list index out of range" in batch.skipped[0][1]
        assert all(p != "good.yml" for p, _ in batch.skipped)
        good_diffs = [d for d in batch.diffs if d.path == "good.yml"]
        assert len(good_diffs) == 1
        assert good_diffs[0].formatted != good.content

    def test_records_dump_failure_as_skipped(self) -> None:
        """Dump failures from format_content appear in skipped, not as clean diffs."""
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="nothing.yml", content=b"---\n# nothing to do\n[]\n")
        batch = EngineServicer._format_files([bad])
        assert batch.diffs == []
        assert len(batch.skipped) == 1
        assert batch.skipped[0][0] == "nothing.yml"
        assert "dump" in batch.skipped[0][1].lower()

    def test_invalid_utf8_skip_is_logged(self, caplog: pytest.LogCaptureFixture) -> None:
        """Invalid UTF-8 files are skipped with a WARNING the CLI can surface.

        Args:
            caplog: Pytest log-capture fixture.
        """
        from apme.v1.common_pb2 import File
        from apme_engine.daemon.engine_server import EngineServicer

        bad = File(path="binary.yml", content=b"\xff\xfe")
        with caplog.at_level("WARNING", logger="apme.engine"):
            batch = EngineServicer._format_files([bad])
        assert batch.diffs == []
        assert batch.skipped == [("binary.yml", "not valid UTF-8")]
        assert any("Skipping format for binary.yml" in r.message for r in caplog.records)
