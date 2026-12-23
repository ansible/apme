---
rule_id: L038
validator: native
description: Role could not be resolved.
scope: role
---

## Unresolved role (L038)

Role could not be resolved.

Covers ``include_role``/``import_role`` tasks and play-level ``roles:`` entries.

### Example: violation

```yaml
- name: Include missing role
  ansible.builtin.include_role:
    name: nonexistent_role_xyz_999
```

### Example: pass

```yaml
- name: Debug
  ansible.builtin.debug:
    msg: no role include
```
