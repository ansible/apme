# Using APME

These docs are for people **using APME on their own Ansible content** —
scanning it, understanding findings, suppressing or configuring rules, and
integrating APME with editors, agents, and CI.

## Contents

| Document | Description |
|----------|-------------|
| [CLI.md](CLI.md) | CLI installation, commands, daemon mode, CI usage, limitations |
| [RULE_CONFIGURATION.md](RULE_CONFIGURATION.md) | Rule configuration, suppression, dependency scan options |
| [PORTAL_DEPENDENCIES.md](PORTAL_DEPENDENCIES.md) | Portal UI: the Dependencies tab — detected vs declared, source, license, findings |
| [MCP_SERVER.md](MCP_SERVER.md) | `apme-mcp` — MCP adapter over the Gateway REST API |
| [MOLECULE.md](MOLECULE.md) | Automatic static Molecule checks and the pinned Red Hat ADT compatibility profile |
| [GIT_REQUIREMENTS.md](GIT_REQUIREMENTS.md) | Git collections and roles as project dependencies |
| [api/](api/README.md) | Gateway REST API (v1) reference for external consumers |
| [rules/](rules/README.md) | Rule reference — the generated rule catalog and ID mapping |

## Related

- To run the full stack (UI, AI, persistence), see the
  [deployment docs](../admin/README.md).
- To work on APME itself, see the [contributor docs](../contributor/README.md).
