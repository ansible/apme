# M023: follow_redirects: yes/no string deprecated in url lookup (2.22)

package apme.rules

import future.keywords.if
import future.keywords.in

violations contains v if {
	some tree in input.hierarchy
	some node in tree.nodes
	some v in follow_redirects_string(tree, node)
}

_string_bools := {"yes", "no", "Yes", "No", "YES", "NO"}

# A task can carry more than one string boolean at a time: a direct module
# option beside url lookup keyword arguments, or several lookups with
# different values. Collect every distinct value so each one becomes its own
# violation instead of conflicting on a single function output.
_follow_redirects_values(node) := direct | lookup if {
	direct := {fr_val |
		mopts := object.get(node, "module_options", {})
		fr_val := mopts.follow_redirects
		is_string(fr_val)
		_string_bools[fr_val]
	}
	lookup := {fr_val |
		some text in _string_values(node)
		some fr_val in _url_lookup_string_bools(text)
	}
}

# One violation per distinct follow_redirects value: a direct module option,
# e.g. uri/get_url: follow_redirects: yes, or a url lookup keyword argument
# inside a Jinja expression, e.g.
# msg: "{{ lookup('url', 'https://example.com', follow_redirects='yes') }}"
follow_redirects_string(tree, node) := {v |
	node.type == "taskcall"
	count(node.line) > 0
	some fr_val in _follow_redirects_values(node)
	v := _m023_violation(node, fr_val)
}

# All string values carried in a task's module options and task options.
_string_values(node) := {s |
	some field in {"module_options", "options"}
	some _, value in object.get(node, field, {})
	some s in _strings_in(value)
}

# String leaves under a value, including nested mappings and arrays; walk
# visits every node so no recursion is needed.
_strings_in(value) := {s |
	walk(value, [_, v])
	s := v
	is_string(s)
}

_url_lookup := `\b(?:lookup|query|q)\s*\(\s*['"](?:ansible\.(?:builtin|legacy)\.)?url['"]`

_follow_redirects_arg := `(?i)follow_redirects\s*=\s*['"](yes|no)['"]`

# Quoted strings are matched as whole units, honoring backslash escapes.
_quote_pattern := `'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"`

_jinja_opener := `\{\{|\{%`

# Jinja comments and raw blocks do not execute; openers inside them are skipped.
_non_executing_pattern := `(?s)\{#.*?#\}|\{%[-+]?\s*raw\s*[-+]?%\}.*?\{%[-+]?\s*endraw\s*[-+]?%\}`

# Strings with Jinja delimiters are templates: literal text outside executable
# {{ }} / {% %} segments is not expression syntax, and comments and raw blocks
# are ignored. A bare expression string without delimiters is scanned as a
# single segment.
_jinja_segments(text) := _template_segments(text) if {
	regex.match(`\{\{|\{%|\{#`, text)
}

_jinja_segments(text) := [text] if {
	not regex.match(`\{\{|\{%|\{#`, text)
}

_template_segments(text) := segments if {
	spans := [{"start": m.start, "end": m.end} |
		some m in _match_info(_non_executing_pattern, text)
	]
	candidates := [c |
		some opener in _match_info(_jinja_opener, text)
		not _in_non_executing(opener.start, spans)
		c := _candidate_segment(text, opener)
	]
	segments := [c.body |
		some c in candidates
		not _nested_segment(c, candidates)
	]
}

_in_non_executing(pos, spans) if {
	some span in spans
	pos >= span.start
	pos < span.end
}

# Find the expression/block segment starting at an opener. Quote tracking is
# scoped to the segment, so delimiters inside quoted text cannot end it early;
# {{ ... }} also tracks unquoted brace depth so dict literals do not end it.
_candidate_segment(text, opener) := {
	"start": opener.start,
	"end": opener.start + 2 + close + 2,
	"body": substring(text, opener.start + 2, close),
} if {
	rest_start := opener.start + 2
	rest := substring(text, rest_start, count(text) - rest_start)
	structure := _structure(rest)
	close := _segment_close(opener.match, rest, structure)
}

_nested_segment(candidate, candidates) if {
	some other in candidates
	other.start < candidate.start
	candidate.start < other.end
}

_segment_close(match, rest, structure) := min(positions) if {
	match == "{{"
	count(rest) >= 2
	positions := [i |
		some i in numbers.range(0, count(rest) - 2)
		not i in structure.quoted
		not _position_quoted(structure.quoted, i + 1)
		substring(rest, i, 2) == "}}"
		_curly_depth_before(structure, i) == 0
	]
	count(positions) > 0
}

_segment_close(match, rest, structure) := min(positions) if {
	match == "{%"
	count(rest) >= 2
	positions := [i |
		some i in numbers.range(0, count(rest) - 2)
		not i in structure.quoted
		not _position_quoted(structure.quoted, i + 1)
		substring(rest, i, 2) == "%}"
	]
	count(positions) > 0
}

_position_quoted(quoted, pos) if {
	pos in quoted
}

# Match every occurrence with its character offsets so nested url lookups are
# inspected independently instead of relying on one non-overlapping match to
# span several calls.
_match_info(pattern, text) := [info |
	pieces := regex.split(pattern, text)
	found := regex.find_all_string_submatch_n(pattern, text, -1)
	some i, groups in found
	match := groups[0]
	start := sum([count(p) | some j, p in pieces; j <= i]) + sum([count(x[0]) | some x in array.slice(found, 0, i)])
	info := {"start": start, "end": start + count(match), "match": match, "groups": groups}
]

# Character positions occupied by quoted strings. Structural characters inside
# quotes (parentheses, commas, keyword-like text) are ignored.
_structure(text) := {
	"chars": chars,
	"quoted": quoted,
	"opens": {i | some i, c in chars; c == "("; not i in quoted},
	"closes": {i | some i, c in chars; c == ")"; not i in quoted},
	"curly_opens": {i | some i, c in chars; c == "{"; not i in quoted},
	"curly_closes": {i | some i, c in chars; c == "}"; not i in quoted},
} if {
	chars := regex.split("", text)
	quoted := {p |
		some q in _match_info(_quote_pattern, text)
		some p in numbers.range(q.start, q.end - 1)
	}
}

_curly_depth_before(structure, pos) := count({p |
	some p in structure.curly_opens
	p < pos
}) - count({p |
	some p in structure.curly_closes
	p < pos
})

# Parenthesis depth relative to a call's opening parenthesis, measured just
# before `pos`. A value of 1 means `pos` is directly in the call's arguments.
_depth_before(structure, open_pos, pos) := (1 + count({p |
	some p in structure.opens
	p > open_pos
	p < pos
})) - count({p |
	some p in structure.closes
	p > open_pos
	p < pos
})

# Find the matching ')' for a call at any nesting depth without recursion:
# the first ')' at which the relative depth returns to 1.
_call_close(structure, open_pos) := min([x |
	some x in structure.closes
	x > open_pos
	_depth_before(structure, open_pos, x) == 1
])

# A url lookup keyword argument must follow a comma directly in the call's
# argument list. Nested calls are handled separately, so their keyword
# arguments are not attributed to the outer call. Quoted text cannot supply
# the separator or the keyword, so URL query strings are not arguments.
_is_follow_redirects_arg(text, structure, open_pos, close_pos, arg) if {
	arg.start > open_pos
	arg.end <= close_pos
	not arg.start in structure.quoted
	_depth_before(structure, open_pos, arg.start) == 1
	regex.match(`,\s*$`, substring(text, open_pos, arg.start - open_pos))
}

_url_lookup_string_bools(text) := {value |
	some segment in _jinja_segments(text)
	lookups := _match_info(_url_lookup, segment)
	count(lookups) > 0
	structure := _structure(segment)
	some call in lookups
	not call.start in structure.quoted
	not _preceded_by_dot(segment, call.start)
	open_pos := call.start + indexof(call.match, "(")
	close_pos := _call_close(structure, open_pos)
	some arg in _match_info(_follow_redirects_arg, segment)
	_is_follow_redirects_arg(segment, structure, open_pos, close_pos, arg)
	value := arg.groups[1]
}

# A qualified object method such as `api.lookup(...)` is not an Ansible
# lookup function even though `\b` matches after the dot.
_preceded_by_dot(text, pos) if {
	pos > 0
	substring(text, pos - 1, 1) == "."
}

_m023_violation(node, fr_val) := {
	"rule_id": "M023",
	"severity": "high",
	"message": sprintf("follow_redirects: '%s' (string) is deprecated in 2.22; use true/false boolean", [fr_val]),
	"file": node.file,
	"line": node.line[0],
	"path": node.key,
	"scope": "task",
}
