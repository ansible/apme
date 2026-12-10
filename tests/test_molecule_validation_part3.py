"""Behavioral coverage for automatic Molecule L115-L119 validation."""

from pathlib import Path
from unittest.mock import patch

import pytest

from apme.v1 import common_pb2, validate_pb2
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


def test_noqa_on_child_data_does_not_suppress_an_unrelated_import() -> None:
    """Only the diagnostic line controls inline suppression, not its child data."""
    from apme_engine.daemon.engine_scan import _filter_file_noqa

    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": (
                b"- import_playbook: first-missing.yml\n  vars:\n    note: value # noqa: L116\n"
                b"- import_playbook: second-missing.yml # noqa: L116\n"
            )
        },
    )
    assert len(findings) == 2
    kept = _filter_file_noqa(findings)
    assert len(kept) == 1
    assert kept[0]["line"] == 1
    assert "note:" in str(kept[0]["original_yaml"])


def test_l115_uses_the_profile_message_for_rejected_values() -> None:
    """Report the accepted set from the bundled profile instead of a keyword."""
    findings = _scan("driver:\n  name: ansible\n")
    assert [item["rule_id"] for item in findings] == ["L115"]
    message = str(findings[0]["message"])
    assert "24.9.0 schema: is not one of [" in message
    assert "anyOf" not in message


def test_l118_external_driver_notice_is_advisory() -> None:
    """A supported external driver needs a coverage notice, not a warning."""
    findings = _scan("driver:\n  name: docker\n")
    assert [(item["rule_id"], item["severity"]) for item in findings] == [("L118", "info")]


def test_l118_non_ansible_verifier_notice_is_advisory() -> None:
    """Verifier code outside Ansible playbooks is reported without gating CI."""
    findings = _scan("verifier:\n  name: testinfra\n")
    assert [item["severity"] for item in findings if item["rule_id"] == "L118"] == ["info"]


def test_escaped_dollar_suppresses_variable_context_notice() -> None:
    """`$$` stays an escaped literal, so it cannot be an unresolved reference."""
    findings = _scan("driver:\n  name: $$literal\n")
    assert [item["rule_id"] for item in findings] == ["L115"]


def test_equivalent_snapshot_spellings_resolve_shared_configuration() -> None:
    """`./`, doubled, and trailing-separator spellings address the same file."""
    findings = validate_molecule(
        {
            "./molecule/default/molecule.yml": b"driver:\n  name: default\n",
            "./.config//molecule/config.yml": b"verifier:\n  name: bogus\n",
        }
    )
    assert [(item["rule_id"], item["file"], item["line"]) for item in findings if item["rule_id"] == "L115"] == [
        ("L115", ".config/molecule/config.yml", 2)
    ]


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    ("path", "expected"),
    [
        ("$", True),
        ("$.driver.name", True),
        ("$[0].tasks", True),
        ("", False),
        ("3f1c9b7e-node-id", False),
        ("$x", False),
    ],
)
def test_file_finding_detection_matches_yaml_path_shape(path: str, expected: bool) -> None:
    """Only source positions are treated as file findings, not node identifiers.

    Args:
        path: Finding path field.
        expected: Whether the finding is a file diagnostic.
    """
    from apme_engine.daemon.engine_scan import _is_file_finding

    assert _is_file_finding({"path": path}) is expected


def test_wide_config_merge_does_not_rescan_all_origins_per_key() -> None:
    """Wide config layers have a bounded number of full source-map traversals."""
    from typing import cast
    from unittest.mock import MagicMock

    from apme_engine.molecule import analysis

    layer = analysis._load("config.yml", "".join(f"key_{index}: {index}\n" for index in range(2000)).encode(), {})
    origins = MagicMock(wraps=layer.origins)
    layer.origins = cast(dict[analysis.YamlPath, analysis._Location], origins)
    target = analysis._Document()
    analysis._merge(target, layer)
    assert len(target.data) == 2000
    assert len(target.origins) == 2000
    assert origins.items.call_count <= 4


async def test_native_rpc_reported_multi_scenario_pattern() -> None:
    """The deployed output pattern retains real coverage limits without false paths."""
    from apme_engine.daemon.native_validator_server import NativeValidatorServicer

    names = [
        "armbian-netboot",
        "codex-desktop",
        "default",
        "devenv",
        "ghapp",
        "grafana-kiosk",
        "kubernetes-k3s",
        "kubernetes-kubeadm",
        "kubernetes-vps",
        "linux-maintenance",
        "upsmonitor",
        "windows-domain",
        "windows-general",
        "windows-image-build",
    ]
    arguments = (
        "  executor:\n    args:\n      ansible_playbook:\n"
        "        - --inventory=${MOLECULE_EPHEMERAL_DIRECTORY}/inventory/\n"
    )
    files = {
        ".config/molecule/config.yml": (
            "ansible:\n"
            + arguments
            + "  playbooks:\n    create: ../shared/create.yml\n    destroy: ../shared/destroy.yml\n"
            "    prepare: ../shared/prepare.yml\n    side_effect: side_effect.yml\n"
        ).encode()
    }
    for name in names:
        files[f"molecule/{name}/molecule.yml"] = b""
        if name != "armbian-netboot":
            files[f"molecule/{name}/side_effect.yml"] = PLAYBOOK
    files["molecule/armbian-netboot/molecule.yml"] = (
        "ansible:\n"
        + arguments
        + "  playbooks:\n    create: create.yml\n    destroy: destroy.yml\n    prepare: prepare.yml\n"
    ).encode()
    for directory in ("shared", "armbian-netboot"):
        for action in ("create", "destroy", "prepare"):
            files[f"molecule/{directory}/{action}.yml"] = (
                f"- ansible.builtin.import_playbook: david_igou.molecule_provisioners.{action}\n".encode()
            )
    request = validate_pb2.ValidateRequest(
        files=[common_pb2.File(path=path, content=content) for path, content in files.items()]
    )
    with patch("subprocess.run", side_effect=AssertionError("Static checks cannot execute project code")):
        response = await NativeValidatorServicer().Validate(request, None)  # type: ignore[arg-type]
    findings = response.violations  # type: ignore[attr-defined]
    assert sum(finding.rule_id == "L116" for finding in findings) == 1
    assert sum(finding.rule_id == "L118" for finding in findings) == 6
    assert len(findings) == 7
    missing = next(finding for finding in findings if finding.rule_id == "L116")
    assert "molecule/armbian-netboot/molecule.yml" in missing.message
    assert "optional" in missing.message
    assert all("Collection" in finding.message for finding in findings if finding.rule_id == "L118")
    assert response.diagnostics.files_received == len(files)  # type: ignore[attr-defined]


@pytest.mark.parametrize("metadata", [b"namespace: example\nname: testing\n", b"namespace: [\n"])  # type: ignore[untyped-decorator]
def test_collection_metadata_is_parsed_once_per_request(metadata: bytes) -> None:
    """Repeated imports cache both valid and malformed project metadata.

    Args:
        metadata: Valid or malformed uploaded collection metadata.
    """
    from apme_engine.molecule import analysis

    source = "- import_playbook: example.testing.prepare\n" * 25
    with patch.object(analysis, "_load", wraps=analysis._load) as load:
        _scan(
            "",
            {
                "molecule/default/converge.yml": source.encode(),
                "galaxy.yml": metadata,
                "playbooks/prepare.yml": PLAYBOOK,
            },
        )
    assert sum(call.args[0] == "galaxy.yml" for call in load.call_args_list) == 1


def test_first_collection_copy_cannot_be_bypassed_to_find_a_playbook() -> None:
    """A later collection copy must not hide missing content in the first one."""
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": b"- import_playbook: example.testing.prepare\n",
            "collections/ansible_collections/example/testing/README.md": b"First installed copy",
            "ansible_collections/example/testing/playbooks/prepare.yml": PLAYBOOK,
        },
    )
    assert {item["rule_id"] for item in findings} == {"L118"}


@pytest.mark.parametrize("reference", ["123.testing.prepare", "class.testing.prepare", "example.class.prepare"])  # type: ignore[untyped-decorator]
def test_invalid_collection_identifiers_are_not_resolved_as_collections(reference: str) -> None:
    """Python-invalid collection names must retain local missing-reference checks.

    Args:
        reference: Identifier rejected by Ansible's collection loader.
    """
    namespace, collection, _ = reference.split(".")
    findings = _scan(
        "",
        {
            "molecule/default/converge.yml": f"- import_playbook: {reference}\n".encode(),
            f"ansible_collections/{namespace}/{collection}/playbooks/prepare.yml": PLAYBOOK,
        },
    )
    assert {item["rule_id"] for item in findings} == {"L116"}


def test_nested_collection_scenario_can_resolve_sibling_collection() -> None:
    """Scenarios in an installed source collection can inspect uploaded siblings."""
    root = "ansible_collections/example/testing/"
    assert not validate_molecule(
        {
            root + "extensions/molecule/default/molecule.yml": b"",
            root + "extensions/molecule/default/converge.yml": b"- import_playbook: other.tools.prepare\n",
            "ansible_collections/other/tools/playbooks/prepare.yml": PLAYBOOK,
        }
    )


def test_validators_share_neutral_molecule_analysis_without_importing_each_other() -> None:
    """L057 reuses the neutral assessment instead of the Native validator module.

    Ansible ``L057`` must exclude statically assessed scenario playbooks, and the
    Native validator must run L115-L119. Both read the same shared analysis, so
    that analysis lives in ``apme_engine.molecule`` and validator packages stay
    independent of one another (ADR-076).
    """
    import ast

    from apme_engine.molecule import molecule_playbook_paths

    validators_dir = Path(__file__).resolve().parent.parent / "src" / "apme_engine" / "validators"
    sibling_packages = {entry.name for entry in validators_dir.iterdir() if entry.is_dir()}
    sibling_packages = {name for name in sibling_packages if not name.startswith("_")}
    offenders: list[str] = []
    for module in sorted(validators_dir.rglob("*.py")):
        package = module.relative_to(validators_dir).parts[0]
        imported: list[str] = []
        for node in ast.walk(ast.parse(module.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imported.append(node.module)
            elif isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
        for name in imported:
            parts = name.split(".")
            if parts[:2] != ["apme_engine", "validators"] or len(parts) < 3:
                continue
            if parts[2] in sibling_packages - {package}:
                offenders.append(f"{module.relative_to(validators_dir)} imports {name}")
    assert offenders == []

    assert molecule_playbook_paths({"molecule/default/molecule.yml": b""}) == frozenset()


def test_shared_scenario_fragment_is_not_assessed_in_its_own_directory() -> None:
    """A shared fragment is only meaningful once a scenario layers it in.

    Molecule discovers ``molecule/*/molecule.yml`` for roles and
    ``extensions/molecule/**/molecule.yml`` for collections. Collection role
    tests commonly keep one shared configuration one directory deeper, where its
    scenario-relative references would all appear absent.
    """
    from apme_engine.molecule import molecule_playbook_closure

    fragment = {
        "molecule/zabbix_agent_tests/common/molecule.yml": (
            b"provisioner:\n  playbooks:\n    converge: converge.yml\n"
        ),
    }
    assert validate_molecule(fragment) == []
    assert molecule_playbook_closure(fragment) == (frozenset(), False)


def test_collection_nested_scenario_configuration_is_still_assessed() -> None:
    """Nested collection scenarios keep their checks."""
    findings = validate_molecule(
        {
            "extensions/molecule/group/agent/molecule.yml": b"provisioner:\n  playbooks:\n    converge: missing.yml\n",
        }
    )
    assert [finding["rule_id"] for finding in findings] == ["L116"]
    assert findings[0]["file"] == "extensions/molecule/group/agent/molecule.yml"


def test_jinja_comment_marker_needs_template_context() -> None:
    """A ``{# ... #}`` comment in a path is a template, not a literal filename."""
    findings = _scan(
        "provisioner:\n  playbooks:\n    converge: '{# note #}converge.yml'\n",
        {"molecule/default/converge.yml": PLAYBOOK},
    )
    assert [finding["rule_id"] for finding in findings] == ["L118"]
    assert findings[0]["severity"] == "medium"


def test_environment_fallback_resolves_a_supplied_default() -> None:
    """``${VAR:-$OTHER}`` follows Molecule's recursive fallback resolution."""
    assert (
        _scan(
            "provisioner:\n  playbooks:\n    converge: ${PLAYBOOK:-$OTHER}.yml\n",
            {".env.yml": b"OTHER: converge\n", "molecule/default/converge.yml": PLAYBOOK},
        )
        == []
    )


def test_unattached_notice_survives_approval_reconciliation() -> None:
    """A finding without a source position or graph node is retained verbatim.

    Skipped-check notices describe the run rather than a file or node, so no
    rescan or ledger query can reproduce them.
    """
    from apme.v1.engine_pb2 import FixReport
    from apme_engine.daemon.session import SessionState
    from apme_engine.daemon.session_approval import _reconcile_after_approval
    from apme_engine.graph.content_graph import ContentGraph

    notice: ViolationDict = {
        "rule_id": "L057",
        "severity": "info",
        "message": "Molecule runtime exclusions were limited to identified content",
        "file": "",
        "line": 1,
        "path": "",
        "scope": "playbook",
    }
    session = SessionState(session_id="molecule-unattached")
    session.unattached_violations = [dict(notice)]
    session.report = FixReport(passes=1)
    _reconcile_after_approval(session, ContentGraph(), set())
    assert [item["message"] for item in session.remaining_manual] == [notice["message"]]
    assert session.report.remaining_manual == 1
    session.reset_partial_run_state()
    assert session.unattached_violations == []


def test_unresolved_value_does_not_hide_unsupported_key() -> None:
    """A key with unknown context is still reported as unsupported.

    The key name is known statically, so an unresolved value only suppresses
    checks that depend on that value.
    """
    findings = _scan("bogus: ${UNSET_VALUE}\n")
    assert [finding["rule_id"] for finding in findings] == ["L115", "L118"]
    for finding in findings:
        assert finding["path"] == "$.bogus"
    assert "not supported" in str(findings[0]["message"])


def test_unresolved_key_name_is_not_reported_as_unsupported() -> None:
    """A template in the key position cannot be judged against the schema."""
    assert [finding["rule_id"] for finding in _scan("${KEY_NAME}: 1\n")] == ["L118"]


def test_expanded_duplicate_key_reports_the_source_line() -> None:
    """Substituted newlines must not move a diagnostic off the source line.

    The reported line has to name the duplicate key as written in the upload,
    because that is the line a suppression comment or an editor jump uses.
    """
    findings = _scan(
        "driver:\n  name: ${TOKEN}\n  name: delegated\n",
        {".env.yml": b"TOKEN: |\n  good\n  extra\n"},
    )
    assert [(finding["rule_id"], finding["line"]) for finding in findings] == [("L115", 3)]
    assert findings[0]["original_yaml"] == "  name: delegated"


def test_expansion_limit_counts_encoded_bytes() -> None:
    """A multi-byte substitution is charged in bytes, like the source limit."""
    value = "\U0001f600" * 1_048_500
    findings = _scan(
        "driver:\n  options:\n    image: ${TOKEN}${TOKEN}\n",
        {".env.yml": f'TOKEN: "{value}"\n'.encode()},
    )
    assert [finding["rule_id"] for finding in findings] == ["L115"]
    assert findings[0]["severity"] == "medium"


def test_molecule_yaml_scenario_notes_molecule_yml_discovery() -> None:
    """Molecule only discovers ``molecule.yml``, so a ``.yaml`` file is flagged.

    The configuration is still assessed; the notice explains why the scenario
    would never run.
    """
    findings = validate_molecule({"molecule/default/molecule.yaml": b"driver:\n  name: default\n"})
    assert [(finding["rule_id"], finding["severity"], finding["line"]) for finding in findings] == [("L118", "info", 1)]
    assert "molecule.yml" in str(findings[0]["message"])
    assert validate_molecule({"molecule/default/molecule.yml": b"driver:\n  name: default\n"}) == []


def test_snapshot_paths_outside_the_project_are_ignored() -> None:
    """Absolute and parent-relative keys never become diagnostic locations."""
    source = b"driver:\n  name: ${UNSET_VALUE}\n"
    for path in (
        "/etc/molecule/default/molecule.yml",
        "../outside/molecule/default/molecule.yml",
        "shared/../../molecule/default/molecule.yml",
        "molecule/default/mol\x00ecule.yml",
    ):
        assert validate_molecule({path: source}) == []
    inside = validate_molecule({"shared/molecule/default/molecule.yml": source})
    assert [finding["file"] for finding in inside] == ["shared/molecule/default/molecule.yml"]
