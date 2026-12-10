"""Tests for Ansible plugin introspection LRU cache.

Covers PluginCache, version discovery helpers, and the cached code paths
in M001_M004_introspect, L058_argspec_doc, and L059_argspec_mock.
"""

import json
from pathlib import Path
from unittest.mock import patch

from apme_engine.validators.ansible.cache import (
    PluginCache,
)


class TestL058HostSideChecking:
    """Tests for L058 _check_tasks_against_specs (host-side validation)."""

    def test_unknown_param(self) -> None:
        """Detects unsupported parameters."""
        from apme_engine.validators.ansible.rules.L058_argspec_doc import _check_tasks_against_specs

        specs: dict[str, object] = {
            "community.general.ping": {"options": {"data": {"type": "str"}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "community.general.ping", "module_options": {"bogus": "val"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Unsupported parameters" in str(violations[0]["message"])

    def test_missing_required(self) -> None:
        """Detects missing required parameters."""
        from apme_engine.validators.ansible.rules.L058_argspec_doc import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {"options": {"name": {"type": "str", "required": True}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"other": "val"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert any("Missing required" in str(v["message"]) for v in violations)

    def test_invalid_choice(self) -> None:
        """Detects invalid choice values."""
        from apme_engine.validators.ansible.rules.L058_argspec_doc import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {"options": {"state": {"type": "str", "choices": ["present", "absent"]}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "running"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert any("not one of" in str(v["message"]) for v in violations)

    def test_free_form_skipped(self) -> None:
        """Modules with free_form option skip validation."""
        from apme_engine.validators.ansible.rules.L058_argspec_doc import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {"options": {"free_form": {"type": "str"}, "name": {"required": True}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"anything": "goes"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 0

    def test_jinja_skipped(self) -> None:
        """Tasks with Jinja templates in values skip validation."""
        from apme_engine.validators.ansible.rules.L058_argspec_doc import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {"options": {"name": {"type": "str", "required": True}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"name": "{{ var }}"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 0


class TestL059HostSideChecking:
    """Tests for L059 _check_tasks_against_specs (host-side validation)."""

    def test_unknown_param(self) -> None:
        """Detects unsupported parameters."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {"argument_spec": {"name": {"type": "str"}}},
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"bogus": "val"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Unsupported parameters" in str(violations[0]["message"])

    def test_mutually_exclusive(self) -> None:
        """Detects mutually exclusive parameter violations."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"src": {"type": "str"}, "content": {"type": "str"}},
                "mutually_exclusive": [["src", "content"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"src": "a", "content": "b"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert any("mutually exclusive" in str(v["message"]) for v in violations)

    def test_required_together(self) -> None:
        """Detects required_together violations."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"host": {"type": "str"}, "port": {"type": "int"}},
                "required_together": [["host", "port"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"host": "localhost"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert any("must be used together" in str(v["message"]) for v in violations)

    def test_aliases_accepted(self) -> None:
        """Parameter aliases are recognized as valid."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"name": {"type": "str", "aliases": ["hostname"]}},
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"hostname": "box1"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 0


class TestL058CachedRun:
    """Tests for L058 run() with the cache path."""

    def test_cached_specs_skip_subprocess(self, tmp_path: Path) -> None:
        """When specs are already cached, no subprocess is spawned.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.validators.ansible.rules import L058_argspec_doc

        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)

        col_dir = venv / "lib" / "python3.11" / "site-packages" / "ansible_collections" / "community" / "general"
        col_dir.mkdir(parents=True)
        (col_dir / "MANIFEST.json").write_text(json.dumps({"collection_info": {"version": "5.8.0"}}))

        fresh_cache = PluginCache()
        spec = {"options": {"data": {"type": "str"}}}
        fresh_cache.put("docspec", str(venv), "community.general.ping", spec)

        task_nodes: list[dict[str, object]] = [
            {
                "module": "community.general.ping",
                "module_options": {"bogus_param": "val"},
                "key": "task-1",
                "file": "playbook.yml",
                "line": [10],
            },
        ]

        with (
            patch.object(L058_argspec_doc, "plugin_cache", fresh_cache),
            patch("subprocess.run") as mock_run,
        ):
            violations = L058_argspec_doc.run(task_nodes, venv)

            assert mock_run.call_count == 0
            assert len(violations) == 1
            assert violations[0]["rule_id"] == "L058"
            assert "Unsupported parameters" in str(violations[0]["message"])


class TestL059CachedRun:
    """Tests for L059 run() with the cache path."""

    def test_cached_specs_skip_subprocess(self, tmp_path: Path) -> None:
        """When argspecs are already cached, no subprocess is spawned.

        Args:
            tmp_path: Pytest temporary directory fixture.
        """
        from apme_engine.validators.ansible.rules import L059_argspec_mock

        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)

        col_dir = venv / "lib" / "python3.11" / "site-packages" / "ansible_collections" / "community" / "general"
        col_dir.mkdir(parents=True)
        (col_dir / "MANIFEST.json").write_text(json.dumps({"collection_info": {"version": "5.8.0"}}))

        fresh_cache = PluginCache()
        spec = {
            "argument_spec": {"name": {"type": "str"}},
            "mutually_exclusive": [],
            "required_together": [],
        }
        fresh_cache.put("mockspec", str(venv), "community.general.ping", spec)

        task_nodes: list[dict[str, object]] = [
            {
                "module": "community.general.ping",
                "module_options": {"bad_param": "val"},
                "key": "task-1",
                "file": "playbook.yml",
                "line": [10],
            },
        ]

        with (
            patch.object(L059_argspec_mock, "plugin_cache", fresh_cache),
            patch("subprocess.run") as mock_run,
        ):
            violations = L059_argspec_mock.run(task_nodes, venv)

            assert mock_run.call_count == 0
            assert len(violations) == 1
            assert violations[0]["rule_id"] == "L059"
            assert "Unsupported parameters" in str(violations[0]["message"])
