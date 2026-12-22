# Guides

This directory contains **operational guides** — how to set up, develop, and
troubleshoot APME.

## Contents

| Document | Description |
|----------|-------------|
| [CLI.md](CLI.md) | CLI installation, commands, daemon mode, CI usage, limitations |
| [DEPLOYMENT.md](DEPLOYMENT.md) | Podman pod, bootc VM, operator — setup and configuration |
| [DEVELOPMENT.md](DEVELOPMENT.md) | Local setup, tox environments, adding rules, testing |
| [TESTING.md](TESTING.md) | Manual test plan: smoke tests, fixtures, CI/CD integration |
| [RULE_CONFIGURATION.md](RULE_CONFIGURATION.md) | Rule configuration, suppression, dependency scan options |
| [PORTAL_DEPENDENCIES.md](PORTAL_DEPENDENCIES.md) | Portal UI: the Dependencies tab — detected vs declared, source, license, findings |
| [MCP_SERVER.md](MCP_SERVER.md) | `apme-mcp` — MCP adapter over the Gateway REST API |
| [ABBENAY_AI.md](ABBENAY_AI.md) | Abbenay AI provider configuration (OpenRouter, Anthropic, Vertex, Ollama) |
| [GIT_REQUIREMENTS.md](GIT_REQUIREMENTS.md) | Git collections and roles as project dependencies |
| [SAFE_GIT_FETCH.md](SAFE_GIT_FETCH.md) | Gateway Git fetch safeguards (tmpfs quotas, network policy) |
| [MOLECULE.md](MOLECULE.md) | Automatic static Molecule checks and the pinned Red Hat ADT compatibility profile |
| [PODMAN_OPA_ISSUES.md](PODMAN_OPA_ISSUES.md) | Podman rootless troubleshooting for OPA |

## When to Add a Document Here

Add a guide when you need step-by-step instructions for a workflow,
environment setup, or troubleshooting procedure. Guides are task-oriented
("how do I ...") rather than explanatory ("why does it ...").
