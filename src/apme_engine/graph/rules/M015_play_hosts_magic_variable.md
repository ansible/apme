---
rule_id: M015
validator: native
description: Use ansible_play_batch instead of deprecated play_hosts variable (removed in 2.23)
scope: task
ansible_core_version: ">=2.23"
---

## play_hosts magic variable (M015)

Use ansible_play_batch instead of deprecated play_hosts variable (removed in 2.23)

**Removal version**: 2.23
**Fix tier**: 1
**Audience**: content

### Detection

Scan Jinja2 expressions and statements for play_hosts variable references.
Implicitly-Jinja fields such as `when`, `changed_when`, `failed_when`, `until`,
`assert: that`, `debug: var`, and bare scalar `with_*` loop sources are treated
as expressions, including values supplied through task-level `args`. Literal
text that merely spells `play_hosts` is not a variable read, including literal
items nested in a `with_*` list or mapping.

### Example: violation

```yaml
- name: Show play hosts
  ansible.builtin.debug:
    msg: "Hosts: {{ play_hosts }}"
```

### Example: pass

```yaml
- name: Show play hosts
  ansible.builtin.debug:
    msg: "Hosts: {{ ansible_play_batch }}"
- name: Literal label is not a variable read
  ansible.builtin.debug:
    msg: "play_hosts"
```

### Remediation

Simple string replacement in Jinja2 expressions
