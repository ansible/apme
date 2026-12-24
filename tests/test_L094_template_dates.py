"""Tests for the native template date rule L094."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from apme.v1 import common_pb2, validate_pb2
from apme_engine.daemon.chunked_fs import build_scan_bundle
from apme_engine.daemon.engine_scan import _deduplicate_violations
from apme_engine.daemon.native_validator_server import NativeValidatorServicer
from apme_engine.rule_catalog import _collect_native_rules
from apme_engine.validators.native.rules import L094 as l094_module
from apme_engine.validators.native.rules.L094 import validate_template_dates

#: Both triggers from the reported fixture, one per line.
_CHANGING = b"run_at={{ ansible_date_time.iso8601 }}\nrender_at={{ now(utc=true) }}\n"
#: Paired control: a release date supplied as data stays stable.
_STABLE = b"release_date={{ fixture_release_date }}\n"


def test_l094_reports_each_dynamic_line_at_source() -> None:
    """Both fixture triggers produce positioned findings on their own lines."""
    findings = validate_template_dates({"templates/changing.j2": _CHANGING})
    assert [finding["line"] for finding in findings] == [1, 2]
    assert {finding["rule_id"] for finding in findings} == {"L094"}
    assert {finding["file"] for finding in findings} == {"templates/changing.j2"}
    assert {finding["severity"] for finding in findings} == {"low"}
    assert {finding["scope"] for finding in findings} == {"task"}
    assert {finding["source"] for finding in findings} == {"native"}
    assert [finding["original_yaml"] for finding in findings] == [
        "run_at={{ ansible_date_time.iso8601 }}",
        "render_at={{ now(utc=true) }}",
    ]
    assert all(str(finding["path"]).startswith(f"$[{finding['line']}][") for finding in findings)


def test_l094_ignores_stable_release_date_control() -> None:
    """A release date supplied as data does not match."""
    assert validate_template_dates({"templates/stable.j2": _STABLE}) == []


def test_l094_matches_now_with_arguments() -> None:
    """``now(utc=true)`` is dynamic just like bare ``now()``."""
    assert len(validate_template_dates({"templates/clock.j2": b"{{ now(utc=true) }}\n"})) == 1
    assert len(validate_template_dates({"templates/clock.j2": b"{{ now() }}\n"})) == 1


def test_l094_matches_lookup_pipe_date() -> None:
    """The quoted pipe-date lookup is still recognized despite string masking."""
    findings = validate_template_dates({"templates/cmd.j2": b"{{ lookup('pipe', 'date') }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][3]"]


def test_l094_matches_query_and_fully_qualified_pipe_lookups() -> None:
    """``query`` and fully qualified pipe plugin names are recognized too."""
    for expression in (
        "lookup('ansible.builtin.pipe', 'date')",
        "lookup('ansible.legacy.pipe', 'date')",
        "query('pipe', 'date')",
        "query('ansible.builtin.pipe', 'date')",
    ):
        line = "{{ " + expression + " }}"
        findings = validate_template_dates({"templates/cmd.j2": (line + "\n").encode()})
        assert [finding["path"] for finding in findings] == ["$[1][3]"]


def test_l094_matches_ansible_facts_date_reads() -> None:
    """Date facts accessed through ``ansible_facts`` are reported."""
    for expression in (
        "ansible_facts.date_time",
        "ansible_facts['date_time']",
        'ansible_facts["date_time"]',
        "ansible_facts['date_time'].iso8601",
    ):
        line = "{{ " + expression + " }}"
        findings = validate_template_dates({"templates/facts.j2": (line + "\n").encode()})
        assert [finding["path"] for finding in findings] == ["$[1][3]"]


def test_l094_ignores_quoted_or_similar_ansible_facts_reads() -> None:
    """Literal strings and longer names do not trigger the facts matcher."""
    for line in (
        b'{{ "ansible_facts.date_time" }}\n',
        b"{{ \"ansible_facts['date_time']\" }}\n",
        b"{{ ansible_facts.date_time_utc }}\n",
        b"{{ ansible_facts['date_time_utc'] }}\n",
        b"{{ my_ansible_facts.date_time }}\n",
        b"{{ lookup('ansible.builtin.pipe', 'database') }}\n",
        b"{{ query('pipe', 'dates') }}\n",
    ):
        assert validate_template_dates({"templates/similar.j2": line}) == []


def test_l094_matches_calls_with_whitespace() -> None:
    """Jinja allows whitespace between a callable name and its parenthesis."""
    assert len(validate_template_dates({"templates/spaced.j2": b"{{ now () }}\n"})) == 1
    assert len(validate_template_dates({"templates/spaced.j2": b"{{ lookup ('pipe', 'date') }}\n"})) == 1


def test_l094_ignores_similar_identifiers_and_arguments() -> None:
    """Longer names and a non-date pipe argument are not dynamic date triggers."""
    for line in (
        b"{{ my_now() }}\n",
        b"{{ my_strftime }}\n",
        b"{{ my_ansible_date_time }}\n",
        b"{{ ansible_date_timezone }}\n",
        b"{{ ansible_date_timestamp }}\n",
        b"{{ lookup('pipe', 'database') }}\n",
    ):
        assert validate_template_dates({"templates/similar.j2": line}) == []


def test_l094_matches_pipe_date_commands_with_arguments() -> None:
    """Pipe ``date`` commands with format arguments are still dynamic."""
    for expression in (
        "lookup('pipe', 'date +%Y-%m-%d')",
        "query('pipe', 'date')",
        "query('ansible.builtin.pipe', 'date -u')",
    ):
        line = "{{ " + expression + " }}"
        findings = validate_template_dates({"templates/clock.j2": (line + "\n").encode()})
        assert [finding["path"] for finding in findings] == ["$[1][3]"]


def test_l094_reports_spaced_subscript_keys_but_not_list_literals() -> None:
    """Whitespace does not hide a subscript key or turn a list literal into one."""
    for expression in (
        "vars[ 'ansible_date_time' ].iso8601",
        "vars [ 'ansible_date_time' ]",
    ):
        line = "{{ " + expression + " }}"
        findings = validate_template_dates({"templates/indexed.j2": (line + "\n").encode()})
        assert [finding["path"] for finding in findings] == [f"$[1][{line.index('ansible_date_time')}]"]

    multiline = b"{{ vars[\n  'ansible_date_time'\n].iso8601 }}\n"
    findings = validate_template_dates({"templates/indexed.j2": multiline})
    assert [(finding["line"], finding["path"]) for finding in findings] == [(2, "$[2][3]")]

    for expression in (
        "['ansible_date_time']",
        "[ 'ansible_date_time' ]",
        "foo(['ansible_date_time'])",
        "x + ['ansible_date_time']",
    ):
        line = "{{ " + expression + " }}"
        assert validate_template_dates({"templates/list.j2": (line + "\n").encode()}) == []


def test_l094_reports_indexed_date_fact() -> None:
    """A quoted mapping key is evaluated, unlike a string emitted as text."""
    findings = validate_template_dates({"templates/indexed.j2": b"{{ vars['ansible_date_time'].iso8601 }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][9]"]
    assert validate_template_dates({"templates/text.j2": b"{{ 'ansible_date_time' }}\n"}) == []


def test_l094_scans_template_source_only() -> None:
    """Only Jinja suffixes and files below ``templates/`` are inspected."""
    findings = validate_template_dates(
        {
            "playbook.yml": b"when: ansible_date_time is defined\n",
            "README.md": b"avoid now() in templates\n",
            "templates/app.conf": b"generated={{ now() }}\n",
            "roles/web/templates/site.conf": b"built={{ strftime('%F') }}\n",
            "files/app.conf.j2": b"stamp={{ now() }}\n",
            "templates/static.j2": b"release={{ fixture_release_date }}\n",
        }
    )
    assert [(finding["file"], finding["line"]) for finding in findings] == [
        ("templates/app.conf", 1),
        ("roles/web/templates/site.conf", 1),
        ("files/app.conf.j2", 1),
    ]


def test_l094_reports_every_expression_on_a_line() -> None:
    """Each occurrence gets its own finding at its own column."""
    findings = validate_template_dates({"templates/two.j2": b"{{ now() }} {{ ansible_date_time.date }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][3]", "$[1][15]"]


def test_l094_keeps_separate_expressions_on_one_line() -> None:
    """The engine keeps both source positions when a line has two expressions."""
    findings = validate_template_dates({"templates/two.j2": b"{{ now() }} {{ ansible_date_time.date }}\n"})
    assert len(_deduplicate_violations(findings)) == 2


def test_l094_column_is_relative_to_the_original_line() -> None:
    """A preceding Jinja comment does not shift the reported column."""
    findings = validate_template_dates({"templates/notes.j2": b"{# note #}{{ now() }}\n"})
    # 0-based column: the 10-character comment precedes "{{ now() }}".
    assert [finding["path"] for finding in findings] == ["$[1][13]"]


def test_l094_ignores_jinja_comments() -> None:
    """Commented-out expressions are not rendered."""
    assert validate_template_dates({"templates/notes.j2": b"{# now() was removed #}\n"}) == []


def test_l094_ignores_multiline_comments() -> None:
    """A comment spanning lines hides the expressions inside it."""
    content = b"{#\nnow()\n#}\n{{ now() }}\n"
    findings = validate_template_dates({"templates/comments.j2": content})
    assert [(finding["line"], finding["path"]) for finding in findings] == [(4, "$[4][3]")]


def test_l094_ignores_raw_blocks_and_string_literals() -> None:
    """Only evaluated Jinja code is reported, not literal template text."""
    assert validate_template_dates({"templates/raw.j2": b"{% raw %}{{ now() }}{% endraw %}\n"}) == []
    assert validate_template_dates({"templates/literal.j2": b'{{ "now()" }}\n'}) == []
    assert validate_template_dates({"templates/plain.j2": b"This documents strftime output\n"}) == []
    findings = validate_template_dates({"templates/mixed.j2": b'{{ "now()" ~ now() }}\n'})
    assert [finding["path"] for finding in findings] == ["$[1][13]"]


def test_l094_reports_multiline_calls_at_the_call_line() -> None:
    """A now() call split across lines is reported where the call starts."""
    findings = validate_template_dates({"templates/multi.j2": b"{{\n  now(\n    utc=true\n  )\n}}\n"})
    assert [(finding["line"], finding["path"]) for finding in findings] == [(2, "$[2][2]")]


def test_l094_unterminated_comment_stays_visible() -> None:
    """Without a closing #} the text after {# is still inspected."""
    findings = validate_template_dates({"templates/broken.j2": b"{# note {{ now() }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][11]"]


def test_l094_long_pathological_lines_stay_bounded() -> None:
    """Unclosed candidates cannot rescan the rest of the line."""
    content = ("{{ " + "now(" * 25_000 + " }}\n" + "{#" * 25_000 + "\n").encode()
    assert validate_template_dates({"templates/pathological.j2": content}) == []


def test_l094_quoted_closers_stay_bounded() -> None:
    """A quoted closing delimiter cannot make every opener rescan the suffix."""
    for content in (
        b"{{ " * 25_000 + b"' }}\n",
        b"{% " * 25_000 + b"' %}\n",
    ):
        assert validate_template_dates({"templates/quoted.j2": content}) == []


def test_l094_nested_braces_do_not_end_the_body_early() -> None:
    """A dictionary literal's ``}}`` does not hide a later dynamic date."""
    line = "{{ base | combine({'a': {'b': 1}}) | combine({'generated': ansible_date_time.iso8601}) }}"
    findings = validate_template_dates({"templates/nested.j2": (line + "\n").encode()})
    assert [finding["path"] for finding in findings] == [f"$[1][{line.index('ansible_date_time')}]"]


def test_l094_nested_braces_stay_bounded() -> None:
    """Deep nesting cannot make every opener rescan the suffix."""
    content = b"{{ " * 25_000 + b"{" * 10_000 + b"}" * 20_000
    assert validate_template_dates({"templates/deep.j2": content}) == []


@pytest.mark.parametrize(  # type: ignore[untyped-decorator]
    "terminator",
    ["{% endraw %}", "{%+ endraw %}", "{% endraw +%}", "{%- endraw -%}"],
)
def test_l094_raw_terminator_accepts_whitespace_control(terminator: str) -> None:
    """Both ``+`` and ``-`` terminators end a raw block.

    Args:
        terminator: Raw-block closing tag under test.
    """
    line = f"{{% raw %}}hidden now(){terminator}{{{{ now() }}}}"
    findings = validate_template_dates({"templates/raw.j2": (line + "\n").encode()})
    assert [finding["path"] for finding in findings] == [f"$[1][{line.rindex('now')}]"]


def test_l094_recovers_from_unterminated_quote_at_later_opener() -> None:
    """A later opener starts fresh instead of inheriting a failed quote state."""
    findings = validate_template_dates({"templates/recover.j2": b"{{ ' }} {{ now() }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][11]"]


def test_l094_ignores_closer_inside_string_literal() -> None:
    """A quoted ``}}`` does not end the expression early."""
    findings = validate_template_dates({"templates/quote.j2": b"{{ '}}' ~ now() }}\n"})
    assert [finding["path"] for finding in findings] == ["$[1][10]"]


def test_l094_bounds_diagnostic_output(monkeypatch: pytest.MonkeyPatch) -> None:
    """Excess findings collapse into one bounded incomplete-assessment notice.

    Args:
        monkeypatch: Temporary diagnostic byte budget override.
    """
    monkeypatch.setattr(l094_module, "_DIAGNOSTIC_BUDGET_BYTES", 6_000)
    content = b"{{ now() }}\n" * 100
    findings = validate_template_dates({"templates/many.j2": content})
    assert 1 < len(findings) < 100
    notice = findings[-1]
    assert str(notice["message"]).startswith("L094 diagnostic output exceeded")
    assert notice["original_yaml"] == l094_module._EXCERPT_OMITTED
    assert l094_module._json_size(str(notice["file"])) <= l094_module._NOTICE_RESERVE_BYTES


def test_l094_avoids_serializing_lines_over_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """A line whose minimum size exceeds the remaining budget is not serialized.

    Args:
        monkeypatch: Temporary budget and serializer spy.
    """
    monkeypatch.setattr(
        l094_module,
        "_DIAGNOSTIC_BUDGET_BYTES",
        l094_module._NOTICE_RESERVE_BYTES + 256,
    )
    real_json_size = l094_module._json_size

    def bounded_json_size(value: str) -> int:
        if len(value) > 1_000:
            raise AssertionError("large line was serialized before the budget check")
        return real_json_size(value)

    monkeypatch.setattr(l094_module, "_json_size", bounded_json_size)
    content = ("x" * 2_000 + " {{ now() }}\n").encode()
    findings = validate_template_dates({"templates/long.j2": content})
    assert len(findings) == 1
    assert str(findings[0]["message"]).startswith("L094 diagnostic output exceeded")


def test_l094_bounds_notice_path_by_serialized_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """A path of non-BMP characters is truncated by its escaped size.

    Args:
        monkeypatch: Temporary diagnostic byte budget override.
    """
    monkeypatch.setattr(l094_module, "_DIAGNOSTIC_BUDGET_BYTES", 6_000)
    long_path = "templates/" + "\U0001f600" * 200 + ".j2"
    findings = validate_template_dates({long_path: b"{{ now() }}\n" * 100})
    notice = findings[-1]
    assert str(notice["message"]).startswith("L094 diagnostic output exceeded")
    assert l094_module._json_size(str(notice["file"])) <= l094_module._NOTICE_PATH_BUDGET_BYTES


def test_l094_bounds_template_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A dense template is skipped with one incomplete-assessment notice.

    Args:
        monkeypatch: Temporary opener limit override.
    """
    monkeypatch.setattr(l094_module, "_MAX_TEMPLATE_OPENERS", 10)
    findings = validate_template_dates({"templates/dense.j2": b"{{ now() }}\n" * 20})
    assert len(findings) == 1
    assert str(findings[0]["message"]).startswith("L094 template parsing limit exceeded")
    assert findings[0]["original_yaml"] == l094_module._EXCERPT_PARSING_OMITTED


def test_l094_receives_template_paths_from_the_scanner(tmp_path: Path) -> None:
    """Filesystem scans include .jinja and suffixless templates/ sources.

    Args:
        tmp_path: Pytest temporary project root.
    """
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "app.jinja").write_text("{{ now() }}\n")
    (templates / "motd").write_text("{{ now() }}\n")
    bundle = build_scan_bundle(tmp_path)
    files = {file.path: bytes(file.content) for file in bundle.files}
    assert {"templates/app.jinja", "templates/motd"} <= set(files)
    findings = validate_template_dates(files)
    assert {(finding["file"], finding["line"]) for finding in findings} == {
        ("templates/app.jinja", 1),
        ("templates/motd", 1),
    }


async def test_l094_reaches_native_without_a_graph() -> None:
    """Native validates template uploads alongside the fixture control."""
    response = await NativeValidatorServicer().Validate(
        validate_pb2.ValidateRequest(
            files=[
                common_pb2.File(path="templates/changing.j2", content=_CHANGING),
                common_pb2.File(path="templates/stable.j2", content=_STABLE),
            ],
        ),
        MagicMock(),
    )
    findings = response.violations  # type: ignore[attr-defined]
    assert [(finding.rule_id, finding.file, finding.line) for finding in findings] == [
        ("L094", "templates/changing.j2", 1),
        ("L094", "templates/changing.j2", 2),
    ]


def test_l094_is_registered_once_in_catalog() -> None:
    """Native exposes exactly one L094 entry with the documented metadata."""
    rules = [rule for rule in _collect_native_rules() if rule.rule_id == "L094"]
    assert len(rules) == 1
    rule = rules[0]
    assert rule.source == "native"
    assert rule.enabled
    assert rule.scope == common_pb2.RULE_SCOPE_TASK  # type: ignore[attr-defined]
    assert rule.default_severity == common_pb2.SEVERITY_LOW
