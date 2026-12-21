"""Regression tests for ``containers/podman/up.sh`` helpers and YAML injection."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
UP_SH = REPO_ROOT / "containers/podman/up.sh"
POD_YAML = REPO_ROOT / "containers/podman/pod.yaml"


def _extract_ca_injection_python(script: str) -> tuple[str, str]:
    """Return the embedded Python CA patcher and its mount path.

    Args:
        script: Full contents of ``containers/podman/up.sh``.

    Returns:
        Tuple of the embedded Python source and the CA mount path.

    Raises:
        AssertionError: If the CA mount path assignment is missing from ``up.sh``.
    """
    mount_match = re.search(r'^  CA_MOUNT_PATH="([^"]+)"$', script, re.MULTILINE)
    if mount_match is None:
        raise AssertionError("CA_MOUNT_PATH assignment not found in up.sh")

    mount_path = mount_match.group(1)
    start = script.index("import json, sys, os")
    end = script.index("print(yaml)") + len("print(yaml)")
    code = script[start:end]
    return code.replace("mount = '$CA_MOUNT_PATH'", f"mount = {mount_path!r}"), mount_path


def _render_ca_injected_pod_yaml() -> tuple[str, str]:
    """Execute the embedded CA patcher against ``pod.yaml``.

    Returns:
        Tuple of rendered pod YAML and the CA mount path used by the script.
    """
    script = UP_SH.read_text(encoding="utf-8")
    code, mount_path = _extract_ca_injection_python(script)
    compile(code, str(UP_SH), "exec")

    old_stdin = sys.stdin
    old_stdout = sys.stdout
    try:
        sys.stdin = StringIO(POD_YAML.read_text(encoding="utf-8"))
        sys.stdout = StringIO()
        with patch.dict(os.environ, {"ABBENAY_CA_BUNDLE": "/tmp/custom-ca.pem"}, clear=True):
            exec(code, {"__name__": "__main__"})
        rendered = sys.stdout.getvalue()
    finally:
        sys.stdin = old_stdin
        sys.stdout = old_stdout

    return rendered, mount_path


def _render_gcp_injected_pod_yaml() -> tuple[str, str]:
    """Execute the embedded GCP credentials patcher against ``pod.yaml``.

    Returns:
        Tuple of rendered pod YAML and the in-container credentials mount path.

    Raises:
        AssertionError: When required markers are missing from ``up.sh``.
    """
    script = UP_SH.read_text(encoding="utf-8")
    mount_match = re.search(
        r'^  GCP_CREDENTIALS_MOUNT="([^"]+)"$',
        script,
        re.MULTILINE,
    )
    if mount_match is None:
        raise AssertionError("GCP_CREDENTIALS_MOUNT assignment not found in up.sh")

    mount_path = mount_match.group(1)
    start = script.index("import json, sys, os", script.index("ABBENAY_GCP_CREDENTIALS is set"))
    end = script.index("print(yaml)", start) + len("print(yaml)")
    code = script[start:end]
    code = code.replace("mount = '$GCP_CREDENTIALS_MOUNT'", f"mount = {mount_path!r}")

    old_stdin = sys.stdin
    old_stdout = sys.stdout
    try:
        sys.stdin = StringIO(POD_YAML.read_text(encoding="utf-8"))
        sys.stdout = StringIO()
        with patch.dict(
            os.environ,
            {
                "ABBENAY_GCP_CREDENTIALS": "/tmp/gcp-creds.json",
                "GOOGLE_VERTEX_PROJECT": "test-project",
                "GOOGLE_VERTEX_LOCATION": "us-east5",
            },
            clear=True,
        ):
            exec(code, {"__name__": "__main__"})
        rendered = sys.stdout.getvalue()
    finally:
        sys.stdin = old_stdin
        sys.stdout = old_stdout

    return rendered, mount_path


def test_up_sh_injects_gcp_credentials_into_abbenay() -> None:
    """Abbenay receives Vertex ADC env vars and a read-only credentials mount."""
    rendered, mount_path = _render_gcp_injected_pod_yaml()
    quoted_mount = json.dumps(mount_path)
    quoted_cred_path = json.dumps("/tmp/gcp-creds.json")

    abbenay_match = re.search(
        r"    - name: abbenay\n(?P<body>.*?)(?:\n    - name: galaxy-proxy\n)",
        rendered,
        re.DOTALL,
    )
    assert abbenay_match is not None
    abbenay_block = abbenay_match.group("body")

    assert (f"        - name: GOOGLE_APPLICATION_CREDENTIALS\n          value: {quoted_mount}") in abbenay_block
    assert '        - name: GOOGLE_VERTEX_PROJECT\n          value: "test-project"' in abbenay_block
    assert '        - name: GOOGLE_VERTEX_LOCATION\n          value: "us-east5"' in abbenay_block
    assert (
        f"        - name: abbenay-gcp-credentials\n          mountPath: {quoted_mount}\n          readOnly: true"
    ) in abbenay_block
    assert (
        f"    - name: abbenay-gcp-credentials\n      hostPath:\n        path: {quoted_cred_path}\n        type: File\n"
    ) in rendered


def test_up_sh_injects_ca_bundle_into_galaxy_proxy() -> None:
    """Galaxy Proxy receives the same CA env vars and mount as the gateway."""
    rendered, mount_path = _render_ca_injected_pod_yaml()
    quoted_mount = json.dumps(mount_path)
    quoted_ca_path = json.dumps("/tmp/custom-ca.pem")

    galaxy_match = re.search(
        r"    - name: galaxy-proxy\n(?P<body>.*?)(?:\n  volumes:\n)",
        rendered,
        re.DOTALL,
    )
    assert galaxy_match is not None
    galaxy_block = galaxy_match.group("body")
    assert galaxy_block.count("      env:\n") == 1, "CA bundle injection must not create a duplicate env: key"

    for env_var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO"):
        assert f"        - name: {env_var}\n          value: {quoted_mount}" in galaxy_block

    assert (
        "      volumeMounts:\n"
        "        - name: galaxy-ca-bundle\n"
        f"          mountPath: {quoted_mount}\n"
        "          readOnly: true\n"
        "        - name: proxy-cache"
    ) in galaxy_block
    assert (
        f"    - name: galaxy-ca-bundle\n      hostPath:\n        path: {quoted_ca_path}\n        type: File\n"
    ) in rendered


def test_up_sh_maps_rootless_acl_from_uid_map() -> None:
    """Rootless ACL host UID comes from uid_map, with a UID 1001 read probe.

    Rootless Podman maps container UID 0 to the host user and UID 1 onto
    ``/etc/subuid`` start, so container 1001 is ``subuid_start+1000``. Adding
    the container UID directly to ``/etc/subuid`` targets the wrong host UID.
    """
    script = UP_SH.read_text(encoding="utf-8")
    helper_start = script.index("_host_uid_for_container_uid() {")
    helper_end = script.index("\n}\n", helper_start) + 3
    helper = script[helper_start:helper_end]

    assert "podman unshare awk" in helper
    assert "/proc/self/uid_map" in helper
    assert "$2 + uid - $1" in helper
    assert "start + container_uid" not in helper
    assert "/etc/subuid" not in helper

    assert "_container_uid_can_read() {" in script
    assert '_container_uid_can_read "$cuid" "$path/config.yaml"' in script


def test_up_sh_selects_abbenay_host_port_preserves_internal_port() -> None:
    """The host mapping is dynamic while Abbenay and Gateway stay on 8787."""
    script = UP_SH.read_text(encoding="utf-8")

    assert "_select_abbenay_host_port()" in script
    assert "seq 8787 8887" in script
    assert 'requested="${APME_ABBENAY_HOST_PORT:-}"' in script
    assert "APME_ABBENAY_HOST_PORT=$(_select_abbenay_host_port)" in script
    assert 'old = "          hostPort: 8787"' in script
    assert '"          hostPort: " + port' in script

    pod_yaml = POD_YAML.read_text(encoding="utf-8")
    abbenay_start = pod_yaml.index("    - name: abbenay\n")
    abbenay_end = pod_yaml.index("\n    - name:", abbenay_start + 1)
    abbenay_block = pod_yaml[abbenay_start:abbenay_end]
    assert '        - "8787"' in abbenay_block
    assert "          hostPort: 8787" in abbenay_block
    assert 'value: "http://127.0.0.1:8787"' in pod_yaml


def test_up_sh_rejects_unavailable_explicit_abbenay_port() -> None:
    """An explicit host-port override is deterministic rather than fallback-based."""
    script = UP_SH.read_text(encoding="utf-8")

    helper_start = script.index("_select_abbenay_host_port() {")
    helper_end = script.index("\n}\n", helper_start) + 3
    helper = script[helper_start:helper_end]
    assert "APME_ABBENAY_HOST_PORT must be a TCP port" in helper
    assert "requested Abbenay UI host port" in helper
    assert "no available Abbenay UI host port in the range 8787-8887" in helper


def _extract_proxy_token_resolver() -> str:
    """Return the embedded shell helper that resolves the proxy admin token.

    Returns:
        Shell source for ``_resolve_proxy_admin_token``.

    Raises:
        AssertionError: If the helper is missing from ``up.sh``.
    """
    script = UP_SH.read_text(encoding="utf-8")
    start = script.find("_resolve_proxy_admin_token() {")
    if start == -1:
        raise AssertionError("_resolve_proxy_admin_token helper not found in up.sh")
    end = script.index("\n}\n", start) + 3
    return script[start:end]


def _extract_envsubst_allowlist() -> list[str]:
    """Parse the exact variable allowlist passed to ``envsubst`` in ``up.sh``.

    Returns:
        Variable names (without ``$``) from the envsubst argument list.

    Raises:
        AssertionError: If the envsubst invocation cannot be found.
    """
    script = UP_SH.read_text(encoding="utf-8")
    marker = "POD_YAML=$(envsubst '"
    start = script.find(marker)
    if start == -1:
        raise AssertionError("POD_YAML envsubst invocation not found in up.sh")
    list_start = start + len(marker)
    list_end = script.index("'", list_start)
    remainder = script[list_end : list_end + 200]
    if "< containers/podman/pod.yaml)" not in remainder:
        raise AssertionError("envsubst invocation does not read containers/podman/pod.yaml")
    return re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", script[list_start:list_end])


def _render_pod_yaml_with_up_sh_allowlist(values: dict[str, str]) -> str:
    """Render ``pod.yaml`` substituting only the variables in up.sh's allowlist.

    Args:
        values: Environment values keyed by variable name.

    Returns:
        Rendered pod YAML text.

    Raises:
        AssertionError: If ``up.sh`` has an empty envsubst allowlist.
    """
    allowlist = _extract_envsubst_allowlist()
    if not allowlist:
        raise AssertionError("empty envsubst allowlist")
    names = "|".join(re.escape(name) for name in allowlist)
    pattern = re.compile(rf"\$\{{({names})\}}|\$({names})(?![A-Za-z0-9_])")
    return pattern.sub(
        lambda match: values.get(match.group(1) or match.group(2), ""), POD_YAML.read_text(encoding="utf-8")
    )


def _run_proxy_token_resolver(env_overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the extracted token resolver helper in a clean bash process.

    Args:
        env_overrides: Environment entries added to the subprocess.

    Returns:
        Completed process with captured output.
    """
    helper = _extract_proxy_token_resolver()
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    env.update(env_overrides)
    return subprocess.run(
        ["bash", "-c", f"{helper}\n_resolve_proxy_admin_token"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_up_sh_envsubst_renders_shared_proxy_admin_token() -> None:
    """Rendered pod YAML gives Engine, Gateway, and Galaxy Proxy the same token."""
    token = "operator-secret-token"
    rendered = _render_pod_yaml_with_up_sh_allowlist(
        {
            "OPENROUTER_API_KEY": "openrouter-test",
            "VERTEX_ANTHROPIC_API_KEY": "vertex-test",
            "APME_AI_MODEL": "model-test",
            "APME_ROOT": str(REPO_ROOT),
            "APME_FEEDBACK_ENABLED": "true",
            "APME_FEEDBACK_GITHUB_REPO": "repo/test",
            "APME_FEEDBACK_GITHUB_TOKEN": "feedback-test",
            "APME_PROXY_ADMIN_TOKEN": token,
            "ABBENAY_CORS_ORIGINS": "http://127.0.0.1:8787",
        }
    )

    assert "${" not in rendered
    document = yaml.safe_load(rendered)
    containers = {container["name"]: container for container in document["spec"]["containers"]}
    resolved: dict[str, str] = {}
    for name in ("engine", "gateway", "galaxy-proxy"):
        env = {entry["name"]: entry.get("value") for entry in containers[name].get("env", [])}
        assert env["APME_PROXY_ADMIN_TOKEN"] == token
        resolved[name] = env["APME_PROXY_ADMIN_TOKEN"]
    assert resolved == {"engine": token, "gateway": token, "galaxy-proxy": token}


def test_up_sh_proxy_token_resolver_preserves_host_value() -> None:
    """A host-supplied token is returned unchanged without a generation notice."""
    result = _run_proxy_token_resolver({"APME_PROXY_ADMIN_TOKEN": "custom-token"})

    assert result.returncode == 0
    assert result.stdout.strip() == "custom-token"
    assert "generated an ephemeral token" not in result.stderr


def test_up_sh_proxy_token_resolver_generates_ephemeral_default() -> None:
    """An unset or blank token yields a random per-run token without leaking it."""
    no_token = _run_proxy_token_resolver({})
    blank = _run_proxy_token_resolver({"APME_PROXY_ADMIN_TOKEN": "   "})
    another = _run_proxy_token_resolver({})

    for result in (no_token, blank, another):
        assert result.returncode == 0
        token = result.stdout.strip()
        assert re.fullmatch(r"[0-9a-f]{64}", token)
        assert "generated an ephemeral token" in result.stderr
        assert token not in result.stderr
    assert no_token.stdout != another.stdout


def test_up_sh_proxy_token_resolver_rejects_yaml_breaking_values() -> None:
    """The resolver rejects tokens invalid for the proxy or double-quoted YAML entry."""
    for bad_token in ('bad"token', "bad\\token", "bad\ntoken", "tokén", "bad\x07token"):
        result = _run_proxy_token_resolver({"APME_PROXY_ADMIN_TOKEN": bad_token})

        assert result.returncode != 0
        assert "must be printable single-line ASCII without double quotes or backslashes" in result.stderr


def test_up_sh_wires_resolved_proxy_token_into_envsubst() -> None:
    """up.sh resolves and exports the token before rendering the pod YAML."""
    script = UP_SH.read_text(encoding="utf-8")

    assert "APME_PROXY_ADMIN_TOKEN=$(_resolve_proxy_admin_token)" in script
    assert "export APME_PROXY_ADMIN_TOKEN" in script
    assert "APME_PROXY_ADMIN_TOKEN" in _extract_envsubst_allowlist()
    assert script.index("APME_PROXY_ADMIN_TOKEN=$(_resolve_proxy_admin_token)") < script.index("POD_YAML=$(envsubst")


def test_pod_yaml_binds_proxy_host_port_to_loopback() -> None:
    """Podman publishes Galaxy Proxy 8765 on host loopback only."""
    document = yaml.safe_load(POD_YAML.read_text(encoding="utf-8"))
    containers = {container["name"]: container for container in document["spec"]["containers"]}
    proxy_port = next(port for port in containers["galaxy-proxy"]["ports"] if port["containerPort"] == 8765)

    assert proxy_port["hostPort"] == 8765
    assert proxy_port["hostIP"] == "127.0.0.1"
