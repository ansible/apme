# L061: Use true/false for booleans, not yes/no/True/False

package apme.rules

import future.keywords.if
import future.keywords.in

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	v := truthy_boolean(node)
}

# YAML 1.1 parses unquoted yes/no/on/off/True/False as booleans. The engine
# reports each unquoted boolean scalar with its authored spelling so this rule
# can flag the noncanonical ones. Quoted values are typed strings, not
# boolean inputs, and never reach this list.
_canonical := {"true", "false"}

truthy_boolean(node) := v if {
	node.type == "taskcall"
	some spelling in object.get(node, "boolean_spellings", [])
	val := spelling.value
	not _canonical[val]
	key := object.get(spelling, "key", "")
	count(node.line) > 0
	v := {
		"rule_id": "L061",
		"severity": "low",
		"message": sprintf("Use true/false for boolean; found '%s' in option '%s'", [val, key]),
		"file": node.file,
		"line": node.line[0],
		"path": node.key,
		"scope": "task",
	}
}
