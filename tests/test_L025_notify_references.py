"""Regression tests for L025 notify-reference updates."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ruamel.yaml.comments import CommentedMap

from apme_engine.engine.graph_builder import GraphBuilder
from apme_engine.engine.model_loader import load_repository
from apme_engine.engine.models import ViolationDict
from apme_engine.engine.yaml_utils import FormattedYAML
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
    TransformEditContext,
)
from apme_engine.remediation.graph_engine import GraphRemediationEngine, splice_modifications
from apme_engine.remediation.registry import TransformRegistry
from apme_engine.remediation.transforms.L025_name_casing import fix_name_casing

_PLAY_ID = "site.yml/plays[0]"


def _add_node(
    graph: ContentGraph,
    node_id: str,
    node_type: NodeType,
    yaml_lines: str,
    *,
    scope: NodeScope = NodeScope.OWNED,
) -> None:
    """Add a YAML-backed node to a test graph.

    Args:
        graph: Graph receiving the node.
        node_id: Stable graph node identifier.
        node_type: Node type for the identity.
        yaml_lines: Raw YAML fragment for the node.
        scope: Ownership scope for the node.
    """
    yaml = FormattedYAML(typ="rt", pure=True, version=(1, 1))
    data = yaml.load(yaml_lines)
    mapping = data[0] if isinstance(data, list) else data
    assert isinstance(mapping, CommentedMap)
    notify_raw = mapping.get("notify")
    if isinstance(notify_raw, str):
        notify = [notify_raw]
    elif isinstance(notify_raw, list):
        notify = [str(item) for item in notify_raw]
    else:
        notify = []
    listen_raw = mapping.get("listen")
    if isinstance(listen_raw, str):
        listen = [listen_raw]
    elif isinstance(listen_raw, list):
        listen = [str(item) for item in listen_raw]
    else:
        listen = []
    node = ContentNode(
        identity=NodeIdentity(path=node_id, node_type=node_type),
        file_path="site.yml",
        name=mapping.get("name") if isinstance(mapping.get("name"), str) else None,
        notify=notify,
        listen=listen,
        yaml_lines=yaml_lines,
        scope=scope,
    )
    graph.add_node(node)


def _build_play_graph(
    *,
    tasks: list[str],
    handlers: list[str],
    task_scope: NodeScope = NodeScope.OWNED,
) -> ContentGraph:
    """Build a minimal play graph with contained task and handler nodes.

    Args:
        tasks: YAML fragment for each task in order.
        handlers: YAML fragment for each handler in order.
        task_scope: Ownership scope assigned to tasks.

    Returns:
        Graph wired with play -> task/handler CONTAINS edges.
    """
    graph = ContentGraph()
    _add_node(graph, _PLAY_ID, NodeType.PLAY, "- name: Deploy app\n  hosts: all\n")
    for index, yaml_lines in enumerate(tasks):
        node_id = f"{_PLAY_ID}/tasks[{index}]"
        _add_node(graph, node_id, NodeType.TASK, yaml_lines, scope=task_scope)
        graph.add_edge(_PLAY_ID, node_id, EdgeType.CONTAINS, position=index)
    for index, yaml_lines in enumerate(handlers):
        node_id = f"{_PLAY_ID}/handlers[{index}]"
        _add_node(graph, node_id, NodeType.HANDLER, yaml_lines)
        graph.add_edge(_PLAY_ID, node_id, EdgeType.CONTAINS, position=len(tasks) + index)
    return graph


async def test_handler_rename_updates_string_notify() -> None:
    """Renaming a handler updates a scalar notify entry in the same play."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.template:
                src: app.conf.j2
                dest: /etc/app.conf
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is True
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None
    assert task.notify == ["Restart service"]
    assert "notify: Restart service" in task.yaml_lines
    assert task_id in graph.dirty_nodes


async def test_handler_rename_updates_list_notify() -> None:
    """Renaming a handler updates only matching entries in list-form notify."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - Reload proxy
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is True
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Reload proxy"]
    assert "- Restart service" in task.yaml_lines
    assert "- Reload proxy" in task.yaml_lines


async def test_handler_rename_updates_handler_chaining_notify() -> None:
    """Handler-to-handler notify references are updated when a handler is renamed."""
    graph = _build_play_graph(
        tasks=[],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
              notify: verify config
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"

    first_applied = await graph.apply_transform(
        first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id}
    )
    second_applied = await graph.apply_transform(
        second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id}
    )

    assert first_applied is True
    assert second_applied is True
    first_handler = graph.get_node(first_handler_id)
    assert first_handler is not None
    assert first_handler.name == "Restart service"
    assert first_handler.notify == ["Verify config"]
    assert "notify: Verify config" in first_handler.yaml_lines


async def test_task_rename_without_matching_notify_changes_only_name() -> None:
    """A task rename with no matching notify entries leaves other nodes untouched."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: install packages
              ansible.builtin.package:
                name: nginx
                state: present
            """),
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: hi
              notify: unrelated handler
            """),
        ],
        handlers=[],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    other_id = f"{_PLAY_ID}/tasks[1]"
    other_before = graph.get_node(other_id)
    assert other_before is not None
    other_yaml = other_before.yaml_lines

    applied = await graph.apply_transform(task_id, fix_name_casing, {"rule_id": "L025", "path": task_id})

    assert applied is True
    task = graph.get_node(task_id)
    other = graph.get_node(other_id)
    assert task is not None and task.name == "Install packages"
    assert other is not None and other.yaml_lines == other_yaml
    assert graph.dirty_nodes == frozenset({task_id})


async def test_rename_skips_when_notify_reference_cannot_be_corrected() -> None:
    """Skip the rename when a matching notify lives on read-only referenced content."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: External task
              ansible.builtin.debug:
                msg: external
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
        task_scope=NodeScope.REFERENCED,
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler_before = graph.get_node(handler_id)
    task_before = graph.get_node(task_id)
    assert handler_before is not None and task_before is not None
    handler_yaml = handler_before.yaml_lines
    task_yaml = task_before.yaml_lines

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert handler.yaml_lines == handler_yaml
    assert task is not None and task.yaml_lines == task_yaml
    assert graph.dirty_nodes == frozenset()


async def test_graph_builder_pipeline_updates_notify_and_splices_patch(tmp_path: Path) -> None:
    """Real GraphBuilder wiring produces a spliced patch with both rename and notify.

    Args:
        tmp_path: Temporary directory for the test playbook.
    """
    source = textwrap.dedent("""\
    - name: Deploy app
      hosts: all
      tasks:
        - name: Install packages
          ansible.builtin.package:
            name: nginx
            state: present
          notify: restart service
      handlers:
        - name: restart service
          ansible.builtin.service:
            name: nginx
            state: restarted
    """)
    playbook = tmp_path / "site.yml"
    playbook.write_text(source)
    repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
    definitions = {
        "playbooks": repository.playbooks,
        "taskfiles": repository.taskfiles,
        "roles": repository.roles,
    }
    graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
    handler = next(node for node in graph.nodes(NodeType.HANDLER) if node.name == "restart service")
    task = next(node for node in graph.nodes(NodeType.TASK) if node.name == "Install packages")
    handler.record_state(0, "scanned")

    applied = await graph.apply_transform(
        handler.node_id, fix_name_casing, {"rule_id": "L025", "path": handler.node_id}
    )

    assert applied is True
    handler.record_state(1, "transformed")
    refreshed_task = graph.get_node(task.node_id)
    assert refreshed_task is not None
    refreshed_task.record_state(1, "transformed")
    assert refreshed_task.notify == ["Restart service"]
    patches = splice_modifications(graph, {task.file_path: source}, include_pending=True)
    assert len(patches) == 1
    assert "name: Restart service" in patches[0].patched
    assert "notify: Restart service" in patches[0].patched


async def test_two_handler_renames_update_same_list_notify() -> None:
    """Sequential handler renames update every matching entry on a shared task."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    for handler_id in (first_handler_id, second_handler_id):
        applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})
        assert applied is True

    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Verify config"]
    assert "- Restart service" in task.yaml_lines
    assert "- Verify config" in task.yaml_lines


def test_direct_node_transform_changes_only_name() -> None:
    """Direct node-level calls have no play context and only rename the node."""
    task = CommentedMap(
        {
            "name": "restart service",
            "ansible.builtin.service": {"name": "app", "state": "restarted"},
            "notify": "restart service",
        }
    )
    assert fix_name_casing(task, {"rule_id": "L025"}) is True
    assert task["name"] == "Restart service"
    assert task["notify"] == "restart service"


async def test_non_handler_rename_preserves_notify_targeting_same_named_handler() -> None:
    """Renaming a task that collides with a handler name does not retarget notify."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.debug:
                msg: task
            """),
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    notifier_id = f"{_PLAY_ID}/tasks[1]"
    handler_id = f"{_PLAY_ID}/handlers[0]"

    applied = await graph.apply_transform(task_id, fix_name_casing, {"rule_id": "L025", "path": task_id})

    assert applied is True
    task = graph.get_node(task_id)
    notifier = graph.get_node(notifier_id)
    handler = graph.get_node(handler_id)
    assert task is not None and task.name == "Restart service"
    assert notifier is not None and notifier.notify == ["restart service"]
    assert handler is not None and handler.name == "restart service"


async def test_handler_rename_skips_listen_topic_collision() -> None:
    """Skip handler rename when another handler listens on the old name."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: reload proxy
              ansible.builtin.debug:
                msg: reloaded
              listen: restart service
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]
    assert graph.dirty_nodes == frozenset()


async def test_handler_rename_skips_duplicate_handler_name() -> None:
    """Skip handler rename when another handler shares the same name."""
    graph = _build_play_graph(
        tasks=[],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: db
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    assert handler is not None and handler.name == "restart service"


async def test_handler_rename_skips_taskfile_shared_with_another_play() -> None:
    """Skip handler rename when a notify holder is shared with another play."""
    graph = ContentGraph()
    _add_node(graph, "site.yml/plays[0]", NodeType.PLAY, "- name: Deploy app\n  hosts: all\n")
    _add_node(graph, "site.yml/plays[1]", NodeType.PLAY, "- name: Other play\n  hosts: all\n")
    _add_node(
        graph,
        "shared.yml",
        NodeType.TASKFILE,
        "- name: Shared task\n  ansible.builtin.debug:\n    msg: shared\n  notify: restart service\n",
    )
    shared_task_id = "shared.yml/tasks[0]"
    _add_node(
        graph,
        shared_task_id,
        NodeType.TASK,
        "- name: Shared task\n  ansible.builtin.debug:\n    msg: shared\n  notify: restart service\n",
    )
    graph.add_edge("shared.yml", shared_task_id, EdgeType.CONTAINS)
    graph.add_edge("site.yml/plays[0]", "shared.yml", EdgeType.INCLUDE)
    graph.add_edge("site.yml/plays[1]", "shared.yml", EdgeType.INCLUDE)
    handler_id = "site.yml/plays[0]/handlers[0]"
    _add_node(
        graph,
        handler_id,
        NodeType.HANDLER,
        "- name: restart service\n  ansible.builtin.service:\n    name: app\n",
    )
    graph.add_edge("site.yml/plays[0]", handler_id, EdgeType.CONTAINS)

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(shared_task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]


async def test_standalone_role_handler_rename_updates_role_tasks() -> None:
    """Standalone role handler rename reaches sibling taskfiles, not just handlers/."""
    graph = ContentGraph()
    role_id = "roles/web"
    handler_taskfile_id = "roles/web/handlers/main.yml"
    tasks_taskfile_id = "roles/web/tasks/main.yml"
    handler_id = f"{handler_taskfile_id}/handlers[0]"
    task_id = f"{tasks_taskfile_id}/tasks[0]"
    _add_node(graph, role_id, NodeType.ROLE, "- name: web\n")
    _add_node(graph, handler_taskfile_id, NodeType.TASKFILE, "- name: x\n")
    _add_node(graph, tasks_taskfile_id, NodeType.TASKFILE, "- name: x\n")
    _add_node(
        graph,
        handler_id,
        NodeType.HANDLER,
        "- name: restart service\n  ansible.builtin.service:\n    name: app\n",
    )
    _add_node(
        graph,
        task_id,
        NodeType.TASK,
        "- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n  notify: restart service\n",
    )
    graph.add_edge(role_id, handler_taskfile_id, EdgeType.CONTAINS)
    graph.add_edge(role_id, tasks_taskfile_id, EdgeType.CONTAINS)
    graph.add_edge(handler_taskfile_id, handler_id, EdgeType.CONTAINS)
    graph.add_edge(tasks_taskfile_id, task_id, EdgeType.CONTAINS)

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is True
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Restart service"]


async def test_rename_skips_referenced_target_node() -> None:
    """Referenced handler content is never renamed."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    handler = graph.get_node(handler_id)
    assert handler is not None
    handler.scope = NodeScope.REFERENCED

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    assert handler.name == "restart service"
    task = graph.get_node(f"{_PLAY_ID}/tasks[0]")
    assert task is not None and task.notify == ["restart service"]


async def test_engine_remediation_records_baseline_and_splices_notify(tmp_path: Path) -> None:
    """Engine remediation splices both handler rename and notify update.

    Args:
        tmp_path: Temporary directory for the test playbook.
    """
    source = textwrap.dedent("""\
    - name: Deploy app
      hosts: all
      tasks:
        - name: Install packages
          ansible.builtin.package:
            name: nginx
            state: present
          notify: restart service
      handlers:
        - name: restart service
          ansible.builtin.service:
            name: nginx
            state: restarted
    """)
    (tmp_path / "site.yml").write_text(source)
    repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
    definitions = {
        "playbooks": repository.playbooks,
        "taskfiles": repository.taskfiles,
        "roles": repository.roles,
    }
    graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
    handler = next(node for node in graph.nodes(NodeType.HANDLER) if node.name == "restart service")
    task = next(node for node in graph.nodes(NodeType.TASK) if node.name == "Install packages")
    registry = TransformRegistry()
    registry.register_context("L025", fix_name_casing)

    async def rescan(_graph: ContentGraph, _dirty: frozenset[str]) -> list[dict[str, object]]:
        return []

    engine = GraphRemediationEngine(registry, graph, [], rescan_fn=rescan)  # type: ignore[arg-type]
    violation = {"rule_id": "L025", "path": handler.node_id, "line": handler.line_start}
    report = await engine.remediate(initial_violations=[violation])  # type: ignore[list-item]

    assert report.fixed == 1
    assert graph.get_node(handler.node_id).name == "Restart service"  # type: ignore[union-attr]
    assert graph.get_node(task.node_id).notify == ["Restart service"]  # type: ignore[union-attr]
    patches = splice_modifications(graph, {handler.file_path: source})
    assert len(patches) == 1
    assert "name: Restart service" in patches[0].patched
    assert "notify: Restart service" in patches[0].patched


async def test_interactive_remediation_groups_rename_and_notify(tmp_path: Path) -> None:
    """Interactive review emits one owning proposal and approves/rejects coupled edits together.

    Args:
        tmp_path: Temporary directory for the test playbook.
    """
    source = textwrap.dedent("""\
    - name: Deploy app
      hosts: all
      tasks:
        - name: Install packages
          ansible.builtin.package:
            name: nginx
            state: present
          notify: restart service
      handlers:
        - name: restart service
          ansible.builtin.service:
            name: nginx
            state: restarted
    """)
    (tmp_path / "site.yml").write_text(source)
    repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
    definitions = {
        "playbooks": repository.playbooks,
        "taskfiles": repository.taskfiles,
        "roles": repository.roles,
    }

    async def run(reject_handler: bool) -> ContentGraph:
        graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
        handler = next(node for node in graph.nodes(NodeType.HANDLER) if node.name == "restart service")
        registry = TransformRegistry()
        registry.register_context("L025", fix_name_casing)

        async def rescan(_graph: ContentGraph, _dirty: frozenset[str]) -> list[dict[str, object]]:
            return []

        engine = GraphRemediationEngine(registry, graph, [], rescan_fn=rescan)  # type: ignore[arg-type]
        violation = {"rule_id": "L025", "path": handler.node_id, "line": handler.line_start}
        report = await engine.remediate(initial_violations=[violation], interactive=True)  # type: ignore[list-item]
        assert len(report.tier1_proposals) == 1
        assert report.tier1_proposals[0].node_id == handler.node_id
        if reject_handler:
            assert graph.reject_node(handler.node_id) is True
        else:
            assert graph.approve_node(handler.node_id) is True
        return graph

    # Rejecting the handler proposal reverts both handler and notify edits.
    graph = await run(reject_handler=True)
    assert not splice_modifications(graph, {"site.yml": source})
    handler = next(node for node in graph.nodes(NodeType.HANDLER))
    task = next(node for node in graph.nodes(NodeType.TASK))
    assert handler.name == "restart service"
    assert task.notify == ["restart service"]

    graph = await run(reject_handler=False)
    patches = splice_modifications(graph, {"site.yml": source})
    assert len(patches) == 1
    assert "name: Restart service" in patches[0].patched
    assert "notify: Restart service" in patches[0].patched


async def test_approval_decisions_reject_coupled_group_atomically() -> None:
    """Mixed Gate 1 decisions reject the handler rename and notify update together."""
    from apme_engine.daemon.session_approval import _apply_node_approval_decisions

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    assert handler is not None
    handler.record_state(0, "scanned")
    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})
    assert applied is True
    handler.record_state(1, "transformed", source="deterministic")
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(1, "transformed", source="deterministic")

    approved_ids = frozenset({"t1-0"})
    rejected, approved = _apply_node_approval_decisions(
        graph,
        (("t1-0", handler_id), ("t1-1", task_id)),
        approved_ids,
    )

    assert rejected == {handler_id, task_id}
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]


async def test_handler_rename_skips_new_name_collision() -> None:
    """Skip handler rename when the capitalized name already resolves to a handler."""
    graph = _build_play_graph(
        tasks=[],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: Restart service
              ansible.builtin.service:
                name: db
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    assert handler is not None and handler.name == "restart service"


async def test_single_owner_proposal_approval_cascades_to_notify_node() -> None:
    """Approving the only emitted proposal also approves its coupled notify edit."""
    from apme_engine.daemon.session_approval import _apply_node_approval_decisions

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    assert handler is not None
    handler.record_state(0, "scanned")
    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})
    assert applied is True
    handler.record_state(1, "transformed", source="deterministic")
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(1, "transformed", source="deterministic")

    rejected, approved = _apply_node_approval_decisions(
        graph,
        (("t1-0", handler_id),),
        frozenset({"t1-0"}),
    )

    assert rejected == set()
    assert approved == {handler_id, task_id}
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Restart service"]
    assert graph.coupled_node_ids(handler_id) == {handler_id}


async def test_gate1_proposal_shows_coupled_notify_diff_and_path(tmp_path: Path) -> None:
    """Owner proposal diff and explanation include coupled notify edits.

    Args:
        tmp_path: Temporary directory for the test playbook.
    """
    from apme_engine.daemon.engine_server import EngineServicer

    source = textwrap.dedent("""\
    - name: Deploy app
      hosts: all
      tasks:
        - name: Install packages
          ansible.builtin.package:
            name: nginx
            state: present
          notify: restart service
      handlers:
        - name: restart service
          ansible.builtin.service:
            name: nginx
            state: restarted
    """)
    (tmp_path / "site.yml").write_text(source)
    repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
    definitions = {
        "playbooks": repository.playbooks,
        "taskfiles": repository.taskfiles,
        "roles": repository.roles,
    }
    graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
    handler = next(node for node in graph.nodes(NodeType.HANDLER) if node.name == "restart service")
    registry = TransformRegistry()
    registry.register_context("L025", fix_name_casing)

    async def rescan(_graph: ContentGraph, _dirty: frozenset[str]) -> list[dict[str, object]]:
        return []

    engine = GraphRemediationEngine(registry, graph, [], rescan_fn=rescan)  # type: ignore[arg-type]
    violation = {"rule_id": "L025", "path": handler.node_id, "line": handler.line_start}
    report = await engine.remediate(initial_violations=[violation], interactive=True)  # type: ignore[list-item]

    assert len(report.tier1_proposals) == 1
    proposal = report.tier1_proposals[0]
    assert len(proposal.coupled_changes) == 1
    coupled = proposal.coupled_changes[0]
    assert coupled.file_path == "site.yml"
    assert "notify: Restart service" in coupled.after_yaml

    built = EngineServicer._build_tier1_proposals(report.tier1_proposals)
    assert len(built) == 1
    assert "notify: Restart service" in built[0].diff_hunk
    assert f"a/{coupled.file_path}" in built[0].diff_hunk
    assert "Coupled change in site.yml" in built[0].explanation


async def test_two_handlers_shared_notify_accept_reject_independently() -> None:
    """Declining one handler rename keeps the other handler's notify update."""
    from apme_engine.daemon.session_approval import _apply_node_approval_decisions

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    for handler_id in (first_id, second_id):
        applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})
        assert applied is True

    # Groups are not merged transitively through the shared task node.
    assert graph.coupled_node_ids(first_id) == {first_id, task_id}
    assert graph.coupled_node_ids(second_id) == {second_id, task_id}

    rejected, approved = _apply_node_approval_decisions(
        graph,
        (("t1-0", first_id), ("t1-1", second_id)),
        frozenset({"t1-0"}),
    )

    assert first_id in approved
    assert second_id in rejected
    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    task = graph.get_node(task_id)
    assert first is not None and first.name == "Restart service"
    assert second is not None and second.name == "verify config"
    assert task is not None
    assert task.notify == ["Restart service", "verify config"]
    assert "- Restart service" in task.yaml_lines
    assert "- verify config" in task.yaml_lines


async def test_task_fix_and_coupled_notify_approve_independently() -> None:
    """Rejecting a task's own rename keeps an accepted handler's notify update."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler_id = f"{_PLAY_ID}/handlers[0]"
    assert await graph.apply_transform(task_id, fix_name_casing, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    rejected, approved = graph.apply_approval_decisions({task_id: False, handler_id: True})

    assert task_id in rejected
    assert handler_id in approved
    task = graph.get_node(task_id)
    handler = graph.get_node(handler_id)
    assert task is not None and task.name == "render config"
    assert task.notify == ["Restart service"]
    assert handler is not None and handler.name == "Restart service"


async def test_post_ai_cleanup_group_reverts_with_rejected_ai() -> None:
    """Rejecting an AI edit reverts the dependent L025 cleanup and notify update."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: Reload service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler_id = f"{_PLAY_ID}/handlers[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    baseline_handler = handler.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: restart service
      ansible.builtin.service:
        name: app
        state: restarted
    """)
    assert graph.apply_yaml(handler_id, ai_yaml) is True
    graph.register_transform_edits(
        handler_id,
        {handler_id: TransformNodeEdit(baseline_handler, ai_yaml)},
        source="ai",
        depends_on_ai=False,
    )
    handler.record_state(1, "transformed", source="ai")

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler.record_state(1, "transformed", source="deterministic")
    task.record_state(1, "transformed", source="deterministic")
    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    # The dependency on the pending AI edit is preserved.
    assert task_id in graph.coupled_node_ids(handler_id)
    assert handler.name == "Restart service"
    assert task.notify == ["Restart service"]

    assert graph.reject_node(handler_id) is True
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Reload service"
    assert task is not None and task.notify == ["restart service"]
    assert "notify: restart service" in task.yaml_lines


async def test_mixed_coupled_approvals_do_not_record_applied_proposal() -> None:
    """A rolled-back proposal is rejected in session accounting, not applied."""
    from apme.v1.engine_pb2 import Proposal
    from apme_engine.daemon.session import SessionState
    from apme_engine.daemon.session_approval import _apply_graph_approvals

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler.record_state(1, "transformed", source="deterministic")
    task.record_state(1, "transformed", source="deterministic")

    session = SessionState(session_id="mixed-coupled")
    session.content_graph = graph
    session.graph_originals = {"site.yml": ""}
    session.proposals = {
        "t1-0000": Proposal(
            id="t1-0000",
            file="site.yml",
            rule_id="L025",
            path=handler_id,
            source="deterministic",
            tier=1,
        ),
        "t1-0001": Proposal(
            id="t1-0001",
            file="site.yml",
            rule_id="L025",
            path=task_id,
            source="deterministic",
            tier=1,
        ),
    }

    applied, rejected, approved, _patches = _apply_graph_approvals(
        session,
        graph,
        session.graph_originals,
        {"t1-0000"},
    )

    assert applied == 0
    assert session.approved_proposals == []
    assert set(session.rejected_proposals) == {"t1-0000", "t1-0001"}
    assert rejected == {handler_id, task_id}
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]


async def test_coupled_group_without_rule_ids_still_emits_proposal() -> None:
    """A coupled owner with no open ledger rule still appears for review."""
    from apme_engine.remediation.graph_engine import collect_tier1_proposals

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler.record_state(1, "transformed", source="deterministic")
    task.record_state(1, "transformed", source="deterministic")

    proposals = collect_tier1_proposals(graph)

    assert len(proposals) == 1
    assert proposals[0].node_id == handler_id
    assert proposals[0].rule_ids == []
    assert len(proposals[0].coupled_changes) == 1
    assert proposals[0].coupled_changes[0].node_id == task_id


async def test_handler_rename_skips_malformed_notify_list() -> None:
    """Skip handler rename when a matching notify list contains non-strings."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - 42
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service", "42"]
    assert "- 42" in task.yaml_lines


async def test_handler_rename_skips_malformed_own_notify_list() -> None:
    """Skip handler rename when the handler's own matching notify is malformed."""
    graph = _build_play_graph(
        tasks=[],
        handlers=[
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
              notify:
                - verify config
                - 42
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    assert handler is not None and handler.name == "verify config"
    assert "notify:" in handler.yaml_lines


async def test_separate_partial_rejections_do_not_restore_rejected_notify() -> None:
    """Rejecting shared-group handler renames in separate calls stays consistent."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    for handler_id in (first_id, second_id):
        assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    assert graph.reject_node(first_id) is True
    assert graph.reject_node(second_id) is True

    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["restart service", "verify config"]
    assert "- restart service" in task.yaml_lines
    assert "- verify config" in task.yaml_lines


async def test_separate_partial_accept_then_rejection_preserves_approved_base() -> None:
    """Accepting one handler then rejecting another preserves only the accepted rename."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    for handler_id in (first_id, second_id):
        assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    assert graph.approve_node(first_id) is True
    assert graph.reject_node(second_id) is True

    task = graph.get_node(task_id)
    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    assert task is not None and task.notify == ["Restart service", "verify config"]
    assert "- Restart service" in task.yaml_lines
    assert "- verify config" in task.yaml_lines
    assert first is not None and first.name == "Restart service"
    assert second is not None and second.name == "verify config"


async def test_undecided_notify_change_excluded_from_approved_snapshot() -> None:
    """Approved YAML excludes an undecided second handler rename."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")
    for handler_id in (first_id, second_id):
        assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    _, approved = graph.apply_approval_decisions({first_id: True})

    assert first_id in approved
    task = graph.get_node(task_id)
    assert task is not None
    assert "- Restart service" in task.yaml_lines
    assert "- Verify config" in task.yaml_lines
    approved_snapshot = next(state for state in reversed(task.progression) if state.approved)
    assert "- Restart service" in approved_snapshot.yaml_lines
    assert "- Verify config" not in approved_snapshot.yaml_lines

    _, approved = graph.apply_approval_decisions({second_id: True})

    assert second_id in approved
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Verify config"]
    approved_snapshot = next(state for state in reversed(task.progression) if state.approved)
    assert "- Verify config" in approved_snapshot.yaml_lines


async def test_dependent_ai_snapshot_rejected_with_handler_rename() -> None:
    """Rejecting a handler rename also rejects an AI snapshot built on its notify edit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    original_task_yaml = task.yaml_lines
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: ai changed
      notify: Restart service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )

    rejected, approved = graph.apply_approval_decisions({handler_id: False, task_id: True})

    assert handler_id in rejected
    assert task_id in rejected
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None
    assert task.notify == ["restart service"]
    assert task.yaml_lines == original_task_yaml


async def test_dependent_ai_snapshot_applied_with_handler_rename() -> None:
    """Accepting both the handler rename and dependent AI edit applies both."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: ai changed
      notify: Restart service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )

    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: True})

    assert not rejected
    assert {handler_id, task_id} <= approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None
    assert task.notify == ["Restart service"]
    assert "msg: ai changed" in task.yaml_lines


def test_full_snapshot_replay_on_changed_base_raises_conflict() -> None:
    """A full snapshot cannot be replayed after its recorded base changed."""
    from apme_engine.graph.content_graph import SpliceConflictError, TransformNodeEdit

    graph = ContentGraph()
    _add_node(
        graph,
        "site.yml/plays[0]/tasks[0]",
        NodeType.TASK,
        "- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n",
    )
    edit = TransformNodeEdit("before", "after")

    with pytest.raises(SpliceConflictError):
        graph._apply_replay_edit("different", edit, 0)  # noqa: SLF001


async def test_handler_rename_before_pending_ai_notify_edit_keeps_valid_reference() -> None:
    """Approving a handler rename before a pending AI notify edit stays consistent."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: Reload service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: changed
      notify: restart service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    task.record_state(1, "transformed", source="ai")

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    _, approved = graph.apply_approval_decisions({handler_id: True})

    assert handler_id in approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None
    approved_snapshot = next((state for state in reversed(task.progression) if state.approved), task.progression[0])
    assert "notify: Reload service" in approved_snapshot.yaml_lines

    _, approved = graph.apply_approval_decisions({task_id: True})

    assert task_id in approved
    task = graph.get_node(task_id)
    assert task is not None and task.notify == ["Restart service"]
    assert "notify: Restart service" in task.yaml_lines


def test_apply_approval_decisions_rolls_back_on_replay_conflict() -> None:
    """A replay conflict leaves node and transform-group state unchanged."""
    from apme_engine.graph.content_graph import SpliceConflictError, TransformNodeEdit

    def _raise_mutator(_mapping: CommentedMap) -> bool:
        raise RuntimeError("cannot replay")

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: first task
              ansible.builtin.debug:
                msg: one
            """),
            textwrap.dedent("""\
            - name: second task
              ansible.builtin.debug:
                msg: two
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: handler one
              ansible.builtin.debug:
                msg: h
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/tasks[0]"
    second_id = f"{_PLAY_ID}/tasks[1]"
    handler_id = f"{_PLAY_ID}/handlers[0]"
    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    handler = graph.get_node(handler_id)
    assert first is not None and second is not None and handler is not None
    first.record_state(0, "scanned")
    second.record_state(0, "scanned")
    handler.record_state(0, "scanned")
    first_original = first.yaml_lines
    second_original = second.yaml_lines
    first_after = first_original.replace("msg: one", "msg: ONE")
    graph.register_transform_edits(
        first_id,
        {first_id: TransformNodeEdit(first_original, first_after)},
        source="deterministic",
    )
    graph.register_transform_edits(
        handler_id,
        {second_id: TransformNodeEdit(second_original, second_original.replace("msg: two", "msg: TWO"))},
        source="deterministic",
    )
    graph.register_transform_edits(
        second_id,
        {second_id: TransformNodeEdit("stale base", "unused", mutators=(_raise_mutator,))},
        source="deterministic",
    )

    with pytest.raises(SpliceConflictError):
        graph.apply_approval_decisions({first_id: True, handler_id: False, second_id: True})

    assert graph.get_node(first_id).yaml_lines == first_original  # type: ignore[union-attr]
    assert graph.get_node(second_id).yaml_lines == second_original  # type: ignore[union-attr]
    assert graph.transform_groups_containing(first_id)
    assert len(graph.transform_groups_containing(second_id)) == 2


def _build_ai_notify_graph() -> tuple[ContentGraph, str, str, str]:
    """Build a play with a handler rename and a pending AI notify edit.

    Returns:
        Tuple of graph, handler ID, task ID, and handler's second name.
    """
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: Reload service
              ansible.builtin.debug:
                msg: reloaded
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: changed
      notify: Reload service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    task.record_state(1, "transformed", source="ai")
    return graph, handler_id, task_id, "Reload service"


async def test_rejected_ai_notify_edit_rejects_dependent_handler_rename() -> None:
    """Rejecting an AI notify edit also rejects a dependent handler rename."""
    graph, handler_id, task_id, _ = _build_ai_notify_graph()

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: False})

    assert handler_id in rejected
    assert task_id in rejected
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]


async def test_accepted_ai_notify_edit_and_handler_rename_apply_together() -> None:
    """Accepting the AI notify edit and handler rename keeps references valid."""
    graph, handler_id, task_id, new_reference = _build_ai_notify_graph()

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: True})

    assert not rejected
    assert {handler_id, task_id} <= approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == [new_reference]


async def test_handler_rename_updates_role_qualified_notify_entries() -> None:
    """Role-qualified notify entries are updated for both short and FQCN roles."""
    graph = ContentGraph()
    role_id = "roles/ns.col.web"
    handler_taskfile_id = "roles/ns.col.web/handlers/main.yml"
    tasks_taskfile_id = "roles/ns.col.web/tasks/main.yml"
    handler_id = f"{handler_taskfile_id}/handlers[0]"
    task_id = f"{tasks_taskfile_id}/tasks[0]"
    _add_node(graph, role_id, NodeType.ROLE, "- name: web\n")
    role = graph.get_node(role_id)
    assert role is not None
    role.role_fqcn = "ns.col.web"
    _add_node(graph, handler_taskfile_id, NodeType.TASKFILE, "- name: x\n")
    _add_node(graph, tasks_taskfile_id, NodeType.TASKFILE, "- name: x\n")
    _add_node(
        graph,
        handler_id,
        NodeType.HANDLER,
        "- name: restart service\n  ansible.builtin.service:\n    name: app\n",
    )
    _add_node(
        graph,
        task_id,
        NodeType.TASK,
        textwrap.dedent("""\
        - name: Render config
          ansible.builtin.debug:
            msg: changed
          notify:
            - restart service
            - "web : restart service"
            - "ns.col.web : restart service"
        """),
    )
    graph.add_edge(role_id, handler_taskfile_id, EdgeType.CONTAINS)
    graph.add_edge(role_id, tasks_taskfile_id, EdgeType.CONTAINS)
    graph.add_edge(handler_taskfile_id, handler_id, EdgeType.CONTAINS)
    graph.add_edge(tasks_taskfile_id, task_id, EdgeType.CONTAINS)

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is True
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None
    assert task.notify == [
        "Restart service",
        "web : Restart service",
        "ns.col.web : Restart service",
    ]


async def test_noninteractive_prune_keeps_dependent_handler_rename_reversible() -> None:
    """Pruning preserves a deterministic rename coupled to pending AI until rejected."""
    graph, handler_id, task_id, _ = _build_ai_notify_graph()

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler = graph.get_node(handler_id)
    assert handler is not None
    handler.record_state(1, "transformed", source="deterministic")

    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    assert graph.transform_groups_containing(handler_id)
    rejected, approved = graph.apply_approval_decisions({task_id: False})

    assert task_id in rejected
    assert handler_id in rejected
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["restart service"]


async def test_pending_snapshot_rebase_against_new_replay_predecessor() -> None:
    """Approving a later rename first does not break earlier rename plus AI edit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert await graph.apply_transform(first_id, fix_name_casing, {"rule_id": "L025", "path": first_id}) is True
    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Apply changes
      ansible.builtin.debug:
        msg: ai changed
      notify:
        - Restart service
        - verify config
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    assert await graph.apply_transform(second_id, fix_name_casing, {"rule_id": "L025", "path": second_id}) is True

    _, approved = graph.apply_approval_decisions({second_id: True})

    assert second_id in approved
    _, approved = graph.apply_approval_decisions({first_id: True, task_id: True})

    assert {first_id, task_id} <= approved
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Verify config"]
    assert "msg: ai changed" in task.yaml_lines


async def test_handler_rename_checks_approved_name_collision() -> None:
    """A pending AI rename cannot hide an approved handler name collision."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: Restart service
              ansible.builtin.service:
                name: db
                state: restarted
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    second = graph.get_node(second_id)
    assert second is not None
    second.record_state(0, "scanned")
    before_ai = second.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Reload service
      ansible.builtin.service:
        name: db
        state: restarted
    """)
    assert graph.apply_yaml(second_id, ai_yaml) is True
    graph.register_transform_edits(
        second_id,
        {second_id: TransformNodeEdit(before_ai, second.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    second.record_state(1, "transformed", source="ai")

    applied = await graph.apply_transform(first_id, fix_name_casing, {"rule_id": "L025", "path": first_id})

    assert applied is False
    first = graph.get_node(first_id)
    assert first is not None and first.name == "restart service"


async def test_sequential_approval_preserves_rebased_task_notify() -> None:
    """Approving a handler and its pending task edit in any order matches batch."""

    def _set_notify(mapping: CommentedMap, violation: ViolationDict) -> bool:
        mapping["notify"] = "restart service"
        return True

    for order in ("handler_first", "task_first", "batch"):
        graph = _build_play_graph(
            tasks=[
                textwrap.dedent("""\
                - name: Apply changes
                  ansible.builtin.debug:
                    msg: changed
                  notify: Reload service
                """),
            ],
            handlers=[
                textwrap.dedent("""\
                - name: restart service
                  ansible.builtin.service:
                    name: app
                    state: restarted
                """),
            ],
        )
        handler_id = f"{_PLAY_ID}/handlers[0]"
        task_id = f"{_PLAY_ID}/tasks[0]"
        task = graph.get_node(task_id)
        assert task is not None
        task.record_state(0, "scanned")

        assert await graph.apply_transform(task_id, _set_notify, {"rule_id": "L025", "path": task_id}) is True
        assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

        if order == "batch":
            graph.apply_approval_decisions({handler_id: True, task_id: True})
        elif order == "handler_first":
            _, approved = graph.apply_approval_decisions({handler_id: True})
            assert handler_id in approved
            _, approved = graph.apply_approval_decisions({task_id: True})
            assert task_id in approved
        else:
            _, approved = graph.apply_approval_decisions({task_id: True})
            assert task_id in approved
            _, approved = graph.apply_approval_decisions({handler_id: True})
            assert handler_id in approved

        task = graph.get_node(task_id)
        handler = graph.get_node(handler_id)
        assert task is not None and task.notify == ["Restart service"]
        assert handler is not None and handler.name == "Restart service"


async def test_approval_replays_accepted_mutator_once_when_earlier_group_pending() -> None:
    """A non-idempotent accepted mutator runs once while an earlier group is pending."""

    def _append_tag(mapping: CommentedMap, tag: str) -> bool:
        tags = mapping.get("tags")
        if isinstance(tags, list):
            tags.append(tag)
        else:
            mapping["tags"] = [tag]
        return True

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: First task
              ansible.builtin.debug:
                msg: first
            """),
            textwrap.dedent("""\
            - name: Shared task
              ansible.builtin.debug:
                msg: shared
            """),
        ],
        handlers=[],
    )
    owner_id = f"{_PLAY_ID}/tasks[0]"
    target_id = f"{_PLAY_ID}/tasks[1]"

    def _owner_transform(_task: CommentedMap, _violation: ViolationDict, session: TransformEditContext) -> bool:
        return bool(session.modify_node(target_id, lambda mapping: _append_tag(mapping, "first")))

    def _target_transform(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        return _append_tag(mapping, "second")

    assert await graph.apply_transform(owner_id, _owner_transform, {"rule_id": "L025", "path": owner_id}) is True
    assert await graph.apply_transform(target_id, _target_transform, {"rule_id": "L025", "path": target_id}) is True

    _, approved = graph.apply_approval_decisions({target_id: True})

    assert target_id in approved
    target = graph.get_node(target_id)
    assert target is not None
    assert target.yaml_lines.count("- first") == 1
    assert target.yaml_lines.count("- second") == 1
    assert target.yaml_lines.index("- first") < target.yaml_lines.index("- second")

    graph.apply_approval_decisions({owner_id: True})

    target = graph.get_node(target_id)
    assert target is not None
    assert target.yaml_lines.count("- first") == 1
    assert target.yaml_lines.count("- second") == 1
    assert target.yaml_lines.index("- first") < target.yaml_lines.index("- second")


async def test_accepted_notify_rewrite_survives_intervening_pending_edit() -> None:
    """Accepted handler rename rewrite is preserved across a pending task name edit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: apply changes
              ansible.builtin.debug:
                msg: changed
              notify: Reload service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")
    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: apply changes
      ansible.builtin.debug:
        msg: changed
      notify: restart service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    task.record_state(1, "transformed", source="ai")
    assert await graph.apply_transform(task_id, fix_name_casing, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    _, approved = graph.apply_approval_decisions({handler_id: True})

    assert handler_id in approved
    _, approved = graph.apply_approval_decisions({task_id: True})

    assert task_id in approved
    task = graph.get_node(task_id)
    handler = graph.get_node(handler_id)
    assert task is not None and task.notify == ["Restart service"]
    assert "name: Apply changes" in task.yaml_lines
    assert handler is not None and handler.name == "Restart service"


async def test_rejected_owner_edits_settle_together_for_proposal_accounting() -> None:
    """A rejected dependent rename rejects all edits represented by one node proposal."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.debug:
                msg: original
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    original_handler_yaml = handler.yaml_lines

    task_before = task.yaml_lines
    task_ai = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: changed
      notify: Reload service
    """)
    assert graph.apply_yaml(task_id, task_ai) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(task_before, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    task.record_state(1, "transformed", source="ai")

    handler_before = handler.yaml_lines
    handler_ai = textwrap.dedent("""\
    - name: restart service
      ansible.builtin.debug:
        msg: ai changed
    """)
    assert graph.apply_yaml(handler_id, handler_ai) is True
    graph.register_transform_edits(
        handler_id,
        {handler_id: TransformNodeEdit(handler_before, handler.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    handler.record_state(1, "transformed", source="ai")
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: False})

    assert {handler_id, task_id} <= rejected
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.yaml_lines == original_handler_yaml
    assert task is not None and task.notify == ["restart service"]


async def test_noninteractive_ai_dependent_handler_rename_not_published() -> None:
    """Auto-approval holds a rename coupled to a pending AI notify edit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    before_ai = task.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: changed
      notify: Restart service
    """)
    assert graph.apply_yaml(task_id, ai_yaml) is True
    graph.register_transform_edits(
        task_id,
        {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    task.record_state(1, "transformed", source="ai")

    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler.record_state(1, "transformed", source="deterministic")

    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler_approved = next((s for s in reversed(handler.progression) if s.approved), handler.progression[0])
    task_approved = next((s for s in reversed(task.progression) if s.approved), task.progression[0])
    assert "name: restart service" in handler_approved.yaml_lines
    assert "name: Restart service" not in handler_approved.yaml_lines
    assert "notify: restart service" in task_approved.yaml_lines
    assert "notify: Restart service" not in task_approved.yaml_lines

    _, approved = graph.apply_approval_decisions({task_id: True})

    assert handler_id in approved
    assert task_id in approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Restart service"]
    handler_approved = next(s for s in reversed(handler.progression) if s.approved)
    task_approved = next(s for s in reversed(task.progression) if s.approved)
    assert "name: Restart service" in handler_approved.yaml_lines
    assert "notify: Restart service" in task_approved.yaml_lines


async def test_noninteractive_post_ai_cleanup_remains_unapproved() -> None:
    """Post-AI cleanup and its notify edit stay pending until the AI edit is accepted."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: Reload service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler_id = f"{_PLAY_ID}/handlers[0]"
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler.record_state(0, "scanned")
    task.record_state(0, "scanned")
    baseline_handler = handler.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: restart service
      ansible.builtin.service:
        name: app
        state: restarted
    """)
    assert graph.apply_yaml(handler_id, ai_yaml) is True
    graph.register_transform_edits(
        handler_id,
        {handler_id: TransformNodeEdit(baseline_handler, ai_yaml)},
        source="ai",
        depends_on_ai=False,
    )
    handler.record_state(1, "transformed", source="ai")
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    handler.record_state(1, "transformed", source="deterministic")
    task.record_state(1, "transformed", source="deterministic")

    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and task is not None
    handler_approved = next((s for s in reversed(handler.progression) if s.approved), handler.progression[0])
    task_approved = next((s for s in reversed(task.progression) if s.approved), task.progression[0])
    assert "name: Reload service" in handler_approved.yaml_lines
    assert "name: restart service" not in handler_approved.yaml_lines
    assert "name: Restart service" not in handler_approved.yaml_lines
    assert "notify: restart service" in task_approved.yaml_lines
    assert "notify: Restart service" not in task_approved.yaml_lines

    _, approved = graph.apply_approval_decisions({handler_id: True})

    assert task_id in approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Restart service"]
    handler_approved = next(s for s in reversed(handler.progression) if s.approved)
    task_approved = next(s for s in reversed(task.progression) if s.approved)
    assert "name: Restart service" in handler_approved.yaml_lines
    assert "notify: Restart service" in task_approved.yaml_lines


async def test_pending_notify_edit_survives_approving_later_rename() -> None:
    """A pending notify rewrite is kept when a later rename is approved first."""

    def _set_first_notify(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, list):
            notify[0] = "restart service"
            return True
        return False

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - Reload service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert await graph.apply_transform(task_id, _set_first_notify, {"rule_id": "L025", "path": task_id}) is True
    assert (
        await graph.apply_transform(first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id})
        is True
    )
    assert (
        await graph.apply_transform(second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id})
        is True
    )

    _, approved = graph.apply_approval_decisions({second_handler_id: True})
    assert second_handler_id in approved

    _, approved = graph.apply_approval_decisions({task_id: True, first_handler_id: True})
    assert {task_id, first_handler_id} <= approved
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Verify config"]


async def test_rejecting_task_edit_leaves_earlier_pending_notify_unchanged() -> None:
    """Rejecting an earlier task edit keeps the original notify target unchanged."""

    def _set_first_notify(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, list):
            notify[0] = "restart service"
            return True
        return False

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - Reload service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert await graph.apply_transform(task_id, _set_first_notify, {"rule_id": "L025", "path": task_id}) is True
    assert (
        await graph.apply_transform(first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id})
        is True
    )
    assert (
        await graph.apply_transform(second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id})
        is True
    )

    _, approved = graph.apply_approval_decisions({second_handler_id: True})
    assert second_handler_id in approved

    _, approved = graph.apply_approval_decisions({task_id: False, first_handler_id: True})
    assert first_handler_id in approved
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Reload service", "Verify config"]
    assert "- Reload service" in task.yaml_lines
    assert "- restart service" not in task.yaml_lines


async def test_accepted_rewrite_survives_earlier_group_change() -> None:
    """An accepted notify rewrite is preserved when an earlier pending edit settles."""

    def _set_first_notify(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, list):
            notify[0] = "restart service"
            return True
        return False

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - Reload service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert (
        await graph.apply_transform(second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id})
        is True
    )
    assert await graph.apply_transform(task_id, _set_first_notify, {"rule_id": "L025", "path": task_id}) is True
    assert (
        await graph.apply_transform(first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id})
        is True
    )

    _, approved = graph.apply_approval_decisions({first_handler_id: True})
    assert first_handler_id in approved
    _, approved = graph.apply_approval_decisions({second_handler_id: True})
    assert second_handler_id in approved
    _, approved = graph.apply_approval_decisions({task_id: True})

    assert task_id in approved
    task = graph.get_node(task_id)
    assert task is not None
    assert task.notify == ["Restart service", "Verify config"]


async def test_handler_rename_skips_templated_notify_scalar_and_list() -> None:
    """Handler rename is skipped when scope notify entries use Jinja templates."""
    task_fragments = (
        '- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n  notify: "{{ handler_to_run }}"\n',
        '- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n  notify:\n    - "{{ handler_to_run }}"\n',
    )
    for task_yaml in task_fragments:
        graph = _build_play_graph(
            tasks=[task_yaml],
            handlers=[
                textwrap.dedent("""\
                - name: restart service
                  ansible.builtin.service:
                    name: app
                    state: restarted
                """),
            ],
        )
        handler_id = f"{_PLAY_ID}/handlers[0]"
        task_id = f"{_PLAY_ID}/tasks[0]"

        applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

        assert applied is False
        handler = graph.get_node(handler_id)
        task = graph.get_node(task_id)
        assert handler is not None and handler.name == "restart service"
        assert task is not None and task.notify == ["{{ handler_to_run }}"]
        assert graph.dirty_nodes == frozenset()


async def test_handler_rename_depends_on_edit_making_approved_notify_safe() -> None:
    """Malformed approved notify lists require accepting the pending AI edit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    def _build() -> tuple[ContentGraph, str, str]:
        graph = _build_play_graph(
            tasks=[
                textwrap.dedent("""\
                - name: Render config
                  ansible.builtin.debug:
                    msg: changed
                  notify:
                    - restart service
                    - 42
                """),
            ],
            handlers=[
                textwrap.dedent("""\
                - name: restart service
                  ansible.builtin.debug:
                    msg: original
                """),
            ],
        )
        handler_id = f"{_PLAY_ID}/handlers[0]"
        task_id = f"{_PLAY_ID}/tasks[0]"
        handler = graph.get_node(handler_id)
        task = graph.get_node(task_id)
        assert handler is not None and task is not None
        handler.record_state(0, "scanned")
        task.record_state(0, "scanned")
        before_ai = task.yaml_lines
        ai_yaml = textwrap.dedent("""\
        - name: Render config
          ansible.builtin.debug:
            msg: changed
          notify: restart service
        """)
        assert graph.apply_yaml(task_id, ai_yaml) is True
        graph.register_transform_edits(
            task_id,
            {task_id: TransformNodeEdit(before_ai, task.yaml_lines)},
            source="ai",
            depends_on_ai=False,
        )
        task.record_state(1, "transformed", source="ai")
        return graph, handler_id, task_id

    graph, handler_id, task_id = _build()
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: False})

    assert handler_id in rejected
    assert not approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.yaml_lines == task.progression[0].yaml_lines
    assert "- 42" in task.yaml_lines

    graph, handler_id, task_id = _build()
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    rejected, approved = graph.apply_approval_decisions({handler_id: True, task_id: True})

    assert not rejected
    assert {handler_id, task_id} <= approved
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Restart service"]
    assert "- 42" not in task.yaml_lines


async def test_task_proposal_uses_own_group_diff_only() -> None:
    """Task proposal excludes notify rewrites controlled by the handler group."""
    from apme_engine.remediation.graph_engine import collect_tier1_proposals

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: apply changes
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.debug:
                msg: original
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task = graph.get_node(task_id)
    handler = graph.get_node(handler_id)
    assert task is not None and handler is not None
    task.record_state(0, "scanned")
    handler.record_state(0, "scanned")

    assert await graph.apply_transform(task_id, fix_name_casing, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True
    task.record_state(1, "transformed", source="deterministic")
    handler.record_state(1, "transformed", source="deterministic")

    proposals = {proposal.node_id: proposal for proposal in collect_tier1_proposals(graph)}

    task_proposal = proposals[task_id]
    handler_proposal = proposals[handler_id]
    assert "name: Apply changes" in task_proposal.after_yaml
    assert "notify: restart service" in task_proposal.after_yaml
    assert "notify: Restart service" not in task_proposal.after_yaml
    assert "name: Restart service" in handler_proposal.after_yaml
    assert len(handler_proposal.coupled_changes) == 1
    assert "notify: Restart service" in handler_proposal.coupled_changes[0].after_yaml


def test_accepted_dependency_resolves_before_implicit_acceptance() -> None:
    """An accepted group stays accepted when its dependency becomes implicit."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("- name: First\n  ansible.builtin.debug:\n    msg: one\n"),
            textwrap.dedent("- name: Second\n  ansible.builtin.debug:\n    msg: two\n"),
            textwrap.dedent("- name: Third\n  ansible.builtin.debug:\n    msg: three\n"),
        ],
        handlers=[],
    )
    first_id = f"{_PLAY_ID}/tasks[0]"
    second_id = f"{_PLAY_ID}/tasks[1]"
    third_id = f"{_PLAY_ID}/tasks[2]"
    group_ids: list[int] = []
    for node_id in (first_id, second_id, third_id):
        node = graph.get_node(node_id)
        assert node is not None
        before = node.yaml_lines
        after = (
            before.replace("msg: one", "msg: ONE").replace("msg: two", "msg: TWO").replace("msg: three", "msg: THREE")
        )
        assert graph.apply_yaml(node_id, after) is True
        dependencies = () if not group_ids else (group_ids[-1],)
        group = graph.register_transform_edits(
            node_id,
            {node_id: TransformNodeEdit(before, after)},
            source="deterministic",
            depends_on_ai=False,
            extra_dependencies=dependencies,
        )
        group_ids.append(group.group_id)

    rejected, approved = graph.apply_approval_decisions({first_id: True, third_id: True})

    assert not rejected
    assert {first_id, second_id, third_id} <= approved
    for node_id, expected in ((first_id, "ONE"), (second_id, "TWO"), (third_id, "THREE")):
        node = graph.get_node(node_id)
        assert node is not None and f"msg: {expected}" in node.yaml_lines


def test_accepted_group_rejected_when_dependency_stays_undecided() -> None:
    """An accepted group is rejected when its dependency remains undecided."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("- name: First\n  ansible.builtin.debug:\n    msg: one\n"),
            textwrap.dedent("- name: Second\n  ansible.builtin.debug:\n    msg: two\n"),
        ],
        handlers=[],
    )
    first_id = f"{_PLAY_ID}/tasks[0]"
    second_id = f"{_PLAY_ID}/tasks[1]"
    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    assert first is not None and second is not None
    first_before = first.yaml_lines
    second_before = second.yaml_lines
    first_after = first_before.replace("msg: one", "msg: ONE")
    second_after = second_before.replace("msg: two", "msg: TWO")
    first_group = graph.register_transform_edits(
        first_id,
        {first_id: TransformNodeEdit(first_before, first_after)},
        source="deterministic",
        depends_on_ai=False,
    )
    assert graph.apply_yaml(first_id, first_after) is True
    assert graph.apply_yaml(second_id, second_after) is True
    graph.register_transform_edits(
        second_id,
        {second_id: TransformNodeEdit(second_before, second_after)},
        source="deterministic",
        depends_on_ai=False,
        extra_dependencies=(first_group.group_id,),
    )

    rejected, approved = graph.apply_approval_decisions({second_id: True})

    assert second_id in rejected
    assert not approved
    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    assert first is not None and first.yaml_lines == first_after
    assert second is not None and second.yaml_lines == second_before


async def test_blocked_progression_keeps_second_handler_rename_unsettled() -> None:
    """A pending AI edit blocking one rename also blocks a second coupled rename."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.debug:
                msg: original
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task = graph.get_node(task_id)
    first = graph.get_node(first_handler_id)
    second = graph.get_node(second_handler_id)
    assert task is not None and first is not None and second is not None
    for node in (task, first, second):
        node.record_state(0, "scanned")

    before_ai = first.yaml_lines
    ai_yaml = before_ai.replace("msg: original", "msg: ai changed")
    assert graph.apply_yaml(first_handler_id, ai_yaml) is True
    graph.register_transform_edits(
        first_handler_id,
        {first_handler_id: TransformNodeEdit(before_ai, first.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    first.record_state(1, "transformed", source="ai")

    assert (
        await graph.apply_transform(first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id})
        is True
    )
    assert (
        await graph.apply_transform(second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id})
        is True
    )
    for node in (first, second, task):
        node.record_state(1, "transformed", source="deterministic")

    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    second_approved = next((s for s in reversed(second.progression) if s.approved), second.progression[0])
    task_approved = next((s for s in reversed(task.progression) if s.approved), task.progression[0])
    assert "name: verify config" in second_approved.yaml_lines
    assert "name: Verify config" not in second_approved.yaml_lines
    assert "- restart service" in task_approved.yaml_lines
    assert "- Restart service" not in task_approved.yaml_lines
    assert graph.transform_groups_containing(first_handler_id)
    assert graph.transform_groups_containing(second_handler_id)


async def test_unblocked_two_handler_renames_auto_approve_together() -> None:
    """Without a blocked member both handler renames still auto-approve."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Apply changes
              ansible.builtin.debug:
                msg: changed
              notify:
                - restart service
                - verify config
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.debug:
                msg: original
            """),
            textwrap.dedent("""\
            - name: verify config
              ansible.builtin.debug:
                msg: verified
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    first_handler_id = f"{_PLAY_ID}/handlers[0]"
    second_handler_id = f"{_PLAY_ID}/handlers[1]"
    task = graph.get_node(task_id)
    first = graph.get_node(first_handler_id)
    second = graph.get_node(second_handler_id)
    assert task is not None and first is not None and second is not None
    for node in (task, first, second):
        node.record_state(0, "scanned")

    assert (
        await graph.apply_transform(first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id})
        is True
    )
    assert (
        await graph.apply_transform(second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id})
        is True
    )
    for node in (first, second, task):
        node.record_state(1, "transformed", source="deterministic")

    graph.approve_pending(source_filter="deterministic")
    graph.prune_transform_groups()

    first_approved = next((s for s in reversed(first.progression) if s.approved), first.progression[0])
    second_approved = next((s for s in reversed(second.progression) if s.approved), second.progression[0])
    task_approved = next((s for s in reversed(task.progression) if s.approved), task.progression[0])
    assert "name: Restart service" in first_approved.yaml_lines
    assert "name: Verify config" in second_approved.yaml_lines
    assert "- Restart service" in task_approved.yaml_lines
    assert "- Verify config" in task_approved.yaml_lines
    assert not graph.transform_groups_containing(task_id)


async def test_pending_notify_edit_retained_when_masked_by_other_pending() -> None:
    """A pending handler rewrite survives while another pending edit masks it."""

    def _set_first_notify(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, list):
            notify[0] = "Reload service"
            return True
        return False

    async def _build() -> tuple[ContentGraph, str, str, str]:
        graph = _build_play_graph(
            tasks=[
                textwrap.dedent("""\
                - name: Apply changes
                  ansible.builtin.debug:
                    msg: changed
                  notify:
                    - restart service
                    - verify config
                """),
            ],
            handlers=[
                textwrap.dedent("""\
                - name: restart service
                  ansible.builtin.debug:
                    msg: original
                """),
                textwrap.dedent("""\
                - name: verify config
                  ansible.builtin.debug:
                    msg: verified
                """),
            ],
        )
        task_id = f"{_PLAY_ID}/tasks[0]"
        first_handler_id = f"{_PLAY_ID}/handlers[0]"
        second_handler_id = f"{_PLAY_ID}/handlers[1]"
        assert (
            await graph.apply_transform(
                first_handler_id, fix_name_casing, {"rule_id": "L025", "path": first_handler_id}
            )
            is True
        )
        assert await graph.apply_transform(task_id, _set_first_notify, {"rule_id": "L025", "path": task_id}) is True
        assert (
            await graph.apply_transform(
                second_handler_id, fix_name_casing, {"rule_id": "L025", "path": second_handler_id}
            )
            is True
        )
        _, approved = graph.apply_approval_decisions({second_handler_id: True})
        assert second_handler_id in approved
        return graph, task_id, first_handler_id, second_handler_id

    graph, task_id, first_handler_id, _ = await _build()
    _, approved = graph.apply_approval_decisions({task_id: False, first_handler_id: True})

    assert first_handler_id in approved
    task = graph.get_node(task_id)
    first_handler = graph.get_node(first_handler_id)
    assert task is not None and task.notify == ["Restart service", "Verify config"]
    assert first_handler is not None and first_handler.name == "Restart service"

    graph, task_id, first_handler_id, _ = await _build()
    rejected, approved = graph.apply_approval_decisions({task_id: True, first_handler_id: True})

    assert not rejected
    assert {task_id, first_handler_id} <= approved
    task = graph.get_node(task_id)
    first_handler = graph.get_node(first_handler_id)
    assert task is not None and task.notify == ["Reload service", "Verify config"]
    assert first_handler is not None and first_handler.name == "Restart service"


async def test_approve_pending_invalidates_cached_handler_collision() -> None:
    """Approving a pending rename clears a cached collision with the approved baseline."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
            textwrap.dedent("""\
            - name: Restart service
              ansible.builtin.service:
                name: db
                state: restarted
            """),
        ],
    )
    first_id = f"{_PLAY_ID}/handlers[0]"
    second_id = f"{_PLAY_ID}/handlers[1]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    second = graph.get_node(second_id)
    assert second is not None
    second.record_state(0, "scanned")
    before_ai = second.yaml_lines
    ai_yaml = textwrap.dedent("""\
    - name: Reload service
      ansible.builtin.service:
        name: db
        state: restarted
    """)
    assert graph.apply_yaml(second_id, ai_yaml) is True
    graph.register_transform_edits(
        second_id,
        {second_id: TransformNodeEdit(before_ai, second.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    second.record_state(1, "transformed", source="ai")

    assert await graph.apply_transform(first_id, fix_name_casing, {"rule_id": "L025", "path": first_id}) is False
    assert graph.approve_pending() > 0
    revision = graph.content_revision
    assert graph.approve_pending() == 0
    assert graph.content_revision == revision
    assert await graph.apply_transform(first_id, fix_name_casing, {"rule_id": "L025", "path": first_id}) is True

    first = graph.get_node(first_id)
    second = graph.get_node(second_id)
    task = graph.get_node(task_id)
    assert first is not None and first.name == "Restart service"
    assert second is not None and second.name == "Reload service"
    assert task is not None and task.notify == ["Restart service"]


async def test_accepted_handler_rename_survives_pending_list_notify_edits() -> None:
    """A rename accepted before pending list edits still rewrites their new target."""

    def _wrap_notify(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, str):
            mapping["notify"] = [notify]
            return True
        return False

    def _append_restart(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        notify = mapping.get("notify")
        if isinstance(notify, list):
            notify.append("restart service")
            return True
        return False

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              notify: Reload service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert await graph.apply_transform(task_id, _wrap_notify, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(task_id, _append_restart, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    _, approved = graph.apply_approval_decisions({handler_id: True})
    assert handler_id in approved
    _, approved = graph.apply_approval_decisions({task_id: True})
    assert task_id in approved

    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None and task.notify == ["Reload service", "Restart service"]
    assert "- Reload service" in task.yaml_lines
    assert "- Restart service" in task.yaml_lines
    assert "- restart service" not in task.yaml_lines


async def test_rejecting_masked_pending_snapshot_preserves_accepted_state() -> None:
    """Rejecting a masked snapshot keeps the accepted final baseline."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Target task
              ansible.builtin.debug:
                msg: original
            """),
            textwrap.dedent("""\
            - name: Owner task
              ansible.builtin.debug:
                msg: owner
            """),
        ],
        handlers=[],
    )
    target_id = f"{_PLAY_ID}/tasks[0]"
    owner_id = f"{_PLAY_ID}/tasks[1]"
    target = graph.get_node(target_id)
    assert target is not None
    target.record_state(0, "scanned")
    before_ai = target.yaml_lines
    ai_yaml = before_ai.replace("msg: original", "msg: draft")
    assert graph.apply_yaml(target_id, ai_yaml) is True
    graph.register_transform_edits(
        target_id,
        {target_id: TransformNodeEdit(before_ai, target.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    target.record_state(1, "transformed", source="ai")

    def _finalize(mapping: CommentedMap) -> bool:
        module = mapping.get("ansible.builtin.debug")
        if isinstance(module, dict) and module.get("msg") != "final":
            module["msg"] = "final"
            return True
        return False

    def _owner_transform(
        _mapping: CommentedMap,
        _violation: ViolationDict,
        session: TransformEditContext,
    ) -> bool:
        return session.modify_node(target_id, _finalize)

    assert await graph.apply_transform(owner_id, _owner_transform, {"rule_id": "L025", "path": owner_id}) is True
    rejected, approved = graph.apply_approval_decisions({owner_id: True})
    assert not rejected
    assert owner_id in approved
    assert target_id in approved
    target = graph.get_node(target_id)
    assert target is not None and "msg: final" in target.yaml_lines

    rejected, approved = graph.apply_approval_decisions({target_id: False})
    assert target_id in rejected
    assert not approved
    target = graph.get_node(target_id)
    assert target is not None
    assert "msg: final" in target.yaml_lines
    assert "msg: original" not in target.yaml_lines

    unmasked = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Target task
              ansible.builtin.debug:
                msg: original
            """),
        ],
        handlers=[],
    )
    unmasked_id = f"{_PLAY_ID}/tasks[0]"
    unmasked_target = unmasked.get_node(unmasked_id)
    assert unmasked_target is not None
    unmasked_before = unmasked_target.yaml_lines
    assert unmasked.apply_yaml(unmasked_id, unmasked_before.replace("msg: original", "msg: draft")) is True
    unmasked.register_transform_edits(
        unmasked_id,
        {unmasked_id: TransformNodeEdit(unmasked_before, unmasked_target.yaml_lines)},
        source="ai",
        depends_on_ai=False,
    )
    _, approved = unmasked.apply_approval_decisions({unmasked_id: True})
    assert unmasked_id in approved
    unmasked_target = unmasked.get_node(unmasked_id)
    assert unmasked_target is not None and "msg: draft" in unmasked_target.yaml_lines


def test_related_only_group_owner_verdict_follows_owned_decisions() -> None:
    """Owners whose groups edit only related nodes report their settled verdict."""
    from apme_engine.graph.content_graph import TransformNodeEdit

    tasks = [
        textwrap.dedent("- name: Owner one\n  ansible.builtin.debug:\n    msg: one\n"),
        textwrap.dedent("- name: Owner two\n  ansible.builtin.debug:\n    msg: two\n"),
        textwrap.dedent("- name: Target one\n  ansible.builtin.debug:\n    msg: a\n"),
        textwrap.dedent("- name: Target two\n  ansible.builtin.debug:\n    msg: b\n"),
    ]
    owner_id = f"{_PLAY_ID}/tasks[0]"
    blocked_owner_id = f"{_PLAY_ID}/tasks[1]"
    target_id = f"{_PLAY_ID}/tasks[2]"
    blocked_target_id = f"{_PLAY_ID}/tasks[3]"

    graph = _build_play_graph(tasks=tasks, handlers=[])
    target = graph.get_node(target_id)
    assert target is not None
    graph.register_transform_edits(
        owner_id,
        {target_id: TransformNodeEdit(target.yaml_lines, target.yaml_lines.replace("msg: a", "msg: A"))},
        source="deterministic",
        depends_on_ai=False,
    )
    rejected, approved = graph.apply_approval_decisions({owner_id: True})
    assert not rejected
    assert {owner_id, target_id} <= approved

    graph = _build_play_graph(tasks=tasks, handlers=[])
    target = graph.get_node(target_id)
    blocked_target = graph.get_node(blocked_target_id)
    assert target is not None and blocked_target is not None
    first_group = graph.register_transform_edits(
        owner_id,
        {target_id: TransformNodeEdit(target.yaml_lines, target.yaml_lines.replace("msg: a", "msg: A"))},
        source="deterministic",
        depends_on_ai=False,
    )
    graph.register_transform_edits(
        blocked_owner_id,
        {
            blocked_target_id: TransformNodeEdit(
                blocked_target.yaml_lines, blocked_target.yaml_lines.replace("msg: b", "msg: B")
            )
        },
        source="deterministic",
        depends_on_ai=False,
        extra_dependencies=(first_group.group_id,),
    )
    rejected, approved = graph.apply_approval_decisions({owner_id: False, blocked_owner_id: True})
    assert owner_id in rejected
    assert blocked_owner_id in rejected
    assert not approved


async def test_handler_rename_skips_escaped_templated_notify_key() -> None:
    """A YAML-escaped notify key still triggers the templated-notify guard."""
    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: Render config
              ansible.builtin.debug:
                msg: changed
              "not\\u0069fy": "{{ handler_to_run }}"
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["{{ handler_to_run }}"]


def test_escaped_notify_key_is_parsed_for_rewrite_checks() -> None:
    """Escaped notify keys are decoded before approved-snapshot safety checks."""
    from apme_engine.remediation.transforms.L025_name_casing import (
        _notify_entries_from_yaml,
        _notify_rewrite_safe_from_yaml,
    )

    templated = (
        '- name: Render config\n  ansible.builtin.debug:\n    msg: changed\n  "not\\u0069fy": "{{ handler_to_run }}"\n'
    )
    assert _notify_entries_from_yaml(templated) == ["{{ handler_to_run }}"]

    malformed = '- name: Render config\n  "not\\u0069fy":\n    - restart service\n    - 42\n'
    assert _notify_rewrite_safe_from_yaml(malformed, {"restart service"}) is False


async def test_static_role_handler_rename_updates_play_owned_qualified_notify(tmp_path: Path) -> None:
    """Play-owned tasks notifying a statically loaded role handler stay aligned.

    Args:
        tmp_path: Temporary directory for the role and playbook.
    """
    role_dir = tmp_path / "roles" / "ns.col.web"
    (role_dir / "tasks").mkdir(parents=True)
    (role_dir / "handlers").mkdir(parents=True)
    (role_dir / "tasks" / "main.yml").write_text(
        '- name: Role task\n  ansible.builtin.debug:\n    msg: role\n  notify: "ns.col.web : restart service"\n'
    )
    (role_dir / "handlers" / "main.yml").write_text(
        "- name: restart service\n  ansible.builtin.service:\n    name: app\n    state: restarted\n"
    )
    source = textwrap.dedent("""\
    - name: Deploy app
      hosts: all
      roles:
        - role: ns.col.web
      tasks:
        - name: Play task
          ansible.builtin.debug:
            msg: play
          notify: "ns.col.web : restart service"
    """)
    (tmp_path / "site.yml").write_text(source)
    repository = load_repository(str(tmp_path), use_ansible_doc=False, load_children=True)
    definitions = {
        "playbooks": repository.playbooks,
        "taskfiles": repository.taskfiles,
        "roles": repository.roles,
    }
    graph = GraphBuilder({"root": {"definitions": definitions}}, {}).build()
    handler = next(node for node in graph.nodes(NodeType.HANDLER) if node.name == "restart service")
    play_task = next(node for node in graph.nodes(NodeType.TASK) if node.name == "Play task")
    role_task = next(node for node in graph.nodes(NodeType.TASK) if node.name == "Role task")

    applied = await graph.apply_transform(
        handler.node_id, fix_name_casing, {"rule_id": "L025", "path": handler.node_id}
    )

    assert applied is True
    updated_handler = graph.get_node(handler.node_id)
    updated_play_task = graph.get_node(play_task.node_id)
    updated_role_task = graph.get_node(role_task.node_id)
    assert updated_handler is not None and updated_handler.name == "Restart service"
    assert updated_play_task is not None and updated_play_task.notify == ["ns.col.web : Restart service"]
    assert updated_role_task is not None and updated_role_task.notify == ["ns.col.web : Restart service"]


async def test_handler_rename_skips_templated_notify_resolved_from_anchor() -> None:
    """Resolved templated notify values guard renames even when raw YAML has aliases."""
    graph = _build_play_graph(
        tasks=[],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    task_id = f"{_PLAY_ID}/tasks[0]"
    task_yaml = textwrap.dedent("""\
    - name: Render config
      ansible.builtin.debug:
        msg: changed
      notify: *handler_target
    """)
    task_node = ContentNode(
        identity=NodeIdentity(path=task_id, node_type=NodeType.TASK),
        file_path="site.yml",
        name="Render config",
        notify=["{{ handler_to_run }}"],
        yaml_lines=task_yaml,
        scope=NodeScope.OWNED,
    )
    graph.add_node(task_node)
    graph.add_edge(_PLAY_ID, task_id, EdgeType.CONTAINS, position=0)
    handler_id = f"{_PLAY_ID}/handlers[0]"

    applied = await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id})

    assert applied is False
    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "restart service"
    assert task is not None and task.notify == ["{{ handler_to_run }}"]
    assert task.yaml_lines == task_yaml


async def test_accepted_notify_rewrite_survives_approval_changing_replay_base() -> None:
    """Accepted handler notify rewrite survives later task approval changing its base."""

    def _rename_task(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        mapping["name"] = "Apply changes"
        return True

    def _replace_notify_with_list(mapping: CommentedMap, _violation: ViolationDict) -> bool:
        mapping["notify"] = ["restart service"]
        return True

    graph = _build_play_graph(
        tasks=[
            textwrap.dedent("""\
            - name: apply changes
              ansible.builtin.debug:
                msg: changed
              notify: restart service
            """),
        ],
        handlers=[
            textwrap.dedent("""\
            - name: restart service
              ansible.builtin.service:
                name: app
                state: restarted
            """),
        ],
    )
    handler_id = f"{_PLAY_ID}/handlers[0]"
    task_id = f"{_PLAY_ID}/tasks[0]"
    task = graph.get_node(task_id)
    assert task is not None
    task.record_state(0, "scanned")

    assert await graph.apply_transform(task_id, _rename_task, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(task_id, _replace_notify_with_list, {"rule_id": "L025", "path": task_id}) is True
    assert await graph.apply_transform(handler_id, fix_name_casing, {"rule_id": "L025", "path": handler_id}) is True

    _, approved = graph.apply_approval_decisions({handler_id: True})
    assert handler_id in approved
    _, approved = graph.apply_approval_decisions({task_id: True})
    assert task_id in approved

    handler = graph.get_node(handler_id)
    task = graph.get_node(task_id)
    assert handler is not None and handler.name == "Restart service"
    assert task is not None
    assert task.notify == ["Restart service"]
    assert "- Restart service" in task.yaml_lines
