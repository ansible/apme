"""Behavioral coverage for automatic Molecule L115-L119 validation."""

from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from ansible.errors import AnsibleParserError
from ansible.playbook.play import Play

from apme.v1 import common_pb2, validate_pb2
from apme_engine.daemon.native_validator_server import _run_native
from apme_engine.graph.types import ViolationDict
from apme_engine.molecule import MOLECULE_RULES, validate_molecule

CONFIG = "molecule/default/molecule.yml"
PLAYBOOK = b"- hosts: all\n  tasks: []\n"


def _aliased_invalid_plays(count: int, text: str, *, noqa: bool = False) -> bytes:
    """Create repeated diagnostic paths sharing one full source location.

    Args:
        count: Number of plays referencing the same anchored mapping.
        text: Literal scalar content of an invalid tasks section.
        noqa: Whether the diagnostic line includes an inline suppression.

    Returns:
        Unexpanded playbook bytes containing one source excerpt.
    """
    marker = " # noqa: L119" if noqa else ""
    return (f"- &bad\n  hosts: all\n  tasks: |{marker}\n    {text}\n" + "- *bad\n" * (count - 1)).encode()


def _scan(source: str, extra: dict[str, bytes] | None = None) -> list[ViolationDict]:
    """Assess one scenario with an optional snapshot.

    Args:
        source: Scenario config source.
        extra: Other supplied files.

    Returns:
        Native Molecule findings.
    """
    return validate_molecule({CONFIG: source.encode(), **(extra or {})})


def test_aliased_findings_reuse_full_excerpts_and_preserve_suppression() -> None:
    """Aliases retain distinct paths while sharing untruncated source strings."""
    from apme_engine.daemon.engine_scan import _filter_file_noqa
    from apme_engine.fingerprint import compute_fingerprint
    from apme_engine.molecule import analysis as molecule

    text = "x" * (128 * 1024) + "full-excerpt-tail"
    source = _aliased_invalid_plays(12, text, noqa=True)
    with patch.object(molecule, "_source_excerpt", wraps=molecule._source_excerpt) as excerpt:
        findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 12
    assert len({finding["path"] for finding in findings}) == 12
    assert {finding["line"] for finding in findings} == {3}
    assert excerpt.call_count == 1
    original = findings[0]["original_yaml"]
    expected = f"  tasks: | # noqa: L119\n    {text}"
    assert original == expected
    assert all(finding["original_yaml"] is original for finding in findings)
    assert compute_fingerprint("L119", str(original)) == compute_fingerprint("L119", expected)
    assert _filter_file_noqa(findings) == []


def test_excerpt_cache_keeps_different_source_files_distinct() -> None:
    """Equal line numbers in separate source files must not share excerpts."""
    from apme_engine.molecule import analysis as molecule

    with patch.object(molecule, "_source_excerpt", wraps=molecule._source_excerpt) as excerpt:
        findings = _scan(
            "",
            {
                "molecule/default/converge.yml": (
                    b"- import_playbook: ../../playbooks/first.yml\n- import_playbook: ../../playbooks/second.yml\n"
                ),
                "playbooks/first.yml": _aliased_invalid_plays(2, "first"),
                "playbooks/second.yml": _aliased_invalid_plays(2, "second"),
            },
        )
    assert len(findings) == 4
    assert excerpt.call_count == 2
    originals = {str(finding["file"]): finding["original_yaml"] for finding in findings}
    assert originals["playbooks/first.yml"] != originals["playbooks/second.yml"]


def test_aliased_excerpts_cannot_expand_into_an_oversized_response() -> None:
    """The reported sub-MiB upload fails before allocating GiB of proto strings."""
    from apme_engine.molecule import analysis as molecule

    source = _aliased_invalid_plays(4000, "private-source-value-" + "x" * (512 * 1024))
    assert len(source) < 1024 * 1024
    with (
        patch.object(molecule, "_source_excerpt", wraps=molecule._source_excerpt) as excerpt,
        pytest.raises(molecule.MoleculeAssessmentLimitError, match="assessment is incomplete") as error,
    ):
        _scan("", {"molecule/default/converge.yml": source})
    assert excerpt.call_count == 1
    assert "private-source-value" not in str(error.value)


@pytest.mark.parametrize("text", ["ASCII", 'é🐍\n"\\'])  # type: ignore[untyped-decorator]
def test_diagnostic_size_accounts_for_unicode_and_json_escaping(text: str) -> None:
    """Both JSON and protobuf representation sizes fit within the allowance.

    Args:
        text: ASCII or Unicode text including JSON escape characters.
    """
    import json

    from apme_engine.molecule import analysis as molecule

    assert molecule._diagnostic_string_size(text) == len(json.dumps(text))
    assert molecule._diagnostic_string_size(text) >= len(text.encode())


async def test_native_rpc_rejects_expanded_excerpts_before_proto_conversion() -> None:
    """Oversized file diagnostics produce a bounded explicit infrastructure error."""
    from apme_engine.daemon import native_validator_server
    from apme_engine.daemon.validator_errors import RULE_VALIDATOR_FAILURE
    from apme_engine.molecule import analysis as molecule

    source = _aliased_invalid_plays(30, "private-source-value-" + "x" * 1024)
    request = validate_pb2.ValidateRequest(
        request_id="excerpt-expansion",
        files=[
            common_pb2.File(path=CONFIG, content=b""),
            common_pb2.File(path="molecule/default/converge.yml", content=source),
        ],
    )
    with (
        patch.object(molecule, "_MAX_DIAGNOSTIC_BYTES", 8192),
        patch.object(native_validator_server, "violation_dict_to_proto", side_effect=AssertionError) as convert,
    ):
        response = await native_validator_server.NativeValidatorServicer().Validate(request, None)  # type: ignore[arg-type]
    convert.assert_not_called()
    assert response.request_id == "excerpt-expansion"  # type: ignore[attr-defined]
    assert len(response.violations) == 1  # type: ignore[attr-defined]
    assert response.violations[0].rule_id == RULE_VALIDATOR_FAILURE  # type: ignore[attr-defined]
    assert response.violations[0].severity == common_pb2.SEVERITY_ERROR  # type: ignore[attr-defined]
    assert response.violations[0].original_yaml == ""  # type: ignore[attr-defined]
    assert response.ByteSize() < 8192  # type: ignore[attr-defined]
    assert "private-source-value" not in str(response)


def test_shared_excerpts_preserve_complete_protobuf_strings() -> None:
    """Accepted aliases retain full suppression source in every wire finding."""
    from apme_engine.daemon.violation_convert import violation_dict_to_proto

    text = "é🐍" * 2000 + "full-excerpt-tail"
    findings = _scan("", {"molecule/default/converge.yml": _aliased_invalid_plays(4, text)})
    response = validate_pb2.ValidateResponse(violations=[violation_dict_to_proto(finding) for finding in findings])
    restored = validate_pb2.ValidateResponse.FromString(response.SerializeToString())  # type: ignore[attr-defined]
    assert len(restored.violations) == 4
    assert all(finding.original_yaml == findings[0]["original_yaml"] for finding in restored.violations)
    assert all(text in finding.original_yaml for finding in restored.violations)


@pytest.mark.parametrize("section", ["pre_tasks", "tasks", "post_tasks", "handlers"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("value", ["{}", "wrong", "42", "false", "''"])  # type: ignore[untyped-decorator]
def test_l119_rejects_nonlist_play_task_sections(section: str, value: str) -> None:
    """Shared imported playbooks cannot hide malformed task sections.

    Args:
        section: Play-level task section rejected by Ansible when not a list.
        value: Invalid mapping, scalar, or empty string section value.
    """
    source = f"- hosts: all\n  {section}: {value}\n".encode()
    with pytest.raises(AnsibleParserError):
        Play.load(yaml.safe_load(source)[0])
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: ../../playbooks/shared.yml\n",
            "playbooks/shared.yml": source,
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["file"] == "playbooks/shared.yml"
    assert findings[0]["line"] == 2
    assert findings[0]["path"] == f"$[0].{section}"
    assert "must be a list" in str(findings[0]["message"])


@pytest.mark.parametrize("section", ["pre_tasks", "tasks", "post_tasks", "handlers"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("value", ["", "null", "~", "[]"])  # type: ignore[untyped-decorator]
def test_l119_accepts_ansible_empty_play_task_sections(section: str, value: str) -> None:
    """Null and empty-list play sections remain compatible with Ansible.

    Args:
        section: Play section accepting a list or YAML null.
        value: Empty section spelling accepted by the installed Ansible loader.
    """
    source = f"- hosts: all\n  {section}: {value}\n".encode()
    Play.load(yaml.safe_load(source)[0])
    assert _scan("", {"molecule/default/converge.yml": source}) == []


@pytest.mark.parametrize("section", ["block", "rescue", "always"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("value", ["{}", "wrong", "42", "false", "''", "", "null", "~"])  # type: ignore[untyped-decorator]
def test_l119_rejects_nonlist_nested_task_sections(section: str, value: str) -> None:
    """Nested block sections require lists, including when a value is empty.

    Args:
        section: Nested task section checked within a block.
        value: Non-list section value, including YAML null.
    """
    if section == "block":
        source = f"- hosts: all\n  tasks:\n    - block: {value}\n".encode()
        line = 3
    else:
        source = f"- hosts: all\n  tasks:\n    - block: []\n      {section}: {value}\n".encode()
        line = 4
    with pytest.raises(AnsibleParserError):
        Play.load(yaml.safe_load(source)[0])
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["line"] == line
    assert findings[0]["path"] == f"$[0].tasks[0].{section}"


@pytest.mark.parametrize("section", ["block", "rescue", "always"])  # type: ignore[untyped-decorator]
def test_l119_accepts_empty_nested_task_lists(section: str) -> None:
    """Empty nested lists retain Ansible's valid no-task behavior.

    Args:
        section: Block section with a valid empty list.
    """
    extra = f"      {section}: []\n" if section != "block" else ""
    source = ("- hosts: all\n  tasks:\n    - block: []\n" + extra).encode()
    Play.load(yaml.safe_load(source)[0])
    assert _scan("", {"molecule/default/converge.yml": source}) == []


def test_l119_reports_deep_sections_without_inspecting_task_data() -> None:
    """Nested execution scopes are checked while task and role data stay inert."""
    source = b"""- hosts: all
  vars:
    tasks: {}
    block: null
  roles:
    - role: demo
      tasks: {}
  tasks:
    - ansible.builtin.debug:
        msg:
          tasks: {}
          rescue: null
    - block: []
      rescue:
        - block: {}
      always:
        - block: []
          always: false
"""
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert {(finding["path"], finding["line"]) for finding in findings} == {
        ("$[0].tasks[1].rescue[0].block", 15),
        ("$[0].tasks[1].always[0].always", 18),
    }
    assert all(finding["rule_id"] == "L119" for finding in findings)


def test_l119_checks_yaml_merged_task_sections_at_their_source() -> None:
    """Merged task sections keep the originating key's line number."""
    source = b"""- hosts: all
  vars:
    inherited: &sections
      tasks: {}
  <<: *sections
"""
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["path"] == "$[0].tasks"
    assert findings[0]["line"] == 4


@pytest.mark.parametrize("action", ["import_playbook", "ansible.builtin.import_playbook"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("target", ["[]", "{}", "null", "true", "42", "''"])  # type: ignore[untyped-decorator]
def test_l119_rejects_invalid_import_targets(action: str, target: str) -> None:
    """Malformed imports cannot pass static checks by supplying only the key.

    Args:
        action: Import-playbook spelling.
        target: Literal invalid import path.
    """
    source = f"- name: Import\n  {action}: {target}\n".encode()
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["line"] == 2
    assert findings[0]["path"] == f"$[0].{action}"


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "defaults",
    ["[]", "{}", "null", "{file: {}}", "{file: '{{ file_args }}'}", "[{file: {mode: '0644'}}]"],
)
def test_l119_accepts_module_defaults_shapes(defaults: str) -> None:
    """Defaults mappings, ordered entries, empty resets, and templates are data.

    Args:
        defaults: Valid literal defaults declaration.
    """
    playbook = f"- hosts: all\n  module_defaults: {defaults}\n  tasks: []\n".encode()
    assert _scan("", {"molecule/default/converge.yml": playbook}) == []


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "defaults", ["42", "'{{ defaults }}'", "[null]", "{file: []}", "{'{{ module }}': {}}", "{file: {42: value}}"]
)
def test_l119_rejects_malformed_module_defaults(defaults: str) -> None:
    """Native checks provable defaults errors without loading Ansible plugins.

    Args:
        defaults: Invalid literal defaults declaration.
    """
    playbook = f"- hosts: all\n  module_defaults: {defaults}\n  tasks: []\n".encode()
    findings = _scan("", {"molecule/default/converge.yml": playbook})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["line"] == 2
    assert findings[0]["path"] == "$[0].module_defaults"


def test_l119_defaults_in_block_rescue_and_include_apply() -> None:
    """Inspect execution scopes while ignoring similarly named variable data."""
    playbook = b"""- hosts: all
  vars:
    module_defaults: variable_data
  tasks:
    - block:
        - ansible.builtin.debug: {}
          module_defaults: bad_task
      rescue:
        - ansible.builtin.debug: {}
          module_defaults: bad_rescue
      always:
        - ansible.builtin.debug: {}
          module_defaults: bad_always
      module_defaults: bad_block
    - ansible.builtin.include_role:
        name: example
        apply:
          module_defaults: bad_apply
"""
    findings = _scan("", {"molecule/default/converge.yml": playbook})
    assert {finding["path"] for finding in findings} == {
        "$[0].tasks[0].module_defaults",
        "$[0].tasks[0].block[0].module_defaults",
        "$[0].tasks[0].rescue[0].module_defaults",
        "$[0].tasks[0].always[0].module_defaults",
        "$[0].tasks[1].ansible.builtin.include_role.apply.module_defaults",
    }
    assert all(finding["rule_id"] == "L119" for finding in findings)


def test_l119_defaults_allow_yaml_merges_and_inert_ansible_tags() -> None:
    """Resolve structural YAML merges without evaluating encrypted values."""
    playbook = b"""- hosts: all
  vars:
    defaults: &defaults
      ansible.builtin.uri:
        password: !vault |
          $ANSIBLE_VAULT;1.1;AES256
          inert
  module_defaults:
    <<: *defaults
  tasks: []
"""
    assert _scan("", {"molecule/default/converge.yml": playbook}) == []


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "action",
    [
        "ansible.builtin.include_tasks: inner.yml",
        "include_role: demo",
        "action: include_tasks inner.yml",
        "local_action: include_role name=demo",
    ],
)
def test_l119_checks_defaults_from_task_args_apply(action: str) -> None:
    """Free-form include args retain the true source of invalid applied defaults.

    Args:
        action: Include task action syntax.
    """
    source = (
        f"- hosts: all\n  tasks:\n    - {action}\n      args:\n        apply:\n"
        "          module_defaults:\n            ansible.builtin.file: []\n"
    ).encode()
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["path"] == "$[0].tasks[0].args.apply.module_defaults"
    assert findings[0]["line"] == 6


def test_l119_action_mapping_apply_overrides_task_args_apply() -> None:
    """Task-level args cannot override a module-owned apply mapping."""
    source = b"""- hosts: all
  tasks:
    - ansible.builtin.include_tasks:
        file: inner.yml
        apply:
          module_defaults:
            ansible.builtin.file: {}
      args:
        apply:
          module_defaults:
            ansible.builtin.file: []
"""
    assert _scan("", {"molecule/default/converge.yml": source}) == []


def test_l119_role_declarations_check_defaults_without_parsing_role_parameters_as_tasks() -> None:
    """Roles inherit defaults but their other parameters remain ordinary data."""
    source = b"""- hosts: all
  roles:
    - role: demo
      module_defaults:
        file: []
      tasks:
        - module_defaults: role_parameter_data
"""
    findings = _scan("", {"molecule/default/converge.yml": source})
    assert len(findings) == 1
    assert findings[0]["path"] == "$[0].roles[0].module_defaults"
    assert findings[0]["line"] == 4


@pytest.mark.parametrize("form", ["action", "local_action"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("nested_wins", [False, True])  # type: ignore[untyped-decorator]
def test_l119_nested_action_args_apply_has_ansible_precedence(form: str, nested_wins: bool) -> None:
    """Old-style action.args overrides direct action fields and task-level args.

    Args:
        form: Supported old-style action keyword.
        nested_wins: Whether the invalid declaration comes from nested action args.
    """
    direct = "{}" if nested_wins else "[]"
    nested = "[]" if nested_wins else "{}"
    source = (
        f"- hosts: all\n  tasks:\n    - {form}:\n        module: include_tasks\n"
        f"        apply:\n          module_defaults:\n            file: {direct}\n"
        "        args:\n          file: inner.yml\n          apply:\n"
        f"            module_defaults:\n              file: {nested}\n"
        "      args:\n        apply:\n          module_defaults:\n            file: []\n"
    ).encode()
    findings = _scan("", {"molecule/default/converge.yml": source})
    if nested_wins:
        assert len(findings) == 1
        assert findings[0]["path"] == f"$[0].tasks[0].{form}.args.apply.module_defaults"
        assert findings[0]["line"] == 11
    else:
        assert findings == []


def test_l115_accepts_empty_scenario_using_profile_defaults() -> None:
    """Molecule defaults make an empty scenario a valid config fragment."""
    assert _scan("") == []


def test_l115_reports_duplicate_keys_at_the_source_line() -> None:
    """Duplicate mapping keys cannot silently override a scenario setting."""
    findings = _scan("platforms: []\nplatforms: []\n")
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L115"
    assert findings[0]["line"] == 2


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "source", ["- not-a-config\n", "provisioner: [\n", "x: &cycle\n  child: *cycle\n"]
)
def test_l115_handles_malformed_and_recursive_configuration(source: str) -> None:
    """Malformed scenarios produce config findings without crashing validation.

    Args:
        source: Invalid or recursive config.
    """
    assert any(item["rule_id"] == "L115" for item in _scan(source))


def test_l115_attributes_inherited_error_to_shared_config() -> None:
    """Errors in inherited values retain their shared-file location."""
    shared = ".config/molecule/config.yml"
    findings = _scan("", {shared: b"provisioner:\n  name: unsupported\n"})
    schema = [item for item in findings if item["rule_id"] == "L115"]
    assert len(schema) == 1
    assert schema[0]["file"] == shared
    assert schema[0]["line"] == 2


def test_l115_scenario_override_replaces_inherited_error() -> None:
    """A supported scenario override replaces a conflicting inherited scalar."""
    assert (
        _scan("provisioner:\n  name: ansible\n", {".config/molecule/config.yml": b"provisioner:\n  name: bad\n"}) == []
    )


def test_l115_accepts_native_example_from_ansible_lint_issue_5119() -> None:
    """The original native example passes schema, reference, and sequence checks."""
    source = (
        "dependency:\n  name: galaxy\n"
        "ansible:\n  executor:\n    backend: ansible-playbook\n"
        "  playbooks:\n    converge: converge.yml\n"
        "scenario:\n  name: default\n  test_sequence:\n    - converge\n"
    )
    assert _scan(source, {"molecule/default/converge.yml": PLAYBOOK}) == []


def test_l115_one_bad_scenario_does_not_prevent_others() -> None:
    """Independent scenarios are assessed even when another YAML document fails."""
    findings = _scan("x: [", {"molecule/second/molecule.yml": b"provisioner:\n  name: bad\n"})
    assert {str(item["file"]) for item in findings} == {CONFIG, "molecule/second/molecule.yml"}


def test_l115_non_string_structural_keys_do_not_abort_validation() -> None:
    """Non-string schema keys produce config diagnostics instead of RPC failure."""
    findings = _scan("scenario:\n  42: []\n", {"molecule/second/molecule.yml": b""})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L115"


def test_l116_reports_missing_explicit_reference_without_asserting_runtime_failure() -> None:
    """An absent snapshot reference might be missing or deliberately excluded."""
    findings = _scan("provisioner:\n  playbooks:\n    converge: missing.yml\n")
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["line"] == 3
    assert "supplied scan" in str(findings[0]["message"])


def test_l116_allows_sibling_playbooks_and_optional_defaults() -> None:
    """Shared local playbooks resolve relative to the scenario directory."""
    assert (
        _scan("provisioner:\n  playbooks:\n    converge: ../shared/site.yml\n", {"molecule/shared/site.yml": PLAYBOOK})
        == []
    )


def test_l116_resolves_known_molecule_path_variables() -> None:
    """Static Molecule scenario variables refer to the uploaded snapshot."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: ${MOLECULE_SCENARIO_DIRECTORY}/converge.yml\n",
            {"molecule/default/converge.yml": PLAYBOOK},
        )
        == []
    )


def test_l116_uses_converge_filename_fallback_from_supported_profile() -> None:
    """Molecule 24.9 accepts playbook.yml as a converge.yml fallback."""
    assert (
        _scan("provisioner:\n  playbooks:\n    converge: converge.yml\n", {"molecule/default/playbook.yml": PLAYBOOK})
        == []
    )


def test_l116_accepts_inventory_directory_links() -> None:
    """An inventory link may target a directory represented by snapshot children."""
    assert (
        _scan(
            "provisioner:\n  inventory:\n    links:\n      group_vars: ../group_vars\n",
            {"molecule/group_vars/all.yml": b"value: 1\n"},
        )
        == []
    )


def test_l116_resolves_galaxy_requirements_relative_to_project() -> None:
    """Galaxy requirement paths use the project root, unlike stage playbooks."""
    source = "dependency:\n  name: galaxy\n  options:\n    requirements-file: requirements.yml\n"
    assert _scan(source, {"requirements.yml": b"collections: []\n"}) == []
    assert any(item["rule_id"] == "L116" for item in _scan(source))


def test_l116_does_not_require_disabled_dependency_inputs() -> None:
    """Disabled dependency management does not consume its configured files."""
    assert _scan("dependency:\n  name: galaxy\n  enabled: false\n  options:\n    requirements-file: absent.yml\n") == []


def test_l117_detects_action_typos_beyond_permissive_schema() -> None:
    """The schema permits arbitrary strings, so action names need semantic checks."""
    findings = _scan("scenario:\n  test_sequence:\n    - convergge\n")
    assert any(item["rule_id"] == "L117" and item["line"] == 3 for item in findings)


def test_l117_accepts_repeated_actions_and_explicit_verify_playbooks() -> None:
    """Repeated verification and supported action arguments are valid."""
    assert (
        _scan(
            "scenario:\n  test_sequence:\n    - converge\n    - verify check.yml\n    - verify check.yml\n",
            {"molecule/default/check.yml": PLAYBOOK},
        )
        == []
    )


def test_l117_checks_explicit_action_argument_references() -> None:
    """Explicit verify and side-effect paths are checked even without playbook config."""
    findings = _scan("scenario:\n  test_sequence:\n    - side_effect missing.yml\n")
    assert any(item["rule_id"] == "L116" for item in findings)


def test_l118_unknown_context_does_not_become_missing_reference() -> None:
    """Unresolved values are incomplete assessment rather than definite bad paths."""
    findings = _scan("provisioner:\n  playbooks:\n    converge: ${EXTERNAL_PLAYBOOK}\n")
    assert findings
    assert {item["rule_id"] for item in findings} == {"L118"}
    assert len(findings) == 1


def test_l118_unknown_root_or_key_is_not_definitively_invalid() -> None:
    """Whole documents and mapping keys can depend on unavailable variables."""
    for source in ("${CONFIG}", "${CONFIG_KEY}: value\n"):
        findings = _scan(source)
        assert {item["rule_id"] for item in findings} == {"L118"}


def test_l115_extreme_nesting_does_not_abort_independent_scenarios() -> None:
    """A parser recursion limit becomes a config finding rather than RPC failure."""
    findings = _scan("x: " + "[" * 1500 + "]" * 1500, {"molecule/good/molecule.yml": b""})
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L115"


def test_l118_does_not_use_daemon_environment() -> None:
    """Local environment secrets must not influence remote snapshot validation."""
    source = "provisioner:\n  playbooks:\n    converge: ${EXTERNAL_PLAYBOOK}\n"
    before = _scan(source)
    with patch.dict("os.environ", {"EXTERNAL_PLAYBOOK": "daemon-secret-value"}):
        after = _scan(source)
    assert before == after
    assert "daemon-secret-value" not in str(after)


def test_l118_treats_external_paths_as_unavailable_context(tmp_path: Path) -> None:
    """A real host file outside the snapshot is never used to satisfy references.

    Args:
        tmp_path: Directory outside the uploaded file mapping.
    """
    host_file = tmp_path / "host.yml"
    host_file.write_bytes(PLAYBOOK)
    findings = _scan(f"provisioner:\n  playbooks:\n    converge: {host_file}\n")
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_l118_uses_supplied_environment_file_without_exposing_values() -> None:
    """Known environment-file values can resolve references reproducibly."""
    source = "provisioner:\n  playbooks:\n    converge: ${PLAYBOOK}\n"
    assert _scan(source, {".env.yml": b"PLAYBOOK: converge.yml\n", "molecule/default/converge.yml": PLAYBOOK}) == []


def test_l118_honors_default_for_known_empty_environment_value() -> None:
    """A supplied empty value uses the shell-style nonempty default."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: ${PLAYBOOK:-converge.yml}\n",
            {".env.yml": b"PLAYBOOK: ''\n", "molecule/default/converge.yml": PLAYBOOK},
        )
        == []
    )


@pytest.mark.parametrize("operator", [":-", "-"])  # type: ignore[untyped-decorator]
def test_environment_default_without_supplied_value(operator: str) -> None:
    """Static defaults resolve when the snapshot supplies no variable value.

    Args:
        operator: Molecule's supported default substitution operator.
    """
    assert (
        _scan(
            f"provisioner:\n  playbooks:\n    converge: ${{PLAYBOOK{operator}converge.yml}}\n",
            {"molecule/default/converge.yml": PLAYBOOK},
        )
        == []
    )


def test_expanded_recursive_yaml_does_not_abort_independent_scenarios() -> None:
    """Environment substitution cannot bypass the YAML alias guard."""
    findings = _scan(
        "x: ${INJECT}\n",
        {
            ".env.yml": b"INJECT: '&loop [*loop]'\n",
            "molecule/good/molecule.yml": b"scenario:\n  test_sequence: [invalid]\n",
        },
    )
    assert {item["rule_id"] for item in findings} == {"L115", "L117"}


def test_l118_preserves_escaped_dollar_in_literal_filename() -> None:
    """Escaped dollars remain literal rather than becoming environment inputs."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: $$PLAYBOOK.yml\n",
            {"molecule/default/$PLAYBOOK.yml": PLAYBOOK},
        )
        == []
    )


def test_l115_does_not_expose_interpolated_secret_keys() -> None:
    """Schema diagnostics cannot echo secrets interpolated into mapping keys."""
    findings = _scan("${SECRET}: value\n", {".env.yml": b"SECRET: very-private-value\n"})
    assert any(item["rule_id"] == "L115" for item in findings)
    assert "very-private-value" not in str(findings)


def test_l116_ignores_inactive_driver_overrides() -> None:
    """An unused driver's playbook mapping does not determine active references."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    docker:\n      converge: absent.yml\n",
        )
        == []
    )


def test_l118_does_not_parse_testinfra_python_as_ansible_yaml() -> None:
    """Verifier-specific arguments do not become Ansible structural errors."""
    findings = _scan(
        "verifier:\n  name: testinfra\nscenario:\n  test_sequence:\n    - verify tests/\n",
        {"molecule/default/tests/test_service.py": b"def test_service():\n    assert True\n"},
    )
    assert findings
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_l118_reports_external_driver_coverage_limit() -> None:
    """Core schema success does not imply plugin-specific validation or support."""
    findings = _scan("driver:\n  name: podman\n")
    assert any(item["rule_id"] == "L118" and "driver-specific" in str(item["message"]) for item in findings)


def test_l119_reports_referenced_playbook_yaml_errors() -> None:
    """Malformed referenced playbooks receive file-specific diagnostics."""
    findings = _scan(
        "provisioner:\n  playbooks:\n    converge: converge.yml\n",
        {"molecule/default/converge.yml": b"- hosts: all\n  tasks: [\n"},
    )
    assert any(item["rule_id"] == "L119" and item["file"] == "molecule/default/converge.yml" for item in findings)


def test_l119_reports_task_lists_used_as_playbooks() -> None:
    """A referenced task list requires a wrapping playbook."""
    findings = _scan(
        "provisioner:\n  playbooks:\n    converge: converge.yml\n",
        {"molecule/default/converge.yml": b"- name: Task\n  ansible.builtin.debug:\n    msg: test\n"},
    )
    assert any(item["rule_id"] == "L119" for item in findings)


def test_l119_accepts_import_only_playbooks_without_evaluating_jinja() -> None:
    """An import-only scenario is structurally valid without rendering its target."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: converge.yml\n",
            {
                "molecule/default/converge.yml": (
                    b'- ansible.builtin.import_playbook: "{{ molecule_project_directory }}/site.yml"\n'
                ),
                "site.yml": PLAYBOOK,
            },
        )
        == []
    )


def test_l115_l119_work_without_graph_or_molecule_execution() -> None:
    """The Native transport runs config checks even when graph data is absent."""
    request = validate_pb2.ValidateRequest(files=[common_pb2.File(path=CONFIG, content=b"provisioner: [\n")])
    with patch("subprocess.run", side_effect=AssertionError("No project commands may run")):
        result = _run_native(request)
    assert len(result.violations) == 1
    assert result.violations[0]["rule_id"] == "L115"
    assert result.violations[0]["scope"] == "collection"


def test_l115_l119_metadata_and_catalog() -> None:
    """Automatic file rules have stable IDs, Molecule tags, and manual scope."""
    from apme_engine.rule_catalog import collect_all_rules, get_rule_documentation

    catalog = {rule.rule_id: rule for rule in collect_all_rules()}
    for rule in MOLECULE_RULES:
        assert "molecule" in rule.tags
        assert rule.scope == "collection"
        assert catalog[rule.rule_id].enabled
        assert catalog[rule.rule_id].category == "lint"
        assert get_rule_documentation(rule.rule_id)


async def test_l115_native_rpc_checks_files_without_graph() -> None:
    """Real RPC adaptation returns file diagnostics without requiring a graph."""
    from apme_engine.daemon.native_validator_server import NativeValidatorServicer

    request = validate_pb2.ValidateRequest(
        request_id="molecule-config-only",
        files=[common_pb2.File(path=CONFIG, content=b"provisioner: [\n")],
    )
    response = await NativeValidatorServicer().Validate(request, None)  # type: ignore[arg-type]
    assert response.request_id == "molecule-config-only"  # type: ignore[attr-defined]
    assert response.diagnostics.files_received == 1  # type: ignore[attr-defined]
    assert response.diagnostics.violations_found == 1  # type: ignore[attr-defined]
    assert response.violations[0].rule_id == "L115"  # type: ignore[attr-defined]


def test_l115_l119_use_existing_rule_overrides() -> None:
    """Rules can be disabled or assigned severity using ordinary config."""
    from apme.v1.engine_pb2 import RuleConfig
    from apme_engine.daemon.engine_scan import _apply_rule_configs

    findings = _scan("provisioner: [\n")
    assert _apply_rule_configs(findings, [RuleConfig(rule_id="L115", enabled=False)]) == []
