# Rule IDs — cross-mapping

> **Canonical reference:** [RULE_CATALOG.md](RULE_CATALOG.md) is the single source of truth
> for all rules — severity (ADR-043), scope, remediation tier, implementation status,
> and prefix conventions. This document retains **ansible-lint name cross-references**
> and historical renumbering tables only.

> **Coverage caveat:** this is an ID cross-reference, not a parity guarantee.
> See [APME_ANSIBLE_LINT_ARI_REVIEW.md](../../contributor/rules/APME_ANSIBLE_LINT_ARI_REVIEW.md) for
> current implementation scope. L037 now uses Ansible plugin resolution, and
> OPA R118 receives inbound annotations synthesized from APME's local module
> risk profiles; see the detailed review for the remaining scope limits.

Rule IDs categorize the **type of check**, not the validator that runs it. The validator is an implementation detail.

| Prefix | Category | Notes |
|--------|----------|-------|
| L | Lint (style, correctness, best practice) | Any validator can implement an L rule |
| M | Modernize (keep code current with ansible-core) | Uses ansible-core runtime metadata |
| R | Risk/security | Any validator can implement an R rule |
| P | Policy/validation (legacy) | Delegated counterparts use L037/M001, L058/L059, and L039 |
| A | AAP-specific (platform compatibility, APIs) | A001–A099 |
| SEC: | Secrets (Gitleaks) | Always **critical** severity per ADR-043 |

**Note:** the historical tables below list both the previous IDs (R301, R302, ...) and the current IDs (L026, L027, ...) of the renumbered rules. Use the current `L###` ID when filtering or reporting.

## OPA (Rego) rules mapped from ansible-lint — L003-L025, R118

L001 was removed — its scope was limited to shell tasks without names, which is a strict subset of L024 (all tasks should have a name).

L002 was removed — its FQCN check (syntactic dot-count) is superseded by **M001** (semantic FQCN resolution via ansible-core's plugin loader) and **L026** (model-based non-FQCN detection in the native validator). No `L002.rego` exists in the OPA bundle.

| Previous rule_id (OPA) | New ID | Description |
|------------------------|--------|-------------|
| ~~task-name~~ | ~~L001~~ | ~~Removed: subsumed by L024~~ |
| ~~fqcn~~ | ~~L002~~ | ~~Removed: superseded by M001 (semantic) and L026 (native)~~ |
| play-name | L003 | Play should have a name |
| deprecated-module | L004 | Deprecated module (static list) |
| only-builtins | L005 | Use only ansible.builtin or ansible.legacy (checks original_module, emits resolved_fqcn when available) |
| command-instead-of-module | L006 | Command used in place of preferred module |
| command-instead-of-shell | L007 | Prefer command when no shell features needed |
| deprecated-local-action | L008 | Do not use local_action; use delegate_to: localhost |
| empty-string-compare | L009 | Avoid comparison to empty string in when |
| ignore-errors | L010 | Use failed_when or register instead of ignore_errors |
| literal-compare | L011 | Avoid comparison to literal true/false in when |
| latest | L012 | Avoid state=latest; pin package versions |
| no-changed-when | L013 | command/shell/raw should have changed_when or creates/removes |
| no-handler | L014 | Use notify/handler instead of when: result.changed |
| no-jinja-when | L015 | Avoid Jinja in when; use variables |
| no-prompting | L016 | pause without seconds/minutes prompts for input |
| no-relative-paths | L017 | Avoid relative path in src |
| partial-become | L018 | become_user should have a corresponding become |
| playbook-extension | L019 | Playbook should have .yml or .yaml extension |
| risky-octal | L020 | mode should be string with leading zero |
| risky-file-permissions | L021 | Consider setting mode explicitly for file/copy/template |
| risky-shell-pipe | L022 | Shell with pipe should set set -o pipefail |
| run-once | L023 | Consider whether run_once is appropriate |
| name[missing] | L024 | Task should have a name |
| name[casing] | L025 | Task/play name should start with uppercase |
| (new) | R118 | Inbound transfer based on risk annotations synthesized from APME's module profiles during OPA serialization |

## Native (Python) rules — L026-L036, L038-L039

| Previous rule_id (ARI) | New ID | File | Description |
|------------------------|--------|------|-------------|
| R301 | L026 | L026_non_fqcn_use.py | Non-FQCN module use |
| R302 | L027 | L027_role_without_metadata.py | Role without metadata |
| R303 | L028 | **Removed** — duplicate of L024 (OPA) | Task without name |
| R102 | L029 | **Removed** — duplicate of L007 (OPA) | Prefer command over shell |
| R110 | L030 | **Removed** — static-list builtin check retired (#377); short names covered by M001, `community.*` by L005; residual non-community FQCN gap tracked in #714 | Non-builtin module use |
| R116 | L031 | L031_insecure_file_permission.py | Insecure file permission |
| R201 | L032 | L032_changed_data_dependence.py | Changed data dependence |
| R202 | L033 | L033_unconditional_override.py | Unconditional override |
| R203 | L034 | L034_unused_override.py | Unused override |
| R204 | L035 | L035_unnecessary_set_fact.py | Unnecessary set_fact |
| R205 | L036 | L036_unnecessary_include_vars.py | Unnecessary include_vars |
| R305 | L038 | L038_unresolved_role.py | Unresolved role |
| R306 | L039 | L039_undefined_variable.py | Undefined variable |

## New native lint rules — L040-L056

| Rule ID | File | Description |
|---------|------|-------------|
| L040 | L040_no_tabs.py | No tabs in YAML |
| L041 | L041_key_order.py | Key ordering (e.g. name before module) |
| L042 | L042_complexity.py | Play/block task count (complexity) |
| L043 | L043_deprecated_bare_vars.py | Bare variable in with_* loop directive; use {{ var }} |
| L044 | L044_avoid_implicit.py | Avoid implicit state (set state explicitly) |
| L045 | L045_inline_env_var.py | Avoid inline environment in tasks |
| L046 | L046_no_free_form.py | Avoid raw/command/shell without args key |
| L047 | L047_no_log_password.py | no_log for password-like params (enabled by default; pattern coverage is implementation-specific) |
| L048 | L048_no_same_owner.py | copy with remote_src set owner (enabled by default; limited case) |
| L049 | L049_loop_var_prefix.py | Loop variable prefix (e.g. item_) |
| L050 | L050_var_naming.py | Variable naming (lowercase, underscores) |
| L051 | L051_jinja.py | Jinja spacing {{ var }} |
| L052 | L052_galaxy_version_incorrect.py | Role `galaxy_info.version` format (`x.y` or `x.y.z`), not collection `galaxy.yml` version |
| L053 | L053_meta_incorrect.py | Role meta structure |
| L054 | L054_meta_no_tags.py | Role metadata tags presence (does not validate upstream tag format; accepts non-empty `categories`) |
| L055 | L055_meta_video_links.py | Role meta video_links URLs |
| L056 | L056_sanity.py | Flag nodes under common ignored/generated paths; not ansible-lint sanity ignore-file validation |
| L060 | L060_line_length.py | Line too long (> 160 characters) |

## Ansible validator rules — L037, L057-L059

These rules require an Ansible runtime (pre-built venv with ansible-core). They run in the Ansible validator service.

| Rule ID | Description | Method |
|---------|-------------|--------|
| L037 | Unresolved module from Ansible's module/action plugin loaders | subprocess |
| L057 | Syntax check (`ansible-playbook --syntax-check`) | subprocess |
| L058 | Argspec validation (docstring-based: parses DOCUMENTATION string) | subprocess |
| L059 | Argspec validation (mock/patch-based: captures real `argument_spec`) | subprocess |

L058 and L059 both check module arguments but use different extraction methods:
- **L058** parses the module's `DOCUMENTATION` string -- safe (no code execution), fast, but may drift from actual argument_spec.
- **L059** patches `AnsibleModule.__init__` and calls `module.main()` to capture the runtime `argument_spec`; it checks `mutually_exclusive`, `required_together`, `required_one_of`, `required_if`, and list element types, but does not enforce general scalar argument types and imports module code.

Both can run simultaneously; each has a unique rule ID so users can enable/disable independently.

## OPA content graph rules — L061+

These rules operate on the content graph hierarchy JSON via OPA/Rego.

| Rule ID | File | Description |
|---------|------|-------------|
| L061 | L061.rego | Use true/false for booleans, not yes/no/True/False |
| L062 | L062.rego | Use YAML-style module arguments, not key=value one-liners |
| L063 | L063.rego | Block should have a name |
| L064 | L064.rego | Avoid meta end_play; prefer meta end_host |
| L065 | L065.rego | Play names should not contain Jinja expressions |
| L066 | L066.rego | Do not mix roles and tasks in the same play |
| L067 | L067.rego | Set verbosity on debug tasks |
| L068 | L068.rego | Avoid lineinfile; prefer template, ini_file, or blockinfile |
| L069 | L069.rego | Batch package names in a list instead of looping |
| L070 | L070.rego | Jinja in task names should only appear at the end |
| L071 | L071.rego | Consider using template instead of copy with Jinja content |
| L072 | L072.rego | Consider setting backup true on template/copy tasks |
| L106 | L106.rego | set_fact + loop + when scaling anti-pattern |

## Graph rules (Python) — L100+

These rules operate on the content graph via native Python `GraphRule` implementations in `src/apme_engine/graph/rules/`.

| Rule ID | File | Description |
|---------|------|-------------|
| L111 | L111_inventory_group_hyphens_graph.py | Inventory group names should not contain hyphens |
| L112 | L112_latest_vcs_version_graph.py | Git/Hg tasks should select an explicit version |
| L113 | L113_role_name_graph.py | Role names should match the lowercase identifier convention |
| L114 | L114_collection_version_graph.py | Collection versions must be valid and at least 1.0.0 |

## Molecule file rules (Native)

These rules assess uploaded files independently of ContentGraph and carry the
`molecule` tag. See [Molecule validation](../MOLECULE.md) for the pinned
Red Hat ADT compatibility profile and coverage limits.

| Rule | Implementation | Check |
|------|----------------|-------|
| L115 | molecule/analysis.py | Configuration YAML, duplicate keys, effective schema |
| L116 | molecule/analysis.py | Supplied file references and inventory links |
| L117 | molecule/analysis.py | Scenario action names and action arguments |
| L118 | molecule/analysis.py | Assessment limited by unavailable context |
| L119 | molecule/analysis.py | Referenced Ansible YAML/playbook structure |

## Modernize rules — M001-M004 / M048 (ansible validator)

These rules use ansible-core's plugin loader (`find_plugin_with_context()`) to resolve modules against the actual runtime metadata (`ansible_builtin_runtime.yml` and collection `meta/runtime.yml`). They stay current with whichever ansible-core version is in the venv.

| Rule ID | Description |
|---------|-------------|
| M001 | FQCN resolution -- module resolved to a different canonical FQCN |
| M002 | Deprecated module -- module has deprecation metadata |
| M003 | Module redirect -- module name was redirected to a new FQCN |
| M004 | Removed module -- tombstoned module (raises `AnsiblePluginRemovedError`) |
| M048 | Prefer `ansible.builtin` when a non-builtin FQCN has a builtin twin (authoritative venv resolution; covers the non-community gap L005 cannot see; successor to L030's static-list prefer-builtin check) |

Note: OPA L002 was retired — FQCN checking is now handled by **M001** (semantic resolution via ansible-core's plugin loader) and **L026** (model-based detection in the native validator). The remediation registry still maps `L002` to the FQCN fixer for backward compatibility with older scan results.

## Migration rules — M005-M013 (ansible-core 2.19/2.20)

These rules detect patterns that break or behave differently under ansible-core 2.19 and 2.20. See [ANSIBLE_CORE_MIGRATION.md](../../contributor/archive/ANSIBLE_CORE_MIGRATION.md) for full details.

| Rule ID | Validator | Description | Fixable |
|---------|-----------|-------------|---------|
| M005 | native | Data tagging — registered var in Jinja template (untrusted in 2.19+) | Tier 2 (AI) |
| M006 | OPA | become + ignore_errors misses timeout (UNREACHABLE in 2.19+) | **Yes** — adds `ignore_unreachable: true` |
| M008 | OPA | Bare `include:` removed in 2.19+ | **Yes** — rewrites to `include_tasks:` |
| M009 | OPA | `with_*` loops deprecated | **Yes** — rewrites simple cases to `loop:` |
| M010 | native | Python 2 interpreter path (dropped in 2.18+) | Tier 3 (manual) |
| M011 | OPA | Network collection modules may need upgrade for 2.19+ | Tier 3 (informational) |
| — | — | M007 (nested var filters), M012 (error string parsing), M013 (smart transport) | Planned |

## Deprecation rules — M014-M030, M040, M047 (ansible-core 2.21-2.24)

These rules are generated by the deprecation pipeline and detect patterns deprecated in upcoming ansible-core releases.

| Rule ID | Validator | Description | Overlap |
|---------|-----------|-------------|---------|
| M014 | native | Top-level ansible_* fact variables; use `ansible_facts['name']` | L076 |
| M015 | native | `play_hosts` magic variable; use `ansible_play_batch` | — |
| M016 | OPA | Empty `when:` on task is deprecated | — |
| M017 | OPA | `action:` key with mapping value deprecated | — |
| M018 | OPA | Paramiko connection plugin deprecated | — |
| M019 | native | `!!omap` / `!!pairs` YAML tags deprecated | — |
| M020 | native | `!vault-encrypted` YAML tag deprecated | — |
| M021 | OPA | Empty `args:` on task deprecated | — |
| M022 | native | `tree` / `oneline` callback plugins removed in 2.23 | — |
| M023 | OPA | String booleans for `follow_redirects` deprecated | L061 |
| M024 | OPA | `include_vars` `ignore_files` deprecated | — |
| M025 | OPA | Third-party strategy plugins deprecated | — |
| M026 | native | Invalid inventory variable names | L050 |
| M027 | native | Legacy `k=v` args merged with `args:` mapping | L046, L062 |
| M028 | OPA | `first_found` auto-split on colon/comma deprecated | — |
| M029 | native | Inventory script missing `_meta` key (disabled) | — |
| M030 | native | Broken conditional expressions (Jinja2 syntax errors in `when:`) | — |
| M040 | native | Python inventory plugin passes the removed `disable_lookups` keyword to `_compose()` | — |
| M047 | native | Inventory plugin `disable_lookups` argument has no effect (removed in 2.23) | — |

## Other rule namespaces (unchanged)

- **R###** -- Risk/security rules (e.g. R101, R103-R109, R111-R115, R117, R118, R401-R404, R501) remain R###. R118 is an OPA rule; the rest are native.
- **P###** -- Policy/validation rules (P001-P004) -- delegated descriptions; runtime counterparts include L037/M001, L058/L059, and L039.
- **A###** -- AAP-specific rules (A001-A002) -- platform compatibility and deprecated APIs.
- **SEC:*** -- Gitleaks secret detection; always critical severity.
- **Sample101** -- Sample rule; unchanged.

## Usage

- In output, violations use their rule ID directly (e.g. **L###**, **M###**, **R###**, **P###** when policy rules are enabled). Implemented IDs are non-contiguous; see the tables above for the exact set of rules.
- Native (Python) lint violations include the **native:** prefix (e.g. **native:L026**) for backward compatibility.
- To map an old ID to the current one, use the tables above.
- Filtering by rule (e.g. `--rule L057`) uses the rule ID.
