---
rule_id: L033
validator: native
description: Overriding vars without conditions.
scope: task
---

## Unconditional override (L033)

Overriding vars without conditions.

The first definition of a variable is not a redefinition: a task is reported
only when an earlier definition of the same name already exists in execution
order and the task has no effective `when` or `tags`. When the graph cannot
establish execution order, definitions are compared by source location, and a
definition whose line could not be determined is treated as coming after the
located definitions in its file.

### Example: violation

```yaml
- name: Test play
  hosts: localhost
  vars:
    x: a
  tasks:
    - name: Override unconditionally
      ansible.builtin.set_fact:
        x: b
```

### Example: pass

```yaml
- name: Test play
  hosts: localhost
  vars:
    x: a
  tasks:
    - name: Conditional override
      ansible.builtin.set_fact:
        x: b
      when: some_condition is defined
```
