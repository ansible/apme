"""L059: Argspec validation (mock/patch-based).

Loads the actual module code, patches AnsibleModule.__init__ to capture
the real argument_spec, then validates user args against it. More accurate
than docstring (L058) for mutually_exclusive and required_together groups;
it also enforces required_if, required_one_of, and list element types, and
imports module code.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import cast

from ansible.module_utils.common.validation import (
    check_type_bool,
    check_type_float,
    check_type_int,
    check_type_list,
    check_type_str,
)

from apme_engine.validators.ansible.cache import plugin_cache
from apme_engine.validators.ansible.module_defaults import (
    apply_parameter_aliases,
    has_invalid_choice,
    is_dynamic,
    may_omit_argument,
    resolve_module_defaults,
)

RULE_ID = "L059"

_SPEC_SCRIPT = textwrap.dedent("""\
import json, sys, importlib, importlib.util, os

data = json.loads(sys.stdin.read())
module_names = data.get("modules", [])

class _CapturedSpec(Exception):
    pass

specs = {}
try:
    from ansible.plugins.loader import init_plugin_loader, module_loader
    from unittest.mock import patch

    init_plugin_loader()

    for name in module_names:
        try:
            ctx = module_loader.find_plugin_with_context(name, ignore_deprecated=True)
            if not ctx.resolved or not getattr(ctx, "plugin_resolved_path", None):
                continue
            mod_path = ctx.plugin_resolved_path
            if not mod_path or mod_path.endswith(".ps1"):
                continue

            spec = importlib.util.spec_from_file_location(f"_argcheck_{name}", mod_path)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)

            captured = {}

            def mock_init(self, *args, **kwargs):
                captured["argument_spec"] = kwargs.get("argument_spec", {})
                captured["add_file_common_args"] = kwargs.get("add_file_common_args", False)
                captured["required_together"] = kwargs.get("required_together", [])
                captured["mutually_exclusive"] = kwargs.get("mutually_exclusive", [])
                captured["required_one_of"] = kwargs.get("required_one_of", [])
                captured["required_if"] = kwargs.get("required_if", [])
                raise _CapturedSpec()

            stdin_data = json.dumps({"ANSIBLE_MODULE_ARGS": {}})
            with patch.dict(os.environ, {"ANSIBLE_MODULE_ARGS": stdin_data}):
                with patch("ansible.module_utils.basic.AnsibleModule.__init__", mock_init):
                    try:
                        spec.loader.exec_module(mod)
                        if hasattr(mod, "main"):
                            mod.main()
                    except _CapturedSpec:
                        pass
                    except SystemExit:
                        pass
                    except Exception:
                        pass

            if captured.get("argument_spec"):
                entry = {
                    "argument_spec": captured["argument_spec"],
                    "add_file_common_args": captured.get("add_file_common_args", False),
                    "required_together": captured.get("required_together", []),
                    "mutually_exclusive": captured.get("mutually_exclusive", []),
                    "required_one_of": captured.get("required_one_of", []),
                    "required_if": captured.get("required_if", []),
                }
                specs[name] = entry
                fqcn = getattr(ctx, "resolved_fqcn", "") or ""
                if fqcn and fqcn != name:
                    specs[fqcn] = entry
        except Exception:
            continue
except Exception as e:
    sys.stderr.write(f"L059: failed to load specs: {e}\\n")

json.dump(specs, sys.stdout)
""")

_ANSIBLE_INTERNAL_PARAMS = frozenset(
    {
        "_raw_params",
        "_raw",
        "_ansible_check_mode",
        "_ansible_debug",
        "_ansible_diff",
        "_ansible_keep_remote_files",
        "_ansible_module_name",
        "_ansible_no_log",
        "_ansible_remote_tmp",
        "_ansible_shell_executable",
        "_ansible_socket",
        "_ansible_syslog_facility",
        "_ansible_tmpdir",
        "_ansible_verbosity",
        "_ansible_version",
    }
)

# Parameters that Ansible merges into a module's argument_spec at runtime when
# the module passes ``add_file_common_args=True`` to ``AnsibleModule.__init__``
# (see ``FILE_COMMON_ARGUMENTS`` in ``ansible.module_utils.basic``). Our mock
# captures the argspec at call time — before Ansible performs that merge — so
# these names never appear in the captured dict and must be whitelisted here
# to avoid false positives for tasks that legitimately use them (e.g. ``mode``,
# ``owner``). Keep in sync with upstream ``FILE_COMMON_ARGUMENTS``.
_FILE_COMMON_ARGUMENTS = frozenset(
    {
        "mode",
        "owner",
        "group",
        "seuser",
        "serole",
        "setype",
        "selevel",
        "follow",
        "unsafe_writes",
        "attributes",
        "attr",
    }
)

_TYPE_CONVERTERS = {
    "str": check_type_str,
    "int": check_type_int,
    "float": check_type_float,
    "bool": check_type_bool,
}

# A value that cannot be converted or compared without guessing.
_UNKNOWN = object()


def _convert_literal(value: object, definition: object) -> object:
    """Apply Ansible's literal type conversion to one argument value.

    Args:
        value: Authored argument value.
        definition: Captured argument specification entry.

    Returns:
        The converted literal, the original value when Ansible performs no
        conversion, or ``_UNKNOWN`` when a template or conversion failure
        prevents a definite claim.
    """
    if is_dynamic(value):
        return _UNKNOWN
    parameter_type = definition.get("type") if isinstance(definition, dict) else None
    try:
        if parameter_type == "list":
            elements = definition.get("elements") if isinstance(definition, dict) else None
            converter = _TYPE_CONVERTERS.get(elements) if isinstance(elements, str) else None
            if elements is not None and converter is None:
                return _UNKNOWN
            values = check_type_list(value)
            return [converter(item) for item in values] if converter is not None else values
        if parameter_type is None:
            return check_type_str(value)
        converter = _TYPE_CONVERTERS.get(parameter_type) if isinstance(parameter_type, str) else None
        return converter(value) if converter is not None else _UNKNOWN
    except (OverflowError, TypeError, ValueError):
        return _UNKNOWN


def _has_invalid_element_type(value: object, elements: object) -> bool:
    """Check literal list elements against the declared element type.

    Args:
        value: Supplied list or list-compatible literal.
        elements: Declared element type.

    Returns:
        Whether a statically known element cannot be converted.
    """
    converter = _TYPE_CONVERTERS.get(elements) if isinstance(elements, str) else None
    if converter is None:
        return False
    if isinstance(value, str) and is_dynamic(value):
        return False
    try:
        values = check_type_list(value)
    except (TypeError, ValueError):
        return False
    for item in values:
        if is_dynamic(item):
            continue
        try:
            converter(item)
        except (OverflowError, TypeError, ValueError):
            return True
    return False


def _present_by_default(arg_spec: dict[str, object], name: str, file_common: bool) -> bool:
    """Return whether Ansible may supply a parameter the task omits.

    ``AnsibleModule`` applies non-None argument defaults before evaluating
    ``required_one_of`` and ``required_if``, and file-common arguments are
    merged into the spec at runtime, so such a parameter can be present even
    when the task does not author it.

    Args:
        arg_spec: Captured argument specification.
        name: Parameter name to check.
        file_common: Whether the module merges file-common arguments.

    Returns:
        True when a default or a file-common argument could satisfy the check.
    """
    if file_common and name in _FILE_COMMON_ARGUMENTS:
        return True
    definition = arg_spec.get(name)
    return isinstance(definition, dict) and definition.get("default") is not None


def _free_form_arguments(module_options: dict[str, object], arg_spec: dict[str, object]) -> dict[str, object]:
    """Return the parameters supplied by a free-form ``_raw`` value.

    The graph keeps legacy scalar module arguments under ``_raw``. Ansible
    splits that scalar with ``parse_kv`` before applying the argspec: bare
    words become ``_raw_params`` and ``key=value`` tokens become their named
    parameters. Required-group checks must expand ``_raw`` the same way or
    they report valid ``command: ls`` and ``pip: name=requests`` tasks.

    Args:
        module_options: Task arguments as stored in the graph.
        arg_spec: Captured argument specification.

    Returns:
        Parameter names and values supplied by the free-form input, with
        aliases normalized.
    """
    raw = module_options.get("_raw")
    if not isinstance(raw, str):
        return {}
    from ansible.errors import AnsibleParserError  # noqa: PLC0415
    from ansible.parsing.splitter import parse_kv  # noqa: PLC0415

    try:
        parsed = parse_kv(raw)
    except (AnsibleParserError, UnicodeError):
        # Unparseable free-form input still occupies Ansible's raw slot.
        return {"_raw_params": raw}
    return apply_parameter_aliases(parsed, arg_spec)


def _check_tasks_against_specs(
    specs: dict[str, object],
    tasks: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Validate task arguments against mock-captured argspecs.

    Args:
        specs: Per-module spec dicts (argument_spec, mutually_exclusive, etc.).
        tasks: Task dicts with module, module_options, key, file, line.

    Returns:
        List of raw violation dicts (module, message, task_key).
    """
    violations: list[dict[str, object]] = []
    for task in tasks:
        module = task.get("module", "")
        module_options = task.get("module_options", {})
        if not module or not isinstance(module_options, dict):
            continue

        spec_raw = specs.get(str(module))
        if not isinstance(spec_raw, dict):
            continue
        spec = cast(dict[str, object], spec_raw)

        arg_spec_raw = spec.get("argument_spec", {})
        if not isinstance(arg_spec_raw, dict):
            continue
        arg_spec = cast(dict[str, object], arg_spec_raw)

        module_options = apply_parameter_aliases(module_options, arg_spec)
        user_keys = set(module_options.keys())

        valid_params: set[str] = set(arg_spec.keys())
        valid_params.update(_ANSIBLE_INTERNAL_PARAMS)
        if spec.get("add_file_common_args"):
            valid_params.update(_FILE_COMMON_ARGUMENTS)
        for _pname, pdef in arg_spec.items():
            if isinstance(pdef, dict):
                for alias in pdef.get("aliases") or []:
                    valid_params.add(str(alias))

        # A dynamic value may become Ansible's ``omit`` sentinel.
        unknown = {key for key in user_keys - valid_params if not may_omit_argument(module_options[key])}
        if unknown:
            violations.append(
                {
                    "module": module,
                    "message": f"Unsupported parameters for {module}: {', '.join(sorted(unknown))}",
                    "task_key": task.get("key", ""),
                }
            )

        for pname, pdef in arg_spec.items():
            if isinstance(pdef, dict) and pdef.get("required") and pname not in user_keys:
                aliases = pdef.get("aliases") or []
                if not any(str(a) in user_keys for a in aliases):
                    violations.append(
                        {
                            "module": module,
                            "message": f"Missing required parameter '{pname}' for {module}",
                            "task_key": task.get("key", ""),
                        }
                    )

        for pname, pdef in arg_spec.items():
            if isinstance(pdef, dict) and pname in user_keys and pdef.get("choices"):
                val = module_options[pname]
                choices = pdef["choices"]
                if has_invalid_choice(val, choices, pdef.get("type"), pdef.get("elements")):
                    violations.append(
                        {
                            "module": module,
                            "message": (
                                f"Choice for parameter '{pname}' of {module} "
                                f"is not one of: {', '.join(str(c) for c in choices)}"
                            ),
                            "task_key": task.get("key", ""),
                        }
                    )

        for pname, pdef in arg_spec.items():
            if not isinstance(pdef, dict) or pname not in user_keys or pdef.get("choices"):
                continue
            elements = pdef.get("elements")
            if pdef.get("type") != "list" or elements is None:
                continue
            if _has_invalid_element_type(module_options[pname], elements):
                violations.append(
                    {
                        "module": module,
                        "message": f"Elements value for option '{pname}' of {module} is not a valid {elements}",
                        "task_key": task.get("key", ""),
                    }
                )

        file_common = bool(spec.get("add_file_common_args"))
        # Free-form ``_raw`` input supplies ``_raw_params`` or key=value names.
        free_form_arguments = _free_form_arguments(module_options, arg_spec)
        supplied_keys = user_keys | set(free_form_arguments)
        # A templated free-form value may supply any parameter at runtime.
        raw_is_dynamic = is_dynamic(module_options.get("_raw"))

        required_one_of = spec.get("required_one_of", [])
        if isinstance(required_one_of, list) and not raw_is_dynamic:
            for group in required_one_of:
                if not isinstance(group, list) or not group:
                    continue
                names = [str(name) for name in group]
                if any(name in supplied_keys for name in names):
                    continue
                if any(_present_by_default(arg_spec, name, file_common) for name in names):
                    continue
                violations.append(
                    {
                        "module": module,
                        "message": f"One of the following is required for {module}: {', '.join(names)}",
                        "task_key": task.get("key", ""),
                    }
                )

        required_if = spec.get("required_if", [])
        if isinstance(required_if, list):
            for entry in required_if:
                if not isinstance(entry, list) or len(entry) < 3:
                    continue
                condition, expected, requirements = entry[0], entry[1], entry[2]
                is_one_of = bool(entry[3]) if len(entry) > 3 else False
                if not isinstance(requirements, list) or raw_is_dynamic:
                    continue
                condition_name = str(condition)
                if condition_name in free_form_arguments:
                    condition_value = free_form_arguments[condition_name]
                elif condition_name in user_keys:
                    condition_value = module_options[condition_name]
                else:
                    continue
                condition_def = arg_spec.get(condition)
                converted = _convert_literal(
                    condition_value,
                    condition_def if isinstance(condition_def, dict) else {},
                )
                if converted is _UNKNOWN or converted != expected:
                    continue
                missing = [
                    str(name)
                    for name in requirements
                    if str(name) not in supplied_keys and not _present_by_default(arg_spec, str(name), file_common)
                ]
                if not missing or (is_one_of and len(missing) < len(requirements)):
                    continue
                reported = missing[:1] if is_one_of else missing
                for name in reported:
                    reason = (
                        f"one of {', '.join(str(r) for r in requirements)} is required" if is_one_of else "required"
                    )
                    violations.append(
                        {
                            "module": module,
                            "message": (
                                f"Missing required parameter '{name}' for {module}: "
                                f"{reason} when {condition} is {expected}"
                            ),
                            "task_key": task.get("key", ""),
                        }
                    )

        me = spec.get("mutually_exclusive", [])
        if isinstance(me, list):
            for group in me:
                if not isinstance(group, list):
                    continue
                present = [p for p in group if p in user_keys and not may_omit_argument(module_options[p])]
                if len(present) > 1:
                    violations.append(
                        {
                            "module": module,
                            "message": f"Parameters are mutually exclusive for {module}: {', '.join(present)}",
                            "task_key": task.get("key", ""),
                        }
                    )

        rt = spec.get("required_together", [])
        if isinstance(rt, list):
            for group in rt:
                if not isinstance(group, list):
                    continue
                present = [p for p in group if p in user_keys]
                known_present = [p for p in present if not may_omit_argument(module_options[p])]
                if known_present and len(present) != len(group):
                    missing = [p for p in group if p not in user_keys]
                    violations.append(
                        {
                            "module": module,
                            "message": (
                                f"Parameters must be used together for {module}: "
                                f"{', '.join(str(g) for g in group)} (missing: {', '.join(missing)})"
                            ),
                            "task_key": task.get("key", ""),
                        }
                    )

    return violations


def run(
    task_nodes: list[dict[str, object]],
    venv_root: Path,
    env_extra: dict[str, str] | None = None,
    defaults_resolved: bool = False,
    unassessed_tasks: set[str] | None = None,
    **_kwargs: object,
) -> list[dict[str, object]]:
    """Run mock/patch-based argspec validation in the venv's Python.

    Uses the plugin cache to avoid re-capturing argspecs for modules whose
    collection version is already cached from a prior scan.

    Args:
        task_nodes: List of task node dicts.
        venv_root: Path to ansible venv root.
        env_extra: Optional extra environment variables.
        defaults_resolved: Whether the caller already prepared inherited defaults.
        unassessed_tasks: Optional output set of tasks with excluded contexts.
        **_kwargs: Ignored keyword arguments.

    Returns:
        List of violation dicts.
    """
    coverage: list[dict[str, object]] = []
    unassessed = unassessed_tasks if unassessed_tasks is not None else set()
    if not defaults_resolved:
        prepared = resolve_module_defaults(task_nodes, venv_root, env_extra)
        task_nodes = prepared.tasks
        coverage = [{**finding, "rule_id": RULE_ID} for finding in prepared.violations]
        unassessed.update(prepared.unassessed_task_keys)
    task_modules: dict[str, bool] = {}
    tasks_for_check: list[dict[str, object]] = []
    for node in task_nodes:
        if node.get("args_templated") is True:
            unassessed.add(str(node.get("key") or "*"))
            continue
        module = node.get("module", "")
        module_options = node.get("module_options")
        if not module or not isinstance(module_options, dict):
            unassessed.add(str(node.get("key") or "*"))
            continue
        if is_dynamic(module_options):
            unassessed.add(str(node.get("key") or "*"))
        module_str = str(module)
        collections = node.get("collections_in_play", [])
        if (
            module_str.count(".") < 2
            and isinstance(collections, list | tuple)
            and any(str(name) not in {"ansible.builtin", "ansible.legacy"} for name in collections)
        ):
            unassessed.add(str(node.get("key") or "*"))
            continue
        task_modules[module_str] = True
        tasks_for_check.append(
            {
                "module": module_str,
                "module_options": module_options,
                "key": node.get("key", ""),
                "file": node.get("file", ""),
                "line": node.get("line"),
                "module_defaults_used": node.get("module_defaults_used", False),
            }
        )

    if not tasks_for_check:
        return coverage

    venv_str = str(venv_root)
    all_modules = list(task_modules.keys())
    cached_specs, uncached = plugin_cache.partition("mockspec", venv_str, all_modules)
    all_specs: dict[str, object] = dict(cached_specs)

    if uncached:
        fresh_specs = _fetch_specs(uncached, venv_root, env_extra)
        for name, spec in fresh_specs.items():
            plugin_cache.put("mockspec", venv_str, name, spec)
        all_specs.update(fresh_specs)

    for task in tasks_for_check:
        spec = all_specs.get(str(task["module"]))
        arguments = spec.get("argument_spec", {}) if isinstance(spec, dict) else None
        if not isinstance(arguments, dict):
            unassessed.add(str(task.get("key") or "*"))

    raw_violations = _check_tasks_against_specs(all_specs, tasks_for_check)

    task_by_key = {t["key"]: t for t in tasks_for_check}
    inherited_keys = {t["key"] for t in tasks_for_check if t.get("module_defaults_used")}
    violations: list[dict[str, object]] = []
    for rv in raw_violations:
        task_key = rv.get("task_key", "")
        task = task_by_key.get(str(task_key), {})
        line = task.get("line")
        line_num = line[0] if isinstance(line, list | tuple) and line else 1
        violations.append(
            {
                "rule_id": RULE_ID,
                "severity": "error",
                "message": rv.get("message", "argument validation failed"),
                "file": task.get("file", ""),
                "line": line_num,
                "path": str(task_key),
                "scope": "task",
                **({"remediation_class": "manual-review"} if task_key in inherited_keys else {}),
            }
        )

    return coverage + violations


def _fetch_specs(
    module_names: list[str],
    venv_root: Path,
    env_extra: dict[str, str] | None = None,
) -> dict[str, object]:
    """Fetch mock-captured argspecs via subprocess for uncached modules.

    Args:
        module_names: Module names to fetch specs for.
        venv_root: Path to ansible venv root.
        env_extra: Optional extra environment variables.

    Returns:
        Dict mapping module name to spec dict.
    """
    if not module_names:
        return {}

    python = venv_root / "bin" / "python"
    if not python.is_file():
        sys.stderr.write(f"{RULE_ID}: venv python not found at {python}, skipping\n")
        return {}

    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if env_extra:
        env.update(env_extra)

    try:
        result = subprocess.run(
            [str(python), "-c", _SPEC_SCRIPT],
            input=json.dumps({"modules": module_names}),
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
    except subprocess.TimeoutExpired:
        sys.stderr.write(f"{RULE_ID} spec fetch timed out\n")
        return {}

    if result.returncode != 0:
        sys.stderr.write(f"{RULE_ID} spec fetch failed: {result.stderr[:500]}\n")
        return {}

    try:
        return cast(dict[str, object], json.loads(result.stdout))
    except json.JSONDecodeError:
        sys.stderr.write(f"{RULE_ID} returned invalid JSON: {result.stdout[:200]}\n")
        return {}
