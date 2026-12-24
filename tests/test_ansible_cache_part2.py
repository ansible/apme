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

    def test_list_element_type(self) -> None:
        """Detects list values whose elements cannot be converted."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"codes": {"type": "list", "elements": "int", "default": [200]}},
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"codes": ["not-an-integer"]}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Elements value for option 'codes'" in str(violations[0]["message"])

    def test_list_element_type_control(self) -> None:
        """Accepts convertible list elements."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"codes": {"type": "list", "elements": "int", "default": [200]}},
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"codes": ["200", 204]}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_list_element_type_dynamic(self) -> None:
        """Skips list element checks for templated values."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"codes": {"type": "list", "elements": "int"}},
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"codes": "{{ codes }}"}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_required_if(self) -> None:
        """Detects requirements triggered by a matching condition value."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Missing required parameter 'src'" in str(violations[0]["message"])

    def test_required_if_control(self) -> None:
        """Accepts matching conditions whose requirements are present or untriggered."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link", "src": "/a"}, "key": "t1"},
            {"module": "my.mod.x", "module_options": {"state": "absent"}, "key": "t2"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_required_if_one_of(self) -> None:
        """Only flags an any-of requirement when every alternative is missing."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}, "content": {"type": "str"}},
                "required_if": [["state", "link", ["src", "content"], True]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link"}, "key": "t1"},
            {"module": "my.mod.x", "module_options": {"state": "link", "content": "b"}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert violations[0]["task_key"] == "t1"

    def test_required_one_of(self) -> None:
        """Detects groups where no member is supplied."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"src": {"type": "str"}, "content": {"type": "str"}},
                "required_one_of": [["src", "content"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"src": "a"}, "key": "t1"},
            {"module": "my.mod.x", "module_options": {}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert violations[0]["task_key"] == "t2"

    def test_required_one_of_default_satisfies(self) -> None:
        """Does not flag a group whose member has an argument default."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"src": {"type": "str"}, "content": {"type": "str", "default": "x"}},
                "required_one_of": [["src", "content"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_required_one_of_free_form_raw_params(self) -> None:
        """Free-form input satisfies a group member stored as _raw_params."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "ansible.builtin.command": {
                "argument_spec": {
                    "_raw_params": {"type": "str"},
                    "cmd": {"type": "str"},
                    "argv": {"type": "list"},
                },
                "required_one_of": [["_raw_params", "cmd", "argv"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "ansible.builtin.command", "module_options": {"_raw": "ls"}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_required_one_of_free_form_kv(self) -> None:
        """Free-form key=value input satisfies the named group member."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "ansible.builtin.pip": {
                "argument_spec": {"name": {"type": "str"}, "requirements": {"type": "str"}},
                "required_one_of": [["name", "requirements"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "ansible.builtin.pip", "module_options": {"_raw": "name=requests"}, "key": "t1"},
            {"module": "ansible.builtin.pip", "module_options": {}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert [violation["task_key"] for violation in violations] == ["t2"]

    def test_required_one_of_free_form_template_skipped(self) -> None:
        """A templated whole-argument free-form value may supply any group member."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "ansible.builtin.pip": {
                "argument_spec": {"name": {"type": "str"}, "requirements": {"type": "str"}},
                "required_one_of": [["name", "requirements"]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "ansible.builtin.pip", "module_options": {"_raw": "{{ pip_args }}"}, "key": "t1"},
            {"module": "ansible.builtin.pip", "module_options": {"_raw": "mode=0644"}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert [violation["task_key"] for violation in violations] == ["t2"]

    def test_required_if_free_form_kv_satisfies(self) -> None:
        """Free-form key=value input satisfies a required_if requirement."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "src=/a"}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_required_if_free_form_kv_still_reports_missing(self) -> None:
        """A static free-form value that supplies no requirement keeps the finding."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "mode=0644"}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Missing required parameter 'src'" in str(violations[0]["message"])

    def test_required_if_free_form_condition(self) -> None:
        """A condition supplied as free-form key=value still triggers required_if."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"_raw": "state=link"}, "key": "t1"},
            {"module": "my.mod.x", "module_options": {"_raw": "state=link src=/a"}, "key": "t2"},
            {"module": "my.mod.x", "module_options": {"_raw": "state={{ state }}"}, "key": "t3"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert [violation["task_key"] for violation in violations] == ["t1"]
        assert "Missing required parameter 'src'" in str(violations[0]["message"])

    def test_required_if_free_form_condition_overrides_inherited_default(self) -> None:
        """An explicit free-form condition wins over a merged module default."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            # A module default supplies state=link while the task explicitly
            # overrides it via free-form input, so src is not required.
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "state=absent"}, "key": "t1"},
            # Free-form state=link still triggers the requirement.
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "state=link"}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert [violation["task_key"] for violation in violations] == ["t2"]
        assert "Missing required parameter 'src'" in str(violations[0]["message"])

    def test_required_if_free_form_template_skipped(self) -> None:
        """A templated whole-argument free-form value may supply a requirement."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "{{ file_args }}"}, "key": "t1"},
            {"module": "my.mod.x", "module_options": {"state": "link", "_raw": "mode=0644"}, "key": "t2"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert [violation["task_key"] for violation in violations] == ["t2"]

    def test_list_element_type_non_finite(self) -> None:
        """A non-finite element is reported instead of aborting the pass."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"codes": {"type": "list", "elements": "int"}},
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"codes": [float("inf")]}, "key": "t1"},
        ]

        violations = _check_tasks_against_specs(specs, tasks)
        assert len(violations) == 1
        assert "Elements value for option 'codes'" in str(violations[0]["message"])

    def test_required_if_non_finite_condition(self) -> None:
        """A non-finite condition value is skipped instead of aborting the pass."""
        from apme_engine.validators.ansible.rules.L059_argspec_mock import _check_tasks_against_specs

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "int"}, "src": {"type": "str"}},
                "required_if": [["state", 1, ["src"]]],
            },
        }
        tasks: list[dict[str, object]] = [
            {"module": "my.mod.x", "module_options": {"state": float("inf")}, "key": "t1"},
        ]

        assert _check_tasks_against_specs(specs, tasks) == []

    def test_run_reports_l059_with_source_location(self) -> None:
        """Required-group findings carry the L059 rule ID and task location."""
        from apme_engine.validators.ansible.rules import L059_argspec_mock

        specs: dict[str, object] = {
            "my.mod.x": {
                "argument_spec": {"state": {"type": "str"}, "src": {"type": "str"}},
                "required_if": [["state", "link", ["src"]]],
            },
        }
        task: dict[str, object] = {
            "key": "task#1",
            "file": "playbooks/site.yml",
            "line": [7, 9],
            "module": "my.mod.x",
            "module_options": {"state": "link"},
        }
        with (
            patch.object(L059_argspec_mock, "_fetch_specs", return_value=specs),
            patch.object(L059_argspec_mock, "plugin_cache", PluginCache()),
        ):
            findings = L059_argspec_mock.run([task], Path("/nonexistent"), defaults_resolved=True)

        assert len(findings) == 1
        assert findings[0]["rule_id"] == "L059"
        assert findings[0]["file"] == "playbooks/site.yml"
        assert findings[0]["line"] == 7
        assert findings[0]["path"] == "task#1"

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
