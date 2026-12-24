# Tests for M023: follow_redirects string boolean

package apme.rules_test

import data.apme.rules

test_M023_fires_on_yes_string if {
	tree := {"nodes": [{"type": "taskcall", "module_options": {"follow_redirects": "yes"}, "options": {}, "line": [1], "key": "k", "file": "f.yml", "module": "uri"}]}
	node := tree.nodes[0]
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

test_M023_fires_on_no_string if {
	tree := {"nodes": [{"type": "taskcall", "module_options": {"follow_redirects": "no"}, "options": {}, "line": [1], "key": "k", "file": "f.yml", "module": "uri"}]}
	node := tree.nodes[0]
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

test_M023_no_fire_on_boolean if {
	tree := {"nodes": [{"type": "taskcall", "module_options": {"follow_redirects": true}, "options": {}, "line": [1], "key": "k", "file": "f.yml", "module": "uri"}]}
	node := tree.nodes[0]
	count(rules.follow_redirects_string(tree, node)) == 0
}

# url lookup keyword arguments live inside Jinja strings, not module_options.
test_M023_fires_on_lookup_yes_string if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('ansible.builtin.url', 'https://lookup.invalid/a', follow_redirects='yes') }}"}, "options": {}, "line": [6], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
	v.line == 6
	v.file == "f.yml"
	v.scope == "task"
}

test_M023_fires_on_lookup_no_string if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('ansible.builtin.url', 'https://lookup.invalid/b', follow_redirects='no') }}"}, "options": {}, "line": [10], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
	v.line == 10
	v.file == "f.yml"
	v.scope == "task"
}

test_M023_no_fire_on_lookup_boolean_true if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('ansible.builtin.url', 'https://lookup.invalid/c', follow_redirects=true) }}"}, "options": {}, "line": [14], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_no_fire_on_lookup_boolean_false if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('ansible.builtin.url', 'https://lookup.invalid/d', follow_redirects=false) }}"}, "options": {}, "line": [18], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_no_fire_on_plain_text_mention if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "set follow_redirects=yes to reproduce"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_fires_on_lookup_in_options_list if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "item"}, "options": {"loop": ["{{ lookup('url', 'https://lookup.invalid/a', follow_redirects='no') }}"]}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
	v.line == 1
	v.scope == "task"
}

test_M023_no_fire_on_lookup_variable_named_yes_prefix if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a', follow_redirects=yes_flag) }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# A bare yes/no is a Jinja variable, not a quoted string boolean.
test_M023_no_fire_on_bare_yes_variable if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a', follow_redirects=yes) }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_no_fire_on_bare_no_variable if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a', follow_redirects=no) }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# follow_redirects= inside a quoted URL query string is not a keyword argument.
test_M023_no_fire_on_follow_redirects_in_url_query if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a?follow_redirects=yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# Lookup expressions nested in mappings and arrays are still scanned.
test_M023_fires_on_nested_option_mapping if {
	node := {"type": "taskcall", "module": "ansible.builtin.uri", "module_options": {"body": {"payload": ["{{ lookup('url', 'https://lookup.invalid/a', follow_redirects='yes') }}"]}}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# The reported value belongs to the url lookup, not an earlier unrelated match.
test_M023_reports_url_lookup_value_not_earlier_match if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "set follow_redirects='no'; {{ lookup('url', 'https://lookup.invalid/a', follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
	not contains(v.message, "'no'")
}

# Two lookups with different values on one task must each be reported; a
# single-output function would raise eval_conflict_error instead.
test_M023_fires_on_mixed_lookup_values if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a', follow_redirects='yes') }}"}, "options": {"loop": "{{ lookup('url', 'https://lookup.invalid/b', follow_redirects='no') }}"}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 2
	{fr_val |
		some v in violations
		fr_val := v.message
	} == {
		"follow_redirects: 'yes' (string) is deprecated in 2.22; use true/false boolean",
		"follow_redirects: 'no' (string) is deprecated in 2.22; use true/false boolean",
	}
}

# A direct module option beside a lookup argument with the other value must
# also produce one violation per value.
test_M023_fires_on_direct_and_lookup_values if {
	node := {"type": "taskcall", "module": "ansible.builtin.uri", "module_options": {"follow_redirects": "yes"}, "options": {"loop": "{{ lookup('url', 'https://lookup.invalid/b', follow_redirects='no') }}"}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 2
}

# Case variants are distinct messages and must not conflict either.
test_M023_fires_on_case_variant_values if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', 'https://lookup.invalid/a', follow_redirects='Yes') }}"}, "options": {"loop": "{{ lookup('url', 'https://lookup.invalid/b', follow_redirects='yes') }}"}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 2
}

# query() and q() call the same url lookup plugin as lookup().
test_M023_fires_on_query_alias if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ query('ansible.builtin.url', 'https://lookup.invalid/a', follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

test_M023_fires_on_q_alias if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ q('url', 'https://lookup.invalid/a', follow_redirects='no') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# A longer identifier ending in q is not the q() lookup alias.
test_M023_no_fire_on_identifier_ending_in_q if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ faq('url', 'https://lookup.invalid/a', follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# Nested expressions before the keyword argument must not stop the match.
test_M023_fires_on_nested_expression_before_keyword if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', endpoint | default('https://lookup.invalid/a'), follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# Commas and follow_redirects= text inside a quoted URL are not arguments.
test_M023_no_fire_on_quoted_url_containing_argument_text if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', \"https://lookup.invalid/a?q=,follow_redirects='yes'\", follow_redirects=true) }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# Arbitrary parenthesis nesting before the keyword argument must not hide it.
test_M023_fires_on_deeply_nested_expression_before_keyword if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', (base | default(lookup('env', 'BASE'))) ~ '/x', follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# Nested url lookups are each inspected independently, so both keyword
# arguments are reported rather than only one non-overlapping match.
test_M023_fires_on_nested_url_lookups if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{{ lookup('url', lookup('url', 'https://lookup.invalid/a', follow_redirects='no'), follow_redirects='yes') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 2
	{m.message |
		some m in violations
	} == {
		"follow_redirects: 'yes' (string) is deprecated in 2.22; use true/false boolean",
		"follow_redirects: 'no' (string) is deprecated in 2.22; use true/false boolean",
	}
}

# Quotes in literal template text must not pair with quotes inside the Jinja
# expression and hide a valid url lookup.
test_M023_fires_on_lookup_when_literal_text_has_quotes if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "Result: '{{ lookup('url', endpoint, follow_redirects='yes') }}'"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

test_M023_fires_on_lookup_when_literal_text_has_apostrophe if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "Don't skip {{ lookup('url', u, follow_redirects='no') }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# url lookups inside Jinja blocks are scanned with quote tracking intact.
test_M023_fires_on_lookup_in_jinja_block if {
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": "{% set x = lookup('url', 'https://lookup.invalid/a', follow_redirects='yes') %}{{ x }}"}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	some v in rules.follow_redirects_string(tree, node)
	v.rule_id == "M023"
}

# Delimiters inside quoted text or dict literals must not end a segment early.
test_M023_fires_on_dict_literal_before_keyword if {
	msg := `{{ lookup('url', 'https://lookup.invalid/a', headers={'a': {'b': 'c'}}, follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
}

test_M023_fires_on_quoted_template_delimiter_before_keyword if {
	msg := `{{ lookup('url', '{{ my_url }}', follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
}

test_M023_fires_on_quoted_expression_close_delimiter_before_keyword if {
	msg := `{{ lookup('url', 'https://lookup.invalid/a?x=}}', follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
}

test_M023_fires_on_quoted_block_close_delimiter_before_keyword if {
	msg := `{% set r = lookup('url', 'https://lookup.invalid/a?x=%}', follow_redirects='no') %}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'no'")
}

# Backslash-escaped quotes and backslashes must not close a quoted URL early.
test_M023_fires_on_escaped_quote_before_keyword if {
	msg := `{{ lookup('url', 'https://lookup.invalid/it\'s', follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
}

test_M023_fires_on_escaped_backslash_before_keyword if {
	msg := `{{ lookup('url', 'https://lookup.invalid/path\\', follow_redirects='no') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'no'")
}

test_M023_fires_on_escaped_double_quote_before_keyword if {
	msg := `{{ lookup('url', "https://lookup.invalid/a\"b", follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'yes'")
}

# A lookup method on an object is not the Ansible lookup function.
test_M023_no_fire_on_qualified_method_lookup if {
	msg := `{{ api.lookup('url', endpoint, follow_redirects='yes') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

# Jinja comments and raw blocks do not execute lookups.
test_M023_no_fire_on_lookup_in_jinja_comment if {
	msg := `{# {{ lookup('url', endpoint, follow_redirects='yes') }} #}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_no_fire_on_lookup_in_jinja_raw_block if {
	msg := `{% raw %}{{ lookup('url', endpoint, follow_redirects='yes') }}{% endraw %}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	count(rules.follow_redirects_string(tree, node)) == 0
}

test_M023_fires_on_lookup_after_jinja_comment if {
	msg := `{# comment #}{{ lookup('url', endpoint, follow_redirects='no') }}`
	node := {"type": "taskcall", "module": "ansible.builtin.debug", "module_options": {"msg": msg}, "options": {}, "line": [1], "key": "k", "file": "f.yml"}
	tree := {"nodes": [node]}
	violations := rules.follow_redirects_string(tree, node)
	count(violations) == 1
	some v in violations
	contains(v.message, "'no'")
}
