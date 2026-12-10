"""Tests for bundled APME Skill and MCP host configuration."""

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
CANONICAL_SKILL = ROOT / "skills/apme-scan-review/SKILL.md"
BUNDLE = ROOT / "plugins/apme"
INSTALLED_BUNDLE = Path(sys.prefix) / "share/apme/plugins/apme"


def test_plugin_bundle_declares_skill_and_mcp_config() -> None:
    """Verify bundle metadata points to valid MCP and Skill files."""
    metadata = json.loads((BUNDLE / "plugin.json").read_text())
    config = json.loads((BUNDLE / "mcp.json").read_text())

    assert metadata["name"] == "apme"
    assert metadata["mcpConfig"] == "mcp.json"
    assert metadata["skills"] == ["skills/apme-scan-review/SKILL.md"]
    assert config["mcpServers"]["apme"]["command"] == "apme-mcp"
    assert config["mcpServers"]["apme"]["env"]["APME_GATEWAY_URL"] == "http://127.0.0.1:8080"


def test_plugin_bundle_skill_matches_canonical_skill() -> None:
    """Verify shipped Skill cannot drift from repository Skill source."""
    bundled_skill = BUNDLE / "skills/apme-scan-review/SKILL.md"

    assert bundled_skill.read_text() == CANONICAL_SKILL.read_text()


@pytest.mark.skipif(
    not INSTALLED_BUNDLE.is_dir(),
    reason="data files are only present for wheel/sdist installs, not editable installs",
)
def test_installed_distribution_contains_plugin_bundle() -> None:
    """Verify wheel/sdist installation metadata includes MCP bundle assets."""
    installed = INSTALLED_BUNDLE

    assert (installed / "plugin.json").is_file()
    assert (installed / "mcp.json").is_file()
    assert (installed / "skills/apme-scan-review/SKILL.md").is_file()
