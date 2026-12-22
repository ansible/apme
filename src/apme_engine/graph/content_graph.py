"""ContentGraph — DAG-backed model for Ansible content (ADR-044, ADR-059).

Shared graph data structure used by both the Engine and the
native validator.  This module has **no** dependency on
``apme_engine.engine`` — the dependency arrow points from engine → graph.

The implementation is split by concern across ``content_model``,
``node_codec``, ``yaml_fields``/``yaml_sanitize``, ``graph_core``,
``graph_transforms``, and ``graph_violations``; this module defines the
composed public class and re-exports its public types.

Public API
----------
- ``NodeIdentity`` — stable YAML-path-based ID for a content unit
- ``ContentNode``  — immutable snapshot of a node's content + metadata
- ``ContentGraph`` — top-level graph container with query helpers
"""

from __future__ import annotations

from apme_engine.graph.content_model import ContentNode as ContentNode
from apme_engine.graph.content_model import CoupledNodeChange as CoupledNodeChange
from apme_engine.graph.content_model import EdgeType as EdgeType
from apme_engine.graph.content_model import GraphState as GraphState
from apme_engine.graph.content_model import NodeIdentity as NodeIdentity
from apme_engine.graph.content_model import NodeScope as NodeScope
from apme_engine.graph.content_model import NodeState as NodeState
from apme_engine.graph.content_model import NodeType as NodeType
from apme_engine.graph.content_model import SpliceConflictError as SpliceConflictError
from apme_engine.graph.content_model import TransformGroup as TransformGroup
from apme_engine.graph.content_model import TransformNodeEdit as TransformNodeEdit
from apme_engine.graph.content_model import ViolationKey as ViolationKey
from apme_engine.graph.content_model import ViolationRecord as ViolationRecord
from apme_engine.graph.content_model import detect_indent as detect_indent
from apme_engine.graph.graph_core import GraphCoreMixin as GraphCoreMixin
from apme_engine.graph.graph_transforms import GraphTransformMixin as GraphTransformMixin
from apme_engine.graph.graph_violations import GraphViolationMixin as GraphViolationMixin
from apme_engine.graph.node_codec import TransformEditContext as TransformEditContext
from apme_engine.graph.yaml_sanitize import as_str_list as as_str_list


class ContentGraph(GraphCoreMixin, GraphTransformMixin, GraphViolationMixin):
    """DAG of identified Ansible content nodes and their relationships.

    Backed by a ``networkx.MultiDiGraph`` to support multiple typed edges
    between the same pair of nodes (e.g. a task can both ``import`` a
    taskfile and ``notify`` a handler defined in it).
    """
