# Integration tests for L022: Shell with pipe should set pipefail

package apme.rules_test

import data.apme.rules

test_L022_fires_when_shell_pipe_no_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_pipefail_in_cmd if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_when_no_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo hi"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_legacy_shell if {
	tree := {"nodes": [{"type": "taskcall", "module": "shell", "module_options": {"cmd": "cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_command_module if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.command", "module_options": {"cmd": "echo hi"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_when_pipe_is_quoted if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"a | b\" && grep 'foo|bar' file"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_logical_or if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "test -f a || echo missing"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_jinja_filter_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo {{ value | quote }}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_pipefail_is_only_mentioned if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo pipefail | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_quoted_pipefail_mention_has_real_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"set -o pipefail\" | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_combined_set_o_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -euo pipefail; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_executable_with_pipefail_flag if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat f | grep x", "executable": "/bin/bash -o pipefail"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_executable_mentioning_pipefail_in_name if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat f | grep x", "executable": "/usr/local/bin/pipefail"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_pipe_in_double_quoted_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(cat f | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_escaped_pipe_or_comment_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo foo \\| bar # not a | pipeline"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_multiple_set_options if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o errexit -o pipefail; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_pipefail_in_then_clause if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if true; then set -o pipefail; fi; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_comes_after_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat f | grep x; set -o pipefail"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_is_conditionally_executed if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "false && set -o pipefail; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_is_only_in_subshell if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "(set -o pipefail; true); cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_subshell_sets_pipefail_for_its_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "(set -o pipefail; cat f | grep x)"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_substitution_precedes_late_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(cat f | grep x)\"; set -o pipefail"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_early_pipefail_protects_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; echo \"$(cat f | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_apostrophe_is_inside_double_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"don't\" | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_comment_contains_apostrophe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "# don't fail\ncat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_quoted_paren_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo $(echo \") | cat\")"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_hash_follows_escaped_space if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo a\\ # b | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_extglob_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo ${var//@(a|b)/x}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_parens_inside_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"(a | b)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_nested_substitution_in_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(cat $(printf f) | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_protected_nested_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(set -o pipefail; echo $(a | b))\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_set_is_part_of_same_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail | cat f"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_later_set_is_part_of_same_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "true; set -o pipefail | cat f"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_comment_follows_escaped_newline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo a\\\n# b | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_is_only_in_function_definition if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { set -o pipefail; }; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_is_only_in_case_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "case $x in a) echo hi; set -o pipefail;; esac; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_nested_arithmetic_or if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo $(( ((a|b)) ))"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_multiline_conditional_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if false; then\n  echo skip\n  set -o pipefail\nfi\ncat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_multiline_case_branch_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "case $x in\n  a)\n    set -o pipefail\n    ;;\nesac\ncat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_arithmetic_in_double_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(( 1 | 2 ))\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_escaped_substitution_in_double_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"\\$(cat f | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_escaped_backticks_in_double_quotes if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"\\`cat f | grep x\\`\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_comment_line_ends_with_backslash if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "# note \\\ncat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_escaped_arithmetic if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"\\$((a|b))\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_jinja_conditional_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{% if enabled %}false | true{% else %}# skip{% endif %}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_set_follows_continued_and if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "false &&\nset -o pipefail;\nfalse | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_disabled_before_later_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; true | cat; set +o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_pipefail_reenabled_later if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set +o pipefail; set -o pipefail; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_substitution_disables_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; echo \"$(set +o pipefail; cat f | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_quoted_pipefail_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; set +o \"pipefail\"; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_quoted_pipefail_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o \"pipefail\"; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_after_set_end_of_options_marker if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -- -o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_heredoc_body_sets_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<'EOF'\nset -o pipefail\nEOF\nfalse | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_pipeline_inside_heredoc_body if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<'EOF'\nfalse | true\nEOF\necho ok"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_jinja_branch_pipefail_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{% if enable_pipefail %}set -o pipefail;{% endif %} false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_unconditional_pipefail_with_jinja_block if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; {% if x %}# note{% endif %} false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_subshell_disables_pipefail_before_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; (set +o pipefail; x=$(false | true))"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_subshell_inherits_pipefail_for_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; (x=$(false | true))"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_background_pipeline_example if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "true | cat & wait; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_here_string_followed_by_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<<EOF\nfalse | true\ntrue"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_jinja_interpolation_command if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{{ preamble }} false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_conditional_pipefail_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; true && set +o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_false_guard_skips_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; false && set +o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_mixed_quoted_pipefail_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; set +o pipe\"fail\"; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_conditional_pipefail_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "test -f /tmp/enable-pipefail && set -o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_quoted_heredoc_text_if if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo '<<true'\nfalse | true\ntrue"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_jinja_only_command if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{{ pipeline_cmd }}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_logical_or_in_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "x=$(foo || true)"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_commented_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "# $(a | b)"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_arithmetic_or if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo $((a|b))"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_protected_substitution_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(set -o pipefail; cat f | grep x)\""}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_inner_pipefail_does_not_protect_outer_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"$(set -o pipefail; cat f | grep x)\" | wc -l"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_parameter_length_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo ${#arr[@]} | wc -l"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_quoted_hash_and_later_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"a # b\" | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_pipe_in_backticks if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo `cat f | grep x`"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_protected_backtick_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo `set -o pipefail; cat f | grep x`"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_pipefail_enable_follows_logical_or if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "true ||\nset -o pipefail;\nfalse | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_disabled_in_if_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; if true; then set +o pipefail; fi; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

# Disabling function definitions conservatively count even when uncalled so a
# later invocation can never make the detector credit a removed protection.
test_L022_fires_when_pipefail_disabled_in_function if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; f() { set +o pipefail; }; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_disabled_in_case_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; case $x in a) set +o pipefail;; esac; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_disabled_in_loop if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; for x in a; do set +o pipefail; done; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_unquoted_heredoc_substitution_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<EOF\n$(false | true)\nEOF"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_quoted_heredoc_substitution_text if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<'EOF'\n$(false | true)\nEOF"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_called_enabling_function if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { set -o pipefail; }; f; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_uncalled_enabling_function if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { set -o pipefail; }; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_brace_group_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{ set -o pipefail; }; cat f | grep x"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_pipe_in_parameter_expansion if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo ${x//a|b/x}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_real_pipeline_after_parameter_expansion if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo ${x//a|b/x} | cat"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_deeply_nested_substitution_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo $(echo $(echo $(echo $(false | true))))"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_quoted_punctuated_heredoc if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<'EOF.FOO'\nfalse | true\nEOF.FOO"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_unquoted_punctuated_heredoc if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<EOF.FOO\nfalse | true\nEOF.FOO"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_does_not_fire_for_case_pattern_alternation if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "case x in x|y) printf '%s\\n' \"$SHELLOPTS\";; esac"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_pipeline_inside_case_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "case x in x) false | true;; y|z) echo ok;; esac"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_set_option_follows_positional_argument if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set example -o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_heredoc_line_resembles_terminator if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "cat <<EOF\n EOF\nset -o pipefail\nEOF\nfalse | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_pipefail_disabled_in_jinja_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; {% if disable %}set +o pipefail;{% endif %} false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_function_enable_can_be_skipped if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { false && set -o pipefail; }; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_brace_group_enable_is_pipeline_stage if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{ set -o pipefail; :; } | cat; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_called_disabling_function if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; f() { set +o pipefail; }; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_jinja_branch_disable_and_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "{% if disable %}set +o pipefail; false | true{% endif %}"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_enabling_function_is_redefined if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { set -o pipefail; }; f() { :; }; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_function_is_called_before_definition if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f; f() { set -o pipefail; }; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_redirected_pipefail_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; set +o pipefail >/dev/null; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_echoed_redirected_pipefail_disable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; echo set +o pipefail >/dev/null; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_substitution_in_enabling_command if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail $(false | true)"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_earlier_command_protects_substitution if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; x=$(false | true)"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_for_guarded_brace_group_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "false && { :; set -o pipefail; }; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_enable_is_only_in_branch_prefix if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if true; then set -o pipefail; false | true; fi"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_disable_is_in_branch_prefix_before_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; if true; then set +o pipefail; false | true; fi"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_set_disable_with_positional_after_double_dash if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; set +o pipefail -- example; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_set_option_follows_double_dash if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -- +o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_for_set_enable_with_positional_after_double_dash if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail -- example; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_apostrophe_in_double_quotes_hides_pipe if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo \"it's $HOME\"; false | true; echo 'done'"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_fi_is_argument_in_branch if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if false; then echo fi; set -o pipefail; fi; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_does_not_fire_when_enable_follows_real_fi if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if false; then echo fi; fi; set -o pipefail; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	not rules.risky_shell_pipe(tree, node)
}

test_L022_fires_when_disable_in_guarded_brace_group if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; true && { :; set +o pipefail; }; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_logical_or_brace_disables_pipefail if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail; false || { set +o pipefail; }; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_redirection_target_cannot_open if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail >/missing-dir/log; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_enable_is_redirected_to_devnull if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail >/dev/null; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_background_set_does_not_protect_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "set -o pipefail & wait; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_for_arithmetic_shift_before_pipeline if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "echo $((1 << 2)); false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_enabling_function_definition_is_guarded if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "false && f() { set -o pipefail; }; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_enabling_function_definition_is_in_block if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "if true; then f() { set -o pipefail; }; fi; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}

test_L022_fires_when_disabling_function_called_after_enable if {
	tree := {"nodes": [{"type": "taskcall", "module": "ansible.builtin.shell", "module_options": {"cmd": "f() { set +o pipefail; }; set -o pipefail; f; false | true"}, "line": [1], "key": "k", "file": "f.yml"}]}
	node := tree.nodes[0]
	v := rules.risky_shell_pipe(tree, node)
	v.rule_id == "L022"
}
