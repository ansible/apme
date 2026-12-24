"""Run the integrated scan engine and return a ScanContext."""

import logging
import os
import time
from pathlib import Path

from apme_engine.engine.scanner import AnsibleProjectLoader
from apme_engine.validators.base import EngineDiagnostics, ScanContext

logger = logging.getLogger("apme.engine")


def _is_collection_root(path: Path) -> bool:
    """Return True when ``path`` is an Ansible collection root directory.

    A collection root is identified by the canonical metadata files that
    Ansible itself uses: ``galaxy.yml`` for source collections and
    ``MANIFEST.json`` for installed collections.

    Args:
        path: Directory to inspect.

    Returns:
        True when the directory contains ``galaxy.yml`` or ``MANIFEST.json``.
    """
    return path.is_dir() and ((path / "galaxy.yml").is_file() or (path / "MANIFEST.json").is_file())


def run_scan(
    target_path: str,
    project_root: str,
    include_scandata: bool = True,
    dependency_dir: str = "",
    include_test_contents: bool = True,
) -> ScanContext:
    """Run the engine on target_path and return a ScanContext for validators.

    The loader never downloads collections. When a session venv is available,
    pass its site-packages as ``dependency_dir`` so the loader can resolve
    external collection definitions.

    Args:
        target_path: Path to playbook file, taskfile, or project directory.
        project_root: Root directory for the scan (data dir).
        include_scandata: If True, attach the SingleScan to context for native validator.
        dependency_dir: Pre-installed dependency directory (e.g. session venv
            site-packages).  The loader reads from this path but never writes to it.
        include_test_contents: If True, include test directories in the scan.

    Returns:
        ScanContext with hierarchy_payload and optionally scandata.

    Raises:
        FileNotFoundError: If target_path does not exist.

    """
    root_dir = project_root or os.path.expanduser("~/.apme-data")
    loader = AnsibleProjectLoader(
        root_dir=root_dir,
        silent=True,
    )
    path = Path(target_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Target path does not exist: {target_path}")
    if path.is_file():
        name = str(path)
        base_dir = str(path.parent)
        scan_type = "playbook"
    else:
        name = str(path)
        base_dir = str(path)
        # A collection root is its own scan type: treating it as a project
        # hides the COLLECTION node (and every collection-scoped rule).
        scan_type = "collection" if _is_collection_root(path) else "project"

    logger.info("Engine: loader start (%s, type=%s)", Path(name).name, scan_type)
    t0 = time.monotonic()
    scandata = loader.load(
        type=scan_type,
        name=name,
        path=name,
        base_dir=base_dir,
        dependency_dir=dependency_dir,
        skip_dependency=False,
        load_all_taskfiles=True,
        include_test_contents=include_test_contents,
    )
    engine_total_ms = (time.monotonic() - t0) * 1000
    logger.info("Engine: loader done (%.0fms)", engine_total_ms)
    diag = _extract_engine_diagnostics(scandata, engine_total_ms)

    if not scandata or not getattr(scandata, "hierarchy_payload", None):
        return ScanContext(
            hierarchy_payload={},
            scandata=scandata if include_scandata else None,
            root_dir=root_dir,
            engine_diagnostics=diag,
        )
    return ScanContext(
        hierarchy_payload=scandata.hierarchy_payload,
        scandata=scandata if include_scandata else None,
        root_dir=root_dir,
        engine_diagnostics=diag,
    )


def _extract_engine_diagnostics(scandata: object, engine_total_ms: float) -> EngineDiagnostics:
    """Pull per-phase elapsed times from the scanner's time_records.

    Args:
        scandata: Scanner result object with findings metadata.
        engine_total_ms: Total engine wall-clock time in milliseconds.

    Returns:
        EngineDiagnostics populated from time_records.

    """
    diag = EngineDiagnostics(total_ms=engine_total_ms)
    if not scandata:
        return diag

    tr = {}
    if hasattr(scandata, "findings") and scandata.findings:
        tr = getattr(scandata.findings, "metadata", {}).get("time_records", {})

    def _ms(key: str) -> float:
        return float(tr.get(key, {}).get("elapsed", 0.0)) * 1000

    diag.parse_ms = _ms("target_load") + _ms("metadata_load")
    diag.annotate_ms = 0.0
    diag.tree_build_ms = _ms("graph_construction")

    cg = getattr(scandata, "content_graph", None)
    if cg is not None:
        diag.graph_nodes_built = cg.node_count()

    root_defs = getattr(scandata, "root_definitions", None)
    if root_defs:
        diag.files_scanned = len(root_defs)

    return diag
