---
rule_id: L095
validator: native
description: YAML file does not match expected schema structure.
scope: playbook
---

## Schema validation (L095)

Basic structural schema validation for playbooks and galaxy.yml. Play task
sections must be sequences, play-level keys must be recognized Ansible
keywords, and collection metadata must provide the required `namespace`,
`name` and `version` keys.

Maps to ansible-lint `schema` rule.

Checks `PLAY` nodes for unknown play-level keys and malformed task sections
(`tasks`, `pre_tasks`, `post_tasks`, `handlers`), and `COLLECTION` nodes for
missing required `galaxy.yml` keys.

### Example: violation

```yaml
- name: Supply an invalid task sequence
  hosts: localhost
  tasks:
    ansible.builtin.debug:
      msg: tasks is a mapping, not a list
```

### Example: pass

```yaml
- name: Valid play
  hosts: localhost
  tasks:
    - name: Show a message
      ansible.builtin.debug:
        msg: hello
```
