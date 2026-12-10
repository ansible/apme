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
    NodeScope,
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


class TestContentGraphSerialization:
    """Tests for ``ContentGraph.to_dict()`` / ``from_dict()`` roundtrip."""

    def test_roundtrip_topology(self) -> None:
        """Verify node count, edge count, and topology survive serialization."""
        original = _make_graph()
        d = original.to_dict()
        restored = ContentGraph.from_dict(d)

        assert restored.node_count() == original.node_count()
        assert restored.edge_count() == original.edge_count()

    def test_roundtrip_node_attributes(self) -> None:
        """Verify all ContentNode fields survive a roundtrip."""
        original = _make_graph()
        d = original.to_dict()
        restored = ContentGraph.from_dict(d)

        for orig_node in original.nodes():
            rest_node = restored.get_node(orig_node.node_id)
            assert rest_node is not None, f"Missing node {orig_node.node_id}"
            assert rest_node.node_type == orig_node.node_type
            assert rest_node.file_path == orig_node.file_path
            assert rest_node.name == orig_node.name
            assert rest_node.module == orig_node.module
            assert rest_node.register == orig_node.register
            assert rest_node.scope == orig_node.scope

    def test_roundtrip_graph_queries(self) -> None:
        """Verify ancestors, children, descendants work on deserialized graph."""
        original = _make_graph()
        restored = ContentGraph.from_dict(original.to_dict())

        ancs = restored.ancestors("site.yml/plays[0]/tasks[0]")
        assert len(ancs) == 2
        assert ancs[0].node_id == "site.yml/plays[0]"

        kids = restored.children("site.yml/plays[0]")
        assert len(kids) == 3

        desc = restored.descendants("site.yml")
        assert len(desc) == 4

    def test_roundtrip_edge_attributes(self) -> None:
        """Verify edge types and custom attributes survive roundtrip."""
        g = ContentGraph()
        n1 = ContentNode(identity=NodeIdentity(path="a.yml", node_type=NodeType.PLAYBOOK))
        n2 = ContentNode(identity=NodeIdentity(path="a.yml/plays[0]", node_type=NodeType.PLAY))
        g.add_node(n1)
        g.add_node(n2)
        g.add_edge(
            "a.yml",
            "a.yml/plays[0]",
            EdgeType.INCLUDE,
            conditional=True,
            dynamic=True,
            when_expr="x is defined",
            tags=["deploy"],
        )

        restored = ContentGraph.from_dict(g.to_dict())
        edges = restored.edges_from("a.yml", EdgeType.INCLUDE)
        assert len(edges) == 1
        _, attrs = edges[0]
        assert attrs["conditional"] is True
        assert attrs["dynamic"] is True
        assert attrs["when_expr"] == "x is defined"
        assert attrs["tags"] == ["deploy"]

    def test_roundtrip_rich_node(self) -> None:
        """Verify a fully-populated ContentNode roundtrips all fields."""
        g = ContentGraph()
        node = ContentNode(
            identity=NodeIdentity(path="p.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="p.yml",
            line_start=10,
            line_end=25,
            name="Deploy app",
            module="ansible.builtin.copy",
            module_options={"src": "/app", "dest": "/srv"},
            options={"when": "deploy_enabled"},
            variables={"app_version": "1.0"},
            become={"become": True, "become_user": "root"},
            when_expr="deploy_enabled",
            tags=["deploy", "app"],
            loop=["a", "b"],
            loop_control={"loop_var": "item"},
            register="copy_result",
            set_facts={"deployed": True},
            notify=["restart app"],
            listen=["deploy topic"],
            environment={"PATH": "/usr/bin"},
            no_log=True,
            ignore_errors=False,
            changed_when="false",
            failed_when="result.rc != 0",
            delegate_to="localhost",
            yaml_lines="- name: Deploy app\n  copy:\n    src: /app\n",
            role_fqcn="myorg.deploy",
            default_variables={"port": 8080},
            role_variables={"env": "prod"},
            role_metadata={"galaxy_info": {"author": "test"}},
            collection_namespace="myorg",
            collection_name="deploy",
            scope=NodeScope.REFERENCED,
        )
        g.add_node(node)

        restored = ContentGraph.from_dict(g.to_dict())
        rn = restored.get_node("p.yml/plays[0]/tasks[0]")
        assert rn is not None
        assert rn.file_path == "p.yml"
        assert rn.line_start == 10
        assert rn.line_end == 25
        assert rn.name == "Deploy app"
        assert rn.module == "ansible.builtin.copy"
        assert rn.module_options == {"src": "/app", "dest": "/srv"}
        assert rn.options == {"when": "deploy_enabled"}
        assert rn.variables == {"app_version": "1.0"}
        assert rn.become == {"become": True, "become_user": "root"}
        assert rn.when_expr == "deploy_enabled"
        assert rn.tags == ["deploy", "app"]
        assert rn.loop == ["a", "b"]
        assert rn.loop_control == {"loop_var": "item"}
        assert rn.register == "copy_result"
        assert rn.set_facts == {"deployed": True}
        assert rn.notify == ["restart app"]
        assert rn.listen == ["deploy topic"]
        assert rn.environment == {"PATH": "/usr/bin"}
        assert rn.no_log is True
        assert rn.ignore_errors is False
        assert rn.changed_when == "false"
        assert rn.failed_when == "result.rc != 0"
        assert rn.delegate_to == "localhost"
        assert rn.yaml_lines == "- name: Deploy app\n  copy:\n    src: /app\n"
        assert rn.role_fqcn == "myorg.deploy"
        assert rn.default_variables == {"port": 8080}
        assert rn.role_variables == {"env": "prod"}
        assert rn.role_metadata == {"galaxy_info": {"author": "test"}}
        assert rn.collection_namespace == "myorg"
        assert rn.collection_name == "deploy"
        assert rn.scope == NodeScope.REFERENCED

    def test_empty_graph_roundtrip(self) -> None:
        """Verify an empty graph survives roundtrip."""
        g = ContentGraph()
        restored = ContentGraph.from_dict(g.to_dict())
        assert restored.node_count() == 0
        assert restored.edge_count() == 0

    def test_version_check(self) -> None:
        """Verify unsupported version raises ValueError."""
        with pytest.raises(ValueError, match="Unsupported"):
            ContentGraph.from_dict({"version": 99, "nodes": [], "edges": []})

    def test_malformed_payload_raises_valueerror(self) -> None:
        """Verify malformed payloads raise ValueError, not KeyError/TypeError."""
        with pytest.raises(ValueError, match="Malformed"):
            ContentGraph.from_dict({"version": 1})
        with pytest.raises(ValueError, match="Malformed"):
            ContentGraph.from_dict({"version": 1, "nodes": [{"bad": True}], "edges": []})

    def test_json_serializable(self) -> None:
        """Verify to_dict output is JSON-serializable."""
        import json

        g = _make_graph()
        d = g.to_dict()
        serialized = json.dumps(d)
        assert isinstance(serialized, str)
        roundtripped = ContentGraph.from_dict(json.loads(serialized))
        assert roundtripped.node_count() == g.node_count()

    def test_node_type_top_level_field(self) -> None:
        """Verify node_type is available as a top-level convenience field."""
        g = _make_graph()
        d = g.to_dict()
        for raw_node in cast(list[dict[str, object]], d["nodes"]):
            data = cast(dict[str, object], raw_node["data"])
            assert "node_type" in data
            assert data["node_type"] == cast(dict[str, str], data["identity"])["node_type"]

    def test_to_dict_includes_execution_edges(self) -> None:
        """Verify to_dict output includes execution_edges key."""
        g = _make_graph()
        d = g.to_dict()
        assert "execution_edges" in d
        assert isinstance(d["execution_edges"], list)


class TestExecutionEdges:
    """Tests for ``ContentGraph.execution_edges()``."""

    def test_linear_chain(self) -> None:
        """Verify a playbook→play→task0→task1 produces sequential edges."""
        g = _make_graph()
        edges = g.execution_edges()
        sources_targets = [(e["source"], e["target"]) for e in edges]

        assert ("site.yml", "site.yml/plays[0]") in sources_targets
        assert ("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]") in sources_targets
        assert ("site.yml/plays[0]/tasks[0]", "site.yml/plays[0]/tasks[1]") in sources_targets

    def test_empty_graph(self) -> None:
        """Verify an empty graph returns no execution edges."""
        g = ContentGraph()
        assert g.execution_edges() == []

    def test_single_node(self) -> None:
        """Verify a graph with one node returns no execution edges."""
        g = ContentGraph()
        g.add_node(ContentNode(identity=NodeIdentity(path="x.yml", node_type=NodeType.PLAYBOOK)))
        assert g.execution_edges() == []

    def test_block_threading(self) -> None:
        """Verify execution threads through a block's last child before continuing."""
        g = ContentGraph()
        play = ContentNode(identity=NodeIdentity(path="p/plays[0]", node_type=NodeType.PLAY))
        block = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[0]", node_type=NodeType.BLOCK))
        bt0 = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[0]/block[0]", node_type=NodeType.TASK))
        bt1 = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[0]/block[1]", node_type=NodeType.TASK))
        after = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[1]", node_type=NodeType.TASK))
        for n in (play, block, bt0, bt1, after):
            g.add_node(n)
        g.add_edge("p/plays[0]", "p/plays[0]/tasks[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("p/plays[0]", "p/plays[0]/tasks[1]", EdgeType.CONTAINS, position=1)
        g.add_edge("p/plays[0]/tasks[0]", "p/plays[0]/tasks[0]/block[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("p/plays[0]/tasks[0]", "p/plays[0]/tasks[0]/block[1]", EdgeType.CONTAINS, position=1)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("p/plays[0]", "p/plays[0]/tasks[0]") in st
        assert ("p/plays[0]/tasks[0]", "p/plays[0]/tasks[0]/block[0]") in st
        assert ("p/plays[0]/tasks[0]/block[0]", "p/plays[0]/tasks[0]/block[1]") in st
        # Block's last child → next sibling (not block → next sibling)
        assert ("p/plays[0]/tasks[0]/block[1]", "p/plays[0]/tasks[1]") in st

    def test_include_inlining(self) -> None:
        """Verify include targets are threaded inline in the execution flow."""
        g = ContentGraph()
        play = ContentNode(identity=NodeIdentity(path="p/plays[0]", node_type=NodeType.PLAY))
        inc_task = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[0]", node_type=NodeType.TASK))
        target = ContentNode(identity=NodeIdentity(path="included.yml", node_type=NodeType.TASKFILE))
        after = ContentNode(identity=NodeIdentity(path="p/plays[0]/tasks[1]", node_type=NodeType.TASK))
        for n in (play, inc_task, target, after):
            g.add_node(n)
        g.add_edge("p/plays[0]", "p/plays[0]/tasks[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("p/plays[0]", "p/plays[0]/tasks[1]", EdgeType.CONTAINS, position=1)
        g.add_edge("p/plays[0]/tasks[0]", "included.yml", EdgeType.INCLUDE)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("p/plays[0]/tasks[0]", "included.yml") in st
        assert ("included.yml", "p/plays[0]/tasks[1]") in st

    def test_import_playbook_threaded_inline(self) -> None:
        """Verify import_playbook entries are threaded at their position among plays."""
        g = ContentGraph()
        pb = ContentNode(identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK))
        imported = ContentNode(identity=NodeIdentity(path="web.yml", node_type=NodeType.PLAYBOOK))
        play = ContentNode(identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY))
        for n in (pb, imported, play):
            g.add_node(n)
        g.add_edge("site.yml", "web.yml", EdgeType.IMPORT, position=0)
        g.add_edge("site.yml", "site.yml/plays[1]", EdgeType.CONTAINS, position=1)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("site.yml", "web.yml") in st
        assert ("web.yml", "site.yml/plays[1]") in st

    def test_import_playbook_only(self) -> None:
        """Verify a playbook with only import_playbook entries produces edges."""
        g = ContentGraph()
        pb = ContentNode(identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK))
        web = ContentNode(identity=NodeIdentity(path="web.yml", node_type=NodeType.PLAYBOOK))
        db = ContentNode(identity=NodeIdentity(path="db.yml", node_type=NodeType.PLAYBOOK))
        for n in (pb, web, db):
            g.add_node(n)
        g.add_edge("site.yml", "web.yml", EdgeType.IMPORT, position=0)
        g.add_edge("site.yml", "db.yml", EdgeType.IMPORT, position=1)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("site.yml", "web.yml") in st
        assert ("web.yml", "db.yml") in st

    def test_rescue_always_excluded_from_flow(self) -> None:
        """Verify rescue/always children are excluded from mainline execution flow."""
        g = ContentGraph()
        block = ContentNode(identity=NodeIdentity(path="b", node_type=NodeType.BLOCK))
        bt0 = ContentNode(identity=NodeIdentity(path="b/block[0]", node_type=NodeType.TASK))
        bt1 = ContentNode(identity=NodeIdentity(path="b/block[1]", node_type=NodeType.TASK))
        rt0 = ContentNode(identity=NodeIdentity(path="b/rescue[0]", node_type=NodeType.TASK))
        at0 = ContentNode(identity=NodeIdentity(path="b/always[0]", node_type=NodeType.TASK))
        for n in (block, bt0, bt1, rt0, at0):
            g.add_node(n)
        g.add_edge("b", "b/block[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("b", "b/block[1]", EdgeType.CONTAINS, position=1)
        g.add_edge("b", "b/rescue[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("b", "b/rescue[0]", EdgeType.RESCUE, position=0)
        g.add_edge("b", "b/always[0]", EdgeType.CONTAINS, position=0)
        g.add_edge("b", "b/always[0]", EdgeType.ALWAYS, position=0)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("b", "b/block[0]") in st
        assert ("b/block[0]", "b/block[1]") in st
        # Rescue/always must NOT appear in the mainline flow
        targets = [t for _, t in st]
        assert "b/rescue[0]" not in targets
        assert "b/always[0]" not in targets

    def test_edge_order_matches_position(self) -> None:
        """Verify execution edges follow position ordering, not insertion order."""
        g = ContentGraph()
        parent = ContentNode(identity=NodeIdentity(path="p", node_type=NodeType.PLAY))
        c0 = ContentNode(identity=NodeIdentity(path="p/t0", node_type=NodeType.TASK))
        c1 = ContentNode(identity=NodeIdentity(path="p/t1", node_type=NodeType.TASK))
        c2 = ContentNode(identity=NodeIdentity(path="p/t2", node_type=NodeType.TASK))
        for n in (parent, c0, c1, c2):
            g.add_node(n)
        # Add in reverse position order
        g.add_edge("p", "p/t2", EdgeType.CONTAINS, position=2)
        g.add_edge("p", "p/t0", EdgeType.CONTAINS, position=0)
        g.add_edge("p", "p/t1", EdgeType.CONTAINS, position=1)

        edges = g.execution_edges()
        st = [(e["source"], e["target"]) for e in edges]

        assert ("p", "p/t0") in st
        assert ("p/t0", "p/t1") in st
        assert ("p/t1", "p/t2") in st


class TestGraphReportToViolations:
    """Tests for ``graph_report_to_violations`` conversion."""

    def test_verdict_true_becomes_violation(self) -> None:
        """Verify results with verdict=True are included in violations."""
        from apme_engine.engine.models import RuleMetadata
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        node = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
        )
        from apme_engine.graph.rule_base import GraphRuleResult

        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id="site.yml/plays[0]/tasks[0]",
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="L042", severity="warning", scope="task"),
                            verdict=True,
                            detail={"message": "too complex"},
                            node_id="site.yml/plays[0]/tasks[0]",
                            file=("site.yml", 5),
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)
        assert len(violations) == 1
        assert violations[0]["rule_id"] == "L042"
        assert violations[0]["message"] == "too complex"
        assert violations[0]["file"] == "site.yml"
        assert violations[0]["line"] == 5
        assert violations[0]["source"] == "native"

    def test_verdict_false_excluded(self) -> None:
        """Verify results with verdict=False are excluded from violations."""
        from apme_engine.engine.models import RuleMetadata
        from apme_engine.graph.rule_base import GraphRuleResult
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        node = ContentNode(
            identity=NodeIdentity(path="t.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="t.yml",
        )
        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id="t.yml/plays[0]/tasks[0]",
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="L042", severity="warning"),
                            verdict=False,
                            node_id="t.yml/plays[0]/tasks[0]",
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)
        assert violations == []

    def test_empty_report(self) -> None:
        """Verify empty report produces empty violations."""
        from apme_engine.graph.scanner import GraphScanReport, graph_report_to_violations

        assert graph_report_to_violations(GraphScanReport()) == []

    def test_nested_violations_expanded(self) -> None:
        """Verify detail.violations list is expanded into separate ViolationDicts."""
        from apme_engine.engine.models import RuleMetadata
        from apme_engine.graph.rule_base import GraphRuleResult
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        node = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]", node_type=NodeType.PLAYBOOK),
            file_path="playbook.yml",
            line_start=1,
        )
        # Simulates L111 output: multiple inventory violations from one graph node
        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id="playbook.yml/plays[0]",
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="L111", severity="warning", scope="inventory"),
                            verdict=True,
                            detail={
                                "message": "Found 2 inventory group(s) with hyphens",
                                "violations": [
                                    {
                                        "file": "inventory.ini",
                                        "line": 1,
                                        "group_name": "web-servers",
                                        "message": "Group 'web-servers' contains hyphens",
                                    },
                                    {
                                        "file": "inventory.ini",
                                        "line": 5,
                                        "group_name": "db-servers",
                                        "message": "Group 'db-servers' contains hyphens",
                                    },
                                ],
                            },
                            node_id="playbook.yml/plays[0]",
                            file=("playbook.yml", 1),  # Parent node location
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)

        # Should expand to 2 separate violations, not 1
        assert len(violations) == 2

        # First violation
        assert violations[0]["rule_id"] == "L111"
        assert violations[0]["file"] == "inventory.ini"
        assert violations[0]["line"] == 1
        assert "web-servers" in str(violations[0]["message"])

        # Second violation
        assert violations[1]["rule_id"] == "L111"
        assert violations[1]["file"] == "inventory.ini"
        assert violations[1]["line"] == 5
        assert "db-servers" in str(violations[1]["message"])

    def test_audit_json_detail_keys_serialized(self) -> None:
        """Audit rule payloads (variables_used, variable_set) survive conversion."""
        import json

        from apme_engine.daemon.violation_convert import violation_dict_to_proto, violation_proto_to_dict
        from apme_engine.engine.models import RuleMetadata, YAMLValue
        from apme_engine.graph.rule_base import GraphRuleResult
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        variables_used: list[YAMLValue] = [
            cast(YAMLValue, {"name": "nginx_port", "source": "play", "task": "site.yml/plays[0]/tasks[0]"})
        ]
        variable_set: list[YAMLValue] = [cast(YAMLValue, {"name": "nginx_port", "value": "8080", "source": "play"})]
        node = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
        )
        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id="site.yml/plays[0]",
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="R402", severity="info", scope="play"),
                            verdict=True,
                            detail={
                                "message": "Play references 1 variable use(s) across tasks",
                                "variables_used": variables_used,
                            },
                            node_id="site.yml/plays[0]",
                            file=("site.yml", 1),
                        ),
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="R404", severity="info", scope="task"),
                            verdict=True,
                            detail={
                                "message": "Task has 1 variable(s) in scope",
                                "variable_set": variable_set,
                            },
                            node_id="site.yml/plays[0]/tasks[0]",
                            file=("site.yml", 5),
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)
        assert len(violations) == 2
        r402 = next(v for v in violations if v["rule_id"] == "R402")
        r404 = next(v for v in violations if v["rule_id"] == "R404")
        assert json.loads(str(r402["variables_used"])) == variables_used
        expected_variable_set = [
            {"name": "nginx_port", "value": "[REDACTED]", "source": "play"},
        ]
        assert json.loads(str(r404["variable_set"])) == expected_variable_set

        proto = violation_dict_to_proto(r402)
        assert json.loads(proto.metadata["variables_used"]) == variables_used
        roundtrip = violation_proto_to_dict(proto)
        assert isinstance(roundtrip["variables_used"], list)
        assert roundtrip["variables_used"] == variables_used

    def test_nested_violations_all_invalid_falls_back_to_parent(self) -> None:
        """All-invalid nested violations preserve the parent violation path."""
        from apme_engine.engine.models import RuleMetadata
        from apme_engine.graph.rule_base import GraphRuleResult
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        node = ContentNode(
            identity=NodeIdentity(path="playbook.yml/plays[0]", node_type=NodeType.PLAYBOOK),
            file_path="playbook.yml",
            line_start=1,
        )
        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id="playbook.yml/plays[0]",
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="L111", severity="warning", scope="inventory"),
                            verdict=True,
                            detail={
                                "message": "Parent inventory violation",
                                "violations": ["invalid"],
                            },
                            node_id="playbook.yml/plays[0]",
                            file=("playbook.yml", 1),
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)

        assert len(violations) == 1
        assert violations[0]["message"] == "Parent inventory violation"
        assert violations[0]["file"] == "playbook.yml"
        assert violations[0]["line"] == 1

    def test_audit_json_skips_non_serializable_values(self) -> None:
        """Non-serializable audit metadata scalars are redacted before conversion."""
        import json

        class _NotSerializable:
            def __str__(self) -> str:
                msg = "cannot serialize"
                raise TypeError(msg)

        from apme_engine.engine.models import RuleMetadata, YAMLDict
        from apme_engine.graph.rule_base import GraphRuleResult
        from apme_engine.graph.scanner import (
            GraphNodeResult,
            GraphScanReport,
            graph_report_to_violations,
        )

        node = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
        )
        bad_value: object = _NotSerializable()
        report = GraphScanReport(
            node_results=[
                GraphNodeResult(
                    node_id=node.node_id,
                    node=node,
                    rule_results=[
                        GraphRuleResult(
                            rule=RuleMetadata(rule_id="R404", severity="info", scope="task"),
                            verdict=True,
                            detail=cast(
                                YAMLDict,
                                {
                                    "message": "Task has 1 variable(s) in scope",
                                    "variable_set": [
                                        {"name": "bad", "value": bad_value, "source": "play"},
                                    ],
                                },
                            ),
                            node_id=node.node_id,
                            file=("site.yml", 5),
                        ),
                    ],
                ),
            ],
        )
        violations = graph_report_to_violations(report)
        assert len(violations) == 1
        parsed = json.loads(str(violations[0]["variable_set"]))
        assert parsed[0]["value"] == "[REDACTED]"
