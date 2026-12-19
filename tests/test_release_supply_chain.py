"""Tests for release supply-chain scripts (issues #203, #204)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SUPPLY_CHAIN_SH = REPO_ROOT / "containers" / "ci" / "supply-chain.sh"
PYTHON_SBOM_SH = REPO_ROOT / "containers" / "ci" / "generate-python-sbom.sh"
CONTAINER_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "container-images.yml"
TEST_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "test.yml"
TOX_INI = REPO_ROOT / "tox.ini"
IMAGES_FILE = REPO_ROOT / "containers" / "ci" / "images.txt"


def test_backstage_docs_cover_operator_contract_and_security() -> None:
    """Deployment docs describe the Backstage operator contract and security caveat."""
    guide = (REPO_ROOT / "docs" / "guides" / "DEPLOYMENT.md").read_text(encoding="utf-8")
    adr = (REPO_ROOT / ".sdlc" / "adrs" / "ADR-073-ui-host-composition.md").read_text(encoding="utf-8")
    assert "spec.exposure.uiBaseURL" in guide
    assert "spec.exposure.apiBaseURL" in guide
    assert "exposure.route.enabled: true" in guide
    assert "guest sign-in" in guide
    assert "trusted cluster or behind access controls" in guide
    assert "containers/ui/Dockerfile" in guide
    assert "Backstage profile" not in adr
    assert "spec.exposure.uiBaseURL" in adr
    assert "spec.exposure.apiBaseURL" in adr
    assert "containers/ui" in adr


def test_legacy_nginx_ui_and_native_workspace_are_removed() -> None:
    """The RHDH Backstage host is the sole UI; old SPA assets do not remain."""
    assert not (REPO_ROOT / "containers" / "rhdh").exists()
    assert not (REPO_ROOT / "containers" / "ui" / "nginx.conf").exists()
    assert not (REPO_ROOT / "containers" / "ui" / "nginx.conf.template").exists()
    assert (REPO_ROOT / "containers" / "ui" / "Dockerfile").is_file()
    assert (REPO_ROOT / "containers" / "ui" / "app-config.yaml").is_file()
    assert not (REPO_ROOT / "frontend" / "src").exists()
    assert not (REPO_ROOT / "frontend" / "vendor").exists()
    assert not (REPO_ROOT / "frontend" / "package.json").exists()
    assert not (REPO_ROOT / "frontend" / "package-lock.json").exists()


def test_release_matrix_builds_backstage_as_apme_ui(tmp_path: Path) -> None:
    """Publish Backstage through the existing `apme-ui` repository.

    Args:
        tmp_path: Directory for the GitHub Actions output file.
    """
    if shutil.which("jq") is None:
        pytest.skip("the release matrix requires jq")

    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text(encoding="utf-8"))
    matrix = next(
        (step for step in workflow["jobs"]["prepare"]["steps"] if step.get("id") == "matrix"),
        None,
    )
    assert matrix is not None, "release workflow must define the prepare matrix step"
    output = tmp_path / "matrix-output"
    subprocess.run(
        ["bash", "-euo", "pipefail", "-c", matrix["run"]],
        cwd=REPO_ROOT,
        env={**os.environ, "GITHUB_OUTPUT": str(output)},
        check=True,
    )

    services = json.loads(output.read_text(encoding="utf-8").removeprefix("services="))
    ui_services = [item for item in services if item["name"] in {"ui", "rhdh"}]
    assert ui_services == [{"name": "ui", "file": "containers/ui/Dockerfile"}]
    assert all((REPO_ROOT / item["file"]).is_file() for item in services)


def test_pr_ci_builds_rhdh_image_on_both_arches() -> None:
    """PR CI smoke-builds the release RHDH image on amd64 and arm64."""
    workflow = yaml.safe_load(TEST_WORKFLOW.read_text(encoding="utf-8"))
    job = workflow["jobs"]["container-ui-matrix"]
    include = job["strategy"]["matrix"]["include"]
    assert {(entry["arch"], entry["runner"]) for entry in include} == {
        ("amd64", "ubuntu-24.04"),
        ("arm64", "ubuntu-24.04-arm"),
    }
    steps = job["steps"]
    build_step = next(
        (step for step in steps if isinstance(step, dict) and "tox -e build-ui-smoke" in step.get("run", "")),
        None,
    )
    assert build_step is not None, "container-ui-matrix must run tox -e build-ui-smoke"
    assert build_step["env"]["PLATFORM"] == "linux/${{ matrix.arch }}"
    assert '--platform "$PLATFORM" --load' in build_step["run"]
    tox_config = TOX_INI.read_text(encoding="utf-8")
    assert "docker buildx build --file containers/ui/Dockerfile" in tox_config

    ui_job = workflow["jobs"]["ui"]
    assert ui_job["needs"] == "container-ui-matrix"
    assert ui_job.get("if") == "always()"
    gate_step = next(
        (
            step
            for step in ui_job["steps"]
            if isinstance(step, dict) and step.get("if") == "always()" and "RESULT" in step.get("env", {})
        ),
        None,
    )
    assert gate_step is not None, "ui must retain an always-running image-build result gate"
    assert gate_step["env"]["RESULT"] == "${{ needs.container-ui-matrix.result }}"


def test_bootc_ui_origin_override_is_wired() -> None:
    """Bootc UI can use its VM origin through the shared runtime env override."""
    entrypoint = (REPO_ROOT / "containers" / "rhdh" / "entrypoint.sh").read_text(encoding="utf-8")
    for key in (
        "APP_CONFIG_app_baseUrl",
        "APP_CONFIG_backend_baseUrl",
        "APP_CONFIG_backend_cors_origin",
    ):
        assert key in entrypoint
    quadlet = (REPO_ROOT / "deploy" / "bootc" / "quadlet" / "apme-ui.container").read_text(encoding="utf-8")
    assert "EnvironmentFile=/etc/apme/env/apme.env" in quadlet
    env_example = (REPO_ROOT / "deploy" / "bootc" / "apme.env.example").read_text(encoding="utf-8")
    assert "APME_PUBLIC_BASE_URL" in env_example
    readme = (REPO_ROOT / "deploy" / "bootc" / "README.md").read_text(encoding="utf-8")
    assert "APME_PUBLIC_BASE_URL" in readme


def test_supply_chain_parallel_allowlist_includes_dispatch_function() -> None:
    """run_parallel must allow the function used by the task builder."""
    content = SUPPLY_CHAIN_SH.read_text(encoding="utf-8")
    assert "process_image_tag|process_ref)" in content.replace(" ", "")


def test_supply_chain_default_parallelism_is_sequential() -> None:
    """Parallel cosign sign/attest races on the shared TUF metadata cache."""
    content = SUPPLY_CHAIN_SH.read_text(encoding="utf-8")
    assert 'SUPPLY_CHAIN_PARALLELISM="${SUPPLY_CHAIN_PARALLELISM:-1}"' in content


def test_install_syft_verifies_checksum_before_install() -> None:
    """Syft install must pin a release and verify against committed checksums."""
    install_sh = REPO_ROOT / "containers" / "ci" / "install-syft.sh"
    checksums = REPO_ROOT / "containers" / "ci" / "syft-release-checksums.txt"
    content = install_sh.read_text(encoding="utf-8")
    checksum_content = checksums.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env bash")
    assert "install_syft() (" in content
    assert "trap" in content and "EXIT" in content
    assert "syft-release-checksums.txt" in content
    assert "lookup_committed_checksum" in content
    assert "checksums_url" not in content
    assert "sha256_file" in content
    assert "sha256_string" in content
    assert "shasum -a 256" in content
    assert "Checksum mismatch" in content
    assert "github.com/anchore/syft/releases/download" in content
    assert "command -v syft" not in content
    assert "${HOME}/.cache/apme/bin" in content
    assert "SYFT_BIN" in content
    assert "1.21.0 linux amd64" in checksum_content
    assert "1.21.0 darwin arm64" in checksum_content
    assert "SYFT_CHECKSUMS_FILE:-" not in content


def test_install_syft_rejects_unsupported_release() -> None:
    """Unsupported SYFT_VERSION must fail before any download."""
    install_sh = REPO_ROOT / "containers" / "ci" / "install-syft.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                export SYFT_INSTALL_DIR="{tmpdir}/bin"
                source {install_sh}
                SYFT_VERSION=0.0.0 install_syft
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "Unsupported syft release/platform" in (result.stderr or result.stdout)


def test_install_syft_rejects_unsupported_architecture() -> None:
    """Unsupported host architecture must fail before any download."""
    install_sh = REPO_ROOT / "containers" / "ci" / "install-syft.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                export SYFT_INSTALL_DIR="{tmpdir}/bin"
                uname() {{
                  case "$1" in
                    -s) echo linux ;;
                    -m) echo ppc64le ;;
                    *) command uname "$@" ;;
                  esac
                }}
                export -f uname
                source {install_sh}
                install_syft
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "Unsupported architecture for syft install" in (result.stderr or result.stdout)


def test_python_sbom_builds_into_isolated_output_dir() -> None:
    """Wheel SBOM must come from this run's build, not stale dist/ artifacts."""
    content = PYTHON_SBOM_SH.read_text(encoding="utf-8")
    assert "mktemp -d" in content
    assert "--out-dir" in content
    assert "dist/*.whl" not in content


def test_container_workflow_computes_owner_locally_in_supply_chain() -> None:
    """owner_lc must not cross job outputs (GitHub may skip secret-matching values)."""
    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text(encoding="utf-8"))
    merge_outputs = workflow["jobs"]["merge-manifests"]["outputs"]
    assert "owner_lc" not in merge_outputs
    assert "quay_ns" not in merge_outputs

    supply_steps = workflow["jobs"]["supply-chain"]["steps"]
    step_ids = [step.get("id", "") for step in supply_steps if isinstance(step, dict)]
    assert "owner" in step_ids
    assert "quay-check" in step_ids

    sign_step = next(
        step
        for step in supply_steps
        if isinstance(step, dict) and step.get("name") == "Sign images and generate container SBOMs"
    )
    assert sign_step["env"]["OWNER_LC"] == "${{ steps.owner.outputs.lc }}"
    assert sign_step["env"]["QUAY_ENABLED"] == "${{ steps.quay-check.outputs.enabled }}"
    assert sign_step["env"]["QUAY_NS"] == "${{ steps.quay-check.outputs.ns }}"
    assert sign_step["env"]["SUPPLY_CHAIN_PARALLELISM"] == "1"


def test_container_workflow_quay_namespace_is_repo_variable() -> None:
    """Quay org is public image path data — must be vars, not secrets.

    If QUAY_NAMESPACE is a secret, subjects.json embeds the masked value and
    GitHub discards the subjects job output, breaking attest-provenance.
    """
    content = CONTAINER_WORKFLOW.read_text(encoding="utf-8")
    assert "${{ secrets.QUAY_NAMESPACE }}" not in content
    assert content.count("${{ vars.QUAY_NAMESPACE }}") >= 2

    workflow = yaml.safe_load(content)
    for job_name in ("merge-manifests", "supply-chain"):
        quay_check = next(
            step
            for step in workflow["jobs"][job_name]["steps"]
            if isinstance(step, dict) and step.get("id") == "quay-check"
        )
        assert quay_check["env"]["QUAY_ORG"] == "${{ vars.QUAY_NAMESPACE }}"
        assert quay_check["env"]["QUAY_USER"] == "${{ secrets.QUAY_USERNAME }}"
        assert quay_check["env"]["QUAY_PASS"] == "${{ secrets.QUAY_PASSWORD }}"


def test_container_workflow_runs_supply_chain_after_merge() -> None:
    """Published images must be signed and SBOM'd after manifest merge."""
    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert "supply-chain" in jobs
    assert jobs["supply-chain"]["needs"] == "merge-manifests"
    assert jobs["merge-manifests"]["outputs"]["consumer_tags"] == "${{ steps.tags.outputs.tags }}"

    supply_steps = jobs["supply-chain"]["steps"]
    step_names = [step.get("name", "") for step in supply_steps if isinstance(step, dict)]
    assert "Restore consumer tags from merge-manifests" in step_names
    assert "docker/metadata-action@" not in yaml.dump(jobs["supply-chain"])

    run_blocks = " ".join(step["run"] for step in supply_steps if isinstance(step, dict) and "run" in step)
    assert "supply-chain.sh" in run_blocks
    assert "generate-python-sbom.sh" in run_blocks

    uses_blocks = " ".join(step["uses"] for step in supply_steps if isinstance(step, dict) and "uses" in step)
    assert "cosign-installer" in uses_blocks
    assert "attest-build-provenance" not in uses_blocks

    attest_steps = jobs["attest-provenance"]["steps"]
    attest_uses = [step["uses"] for step in attest_steps if isinstance(step, dict) and "uses" in step]
    assert any(value.startswith("actions/attest-build-provenance@") for value in attest_uses), attest_uses

    checkout_steps = [
        step
        for step in supply_steps + jobs["attest-provenance"]["steps"]
        if isinstance(step, dict) and step.get("uses", "").startswith("actions/checkout@")
    ]
    assert all(step.get("with", {}).get("persist-credentials") is False for step in checkout_steps)


def test_signing_permissions_are_job_scoped() -> None:
    """Signing permissions must be scoped to supply-chain and attest-provenance only."""
    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text(encoding="utf-8"))
    workflow_perms = workflow.get("permissions", {})
    assert "id-token" not in workflow_perms
    assert "attestations" not in workflow_perms

    jobs = workflow["jobs"]
    assert jobs["supply-chain"]["permissions"]["id-token"] == "write"
    assert "attestations" not in jobs["supply-chain"].get("permissions", {})
    assert jobs["attest-provenance"]["permissions"]["attestations"] == "write"
    for name in ("build-base", "build-images", "merge-manifests"):
        assert "id-token" not in jobs[name].get("permissions", {})


def test_container_workflow_rejects_empty_provenance_subjects() -> None:
    """Empty [] subjects must fail before attest-provenance matrix expansion."""
    content = CONTAINER_WORKFLOW.read_text(encoding="utf-8")
    assert "jq 'length' /tmp/subjects.json" in content
    assert "No provenance subjects produced" in content


def test_attest_provenance_logs_into_quay_when_configured() -> None:
    """Quay matrix legs need registry credentials for push-to-registry."""
    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text(encoding="utf-8"))
    attest_job = workflow["jobs"]["attest-provenance"]
    assert attest_job["needs"] == ["merge-manifests", "supply-chain"]

    attest_steps = attest_job["steps"]
    step_ids = [step.get("id", "") for step in attest_steps if isinstance(step, dict)]
    assert "quay-check" not in step_ids
    assert "owner" not in step_ids

    login_steps = [
        step
        for step in attest_steps
        if isinstance(step, dict) and step.get("uses", "").startswith("docker/login-action@")
    ]
    quay_login = next(
        step for step in login_steps if step.get("if", "").endswith("merge-manifests.outputs.quay_enabled == 'true'")
    )
    assert quay_login["with"]["registry"] == "${{ env.QUAY_REGISTRY }}"
    assert quay_login["with"]["username"] == "${{ secrets.QUAY_USERNAME }}"


def test_supply_chain_validates_cosign_before_registry_work() -> None:
    """Cosign must be checked once before parallel image processing starts."""
    content = SUPPLY_CHAIN_SH.read_text(encoding="utf-8")
    process_ref_body = content.split("process_ref() {", 1)[1].split("\n}\n", 1)[0]
    assert "command -v cosign" not in process_ref_body
    assert content.index("command -v cosign") < content.index('run_parallel "${tasks[@]}"')


def test_supply_chain_script_is_executable_bash() -> None:
    """Supply-chain script must exist and use bash with strict mode."""
    content = SUPPLY_CHAIN_SH.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in content
    assert "cosign sign" in content
    assert "cyclonedx-json@1.5" in content
    assert "cosign attest" in content
    assert "images.txt" in content
    assert '"${SYFT_BIN}" "${ref}@${digest}"' in content
    assert "${LIST_SUBJECTS}.d/" in content
    assert "write-provenance-subjects.sh" in content


def test_python_sbom_script_is_executable_bash() -> None:
    """Python SBOM script must build a wheel and emit CycloneDX JSON."""
    content = PYTHON_SBOM_SH.read_text(encoding="utf-8")
    assert content.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in content
    assert "uv build --wheel" in content
    assert "cyclonedx-json@1.5" in content
    assert '"${SYFT_BIN}"' in content


def test_supply_chain_help_exits_zero() -> None:
    """--help should be a safe local entrypoint."""
    result = subprocess.run(
        ["bash", str(SUPPLY_CHAIN_SH), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "--tags-file" in result.stdout


def test_python_sbom_help_exits_zero() -> None:
    """--help should be a safe local entrypoint."""
    result = subprocess.run(
        ["bash", str(PYTHON_SBOM_SH), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
    assert "--output-dir" in result.stdout


def test_subjects_json_format_from_supply_chain_skip_sign() -> None:
    """Provenance subjects must flow through supply-chain.sh dispatch and deduplication."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        bindir = root / "bin"
        bindir.mkdir()
        output_dir = root / "sboms"
        subjects_file = root / "subjects.json"
        images_file = root / "images.txt"
        tags_file = root / "tags.txt"
        images_file.write_text("engine\ngateway\n", encoding="utf-8")
        tags_file.write_text("v1.0.0\n", encoding="utf-8")

        docker_stub = """\
#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "buildx" && "${2:-}" == "imagetools" && "${3:-}" == "inspect" ]]; then
  case "${4:-}" in
    *apme-engine*) echo "sha256:aaa111" ;;
    *apme-gateway*) echo "sha256:bbb222" ;;
    *)
      echo "unexpected image ref: ${4:-}" >&2
      exit 1
      ;;
  esac
  exit 0
fi
echo "unexpected docker invocation: $*" >&2
exit 1
"""
        syft_stub = """\
#!/usr/bin/env bash
set -euo pipefail
echo '{"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"components":[]}'
"""
        for name, body in (("docker", docker_stub), ("syft", syft_stub)):
            script = bindir / name
            script.write_text(body, encoding="utf-8")
            script.chmod(0o755)

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                export PATH="{bindir}:$PATH"
                export SYFT_INSTALL_DIR="{bindir}"
                export IMAGES_FILE="{images_file}"
                export SUPPLY_CHAIN_PARALLELISM=2
                {SUPPLY_CHAIN_SH} \\
                  --owner ansible \\
                  --tags-file {tags_file} \\
                  --output-dir {output_dir} \\
                  --skip-sign \\
                  --list-subjects {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        subjects = json.loads(subjects_file.read_text(encoding="utf-8"))
    assert sorted(subjects, key=lambda item: item["name"]) == [
        {"name": "ghcr.io/ansible/apme-engine", "digest": "sha256:aaa111"},
        {"name": "ghcr.io/ansible/apme-gateway", "digest": "sha256:bbb222"},
    ]


def test_subjects_json_includes_configured_quay_namespace() -> None:
    """Configured --quay-ns must appear in provenance subjects for attest matrix."""
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        bindir = root / "bin"
        bindir.mkdir()
        output_dir = root / "sboms"
        subjects_file = root / "subjects.json"
        images_file = root / "images.txt"
        tags_file = root / "tags.txt"
        images_file.write_text("engine\n", encoding="utf-8")
        tags_file.write_text("v1.0.0\n", encoding="utf-8")

        docker_stub = """\
#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "buildx" && "${2:-}" == "imagetools" && "${3:-}" == "inspect" ]]; then
  case "${4:-}" in
    *ghcr.io/*/apme-engine*) echo "sha256:aaa111" ;;
    *quay.io/private-org/apme-engine*) echo "sha256:ccc333" ;;
    *)
      echo "unexpected image ref: ${4:-}" >&2
      exit 1
      ;;
  esac
  exit 0
fi
echo "unexpected docker invocation: $*" >&2
exit 1
"""
        syft_stub = """\
#!/usr/bin/env bash
set -euo pipefail
echo '{"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"components":[]}'
"""
        for name, body in (("docker", docker_stub), ("syft", syft_stub)):
            script = bindir / name
            script.write_text(body, encoding="utf-8")
            script.chmod(0o755)

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                export PATH="{bindir}:$PATH"
                export SYFT_INSTALL_DIR="{bindir}"
                export IMAGES_FILE="{images_file}"
                export SUPPLY_CHAIN_PARALLELISM=1
                {SUPPLY_CHAIN_SH} \\
                  --owner ansible \\
                  --tags-file {tags_file} \\
                  --output-dir {output_dir} \\
                  --quay-ns private-org \\
                  --skip-sign \\
                  --list-subjects {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr or result.stdout
        subjects = json.loads(subjects_file.read_text(encoding="utf-8"))
    assert sorted(subjects, key=lambda item: item["name"]) == [
        {"name": "ghcr.io/ansible/apme-engine", "digest": "sha256:aaa111"},
        {"name": "quay.io/private-org/apme-engine", "digest": "sha256:ccc333"},
    ]


def test_subjects_json_format_from_supply_chain_helper() -> None:
    """Provenance subject list must be valid JSON for the attest matrix."""
    helper = REPO_ROOT / "containers" / "ci" / "write-provenance-subjects.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        subjects_file = Path(tmpdir) / "subjects.json"
        tmp_file = Path(f"{subjects_file}.tmp")
        tmp_file.write_text(
            "\n".join(
                [
                    "ghcr.io/ansible/apme-engine\tsha256:abc",
                    "ghcr.io/ansible/apme-engine\tsha256:abc",
                    "ghcr.io/ansible/apme-gateway\tsha256:def",
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                source {helper}
                write_provenance_subjects {subjects_file}
                cat {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    subjects = json.loads(result.stdout)
    assert sorted(subjects, key=lambda item: item["name"]) == [
        {"name": "ghcr.io/ansible/apme-engine", "digest": "sha256:abc"},
        {"name": "ghcr.io/ansible/apme-gateway", "digest": "sha256:def"},
    ]


def test_subjects_json_rejects_malformed_rows() -> None:
    """Malformed provenance subject rows must fail instead of being dropped silently."""
    helper = REPO_ROOT / "containers" / "ci" / "write-provenance-subjects.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        subjects_file = Path(tmpdir) / "subjects.json"
        tmp_file = Path(f"{subjects_file}.tmp")
        tmp_file.write_text(
            "ghcr.io/ansible/apme-engine\tsha256:abc\n"
            "missing-digest-column\n"
            "ghcr.io/ansible/apme-gateway\tsha256:def\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                source {helper}
                write_provenance_subjects {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "malformed provenance subject row" in (result.stderr or result.stdout)


def test_subjects_json_rejects_extra_fields() -> None:
    """Rows with more than two tab-separated fields must fail explicitly."""
    helper = REPO_ROOT / "containers" / "ci" / "write-provenance-subjects.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        subjects_file = Path(tmpdir) / "subjects.json"
        tmp_file = Path(f"{subjects_file}.tmp")
        tmp_file.write_text(
            "ghcr.io/ansible/apme-engine\tsha256:abc\nghcr.io/ansible/apme-gateway\tsha256:def\textra-field\n",
            encoding="utf-8",
        )

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                source {helper}
                write_provenance_subjects {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    assert result.returncode != 0
    assert "malformed provenance subject row" in (result.stderr or result.stdout)


def test_subjects_json_normalizes_crlf_input() -> None:
    """CRLF subject rows must normalize to the same digest as LF rows."""
    helper = REPO_ROOT / "containers" / "ci" / "write-provenance-subjects.sh"
    with tempfile.TemporaryDirectory() as tmpdir:
        subjects_file = Path(tmpdir) / "subjects.json"
        tmp_file = Path(f"{subjects_file}.tmp")
        tmp_file.write_bytes(b"ghcr.io/ansible/apme-engine\tsha256:abc\r\nghcr.io/ansible/apme-gateway\tsha256:def\r\n")

        result = subprocess.run(
            [
                "bash",
                "-c",
                f"""
                set -euo pipefail
                source {helper}
                write_provenance_subjects {subjects_file}
                cat {subjects_file}
                """,
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    subjects = json.loads(result.stdout)
    assert sorted(subjects, key=lambda item: item["name"]) == [
        {"name": "ghcr.io/ansible/apme-engine", "digest": "sha256:abc"},
        {"name": "ghcr.io/ansible/apme-gateway", "digest": "sha256:def"},
    ]


def test_images_file_lists_published_services() -> None:
    """Supply-chain reads the same image inventory as merge-manifests."""
    names = {
        line.strip()
        for line in IMAGES_FILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for image_name in ("engine", "gateway", "ui"):
        assert image_name in names
    assert "primary" not in names


def _run_supply_chain_with_cosign_stub(tmpdir: Path, cosign_body: str) -> subprocess.CompletedProcess[str]:
    """Run one signed image through supply-chain.sh with a stubbed cosign.

    Args:
        tmpdir: Scratch directory for stubs, tags, and SBOM output.
        cosign_body: Shell body of the fake cosign executable.

    Returns:
        Completed process for the supply-chain.sh invocation.

    """
    bindir = tmpdir / "bin"
    bindir.mkdir()
    output_dir = tmpdir / "sboms"
    images_file = tmpdir / "images.txt"
    tags_file = tmpdir / "tags.txt"
    attempt_file = tmpdir / "cosign-attempts"
    images_file.write_text("engine\n", encoding="utf-8")
    tags_file.write_text("sha-abc1234\n", encoding="utf-8")

    docker_stub = """\
#!/usr/bin/env bash
set -euo pipefail
if [[ "${1:-}" == "buildx" && "${2:-}" == "imagetools" && "${3:-}" == "inspect" ]]; then
  echo "sha256:aaa111"
  exit 0
fi
echo "unexpected docker invocation: $*" >&2
exit 1
"""
    syft_stub = """\
#!/usr/bin/env bash
set -euo pipefail
echo '{"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"components":[]}'
"""
    for name, body in (
        ("docker", docker_stub),
        ("syft", syft_stub),
        ("cosign", cosign_body),
    ):
        script = bindir / name
        script.write_text(body, encoding="utf-8")
        script.chmod(0o755)

    return subprocess.run(
        [
            "bash",
            "-c",
            f"""
            set -euo pipefail
            export PATH="{bindir}:$PATH"
            export SYFT_INSTALL_DIR="{bindir}"
            export IMAGES_FILE="{images_file}"
            export COSIGN_ATTEMPT_FILE="{attempt_file}"
            export COSIGN_RETRY_DELAY=0
            {SUPPLY_CHAIN_SH} \\
              --owner ansible \\
              --tags-file {tags_file} \\
              --output-dir {output_dir}
            """,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_cosign_transient_oidc_error_is_retried() -> None:
    """Issue #951: a flaky OIDC token endpoint must not fail the release job.

    Run 46480900408 lost two images to "fetching ambient OIDC credentials:
    invalid character 'u' looking for beginning of value", a non-JSON error page
    from the runner token endpoint, while the other 22 signings succeeded.
    """
    cosign_stub = """\
#!/usr/bin/env bash
set -euo pipefail
attempt=$(( $(cat "${COSIGN_ATTEMPT_FILE}" 2>/dev/null || echo 0) + 1 ))
echo "${attempt}" > "${COSIGN_ATTEMPT_FILE}"
if [[ "${attempt}" -le 2 ]]; then
  echo "Error: fetching ambient OIDC credentials: invalid character 'u' looking for beginning of value" >&2
  exit 1
fi
echo "cosign ok: $*"
"""
    with tempfile.TemporaryDirectory() as tmpdir:
        result = _run_supply_chain_with_cosign_stub(Path(tmpdir), cosign_stub)
    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stderr.count("hit a transient error") == 2


def test_cosign_non_transient_error_is_not_retried() -> None:
    """Real failures (denied push) must fail fast instead of burning the timeout."""
    cosign_stub = """\
#!/usr/bin/env bash
set -euo pipefail
echo "Error: signing: GET https://ghcr.io/v2/: DENIED: permission_denied" >&2
exit 1
"""
    with tempfile.TemporaryDirectory() as tmpdir:
        result = _run_supply_chain_with_cosign_stub(Path(tmpdir), cosign_stub)
    assert result.returncode == 1
    assert "hit a transient error" not in result.stderr
    assert "after 1 attempt(s)" in result.stderr
