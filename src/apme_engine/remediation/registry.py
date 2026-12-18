"""Transform registry — maps rule IDs to deterministic node-level fix functions.

A transform has the signature ``(CommentedMap, ViolationDict) -> bool``: it
modifies the task CommentedMap in-place and returns True if a change was made.
Transforms that need sibling context may accept a third positional parameter
``TransformEditContext``, supplied by ``ContentGraph.apply_transform()`` in
the graph-aware convergence loop. Direct ``apply_node()`` calls are the
legacy single-node path and provide no context.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, cast

from apme_engine.engine.models import ViolationDict

if TYPE_CHECKING:
    from ruamel.yaml.comments import CommentedMap

    from apme_engine.graph.content_graph import TransformEditContext

NodeTransformFn = Callable[["CommentedMap", ViolationDict], bool]
ContextNodeTransformFn = Callable[["CommentedMap", ViolationDict, "TransformEditContext"], bool]
NodeTransformCallable = NodeTransformFn | ContextNodeTransformFn


class TransformRegistry:
    """Maps rule IDs to node-level transform functions."""

    def __init__(self) -> None:
        """Initialize an empty transform registry."""
        self._node: dict[str, NodeTransformCallable] = {}

    def register(
        self,
        rule_id: str,
        *,
        node: NodeTransformCallable | None = None,
    ) -> None:
        """Register a node transform function for a rule ID.

        Args:
            rule_id: Rule identifier (e.g. L007, M001).
            node: Node transform ``(CommentedMap, violation) -> bool`` or
                context-aware ``(CommentedMap, violation, context) -> bool``.

        Raises:
            ValueError: If *node* is None.
        """
        if node is None:
            msg = f"register({rule_id!r}): node transform is required"
            raise ValueError(msg)
        self._node[rule_id] = node

    def get_node_transform(self, rule_id: str) -> NodeTransformCallable | None:
        """Return the node-level transform for a rule, or None.

        Args:
            rule_id: Rule identifier to look up.

        Returns:
            Node transform callable if registered, else None.
        """
        return self._node.get(rule_id)

    def __contains__(self, rule_id: str) -> bool:
        """Check if a rule has a registered transform.

        Args:
            rule_id: Rule identifier to look up.

        Returns:
            True if rule_id is registered.
        """
        return rule_id in self._node

    def __len__(self) -> int:
        """Return the number of registered rule IDs.

        Returns:
            Count of registered rule IDs.
        """
        return len(self._node)

    def __iter__(self) -> Iterator[str]:
        """Iterate over registered rule IDs in sorted order.

        Returns:
            Iterator of rule ID strings (deterministic, sorted).
        """
        return iter(sorted(self._node))

    @property
    def rule_ids(self) -> list[str]:
        """Return sorted list of registered rule IDs.

        Returns:
            Sorted list of rule ID strings.
        """
        return sorted(self._node)

    def apply_node(
        self,
        rule_id: str,
        task: CommentedMap,
        violation: ViolationDict,
    ) -> bool:
        """Apply a node-level transform directly on a CommentedMap.

        This legacy single-node entry point does not supply a
        ``TransformEditContext``; graph-aware execution goes through
        ``ContentGraph.apply_transform()``.

        Args:
            rule_id: Rule identifier.
            task: Task/handler CommentedMap to modify in-place.
            violation: Violation dict for context.

        Returns:
            True if the transform was applied.

        Raises:
            ValueError: If the registered transform requires a context
                argument and cannot run through the legacy two-argument path.
        """
        nfn = self._node.get(rule_id)
        if nfn is None:
            return False
        if _requires_context(nfn):
            msg = (
                f"Transform for {rule_id!r} requires a TransformEditContext; "
                "use ContentGraph.apply_transform() instead of apply_node()"
            )
            raise ValueError(msg)
        return cast("NodeTransformFn", nfn)(task, violation)


def _requires_context(transform_fn: NodeTransformCallable) -> bool:
    """Return whether a transform requires a third context argument.

    Args:
        transform_fn: Registered node transform.

    Returns:
        True when the third positional parameter has no default value.
    """
    try:
        parameters = inspect.signature(transform_fn).parameters.values()
    except (TypeError, ValueError):
        return False
    positional = [
        param
        for param in parameters
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) < 3:
        return False
    return positional[2].default is inspect.Parameter.empty
