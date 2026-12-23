---
rule_id: L084
validator: native
description: Task names in included sub-task files should use a prefix.
scope: task
---

## Sub-task prefix (L084)

Task names in included sub-task files should use the filename (without extension) as a prefix separator so logs show the origin (e.g. `install | Install package` for tasks in `install.yml`). This applies to role task files (other than `main.yml`) and to standalone task files pulled in with `include_tasks` / `import_tasks`.

### Example: violation

In `roles/myrole/tasks/install.yml`:

```yaml
- name: Install package
  ansible.builtin.apt:
    name: nginx
```

### Example: pass

In `roles/myrole/tasks/install.yml`:

```yaml
- name: install | Install package
  ansible.builtin.apt:
    name: nginx
```
