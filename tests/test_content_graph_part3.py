"""Tests for ContentGraph, ContentNode, NodeIdentity, and GraphBuilder (ADR-044 Phase 1)."""

from __future__ import annotations

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.models import BecomeInfo
from apme_engine.graph.content_graph import (
    ContentGraph,
    EdgeType,
    NodeType,
)
from tests.support.content_graph_helpers import (
    _build_play_node,
    build_block_graph,
)


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def block_graph() -> ContentGraph:
    """Build the cached graph-patterns fixture for this module.

    Returns:
        ContentGraph built from the graph-patterns fixture.
    """
    return build_block_graph()


class TestGraphBuilderBlockNodes:
    """Verify GraphBuilder produces BLOCK nodes, RESCUE and ALWAYS edges."""

    def test_block_nodes_exist(self, block_graph: ContentGraph) -> None:
        """ContentGraph contains NodeType.BLOCK nodes for block wrappers.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        block_nodes = list(block_graph.nodes(NodeType.BLOCK))
        assert len(block_nodes) >= 2, (
            f"Expected at least 2 BLOCK nodes (migration + outer cert), got {len(block_nodes)}"
        )

    def test_rescue_edges_exist(self, block_graph: ContentGraph) -> None:
        """Block with rescue: produces RESCUE edges.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        all_rescue = []
        for node in block_graph.nodes(NodeType.BLOCK):
            rescue_edges = block_graph.edges_from(node.node_id, EdgeType.RESCUE)
            all_rescue.extend(rescue_edges)
        assert len(all_rescue) >= 2, f"Expected at least 2 RESCUE edges, got {len(all_rescue)}"

    def test_always_edges_exist(self, block_graph: ContentGraph) -> None:
        """Block with always: produces ALWAYS edges.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        all_always = []
        for node in block_graph.nodes(NodeType.BLOCK):
            always_edges = block_graph.edges_from(node.node_id, EdgeType.ALWAYS)
            all_always.extend(always_edges)
        assert len(all_always) >= 1, f"Expected at least 1 ALWAYS edge, got {len(all_always)}"

    def test_block_children_are_contains_children_of_block(self, block_graph: ContentGraph) -> None:
        """Block's children are CONTAINS children of the BLOCK, not the PLAY.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        block_nodes = list(block_graph.nodes(NodeType.BLOCK))
        for block_node in block_nodes:
            contains_children = block_graph.children(block_node.node_id)
            assert len(contains_children) >= 1, f"Block {block_node.node_id} has no CONTAINS children"
            for child in contains_children:
                assert child.node_type in (NodeType.TASK, NodeType.BLOCK), (
                    f"Block child {child.node_id} is {child.node_type}, expected TASK or BLOCK"
                )

    def test_nested_block_produces_nested_block_node(self, block_graph: ContentGraph) -> None:
        """A block inside a block produces a nested BLOCK node.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        block_nodes = list(block_graph.nodes(NodeType.BLOCK))
        nested_found = False
        for block_node in block_nodes:
            children = block_graph.children(block_node.node_id)
            for child in children:
                if child.node_type == NodeType.BLOCK:
                    nested_found = True
                    break
        assert nested_found, "Expected at least one nested BLOCK node (inner cert block)"

    def test_block_level_properties_on_block_node(self, block_graph: ContentGraph) -> None:
        """Block-level name is on the BLOCK node.

        Args:
            block_graph: Cached ContentGraph from graph-patterns fixture.
        """
        block_nodes = list(block_graph.nodes(NodeType.BLOCK))
        named_blocks = [b for b in block_nodes if b.name]
        assert len(named_blocks) >= 1, "Expected at least one named block node"


class TestPlayPropertyExtraction:
    """Verify _build_play extracts inheritable properties onto PLAY ContentNode."""

    def test_become_extraction(self) -> None:
        """Play with ``become`` sets ``node.become``."""
        node = _build_play_node(become=BecomeInfo(enabled=True, user="root"))
        assert node.become is not None
        assert node.become.get("enabled") is True

    def test_environment_extraction(self) -> None:
        """Play with ``environment:`` dict populates ``node.environment``."""
        node = _build_play_node({"environment": {"FOO": "bar"}})
        assert node.environment == {"FOO": "bar"}

    def test_no_log_extraction(self) -> None:
        """Play with ``no_log: true`` sets ``node.no_log``."""
        node = _build_play_node({"no_log": True})
        assert node.no_log is True

    def test_ignore_errors_extraction(self) -> None:
        """Play with ``ignore_errors: true`` sets ``node.ignore_errors``."""
        node = _build_play_node({"ignore_errors": True})
        assert node.ignore_errors is True

    def test_tags_extraction(self) -> None:
        """Play with ``tags:`` list sets ``node.tags``."""
        node = _build_play_node({"tags": ["deploy", "config"]})
        assert node.tags == ["deploy", "config"]

    def test_when_extraction_string(self) -> None:
        """Play with ``when:`` string populates ``node.when_expr``."""
        node = _build_play_node({"when": "inventory_hostname in groups['web']"})
        assert node.when_expr == "inventory_hostname in groups['web']"

    def test_when_extraction_list(self) -> None:
        """Play with ``when:`` list populates ``node.when_expr``."""
        node = _build_play_node({"when": ["a == 1", "b == 2"]})
        assert node.when_expr == ["a == 1", "b == 2"]

    def test_absent_properties_are_none(self) -> None:
        """Play without inheritable properties leaves them None/empty."""
        node = _build_play_node({})
        assert node.environment is None
        assert node.no_log is None
        assert node.ignore_errors is None
        assert node.tags in (None, [])
        assert node.when_expr is None


class TestPlayYamlLines:
    """Verify _build_play populates yaml_lines with the play header."""

    def test_play_header_extracted_without_line_num(self) -> None:
        """Play header is derived from file content when Play has no line_num_in_file."""
        from apme_engine.engine.models import ObjectList, Play, Playbook, Task

        file_content = (
            "---\n"
            "- name: Deploy app\n"
            "  hosts: webservers\n"
            "  become: true\n"
            "  vars:\n"
            "    app_ver: '2.0'\n"
            "  tasks:\n"
            "    - name: Install\n"
            "      ansible.builtin.debug:\n"
            "        msg: hello\n"
        )
        task = Task(
            key="task pb.yml#play[0]#task[0]",
            module="ansible.builtin.debug",
            module_options={"msg": "hello"},
            name="Install",
            yaml_lines="    - name: Install\n      ansible.builtin.debug:\n        msg: hello\n",
            line_num_in_file=[8, 10],
        )
        play = Play(
            key="play pb.yml#play[0]",
            defined_in="pb.yml",
            name="Deploy app",
            tasks=[task],
        )
        pb = Playbook(
            key="playbook pb.yml",
            defined_in="pb.yml",
            plays=[play],
            yaml_lines=file_content,
        )
        root_defs: dict[str, object] = {
            "definitions": {"playbooks": ObjectList(items=[pb])},
            "mappings": None,
        }
        builder = GraphBuilder(root_defs, {})
        graph = builder.build()
        play_nodes = list(graph.nodes(NodeType.PLAY))
        assert len(play_nodes) == 1
        pn = play_nodes[0]
        assert pn.line_start > 0, "Play line_start should be derived from file content"
        assert pn.yaml_lines != ""
        assert "name: Deploy app" in pn.yaml_lines
        assert "hosts: webservers" in pn.yaml_lines
        assert "become: true" in pn.yaml_lines
        assert "tasks:" in pn.yaml_lines
        assert "Install" not in pn.yaml_lines

    def test_play_no_file_content(self) -> None:
        """Play node yaml_lines is empty when no file content is provided."""
        node = _build_play_node({})
        assert node.yaml_lines == ""

    def test_find_play_lines_multi_play(self) -> None:
        """_find_play_lines locates correct range for each play in a multi-play file."""
        from apme_engine.engine.graph_builder import _find_play_lines

        content = (
            "---\n"
            "- name: Play One\n"
            "  hosts: all\n"
            "  tasks:\n"
            "    - debug:\n"
            "- name: Play Two\n"
            "  hosts: web\n"
            "  tasks:\n"
            "    - debug:\n"
        )
        start0, end0 = _find_play_lines(content, 0)
        assert start0 == 2
        assert end0 == 5

        start1, end1 = _find_play_lines(content, 1)
        assert start1 == 6
        assert end1 == 9

        assert _find_play_lines(content, 2) == (0, 0)
