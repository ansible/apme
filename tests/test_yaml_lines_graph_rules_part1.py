"""Unit tests for yaml_lines graph rules (Phase 2H)."""

from __future__ import annotations

from typing import cast

import pytest

from apme_engine.engine.models import YAMLDict
from apme_engine.graph.content_graph import ContentGraph, ContentNode, EdgeType, NodeIdentity, NodeScope, NodeType
from apme_engine.graph.rules.L040_no_tabs_graph import NoTabsGraphRule
from apme_engine.graph.rules.L041_key_order_graph import KeyOrderGraphRule
from apme_engine.graph.rules.L043_deprecated_bare_vars_graph import DeprecatedBareVarsGraphRule
from apme_engine.graph.rules.L051_jinja_graph import JinjaGraphRule
from apme_engine.graph.rules.L060_line_length_graph import LineLengthGraphRule
from apme_engine.graph.rules.L073_indentation_graph import IndentationGraphRule
from apme_engine.graph.rules.L076_ansible_facts_bracket_graph import AnsibleFactsBracketGraphRule
from apme_engine.graph.rules.L078_dot_notation_graph import DotNotationGraphRule
from apme_engine.graph.rules.L083_hardcoded_group_graph import HardcodedGroupGraphRule
from apme_engine.graph.rules.L091_bool_filter_graph import BoolFilterGraphRule
from apme_engine.graph.rules.L098_yaml_key_duplicates_graph import YamlKeyDuplicatesGraphRule
from apme_engine.graph.rules.L099_yaml_quoted_strings_graph import YamlQuotedStringsGraphRule
from apme_engine.graph.rules.M019_omap___pairs_yaml_tags_graph import OmapPairsYamlTagsGraphRule
from apme_engine.graph.rules.M020_vault_encrypted_tag_graph import VaultEncryptedTagGraphRule


def _make_task(
    *,
    module: str = "debug",
    module_options: YAMLDict | None = None,
    options: YAMLDict | None = None,
    name: str | None = None,
    yaml_lines: str = "",
    file_path: str = "site.yml",
    line_start: int = 10,
    path: str = "site.yml/plays[0]/tasks[0]",
) -> tuple[ContentGraph, str]:
    """Build a minimal playbook -> play -> task graph.

    Args:
        module: Module name as authored in YAML (short or FQCN).
        module_options: Module argument mapping.
        options: Task-level options (when, etc.).
        name: Optional task name.
        yaml_lines: Raw YAML source fragment for the task node.
        file_path: Source file path for the task.
        line_start: Starting line number.
        path: YAML path identity for the task node.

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
        name=name,
        module=module,
        module_options=module_options or {},
        options=options or {},
        yaml_lines=yaml_lines,
        scope=NodeScope.OWNED,
    )
    g.add_node(pb)
    g.add_node(play)
    g.add_node(task)
    g.add_edge(pb.node_id, play.node_id, EdgeType.CONTAINS)
    g.add_edge(play.node_id, task.node_id, EdgeType.CONTAINS)
    return g, task.node_id


class TestL040NoTabsGraphRule:
    """Tests for L040 NoTabsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> NoTabsGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return NoTabsGraphRule()

    def test_violation_tab_in_yaml(self, rule: NoTabsGraphRule) -> None:
        """Violation when a line contains a tab character.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: x\n\t- bad\n")
        assert rule.match(g, tid) is True
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("lines_with_tabs") == [2]

    def test_pass_no_tabs(self, rule: NoTabsGraphRule) -> None:
        """Pass when YAML uses spaces only.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: ok\n  debug:\n    msg: hi\n")
        assert rule.match(g, tid) is True
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL041KeyOrderGraphRule:
    """Tests for L041 KeyOrderGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> KeyOrderGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return KeyOrderGraphRule()

    def test_violation_module_before_name(self, rule: KeyOrderGraphRule) -> None:
        """Violation when ``name`` appears after the module key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        yaml_text = "- debug:\n    msg: x\n  name: Task\n"
        g, tid = _make_task(module="debug", yaml_lines=yaml_text)
        assert rule.match(g, tid) is True
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "name should appear before" in str(result.detail.get("message", ""))

    def test_pass_name_before_module(self, rule: KeyOrderGraphRule) -> None:
        """Pass when ``name`` precedes the module key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        yaml_text = "- name: Task\n  debug:\n    msg: x\n"
        g, tid = _make_task(module="debug", yaml_lines=yaml_text)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_no_name_key(self, rule: KeyOrderGraphRule) -> None:
        """Pass when there is no ``name`` key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        yaml_text = "- debug:\n    msg: only\n"
        g, tid = _make_task(module="debug", yaml_lines=yaml_text)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_fqcn_module_before_name(self, rule: KeyOrderGraphRule) -> None:
        """Violation when ``name`` appears after a FQCN module key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        yaml_text = "- ansible.builtin.package:\n    state: present\n  name: Install\n"
        g, tid = _make_task(
            module="ansible.builtin.package",
            yaml_lines=yaml_text,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        keys = result.detail.get("keys_order")
        assert isinstance(keys, list)
        assert "ansible.builtin.package" in keys
        assert "name" in keys


class TestL060LineLengthGraphRule:
    """Tests for L060 LineLengthGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> LineLengthGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return LineLengthGraphRule()

    def test_violation_line_over_160(self, rule: LineLengthGraphRule) -> None:
        """Violation when any line exceeds 160 characters.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        long_line = "k: " + "x" * 158 + "\n"
        g, tid = _make_task(yaml_lines=long_line)
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("long_lines")
        violations = cast(list[dict[str, object]], result.detail.get("violations"))
        assert violations == [
            {
                "file": "site.yml",
                "line": 10,
                "length": 161,
                "message": "line 10 too long (161>160 characters)",
            }
        ]

    def test_pass_short_lines(self, rule: LineLengthGraphRule) -> None:
        """Pass when all lines are within the limit.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: short\n  debug:\n    msg: ok\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL073IndentationGraphRule:
    """Tests for L073 IndentationGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> IndentationGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return IndentationGraphRule()

    def test_violation_odd_indent(self, rule: IndentationGraphRule) -> None:
        """Violation when leading space indent is not a multiple of two.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="   msg: odd\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        bad_lines = cast(list[int], result.detail.get("bad_indent_lines") or [])
        assert 1 in bad_lines

    def test_pass_even_indent(self, rule: IndentationGraphRule) -> None:
        """Pass when indentation uses multiples of two spaces.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="  msg: even\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL098YamlKeyDuplicatesGraphRule:
    """Tests for L098 YamlKeyDuplicatesGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> YamlKeyDuplicatesGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return YamlKeyDuplicatesGraphRule()

    def test_violation_duplicate_key_same_indent(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Violation when the same key appears twice at the same indent.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: first\nname: second\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "duplicate" in str(result.detail.get("duplicates", [])).lower()

    def test_pass_unique_keys(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Pass when mapping keys are unique at each indent.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: a\n  debug:\n    msg: x\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_repeated_keys_in_sequence_items(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Repeated keys in separate list mappings are not duplicates.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines=("loop:\n  - key: first\n    value: one\n  - key: second\n    value: two\n"))
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_repeated_key_in_same_sequence_item(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Repeated keys within one list mapping remain violations.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines=("loop:\n  - key: first\n    value: one\n    value: two\n"))
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "value" in str(result.detail.get("duplicates", []))

    def test_violation_repeated_key_in_inline_sequence_mapping(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Repeated keys in inline and nested sequence mappings remain violations.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines="- key: first\n  key: second\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "key" in str(result.detail.get("duplicates", []))

    def test_pass_repeated_keys_in_expanded_sequence_items(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Repeated keys in expanded list mappings are not duplicates.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines=("loop:\n  -\n    key: first\n  -\n    key: second\n"))
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_key_starting_with_hyphen(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """A mapping key beginning with a hyphen is not a sequence item.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines="-foo: first\nfoo: second\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_duplicate_key_after_indentless_sequence(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Duplicate keys after an indentless sequence item are still violations.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines="key: first\nitems:\n- value\nkey: second\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert "key" in str(result.detail.get("duplicates", []))

    def test_pass_repeated_keys_in_sibling_sequences(self, rule: YamlKeyDuplicatesGraphRule) -> None:
        """Repeated keys in sibling sequences at the same indent are not duplicates.

        Args:
            rule: Rule instance under test.

        Returns:
            None.
        """
        g, tid = _make_task(yaml_lines="a:\n- key: first\nb:\n- key: second\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL099YamlQuotedStringsGraphRule:
    """Tests for L099 YamlQuotedStringsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> YamlQuotedStringsGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return YamlQuotedStringsGraphRule()

    def test_violation_single_quoted_value(self, rule: YamlQuotedStringsGraphRule) -> None:
        """Violation for single-quoted scalar values.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: 'hello'\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("single_quoted_lines") == [1]

    def test_pass_double_quoted_value(self, rule: YamlQuotedStringsGraphRule) -> None:
        """Pass when values use double quotes or are unquoted.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "hello"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestM019OmapPairsYamlTagsGraphRule:
    """Tests for M019 OmapPairsYamlTagsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> OmapPairsYamlTagsGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return OmapPairsYamlTagsGraphRule()

    def test_violation_omap_tag(self, rule: OmapPairsYamlTagsGraphRule) -> None:
        """Violation when deprecated ``!!omap`` appears.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="data: !!omap []\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        tags = cast(list[str], result.detail.get("tags") or [])
        assert "!!omap" in tags

    def test_pass_no_deprecated_tags(self, rule: OmapPairsYamlTagsGraphRule) -> None:
        """Pass when no ``!!omap`` / ``!!pairs`` tags are present.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: plain\n  debug:\n    msg: ok\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestM020VaultEncryptedTagGraphRule:
    """Tests for M020 VaultEncryptedTagGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> VaultEncryptedTagGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return VaultEncryptedTagGraphRule()

    def test_violation_vault_encrypted_tag(self, rule: VaultEncryptedTagGraphRule) -> None:
        """Violation when ``!vault-encrypted`` appears.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="secret: !vault-encrypted |\n  abc\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        assert result.detail.get("replacement") == "!vault"

    def test_pass_no_vault_encrypted(self, rule: VaultEncryptedTagGraphRule) -> None:
        """Pass when ``!vault-encrypted`` is absent.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="secret: !vault |\n  data\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL043DeprecatedBareVarsGraphRule:
    """Tests for L043 DeprecatedBareVarsGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> DeprecatedBareVarsGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return DeprecatedBareVarsGraphRule()

    def test_violation_bare_with_items(self, rule: DeprecatedBareVarsGraphRule) -> None:
        """Violation when ``with_items`` has a bare variable name.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_items": "mylist"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        bare_vars = cast(list[str], result.detail.get("bare_vars") or [])
        assert any("mylist" in bv for bv in bare_vars)

    def test_pass_with_items_jinja_wrapped(self, rule: DeprecatedBareVarsGraphRule) -> None:
        """Pass when ``with_items`` uses ``{{ var }}``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_items": "{{ mylist }}"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_normal_jinja_in_string(self, rule: DeprecatedBareVarsGraphRule) -> None:
        """Pass for standard ``{{ var }}`` usage in module args — not a bare variable.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{{ myvar }}"\n',
            module_options={"msg": "{{ myvar }}"},
        )
        result = rule.process(g, tid)
        assert result is None or result.verdict is False

    def test_pass_no_loop_directive(self, rule: DeprecatedBareVarsGraphRule) -> None:
        """Pass when task has no ``with_*`` directive at all.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"when": "some_condition"})
        assert rule.match(g, tid) is False

    def test_violation_bare_with_dict(self, rule: DeprecatedBareVarsGraphRule) -> None:
        """Violation when ``with_dict`` has a bare variable name.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(options={"with_dict": "my_mapping"})
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True


class TestL051JinjaGraphRule:
    """Tests for L051 JinjaGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> JinjaGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return JinjaGraphRule()

    def test_violation_bad_spacing(self, rule: JinjaGraphRule) -> None:
        """Violation for cramped Jinja (e.g. missing spaces around ``|``).

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ foo|bar }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None

    def test_pass_well_spaced_jinja(self, rule: JinjaGraphRule) -> None:
        """Pass when Jinja spacing follows style guidance.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ foo | bar }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL076AnsibleFactsBracketGraphRule:
    """Tests for L076 AnsibleFactsBracketGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> AnsibleFactsBracketGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return AnsibleFactsBracketGraphRule()

    def test_violation_injected_fact_name(self, rule: AnsibleFactsBracketGraphRule) -> None:
        """Violation when injected fact variables appear in raw YAML.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: ansible_distribution == 'RedHat'\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        found_facts = cast(list[str], result.detail.get("found_facts") or [])
        assert "ansible_distribution" in found_facts

    def test_pass_no_injected_facts(self, rule: AnsibleFactsBracketGraphRule) -> None:
        """Pass when injected fact names are not used as bare variables.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: ansible_facts['distribution'] == 'RedHat'\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL078DotNotationGraphRule:
    """Tests for L078 DotNotationGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> DotNotationGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return DotNotationGraphRule()

    def test_violation_item_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot notation such as ``item.key``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: {{ item.name }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert "item.name" in patterns

    def test_violation_generic_dict_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access on an ordinary dictionary variable.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_config.color }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["fixture_config.color"]
        assert result.file == ("site.yml", 10)

    def test_violation_chained_dict_access(self, rule: DotNotationGraphRule) -> None:
        """Violation reports a chained access as one pattern.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_config.service.port }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["fixture_config.service.port"]

    def test_violation_implicit_when_expression(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access in a bare ``when`` expression.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: deploy_result.changed\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_pass_bracket_notation(self, rule: DotNotationGraphRule) -> None:
        """Pass when dict access uses bracket notation in Jinja.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: {{ item['name'] }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_filter_expression(self, rule: DotNotationGraphRule) -> None:
        """Pass when the expression only applies a filter.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_items | length }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_method_call(self, rule: DotNotationGraphRule) -> None:
        """Pass when the attribute is invoked as a method.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_name.upper() }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_loop_attribute(self, rule: DotNotationGraphRule) -> None:
        """Pass for Ansible's ``loop`` object attributes.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ loop.index }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_namespace_attribute(self, rule: DotNotationGraphRule) -> None:
        """Pass for attributes of a Jinja ``namespace()`` object.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{% set ns = namespace(total=0) %}{{ ns.total }}"\n',
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_fqcn_filter(self, rule: DotNotationGraphRule) -> None:
        """Pass for a dotted filter name, which is not a dict access.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_flag | ansible.builtin.bool }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_fqcn_test(self, rule: DotNotationGraphRule) -> None:
        """Pass for a dotted test name, which is not a dict access.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_flag is ansible.builtin.truthy }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_when_list(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access in a list-form ``when``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when:\n  - deploy_result.changed\n  - retry_count > 0\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_violation_quoted_when_expression(self, rule: DotNotationGraphRule) -> None:
        """Violation for a YAML-quoted ``when`` value.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='when: "deploy_result.changed"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_violation_quoted_when_with_inner_literal(self, rule: DotNotationGraphRule) -> None:
        """Violation when a quoted condition also contains a string literal.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: \"config.color == 'red'\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["config.color"]

    def test_violation_quoted_when_list_item(self, rule: DotNotationGraphRule) -> None:
        """Violation for a quoted item in a list-form ``when``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='when:\n  - "deploy_result.changed"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_pass_jinja_in_yaml_comment(self, rule: DotNotationGraphRule) -> None:
        """Pass for Jinja-looking text in YAML comments.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="# {{ documentation.value }}\nmsg: ok  # {{ other.value }}\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_jinja_in_block_scalar_comment_text(self, rule: DotNotationGraphRule) -> None:
        """Violation for Jinja on a comment-looking line inside a block scalar.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: |\n  # {{ config.color }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["config.color"]

    def test_pass_nested_condition_like_key(self, rule: DotNotationGraphRule) -> None:
        """Pass for a condition-like key nested in module data.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="ansible.builtin.set_fact:\n  payload:\n    when: config.color\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_bracket_then_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for a dotted key read after a bracket lookup.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ item['profile'].name }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["item['profile'].name"]

    def test_violation_block_scalar_when_with_indent_indicator(self, rule: DotNotationGraphRule) -> None:
        """Violation for a block-scalar condition with an explicit indent indicator.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: |2\n  deploy_result.changed\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_violation_namespace_mapping_key(self, rule: DotNotationGraphRule) -> None:
        """Violation for a dict key read from a mapping stored in a namespace.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="msg: \"{% set ns = namespace(config={'color': 'blue'}) %}{{ ns.config.color }}\"\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["ns.config.color"]

    def test_violation_quoted_jinja_delimiter(self, rule: DotNotationGraphRule) -> None:
        """Violation for a key read after a quoted ``}}`` literal.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: '{{ \"}}\" ~ result.stdout }}'\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_violation_comment_shaped_strings(self, rule: DotNotationGraphRule) -> None:
        """Violation for a key read between literal ``{#`` and ``#}`` strings.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ '{#' ~ result.stdout ~ '#}' }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_pass_jinja_comment(self, rule: DotNotationGraphRule) -> None:
        """Pass for a real Jinja comment containing dotted access.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_value }} {# {{ config.color }} #}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_subscript_body_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access inside a subscript expression.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ users[item.name] }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["item.name"]

    def test_violation_nested_subscript_then_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access after a nested-bracket lookup.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ hostvars[groups['db'][0]].ansible_host }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["hostvars[groups['db'][0]].ansible_host"]

    def test_violation_condition_first_key(self, rule: DotNotationGraphRule) -> None:
        """Violation when a task begins with a condition key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- when: deploy_result.changed\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_pass_jinja_raw_block(self, rule: DotNotationGraphRule) -> None:
        """Pass for Jinja text inside ``raw`` blocks, including whitespace control.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{% raw %}{{ .State.Status }}{% endraw %} {%- raw -%}{{ .State.Health }}{%- endraw -%}"\n',
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_quoted_raw_marker(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access after a quoted ``raw`` marker literal.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ '{% raw %}' ~ result.stdout }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_pass_raw_block_after_shell_quote(self, rule: DotNotationGraphRule) -> None:
        """Pass for raw blocks inside single- and double-quoted shell arguments.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        for yaml_lines in (
            "command: docker inspect --format '{% raw %}{{ .State.Status }}{% endraw %}' web\n",
            'command: docker inspect --format "{% raw %}{{ .State.Status }}{% endraw %}" web\n',
        ):
            g, tid = _make_task(yaml_lines=yaml_lines)
            result = rule.process(g, tid)
            assert result is not None
            assert result.verdict is False

    def test_pass_unterminated_jinja_raw_block(self, rule: DotNotationGraphRule) -> None:
        """Pass without rescanning the text for every unterminated ``raw`` opener.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        openers = "{% raw %}" * 4000
        g, tid = _make_task(yaml_lines=f'msg: "{openers}{{{{ config.color }}}}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_unsafe_yaml_tag(self, rule: DotNotationGraphRule) -> None:
        """Pass for Jinja-looking text inside an ``!unsafe`` YAML value.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: !unsafe "{{ app.version }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_dict_literal_in_expression(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access after a dict literal inside ``{{ }}``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ {'a': {'b': 1}} | combine(result.data) }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.data"]

    def test_pass_apostrophe_in_plain_scalar(self, rule: DotNotationGraphRule) -> None:
        """Pass when an apostrophe in a plain scalar precedes a comment.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="name: Don't restart\nmsg: ok  # {{ other.value }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_yaml_escaped_quotes(self, rule: DotNotationGraphRule) -> None:
        """Violation for blocks after a YAML-escaped quote in a Jinja string.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ item.path | default(\\"x\\") }} {{ other.value }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["item.path", "other.value"]

    def test_pass_yaml_doubled_single_quote(self, rule: DotNotationGraphRule) -> None:
        """Pass when a doubled single quote escapes a quote in a YAML scalar.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: '{{ path | default(''/etc/app.conf'') }}'\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_multiline_plain_when(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access on a continuation line of a plain ``when``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: a and\n  result.rc == 0\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_multiline_quoted_when(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access on a continuation line of a quoted ``when``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='when: "a and\n  result.rc == 0"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_quoted_flow_when_list(self, rule: DotNotationGraphRule) -> None:
        """Violation for a quoted item in a flow-style ``when`` list.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='when: ["result.rc == 0"]\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_when_list_at_key_column(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``when`` list items aligned with their key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when:\n- deploy_result.changed\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_violation_dash_condition_with_list(self, rule: DotNotationGraphRule) -> None:
        """Violation for a list item under a condition that starts the task.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- when:\n  - deploy_result.changed\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["deploy_result.changed"]

    def test_violation_namespace_deep_attribute(self, rule: DotNotationGraphRule) -> None:
        """Violation for a deeper attribute of a namespace holding a mapping.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{% set ns = namespace(cfg=app_config) %}{{ ns.cfg.color }}"\n',
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["ns.cfg.color"]

    def test_violation_assert_that_conditions(self, rule: DotNotationGraphRule) -> None:
        """Violation for bare conditions in an ``assert`` ``that`` list.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="ansible.builtin.assert:\n  that:\n    - result.rc == 0\n    - other.condition\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["other.condition", "result.rc"]

    def test_violation_assert_that_inline(self, rule: DotNotationGraphRule) -> None:
        """Violation for an inline ``assert`` ``that`` condition.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="assert:\n  that: result.rc == 0\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_pass_that_in_block_scalar(self, rule: DotNotationGraphRule) -> None:
        """Pass for ``that:``-looking text inside a block scalar.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="- assert:\n    that: result.rc == 0\n    msg: |\n      that: fake.chain\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_pass_recursive_yaml_alias(self, rule: DotNotationGraphRule) -> None:
        """Pass without hanging when a YAML alias references its own container.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="vars:\n  data: &data\n    self: *data\nmsg: ok\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_pass_repeated_yaml_alias(self, rule: DotNotationGraphRule) -> None:
        """Pass when the same aliased container is referenced more than once.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="vars:\n  shared: &shared\n    key: value\n  first: *shared\n  second: *shared\nmsg: ok\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_debug_var_inline(self, rule: DotNotationGraphRule) -> None:
        """Violation for a bare expression in an inline ``debug`` ``var``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- debug: var=result.stdout\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_violation_debug_var_fqcn(self, rule: DotNotationGraphRule) -> None:
        """Violation for a bare expression in an FQCN ``debug`` ``var``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- ansible.builtin.debug: var=result.stdout\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_violation_debug_var_mapping(self, rule: DotNotationGraphRule) -> None:
        """Violation for a bare expression in a mapping-form ``debug`` ``var``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- debug:\n    var: result.stdout\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_pass_debug_msg_only(self, rule: DotNotationGraphRule) -> None:
        """Pass when a ``debug`` task only sets ``msg``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- debug:\n    msg: ok\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_spaced_dot_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for whitespace around the dot of an access.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ config . color }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["config.color"]

    def test_violation_spaced_access_after_subscript(self, rule: DotNotationGraphRule) -> None:
        """Violation for whitespace between a subscript and a dotted key.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: \"{{ item['profile'] . name }}\"\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["item['profile'].name"]

    def test_pass_spaced_method_call(self, rule: DotNotationGraphRule) -> None:
        """Pass when a method is invoked with whitespace before its arguments.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='msg: "{{ fixture_name . upper() }}"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_block_scalar_when_split_access(self, rule: DotNotationGraphRule) -> None:
        """Violation for an access split across block-scalar condition lines.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: |\n  config.\n  color\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["config.color"]

    def test_violation_namespace_reassigned_to_mapping(self, rule: DotNotationGraphRule) -> None:
        """Violation for a read from a name reassigned away from a namespace.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{% set ns = namespace() %}{% set ns = config %}{{ ns.color }}"\n',
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["ns.color"]

    def test_pass_non_assert_module_with_that(self, rule: DotNotationGraphRule) -> None:
        """Pass for a ``that`` argument of a module that merely ends in ``assert``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="myassert:\n  that: config.color\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_escaped_quote_in_subscript(self, rule: DotNotationGraphRule) -> None:
        """Violation for a dotted key after a subscript with an escaped quote.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: users['a\\'b'].name\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["users['a\\'b'].name"]

    def test_violation_numeric_dot_index(self, rule: DotNotationGraphRule) -> None:
        """Violation for a dotted key read after a numeric dot index.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: item.0.enabled\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["item.0.enabled"]

    def test_violation_escaped_single_quote_in_block_scalar(self, rule: DotNotationGraphRule) -> None:
        """Violation for dot access after an escaped apostrophe in Jinja.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="msg: |-\n  {{ 'can\\'t' ~ result.stdout }}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_violation_assert_that_inline_mapping(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``that`` in an inline ``assert`` mapping.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="assert: {that: result.rc == 0}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_assert_that_inline_mapping_list(self, rule: DotNotationGraphRule) -> None:
        """Violation for list ``that`` in an inline ``assert`` mapping.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="assert: {that: [result.rc == 0]}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_assert_that_shorthand(self, rule: DotNotationGraphRule) -> None:
        """Violation for a quoted ``that=`` shorthand ``assert`` argument.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines='assert: that="result.rc == 0"\n')
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_debug_var_inline_mapping(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``var`` in an inline ``debug`` mapping.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="debug: {var: result.stdout}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_violation_assert_that_in_args(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``that`` nested under task-level ``args`` for ``assert``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- ansible.builtin.assert:\n  args:\n    that: result.rc == 0\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_debug_var_in_args(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``var`` nested under task-level ``args`` for ``debug``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="- ansible.builtin.debug:\n  args:\n    var: result.stdout\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.stdout"]

    def test_pass_unrelated_module_args(self, rule: DotNotationGraphRule) -> None:
        """Pass for ``that``/``var`` under ``args`` of an unrelated module.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="- custom.module:\n  args:\n    that: result.rc == 0\n    var: result.stdout\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False

    def test_violation_assert_that_multiline_inline_mapping(self, rule: DotNotationGraphRule) -> None:
        """Violation for ``that`` in a flow mapping spanning several lines.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="assert: {\n  that: result.rc == 0\n}\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        patterns = cast(list[str], result.detail.get("found_patterns") or [])
        assert patterns == ["result.rc"]

    def test_violation_reports_rule_id_and_location(self, rule: DotNotationGraphRule) -> None:
        """Violation carries the rule ID and the task's file location.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{{ fixture_config.color }}"\n',
            file_path="playbook.yml",
            line_start=6,
        )
        result = rule.process(g, tid)
        assert rule.rule_id == "L078"
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 6)

    def test_pass_clean_control_location(self, rule: DotNotationGraphRule) -> None:
        """Pass for a bracket-notation control at its own file location.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines="msg: \"{{ fixture_config['color'] }}\"\n",
            file_path="playbook.yml",
            line_start=14,
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False
        assert result.file == ("playbook.yml", 14)

    def test_violation_nested_access_location(self, rule: DotNotationGraphRule) -> None:
        """Violation for a nested dictionary access at its own file location.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{{ fixture_config.service.port }}"\n',
            file_path="playbook.yml",
            line_start=10,
        )
        result = rule.process(g, tid)
        assert rule.rule_id == "L078"
        assert result is not None
        assert result.verdict is True
        assert result.file == ("playbook.yml", 10)

    def test_pass_filter_control_location(self, rule: DotNotationGraphRule) -> None:
        """Pass for a filter control at its own file location.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            yaml_lines='msg: "{{ fixture_items | length }}"\n',
            file_path="playbook.yml",
            line_start=18,
        )
        result = rule.process(g, tid)
        assert rule.rule_id == "L078"
        assert result is not None
        assert result.verdict is False
        assert result.file == ("playbook.yml", 18)


class TestL083HardcodedGroupGraphRule:
    """Tests for L083 HardcodedGroupGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> HardcodedGroupGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return HardcodedGroupGraphRule()

    def test_violation_groups_in_role_path(self, rule: HardcodedGroupGraphRule) -> None:
        """Violation for ``groups['...']`` inside a role task file.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        role_fp = "/srv/proj/roles/myrole/tasks/main.yml"
        g, tid = _make_task(
            file_path=role_fp,
            yaml_lines="when: 'web1' in groups['webservers']\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        groups = cast(list[str], result.detail.get("found_groups") or [])
        assert "webservers" in groups

    def test_violation_relative_role_path(self, rule: HardcodedGroupGraphRule) -> None:
        """Violation for ``groups['...']`` using a relative role path.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            file_path="roles/myrole/tasks/main.yml",
            yaml_lines="when: 'db1' in groups['databases']\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        groups = cast(list[str], result.detail.get("found_groups") or [])
        assert "databases" in groups

    def test_pass_not_under_roles(self, rule: HardcodedGroupGraphRule) -> None:
        """Pass when file path is not under ``/roles/`` (rule does not apply).

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(
            file_path="site.yml",
            yaml_lines="when: 'web1' in groups['webservers']\n",
        )
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False


class TestL091BoolFilterGraphRule:
    """Tests for L091 BoolFilterGraphRule."""

    @pytest.fixture  # type: ignore[untyped-decorator]
    def rule(self) -> BoolFilterGraphRule:
        """Create rule instance.

        Returns:
            Rule instance under test.
        """
        return BoolFilterGraphRule()

    def test_violation_bare_when_variable(self, rule: BoolFilterGraphRule) -> None:
        """Violation for bare variable in ``when`` without ``| bool``.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: use_feature\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is True
        assert result.detail is not None
        bare_when = cast(list[str], result.detail.get("bare_variables") or [])
        assert "use_feature" in bare_when

    def test_pass_when_with_bool_filter(self, rule: BoolFilterGraphRule) -> None:
        """Pass when ``when`` uses ``| bool`` on the variable.

        Args:
            rule: Rule instance under test.

        Returns:
            None
        """
        g, tid = _make_task(yaml_lines="when: use_feature | bool\n")
        result = rule.process(g, tid)
        assert result is not None
        assert result.verdict is False
