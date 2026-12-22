"""GraphRule L084: task names in included files should use a prefix.

Graph-aware port of ``L084_subtask_prefix.py``. Applies to tasks and
handlers in included task files (role task files other than
``main.yml``/``main.yaml``, and standalone task files reached through an
``include``/``import`` edge).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from apme_engine.graph.content_graph import ContentGraph, EdgeType, NodeType
from apme_engine.graph.rule_base import GraphRule, GraphRuleResult
from apme_engine.graph.types import RuleTag as Tag
from apme_engine.graph.types import Severity, YAMLDict

_TASK_TYPES = frozenset({NodeType.TASK, NodeType.HANDLER})


def _has_filename_prefix(task_name: str, stem: str) -> bool:
    """Check if a task name starts with the expected filename stem prefix.

    The expected format is ``<stem> | <description>``.  Comparison is
    case-insensitive so ``Install | do thing`` matches stem ``install``.

    Args:
        task_name: Full task name string.
        stem: Filename stem (without extension) that should precede the pipe.

    Returns:
        True if the task name has the correct filename-based prefix.
    """
    if "|" not in task_name:
        return False
    prefix = task_name.split("|", 1)[0].strip()
    return prefix.lower() == stem.lower()


def _in_included_taskfile(graph: ContentGraph, node_id: str) -> bool:
    """Check whether a node belongs to a task file reached by include/import.

    Walks the ``CONTAINS`` ancestor chain to the nearest ``TASKFILE`` node
    and checks whether an ``INCLUDE`` or ``IMPORT`` edge targets it.  This
    covers standalone task files (for example ``tasks/configure.yml``
    imported from a playbook), which are not under ``roles/``.

    Args:
        graph: The full ContentGraph.
        node_id: ID of the node to check.

    Returns:
        True if the nearest task-file ancestor is included or imported.
    """
    for ancestor in graph.ancestors(node_id):
        if ancestor.node_type != NodeType.TASKFILE:
            continue
        return bool(
            graph.edges_to(ancestor.node_id, EdgeType.IMPORT) or graph.edges_to(ancestor.node_id, EdgeType.INCLUDE)
        )
    return False


@dataclass
class SubtaskPrefixGraphRule(GraphRule):
    """Require a ``|`` prefix pattern in task names for included non-main task files.

    Attributes:
        rule_id: Rule identifier.
        description: Rule description.
        enabled: Whether the rule is enabled.
        name: Rule name.
        version: Rule version.
        severity: Severity level.
        tags: Rule tags.
        precedence: Evaluation order (lower = earlier).
    """

    rule_id: str = "L084"
    description: str = (
        "Task names in included sub-task files should use a filename prefix (e.g. '<filename> | Description')"
    )
    enabled: bool = True
    name: str = "SubtaskPrefix"
    version: str = "v0.0.1"
    severity: Severity = Severity.LOW
    tags: tuple[str, ...] = (Tag.CODING,)
    precedence: int = 10

    def match(self, graph: ContentGraph, node_id: str) -> bool:
        """Match named tasks/handlers in included non-main task files.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to check.

        Returns:
            True if the node is a named TASK/HANDLER in an included task file.
        """
        node = graph.get_node(node_id)
        if node is None or node.node_type not in _TASK_TYPES:
            return False
        if not node.name:
            return False
        fp = node.file_path or ""
        basename = os.path.basename(fp)
        if basename in ("main.yml", "main.yaml"):
            return False
        if "/roles/" in fp:
            return True
        return _in_included_taskfile(graph, node_id)

    def process(self, graph: ContentGraph, node_id: str) -> GraphRuleResult | None:
        """Flag task names that omit the ``<filename> |``-style prefix separator.

        Args:
            graph: The full ContentGraph.
            node_id: ID of the node to evaluate.

        Returns:
            GraphRuleResult with ``task_name`` and ``file`` detail when violated.
        """
        node = graph.get_node(node_id)
        if node is None or not node.name:
            return None
        basename = os.path.basename(node.file_path or "")
        stem = basename.rsplit(".", 1)[0]
        verdict = not _has_filename_prefix(node.name, stem)
        detail: YAMLDict = {}
        if verdict:
            detail["task_name"] = node.name
            detail["file"] = basename
            detail["message"] = f"task names in included files should use prefix (e.g. '{stem} | Description')"
        return GraphRuleResult(
            verdict=verdict,
            detail=detail if verdict else None,
            node_id=node_id,
            file=(node.file_path, node.line_start),
        )
