# MCP Review Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve PR #949 review findings affecting MCP packaging, lint/type checks, operation state, and remediation lifecycle.

**Architecture:** Keep MCP as an optional Gateway-backed integration. Preserve one operation-state contract across Gateway, MCP server, Skill, docs, and tests. Validate both source behavior and built artifacts.

**Tech Stack:** Python, MCP SDK, FastAPI Gateway client, pytest through tox, setuptools/wheel, pydoclint, mypy.

**Spec:** PR #949 review findings and repository invariants in `AGENTS.md`.

## Global Constraints

- Use `tox` for lint and tests; never invoke pytest, mypy, ruff, or prek directly.
- Preserve unrelated working-tree changes.
- Do not change public Gateway API versions or response schemas without evidence.
- Keep MCP dependency optional for base APME installs.

### Task 1: Capture failing behavior

**Files:**
- Inspect: `src/apme_mcp/`, `tests/mcp/`, `pyproject.toml`, `MANIFEST.in`, `.pre-commit-config.yaml`, MCP docs and Skill files.

- [x] Write or extend focused tests for wheel contents, terminal states, completed-operation details, and repeated remediation.
- [x] Run focused tests through `tox -e unit -- ...` and record expected failures.

### Task 2: Fix packaging and dependency boundaries

**Files:**
- Modify: `pyproject.toml`, `MANIFEST.in`, package/build configuration.
- Test: MCP packaging tests.

- [x] Move MCP SDK to an optional extra without breaking the `apme-mcp` entry point.
- [x] Include bundled Skill/plugin assets in both sdist and wheel.
- [x] Verify clean artifact installation and asset discovery.

### Task 3: Restore lint/type coverage

**Files:**
- Modify: `.pre-commit-config.yaml`, `src/apme_mcp/*.py`, test typing as needed.

- [x] Remove blanket MCP pydoclint exclusion.
- [x] Add accurate Args/Returns/Raises documentation and narrow justified suppressions.
- [x] Align mypy hook dependencies/configuration with imports it checks; unrelated baseline errors remain.

### Task 4: Stabilize operation and remediation contracts

**Files:**
- Modify: MCP server/client and remediation integration code only where tests prove needed.
- Test: `tests/mcp/` and remediation tests.
- Docs: MCP Server guide and bundled Skill.

- [x] Make every terminal status complete polling consistently.
- [x] Preserve terminal operation details in snapshot and SSE paths.
- [x] Make repeated remediation safe around existing drafts and terminal operations.
- [x] Synchronize docs and Skill status descriptions.

### Task 5: Verify and report

- [ ] Run `tox -e unit` (started; stopped after unrelated environment-dependent failures).
- [ ] Run `tox -e lint` (MCP lint passes; repo-wide baseline mypy/pydoclint/skillmark failures remain).
- [x] Run packaging/artifact checks through repository-supported tox environments.
- [x] Inspect diff and report remaining CI blockers.
