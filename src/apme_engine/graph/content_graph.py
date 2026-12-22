"""ContentGraph — DAG-backed model for Ansible content (ADR-044, ADR-059).

Shared graph data structure used by both the Engine and the
native validator.  This module has **no** dependency on
``apme_engine.engine`` — the dependency arrow points from engine → graph.

The implementation is split by concern across ``content_model``,
``node_codec``, ``yaml_codec``, ``graph_core``, ``graph_transforms``, and
``graph_violations``; this module defines the composed public class and
re-exports the historical ``content_graph`` API.

Public API
----------
- ``NodeIdentity`` — stable YAML-path-based ID for a content unit
- ``ContentNode``  — immutable snapshot of a node's content + metadata
- ``ContentGraph`` — top-level graph container with query helpers
"""

from __future__ import annotations

from apme_engine.graph.content_model import _BUILTIN_EXTERNAL_ACTION_GROUPS as _BUILTIN_EXTERNAL_ACTION_GROUPS
from apme_engine.graph.content_model import _DEFAULTS_PATH_LIMIT as _DEFAULTS_PATH_LIMIT
from apme_engine.graph.content_model import _DYNAMIC_DEFAULTS_MARKERS as _DYNAMIC_DEFAULTS_MARKERS
from apme_engine.graph.content_model import _POSITIONAL_EDGE_VALUES as _POSITIONAL_EDGE_VALUES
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
from apme_engine.graph.content_model import _collect_defaults_paths as _collect_defaults_paths
from apme_engine.graph.content_model import _content_hash as _content_hash
from apme_engine.graph.content_model import _defaults_supply_mode as _defaults_supply_mode
from apme_engine.graph.content_model import _defaults_supply_update_only as _defaults_supply_update_only
from apme_engine.graph.content_model import _defaults_target_module as _defaults_target_module
from apme_engine.graph.content_model import _detect_indent as _detect_indent
from apme_engine.graph.content_model import _normalize_defaults_layer as _normalize_defaults_layer
from apme_engine.graph.content_model import _reindent as _reindent
from apme_engine.graph.content_model import _update_only_may_be_enabled as _update_only_may_be_enabled
from apme_engine.graph.content_model import _violation_key as _violation_key
from apme_engine.graph.graph_core import GraphCoreMixin as GraphCoreMixin
from apme_engine.graph.graph_transforms import GraphTransformMixin as GraphTransformMixin
from apme_engine.graph.graph_violations import GraphViolationMixin as GraphViolationMixin
from apme_engine.graph.node_codec import TransformEditContext as TransformEditContext
from apme_engine.graph.node_codec import _accepts_transform_context as _accepts_transform_context
from apme_engine.graph.node_codec import _load_fragment as _load_fragment
from apme_engine.graph.node_codec import _node_from_dict as _node_from_dict
from apme_engine.graph.node_codec import _node_state_from_dict as _node_state_from_dict
from apme_engine.graph.node_codec import _node_state_to_dict as _node_state_to_dict
from apme_engine.graph.node_codec import _node_to_dict as _node_to_dict
from apme_engine.graph.node_codec import _violation_record_from_dict as _violation_record_from_dict
from apme_engine.graph.node_codec import _violation_record_to_dict as _violation_record_to_dict
from apme_engine.graph.node_codec import _YAMLFragment as _YAMLFragment
from apme_engine.graph.node_codec import _YAMLWriter as _YAMLWriter
from apme_engine.graph.yaml_codec import _BECOME_KEYS as _BECOME_KEYS
from apme_engine.graph.yaml_codec import _EXTERNAL_ALIAS_PLACEHOLDER as _EXTERNAL_ALIAS_PLACEHOLDER
from apme_engine.graph.yaml_codec import _MISSING_VALUE as _MISSING_VALUE
from apme_engine.graph.yaml_codec import _SCALAR_CHANGE_KEYS as _SCALAR_CHANGE_KEYS
from apme_engine.graph.yaml_codec import _TASK_META_KEYS as _TASK_META_KEYS
from apme_engine.graph.yaml_codec import _AliasPathFrame as _AliasPathFrame
from apme_engine.graph.yaml_codec import _anchored_top_level_keys as _anchored_top_level_keys
from apme_engine.graph.yaml_codec import _apply_parsed_fields as _apply_parsed_fields
from apme_engine.graph.yaml_codec import _apply_sanitized_parsed_fields as _apply_sanitized_parsed_fields
from apme_engine.graph.yaml_codec import _apply_top_level_scalar_changes as _apply_top_level_scalar_changes
from apme_engine.graph.yaml_codec import _as_str_list as _as_str_list
from apme_engine.graph.yaml_codec import _capture_resolved_fields as _capture_resolved_fields
from apme_engine.graph.yaml_codec import _changed_alias_sources as _changed_alias_sources
from apme_engine.graph.yaml_codec import _contains_external_alias_placeholder as _contains_external_alias_placeholder
from apme_engine.graph.yaml_codec import _external_alias_sources as _external_alias_sources
from apme_engine.graph.yaml_codec import _external_merge_paths as _external_merge_paths
from apme_engine.graph.yaml_codec import _lookup_path as _lookup_path
from apme_engine.graph.yaml_codec import _mapping_at_path as _mapping_at_path
from apme_engine.graph.yaml_codec import _module_key_from_parsed as _module_key_from_parsed
from apme_engine.graph.yaml_codec import _overlay_external_merges as _overlay_external_merges
from apme_engine.graph.yaml_codec import _parse_yaml_for_update as _parse_yaml_for_update
from apme_engine.graph.yaml_codec import _patch_top_level_scalars as _patch_top_level_scalars
from apme_engine.graph.yaml_codec import _preserve_named_anchors as _preserve_named_anchors
from apme_engine.graph.yaml_codec import _preserved_become_member as _preserved_become_member
from apme_engine.graph.yaml_codec import _preserved_field_value as _preserved_field_value
from apme_engine.graph.yaml_codec import _reconcile_mapping_entries as _reconcile_mapping_entries
from apme_engine.graph.yaml_codec import _reconcile_sanitized_value as _reconcile_sanitized_value
from apme_engine.graph.yaml_codec import _removed_merge_overrides as _removed_merge_overrides
from apme_engine.graph.yaml_codec import _restore_node_state as _restore_node_state
from apme_engine.graph.yaml_codec import _sanitize_external_aliases as _sanitize_external_aliases
from apme_engine.graph.yaml_codec import _SanitizedFragment as _SanitizedFragment
from apme_engine.graph.yaml_codec import _task_relative_path as _task_relative_path
from apme_engine.graph.yaml_codec import _top_level_external_alias_names as _top_level_external_alias_names
from apme_engine.graph.yaml_codec import _top_level_scalar_changes as _top_level_scalar_changes
from apme_engine.graph.yaml_codec import _YamlDumper as _YamlDumper

as_str_list = _as_str_list
detect_indent = _detect_indent


class ContentGraph(GraphCoreMixin, GraphTransformMixin, GraphViolationMixin):
    """DAG of identified Ansible content nodes and their relationships.

    Backed by a ``networkx.MultiDiGraph`` to support multiple typed edges
    between the same pair of nodes (e.g. a task can both ``import`` a
    taskfile and ``notify`` a handler defined in it).
    """
