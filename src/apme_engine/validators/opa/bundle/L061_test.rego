# Integration tests for L061: Use true/false for booleans

package apme.rules_test

import data.apme.rules

test_L061_fires_for_unquoted_yes if {
	tree := {"nodes": [{"type": "taskcall", "options": {"no_log": true}, "module_options": {}, "boolean_spellings": [{"key": "no_log", "value": "yes", "line": 5}], "line": [6, 10], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.truthy_boolean(node)
	v.rule_id == "L061"
	v.line == 6
	v.scope == "task"
	v.message == "Use true/false for boolean; found 'yes' in option 'no_log'"
}

test_L061_fires_for_mixed_case_false if {
	tree := {"nodes": [{"type": "taskcall", "options": {}, "module_options": {}, "boolean_spellings": [{"key": "ignore_errors", "value": "False", "line": 5}], "line": [11, 15], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.truthy_boolean(node)
	v.rule_id == "L061"
	v.line == 11
}

test_L061_fires_for_legacy_on if {
	tree := {"nodes": [{"type": "taskcall", "options": {}, "module_options": {}, "boolean_spellings": [{"key": "remote_src", "value": "On", "line": 2}], "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.truthy_boolean(node)
	v.rule_id == "L061"
}

test_L061_does_not_fire_for_canonical_true if {
	tree := {"nodes": [{"type": "taskcall", "options": {"no_log": true}, "module_options": {}, "boolean_spellings": [{"key": "no_log", "value": "true", "line": 5}], "line": [16, 20], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.truthy_boolean(node)
}

test_L061_does_not_fire_for_canonical_false if {
	tree := {"nodes": [{"type": "taskcall", "options": {"no_log": false}, "module_options": {}, "boolean_spellings": [{"key": "no_log", "value": "false", "line": 5}], "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.truthy_boolean(node)
}

test_L061_does_not_fire_without_spellings if {
	tree := {"nodes": [{"type": "taskcall", "options": {"no_log": true}, "module_options": {}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.truthy_boolean(node)
}

test_L061_does_not_fire_for_quoted_string_entry if {
	# Quoted spellings stay strings and the payload extractor never emits
	# them; a quoted entry must not be reported even if supplied.
	tree := {"nodes": [{"type": "taskcall", "options": {}, "module_options": {"msg": "yes"}, "boolean_spellings": [], "line": [21, 24], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.truthy_boolean(node)
}

test_L061_does_not_fire_without_line if {
	tree := {"nodes": [{"type": "taskcall", "options": {}, "module_options": {}, "boolean_spellings": [{"key": "no_log", "value": "yes", "line": 5}], "line": [], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.truthy_boolean(node)
}
