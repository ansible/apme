---
rule_id: L078
validator: native
description: Use bracket notation for dict key access in Jinja.
scope: task
---

## Bracket notation (L078)

Use bracket notation (`item['key']`) instead of dot notation (`item.key`) for dict access in Jinja.
Dot notation is attribute-first in Jinja: when a key has the same name as a method
(for example `config.items`) the attribute wins, and keys that are not valid
identifiers cannot be reached at all. Bracket notation is always unambiguous.

The rule inspects Jinja expressions in a task, including `{{ ... }}` / `{% ... %}`
blocks, implicit expressions such as `when`, `changed_when`, `failed_when` and
`until`, the `that` argument of an `assert` module, and the `var` argument of a
`debug` module, including inline mappings (`assert: {that: ...}`), `k=v`
shorthand (`assert: that=...`), and task-level `args` mappings. YAML source is decoded
before scanning when it parses, so escaped quotes and doubled single quotes are
seen the way Ansible sees them. YAML comments and Jinja comments are ignored,
Jinja `raw` blocks are skipped, quoted conditions are decoded, and block scalars
with chomping or indentation indicators (`|2`, `>-`) are supported. Condition
values may span several lines, may be flow-style lists, and list items may sit at
the same column as their key; a block-scalar condition is scanned as one
condition, so an access split across lines is still seen. Whitespace around the
`.` and `[...]` access tokens is allowed, as Jinja allows it. Only condition
keywords at the task's own level
count: a `when` key nested in module data is not an implicit condition. Genuine
object attributes stay clean: method calls (`name.upper()`), Ansible's `loop`
object (`loop.index`), and the first attribute of Jinja `namespace()` objects
(for names bound only to `namespace()`; a name reassigned to a mapping is
checked). Deeper attributes of a namespace are still checked as dictionary
keys, so `ns.config.color` is reported.

Dot access inside a subscript is checked too, and subscripts are matched with
balanced brackets. `users[item.name]` reports `item.name`, and
`hostvars[groups['db'][0]].ansible_host` reports the whole chain. Numeric dot
segments (``item.0.enabled``) are reported the same way as bracket indices.

### Example: violation

```yaml
- name: Show item
  ansible.builtin.debug:
    msg: "{{ item.name }}"
```

Nested dictionary keys are reported as one chain:

```yaml
- name: Show nested config
  ansible.builtin.debug:
    msg: "{{ app_config.service.port }}"
```

A dotted key read after a bracket lookup is reported with the subscript kept:

```yaml
- name: Show profile name
  ansible.builtin.debug:
    msg: "{{ item['profile'].name }}"
```

### Example: pass

```yaml
- name: Show item
  ansible.builtin.debug:
    msg: "{{ item['name'] }}"
```

```yaml
- name: Show loop position
  ansible.builtin.debug:
    msg: "{{ loop.index }}"
```
