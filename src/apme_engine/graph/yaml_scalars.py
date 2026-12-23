"""Raw YAML scalar helpers for graph nodes.

The ARI engine parses YAML with YAML 1.1 semantics, so unquoted boolean
spellings such as ``yes``, ``no``, ``on``, ``off``, ``True`` and ``False`` are
resolved to native booleans before the graph is built.  The parsed value no
longer records the authored spelling, which rules such as L061 need.  These
helpers read the spelling from the raw source instead.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import cast

import yaml

from apme_engine.graph.types import YAMLDict

_BOOL_TAG = "tag:yaml.org,2002:bool"


def _walk_scalars(node: yaml.Node, key: str) -> Iterator[tuple[str, yaml.ScalarNode]]:
    """Yield value scalars with the nearest mapping key that contains them.

    Args:
        node: YAML node to walk.
        key: Mapping key inherited from the parent node.

    Yields:
        tuple[str, yaml.ScalarNode]: Nearest mapping key and scalar node for
        every value scalar.
    """
    if isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            child_key = key
            if isinstance(key_node, yaml.ScalarNode) and key_node.value:
                child_key = str(key_node.value)
            yield from _walk_scalars(value_node, child_key)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from _walk_scalars(item, key)
    elif isinstance(node, yaml.ScalarNode):
        yield key, node


def plain_boolean_spellings(yaml_text: str) -> list[YAMLDict]:
    """Return unquoted boolean scalars with their authored spelling.

    Quoted spellings are intentionally typed strings, so they are excluded:
    only plain scalars resolved as YAML booleans are returned.  Each entry has
    ``key`` (nearest mapping key), ``value`` (authored text) and ``line``
    (one-based line within ``yaml_text``).

    Args:
        yaml_text: Raw YAML fragment for one node.

    Returns:
        Entries for every plain boolean scalar, or an empty list when the
        fragment has none or cannot be composed.
    """
    if not yaml_text:
        return []
    try:
        root = yaml.compose(yaml_text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return []
    if root is None:
        return []

    spellings: list[YAMLDict] = []
    for key, node in _walk_scalars(root, ""):
        if node.tag != _BOOL_TAG or node.style is not None:
            continue
        spellings.append(cast(YAMLDict, {"key": key, "value": node.value, "line": node.start_mark.line + 1}))
    return spellings
