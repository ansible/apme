"""Behavioral coverage for automatic Molecule L115-L119 validation."""

from pathlib import Path
from unittest.mock import patch

import pytest

from apme.v1 import common_pb2, validate_pb2
from apme_engine.daemon.native_validator_server import _run_native
from apme_engine.graph.types import ViolationDict
from apme_engine.molecule import validate_molecule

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


def test_l115_l119_survive_approval_reconciliation() -> None:
    """Approval reconciliation retains config findings outside the graph ledger."""
    from apme.v1.engine_pb2 import FixReport
    from apme_engine.daemon.session import SessionState
    from apme_engine.daemon.session_approval import _reconcile_after_approval
    from apme_engine.graph.content_graph import ContentGraph

    session = SessionState(session_id="molecule-preserve")
    session.file_violations = _scan("provisioner: [\n")
    session.report = FixReport(passes=1)
    _reconcile_after_approval(session, ContentGraph(), set())
    assert len(session.remaining_manual) == 1
    assert session.remaining_manual[0]["rule_id"] == "L115"
    assert session.report.remaining_manual == 1
    session.reset_partial_run_state()
    assert session.file_violations == []


def test_l115_malformed_configuration_can_pass_the_project_loading_stage(tmp_path: Path) -> None:
    """Malformed config does not need a successful playbook graph to reach Native.

    Args:
        tmp_path: Isolated project and loader data directory.
    """
    from apme_engine.runner import run_scan

    config = tmp_path / CONFIG
    config.parent.mkdir(parents=True)
    config.write_text("provisioner: [\n")
    run_scan(str(tmp_path), str(tmp_path / ".apme-data"))
    result = _run_native(
        validate_pb2.ValidateRequest(files=[common_pb2.File(path=CONFIG, content=config.read_bytes())])
    )
    assert any(item["rule_id"] == "L115" for item in result.violations)


async def test_l115_preserved_in_full_assessment_result_with_empty_graph(tmp_path: Path) -> None:
    """File-only findings survive the real graph assessment/reporting workflow.

    Args:
        tmp_path: Isolated project directory.
    """
    import asyncio
    from types import SimpleNamespace

    from apme_engine.daemon.engine_server import EngineServicer
    from apme_engine.daemon.session import SessionState
    from apme_engine.graph.content_graph import ContentGraph
    from apme_engine.remediation.registry import TransformRegistry

    config = tmp_path / CONFIG
    config.parent.mkdir(parents=True)
    config.write_text("provisioner: [\n")
    session = SessionState(session_id="molecule-assessment")
    session.working_files = {CONFIG: config.read_bytes()}
    session.original_files = dict(session.working_files)

    async def scan(paths: list[str]) -> list[ViolationDict]:
        """Return actual config findings for the supplied working snapshot.

        Args:
            paths: Requested assessment paths.

        Returns:
            File-based findings from the Native checker.
        """
        assert paths == [str(config)]
        return validate_molecule(session.working_files)

    async def heartbeat() -> None:
        """Provide a no-op heartbeat for the synchronous test assessment."""

    servicer = EngineServicer.__new__(EngineServicer)
    events = [
        event
        async for event in servicer._session_graph_remediate(
            session=session,
            scan_id="molecule-assessment",
            registry=TransformRegistry(),
            scan_fn=scan,
            captured_graph=[ContentGraph()],
            yaml_paths=[str(config)],
            temp_dir=tmp_path,
            max_passes=1,
            progress_queue=asyncio.Queue(),
            progress_callback=lambda *args, **kwargs: None,
            _heartbeat=heartbeat,
            format_content=lambda *args, **kwargs: SimpleNamespace(changed=False),
            format_diffs=[],
        )
    ]
    assert any(event.WhichOneof("event") == "result" for event in events)
    assert len(session.remaining_manual) == 1
    assert session.remaining_manual[0]["rule_id"] == "L115"
    assert session.report is not None
    assert session.report.remaining_manual == 1


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "directory", ["molecule/default", "extensions/molecule/group/default"]
)
def test_molecule_playbooks_retain_ordinary_native_lint_rules(tmp_path: Path, directory: str) -> None:
    """Role and collection scenario playbooks retain ordinary task lint coverage.

    Args:
        tmp_path: Isolated project directory.
        directory: Role or collection scenario layout.
    """
    import json

    from apme_engine.graph.content_graph import ContentGraph
    from apme_engine.runner import run_scan

    scenario = tmp_path / directory
    scenario.mkdir(parents=True)
    config = scenario / "molecule.yml"
    config.write_text("platforms: []\n")
    playbook = scenario / "converge.yml"
    playbook.write_text("- hosts: all\n  tasks:\n    - name: Probe\n      debug:\n        msg: example\n")
    context = run_scan(str(tmp_path), str(tmp_path / ".apme-data"))
    graph = getattr(context.scandata, "content_graph", None)
    assert isinstance(graph, ContentGraph)
    request = validate_pb2.ValidateRequest(
        content_graph_data=json.dumps(graph.to_dict()).encode(),
        files=[
            common_pb2.File(path=f"{directory}/molecule.yml", content=config.read_bytes()),
            common_pb2.File(path=f"{directory}/converge.yml", content=playbook.read_bytes()),
        ],
    )
    result = _run_native(request)
    assert any(item["rule_id"] == "L026" and "converge.yml" in str(item["file"]) for item in result.violations)


def test_native_inherited_empty_scenario_and_shared_state() -> None:
    """An empty scenario inherits native config without legacy required fields."""
    shared = b"ansible:\n  playbooks:\n    converge: ../shared/site.yml\nshared_state: true\n"
    assert _scan("", {".config/molecule/config.yml": shared, "molecule/shared/site.yml": PLAYBOOK}) == []


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "source",
    [
        "ansible: []\n",
        "ansible:\n  executor:\n    backend: unknown-backend\n",
        "ansible:\n  executor:\n    args:\n      ansible_playbook: wrong-type\n",
        "ansible:\n  executor:\n    unexpected_option: true\n",
        "ansible: {}\nshared_state: wrong-type\n",
    ],
)
def test_native_schema_rejects_invalid_structure(source: str) -> None:
    """Native support validates actual executor and shared-state structure.

    Args:
        source: Native configuration with an invalid setting.
    """
    findings = _scan(source)
    assert any(item["rule_id"] == "L115" for item in findings)


def test_native_missing_playbook_has_native_source_location() -> None:
    """Native paths participate in reference checks with precise attribution."""
    findings = _scan("ansible:\n  playbooks:\n    converge: missing.yml\n")
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["path"] == "$.ansible.playbooks.converge"
    assert findings[0]["line"] == 3


def test_native_referenced_playbook_structure_is_validated() -> None:
    """Native referenced YAML is assessed without invoking Molecule."""
    findings = _scan(
        "ansible:\n  playbooks:\n    converge: converge.yml\n",
        {"molecule/default/converge.yml": b"settings: data\n"},
    )
    assert any(item["rule_id"] == "L119" for item in findings)


def test_native_retains_upstream_converge_filename_fallback() -> None:
    """The newer provisioner still accepts playbook.yml as converge.yml fallback."""
    assert (
        _scan(
            "ansible:\n  playbooks:\n    converge: converge.yml\n",
            {"molecule/default/playbook.yml": PLAYBOOK},
        )
        == []
    )


def test_native_unknown_reference_remains_incomplete() -> None:
    """Dynamic native references produce one coverage notice, not schema errors."""
    findings = _scan("ansible:\n  playbooks:\n    converge: ${PLAYBOOK_PATH}\n")
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L118"


def test_native_reference_overrides_inherited_value() -> None:
    """Native overrides replace inherited references without stale diagnostics."""
    assert (
        _scan(
            "ansible:\n  playbooks:\n    converge: converge.yml\n",
            {
                ".config/molecule/config.yml": b"ansible:\n  playbooks:\n    converge: missing.yml\n",
                "molecule/default/converge.yml": PLAYBOOK,
            },
        )
        == []
    )


def test_native_migration_preserves_upstream_legacy_precedence_and_origins() -> None:
    """Explicit legacy settings replace native ones after layers are merged."""
    findings = _scan(
        "ansible:\n  playbooks:\n    converge: converge.yml\n",
        {
            ".config/molecule/config.yml": b"provisioner:\n  playbooks:\n    converge: missing.yml\n",
            "molecule/default/converge.yml": PLAYBOOK,
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["file"] == ".config/molecule/config.yml"
    assert findings[0]["path"] == "$.provisioner.playbooks.converge"
    assert findings[0]["line"] == 3


def test_native_migrated_args_retain_source_for_schema_error() -> None:
    """Errors after migration point to supplied legacy settings rather than defaults."""
    findings = _scan("shared_state: true\nprovisioner:\n  ansible_args: wrong-type\n")
    schema = [item for item in findings if item["rule_id"] == "L115"]
    assert len(schema) == 1
    assert schema[0]["path"] == "$.provisioner.ansible_args"
    assert schema[0]["line"] == 3


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "source",
    [
        "ansible: []\nprovisioner:\n  playbooks:\n    converge: missing.yml\n",
        "ansible:\n  executor: []\nprovisioner:\n  ansible_args: []\n",
        "ansible:\n  executor:\n    args: []\nprovisioner:\n  ansible_args: []\n",
        "ansible: {}\nprovisioner: []\n",
    ],
)
def test_native_invalid_migration_parents_do_not_abort_validation(source: str) -> None:
    """Malformed mixed configuration remains a schema diagnostic.

    Args:
        source: Native/legacy combination with a malformed parent node.
    """
    assert any(item["rule_id"] == "L115" for item in _scan(source))


def test_native_sequences_and_playbook_arguments_receive_checks() -> None:
    """Native scenarios retain action checks and support repeated verify stages."""
    source = "ansible: {}\nscenario:\n  test_sequence:\n    - verify check.yml\n    - verify check.yml\n"
    assert _scan(source, {"molecule/default/check.yml": PLAYBOOK}) == []
    assert any(item["rule_id"] == "L116" for item in _scan(source))
    assert any(item["rule_id"] == "L117" for item in _scan(source.replace("verify check.yml", "veriffy")))


def test_native_and_legacy_scenarios_are_independent() -> None:
    """Mixed repositories can contain both families in one uploaded snapshot."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: converge.yml\n",
            {
                "molecule/default/converge.yml": PLAYBOOK,
                "molecule/native/molecule.yml": b"ansible:\n  playbooks:\n    converge: converge.yml\n",
                "molecule/native/converge.yml": PLAYBOOK,
            },
        )
        == []
    )


def test_bundled_molecule_profiles_have_verified_provenance() -> None:
    """Both offline schemas are immutable snapshots with matching hashes."""
    import hashlib
    import json

    from apme_engine import molecule

    assets = Path(molecule.__file__).parent / "data"
    manifest = json.loads((assets / "provenance.json").read_text())
    assert manifest["minimum_version"] == "24.9.0"
    assert {profile["version"] for profile in manifest["profiles"]} == {"24.9.0", "26.11.0"}
    for profile in manifest["profiles"]:
        assert len(profile["commit"]) == 40
        blob = (assets / f"molecule-{profile['version']}.json").read_bytes()
        assert hashlib.sha256(blob).hexdigest() == profile["schema_sha256"]
        assert profile["commit"] in profile["schema_url"]
        driver_blob = (assets / f"driver-{profile['version']}.json").read_bytes()
        assert hashlib.sha256(driver_blob).hexdigest() == profile["driver_schema_sha256"]
        assert profile["commit"] in profile["driver_schema_url"]


def test_source_identity_and_inline_suppression_remain_local() -> None:
    """Independent missing references retain distinct full-mode suppressions."""
    from apme.v1.engine_pb2 import RuleConfig
    from apme_engine.daemon.engine_scan import _apply_rule_configs, _filter_file_noqa
    from apme_engine.fingerprint import compute_fingerprint

    findings = _scan("provisioner:\n  playbooks:\n    converge: missing.yml  # noqa: L116\n    prepare: other.yml\n")
    assert len(findings) == 2
    fingerprints = {compute_fingerprint(str(item["rule_id"]), str(item["original_yaml"])) for item in findings}
    assert len(fingerprints) == 2
    kept = _filter_file_noqa(findings)
    assert len(kept) == 1
    assert kept[0]["line"] == 4
    assert (
        len(_filter_file_noqa(_apply_rule_configs(findings, [RuleConfig(rule_id="L116", enabled=True, enforced=True)])))
        == 2
    )


def test_yaml_merge_preserves_explicit_reference_origins() -> None:
    """An anchored missing reference retains its original source and line."""
    findings = _scan("provisioner:\n  env: &playbooks\n    converge: missing.yml\n  playbooks:\n    <<: *playbooks\n")
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["line"] == 3


def test_l119_accepts_yaml_merged_play_keys() -> None:
    """A hosts key provided through a safe YAML merge is a valid play."""
    assert not _scan(
        "provisioner:\n  playbooks:\n    converge: converge.yml\n",
        {
            "molecule/default/converge.yml": b"- <<: {hosts: all}\n  tasks: []\n",
        },
    )


def test_interpolation_precedes_flow_sequence_parsing() -> None:
    """Molecule placeholders can become valid YAML only after substitution."""
    assert not _scan("provisioner:\n  ansible_args: [${ARG}]\n", {".env.yml": b"ARG: --check\n"})


def test_unresolved_flow_sequence_needs_context() -> None:
    """Unexpanded flow placeholders cannot prove that config YAML is invalid."""
    findings = _scan("provisioner:\n  ansible_args: [${ARG}]\n")
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_legacy_stage_mapping_is_not_a_path() -> None:
    """Only driver override sections may map stage names to references."""
    findings = _scan("provisioner:\n  playbooks:\n    converge: {}\n")
    assert any(item["rule_id"] == "L116" for item in findings)


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "source",
    [
        "driver:\n  options:\n    managed: wrong\n",
        "platforms:\n  - groups: [test]\n",
    ],
)
def test_default_driver_schema_is_assessed(source: str) -> None:
    """The built-in driver contract supplements the permissive core schema.

    Args:
        source: Invalid default-driver fragment.
    """
    assert any(item["rule_id"] == "L115" for item in _scan(source))


def test_unknown_conditional_selector_does_not_prove_branch_invalid() -> None:
    """An unresolved dependency type cannot select a definitive schema branch."""
    findings = _scan("dependency:\n  name: ${DEPENDENCY}\n")
    assert {item["rule_id"] for item in findings} == {"L118"}


@pytest.mark.parametrize("section", ["provisioner", "ansible"])  # type: ignore[untyped-decorator]
def test_misspelled_playbook_stage_is_not_silently_accepted(section: str) -> None:
    """A present file does not make an unused stage name valid.

    Args:
        section: Legacy or native configuration family.
    """
    findings = _scan(
        f"{section}:\n  playbooks:\n    convergge: converge.yml\n", {"molecule/default/converge.yml": PLAYBOOK}
    )
    assert any(item["rule_id"] == "L115" for item in findings)


@pytest.mark.parametrize("section", ["provisioner", "ansible"])  # type: ignore[untyped-decorator]
def test_unknown_playbook_stage_needs_context(section: str) -> None:
    """An unresolved key cannot prove a playbook stage is invalid.

    Args:
        section: Legacy or native configuration family.
    """
    findings = _scan(f'{section}:\n  playbooks:\n    "${{STAGE}}": converge.yml\n')
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_ignored_lifecycle_arguments_have_a_semantic_warning() -> None:
    """Unused converge arguments are diagnosed without treating them as files."""
    findings = _scan('scenario:\n  test_sequence: ["converge ignored.yml"]\n')
    assert {item["rule_id"] for item in findings} == {"L117"}
    assert "ignored" in str(findings[0]["message"])


def test_scenario_name_uses_merged_override() -> None:
    """Explicit and inherited scenario names resolve before the second load."""
    for shared in (False, True):
        name = "scenario:\n  name: renamed\n"
        source = "provisioner:\n  playbooks:\n    converge: ${MOLECULE_SCENARIO_NAME}.yml\n"
        extra = {"molecule/default/renamed.yml": PLAYBOOK}
        if shared:
            extra[".config/molecule/config.yml"] = name.encode()
        else:
            source += name
        assert not _scan(source, extra)


def test_native_collection_scenario_name_includes_nested_path() -> None:
    """Native collection names are relative to extensions/molecule."""
    root = "extensions/molecule/group/default/"
    assert not validate_molecule(
        {
            root + "molecule.yml": b"ansible:\n  playbooks:\n    converge: ${MOLECULE_SCENARIO_NAME}.yml\n",
            root + "group/default.yml": PLAYBOOK,
        }
    )


def test_repeated_action_playbooks_are_parsed_once() -> None:
    """Repeated valid verification steps do not repeat structural parsing."""
    from apme_engine.molecule import analysis

    with patch.object(analysis, "_playbook", wraps=analysis._playbook) as assess:
        assert not _scan(
            'scenario:\n  test_sequence: ["verify check.yml", "verify check.yml"]\n',
            {
                "molecule/default/check.yml": PLAYBOOK,
            },
        )
    assert assess.call_count == 1


def test_dynamic_import_context_is_never_evaluated() -> None:
    """Unknown import expressions produce a coverage notice without execution."""
    with patch("subprocess.run", side_effect=AssertionError("No expressions may execute")):
        findings = _scan(
            "",
            {"molecule/default/converge.yml": b"- import_playbook: \"{{ lookup('pipe', 'unexpected-command') }}\"\n"},
        )
    assert {item["rule_id"] for item in findings} == {"L118"}


async def test_fix_session_passes_non_yaml_reference_targets() -> None:
    """The real session scan closure retains uploaded INI inventory content."""
    from collections.abc import AsyncIterator, Awaitable, Callable
    from types import SimpleNamespace
    from typing import cast

    from apme.v1.engine_pb2 import SessionEvent
    from apme_engine.daemon.engine_server import EngineServicer
    from apme_engine.daemon.session import SessionState

    session = SessionState(session_id="molecule-full-snapshot")
    session.working_files = {
        CONFIG: b"provisioner:\n  inventory:\n    links:\n      hosts: inventory.ini\n",
        "molecule/default/inventory.ini": b"[all]\ninstance\n",
    }
    session.original_files = dict(session.working_files)
    seen: list[str] = []

    async def pipeline(
        _self: EngineServicer, root: Path, files: list[common_pb2.File], scan_id: str, **options: object
    ) -> object:
        """Exercise Native against precisely the files dispatched by the session.

        Args:
            _self: Patched servicer instance.
            root: Materialized project root.
            files: Actual dispatched snapshot.
            scan_id: Scan correlation ID.
            **options: Scan options passed by the session.

        Returns:
            Empty pipeline metadata with real Native file findings.
        """
        seen.extend(file.path for file in files)
        from apme_engine.daemon.engine_scan import ScanOutcome

        findings = _run_native(validate_pb2.ValidateRequest(files=files)).violations
        return ScanOutcome(
            violations=list(findings),
            diagnostics=None,
            session_id="",
            validator_logs=[],
            hierarchy_payload={},
            venv=None,
            requirements_files=[],
            specified_fqcns=set(),
            learned_fqcns=set(),
            content_graph=None,
        )

    async def assess(_self: EngineServicer, **options: object) -> AsyncIterator[SessionEvent]:
        """Invoke the real scan closure without graph remediation machinery.

        Args:
            _self: Patched servicer instance.
            **options: Session assessment inputs, including the scan callback.

        Yields:
            SessionEvent: Marker after successful snapshot assessment.
        """
        scan = cast(Callable[[list[str]], Awaitable[list[ViolationDict]]], options["scan_fn"])
        assert await scan(cast(list[str], options["yaml_paths"])) == []
        yield SessionEvent()

    servicer = EngineServicer()
    try:
        with (
            patch.object(EngineServicer, "_format_files", return_value=SimpleNamespace(diffs=[], skipped=[])),
            patch.object(EngineServicer, "_scan_pipeline", pipeline),
            patch.object(EngineServicer, "_session_graph_remediate", assess),
        ):
            _ = [event async for event in servicer._session_process(session, "molecule-full-snapshot")]
    finally:
        session.cleanup()
    assert set(seen) == set(session.working_files)


def test_complex_yaml_keys_cannot_hide_alias_cycles() -> None:
    """Complex-key values cannot bypass structural limits or lose other findings."""
    findings = _scan(
        "provisioner:\n  env:\n    ? [a, b]\n    : &cycle [*cycle]\n",
        {
            "molecule/other/molecule.yml": b"scenario:\n  test_sequence: [invalid]\n",
        },
    )
    assert {item["rule_id"] for item in findings} == {"L115", "L117"}


def test_literal_playbook_imports_are_checked_recursively() -> None:
    """Local import targets receive static structure and missing-file checks."""
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: ../shared/site.yml\n",
            "molecule/shared/site.yml": b"- import_playbook: missing.yml\n",
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["file"] == "molecule/shared/site.yml"


def test_playbook_import_cycles_terminate_statically() -> None:
    """Recursive imports produce a diagnostic without execution or recursion failure."""
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: ../shared/site.yml\n",
            "molecule/shared/site.yml": b"- import_playbook: ../default/converge.yml\n",
        },
    )
    assert any(item["rule_id"] == "L119" for item in findings)


def test_yaml_merged_imports_are_checked_statically() -> None:
    """Imports inherited through YAML merge keys cannot bypass traversal."""
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- <<: {import_playbook: ../../site.yml}\n",
            "site.yml": b"- import_playbook: missing.yml\n",
        },
    )
    assert any(item["rule_id"] == "L116" and item["file"] == "site.yml" for item in findings)


def test_projects_without_molecule_are_unchanged() -> None:
    """Both public helpers accept ordinary projects without scenario files."""
    from apme_engine.molecule import molecule_playbook_paths

    files = {"site.yml": PLAYBOOK}
    assert validate_molecule(files) == []
    assert molecule_playbook_paths(files) == frozenset()


def test_recursive_yaml_findings_support_full_fingerprints() -> None:
    """Rejected alias cycles cannot crash downstream content suppression."""
    from apme_engine.fingerprint import compute_fingerprint

    findings = _scan("x: &cycle [*cycle]\n")
    assert findings[0]["rule_id"] == "L115"
    assert compute_fingerprint("L115", str(findings[0]["original_yaml"]))


@pytest.mark.parametrize("action", ["create", "destroy", "prepare"])  # type: ignore[untyped-decorator]
def test_collection_import_without_uploaded_collection_is_context(action: str) -> None:
    """Collection imports need collection context rather than a local file.

    Args:
        action: Collection playbook named in the reported deployed output.
    """
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": (
                f"- ansible.builtin.import_playbook: david_igou.molecule_provisioners.{action}\n".encode()
            )
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L118"
    assert "collection" in str(findings[0]["message"]).lower()


@pytest.mark.parametrize("reference", ["example.testing.create", "example.testing.nested.create.yaml"])  # type: ignore[untyped-decorator]
def test_uploaded_collection_import_is_assessed(reference: str) -> None:
    """Available collection playbooks get the same structural checks as local files.

    Args:
        reference: FQCN with or without subdirectories and an extension.
    """
    target = "collections/ansible_collections/example/testing/playbooks/"
    target += "nested/create.yaml" if reference.endswith(".yaml") else "create.yml"
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": f"- import_playbook: {reference}\n".encode(),
            target: b"settings: not-a-playbook\n",
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L119"
    assert findings[0]["file"] == target


def test_collection_project_import_uses_supplied_metadata() -> None:
    """A source collection can refer to its own playbooks through its FQCN."""
    assert not _scan(
        "",
        {
            "galaxy.yml": b"namespace: example\nname: testing\n",
            "molecule/default/converge.yml": b"- import_playbook: example.testing.create\n",
            "playbooks/create.yml": PLAYBOOK,
        },
    )


@pytest.mark.parametrize("section", ["ansible", "provisioner"])  # type: ignore[untyped-decorator]
def test_molecule_generated_inventory_argument_is_valid(section: str) -> None:
    """Molecule provides ephemeral paths; argument use does not need their contents.

    Args:
        section: Native or legacy argument layout.
    """
    arguments = "['--inventory=${MOLECULE_EPHEMERAL_DIRECTORY}/inventory/']"
    source = (
        f"ansible:\n  executor:\n    args:\n      ansible_playbook: {arguments}\n"
        if section == "ansible"
        else f"provisioner:\n  ansible_args: {arguments}\n"
    )
    assert not _scan(source)


def test_generated_playbook_reference_still_needs_context() -> None:
    """A symbolic generated path must never turn into a missing local file."""
    findings = _scan("ansible:\n  playbooks:\n    converge: ${MOLECULE_EPHEMERAL_DIRECTORY}/generated.yml\n")
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_shared_optional_reference_identifies_each_affected_scenario() -> None:
    """Shared file origins must not collapse distinct scenario-relative absences."""
    findings = _scan(
        "",
        {
            ".config/molecule/config.yml": b"ansible:\n  playbooks:\n    side_effect: side_effect.yml\n",
            "molecule/other/molecule.yml": b"",
            "molecule/present/molecule.yml": b"",
            "molecule/present/side_effect.yml": PLAYBOOK,
        },
    )
    assert len(findings) == 2
    assert all(item["rule_id"] == "L116" for item in findings)
    assert all(item["file"] == ".config/molecule/config.yml" and item["line"] == 3 for item in findings)
    assert all("optional" in str(item["message"]) and "skip" in str(item["message"]) for item in findings)
    assert any("molecule/default/molecule.yml" in str(item["message"]) for item in findings)
    assert any("molecule/other/molecule.yml" in str(item["message"]) for item in findings)
    assert not any("molecule/present/molecule.yml" in str(item["message"]) for item in findings)


@pytest.mark.parametrize("extension", ["", ".yml", ".yaml"])  # type: ignore[untyped-decorator]
def test_collection_import_supports_uploaded_install_layout(extension: str) -> None:
    """Qualified targets preserve Ansible's extension lookup conventions.

    Args:
        extension: Explicit import extension, if supplied.
    """
    assert not _scan(
        "",
        {
            "molecule/default/converge.yml": f"- import_playbook: example.testing.prepare{extension}\n".encode(),
            "ansible_collections/example/testing/playbooks/prepare" + (extension or ".yaml"): PLAYBOOK,
        },
    )


def test_dotted_local_playbook_is_not_assumed_to_be_a_collection() -> None:
    """Explicit local dotted paths still get missing-file checks."""
    findings = _scan("", {"molecule/default/converge.yml": b"- import_playbook: ./example.testing.prepare.yml\n"})
    assert {item["rule_id"] for item in findings} == {"L116"}
    assert not _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: example.testing.prepare.yml\n",
            "molecule/default/example.testing.prepare.yml": PLAYBOOK,
        },
    )


def test_unrelated_collection_metadata_cannot_satisfy_an_import() -> None:
    """Uploaded playbooks are not assigned to a collection with a different name."""
    findings = _scan(
        "",
        {
            "galaxy.yml": b"namespace: unrelated\nname: collection\n",
            "molecule/default/converge.yml": b"- import_playbook: example.testing.prepare\n",
            "playbooks/prepare.yml": PLAYBOOK,
        },
    )
    assert {item["rule_id"] for item in findings} == {"L118"}


def test_collection_playbook_imports_keep_missing_local_targets() -> None:
    """Resolving an uploaded collection does not skip its ordinary local imports."""
    target = "collections/ansible_collections/example/testing/playbooks/prepare.yml"
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: example.testing.prepare\n",
            target: b"- import_playbook: missing.yml\n",
        },
    )
    assert len(findings) == 1
    assert findings[0]["rule_id"] == "L116"
    assert findings[0]["file"] == target


def test_runtime_path_recognition_preserves_unknown_variables_and_host_isolation() -> None:
    """Only documented generated variables are recognized, without host lookup."""
    source = (
        "ansible:\n  executor:\n    args:\n      ansible_playbook:\n"
        "        - --inventory=${MOLECULE_EPHEMERAL_DIRECTORY}/${EXTERNAL}\n"
    )
    with patch.dict("os.environ", {"EXTERNAL": "host-secret", "MOLECULE_EPHEMERAL_DIRECTORY": "host-private"}):
        findings = _scan(source)
    assert {item["rule_id"] for item in findings} == {"L118"}
    assert "host-secret" not in str(findings)
    assert "host-private" not in str(findings)


@pytest.mark.parametrize(
    "variable", ["MOLECULE_FILE", "MOLECULE_STATE_FILE", "MOLECULE_INSTANCE_CONFIG", "MOLECULE_INVENTORY_FILE"]
)  # type: ignore[untyped-decorator]
def test_generated_file_paths_remain_unavailable_references(variable: str) -> None:
    """Generated files cannot be claimed present merely by recognizing their names.

    Args:
        variable: Documented Molecule-generated runtime file variable.
    """
    findings = _scan(f"ansible:\n  playbooks:\n    converge: ${{{variable}}}\n")
    assert {item["rule_id"] for item in findings} == {"L118"}
