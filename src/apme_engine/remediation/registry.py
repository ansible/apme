"""Transform registry — maps rule IDs to deterministic node-level fix functions.

Transforms are either node transforms ``(CommentedMap, ViolationDict) -> bool``
or context-aware transforms ``(CommentedMap, ViolationDict, TransformEditContext) -> bool``
that can make transactional edits to related graph nodes. Registration is
explicit so the registry never has to inspect callable signatures at runtime.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, cast

from apme_engine.engine.models import ViolationDict
from apme_engine.graph.node_codec import _accepts_transform_context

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
        self._node: dict[str, NodeTransformFn] = {}
        self._context: dict[str, ContextNodeTransformFn] = {}

    def register(self, rule_id: str, *, node: NodeTransformCallable | None = None) -> None:
        """Register a node transform, routing context-aware callables correctly.

        Compatibility entry point that preserves the historical calling form.
        Callables declaring a third positional parameter are registered as
        context-aware transforms; all others are registered as plain node
        transforms. New code should call :meth:`register_node` or
        :meth:`register_context` explicitly.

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
        if _accepts_transform_context(node):
            self.register_context(rule_id, cast(ContextNodeTransformFn, node))
        else:
            self.register_node(rule_id, cast(NodeTransformFn, node))

    def register_node(self, rule_id: str, transform: NodeTransformFn) -> None:
        """Register a two-argument node transform.

        Args:
            rule_id: Rule identifier.
            transform: Node transform ``(CommentedMap, violation) -> bool``.
        """
        self._context.pop(rule_id, None)
        self._node[rule_id] = transform

    def register_context(self, rule_id: str, transform: ContextNodeTransformFn) -> None:
        """Register a context-aware node transform.

        Args:
            rule_id: Rule identifier.
            transform: Transform taking ``(CommentedMap, violation, context)``.
        """
        self._node.pop(rule_id, None)
        self._context[rule_id] = transform

    def get_node_transform(self, rule_id: str) -> NodeTransformCallable | None:
        """Return the transform for a rule, or None.

        Args:
            rule_id: Rule identifier to look up.

        Returns:
            Transform callable if registered, else None.
        """
        transform: NodeTransformCallable | None = self._context.get(rule_id)
        if transform is not None:
            return transform
        return self._node.get(rule_id)

    def is_context_transform(self, rule_id: str) -> bool:
        """Return whether *rule_id* was registered as context-aware.

        Args:
            rule_id: Rule identifier.

        Returns:
            True for context-aware transforms.
        """
        return rule_id in self._context

    def __contains__(self, rule_id: str) -> bool:
        """Check if a rule has a registered transform.

        Args:
            rule_id: Rule identifier to look up.

        Returns:
            True if rule_id is registered.
        """
        return rule_id in self._node or rule_id in self._context

    def __len__(self) -> int:
        """Return the number of registered rule IDs.

        Returns:
            Count of registered rule IDs.
        """
        return len(self._node) + len(self._context)

    def __iter__(self) -> Iterator[str]:
        """Iterate over registered rule IDs in sorted order.

        Returns:
            Iterator of rule ID strings (deterministic, sorted).
        """
        return iter(sorted(self.rule_ids))

    @property
    def rule_ids(self) -> list[str]:
        """Return sorted list of registered rule IDs.

        Returns:
            Sorted list of rule ID strings.
        """
        return sorted((*self._node, *self._context))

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
        if rule_id in self._context:
            msg = (
                f"Transform for {rule_id!r} requires a TransformEditContext; "
                "use ContentGraph.apply_transform() instead of apply_node()"
            )
            raise ValueError(msg)
        nfn = self._node.get(rule_id)
        if nfn is None:
            return False
        return nfn(task, violation)
