"""Tests for graph_opa_payload (ADR-044 Phase 1)."""

from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.graph_opa_payload import (
    OpaPayloadSerializationError,
    build_hierarchy_from_graph,
    content_node_to_opa_dict,
)
from apme_engine.engine.model_loader import load_playbook, load_task
from apme_engine.engine.models import ObjectList
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeType,
)
from apme_engine.graph.types import YAMLDict, YAMLValue


def _make_minimal_graph() -> ContentGraph:
    """Build a small graph: playbook -> play -> 2 tasks.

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
        line_start=1,
        line_end=25,
        name="Install web",
        become={"become": True, "become_user": "root"},
    )
    g.add_node(play)
    g.add_edge("site.yml", "site.yml/plays[0]", EdgeType.CONTAINS)

    task = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
        file_path="site.yml",
        line_start=5,
        line_end=10,
        name="Install nginx",
        module="ansible.builtin.package",
        module_options={"name": "nginx", "state": "present"},
        options={"when": "ansible_os_family == 'Debian'"},
    )
    g.add_node(task)
    g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)

    return g


def _defaults_node(graph: ContentGraph, name: str, node_type: NodeType, defaults: YAMLValue = None) -> ContentNode:
    """Add a scope node for defaults transport tests.

    Args:
        graph: Graph to extend.
        name: Stable node ID.
        node_type: Scope or task type.
        defaults: Raw local defaults layer, if supplied.

    Returns:
        The added node.
    """
    node = ContentNode(
        identity=NodeIdentity(path=name, node_type=node_type),
        module="ansible.builtin.file" if node_type in {NodeType.TASK, NodeType.HANDLER} else "",
        options={"module_defaults": defaults} if defaults is not None else {},
    )
    graph.add_node(node)
    return node


class TestContentNodeToOpaDict:
    """Tests for ``content_node_to_opa_dict``."""

    def test_legacy_file_state_matches_on_initial_scan_and_rescan(self) -> None:
        """Quoted inline arguments reach the detector after both parses."""
        args = "path=\"/tmp/state=directory\" state='absent' mode='0777'"
        yaml = f"- ansible.builtin.file: {args}\n"
        task = load_task(path="tasks.yml", index=0, task_block_dict={"ansible.builtin.file": args}, yaml_lines=yaml)
        assert isinstance(task.module_options, dict)
        node = ContentNode(
            identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.TASK),
            module=task.module,
            module_options=task.module_options,
            options={"args": {"state": "directory"}},
        )
        initial = content_node_to_opa_dict(node)["module_options"]
        assert isinstance(initial, dict)
        assert initial["state"] == "absent"

        assert node.update_from_yaml(f"- name: Remove an entry\n  ansible.builtin.file: {args}\n")
        assert node.module_options == task.module_options
        assert node.module_options["mode"] == "0777"
        rescanned = content_node_to_opa_dict(node)["module_options"]
        assert isinstance(rescanned, dict)
        assert rescanned["state"] == "absent"

    def test_local_file_action_refreshes_state(self) -> None:
        """Changing local_action from absent to touch refreshes the scan arguments."""
        node = ContentNode(identity=NodeIdentity(path="tasks.yml/tasks[0]", node_type=NodeType.TASK))
        assert node.update_from_yaml("- local_action: ansible.builtin.file path=/tmp/example state=absent\n")
        assert node.module_options["state"] == "absent"
        assert node.update_from_yaml(
            "- local_action:\n    module: ansible.builtin.file\n    path: /tmp/example\n    state: touch\n"
        )
        options = content_node_to_opa_dict(node)["module_options"]
        assert isinstance(options, dict)
        assert options == {"path": "/tmp/example", "state": "touch"}
        assert node.update_from_yaml("- local_action: {module: ansible.builtin.copy, src: a, dest: b}\n")
        assert node.module == "ansible.builtin.copy"
        assert node.module_options == {"src": "a", "dest": "b"}

    def test_playcall_shape(self) -> None:
        """Verify playcall nodes map to the expected OPA dict shape."""
        g = _make_minimal_graph()
        play = g.get_node("site.yml/plays[0]")
        assert play is not None
        d = content_node_to_opa_dict(play)

        assert d["type"] == "playcall"
        assert d["name"] == "Install web"
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["become"] is True
        line = d["line"]
        assert line == [1, 25]

    def test_taskcall_shape(self) -> None:
        """Verify taskcall nodes map to the expected OPA dict shape."""
        g = _make_minimal_graph()
        task = g.get_node("site.yml/plays[0]/tasks[0]")
        assert task is not None
        d = content_node_to_opa_dict(task)

        assert d["type"] == "taskcall"
        assert d["module"] == "ansible.builtin.package"
        assert d["original_module"] == "ansible.builtin.package"
        assert d["name"] == "Install nginx"
        mo = d["module_options"]
        assert isinstance(mo, dict)
        assert mo["name"] == "nginx"
        topts = d["options"]
        assert isinstance(topts, dict)
        assert topts["when"] == "ansible_os_family == 'Debian'"

    def test_loop_and_with_options_forwarded(self) -> None:
        """Verify loop and with_* options are forwarded to OPA dict."""
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=1,
            line_end=5,
            module="ansible.builtin.set_fact",
            module_options={"result": "{{ items }}"},
            options={
                "loop": "{{ all_services }}",
                "when": "item.state == 'running'",
                "with_custom_lookup": "{{ data }}",
                "internal_ansible_field": "should_be_excluded",
            },
        )
        d = content_node_to_opa_dict(task)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["loop"] == "{{ all_services }}"
        assert opts["when"] == "item.state == 'running'"
        assert opts["with_custom_lookup"] == "{{ data }}"
        assert "internal_ansible_field" not in opts

    def test_key_is_node_id(self) -> None:
        """Verify 'key' in OPA dict is always node_id (not ari_key)."""
        g = _make_minimal_graph()

        play = g.get_node("site.yml/plays[0]")
        assert play is not None
        d = content_node_to_opa_dict(play)
        assert d["key"] == "site.yml/plays[0]"

        task = g.get_node("site.yml/plays[0]/tasks[0]")
        assert task is not None
        d = content_node_to_opa_dict(task)
        assert d["key"] == "site.yml/plays[0]/tasks[0]"

    def test_hierarchy_root_key_is_node_id(self) -> None:
        """Verify hierarchy root_key uses node_id."""
        g = _make_minimal_graph()
        payload = build_hierarchy_from_graph(g, scan_type="playbook", scan_name="site")
        hierarchy = payload["hierarchy"]
        assert isinstance(hierarchy, list) and len(hierarchy) > 0
        tree = hierarchy[0]
        assert isinstance(tree, dict)
        assert tree["root_key"] == "site.yml"

    def test_playcall_become_options_from_authored_options(self) -> None:
        """Verify authored become/become_user values reach OPA options (L018)."""
        become_user_only = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=2,
            line_end=10,
            name="User without escalation",
            options={"become_user": "nobody"},
            become={"enabled": False, "become": "", "user": "", "method": "", "flags": ""},
        )
        opts = content_node_to_opa_dict(become_user_only)["options"]
        assert isinstance(opts, dict)
        assert opts == {"become_user": "nobody"}

        explicit_false = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[1]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=12,
            line_end=20,
            name="Explicitly disabled escalation",
            options={"become": False, "become_user": "nobody"},
        )
        opts = content_node_to_opa_dict(explicit_false)["options"]
        assert isinstance(opts, dict)
        assert opts == {"become": False, "become_user": "nobody"}

        enabled = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[2]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=22,
            line_end=30,
            name="Enabled escalation",
            options={"become": True, "become_user": "nobody"},
        )
        opts = content_node_to_opa_dict(enabled)["options"]
        assert isinstance(opts, dict)
        assert opts == {"become": True, "become_user": "nobody"}

    def test_playcall_without_become_omits_become_option(self) -> None:
        """Verify a normalized empty BecomeInfo does not inject a phantom become option."""
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=2,
            line_end=10,
            name="Plain play",
            options={"hosts": "all"},
            become={"enabled": False, "become": "", "user": "", "method": "", "flags": ""},
        )
        opts = content_node_to_opa_dict(play)["options"]
        assert isinstance(opts, dict)
        assert "become" not in opts
        assert "become_user" not in opts

    def test_playcall_become_options_from_loaded_playbook(self, tmp_path: Path) -> None:
        """Verify play become options survive the loader-to-hierarchy path (L018).

        Args:
            tmp_path: Pytest temporary directory used to write the playbook.
        """
        playbook = tmp_path / "playbook.yml"
        playbook.write_text(
            textwrap.dedent(
                """\
                ---
                - name: Select a become user without escalation
                  hosts: all
                  become_user: nobody
                  tasks: []
                - name: Select a user with escalation
                  hosts: all
                  become: true
                  become_user: nobody
                  tasks: []
                - name: Disable escalation while selecting a user
                  hosts: all
                  become: false
                  become_user: nobody
                  tasks: []
                """
            )
        )
        pb = load_playbook(path=str(playbook))
        graph = GraphBuilder(
            {"definitions": {"playbooks": ObjectList(items=[pb])}, "mappings": None},
            {},
        ).build()
        payload = build_hierarchy_from_graph(graph, scan_type="playbook", scan_name="playbook.yml")

        hierarchy = payload["hierarchy"]
        assert isinstance(hierarchy, list)
        play_options: list[YAMLDict] = []
        for tree in hierarchy:
            assert isinstance(tree, dict)
            nodes = tree["nodes"]
            assert isinstance(nodes, list)
            for node in nodes:
                assert isinstance(node, dict)
                if node["type"] == "playcall":
                    opts = node["options"]
                    assert isinstance(opts, dict)
                    play_options.append(opts)

        assert len(play_options) == 3
        assert play_options[0]["become_user"] == "nobody"
        assert "become" not in play_options[0]
        assert play_options[1]["become"] is True
        assert play_options[2]["become"] is False

    def test_playcall_connection_and_strategy(self) -> None:
        """Verify play-level connection and strategy pass through to OPA options (M018, M025)."""
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            line_end=20,
            name="Web play",
            options={"connection": "paramiko_ssh", "strategy": "free"},
        )
        d = content_node_to_opa_dict(play)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["connection"] == "paramiko_ssh"
        assert opts["strategy"] == "free"

    def test_playcall_vars(self) -> None:
        """Verify play-level variables are serialized under options.vars (M018)."""
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            line_end=20,
            name="Web play",
            variables={"ansible_connection": "paramiko_ssh", "http_port": 8080},
        )
        d = content_node_to_opa_dict(play)
        opts = d["options"]
        assert isinstance(opts, dict)
        play_vars = opts["vars"]
        assert isinstance(play_vars, dict)
        assert play_vars["ansible_connection"] == "paramiko_ssh"
        assert play_vars["http_port"] == 8080

    def test_taskcall_vars_option(self) -> None:
        """Verify task-level vars pass through to OPA options (M018)."""
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            line_end=10,
            module="ansible.builtin.debug",
            module_options={"msg": "hi"},
            options={"vars": {"ansible_connection": "paramiko_ssh"}},
        )
        d = content_node_to_opa_dict(task)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["vars"] == {"ansible_connection": "paramiko_ssh"}

    def test_playcall_has_roles_has_tasks(self) -> None:
        """Verify has_roles/has_tasks flags are injected for plays with children (L066)."""
        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        g.add_node(pb)

        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            line_end=30,
            name="Full play",
        )
        g.add_node(play)
        g.add_edge("site.yml", "site.yml/plays[0]", EdgeType.CONTAINS)

        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            line_end=15,
            module="ansible.builtin.debug",
        )
        g.add_node(task)
        g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)

        role = ContentNode(
            identity=NodeIdentity(path="roles/myrole", node_type=NodeType.ROLE),
            file_path="roles/myrole",
        )
        g.add_node(role)
        g.add_edge("site.yml/plays[0]", "roles/myrole", EdgeType.DEPENDENCY)

        d = content_node_to_opa_dict(play, graph=g)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["roles"] is True
        assert opts["tasks"] is True

    def test_playcall_handlers_do_not_set_tasks(self) -> None:
        """Verify HANDLER children do not set opts['tasks'] (L066 false-positive guard)."""
        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        g.add_node(pb)

        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            line_end=30,
            name="Roles-only play",
        )
        g.add_node(play)
        g.add_edge("site.yml", "site.yml/plays[0]", EdgeType.CONTAINS)

        role = ContentNode(
            identity=NodeIdentity(path="roles/myrole", node_type=NodeType.ROLE),
            file_path="roles/myrole",
        )
        g.add_node(role)
        g.add_edge("site.yml/plays[0]", "roles/myrole", EdgeType.DEPENDENCY)

        handler = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/handlers[0]", node_type=NodeType.HANDLER),
            file_path="site.yml",
            line_start=20,
            line_end=25,
            module="ansible.builtin.service",
        )
        g.add_node(handler)
        g.add_edge("site.yml/plays[0]", "site.yml/plays[0]/handlers[0]", EdgeType.CONTAINS)

        d = content_node_to_opa_dict(play, graph=g)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert opts["roles"] is True
        assert "tasks" not in opts, "handlers must not set tasks flag"

    def test_playcall_no_roles_no_tasks_flags(self) -> None:
        """Verify roles/tasks absent when play has no children."""
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            line_start=1,
            line_end=5,
            name="Empty play",
        )
        g = ContentGraph()
        g.add_node(play)
        d = content_node_to_opa_dict(play, graph=g)
        opts = d["options"]
        assert isinstance(opts, dict)
        assert "roles" not in opts
        assert "tasks" not in opts

    def test_blockcall_type(self) -> None:
        """Verify BLOCK nodes serialize as 'blockcall' type (L063)."""
        block = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/block[0]", node_type=NodeType.BLOCK),
            file_path="site.yml",
            line_start=5,
            line_end=15,
            name="Security block",
        )
        d = content_node_to_opa_dict(block)
        assert d["type"] == "blockcall"
        assert d["name"] == "Security block"

    def test_raw_params_alias(self) -> None:
        """Verify _raw is aliased to _raw_params for meta tasks (L064)."""
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            line_end=10,
            module="ansible.builtin.meta",
            module_options={"_raw": "flush_handlers"},
        )
        d = content_node_to_opa_dict(task)
        mo = d["module_options"]
        assert isinstance(mo, dict)
        assert mo["_raw"] == "flush_handlers"
        assert mo["_raw_params"] == "flush_handlers"
        assert mo["cmd"] == "flush_handlers"

    def test_raw_params_end_play(self) -> None:
        """Verify _raw_params alias works for end_play (L064 violation target)."""
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            line_end=10,
            module="ansible.builtin.meta",
            module_options={"_raw": "end_play"},
        )
        d = content_node_to_opa_dict(task)
        mo = d["module_options"]
        assert isinstance(mo, dict)
        assert mo["_raw_params"] == "end_play"
        assert mo["cmd"] == "end_play"

    def test_raw_params_preserves_existing(self) -> None:
        """Verify _raw_params is not overwritten when already present."""
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            line_end=10,
            module="ansible.builtin.meta",
            module_options={"_raw": "flush_handlers", "_raw_params": "existing_value"},
        )
        d = content_node_to_opa_dict(task)
        mo = d["module_options"]
        assert isinstance(mo, dict)
        assert mo["_raw_params"] == "existing_value"

    def test_vars_file_returns_empty(self) -> None:
        """Verify VARS_FILE nodes yield an empty dict."""
        node = ContentNode(
            identity=NodeIdentity(path="vars/main.yml", node_type=NodeType.VARS_FILE),
        )
        d = content_node_to_opa_dict(node)
        assert d == {}


class TestBuildHierarchyFromGraph:
    """Tests for ``build_hierarchy_from_graph``."""

    def test_basic_structure(self) -> None:
        """Verify scan payload includes hierarchy, collection_set, and metadata."""
        g = _make_minimal_graph()
        payload = build_hierarchy_from_graph(
            g,
            scan_type="playbook",
            scan_name="site.yml",
            scan_id="test-scan-001",
        )

        assert payload["scan_id"] == "test-scan-001"
        hierarchy = payload["hierarchy"]
        assert isinstance(hierarchy, list)
        assert len(hierarchy) >= 1
        collection_set = payload["collection_set"]
        assert isinstance(collection_set, list)
        meta = payload["metadata"]
        assert isinstance(meta, dict)
        assert meta["type"] == "playbook"

    def test_nodes_in_hierarchy(self) -> None:
        """Verify playbook, play, and task node types appear in the tree."""
        g = _make_minimal_graph()
        payload = build_hierarchy_from_graph(g, scan_type="playbook", scan_name="site")

        hierarchy = payload["hierarchy"]
        assert isinstance(hierarchy, list)
        tree = hierarchy[0]
        assert isinstance(tree, dict)
        assert tree["root_type"] == "playbook"
        nodes = tree["nodes"]
        assert isinstance(nodes, list)
        types: list[str] = []
        for n in nodes:
            assert isinstance(n, dict)
            t = n.get("type")
            assert isinstance(t, str)
            types.append(t)
        assert "playbookcall" in types
        assert "playcall" in types
        assert "taskcall" in types

    def test_empty_graph(self) -> None:
        """Verify an empty graph produces empty hierarchy and collection_set."""
        g = ContentGraph()
        payload = build_hierarchy_from_graph(g, scan_type="role", scan_name="test")
        assert payload["hierarchy"] == []
        assert payload["collection_set"] == []

    def test_collection_extraction(self) -> None:
        """Verify collection_set includes namespaces from task modules."""
        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
        )
        g.add_node(pb)
        task = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            module="community.general.timezone",
        )
        g.add_node(task)
        g.add_edge("site.yml", "site.yml/plays[0]/tasks[0]", EdgeType.CONTAINS)

        payload = build_hierarchy_from_graph(g, scan_type="playbook", scan_name="site")
        cs = payload["collection_set"]
        assert isinstance(cs, list)
        assert "community.general" in cs


class TestStandaloneTaskfileHierarchy:
    """OPA receives standalone task files without duplicating included content."""

    def test_standalone_taskfile_is_policy_root(self) -> None:
        """An unreferenced task file exposes its tasks to OPA rules."""
        graph = ContentGraph()
        taskfile = ContentNode(identity=NodeIdentity(path="tasks/main.yml", node_type=NodeType.TASKFILE))
        task = ContentNode(
            identity=NodeIdentity(path="tasks/main.yml/tasks[0]", node_type=NodeType.TASK), name="lowercase"
        )
        graph.add_node(taskfile)
        graph.add_node(task)
        graph.add_edge(taskfile.node_id, task.node_id, EdgeType.CONTAINS)
        payload = build_hierarchy_from_graph(graph, "taskfile", "tasks/main.yml")
        hierarchy = payload["hierarchy"]
        assert isinstance(hierarchy, list) and len(hierarchy) == 1
        tree = hierarchy[0]
        assert isinstance(tree, dict)
        assert tree["root_key"] == taskfile.node_id
        nodes = tree["nodes"]
        assert isinstance(nodes, list)
        assert any(isinstance(node, dict) and node.get("name") == "lowercase" for node in nodes)

    def test_included_taskfile_is_not_an_additional_root(self) -> None:
        """Tasks reached through a playbook are not evaluated twice."""
        for edge_type in (EdgeType.CONTAINS, EdgeType.IMPORT, EdgeType.INCLUDE):
            graph = _make_minimal_graph()
            taskfile = ContentNode(identity=NodeIdentity(path="tasks/included.yml", node_type=NodeType.TASKFILE))
            graph.add_node(taskfile)
            graph.add_edge("site.yml/plays[0]/tasks[0]", taskfile.node_id, edge_type)
            hierarchy = build_hierarchy_from_graph(graph, "playbook", "site.yml")["hierarchy"]
            assert isinstance(hierarchy, list) and len(hierarchy) == 1


def test_defaults_contexts_preserve_order_resets_and_authored_arguments() -> None:
    """Transport raw play, nested block, and task layers without merging args."""
    graph = ContentGraph()
    layers: list[YAMLValue] = [
        {"ansible.builtin.file": {"owner": "root", "mode": "0755"}},
        [{"group/example.testing.files": {"mode": "0644"}}, {"ansible.builtin.file": {"group": "{{ group }}"}}],
        {"ansible.builtin.file": {}},
        {},
    ]
    scopes = [
        _defaults_node(graph, "play", NodeType.PLAY, layers[0]),
        _defaults_node(graph, "outer", NodeType.BLOCK, layers[1]),
        _defaults_node(graph, "inner", NodeType.BLOCK, layers[2]),
        _defaults_node(graph, "task", NodeType.TASK, layers[3]),
    ]
    for parent, child in zip(scopes, scopes[1:], strict=False):
        graph.add_edge(parent.node_id, child.node_id, EdgeType.CONTAINS)
    task = scopes[-1]
    task.module_options = {"path": "/tmp/example"}
    before_options = dict(task.options)
    payload = content_node_to_opa_dict(task, graph)
    assert payload["module_defaults_contexts"] == [layers]
    assert "module_defaults_incomplete" not in payload
    assert payload["module_options"] == {"path": "/tmp/example"}
    assert task.module_options == {"path": "/tmp/example"}
    assert task.options == before_options
    restored = ContentGraph.from_dict(graph.to_dict(slim=True))
    restored_task = restored.get_node(task.node_id)
    assert restored_task is not None
    assert content_node_to_opa_dict(restored_task, restored) == payload


@pytest.mark.parametrize("edge_type", [EdgeType.INCLUDE, EdgeType.IMPORT])  # type: ignore[untyped-decorator]
def test_defaults_contexts_keep_shared_file_invocations_separate(edge_type: EdgeType) -> None:
    """Two calls in one play retain alternatives, including a no-defaults path.

    Args:
        edge_type: Static import or dynamic include relationship.
    """
    graph = ContentGraph()
    play = _defaults_node(graph, "play", NodeType.PLAY)
    shared = _defaults_node(graph, "shared.yml", NodeType.TASKFILE)
    task = _defaults_node(graph, "shared.yml/task", NodeType.TASK)
    first = _defaults_node(graph, "first", NodeType.TASK, {"ansible.builtin.file": {"owner": "first"}})
    second = _defaults_node(graph, "second", NodeType.TASK)
    for caller in (first, second):
        graph.add_edge(play.node_id, caller.node_id, EdgeType.CONTAINS)
        graph.add_edge(caller.node_id, shared.node_id, edge_type)
    graph.add_edge(shared.node_id, task.node_id, EdgeType.CONTAINS)
    assert content_node_to_opa_dict(task, graph)["module_defaults_contexts"] == [
        [{"ansible.builtin.file": {"owner": "first"}}],
        [],
    ]


@pytest.mark.parametrize("module", ["include_tasks", "ansible.builtin.include_role", "ansible.legacy.include_tasks"])  # type: ignore[untyped-decorator]
def test_include_apply_defaults_form_a_descendant_only_block_layer(module: str) -> None:
    """Applied defaults sit after the caller and before the included local scopes.

    Args:
        module: Include module spelling whose apply mapping is serialized.
    """
    graph = ContentGraph()
    play_defaults: YAMLDict = {"file": {"owner": "root"}}
    include_defaults: YAMLDict = {"file": {"group": "caller"}}
    applied: YAMLValue = [{"group/example.testing.files": {"mode": "0644"}}, {"file": {}}]
    task_defaults: YAMLDict = {"file": {"owner": "local"}}
    play = _defaults_node(graph, "play", NodeType.PLAY, play_defaults)
    caller = _defaults_node(graph, "caller", NodeType.TASK, include_defaults)
    caller.module = module
    caller.options["args"] = {"apply": {"module_defaults": applied}}
    target_type = NodeType.ROLE if module.endswith("include_role") else NodeType.TASKFILE
    target = _defaults_node(graph, "target", target_type)
    task = _defaults_node(graph, "task", NodeType.TASK, task_defaults)
    graph.add_edge(play.node_id, caller.node_id, EdgeType.CONTAINS)
    graph.add_edge(caller.node_id, target.node_id, EdgeType.INCLUDE)
    graph.add_edge(target.node_id, task.node_id, EdgeType.CONTAINS)
    assert content_node_to_opa_dict(caller, graph)["module_defaults_contexts"] == [[play_defaults, include_defaults]]
    payload = content_node_to_opa_dict(task, graph)
    assert payload["module_defaults_contexts"] == [[play_defaults, include_defaults, applied, task_defaults]]
    assert "module_defaults_incomplete" not in payload
    assert caller.options["args"] == {"apply": {"module_defaults": applied}}


def test_shared_include_apply_defaults_do_not_leak_between_invocations() -> None:
    """The same task file called twice keeps distinct applied block defaults."""
    graph = ContentGraph()
    target = _defaults_node(graph, "target", NodeType.TASKFILE)
    task = _defaults_node(graph, "task", NodeType.TASK)
    graph.add_edge(target.node_id, task.node_id, EdgeType.CONTAINS)
    for name in ("first", "second"):
        caller = _defaults_node(graph, name, NodeType.TASK)
        caller.module = "ansible.builtin.include_tasks"
        caller.module_options = {"file": "target", "apply": {"module_defaults": {"file": {"owner": name}}}}
        graph.add_edge(caller.node_id, target.node_id, EdgeType.INCLUDE)
    assert content_node_to_opa_dict(task, graph)["module_defaults_contexts"] == [
        [{"file": {"owner": "first"}}],
        [{"file": {"owner": "second"}}],
    ]


@pytest.mark.parametrize("apply", ["{{ applied_attributes }}", None])  # type: ignore[untyped-decorator]
def test_unavailable_apply_marks_descendants_incomplete(apply: YAMLValue) -> None:
    """Unknown apply data cannot silently produce false missing-argument findings.

    Args:
        apply: Apply mapping that cannot be inspected statically.
    """
    graph = ContentGraph()
    caller = _defaults_node(graph, "caller", NodeType.TASK)
    caller.module = "ansible.builtin.include_role"
    caller.module_options = {"apply": apply}
    role = _defaults_node(graph, "role", NodeType.ROLE)
    task = _defaults_node(graph, "task", NodeType.TASK)
    graph.add_edge(caller.node_id, role.node_id, EdgeType.INCLUDE)
    graph.add_edge(role.node_id, task.node_id, EdgeType.CONTAINS)
    assert content_node_to_opa_dict(task, graph)["module_defaults_incomplete"] is True
    assert "module_defaults_incomplete" not in content_node_to_opa_dict(caller, graph)


def test_include_templated_args_mark_unknown_applied_defaults_incomplete() -> None:
    """Templated include args could supply apply and require explicit coverage."""
    graph = ContentGraph()
    caller = _defaults_node(graph, "caller", NodeType.TASK)
    caller.module = "include_tasks"
    caller.options["args"] = "{{ include_arguments }}"
    task = _defaults_node(graph, "task", NodeType.TASK)
    graph.add_edge(caller.node_id, task.node_id, EdgeType.INCLUDE)
    assert content_node_to_opa_dict(task, graph)["module_defaults_incomplete"] is True


@pytest.mark.parametrize("edge_type", [EdgeType.DEPENDENCY, EdgeType.INCLUDE, EdgeType.IMPORT])  # type: ignore[untyped-decorator]
def test_defaults_contexts_follow_roles_across_plays(edge_type: EdgeType) -> None:
    """Role and dependent-role tasks keep each play's inherited defaults.

    Args:
        edge_type: Static role, included role, or imported role relationship.
    """
    graph = ContentGraph()
    role = _defaults_node(graph, "role", NodeType.ROLE)
    dependency = _defaults_node(graph, "dependency", NodeType.ROLE)
    handler = _defaults_node(graph, "handler", NodeType.HANDLER)
    graph.add_edge(role.node_id, dependency.node_id, EdgeType.DEPENDENCY)
    graph.add_edge(dependency.node_id, handler.node_id, EdgeType.CONTAINS)
    for name in ("first", "second"):
        play = _defaults_node(graph, name, NodeType.PLAY, {"ansible.builtin.file": {"owner": name}})
        if edge_type == EdgeType.DEPENDENCY:
            graph.add_edge(play.node_id, role.node_id, edge_type)
        else:
            caller = _defaults_node(graph, name + "/caller", NodeType.TASK)
            graph.add_edge(play.node_id, caller.node_id, EdgeType.CONTAINS)
            graph.add_edge(caller.node_id, role.node_id, edge_type)
    assert content_node_to_opa_dict(handler, graph)["module_defaults_contexts"] == [
        [{"ansible.builtin.file": {"owner": "first"}}],
        [{"ansible.builtin.file": {"owner": "second"}}],
    ]


def test_defaults_contexts_ignore_nonpositional_edges_and_duplicate_section_edges() -> None:
    """Notifications and data flow cannot inject layers or create false cycles."""
    graph = ContentGraph()
    block = _defaults_node(graph, "block", NodeType.BLOCK, {"file": {"owner": "block"}})
    task = _defaults_node(graph, "task", NodeType.TASK)
    unrelated = _defaults_node(graph, "unrelated", NodeType.TASK, {"file": {"owner": "unrelated"}})
    graph.add_edge(block.node_id, task.node_id, EdgeType.CONTAINS)
    graph.add_edge(block.node_id, task.node_id, EdgeType.RESCUE)
    graph.add_edge(block.node_id, task.node_id, EdgeType.ALWAYS)
    for edge_type in (EdgeType.NOTIFY, EdgeType.DATA_FLOW, EdgeType.INVOKES, EdgeType.DEPENDENCY):
        graph.add_edge(unrelated.node_id, task.node_id, edge_type)
        graph.add_edge(task.node_id, unrelated.node_id, edge_type)
    payload = content_node_to_opa_dict(task, graph)
    assert payload["module_defaults_contexts"] == [[{"file": {"owner": "block"}}]]
    assert "module_defaults_incomplete" not in payload


@pytest.mark.parametrize("count", [64, 65])  # type: ignore[untyped-decorator]
def test_defaults_context_cap_propagates_incompleteness(count: int) -> None:
    """Only distinct contexts consume the budget and truncation reaches children.

    Args:
        count: Number of distinct inherited defaults alternatives.
    """
    graph = ContentGraph()
    shared = _defaults_node(graph, "shared", NodeType.TASKFILE)
    task = _defaults_node(graph, "task", NodeType.TASK, {"file": {}})
    graph.add_edge(shared.node_id, task.node_id, EdgeType.CONTAINS)
    for index in range(count):
        parent = _defaults_node(graph, f"parent-{index:02}", NodeType.PLAY, {"file": {"owner": index}})
        graph.add_edge(parent.node_id, shared.node_id, EdgeType.INCLUDE)
    # Duplicate positional paths do not use additional context capacity.
    graph.add_edge("parent-00", shared.node_id, EdgeType.IMPORT)
    payload = content_node_to_opa_dict(task, graph)
    contexts = payload["module_defaults_contexts"]
    assert isinstance(contexts, list) and len(contexts) == 64
    assert payload.get("module_defaults_incomplete", False) is (count > 64)
    assert all(isinstance(context, list) and context[-1] == {"file": {}} for context in contexts)


def test_defaults_context_identity_retains_group_mapping_order() -> None:
    """Equal mappings with different group order remain distinct raw contexts."""
    graph = ContentGraph()
    task = _defaults_node(graph, "task", NodeType.TASK)
    groups: YAMLDict = {
        "group/example.testing.first": {"mode": "0644"},
        "group/example.testing.second": {"mode": "0755"},
    }
    for name, defaults in (("first", groups), ("second", dict(reversed(list(groups.items()))))):
        parent = _defaults_node(graph, name, NodeType.PLAY, defaults)
        graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    contexts = content_node_to_opa_dict(task, graph)["module_defaults_contexts"]
    assert isinstance(contexts, list) and len(contexts) == 2
    for context, expected in zip(contexts, (list(groups), list(reversed(groups))), strict=True):
        assert isinstance(context, list) and isinstance(context[0], dict)
        assert list(context[0]) == expected


def test_defaults_contexts_deduplicate_equivalent_invocations_before_capping() -> None:
    """Many calls with identical raw layers stay complete and use one context."""
    graph = ContentGraph()
    task = _defaults_node(graph, "task", NodeType.TASK)
    for index in range(100):
        parent = _defaults_node(graph, f"parent-{index:03}", NodeType.PLAY, {"file": {"owner": "same"}})
        graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    payload = content_node_to_opa_dict(task, graph)
    assert payload["module_defaults_contexts"] == [[{"file": {"owner": "same"}}]]
    assert "module_defaults_incomplete" not in payload


def test_defaults_context_cycles_are_incomplete_and_standalone_keeps_local_layer() -> None:
    """Cycles cannot fabricate complete ancestry; standalone tasks retain local data."""
    graph = ContentGraph()
    task = _defaults_node(graph, "task", NodeType.TASK, [{"file": {"mode": "0644"}}, {"file": {}}])
    parent = _defaults_node(graph, "parent", NodeType.BLOCK)
    graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    graph.add_edge(task.node_id, parent.node_id, EdgeType.INCLUDE)
    payload = content_node_to_opa_dict(task, graph)
    assert payload["module_defaults_contexts"] == []
    assert payload["module_defaults_incomplete"] is True
    assert "module_defaults_inactive" not in payload
    assert content_node_to_opa_dict(task)["module_defaults_contexts"] == [[task.options["module_defaults"]]]


@pytest.mark.parametrize("depth", [256, 257])  # type: ignore[untyped-decorator]
def test_defaults_layer_depth_is_bounded_before_path_copying(depth: int) -> None:
    """Deep positional paths cannot accumulate unbounded layer tuples.

    Args:
        depth: Number of raw defaults layers along the positional path.
    """
    graph = ContentGraph()
    parent = None
    for index in range(depth):
        block = _defaults_node(graph, f"block-{index}", NodeType.BLOCK, {"file": {"owner": "root"}})
        if parent is not None:
            graph.add_edge(parent.node_id, block.node_id, EdgeType.CONTAINS)
        parent = block
    task = _defaults_node(graph, "task", NodeType.TASK)
    assert parent is not None
    graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    payload = content_node_to_opa_dict(task, graph)
    if depth == 256:
        contexts = payload["module_defaults_contexts"]
        assert isinstance(contexts, list) and isinstance(contexts[0], list) and len(contexts[0]) == depth
        assert "module_defaults_incomplete" not in payload
    else:
        assert payload["module_defaults_incomplete"] is True
        assert payload["module_defaults_contexts"] == []
        assert "module_defaults_inactive" not in payload


@pytest.mark.parametrize("scope", ["play", "task", "apply"])  # type: ignore[untyped-decorator]
def test_deep_raw_defaults_become_incomplete_without_crashing(scope: str) -> None:
    """Recursive conversion failures cannot abort hierarchy argument context.

    Args:
        scope: Location containing an excessively deep raw defaults value.
    """
    graph = ContentGraph()
    raw: YAMLValue = {}
    for _index in range(2000):
        raw = {"nested": raw}
    task = _defaults_node(graph, "task", NodeType.TASK, raw if scope == "task" else None)
    if scope == "play":
        parent = _defaults_node(graph, "play", NodeType.PLAY, raw)
        graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    elif scope == "apply":
        parent = _defaults_node(graph, "caller", NodeType.TASK)
        parent.module = "include_tasks"
        parent.module_options = {"apply": {"module_defaults": raw}}
        graph.add_edge(parent.node_id, task.node_id, EdgeType.INCLUDE)
    assert content_node_to_opa_dict(task, graph)["module_defaults_incomplete"] is True
    if scope == "task":
        assert content_node_to_opa_dict(task)["module_defaults_incomplete"] is True


@pytest.mark.parametrize("scope", ["task", "play", "apply", "role"])  # type: ignore[untyped-decorator]
def test_defaults_alias_expansion_is_bounded(scope: str) -> None:
    """Shared aliases have a small source but exponentially large JSON output.

    Args:
        scope: Defaults declaration position in the execution graph.
    """
    value: YAMLValue = "leaf"
    for _ in range(24):
        value = [value, value]
    defaults: YAMLDict = {"file": {"owner": value}}
    graph = ContentGraph()
    task = _defaults_node(graph, "task", NodeType.TASK, defaults if scope == "task" else None)
    if scope == "play":
        parent = _defaults_node(graph, "play", NodeType.PLAY, defaults)
        graph.add_edge(parent.node_id, task.node_id, EdgeType.CONTAINS)
    elif scope == "apply":
        parent = _defaults_node(graph, "include", NodeType.TASK)
        parent.module = "include_tasks"
        parent.module_options = {"apply": {"module_defaults": defaults}}
        graph.add_edge(parent.node_id, task.node_id, EdgeType.INCLUDE)
        with pytest.raises(OpaPayloadSerializationError, match="module_options on include"):
            content_node_to_opa_dict(parent, graph)
    elif scope == "role":
        parent = _defaults_node(graph, "play", NodeType.PLAY)
        role = _defaults_node(graph, "role", NodeType.ROLE)
        graph.add_edge(parent.node_id, role.node_id, EdgeType.DEPENDENCY)
        graph.g[parent.node_id][role.node_id][0]["role_invocation"] = {"module_defaults": defaults}
        graph.add_edge(role.node_id, task.node_id, EdgeType.CONTAINS)
    result = content_node_to_opa_dict(task, graph)
    assert result["module_defaults_incomplete"] is True
    if scope == "task":
        assert content_node_to_opa_dict(task)["module_defaults_incomplete"] is True


def test_inactive_include_cannot_contaminate_active_shared_task() -> None:
    """An unused role file cannot make another invocation's apply context unknown."""
    graph = ContentGraph()
    role = _defaults_node(graph, "role", NodeType.ROLE)
    main = _defaults_node(graph, "main.yml", NodeType.TASKFILE)
    unused = _defaults_node(graph, "unused.yml", NodeType.TASKFILE)
    for node, name in ((main, "main.yml"), (unused, "unused.yml")):
        graph.add_edge(role.node_id, node.node_id, EdgeType.CONTAINS)
        graph.g[role.node_id][node.node_id][0].update(role_section="tasks", role_file=name)
    inactive = _defaults_node(graph, "inactive", NodeType.TASK)
    inactive.module = "include_tasks"
    inactive.module_options = {"apply": "{{ unknown }}"}
    graph.add_edge(unused.node_id, inactive.node_id, EdgeType.CONTAINS)
    active = _defaults_node(graph, "active", NodeType.TASK, {"file": {"owner": "root"}})
    active.module = "include_tasks"
    shared = _defaults_node(graph, "shared", NodeType.TASKFILE)
    task = _defaults_node(graph, "task", NodeType.TASK)
    graph.add_edge(inactive.node_id, shared.node_id, EdgeType.INCLUDE)
    graph.add_edge(active.node_id, shared.node_id, EdgeType.INCLUDE)
    graph.add_edge(shared.node_id, task.node_id, EdgeType.CONTAINS)
    result = content_node_to_opa_dict(task, graph)
    assert result["module_defaults_contexts"] == [[{"file": {"owner": "root"}}]]
    assert "module_defaults_incomplete" not in result


def test_repeated_large_scalar_aliases_are_bounded() -> None:
    """Repeated long strings also expand the JSON despite a low node count."""
    graph = ContentGraph()
    value = "x" * 100_000
    task = _defaults_node(graph, "task", NodeType.TASK, {"file": {"owner": [value] * 100}})
    assert content_node_to_opa_dict(task, graph)["module_defaults_incomplete"] is True


def test_oversized_arguments_fail_before_expanding_risk_annotations() -> None:
    """A risk source cutoff cannot weaken policy input or reach risk inference."""
    value: YAMLValue = "leaf"
    for _ in range(24):
        value = [value, value]
    task = ContentNode(
        identity=NodeIdentity(path="task", node_type=NodeType.TASK),
        module="ansible.builtin.get_url",
        module_options={"url": value, "dest": "/tmp/file"},
    )
    with (
        patch("apme_engine.engine.graph_opa_payload._inbound_risk_annotation", side_effect=AssertionError),
        pytest.raises(OpaPayloadSerializationError, match="OPA policy assessment incomplete.*module_options on task"),
    ):
        content_node_to_opa_dict(task)


def test_aggregate_defaults_contexts_are_bounded() -> None:
    """Many individually valid invocation layers cannot create an oversized payload."""
    graph = ContentGraph()
    task = _defaults_node(graph, "task", NodeType.TASK)
    for index in range(12):
        caller = _defaults_node(
            graph, f"caller-{index:02}", NodeType.PLAY, {"file": {"owner": "x" * 800_000 + str(index)}}
        )
        graph.add_edge(caller.node_id, task.node_id, EdgeType.CONTAINS)
    result = content_node_to_opa_dict(task, graph)
    assert result["module_defaults_contexts"] == []
    assert result["module_defaults_incomplete"] is True


@pytest.mark.parametrize("scope", ["task", "apply", "role"])  # type: ignore[untyped-decorator]
@pytest.mark.parametrize("limit", ["nodes", "bytes"])  # type: ignore[untyped-decorator]
def test_defaults_cache_is_bounded_before_building_hierarchy(scope: str, limit: str) -> None:
    """Individually safe alias layers cannot accumulate an unbounded cache.

    Args:
        scope: Local task defaults, include apply data, or role call metadata.
        limit: Aggregate allocation allowance exhausted by several valid layers.
    """
    from apme_engine.engine import graph_opa_payload

    value: YAMLValue = "x" * 900 if limit == "bytes" else "leaf"
    if limit == "nodes":
        for _ in range(6):
            value = [value, value]
    defaults: YAMLDict = {"file": {"owner": value}}
    graph = ContentGraph()
    tasks: list[ContentNode] = []
    for index in range(4):
        task = _defaults_node(graph, f"task-{index}", NodeType.TASK, defaults if scope == "task" else None)
        tasks.append(task)
        if scope != "task":
            caller = _defaults_node(graph, f"caller-{index}", NodeType.TASK)
            caller.module = "include_tasks" if scope == "apply" else "include_role"
            target = _defaults_node(graph, f"target-{index}", NodeType.TASKFILE if scope == "apply" else NodeType.ROLE)
            graph.add_edge(caller.node_id, target.node_id, EdgeType.INCLUDE)
            graph.add_edge(target.node_id, task.node_id, EdgeType.CONTAINS)
            if scope == "apply":
                caller.module_options = {"apply": {"module_defaults": defaults}}
            else:
                caller.module_options = {"module_defaults": defaults}
    independent = _defaults_node(graph, "independent", NodeType.TASK)

    with (
        patch.object(graph_opa_payload, "_DEFAULTS_CACHE_NODE_LIMIT", 300 if limit == "nodes" else 200_000),
        patch.object(
            graph_opa_payload, "_HIERARCHY_DEFAULTS_BYTE_LIMIT", 2048 if limit == "bytes" else 32 * 1024 * 1024
        ),
    ):
        # Inspect the cache before any hierarchy output budget can conceal growth.
        contexts = graph_opa_payload._build_module_defaults_contexts(graph)
    for task in tasks[:2]:
        assert not contexts[task.node_id].incomplete
        assert list(contexts[task.node_id].paths.values()) == [(defaults,)]
    for task in tasks[2:]:
        assert contexts[task.node_id].incomplete
        payload = content_node_to_opa_dict(task, graph, _module_defaults_contexts=contexts)
        assert payload["module_defaults_incomplete"] is True
        assert "module_defaults_inactive" not in payload
    independent_payload = content_node_to_opa_dict(independent, graph, _module_defaults_contexts=contexts)
    assert independent_payload["module_defaults_contexts"] == [[]]
    assert "module_defaults_incomplete" not in independent_payload
