"""Lazy loader for the R501 module -> collection map (ADR-058).

``module_collection_map.json`` is generated at image build time by
``tools/generate_module_map.py`` from a curated set of collections and
bundled with the engine image.  The map is consulted at scan time with a
microsecond-scale hash lookup; the engine never queries Galaxy or the
network at scan time (invariant 11).

A missing or corrupt map degrades gracefully: the loader returns an empty
mapping and R501 simply never fires.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path

_MAP_PATH = Path(__file__).with_name("module_collection_map.json")


@lru_cache(maxsize=1)
def module_collection_map() -> Mapping[str, str]:
    """Return the bundled module -> collection mapping.

    Returns:
        Mapping of short module name to providing collection FQCN, or an
        empty mapping when the file is absent or invalid.
    """
    try:
        data = json.loads(_MAP_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    mapping: dict[str, str] = {}
    for module, collection in data.items():
        if isinstance(module, str) and isinstance(collection, str):
            mapping[module] = collection
    return mapping
