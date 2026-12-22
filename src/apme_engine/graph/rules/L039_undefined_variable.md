---
rule_id: L039
validator: native
description: Variable use may be undefined.
scope: task
ai_prompt: |
  L039 flags variables that may be undefined at static analysis time. If the
  variable appears to come from inventory, role parameters, extra_vars, or is
  a registered variable from a prior task, add "# noqa: L039" to the task
  line — but your explanation MUST justify why (e.g. "variable comes from
  role defaults" or "registered by prior task"). If the variable appears
  genuinely undefined with no clear source, skip the finding and let the
  user handle it manually. Do NOT add default() filters unless the user's
  intent is clear.
---

## Undefined variable (L039)

Variable use may be undefined.

### Example: violation

```yaml
- name: Use undefined var
  ansible.builtin.debug:
    msg: "{{ never_defined_var_xyz }}"
```

### Example: pass

```yaml
- name: Test play
  hosts: localhost
  vars:
    my_var: value
  tasks:
    - name: Use defined var
      ansible.builtin.debug:
        msg: "{{ my_var }}"
    - name: Use an optional var with an explicit fallback
      ansible.builtin.debug:
        msg: "{{ optional_var | default('blue') }}"
```

An explicit fallback protects the value it filters directly: ``optional_var``
is not reported in ``{{ optional_var | default('blue') }}``. The fallback
expression is still analyzed, so ``{{ optional_var | default(other_var) }}``
reports ``other_var`` when it is undefined. A filter or operation between the
value and ``default`` evaluates the value first, so
``{{ optional_var | upper | default('BLUE') }}`` still reports
``optional_var``. Attribute and item access keep the protection because
Ansible's undefined value propagates through them, while index expressions are
still analyzed. Statement-level uses (``{% if optional_var %}``,
``{% for x in optional_var %}``) are classified alongside ``{{ ... }}``
expressions, so a ``default`` in one block does not hide an unguarded use in a
statement (and a malformed template keeps all its references exposed). In
``when`` conditions, an unguarded use outside a ``{{ ... }}`` block is checked
even when another use is guarded, so
``when: "{{ optional_var | default(false) }} and optional_var"`` reports
``optional_var``.

``register`` is in scope for ``changed_when`` / ``failed_when`` on the
same task (those clauses run after the module). It is **not** in scope
for ``when``, ``name``, module arguments, or ``environment``.

```yaml
- name: Set UFW default deny policy
  ansible.builtin.shell:
    cmd: ufw --force default deny
  register: cmd_result
  changed_when: "'changed' in cmd_result.stdout"
  failed_when: cmd_result.rc != 0
```
