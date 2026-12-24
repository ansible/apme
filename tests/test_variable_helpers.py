"""Unit tests for shared Jinja variable extraction helpers."""

from __future__ import annotations

import pytest

from apme_engine.graph.variable_helpers import extract_bare_refs, extract_jinja_refs


class TestExtractBareRefs:
    """Tests for :func:`extract_bare_refs`."""

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("text", "expected"),
        [
            ("item.play_hosts + play_hosts", {"item", "play_hosts"}),
            ("item.play_hosts", {"item"}),
            ("host in play_hosts", {"host", "play_hosts"}),
            ("ansible_hostname | upper", {"ansible_hostname"}),
            ("'play_hosts'", set()),
            ("var=play_hosts", {"play_hosts"}),
            ("namespace(found=false)", set()),
            ("x | default(value=play_hosts)", {"x", "play_hosts"}),
            ("loop", {"loop"}),
            ("loop.index", {"loop"}),
        ],
    )
    def test_extracts_expected_identifiers(self, text: str, expected: set[str]) -> None:
        """Attributes and filters are excluded without hiding sibling reads.

        Args:
            text: Bare expression under test.
            expected: Expected referenced identifiers.

        Returns:
            None
        """
        assert extract_bare_refs([text]) == expected


class TestExtractJinjaRefs:
    """Tests for :func:`extract_jinja_refs`."""

    @pytest.mark.parametrize(  # type: ignore[untyped-decorator]
        ("text", "expected"),
        [
            ("{{ play_hosts }}", {"play_hosts"}),
            ("{% if play_hosts %}x{% endif %}", {"play_hosts"}),
            ("{% for host in play_hosts %}x{% endfor %}", {"play_hosts"}),
            ("{% set seen = play_hosts | default([]) %}", {"play_hosts"}),
            ("{% with play_hosts = inventory %}x{% endwith %}", {"inventory"}),
            ("{% import 'helpers.j2' as helpers %}", set()),
            ("{% from 'helpers.j2' import helper %}", set()),
            ("literal play_hosts text", set()),
            ("{% include 'f.j2' ignore missing %}", set()),
            ("{% include 'f.j2' with context %}", set()),
            ("{% include 'f.j2' without context %}", set()),
            ("{% for host in inventory_hosts if host.enabled %}", {"inventory_hosts"}),
            ("{% for h in inventory_hosts %}{% if h.enabled %}{% endif %}{% endfor %}", {"inventory_hosts"}),
            ("{% set found = true %}{% if found %}", set()),
            ("{% if found %}{% set found = true %}{% endif %}", {"found"}),
            ("{% call render(play_hosts) %}", {"render", "play_hosts"}),
            ("{% macro m(a=play_hosts) %}", {"play_hosts"}),
            ("{% for x in xs %}{{ loop.index }}{% endfor %}", {"xs"}),
            ("{% for x in xs %}{% endfor %}{{ loop }}", {"xs", "loop"}),
            ("{% for play_hosts in hosts %}{% endfor %}{{ play_hosts }}", {"hosts", "play_hosts"}),
            ("{% with play_hosts = inventory %}{% endwith %}{{ play_hosts }}", {"inventory", "play_hosts"}),
            ("{% macro m(a) %}{% endmacro %}{{ a }}", {"a"}),
            ("{% macro m(a) %}{% endmacro %}{{ m }}", set()),
            ("{% from 'helpers.j2' import play_hosts as alias %}{{ play_hosts }}", {"play_hosts"}),
            ("{% from 'helpers.j2' import play_hosts as alias %}{{ alias }}", set()),
            ("{% if false %}{% set play_hosts = [] %}{% endif %}{{ play_hosts }}", {"play_hosts"}),
            ("{% if c %}{% set x = 1 %}{% else %}{% set x = 2 %}{% endif %}{{ x }}", {"c"}),
            ("{% if c %}{% set x = 1 %}{% elif d %}{% set x = 2 %}{% endif %}{{ x }}", {"c", "d", "x"}),
            ("{% if c %}{% set x = 1 %}{% elif x %}{% endif %}", {"c", "x"}),
            ('{{ "}}" ~ play_hosts }}', {"play_hosts"}),
            ("{{ foo | default('}}') ~ play_hosts }}", {"foo", "play_hosts"}),
            ("{{ {'outer': {}} | combine({'hosts': play_hosts}) }}", {"play_hosts"}),
            ("{# {{ play_hosts }} #}", set()),
        ],
    )
    def test_extracts_expression_refs_only(self, text: str, expected: set[str]) -> None:
        """Statement targets and tag keywords are not reported as reads.

        Args:
            text: Template text under test.
            expected: Expected referenced identifiers.

        Returns:
            None
        """
        assert extract_jinja_refs([text]) == expected
