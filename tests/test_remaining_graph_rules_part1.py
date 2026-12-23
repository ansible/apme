"""Unit and integration tests for Phase 2J+K GraphRules.

Covers L056, R401, R402, R404, collection metadata rules (L087, L088,
L096, L103-L105), and plugin/schema rules (L089, L090, L095).
"""

from __future__ import annotations

import pytest

from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import (
    ContentGraph,
    ContentNode,
    EdgeType,
    NodeIdentity,
    NodeScope,
    NodeType,
)
from apme_engine.graph.rules.L056_sanity_graph import SanityGraphRule
from apme_engine.graph.rules.L087_collection_license_graph import CollectionLicenseGraphRule
from apme_engine.graph.rules.L088_collection_readme_graph import CollectionReadmeGraphRule
from apme_engine.graph.rules.L096_meta_runtime_graph import MetaRuntimeGraphRule
from apme_engine.graph.rules.R401_list_all_inbound_src_graph import ListAllInboundSrcGraphRule


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        file_path: Source file path.
        line_start: Starting line number.
        path: YAML path identity.

    Returns:
        Tuple of ``(graph, task_node_id)``.
    """
    g = ContentGraph()
    pb = ContentNode(
        identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    play = ContentNode(
        identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
        file_path="site.yml",
        scope=NodeScope.OWNED,
    )
    task = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.TASK),
        file_path=file_path,
        line_start=line_start,
        module=module,
        module_options=module_options or {},
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


def _playbook_node_id(g: ContentGraph) -> str:
    """Return the node_id of the first PLAYBOOK node.

    Args:
        g: ContentGraph to search.

    Returns:
        Node ID string.

    Raises:
        ValueError: If no PLAYBOOK node exists in the graph.
    """
    for node in g.nodes(NodeType.PLAYBOOK):
        return node.node_id
    raise ValueError("No PLAYBOOK node found")


def _make_collection(
    *,
    path: str = "mycollection/galaxy.yml",
    file_path: str = "mycollection/galaxy.yml",
    line_start: int = 1,
    collection_files: list[str] | None = None,
    collection_metadata: YAMLDict | None = None,
    collection_meta_runtime: YAMLDict | None = None,
) -> tuple[ContentGraph, str]:
    """Build a graph with a single owned COLLECTION node.

    Args:
        path: Node identity path.
        file_path: galaxy.yml path for location metadata.
        line_start: Starting line in ``file_path``.
        collection_files: Relative paths inside the collection.
        collection_metadata: Parsed galaxy.yml mapping.
        collection_meta_runtime: Parsed meta/runtime.yml mapping.

    Returns:
        Tuple of ``(graph, collection_node_id)``.
    """
    g = ContentGraph()
    node = ContentNode(
        identity=NodeIdentity(path=path, node_type=NodeType.COLLECTION),
        file_path=file_path,
        line_start=line_start,
        collection_files=list(collection_files or []),
        collection_metadata=dict(collection_metadata or {}),
        collection_meta_runtime=dict(collection_meta_runtime or {}),
        scope=NodeScope.OWNED,
    )
    g.add_node(node)
    return g, node.node_id


class TestL056SanityGraphRule:
    """Tests for L056 SanityGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> SanityGraphRule:
        """Create a rule instance.

        Returns:
            A SanityGraphRule.
        """
        return SanityGraphRule()

    def test_git_path_triggers(self, rule: SanityGraphRule) -> None:
        """File path containing ``.git/`` triggers violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(file_path="project/.git/hooks/pre-commit")
        assert rule.match(g, nid)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail["path"] == "project/.git/hooks/pre-commit"

    def test_pycache_path_triggers(self, rule: SanityGraphRule) -> None:
        """File path containing ``__pycache__`` triggers violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(file_path="roles/myrole/__pycache__/module.cpython-311.pyc")
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_normal_path_passes(self, rule: SanityGraphRule) -> None:
        """Normal playbook path does not trigger.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(file_path="playbooks/site.yml")
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_ansible_dir_triggers(self, rule: SanityGraphRule) -> None:
        """Path containing ``/.ansible/`` triggers.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(file_path="/home/user/.ansible/tmp/task.yml")
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("file_path", "expected"),
        [
            ("__pycache__/playbook.yml", True),
            (".ansible/playbook.yml", True),
            (".git/hooks/pre-commit", True),
            ("playbook.yml", False),
            ("roles/ansible/tasks/main.yml", False),
        ],
    )
    def test_ignored_path_matrix(self, rule: SanityGraphRule, file_path: str, expected: bool) -> None:
        """Fixture-shaped paths hit only for documented ignore patterns.

        Relative ignored paths (as produced by a project scan) must match just
        like absolute ones, and the clean controls must stay clean.

        Args:
            rule: Rule instance under test.
            file_path: Source path to evaluate.
            expected: Whether the rule should flag ``file_path``.
        """
        g, nid = _make_task(file_path=file_path)
        assert rule.rule_id == "L056"
        assert rule.match(g, nid)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is expected
        if expected:
            assert result.detail is not None
            assert result.detail["path"] == file_path

    def test_role_node_matches(self, rule: SanityGraphRule) -> None:
        """ROLE nodes are matched by this rule.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        role = ContentNode(
            identity=NodeIdentity(path="roles/test", node_type=NodeType.ROLE),
            file_path="roles/test",
            scope=NodeScope.OWNED,
        )
        g.add_node(role)
        assert rule.match(g, role.node_id)

    def test_play_node_not_matched(self, rule: SanityGraphRule) -> None:
        """PLAY nodes are not matched.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        g.add_node(play)
        assert not rule.match(g, play.node_id)


class TestR401ListAllInboundSrcGraphRule:
    """Tests for R401 ListAllInboundSrcGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> ListAllInboundSrcGraphRule:
        """Create a rule instance.

        Returns:
            A ListAllInboundSrcGraphRule.
        """
        return ListAllInboundSrcGraphRule()

    def test_collects_inbound_sources(self, rule: ListAllInboundSrcGraphRule) -> None:
        """Playbook with inbound tasks collects their source URLs.

        Args:
            rule: Rule instance under test.
        """
        g = ContentGraph()
        pb = ContentNode(
            identity=NodeIdentity(path="site.yml", node_type=NodeType.PLAYBOOK),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        play = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]", node_type=NodeType.PLAY),
            file_path="site.yml",
            scope=NodeScope.OWNED,
        )
        t1 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[0]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=5,
            module="ansible.builtin.get_url",
            module_options={"url": "https://example.com/a.tar.gz", "dest": "/tmp/"},
            scope=NodeScope.OWNED,
        )
        t2 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[1]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=10,
            module="ansible.builtin.git",
            module_options={"repo": "https://github.com/org/repo.git", "dest": "/opt/code"},
            scope=NodeScope.OWNED,
        )
        t3 = ContentNode(
            identity=NodeIdentity(path="site.yml/plays[0]/tasks[2]", node_type=NodeType.TASK),
            file_path="site.yml",
            line_start=15,
            module="ansible.builtin.debug",
            module_options={"msg": "hello"},
            scope=NodeScope.OWNED,
        )
        g.add_node(pb)
        g.add_node(play)
        g.add_node(t1)
        g.add_node(t2)
        g.add_node(t3)
        g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, t1.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, t2.node_id, EdgeType.CONTAINS)
        g.add_edge(play.node_id, t3.node_id, EdgeType.CONTAINS)

        pb_id = pb.node_id
        assert rule.match(g, pb_id)
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        src_list = result.detail["inbound_src"]
        assert isinstance(src_list, list)
        assert len(src_list) == 2
        assert "https://example.com/a.tar.gz" in src_list
        assert "https://github.com/org/repo.git" in src_list

    def test_no_inbound_passes(self, rule: ListAllInboundSrcGraphRule) -> None:
        """Playbook with no inbound tasks does not trigger.

        Args:
            rule: Rule instance under test.
        """
        g, _ = _make_task(module="ansible.builtin.debug")
        pb_id = _playbook_node_id(g)
        assert rule.match(g, pb_id)
        result = rule.process(g, pb_id)
        assert result is not None
        assert result.verdict is False

    def test_task_not_matched(self, rule: ListAllInboundSrcGraphRule) -> None:
        """TASK nodes are not matched (only PLAYBOOK).

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task(module="ansible.builtin.get_url")
        assert not rule.match(g, nid)


class TestCollectionLicenseGraphRule:
    """Tests for L087 CollectionLicenseGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> CollectionLicenseGraphRule:
        """Create a rule instance.

        Returns:
            A CollectionLicenseGraphRule.
        """
        return CollectionLicenseGraphRule()

    def test_match_requires_collection_with_files(self, rule: CollectionLicenseGraphRule) -> None:
        """Match only when ``collection_files`` is non-empty.

        Args:
            rule: Rule instance under test.
        """
        g_empty, nid_empty = _make_collection(collection_files=[])
        assert not rule.match(g_empty, nid_empty)

        g_ok, nid_ok = _make_collection(collection_files=["README.md"])
        assert rule.match(g_ok, nid_ok)

    def test_violation_without_license(self, rule: CollectionLicenseGraphRule) -> None:
        """No LICENSE* or COPYING* basename → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["foo.txt", "roles/x/tasks/main.yml"])
        assert rule.match(g, nid)
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None

    def test_pass_with_license(self, rule: CollectionLicenseGraphRule) -> None:
        """Root-level LICENSE or COPYING passes (case-insensitive).

        Args:
            rule: Rule instance under test.
        """
        for name in ("LICENSE", "license.md", "COPYING", "copying.txt"):
            g, nid = _make_collection(collection_files=[name])
            result = rule.process(g, nid)
            assert result is not None
            assert result.verdict is False

    def test_nested_license_does_not_satisfy(self, rule: CollectionLicenseGraphRule) -> None:
        """``docs/LICENSE`` should not satisfy the root-level requirement.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["docs/LICENSE", "galaxy.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_task_node_process_none(self, rule: CollectionLicenseGraphRule) -> None:
        """``process`` on non-collection node returns None.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_task()
        assert rule.process(g, nid) is None


class TestCollectionReadmeGraphRule:
    """Tests for L088 CollectionReadmeGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> CollectionReadmeGraphRule:
        """Create a rule instance.

        Returns:
            A CollectionReadmeGraphRule.
        """
        return CollectionReadmeGraphRule()

    def test_violation_without_readme(self, rule: CollectionReadmeGraphRule) -> None:
        """No README* → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["galaxy.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_pass_with_readme(self, rule: CollectionReadmeGraphRule) -> None:
        """Root-level README* passes.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["docs/x.txt", "README.md"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False

    def test_nested_readme_does_not_satisfy(self, rule: CollectionReadmeGraphRule) -> None:
        """``docs/README.md`` should not satisfy the root-level requirement.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_files=["docs/README.md", "galaxy.yml"])
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True


class TestMetaRuntimeGraphRule:
    """Tests for L096 MetaRuntimeGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> MetaRuntimeGraphRule:
        """Create a rule instance.

        Returns:
            A MetaRuntimeGraphRule.
        """
        return MetaRuntimeGraphRule()

    def test_match_requires_runtime_dict(self, rule: MetaRuntimeGraphRule) -> None:
        """Match when ``collection_meta_runtime`` is non-empty.

        Args:
            rule: Rule instance under test.
        """
        g0, n0 = _make_collection(collection_meta_runtime={})
        assert not rule.match(g0, n0)
        g1, n1 = _make_collection(collection_meta_runtime={"foo": 1})
        assert rule.match(g1, n1)

    def test_violation_missing_requires_ansible(self, rule: MetaRuntimeGraphRule) -> None:
        """Missing ``requires_ansible`` key → violation.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_meta_runtime={"collections": {}})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is True

    def test_pass_with_requires_ansible(self, rule: MetaRuntimeGraphRule) -> None:
        """Present ``requires_ansible`` → pass.

        Args:
            rule: Rule instance under test.
        """
        g, nid = _make_collection(collection_meta_runtime={"requires_ansible": ">=2.14"})
        result = rule.process(g, nid)
        assert result is not None
        assert result.verdict is False
