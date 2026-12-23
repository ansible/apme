# Integration tests for L066: Do not mix roles: and tasks:

package apme.rules_test

import data.apme.rules

test_L066_fires_when_roles_and_tasks_mixed if {
	tree := {"nodes": [{"type": "playcall", "options": {"roles": ["common"], "tasks": [{"name": "foo"}]}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.mixed_roles_tasks(tree, node)
	v.rule_id == "L066"
}

test_L066_does_not_fire_for_roles_only if {
	tree := {"nodes": [{"type": "playcall", "options": {"roles": ["common"]}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.mixed_roles_tasks(tree, node)
}

test_L066_reports_only_the_mixed_play_location if {
	playbook := "playbook.yml"
	tree := {"nodes": [
		{"type": "playcall", "options": {"roles": ["common"], "tasks": [{"name": "foo"}]}, "line": [2, 7], "key": "mixed", "file": playbook},
		{"type": "playcall", "options": {"roles": ["common"]}, "line": [13, 17], "key": "roles_only", "file": playbook},
		{"type": "playcall", "options": {"tasks": [{"name": "foo"}]}, "line": [19, 23], "key": "tasks_only", "file": playbook},
	]}
	hits := [v | some node in tree.nodes; v := rules.mixed_roles_tasks(tree, node)]
	count(hits) == 1
	hits[0].rule_id == "L066"
	hits[0].file == playbook
	hits[0].line == 2
	hits[0].scope == "play"
}
