"""Shared fixture builders for content graph tests."""

from __future__ import annotations

from pathlib import Path
from typing import cast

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


def build_block_graph() -> ContentGraph:
    """Parse graph-patterns/site.yml and build a ContentGraph (cached per module).

    Returns:
        ContentGraph from the graph-patterns fixture.
    """
    from apme_engine.engine.scan_state import SingleScan
    from apme_engine.runner import run_scan

    fixture = Path(__file__).resolve().parent.parent / "fixtures" / "graph-patterns"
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
