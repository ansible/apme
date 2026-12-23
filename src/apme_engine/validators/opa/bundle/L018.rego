# L018: become_user requires become to be enabled

package apme.rules

import future.keywords.if
import future.keywords.in

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	v := partial_become_task(tree, node)
}

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	v := partial_become_play(tree, node)
}

# Values Ansible parses as false for boolean options
# (mirrors apme_engine.engine.utils.parse_bool).
_become_false_strings := {"n", "no", "off", "0", "false", "f"}

_become_not_enabled(value) if {
	value == null
}

_become_not_enabled(value) if {
	is_boolean(value)
	value == false
}

_become_not_enabled(value) if {
	is_number(value)
	value == 0
}

_become_not_enabled(value) if {
	is_string(value)
	_become_false_strings[lower(value)]
}

partial_become_task(tree, node) := v if {
	node.type == "taskcall"
	opts := object.get(node, "options", {})
	object.get(opts, "become_user", null) != null
	_become_not_enabled(object.get(opts, "become", null))
	count(node.line) > 0
	v := {
		"rule_id": "L018",
		"severity": "high",
		"message": "become_user requires become to be enabled",
		"file": node.file,
		"line": node.line[0],
		"path": node.key,
		"scope": "play",
	}
}

partial_become_play(tree, node) := v if {
	node.type == "playcall"
	opts := object.get(node, "options", {})
	object.get(opts, "become_user", null) != null
	_become_not_enabled(object.get(opts, "become", null))
	count(node.line) > 0
	v := {
		"rule_id": "L018",
		"severity": "high",
		"message": "become_user requires become to be enabled",
		"file": node.file,
		"line": node.line[0],
		"path": node.key,
		"scope": "play",
	}
}
