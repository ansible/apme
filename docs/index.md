# APME — Ansible Policy & Modernization Engine

**Multi-validator static analysis platform for Ansible content.** APME parses
playbooks, roles, collections, and task files into a structured hierarchy,
then fans validation out in parallel across independent backends to produce a
single, unified list of violations — with deterministic (Tier 1) and
AI-assisted (Tier 2) remediation behind a human approval gate.

## Documentation by audience

| I want to… | Read |
|------------|------|
| Try the CLI in under a minute | [CLI guide](user/CLI.md) |
| Look up a rule ID | [Rule catalog](user/rules/RULE_CATALOG.md) |
| Tune rules / suppress findings | [Rule configuration](user/RULE_CONFIGURATION.md) |
| Understand the Portal's Dependencies tab | [Portal Dependencies guide](user/PORTAL_DEPENDENCIES.md) |
| Drive APME from an AI agent | [MCP server](user/MCP_SERVER.md) |
| Query the Gateway REST API | [Gateway API](user/api/README.md) |
| Run the full stack (UI, AI, persistence) | [Deployment guide](admin/DEPLOYMENT.md) |
| Configure AI providers | [Abbenay AI providers](admin/ABBENAY_AI.md) |
| Hack on APME itself | [Development guide](contributor/DEVELOPMENT.md) |
| Understand the scan pipeline end to end | [Architecture series](contributor/architecture/README.md) |

The docs are organized into three categories:

- **[User](user/README.md)** — using APME on your Ansible content: the CLI,
  rule configuration, the Portal UI, MCP and REST integrations, and the rule
  reference.
- **[Admin](admin/README.md)** — deploying and operating APME: the Podman
  pod, bootc VM, and operator installations, AI provider configuration,
  gateway safeguards, and troubleshooting.
- **[Contributor](contributor/README.md)** — working on APME itself:
  development setup, the test plan, architecture, design docs, and project
  research.

## What APME checks

- **Lint** (L) — style, correctness, best practice
- **Modernize** (M) — ansible-core migration guidance
- **Risk / security** (R) — advisory and behavioral risk
- **Secrets** (SEC) — Gitleaks-backed credential detection
- **Collection health & Python CVE audit** — optional supply-chain validators
- **AAP-specific** (A) — platform compatibility

The current rule count and per-rule status live in the generated
[rule catalog](user/rules/RULE_CATALOG.md).

## Deployment options

| Method | Best for |
|--------|----------|
| CLI (`pip install` from a git tag) | Quick evaluation, CI pipelines, single user |
| Podman pod | Development, full feature set |
| bootc VM | Production single-node, atomic upgrades |
| [APME Operator](https://github.com/ansible/apme-operator) | Kubernetes / OpenShift |

## Project resources

- [Repository README](https://github.com/ansible/apme#readme) — overview, install, quick start
- [Contributing](https://github.com/ansible/apme/blob/main/CONTRIBUTING.md) — DCO, commit signing, workflow
- [Security policy](https://github.com/ansible/apme/blob/main/SECURITY.md) — how to report vulnerabilities
- [Changelog](https://github.com/ansible/apme/blob/main/CHANGELOG.md) — notable changes per release
- [SOP](https://github.com/ansible/apme/blob/main/SOP.md) — standard operating procedures index
- [Architecture Decision Records](https://github.com/ansible/apme/blob/main/.sdlc/adrs/README.md) — every architectural decision, indexed

> This site is rebuilt automatically whenever an APME release is published
> ([ADR-080](https://github.com/ansible/apme/blob/main/.sdlc/adrs/ADR-080-docs-site-gh-pages.md)).
> Documents are edited in the repository — the `edit` link at the top of each
> page points at the source file.
