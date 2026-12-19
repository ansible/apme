# APME - Ansible Policy & Modernization Engine

## Project Constitution

This document is the authoritative source of truth for AI agents. All development must align with these principles.

## Overview

APME is a multi-service system that automates policy enforcement and modernization of Ansible content for AAP 2.5+. Services: Engine (including in-process remediation per ADR-009), Native/OPA/Ansible/Gitleaks Validators, Galaxy Proxy, Gateway (REST + persistence), UI (RHDH Backstage host), CLI.

## Architecture

```text
┌──────────────────────────────── apme-pod ─────────────────────────────┐
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐ │
│  │  Engine  │  │  Native  │  │   OPA    │  │ Ansible  │  │ Gitleaks │ │
│  │  :50051  │  │  :50055  │  │  :50054  │  │  :50053  │  │  :50056  │ │
│  └────┬─────┘  └──────────┘  └──────────┘  └──────────┘  └──────────┘ │
│  ┌────┴─────────────────────────────────────┐  ┌──────────┐          │
│  │         Galaxy Proxy :8765 (PEP 503)     │  │ Abbenay  │          │
│  └──────────────────────────────────────────┘  │  :50057  │          │
│  ┌──────────────────────┐  ┌──────────┐        └──────────┘          │
│  │ Gateway :50060/:8080 │  │ UI :8081 │                              │
│  │ REST + gRPC + DB     │  │ (RHDH)   │                              │
│  └──────────────────────┘  └──────────┘                              │
│  Optional: Collection Health :50058, Dep Audit :50059, OTel :4318/:8889 │
└────────────────────────────────────────────────────────────────────────┘
```

Full pod inventory (including optional validators and observability): see
[architecture.md](/.sdlc/context/architecture.md) and `containers/podman/pod.yaml`.

## Deployment Methods

| Target environment | Method | Reference |
|--------------------|--------|-----------|
| Developer laptop / Linux server (no K8s) | Podman pod (`tox -e up`) | [ADR-004](/.sdlc/adrs/ADR-004-podman-pod-deployment.md) |
| **Kubernetes / OpenShift** | **APME Operator** | [ADR-054](/.sdlc/adrs/ADR-054-production-deployment.md), [apme-operator](https://github.com/ansible/apme-operator) |
| Production single-node VM | bootc image | [ADR-054](/.sdlc/adrs/ADR-054-production-deployment.md) |
| Quick evaluation / CI | CLI daemon (`apme daemon start`) | [CLI Guide](/docs/guides/CLI.md) |

> **Never use Podman on Kubernetes or OpenShift.** Always use the [APME Operator](https://github.com/ansible/apme-operator).

## Key ADRs

| ADR | Decision |
|-----|----------|
| [ADR-001](/.sdlc/adrs/ADR-001-grpc-communication.md) | gRPC for all inter-service communication |
| [ADR-003](/.sdlc/adrs/ADR-003-vendor-ari-engine.md) | Vendored ARI engine (NOT a pip dependency) |
| [ADR-004](/.sdlc/adrs/ADR-004-podman-pod-deployment.md) | Podman pod for local development and single-node non-Kubernetes deployments |
| [ADR-007](/.sdlc/adrs/ADR-007-async-grpc-servers.md) | Async gRPC (grpc.aio) for all servers |
| [ADR-008](/.sdlc/adrs/ADR-008-rule-id-conventions.md) | Rule IDs: L=Lint, M=Modernize, R=Risk, P=Policy, SEC=Secrets |
| [ADR-009](/.sdlc/adrs/ADR-009-remediation-engine.md) | Validators are read-only; remediation is separate |
| [ADR-054](/.sdlc/adrs/ADR-054-production-deployment.md) | **Operator for K8s/OCP**, bootc for VM |
| [ADR-060](/.sdlc/adrs/ADR-060-rest-api-versioning-contract.md) | REST API is a versioned public contract — no breaking changes without version bump |
| [ADR-063](/.sdlc/adrs/ADR-063-multi-platform-container-images.md) | Published images are multi-arch (`linux/amd64` + `linux/arm64`) |

Full list: `.sdlc/adrs/README.md`

## Spec-Driven Development

All features follow: **Spec First → DR for Questions → ADR for Decisions → Traceability**

| Skill | Purpose |
|-------|---------|
| `/sdlc-status` | Dashboard: REQ/DR/ADR status and blockers |
| `/req-new` | Create requirement spec |
| `/task-new` | Create implementation task |
| `/dr-new` | Capture blocking question |
| `/adr-new` | Document architectural decision |

Full workflow: [workflow.md](/.sdlc/context/workflow.md) | Getting started: [getting-started.md](/.sdlc/context/getting-started.md)

## Agent Constraints

- **Follow SOP** — [SOP.md](SOP.md) is the consolidated operating procedures reference; follow it for security, workflow, code quality, CI, git, and release processes
- **tox is the only way to run things** (ADR-047) — `tox -e lint` for quality gates, `tox -e unit` for tests, `tox -e grpc` for proto codegen, `tox -e build`, `up`, `down`, and `cli` for containers. Never run `pytest`, `ruff`, `mypy`, `prek`, or shell scripts directly. See `/tox` skill.
- **Follow ADRs** — no deviation without a new ADR
- **Validators are read-only** — detection only, no file modification; user-facing **check** is read-only, while **remediate** is a separate write path (not validator code)
- **Use gRPC** — all inter-service communication
- **Async servers** — grpc.aio, not synchronous
- **Rule IDs** — L/M/R/P/SEC convention per ADR-008
- **Engine-core services are required** — Engine, Native, OPA, Ansible, and Galaxy Proxy are all required for both the CLI daemon and pod. Their deps are core, not optional extras. Gitleaks, Collection Health, and Dep Audit are optional (`_OPTIONAL_SERVICES`; start with `include_optional=True`). UI, Abbenay, and Gateway are pod-level/enterprise services the CLI daemon does not start. Gateway is co-located in operator deployments (ADR-054) and Podman deployments (ADR-004); ADR-049 plans Gateway embedding in the local daemon.
- Do NOT modify files outside task scope
- Do NOT add features not in requirements
- Ask for clarification if specs are ambiguous

## Quality Gates

Before completing any task, run via **tox only** (ADR-047):
- [ ] `tox -e lint` passes (style, types, docstrings)
- [ ] `tox -e unit` passes (tests with coverage)
- [ ] `tox -e grpc` run after any proto changes
- [ ] TASK verification steps completed

## Security

See [SECURITY.md](/SECURITY.md) for comprehensive guidelines.

**Quick reminders:** prek hooks enforce ruff/mypy/pydoclint on commit. Never commit `.env`. Containers run non-root. Log `[REDACTED]` not secrets.

## Container Rebuild Rules

For every dependency or toolchain update, including a batch that combines
Dependabot PRs, inspect the relevant `containers/**/Dockerfile` files and image
build scripts for matching pins, version ranges, and install commands before
opening the PR. Compare those requirements with the final manifests and
lockfiles. In particular, check `containers/base/Dockerfile` against
`pyproject.toml` and `uv.lock` for Python updates: its separate build dependency
install must allow the project's `setuptools` constraint.

Run `tox -e build-base` when a change affects the shared Python image, and
verify its PR builds pass on both amd64 and arm64. Verify any other affected
images through their build paths as well.

Rebuild required after modifying: `src/**/*.py`, `proto/**/*.proto`, `pyproject.toml`, `containers/**`

**Workflow:** `tox -e down` → `tox -e build` → `tox -e up`

**No rebuild:** `docs/*.md`, `.sdlc/**/*.md`

## Release Process

**Update:** `pyproject.toml` version, `CHANGELOG.md`, container tags

**Checklist:** Tests pass → Security audit green → CHANGELOG updated → Version bumped → Tag `vX.Y.Z` → Images pushed

## References

- [architecture.md](/.sdlc/context/architecture.md) — Container topology, ports, concurrency
- [deployment.md](/.sdlc/context/deployment.md) — Deployment methods (Podman, operator, bootc)
- [conventions.md](/.sdlc/context/conventions.md) — Coding standards
- [SECURITY.md](/SECURITY.md) — Security policy
- [SOP.md](/SOP.md) — Consolidated standard operating procedures
- [CONTRIBUTING.md](/CONTRIBUTING.md) — Development workflow
