# Rule System Internals

These docs cover the **rule system itself** — how rules are documented,
analyzed, and compared with other tooling. For the user-facing reference of
what APME checks, see the [rule catalog](../../user/rules/RULE_CATALOG.md).

## Contents

| Document | Description |
|----------|-------------|
| [RULE_DOC_FORMAT.md](RULE_DOC_FORMAT.md) | Frontmatter format for per-rule `.md` files |
| [REMEDIATION_TIER_REPORT.md](REMEDIATION_TIER_REPORT.md) | Auto-generated remediation tier analysis and promotion candidates |
| [APME_ANSIBLE_LINT_ARI_REVIEW.md](APME_ANSIBLE_LINT_ARI_REVIEW.md) | Detailed source review vs ansible-lint and Ansible Risk Insights (ARI) |
| [ANSIBLELINT_COVERAGE.md](ANSIBLELINT_COVERAGE.md) | Legacy link to the current coverage review |

## Authoritative sources

| Concern | Source |
|---------|--------|
| Default severity | `src/apme_engine/graph/severity.py` (ADR-043) |
| Remediation routing | `src/apme_engine/remediation/partition.py` (ADR-026) |
| Rule discovery / docs | `tools/generate_rule_catalog.py` |

Regenerate the catalog and remediation report after rule changes:

```bash
python tools/generate_rule_catalog.py
```

## When to Add a Document Here

Add a document here when it relates to the rule system itself — new rule
categories, mapping tables, coverage reports, or documentation standards
for rule files. Per-rule examples belong next to the rule source (see
[RULE_DOC_FORMAT.md](RULE_DOC_FORMAT.md)).
