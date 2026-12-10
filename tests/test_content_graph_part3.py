"""Tests for ContentGraph, ContentNode, NodeIdentity, and GraphBuilder (ADR-044 Phase 1)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.models import BecomeInfo, YAMLDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeType,
)


def _make_graph() -> ContentGraph:
    """Build a small graph for testing.

    Returns:
        ContentGraph with nodes and edges.
    """
    g = ContentGraph()

    pb = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
        name="site",
    )
    g.add_node(pb)

    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        name="Setup play",
    )
    g.add_node(play)
    g.add_edge("site.yml", "site.yml/plays[0]", EdgeType.CONTAINS, position=0)

    task0 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        name="Install nginx",
        module="ansible.builtin.package",
        register="pkg_result",
    )
    g.add_node(task0)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS, position=0)

    task1 = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
        file_path="site.yml",
        name="Verify install",
        notify=["restart nginx"],
    )
    g.add_node(task1)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[1]", EdgeType.CONTAINS, position=1)

    handler = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/handlers[0]", node_type=NodeType.HANDLER),
        file_path="site.yml",
        name="restart nginx",
    )
    g.add_node(handler)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/handlers[0]", EdgeType.CONTAINS, position=2)
    g.add_edge("site.yml/plays[0]/tasks[1]", "site.yml/plays[0]/handlers[0]", EdgeType.NOTIFY)

    g.add_edge("site.yml/plays[0]/tasks[0]", "site.yml/plays[0]/tasks[1]", EdgeType.DATA_FLOW)

    return g


def _parse_role_defaults_graph(tmp_path: Path, sources: dict[str, str], playbook: str = "") -> ContentGraph:
    """Parse real role files and optional playbook into a complete graph.

    Args:
        tmp_path: Temporary project root.
        sources: Role-relative source paths and YAML contents.
        playbook: Optional calling playbook YAML.

    Returns:
        Graph built from parsed definitions without executing Ansible.
    """
    from apme_engine.engine.model_loader import load_playbook, load_role
    from apme_engine.engine.models import ObjectList

    for name, source in sources.items():
        path = tmp_path / "roles" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    roles = [
        load_role(str(directory), basedir=str(tmp_path), use_ansible_doc=False)
        for directory in sorted((tmp_path / "roles").iterdir())
    ]
    role_objects = ObjectList()
    for role in roles:
        role_objects.add(role)
    definitions = {"roles": role_objects}
    if playbook:
        definitions["playbooks"] = ObjectList(items=[load_playbook(path="site.yml", yaml_str=playbook)])
    return GraphBuilder({"definitions": definitions, "mappings": None}, {}).build()


def _build_task_node_with_options(options: dict[str, object]) -> ContentNode:
    """Build a ContentNode for a task with the given options dict.

    Creates a minimal GraphBuilder scaffold (playbook -> play -> task)
    and returns the resulting task node.

    Args:
        options: Task-level options dict (loop, when, with_*, etc.).

    Returns:
        The single task ContentNode produced by the builder.
    """
    from apme_engine.engine.models import ObjectList, Play, Playbook, Task, YAMLDict

    task = Task(
        key="task test_pb.yml#play[0]#task[0]",
        module="ansible.builtin.set_fact",
        options=cast(YAMLDict, options),
        module_options={"filtered": "{{ items }}"},
    )
    play = Play(
        key="play test_pb.yml#play[0]",
        defined_in="test_pb.yml",
        tasks=[task],
    )
    pb = Playbook(
        key="playbook test_pb.yml",
        defined_in="test_pb.yml",
        plays=[play],
    )
    root_defs: dict[str, object] = {
        "definitions": {
            "playbooks": ObjectList(items=[pb]),
        },
        "mappings": None,
    }
    builder = GraphBuilder(root_defs, {})
    graph = builder.build()
    task_nodes = [n for n in graph.nodes(NodeType.TASK)]
    assert len(task_nodes) == 1
    return task_nodes[0]


@pytest.fixture(scope="module")  # type: ignore[untyped-decorator]
def block_graph() -> ContentGraph:
    """Parse graph-patterns/site.yml and build a ContentGraph (cached per module).

    Returns:
        ContentGraph from the graph-patterns fixture.
    """
    from apme_engine.engine.scan_state import SingleScan
    from apme_engine.runner import run_scan

    fixture = Path(__file__).resolve().parent / "fixtures" / "graph-patterns"
    context = run_scan(str(fixture / "site.yml"), str(fixture), include_scandata=True)
    sd = context.scandata
    assert isinstance(sd, SingleScan), "run_scan produced no scandata for graph-patterns fixture"
    builder = GraphBuilder(
        cast(dict[str, object], sd.root_definitions),
        cast(dict[str, object], sd.ext_definitions),
    )
    return builder.build()


def _build_play_node(
    play_options: dict[str, object] | None = None,
    become: BecomeInfo | None = None,
) -> ContentNode:
    """Build a PLAY ContentNode from a Play with given options and become.

    Args:
        play_options: Options dict for the play (environment, no_log, etc.).
        become: BecomeInfo (or None) for the play.

    Returns:
        The PLAY ContentNode produced by GraphBuilder.
    """
    from apme_engine.engine.models import ObjectList, Play, Playbook

    opts: YAMLDict = cast(YAMLDict, play_options) if play_options else {}
    play = Play(
        key="play test_pb.yml#play[0]",
        defined_in="test_pb.yml",
        tasks=[],
        options=opts,
        become=become,
    )
    pb = Playbook(
        key="playbook test_pb.yml",
        defined_in="test_pb.yml",
        plays=[play],
    )
    root_defs: dict[str, object] = {
        "definitions": {
            "playbooks": ObjectList(items=[pb]),
        },
        "mappings": None,
    }
    builder = GraphBuilder(root_defs, {})
    graph = builder.build()
    play_nodes = list(graph.nodes(NodeType.PLAY))
    assert len(play_nodes) == 1
    return play_nodes[0]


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
