# Rule Reference

This directory holds the **user-facing rule reference** — what APME checks and
how rule IDs map to familiar tooling.

## Contents

| Document | Description |
|----------|-------------|
| [RULE_CATALOG.md](RULE_CATALOG.md) | **Canonical reference** — all rules with severity (ADR-043), scope, remediation tier, implementation/test/doc/fixer status |
| [LINT_RULE_MAPPING.md](LINT_RULE_MAPPING.md) | ansible-lint name cross-references and historical renumbering |

`RULE_CATALOG.md` is **auto-generated** from the rule sources by
`tools/generate_rule_catalog.py`; do not edit it by hand. Internals of the
rule system — the per-rule document format, coverage analysis, and the
remediation tier report — live in the
[contributor rules docs](../../contributor/rules/README.md).
