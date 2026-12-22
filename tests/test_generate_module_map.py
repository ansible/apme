"""Unit tests for tools/generate_module_map.py (ADR-058)."""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
_TOOLS_DIR = str(REPO_ROOT / "tools")
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

_mod: types.ModuleType = importlib.import_module("generate_module_map")
builtin_module_names = _mod.builtin_module_names
collection_module_names = _mod.collection_module_names
runtime_redirect_aliases = _mod.runtime_redirect_aliases
select_map = _mod.select_map
_find_installed_collections = _mod._find_installed_collections
_tier = _mod._tier
DEFAULT_OUTPUT = _mod.DEFAULT_OUTPUT


class TestSelectMap:
    """Disambiguation and filtering rules."""

    def test_ansible_namespace_wins_over_community(self) -> None:
        """``ansible.*`` providers take precedence over ``community.*``."""
        out = select_map({"lvg": ["community.general", "ansible.posix"]}, set())
        assert out == {"lvg": "ansible.posix"}

    def test_community_wins_over_other_namespaces(self) -> None:
        """``community.*`` providers take precedence over third parties."""
        out = select_map({"module": ["acme.tools", "community.general"]}, set())
        assert out == {"module": "community.general"}

    def test_alphabetical_tie_break(self) -> None:
        """Equal-tier providers resolve alphabetically by FQCN."""
        out = select_map({"module": ["community.network", "community.general"]}, set())
        assert out == {"module": "community.general"}

    def test_builtin_names_excluded(self) -> None:
        """Modules shipped with ansible-core are never mapped."""
        out = select_map({"command": ["community.general"]}, {"command"})
        assert out == {}

    def test_empty_providers_skipped(self) -> None:
        """Entries with no providers are omitted."""
        out = select_map({"ghost": []}, set())
        assert out == {}

    def test_tier_assignment(self) -> None:
        """Tiers follow the documented order ansible < community < other."""
        assert _tier("ansible.posix") == 0
        assert _tier("community.general") == 1
        assert _tier("amazon.aws") == 2

    def test_output_sorted(self) -> None:
        """Selected map keys are sorted for stable output."""
        out = select_map({"b": ["community.general"], "a": ["community.general"]}, set())
        assert list(out) == ["a", "b"]


class TestFilesystemCollectionScan:
    """Directory scanning for installed collections."""

    def test_collection_module_names(self, tmp_path: Path) -> None:
        """Only public ``.py`` modules are returned.

        Args:
            tmp_path: Pytest temporary directory.
        """
        modules = tmp_path / "plugins" / "modules"
        modules.mkdir(parents=True)
        (modules / "nmcli.py").write_text("# module\n")
        (modules / "_private.py").write_text("# helper\n")
        (modules / "notes.txt").write_text("not a module\n")
        assert collection_module_names(tmp_path) == {"nmcli"}

    def test_collection_module_names_missing_dir(self, tmp_path: Path) -> None:
        """Missing plugins dir yields an empty set.

        Args:
            tmp_path: Pytest temporary directory.
        """
        assert collection_module_names(tmp_path) == set()

    def test_find_installed_collections(self, tmp_path: Path) -> None:
        """Installed collections are discovered via ansible_collections/.

        Args:
            tmp_path: Pytest temporary directory.
        """
        coll = tmp_path / "ansible_collections" / "community" / "general"
        coll.mkdir(parents=True)
        (tmp_path / "ansible_collections" / "community" / "general" / "plugins").mkdir()
        (tmp_path / "ansible_collections" / "amazon" / "aws").mkdir(parents=True)
        found = _find_installed_collections(tmp_path)
        assert found == {
            "community.general": tmp_path / "ansible_collections" / "community" / "general",
            "amazon.aws": tmp_path / "ansible_collections" / "amazon" / "aws",
        }

    def test_runtime_redirect_aliases(self, tmp_path: Path) -> None:
        """FQCN redirects under plugin_routing.modules become aliases.

        Args:
            tmp_path: Pytest temporary directory.
        """
        (tmp_path / "meta").mkdir()
        (tmp_path / "meta" / "runtime.yml").write_text(
            "plugin_routing:\n"
            "  modules:\n"
            "    old_name:\n"
            "      redirect: community.general.new_name\n"
            "    weird:\n"
            "      redirect: ./local_target\n"
        )
        aliases = runtime_redirect_aliases(tmp_path)
        assert aliases == {"old_name": "community.general"}

    def test_runtime_redirect_aliases_missing(self, tmp_path: Path) -> None:
        """Missing runtime.yml yields no aliases.

        Args:
            tmp_path: Pytest temporary directory.
        """
        assert runtime_redirect_aliases(tmp_path) == {}

    def test_builtin_module_names_includes_command(self) -> None:
        """ansible-core builtin modules are discovered."""
        names = builtin_module_names()
        assert "command" in names
        assert "git" in names
        assert "get_url" in names

    def test_default_output_is_bundled_map(self) -> None:
        """Generator writes to the bundled map location."""
        assert DEFAULT_OUTPUT.name == "module_collection_map.json"
        assert DEFAULT_OUTPUT.parent.name == "rules"
