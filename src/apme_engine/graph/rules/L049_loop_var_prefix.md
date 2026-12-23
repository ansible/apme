---
rule_id: L049
validator: native
description: Custom loop variable should use prefix (e.g. item_).
scope: task
---

## Loop var prefix (L049)

Custom loop variables should use a prefix (e.g. `item_`) to avoid shadowing
another loop's variable. Ansible's default loop variable `item` is always
allowed, whether it is implicit or set explicitly with `loop_var: item`.

### Example: violation

```yaml
- name: Process items
  ansible.builtin.debug:
    msg: "{{ color }}"
  loop:
    - a
    - b
  loop_control:
    loop_var: color
```

### Example: pass

```yaml
- name: Process items with the default loop variable
  ansible.builtin.debug:
    msg: "{{ item }}"
  loop:
    - a
    - b

- name: Process items with a prefixed loop variable
  ansible.builtin.debug:
    msg: "{{ item_name }}"
  loop:
    - a
    - b
  loop_control:
    loop_var: item_name
```
