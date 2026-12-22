"""Run pip-audit against a session venv and map findings to ViolationDicts.

Uses pip-audit to check installed packages, then converts each vulnerability
to an APME ``ViolationDict`` with rule ID ``R200``. pip-audit uses PyPI by
default and accepts ``PIP_AUDIT_VULNERABILITY_SERVICE=osv`` in its environment.
"""

from __future__ import annotations

import json
import logging
import subprocess
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from apme_engine.engine.models import ViolationDict

logger = logging.getLogger("apme.dep_audit")

PIP_AUDIT_BIN = "pip-audit"

RULE_ID_CVE = "R200"


class DepAuditScannerError(RuntimeError):
    """pip-audit execution or output parsing failed."""


def pip_audit_available() -> tuple[bool, str]:
    """Check whether pip-audit is on PATH.

    Returns:
        Tuple of ``(available, version_or_error)``.
    """
    try:
        proc = subprocess.run(
            [PIP_AUDIT_BIN, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if proc.returncode == 0:
            return True, proc.stdout.strip()
        return False, f"pip-audit exited {proc.returncode}"
    except FileNotFoundError:
        return False, "pip-audit binary not found"
    except subprocess.TimeoutExpired:
        return False, "pip-audit --version timed out"


def _find_site_packages(venv_dir: Path) -> Path | None:
    """Locate the site-packages directory inside a venv.

    Args:
        venv_dir: Root of the virtual environment.

    Returns:
        Path to site-packages, or None if not found.
    """
    lib_dir = venv_dir / "lib"
    if not lib_dir.is_dir():
        return None
    for pydir in lib_dir.iterdir():
        sp = pydir / "site-packages"
        if sp.is_dir():
            return sp
    return None


def _python_audit_path(site_packages: Path, stack: ExitStack) -> Path:
    """Keep Galaxy collection wrappers out of the Python dependency audit.

    Args:
        site_packages: Read-only installation directory for the session.
        stack: Owns the temporary directory until pip-audit finishes.

    Returns:
        Original directory or a temporary view without Galaxy wrappers.
    """
    wrappers: set[Path] = set()
    for metadata in site_packages.glob("ansible_collection_*.dist-info/WHEEL"):
        if b"Generator: ansible-collection-proxy" in metadata.read_bytes().splitlines():
            wrappers.add(metadata.parent)
    if not wrappers:
        return site_packages

    # The collection-health validator covers these distributions separately.
    # Preserve the installed metadata for every other package and keep --strict.
    audit_path = Path(stack.enter_context(TemporaryDirectory(prefix="apme-pip-audit-")))
    for entry in site_packages.iterdir():
        if entry not in wrappers:
            (audit_path / entry.name).symlink_to(entry.absolute())
    return audit_path


def run_pip_audit(
    venv_dir: Path,
    *,
    timeout: int = 120,
) -> list[ViolationDict]:
    """Run pip-audit against a session venv and return violation dicts.

    Args:
        venv_dir: Root of the virtual environment to audit.
        timeout: Subprocess timeout in seconds.

    Returns:
        List of ViolationDicts, one per vulnerability found.

    Raises:
        DepAuditScannerError: If audit preparation fails or the binary is
            missing, times out, exits unexpectedly, or emits invalid JSON.
    """
    site_packages = _find_site_packages(venv_dir)
    if site_packages is None:
        message = "no site-packages found in session venv"
        logger.warning("%s", message)
        raise DepAuditScannerError(message)

    with ExitStack() as stack:
        try:
            audit_path = _python_audit_path(site_packages, stack)
        except OSError as exc:
            message = "could not prepare installed packages for pip-audit"
            logger.warning("%s: %s", message, type(exc).__name__)
            raise DepAuditScannerError(message) from exc

        cmd = [PIP_AUDIT_BIN, "-f", "json", "--strict", "--progress-spinner=off", "--path", str(audit_path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except FileNotFoundError as exc:
            message = "pip-audit binary not found"
            logger.warning("%s", message)
            raise DepAuditScannerError(message) from exc
        except subprocess.TimeoutExpired as exc:
            message = f"pip-audit timed out after {timeout}s"
            logger.warning("%s", message)
            raise DepAuditScannerError(message) from exc

    if proc.returncode not in (0, 1):
        message = f"pip-audit exited {proc.returncode}"
        logger.warning("%s", message)
        raise DepAuditScannerError(message)

    stdout = proc.stdout.strip()
    if not stdout:
        if proc.returncode == 0:
            return []
        message = f"pip-audit exited {proc.returncode} with no output"
        logger.warning("%s", message)
        raise DepAuditScannerError(message)

    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        message = f"pip-audit JSON parse error: {type(exc).__name__}"
        logger.warning("%s", message)
        raise DepAuditScannerError(message) from exc
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
        message = "pip-audit JSON parse error: expected dependencies array"
        logger.warning("%s", message)
        raise DepAuditScannerError(message)

    return _convert_findings(data)


def _convert_findings(data: object) -> list[ViolationDict]:
    """Convert pip-audit JSON output to ViolationDicts.

    pip-audit ``--json`` emits ``{"dependencies": [...]}``.  Each dependency
    entry has ``name``, ``version``, and ``vulns`` (list of vulnerabilities).

    Args:
        data: Parsed JSON from pip-audit.

    Returns:
        List of ViolationDicts.
    """
    if not isinstance(data, dict):
        return []

    dependencies = data.get("dependencies", [])
    if not isinstance(dependencies, list):
        return []

    violations: list[ViolationDict] = []
    for dep in dependencies:
        if not isinstance(dep, dict):
            continue
        pkg_name = str(dep.get("name", ""))
        pkg_version = str(dep.get("version", ""))
        vulns = dep.get("vulns", [])
        if not isinstance(vulns, list) or not vulns:
            continue

        for vuln in vulns:
            if not isinstance(vuln, dict):
                continue
            cve_id = str(vuln.get("id", "unknown"))
            description = str(vuln.get("description", f"Vulnerability {cve_id}"))
            fix_versions_raw = vuln.get("fix_versions", [])
            fix_versions = ", ".join(str(v) for v in fix_versions_raw) if isinstance(fix_versions_raw, list) else ""

            aliases = vuln.get("aliases", [])
            if isinstance(aliases, list):
                for alias in aliases:
                    if isinstance(alias, str) and alias.startswith("CVE-"):
                        cve_id = alias
                        break

            severity = "medium"
            message = f"{pkg_name}=={pkg_version} has known vulnerability {cve_id}: {description}"

            violations.append(
                {
                    "rule_id": RULE_ID_CVE,
                    "severity": severity,
                    "message": message,
                    "file": "",
                    "line": 0,
                    "path": "",
                    "scope": "playbook",
                    "source": "dep_audit",
                    "cve_id": cve_id,
                    "dep_package": pkg_name,
                    "dep_installed_version": pkg_version,
                    "dep_fix_versions": fix_versions,
                }
            )

    return violations
