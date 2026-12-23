# L011: Avoid literal true/false in when

package apme.rules

import future.keywords.if
import future.keywords.in

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	v := literal_compare(tree, node)
}

_literal_patterns := [
	" == true", " == false", " != true", " != false",
	" == True", " == False", " != True", " != False",
	" is true", " is false", " is not true", " is not false",
]

_bare_literals := {"true", "false", "True", "False"}

literal_compare(tree, node) := v if {
	node.type == "taskcall"
	when_val := object.get(node, "options", {})["when"]
	_has_literal_bool(when_val)
	count(node.line) > 0
	v := {
		"rule_id": "L011",
		"severity": "low",
		"message": "Avoid literal true/false in when; use a computed condition or truthiness test instead",
		"file": node.file,
		"line": node.line[0],
		"path": node.key,
		"scope": "task",
	}
}

_has_literal_bool(when_val) if {
	_expression_has_literal_bool(when_val)
}

_has_literal_bool(when_val) if {
	is_array(when_val)
	some item in when_val
	_expression_has_literal_bool(item)
}

_expression_has_literal_bool(when_val) if {
	_bare_literal(when_val)
}

_expression_has_literal_bool(when_val) if {
	is_string(when_val)
	some pat in _literal_patterns
	contains(when_val, pat)
}

_bare_literal(when_val) if {
	is_boolean(when_val)
}

_bare_literal(when_val) if {
	is_string(when_val)
	trim_space(when_val) in _bare_literals
}
