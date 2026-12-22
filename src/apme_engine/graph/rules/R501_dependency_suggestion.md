---
rule_id: R501
validator: native
description: Suggest collection/role dependency.
scope: playbook
status: implemented
---

## Dependency suggestion (R501)

Suggests which collections provide the unresolved module short names used by
a playbook. Fires once on the PLAYBOOK node, aggregating task/handler
descendants (advisory, severity INFO).

The suggestion uses a static `module_collection_map.json` bundled with the
engine image (generated at image build time by
`tools/generate_module_map.py` from a curated set of collections). The
engine never queries Galaxy at scan time (invariant 11).

* Only short module names present in the map are candidates;
  `ansible.builtin` names are excluded from the map so builtin modules
  are never suggested.
* Modules already covered by the play's `collections:` keyword are never
  suggested (they resolve).
* FQCN modules (`namespace.collection.name`) and include/import actions
  are ignored.
* Names absent from the map produce no suggestion.

### Example: violation

```yaml
- name: Configure networking
  hosts: all
  tasks:
    - name: Add network connection
      nmcli:
        conn_name: eth0
```

Produces a suggestion that `community.general` provides `nmcli` (add it to
`requirements.yml`).

### Example: pass

```yaml
- name: Copy file with FQCN
  ansible.builtin.copy:
    src: files/config.yml
    dest: /etc/config.yml
```
