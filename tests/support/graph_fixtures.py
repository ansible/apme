"""Shared builders for graph-rule test fixtures.

Many graph-rule tests hand-build the same ``site.yml`` playbook → play →
task skeleton, which the thermo-nuclear review flagged as copy-pasted
boilerplate across ~20 test modules. These builders keep the per-test
fields explicit while removing the repeated ``ContentNode``/``NodeIdentity``/
``NodeScope`` scaffolding.

New tests should prefer these helpers; existing tests can migrate
incrementally.
"""

from __future__ import annotations

from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)

__all__ = [
    "build_play_task_graph",
    "play_node",
    "playbook_node",
    "task_node",
]


def playbook_node(
    path: str = "site.yml",
    *,
    file_path: str = "site.yml",
    **kwargs: object,
) -> ContentNode:
    """Build a playbook node with the standard identity/scope defaults.

    Args:
        path: Node identity path for the playbook.
        file_path: Source file recorded on the node.
        **kwargs: Extra ``ContentNode`` fields (e.g. ``name``, ``lines``).

    Returns:
        The assembled playbook ``ContentNode``.
    """
    return ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.PLAYBOOK),
        file_path=file_path,
        scope=NodeScope.OWNED,
        **kwargs,  # type: ignore[arg-type]
    )


def play_node(
    index: int = 0,
    *,
    path: str | None = None,
    file_path: str = "site.yml",
    **kwargs: object,
) -> ContentNode:
    """Build a play node under ``site.yml`` (``plays[index]`` by default).

    Args:
        index: Play index used for the default identity path.
        path: Explicit node identity path (defaults to ``site.yml/plays[index]``).
        file_path: Source file recorded on the node.
        **kwargs: Extra ``ContentNode`` fields (e.g. ``name``, ``lines``).

    Returns:
        The assembled play ``ContentNode``.
    """
    return ContentNode(
        identity=NodeIdentity(
            path=path or f"site.yml/plays[{index}]",
            node_type=NodeType.PLAY,
        ),
        file_path=file_path,
        scope=NodeScope.OWNED,
        **kwargs,  # type: ignore[arg-type]
    )


def task_node(
    index: int = 0,
    *,
    play_index: int = 0,
    path: str | None = None,
    file_path: str = "site.yml",
    **kwargs: object,
) -> ContentNode:
    """Build a task node under ``site.yml/plays[play_index]``.

    Args:
        index: Task index used for the default identity path.
        play_index: Play index used for the default identity path.
        path: Explicit node identity path (defaults to
            ``site.yml/plays[play_index]/tasks[index]``).
        file_path: Source file recorded on the node.
        **kwargs: Extra ``ContentNode`` fields (e.g. ``module``, ``when_expr``).

    Returns:
        The assembled task ``ContentNode``.
    """
    return ContentNode(
        identity=NodeIdentity(
            path=path or f"site.yml/plays[{play_index}]/tasks[{index}]",
            node_type=NodeType.TASK,
        ),
        file_path=file_path,
        scope=NodeScope.OWNED,
        **kwargs,  # type: ignore[arg-type]
    )


def build_play_task_graph(
    *,
    file_path: str = "site.yml",
    task_kwargs: dict[str, object] | None = None,
) -> tuple[ContentGraph, str]:
    """Build the common playbook → play → task graph.

    Args:
        file_path: Source file recorded on every node.
        task_kwargs: Extra fields forwarded to ``task_node`` (e.g. ``module``,
            ``module_options``, ``path`` for a custom identity).

    Returns:
        Tuple of the assembled ``ContentGraph`` and the task's node id.
    """
    graph = ContentGraph()
    playbook = playbook_node(file_path=file_path)
    play = play_node(file_path=file_path)
    task = task_node(
        file_path=file_path,
        **(task_kwargs or {}),  # type: ignore[arg-type]
    )
    graph.add_node(playbook)
    graph.add_node(play)
    graph.add_node(task)
    graph.add_edge(playbook.node_id, play.node_id, EdgeType.CONTAINS)
    graph.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return graph, task.node_id
