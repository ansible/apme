---
rule_id: L034
validator: native
description: Lower-precedence override may be unused.
scope: inventory
---

## Unused override (L034)

A variable redefined at a lower-precedence scope is shadowed by the higher-precedence definition, making the override effectively dead code.

At task scope the rule compares a task's local definitions (`vars:`, `register`, `set_fact`) against every definition visible on its execution path.

For inventory sources, the rule resolves the play's target hosts against the inventory and reports a `group_vars`/`host_vars` definition only when a strictly higher-precedence source wins with a different effective value for every targeted host. Precedence, lowest to highest:

`group_vars/all` < `group_vars/<parent group>` < `group_vars/<child group>` < `host_vars/<host>`

Equal values, ambiguous sibling groups at the same depth, merged mappings/lists, and templated values are not reported.

### Example: violation

```yaml
- name: Deploy application
  hosts: appservers
  tasks:
    - name: Read current user
      ansible.builtin.command: whoami
      register: app_user
    - name: Show user with fallback
      ansible.builtin.debug:
        msg: "{{ app_user }}"
      vars:
        app_user: unknown
```

### Example: pass

```yaml
- name: Deploy application
  hosts: appservers
  tasks:
    - name: Run health check
      ansible.builtin.command: whoami
```

### Example: inventory precedence

Given `inventory.yml` with host `web01` in group `web`:

```yaml
all:
  children:
    web:
      hosts:
        web01:
```

and vars files:

```yaml
# group_vars/all.yml
fixture_color: blue
fixture_port: 9090
```

```yaml
# group_vars/web.yml
fixture_color: green
```

a play with `hosts: web` uses `green` for `fixture_color`, so the `group_vars/all.yml` definition is reported, while `fixture_port` (no higher-precedence definition) is not.
