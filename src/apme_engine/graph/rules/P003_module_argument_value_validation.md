---
rule_id: P003
validator: ansible
description: Validate module argument values (Ansible required).
scope: task
status: delegated
status_reason: >
  L058/L059 check choice membership, list element types, and argument-group
  constraints including required_one_of and required_if. They do not validate
  general argument types or required_by. Dynamic values skip checks; templated
  argument mappings and short names without defaults in custom collection
  contexts remain skipped.
---

## Module argument value (P003)

Validate module argument values (Ansible required). This policy check is
**delegated to the Ansible validator**. L058/L059 compare non-templated
choice values with the module's declared choices. L059 also checks list
element types, mutually exclusive and required-together groups, and
`required_one_of` / `required_if` constraints. Neither validator checks general
scalar argument types or `required_by`. Both include inherited
module defaults and action groups when their metadata is available, with explicit
coverage notices otherwise. Dynamic values cannot establish definite presence
when they might become `omit`. Short names without defaults in custom collection
contexts remain skipped; FQCNs are checked.

### Status

**Delegated** — no native `_graph.py` implementation. Runtime findings use
L058 or L059. The checks cover choice membership, list element types, and
selected argument-group constraints, not general value type validation.

### Example: pass

```yaml
- name: Example play
  hosts: localhost
  connection: local
  tasks:
    - name: Ok
      ansible.builtin.command: whoami
```
