# Integration tests for L018: become_user requires become to be enabled

package apme.rules_test

import data.apme.rules

_play(options) := {
	"nodes": [{
		"type": "playcall",
		"options": options,
		"line": [2, 11],
		"key": "playbook.yml/plays[0]",
		"file": "playbook.yml",
	}],
}

_task(options) := {
	"nodes": [{
		"type": "taskcall",
		"options": options,
		"line": [7, 10],
		"key": "playbook.yml/plays[0]/tasks[0]",
		"file": "playbook.yml",
	}],
}

test_L018_fires_when_become_user_without_become_play if {
	tree := _play({"become_user": "nobody"})
	node := tree.nodes[0]
	v := rules.partial_become_play(tree, node)
	v.rule_id == "L018"
	v.scope == "play"
	v.line == 2
}

test_L018_fires_when_become_user_with_become_false_play if {
	tree := _play({"become": false, "become_user": "nobody"})
	node := tree.nodes[0]
	v := rules.partial_become_play(tree, node)
	v.rule_id == "L018"
	v.scope == "play"
	v.line == 2
}

test_L018_fires_when_become_user_with_become_string_false_play if {
	tree := _play({"become": "False", "become_user": "nobody"})
	node := tree.nodes[0]
	rules.partial_become_play(tree, node)
}

test_L018_fires_when_become_user_with_become_zero_play if {
	tree := _play({"become": 0, "become_user": "nobody"})
	node := tree.nodes[0]
	rules.partial_become_play(tree, node)
}

test_L018_does_not_fire_when_become_true_play if {
	tree := _play({"become": true, "become_user": "nobody"})
	node := tree.nodes[0]
	not rules.partial_become_play(tree, node)
}

test_L018_does_not_fire_when_become_string_true_play if {
	tree := _play({"become": "yes", "become_user": "nobody"})
	node := tree.nodes[0]
	not rules.partial_become_play(tree, node)
}

test_L018_does_not_fire_when_become_templated_play if {
	tree := _play({"become": "{{ use_become }}", "become_user": "nobody"})
	node := tree.nodes[0]
	not rules.partial_become_play(tree, node)
}

test_L018_does_not_fire_without_become_user_play if {
	tree := _play({"become": false})
	node := tree.nodes[0]
	not rules.partial_become_play(tree, node)
}

test_L018_fires_when_become_user_without_become_task if {
	tree := _task({"become_user": "root"})
	node := tree.nodes[0]
	v := rules.partial_become_task(tree, node)
	v.rule_id == "L018"
	v.scope == "play"
	v.line == 7
}

test_L018_fires_when_become_user_with_become_false_task if {
	tree := _task({"become": false, "become_user": "root"})
	node := tree.nodes[0]
	rules.partial_become_task(tree, node)
}

test_L018_does_not_fire_when_become_present_task if {
	tree := _task({"become": true, "become_user": "root"})
	node := tree.nodes[0]
	not rules.partial_become_task(tree, node)
}
