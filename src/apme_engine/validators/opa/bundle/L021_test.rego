# Integration tests for L021: Consider setting mode explicitly (uses file_permission_modules)

package apme.rules_test

import data.apme.rules
import future.keywords.in

test_L021_fires_when_file_module_no_mode if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.file", "module_options": {}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_file_permissions(tree, node)
	v.rule_id == "L021"
}

test_L021_does_not_fire_when_mode_set if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.file", "module_options": {"mode": "0644"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_file_permissions(tree, node)
}

test_L021_does_not_fire_when_file_is_removed if {
	modules := ["file", "ansible.builtin.file", "ansible.legacy.file"]
	count([module |
		some module in modules
		node := {"type": "taskcall", "module": module, "module_options": {"state": "absent"}, "line": [1], "key": "k", "file": "f.yml"}
		rules.risky_file_permissions({}, node)
	]) == 0
}

test_L021_still_fires_when_file_creates_a_directory if {
	node := {"type": "taskcall", "module": "ansible.builtin.file", "module_options": {"state": "directory"}, "line": [1], "key": "k", "file": "f.yml"}
	rules.risky_file_permissions({}, node).rule_id == "L021"
}
