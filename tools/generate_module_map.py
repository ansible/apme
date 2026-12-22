#!/usr/bin/env python3
r"""Generate ``module_collection_map.json`` for R501 (ADR-058).

The map is a flat JSON object mapping a short Ansible module name (for
example ``nmcli``) to the FQCN of the curated collection that provides it
(for example ``community.general``).  The R501 GraphRule performs a
microsecond-scale lookup at scan time; the engine never queries Galaxy at
runtime (invariant 11).

Generation workflow:

  1. ``ansible-galaxy collection install`` the curated collection set into a
     temporary directory (or reuse ``--collections-path``).
  2. Enumerate ``plugins/modules/*.py`` in each installed collection.
  3. Add module aliases from ``meta/runtime.yml`` ``plugin_routing`` entries
     whose ``redirect`` targets a ``namespace.collection.name`` FQCN.
  4. Drop every module name that ships with ``ansible-core`` builtin (those
     always resolve, so suggesting a collection would be noise).
  5. Disambiguate names provided by multiple collections with a total,
     deterministic order: the ``ansible.*`` meta-package namespace first,
     then ``community.*``, then alphabetical by ``namespace.collection``.

Usage (from repo root)::

    python tools/generate_module_map.py
    python tools/generate_module_map.py --collections community.general ansible.posix
    python tools/generate_module_map.py --collections-path /tmp/collections \\
        --skip-install

The checked-in map is consumed by ``apme_engine.graph.rules._module_collection_map``.
Re-run this script at image build time and whenever the curated set changes.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = REPO_ROOT / "src" / "apme_engine" / "graph" / "rules" / "module_collection_map.json"

# Curated set: the collections tracked by ADR-058 (meta-package namespaces,
# the community general/network set, and major cloud providers).  Extend this
# list to widen coverage; disambiguation is deterministic either way.
DEFAULT_CURATED_COLLECTIONS: tuple[str, ...] = (
    "ansible.posix",
    "ansible.windows",
    "ansible.utils",
    "ansible.netcommon",
    "ansible.security",
    "community.general",
    "community.network",
    "community.docker",
    "community.crypto",
    "community.postgresql",
    "community.mysql",
    "community.libvirt",
    "community.vmware",
    "community.aws",
    "amazon.aws",
    "google.cloud",
    "azure.azcollection",
    "kubernetes.core",
    "openstack.cloud",
)


def builtin_module_names() -> set[str]:
    """Return short names of modules shipping with ``ansible-core`` builtin.

    Returns:
        Set of module basenames from ``ansible/modules`` without extension.
    """
    import ansible

    modules_dir = Path(ansible.__file__).resolve().parent / "modules"
    names: set[str] = set()
    if modules_dir.is_dir():
        names.update(p.stem for p in modules_dir.glob("*.py") if not p.stem.startswith("_"))
    return names


def collection_module_names(collection_dir: Path) -> set[str]:
    """Return short names of modules in one installed collection tree.

    Args:
        collection_dir: Installed collection root, e.g.
            ``<collections_root>/ansible_collections/<ns>/<name>``.

    Returns:
        Set of module basenames without extension.
    """
    modules_dir = collection_dir / "plugins" / "modules"
    if not modules_dir.is_dir():
        return set()
    return {p.stem for p in modules_dir.glob("*.py") if not p.stem.startswith("_")}


def runtime_redirect_aliases(collection_dir: Path) -> dict[str, str]:
    """Extract ``alias -> fqcn-module`` redirect targets from meta/runtime.yml.

    Args:
        collection_dir: Installed collection root.

    Returns:
        Mapping of the redirecting alias to the providing collection FQCN.
        Aliases whose redirect is not a ``namespace.collection.name`` FQCN are
        ignored (module_utils and non-FQCN targets carry no collection).
    """
    runtime_yml = collection_dir / "meta" / "runtime.yml"
    if not runtime_yml.is_file():
        return {}
    try:
        import yaml
    except ImportError:
        print("warning: PyYAML unavailable; skipping redirect aliases", file=sys.stderr)
        return {}
    try:
        data = yaml.safe_load(runtime_yml.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 — malformed runtime.yml must not kill generation
        print(f"warning: cannot parse {runtime_yml}: {exc}", file=sys.stderr)
        return {}
    routing = (data.get("plugin_routing") or {}).get("modules") or {}
    if not isinstance(routing, dict):
        return {}
    aliases: dict[str, str] = {}
    for alias, spec in routing.items():
        redirect = spec.get("redirect") if isinstance(spec, dict) else None
        if not isinstance(redirect, str):
            continue
        parts = redirect.split(".")
        if len(parts) != 3:
            continue
        ns, coll, target = parts
        # The alias itself lives in this collection; record the provider.
        aliases[str(alias)] = f"{ns}.{coll}"
    return aliases


def _tier(collection_fqcn: str) -> int:
    """Return the disambiguation tier for a collection FQCN.

    Args:
        collection_fqcn: ``namespace.collection`` string.

    Returns:
        0 for ``ansible.*`` (meta-package namespace), 1 for ``community.*``,
        2 for everything else.
    """
    ns = collection_fqcn.split(".", 1)[0]
    if ns == "ansible":
        return 0
    if ns == "community":
        return 1
    return 2


def select_map(
    candidates: dict[str, Iterable[str]],
    builtins: set[str],
) -> dict[str, str]:
    """Build the final module -> collection map with deterministic selection.

    Args:
        candidates: Mapping of short module name to the collections providing it.
        builtins: Short names provided by ``ansible-core`` builtin (excluded).

    Returns:
        Sorted mapping of short module name to providing collection FQCN.
    """
    chosen: dict[str, str] = {}
    for module, colls in candidates.items():
        if module in builtins:
            continue
        providers = {c for c in colls if c}
        if not providers:
            continue
        # Total, deterministic order: ansible.* < community.* < others,
        # then alphabetical by namespace.collection.
        chosen[module] = sorted(providers, key=lambda c: (_tier(c), c))[0]
    return dict(sorted(chosen.items()))


def _find_installed_collections(collections_root: Path) -> dict[str, Path]:
    """Locate installed collections under a ``ansible_collections`` root.

    Args:
        collections_root: The ANSIBLE_COLLECTIONS_PATH directory.

    Returns:
        Mapping of collection FQCN to its install path.
    """
    base = collections_root / "ansible_collections"
    found: dict[str, Path] = {}
    if not base.is_dir():
        return found
    for ns_dir in base.iterdir():
        if not ns_dir.is_dir():
            continue
        for coll_dir in ns_dir.iterdir():
            if coll_dir.is_dir():
                found[f"{ns_dir.name}.{coll_dir.name}"] = coll_dir
    return found


def build_candidates(
    installed: dict[str, Path],
    curated: Iterable[str],
) -> dict[str, set[str]]:
    """Gather short-module -> collections mapping from installed trees.

    Args:
        installed: Mapping of collection FQCN to install path.
        curated: Collections to consider (others are skipped).

    Returns:
        Mapping of short module name to the set of providing collections.
    """
    candidates: dict[str, set[str]] = {}
    curated_set = set(curated)
    for fqcn, coll_dir in sorted(installed.items()):
        if fqcn not in curated_set:
            continue
        for module in collection_module_names(coll_dir):
            candidates.setdefault(module, set()).add(fqcn)
        for alias, target_fqcn in runtime_redirect_aliases(coll_dir).items():
            candidates.setdefault(alias, set()).add(target_fqcn)
    return candidates


def main() -> int:
    """Generate the map and write it to ``--output``.

    Returns:
        Process exit code (0 on success).
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Destination JSON file.")
    parser.add_argument(
        "--collections", nargs="+", default=list(DEFAULT_CURATED_COLLECTIONS), help="Curated collection set."
    )
    parser.add_argument(
        "--collections-path",
        type=Path,
        default=None,
        help="Reuse an existing ansible_collections path instead of installing.",
    )
    parser.add_argument(
        "--skip-install", action="store_true", help="Do not run ansible-galaxy; requires --collections-path."
    )
    args = parser.parse_args()

    tmp_ctx = None
    if args.skip_install:
        if args.collections_path is None:
            parser.error("--skip-install requires --collections-path")
        collections_root = args.collections_path
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="module-map-")
        collections_root = Path(tmp_ctx.name)
        argv = [
            shutil.which("ansible-galaxy") or sys.executable,
            *(["-m", "ansible.cli.galaxy"] if shutil.which("ansible-galaxy") is None else []),
            "collection",
            "install",
            "-p",
            str(collections_root),
            *args.collections,
        ]
        print(f"installing {len(args.collections)} collections into {collections_root}")
        proc = subprocess.run(argv, check=False, text=True, capture_output=True)
        if proc.returncode != 0:
            print(proc.stdout[-4000:])
            print(proc.stderr[-4000:], file=sys.stderr)
            return proc.returncode

    installed = _find_installed_collections(collections_root)
    missing = sorted(set(args.collections) - set(installed))
    if missing:
        print(f"warning: collections not present in {collections_root}: {', '.join(missing)}", file=sys.stderr)

    candidates = build_candidates(installed, args.collections)
    mapping = select_map(candidates, builtin_module_names())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as fh:
        json.dump(mapping, fh, indent=2, sort_keys=True)
        fh.write("\n")
    print(f"wrote {len(mapping)} module->collection entries to {args.output}")
    if tmp_ctx is not None:
        tmp_ctx.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
