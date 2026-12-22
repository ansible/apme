# Contributing to APME

These docs are for people **working on APME itself** — local development,
testing, architecture, design history, and project research.

## Contents

| Document | Description |
|----------|-------------|
| [DEVELOPMENT.md](DEVELOPMENT.md) | Local setup, tox environments, adding rules, testing |
| [TESTING.md](TESTING.md) | Manual test plan: smoke tests, fixtures, CI/CD integration |
| [architecture/](architecture/README.md) | Pipeline walkthrough, container topology, gRPC contracts, scaling |
| [design/](design/README.md) | Remediation engine, AI escalation, validator abstraction |
| [rules/](rules/README.md) | Rule system internals — doc format, coverage analysis, tier report |
| [reports/](reports/docs-accuracy-audit-2026-12-21.md) | Documentation audits and QA reports |
| [presentations/](presentations/README.md) | Slide decks and presentation materials |
| [archive/](archive/README.md) | Superseded documents kept for historical context |

## Where New Documentation Goes

Documentation is organized by audience — pick the directory that matches
**who will read it**, not what it describes:

| Directory | Audience | Example |
|-----------|----------|---------|
| [user/](../user/README.md) | People scanning their own Ansible content | A guide to a new CLI command or Portal tab |
| [admin/](../admin/README.md) | People deploying and operating APME | A new deployment option or gateway policy toggle |
| [contributor/](README.md) | People developing APME | An architecture note or internal format spec |

Within a category, prefer task-oriented documents ("how do I …") over
explanatory ones ("why does it …"); explanatory material belongs in
[architecture/](architecture/README.md) or [design/](design/README.md).
Link new documents from the category's `README.md` and from `mkdocs.yml`.
