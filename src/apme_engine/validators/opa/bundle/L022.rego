# L022: Shell with pipe should set set -o pipefail

package apme.rules

import future.keywords.if
import future.keywords.in

jinja_pattern := `(?s)\{\{.*?\}\}|\{%.*?%\}`
jinja_block_pipe_pattern := `(?s)\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}.*?\|.*?\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}`
jinja_block_pattern := `(?s)\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}.*?\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}`
set_option_prefix_pattern := `(?:[-+][A-NP-Za-np-z][A-NP-Za-np-z-]*\s+|[-+][A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+[^\s;&|]+\s+)*`
set_quoted_option_pattern := concat("", [`(?i)(\bset\s+`, set_option_prefix_pattern, `[-+][A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+)["']pipefail["']`])
double_literal_pattern := concat("", [`"([^"\\$`, "`", `]|\\.)*"`])
heredoc_start_pattern := `<<-?[ \t]*(?:__APME_QDELIM__([^\s;|&<>()]+)|([^\s;|&<>()]+))`
regex_meta_pattern := `([\\.^$*+?()\[\]{}|])`
chain_false_and_or_pattern := `^\s*false\s*&&[^|\n]*\|\|`
chain_false_and_pattern := `^\s*false\s*&&[^|\n]*$`
chain_true_or_and_pattern := `^\s*true\s*\|\|[^&\n]*&&`
chain_true_or_pattern := `^\s*true\s*\|\|[^&\n]*$`
simple_paren := `\([^()]*\)`
nested_paren := concat("", [`\((?:[^()]|`, simple_paren, `)*\)`])
arith_pattern := concat("", [`\$\(\((?:[^()]|`, nested_paren, `)*\)\)`])
simple_param_pattern := `\$\{[^{}$]*\}`
nested_param_pattern := concat("", [`\$\{(?:[^{}$]|`, simple_param_pattern, `)*\}`])
base_scan_pattern := concat("", [
	`(?s)(\\(?:[\s\S]))|('[^']*')|("(?:(?:[^"\\])|\\.)*")|(`,
	arith_pattern,
	`)|([?*+@!]`,
	nested_paren,
	`)|(`,
	nested_param_pattern,
	`)|((?:^|[\s;|&])#[^\n]*)|([\s\S])`,
])

sub_pattern := concat("|", [
	concat("", [`\$\(((?:[^()"]|"(?:[^"\\]|\\.)*"|`, simple_paren, `)*)\)`]),
	"`([^`]*)`",
])

paren_pattern := concat("", [`\(((?:[^()]|`, simple_paren, `)*)\)`])
double_quote_pattern := `"(?:[^"\\]|\\.)*"`
function_def_pattern := `(?s)\b(?:function\s+)?[A-Za-z_][\w-]*\s*(?:\(\))?\s*\{[^{}]*\}`
function_named_def_pattern := `(?s)\b(?:function\s+)?([A-Za-z_][\w-]*)\s*(?:\(\))?\s*\{([^{}]*)\}`
command_keyword_prefix := `(?:^|[;\n|&({]|\b(?:then|do|else|elif)\b)[ \t]*`
case_open_pattern := concat("", [command_keyword_prefix, `case\b`])
case_close_pattern := concat("", [command_keyword_prefix, `esac\b`])
if_open_pattern := concat("", [command_keyword_prefix, `if\b`])
if_close_pattern := concat("", [command_keyword_prefix, `fi\b`])
loop_open_pattern := concat("", [command_keyword_prefix, `(?:for|while|until|select)\b`])
loop_close_pattern := concat("", [command_keyword_prefix, `done\b`])
case_block_pattern := concat("", [`(?s)`, case_open_pattern, `.*?`, case_close_pattern])
if_block_pattern := concat("", [`(?s)`, if_open_pattern, `.*?`, if_close_pattern])
loop_block_pattern := concat("", [`(?s)`, loop_open_pattern, `.*?`, loop_close_pattern])
quote_scan_pattern := `('(?:[^']*)'|"(?:[^"\\]|\\.)*"|[\s\S])`
quote_sub_marker := concat("|", [`\$\(`, "`"])
set_disable_pattern := concat("", [`\bset\s+`, set_option_prefix_pattern, `\+[A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+pipefail\b`])
set_enable_pattern := concat("", [`\bset\s+`, set_option_prefix_pattern, `-[A-NP-Za-np-z-]*[oO][A-Za-z-]*\s+pipefail\b`])
function_enable_pattern := concat("", [`(?s)\b(?:function\s+)?([A-Za-z_][\w-]*)\s*(?:\(\))?\s*\{([^{}]*`, set_enable_pattern, `[^{}]*)\}`])
function_disable_pattern := concat("", [`(?s)\b(?:function\s+)?([A-Za-z_][\w-]*)\s*(?:\(\))?\s*\{[^{}]*`, set_disable_pattern, `[^{}]*\}`])
control_block_open_pattern := concat("", [command_keyword_prefix, `(?:if|for|while|until|select|case)\b`])
control_block_close_pattern := concat("", [command_keyword_prefix, `(?:fi|done|esac)\b`])
case_disable_pattern := concat("", [`(?s)`, case_open_pattern, `.*?`, set_disable_pattern, `.*?`, case_close_pattern])
if_disable_pattern := concat("", [`(?s)`, if_open_pattern, `.*?`, set_disable_pattern, `.*?`, if_close_pattern])
loop_disable_pattern := concat("", [`(?s)`, loop_open_pattern, `.*?`, set_disable_pattern, `.*?`, loop_close_pattern])
jinja_block_disable_pipe_pattern := concat("", [
	`(?s)\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}(?:`,
	`.*?`, set_disable_pattern, `.*?\|.*?`,
	`|`,
	`.*?\|.*?`, set_disable_pattern, `.*?`,
	`)\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}`,
])

jinja_block_disable_pattern := concat("", [`(?s)\{%-?\s*(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}(?:.*?`, set_disable_pattern, `.*?)\{%-?\s*end(?:if|for|macro|block|filter|raw|with|call)\b.*?%\}`])
case_pattern_region_pattern := `(?s)((?:\bcase\b[^\n;]*?\bin\b)|(?:;;&?(?:[ \t]*\r?\n[ \t]*)?)|(?:;&(?:[ \t]*\r?\n[ \t]*)?))([^)\n;]*?)(\))`

# Parse set options in order up to `--` or the first positional argument.
set_option_section_pattern := concat("", [
	`^\s*set((?:\s+(?:`,
	`[-+][A-NP-Za-np-z-]*[oO][A-NP-Za-np-z-]*[ \t]+[^\s;&|()]+`,
	`|[-+][A-NP-Za-np-z][A-NP-Za-np-z-]*`,
	`))*)`,
])

pipefail_option_pattern := `([-+])[A-NP-Za-np-z-]*[oO][A-NP-Za-np-z-]*[ \t]+pipefail\b`
redirection_pattern := `[0-9]*(?:&>>|&>|>>|>\||<>|>&|<&|<<<|<<|>|<)\s*[^\s;&|<>()]*`
unclosed_block_opener_pattern := concat("", [command_keyword_prefix, `(?:if|for|while|until|select|case)\b`])
unclosed_block_match_pattern := concat("", [`(?s)^(.*?)(`, unclosed_block_opener_pattern, `)(.*)$`])
guarded_brace_group_pattern := `(?s)(&&|\|\|)([ \t\r\n]*)\{([^{}]*)\}`

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	v := risky_shell_pipe(tree, node)
}

base_match_output(m) := " " if {
	m[1] != ""
}

base_match_output(m) := " " if {
	m[2] != ""
}

base_match_output(m) := masked if {
	d := m[3]
	d != ""
	masked := regex.replace(d, `(?s)\\.`, " ")
}

base_match_output(m) := " " if {
	m[4] != ""
}

base_match_output(m) := " " if {
	m[5] != ""
}

base_match_output(m) := " " if {
	m[6] != ""
}

base_match_output(m) := "" if {
	c := m[7]
	c != ""
	startswith(c, "#")
}

base_match_output(m) := substring(m[7], 0, 1) if {
	c := m[7]
	c != ""
	not startswith(c, "#")
}

base_match_output(m) := m[8] if {
	m[1] == ""
	m[2] == ""
	m[3] == ""
	m[4] == ""
	m[5] == ""
	m[6] == ""
	m[7] == ""
}

heredoc_delim(m) := m[1] if {
	m[1] != ""
}

heredoc_delim(m) := m[2] if {
	m[1] == ""
	m[2] != ""
}

heredoc_is_quoted(m) if {
	m[1] != ""
}

regex_escape(s) := regex.replace(s, regex_meta_pattern, "\\$1")

heredoc_body_substitutions(body) := out if {
	unescaped := regex.replace(body, `\\.`, " ")
	matches := regex.find_all_string_submatch_n(sub_pattern, unescaped, -1)
	out := concat(" ", [m[0] | some m in matches])
}

heredoc_keep(m, body) := "" if {
	heredoc_is_quoted(m)
}

heredoc_keep(m, body) := heredoc_body_substitutions(body) if {
	not heredoc_is_quoted(m)
}

heredoc_indent_pattern(m) := `\t*` if {
	regex.match(`^<<-`, m[0])
}

heredoc_indent_pattern(m) := `` if {
	not regex.match(`^<<-`, m[0])
}

strip_heredoc_once(code) := out if {
	matches := regex.find_all_string_submatch_n(heredoc_start_pattern, code, -1)
	count(matches) > 0
	m := matches[0]
	delim := heredoc_delim(m)
	escaped := regex_escape(delim)
	pattern := concat("", [
		`(?ms)^([^\n]*)`,
		regex_escape(m[0]),
		`([^\n]*)\n((?:.*?\n)*?)`,
		heredoc_indent_pattern(m),
		escaped,
		`\r?(?:\n|$)`,
	])
	body_matches := regex.find_all_string_submatch_n(pattern, code, -1)
	bm := body_matches[0]
	body_keep := heredoc_keep(m, bm[3])
	replacement := concat("", ["$1 ", regex.replace(body_keep, `\$`, "$$"), " $2\n"])
	out := regex.replace(code, pattern, replacement)
}

strip_heredoc_once(code) := code if {
	count(regex.find_all_string_submatch_n(heredoc_start_pattern, code, -1)) == 0
}

mask_case_pattern_pipes_once(code) := out if {
	matches := [m |
		some m in regex.find_all_string_submatch_n(case_pattern_region_pattern, code, -1)
		regex.match(`\|`, m[2])
	]
	count(matches) > 0
	m := matches[0]
	cleaned := regex.replace(m[2], `\|`, " ")
	replacement := concat("", [regex.replace(m[1], `\$`, "$$"), cleaned, regex.replace(m[3], `\$`, "$$")])
	out := regex.replace(code, regex_escape(m[0]), replacement)
}

mask_case_pattern_pipes_once(code) := code if {
	matches := [m |
		some m in regex.find_all_string_submatch_n(case_pattern_region_pattern, code, -1)
		regex.match(`\|`, m[2])
	]
	count(matches) == 0
}

mask_case_pattern_pipes(code) := out if {
	one := mask_case_pattern_pipes_once(code)
	two := mask_case_pattern_pipes_once(one)
	three := mask_case_pattern_pipes_once(two)
	four := mask_case_pattern_pipes_once(three)
	out := mask_case_pattern_pipes_once(four)
}

quote_token_output(token) := " " if {
	startswith(token, "'")
}

quote_token_output(token) := token if {
	startswith(token, "\"")
	regex.match(quote_sub_marker, token)
}

quote_token_output(token) := " " if {
	startswith(token, "\"")
	not regex.match(quote_sub_marker, token)
}

quote_token_output(token) := token if {
	not startswith(token, "'")
	not startswith(token, "\"")
}

mask_quoted_literals(code) := out if {
	matches := regex.find_all_string_submatch_n(quote_scan_pattern, code, -1)
	out := concat("", [piece |
		some m in matches
		piece := quote_token_output(m[0])
	])
}

base_clean(code) := out if {
	protected_hd_single := regex.replace(code, `<<(-?)[ \t]*'([^']+)'`, "<<${1}__APME_QDELIM__${2}")
	protected_hd_double := regex.replace(protected_hd_single, `<<(-?)[ \t]*"([^"]+)"`, "<<${1}__APME_QDELIM__${2}")
	no_sub_dq := regex.replace(protected_hd_double, `([A-Za-z])"([A-Za-z0-9_-]*)"`, "$1$2")
	no_sub_sq := regex.replace(no_sub_dq, `([A-Za-z])'([A-Za-z0-9_-]*)'`, "$1$2")
	no_quoted := regex.replace(no_sub_sq, set_quoted_option_pattern, "${1}pipefail")
	no_lit := mask_quoted_literals(no_quoted)
	no_herestring := regex.replace(no_lit, `<<<`, " ")
	no_arith_early := regex.replace(no_herestring, arith_pattern, " ")
	hd1 := strip_heredoc_once(no_arith_early)
	hd2 := strip_heredoc_once(hd1)
	hd3 := strip_heredoc_once(hd2)
	hd4 := strip_heredoc_once(hd3)
	no_block_disable_pipe := regex.replace(hd4, jinja_block_disable_pipe_pattern, "; set +o pipefail; | ")
	no_block_disable := regex.replace(no_block_disable_pipe, jinja_block_disable_pattern, "; set +o pipefail; ")
	no_block_pipe := regex.replace(no_block_disable, jinja_block_pipe_pattern, " | ")
	no_blocks := regex.replace(no_block_pipe, jinja_block_pattern, " ")
	no_jinja := regex.replace(no_blocks, jinja_pattern, " ")
	no_arith := regex.replace(no_jinja, arith_pattern, " ")
	matches := regex.find_all_string_submatch_n(base_scan_pattern, no_arith, -1)
	raw := concat("", [piece |
		some m in matches
		piece := base_match_output(m)
	])
	out := mask_case_pattern_pipes(raw)
}

mask_quoted(code) := out if {
	complete := regex.replace(code, double_quote_pattern, " ")
	out := regex.replace(complete, `"[^"]*$`, " ")
}

parent_prefix_context(prefix) := out if {
	masked := mask_quoted(prefix)
	once := regex.replace(masked, `\([^()]*\)`, " ")
	out := regex.replace(once, `\([^()]*\)`, " ")
}

mask_redirection_amps(code) := out if {
	a := regex.replace(code, `&>>`, "___")
	b := regex.replace(a, `&>`, "__")
	c := regex.replace(b, `>&`, "__")
	out := regex.replace(c, `<&`, "__")
}

containing_command_prefix(prefix) := out if {
	masked := mask_redirection_amps(prefix)
	matches := regex.find_all_string_submatch_n(`(?s)^(.*(?:&&|\|\||[;\n|(){}&]))[^;\n|(){}&]*$`, masked, 1)
	count(matches) > 0
	m := matches[0]
	out := substring(prefix, 0, count(m[1]))
}

containing_command_prefix(prefix) := "" if {
	masked := mask_redirection_amps(prefix)
	matches := regex.find_all_string_submatch_n(`(?s)^(.*(?:&&|\|\||[;\n|(){}&]))[^;\n|(){}&]*$`, masked, 1)
	count(matches) == 0
}

sub_body(m) := m[1] if {
	startswith(m[0], "$(")
}

sub_body(m) := m[2] if {
	startswith(m[0], "`")
}

subsplit(code) := split if {
	matches := regex.find_all_string_submatch_n(sub_pattern, code, -1)
	segments := regex.split(sub_pattern, code)
	bodies := [sub_body(m) | some m in matches]
	prefixes := [containing_command_prefix(parent_prefix_context(concat("", array.slice(segments, 0, i + 1)))) |
		some i, _ in bodies
	]
	outer := regex.replace(concat(" ", segments), double_quote_pattern, " ")
	split := {"outer": outer, "bodies": bodies, "prefixes": prefixes}
}

split_scope(code) := split if {
	sub := subsplit(base_clean(code))
	paren_matches := regex.find_all_string_submatch_n(paren_pattern, sub.outer, -1)
	paren_segments := regex.split(paren_pattern, sub.outer)
	paren_bodies := [m[1] | some m in paren_matches]
	paren_prefixes := [containing_command_prefix(parent_prefix_context(concat("", array.slice(paren_segments, 0, i + 1)))) |
		some i, _ in paren_bodies
	]
	outer := concat(" ", paren_segments)
	bodies := array.concat(sub.bodies, paren_bodies)
	prefixes := array.concat(sub.prefixes, paren_prefixes)
	split := {"outer": outer, "bodies": bodies, "prefixes": prefixes}
}

pipe_segments(code) := segs if {
	or_marker := "__APME_LOGICAL_OR__"
	no_or := regex.replace(code, `\|\|`, or_marker)
	no_clobber := regex.replace(no_or, `>\|`, "> ")
	raw := regex.split(`\|`, no_clobber)
	segs := [regex.replace(segment, or_marker, "||") | some segment in raw]
}

function_body_guarantees_enable(body) if {
	some chunk in regex.split(`[;\n]`, body)
	chunk_effect(chunk) == "enable"
}

remove_duplicate_function_defs(code, names) := out if {
	count(names) > 0
	names_alt := concat("|", [regex_escape(name) | some name in names])
	pattern := concat("", [`(?s)\b(?:function\s+)?(?:`, names_alt, `)\s*(?:\(\))?\s*\{[^{}]*\}`])
	out := regex.replace(code, pattern, " ")
}

remove_duplicate_function_defs(code, names) := code if {
	count(names) == 0
}

definition_inside_control_block(code) if {
	openers := regex.find_all_string_submatch_n(control_block_open_pattern, code, -1)
	closers := regex.find_all_string_submatch_n(control_block_close_pattern, code, -1)
	count(openers) > count(closers)
}

definition_is_unconditional(code, match) if {
	idx := indexof(code, match[0])
	before := substring(code, 0, idx)
	trimmed := trim_space(before)
	not endswith(trimmed, "&&")
	not endswith(trimmed, "||")
	not definition_inside_control_block(before)
}

replace_disabling_function_calls(code, names) := out if {
	count(names) > 0
	names_alt := concat("|", [regex_escape(name) | some name in names])
	call_pattern := concat("", [
		`(?m)(^|[;&|(\n]|\b(?:then|do|else|elif)\b)([ \t]*)`,
		`(?:`, names_alt, `)\b(?:[ \t]+[^\n;&|)]*)?([ \t]*(?:[;&|)\n]|$))`,
	])
	out := regex.replace(code, call_pattern, "${1}${2}set +o pipefail${3}")
}

replace_disabling_function_calls(code, names) := code if {
	count(names) == 0
}

replace_enabling_function_once(code) := out if {
	matches := regex.find_all_string_submatch_n(function_enable_pattern, code, -1)
	enables := [m |
		some m in matches
		not regex.match(function_disable_pattern, m[0])
		function_body_guarantees_enable(m[2])
		definition_is_unconditional(code, m)
	]
	count(enables) > 0
	m := enables[0]
	escaped := regex_escape(m[0])
	parts_matches := regex.find_all_string_submatch_n(concat("", [`(?s)^(.*?)`, escaped, `(.*)$`]), code, 1)
	parts := parts_matches[0]
	call_pattern := concat("", [
		`(?m)(^|[;&|(\n]|\b(?:then|do|else|elif)\b)([ \t]*)`,
		regex_escape(m[1]),
		`\b(?:[ \t]+[^\n;&|)]*)?([ \t]*(?:[;&|)\n]|$))`,
	])
	rewritten := regex.replace(parts[2], call_pattern, "${1}${2}set -o pipefail${3}")
	out := concat("", [parts[1], " ", rewritten])
}

replace_enabling_function_once(code) := code if {
	matches := regex.find_all_string_submatch_n(function_enable_pattern, code, -1)
	enables := [m |
		some m in matches
		not regex.match(function_disable_pattern, m[0])
		function_body_guarantees_enable(m[2])
		definition_is_unconditional(code, m)
	]
	count(enables) == 0
}

unclosed_block_match(code) := m if {
	matches := regex.find_all_string_submatch_n(unclosed_block_match_pattern, code, 1)
	count(matches) > 0
	m := matches[0]
}

neutralize_unclosed_blocks(code) := out if {
	m := unclosed_block_match(code)
	regex.match(set_disable_pattern, m[3])
	out := concat("", [m[1], "; set +o pipefail; "])
}

neutralize_unclosed_blocks(code) := m[1] if {
	m := unclosed_block_match(code)
	not regex.match(set_disable_pattern, m[3])
}

neutralize_unclosed_blocks(code) := code if {
	not unclosed_block_match(code)
}

guard_brace_part(part) := "; set +o pipefail; " if {
	regex.match(set_disable_pattern, part)
}

guard_brace_part(part) := concat("", ["false && ", part, "; "]) if {
	trim_space(part) != ""
	not regex.match(set_disable_pattern, part)
}

guard_brace_part(part) := "" if {
	trim_space(part) == ""
}

guard_brace_body(body) := concat("", [piece |
	some part in regex.split(`[;\n]+`, body)
	piece := guard_brace_part(part)
])

guard_guarded_brace_group_once(code) := out if {
	matches := regex.find_all_string_submatch_n(guarded_brace_group_pattern, code, -1)
	count(matches) > 0
	m := matches[0]
	guarded_body := guard_brace_body(m[3])
	replacement := concat("", [m[1], m[2], guarded_body])
	escaped := regex.replace(replacement, `\$`, "$$")
	out := regex.replace(code, regex_escape(m[0]), escaped)
}

guard_guarded_brace_group_once(code) := code if {
	matches := regex.find_all_string_submatch_n(guarded_brace_group_pattern, code, -1)
	count(matches) == 0
}

guard_guarded_brace_groups(code) := out if {
	one := guard_guarded_brace_group_once(code)
	two := guard_guarded_brace_group_once(one)
	three := guard_guarded_brace_group_once(two)
	four := guard_guarded_brace_group_once(three)
	five := guard_guarded_brace_group_once(four)
	out := guard_guarded_brace_group_once(five)
}

strip_pipeline_brace_groups(code) := out if {
	or_marker := "__APME_LOGICAL_OR__"
	no_or := regex.replace(code, `\|\|`, or_marker)
	no_clobber := regex.replace(no_or, `>\|`, "> ")
	stripped_after := regex.replace(no_clobber, `(?s)\{[^{}]*\}\s*\|`, " | ")
	stripped_before := regex.replace(stripped_after, `(?s)\|\s*\{[^{}]*\}`, " | ")
	out := regex.replace(stripped_before, or_marker, "||")
}

pipefail_context(code) := out if {
	stage_scoped := strip_pipeline_brace_groups(code)
	no_parens := regex.replace(stage_scoped, `[()]`, "\n")
	no_list_cont := regex.replace(no_parens, `(&&|\|\|)(?:[ \t]*\n[ \t]*)+`, "$1 ")
	no_pipe_cont := regex.replace(no_list_cont, `\|[ \t]*\n[ \t]*`, "| ")
	raw_function_defs := regex.find_all_string_submatch_n(function_named_def_pattern, no_pipe_cont, -1)
	duplicate_names := [d[1] |
		some d in raw_function_defs
		count([other | some other in raw_function_defs; other[1] == d[1]]) > 1
	]

	# Disabling function definitions count even when not called; the
	# conservative policy avoids crediting protection a call could remove.
	# Calls to disabling functions also record a possible disable at the call
	# site so a later enable cannot erase it.
	disable_names := {m[1] |
		some m in regex.find_all_string_submatch_n(function_disable_pattern, no_pipe_cont, -1)
	}
	no_fn_disable := regex.replace(no_pipe_cont, function_disable_pattern, "; set +o pipefail; ")
	no_fn_disable_calls := replace_disabling_function_calls(no_fn_disable, disable_names)
	no_dup_defs := remove_duplicate_function_defs(no_fn_disable_calls, duplicate_names)
	fn1 := replace_enabling_function_once(no_dup_defs)
	fn2 := replace_enabling_function_once(fn1)
	fn3 := replace_enabling_function_once(fn2)
	fn4 := replace_enabling_function_once(fn3)
	no_functions := regex.replace(fn4, function_def_pattern, " ")
	no_case_disable := regex.replace(no_functions, case_disable_pattern, "; set +o pipefail; ")
	no_cases := regex.replace(no_case_disable, case_block_pattern, " ")
	no_ifs_dis0 := regex.replace(no_cases, if_disable_pattern, "; set +o pipefail; ")
	no_ifs0 := regex.replace(no_ifs_dis0, if_block_pattern, " ")
	no_loops_dis0 := regex.replace(no_ifs0, loop_disable_pattern, "; set +o pipefail; ")
	no_loops0 := regex.replace(no_loops_dis0, loop_block_pattern, " ")
	no_ifs_dis1 := regex.replace(no_loops0, if_disable_pattern, "; set +o pipefail; ")
	no_ifs1 := regex.replace(no_ifs_dis1, if_block_pattern, " ")
	no_loops_dis1 := regex.replace(no_ifs1, loop_disable_pattern, "; set +o pipefail; ")
	no_loops1 := regex.replace(no_loops_dis1, loop_block_pattern, " ")
	closed := neutralize_unclosed_blocks(no_loops1)
	guarded := guard_guarded_brace_groups(closed)
	braced := regex.replace(guarded, `[{}]`, "\n")
	out := regex.replace(braced, `\b(?:then|do|else|elif|if)\b\s*`, "x ")
}

set_option_section(code) := m[1] if {
	matches := regex.find_all_string_submatch_n(set_option_section_pattern, code, 1)
	count(matches) > 0
	m := matches[0]
}

set_option_section(code) := "" if {
	matches := regex.find_all_string_submatch_n(set_option_section_pattern, code, 1)
	count(matches) == 0
}

raw_pipefail_sign(cmd) := sign if {
	cleaned := regex.replace(cmd, redirection_pattern, " ")
	not regex.match(`\|`, cleaned)
	section := set_option_section(cleaned)
	matches := regex.find_all_string_submatch_n(pipefail_option_pattern, section, -1)
	count(matches) > 0
	m := matches[count(matches) - 1]
	sign := m[1]
}

raw_pipefail_sign(cmd) := "none" if {
	cleaned := regex.replace(cmd, redirection_pattern, " ")
	not regex.match(`\|`, cleaned)
	section := set_option_section(cleaned)
	matches := regex.find_all_string_submatch_n(pipefail_option_pattern, section, -1)
	count(matches) == 0
}

raw_pipefail_sign(cmd) := "none" if {
	cleaned := regex.replace(cmd, redirection_pattern, " ")
	regex.match(`\|`, cleaned)
}

set_pipefail_sign(cmd) := raw if {
	raw := raw_pipefail_sign(cmd)
	raw != "-"
}

set_pipefail_sign(cmd) := "-" if {
	raw := raw_pipefail_sign(cmd)
	raw == "-"
	not regex.match(redirection_pattern, cmd)
}

set_pipefail_sign(cmd) := "none" if {
	raw := raw_pipefail_sign(cmd)
	raw == "-"
	regex.match(redirection_pattern, cmd)
}

chunk_transition(cmd) := "enable" if {
	set_pipefail_sign(cmd) == "-"
}

chunk_transition(cmd) := "disable" if {
	set_pipefail_sign(cmd) == "+"
}

chunk_transition(cmd) := "none" if {
	set_pipefail_sign(cmd) == "none"
}

normalize_chain(chunk) := out if {
	no_false_and_or := regex.replace(chunk, chain_false_and_or_pattern, "false || ")
	no_false_and := regex.replace(no_false_and_or, chain_false_and_pattern, "false")
	no_true_or_and := regex.replace(no_false_and, chain_true_or_and_pattern, "true && ")
	out := regex.replace(no_true_or_and, chain_true_or_pattern, "true")
}

chunk_has_conditional_disable(normalized) if {
	simples := regex.split(`&&|\|\||;`, normalized)
	some i, simple in simples
	i > 0
	chunk_transition(simple) == "disable"
}

mask_background_amps(code) := out if {
	a := regex.replace(code, `&&`, "__APME_AMP_AND__")
	b := regex.replace(a, `&>>`, "__APME_AMP_APPEND__")
	c := regex.replace(b, `&>`, "__APME_AMP_OUT__")
	d := regex.replace(c, `>&`, "__APME_AMP_DUPOUT__")
	e := regex.replace(d, `<&`, "__APME_AMP_DUPIN__")
	out := regex.replace(e, `\|&`, "__APME_AMP_PIPE__")
}

restore_background_amps(code) := out if {
	a := regex.replace(code, "__APME_AMP_AND__", "&&")
	b := regex.replace(a, "__APME_AMP_APPEND__", "&>>")
	c := regex.replace(b, "__APME_AMP_OUT__", "&>")
	d := regex.replace(c, "__APME_AMP_DUPOUT__", ">&")
	e := regex.replace(d, "__APME_AMP_DUPIN__", "<&")
	out := regex.replace(e, "__APME_AMP_PIPE__", "|&")
}

foreground_chunk(chunk) := out if {
	masked := mask_background_amps(chunk)
	parts := regex.split(`&`, masked)
	last := parts[count(parts) - 1]
	out := restore_background_amps(last)
}

normalized_chunk(chunk) := normalize_chain(foreground_chunk(chunk))

chunk_effect(chunk) := "disable" if {
	normalized := normalized_chunk(chunk)
	chunk_has_conditional_disable(normalized)
}

chunk_effect(chunk) := first if {
	normalized := normalized_chunk(chunk)
	simples := regex.split(`&&|\|\||;`, normalized)
	first := chunk_transition(simples[0])
	first != "none"
	not chunk_has_conditional_disable(normalized)
}

chunk_effect(chunk) := "none" if {
	normalized := normalized_chunk(chunk)
	simples := regex.split(`&&|\|\||;`, normalized)
	chunk_transition(simples[0]) == "none"
	not chunk_has_conditional_disable(normalized)
}

prefix_transition(prefix) := t if {
	context := pipefail_context(prefix)
	chunks := regex.split(`[;\n]`, context)
	transitions := [chunk_effect(chunk) |
		some chunk in chunks
	]
	remaining := [tr |
		some tr in array.reverse(transitions)
		tr != "none"
	]
	count(remaining) > 0
	t := remaining[0]
}

prefix_has_transition(prefix) if {
	prefix_transition(prefix) == "enable"
}

prefix_has_transition(prefix) if {
	prefix_transition(prefix) == "disable"
}

prefix_state(prefix, inherited) if {
	prefix_transition(prefix) == "enable"
}

prefix_state(prefix, inherited) := false if {
	prefix_transition(prefix) == "disable"
}

prefix_state(prefix, inherited) := inherited if {
	not prefix_has_transition(prefix)
}

unprotected_outer_scope(outer, inherited) if {
	segments := pipe_segments(outer)
	some i, _ in segments
	i > 0
	prefix_body := concat("|", array.slice(segments, 0, i))
	prefix := concat("", [prefix_body, "|"])
	prefix_state(prefix, inherited) == false
}

unprotected_leaf(code, inherited) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, inherited)
}

unprotected_leaf(code, inherited) if {
	s := split_scope(code)
	count(s.bodies) > 0
}

unprotected_level2(code, inherited) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, inherited)
}

unprotected_level2(code, inherited) if {
	s := split_scope(code)
	some i, body in s.bodies
	child_inherited := prefix_state(s.prefixes[i], inherited)
	unprotected_leaf(body, child_inherited)
}

unprotected_level3(code, inherited) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, inherited)
}

unprotected_level3(code, inherited) if {
	s := split_scope(code)
	some i, body in s.bodies
	child_inherited := prefix_state(s.prefixes[i], inherited)
	unprotected_level2(body, child_inherited)
}

unprotected_level4(code, inherited) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, inherited)
}

unprotected_level4(code, inherited) if {
	s := split_scope(code)
	some i, body in s.bodies
	child_inherited := prefix_state(s.prefixes[i], inherited)
	unprotected_level3(body, child_inherited)
}

unprotected_level5(code, inherited) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, inherited)
}

unprotected_level5(code, inherited) if {
	s := split_scope(code)
	some i, body in s.bodies
	child_inherited := prefix_state(s.prefixes[i], inherited)
	unprotected_level4(body, child_inherited)
}

unprotected_level1(code) if {
	s := split_scope(code)
	unprotected_outer_scope(s.outer, false)
}

unprotected_level1(code) if {
	s := split_scope(code)
	some i, body in s.bodies
	child_inherited := prefix_state(s.prefixes[i], false)
	unprotected_level5(body, child_inherited)
}

has_unprotected_pipeline(cmd) if {
	unprotected_level1(cmd)
}

has_shell_content(cmd) if {
	base := base_clean(cmd)
	no_bt := regex.replace(base, "`", "")
	no_wrap := regex.replace(no_bt, `["'$(){}]`, "")
	trim_space(no_wrap) != ""
}

is_uninspectable(cmd) if {
	regex.match(jinja_pattern, cmd)
	stripped := regex.replace(cmd, jinja_pattern, " ")
	not has_shell_content(stripped)
}

pipe_risk(cmd) if {
	has_unprotected_pipeline(cmd)
}

pipe_risk(cmd) if {
	is_uninspectable(cmd)
}

risky_shell_pipe(tree, node) := v if {
	node.type == "taskcall"
	{"ansible.builtin.shell", "ansible.legacy.shell", "shell"}[node.module]
	mo := object.get(node, "module_options", {})
	cmd := mo.cmd
	is_string(cmd)
	pipe_risk(cmd)
	count(node.line) > 0
	v := {
		"rule_id": "L022",
		"severity": "low",
		"message": "Shell with pipe should set set -o pipefail",
		"file": node.file,
		"line": node.line[0],
		"path": node.key,
		"scope": "task",
	}
}
