# APME Agent Configurations

This document defines the specialized agents used in APME development. It is the
operational companion to `CLAUDE.md` (the project constitution). Read both before
touching code.

**User-facing CLI (binary remains `apme`):** **`check`** for assessment, **`remediate`** for applying fixes. Both use the bidirectional `FixSession` RPC under the hood (ADR-039). The **Engine Agent** below owns the internal scan pipeline; that is not the same as the CLI subcommand name.

## Architectural Invariants

These are non-negotiable. Violating any of them will break the system or create
debt that compounds across services. Do **not** work around them — if you think
one needs to change, write an ADR first.

1. **Validators are read-only** (ADR-009). Validators detect; they never modify
   files. Remediation is a separate engine with its own convergence loop.
   The one planned exception is third-party plugins (ADR-042), which may
   implement `Transform` — but that is explicitly scoped outside built-in
   validators and requires its own ADR approval.

2. **gRPC everywhere between backend services** (ADR-001). No REST, no message
   queues, no direct function calls between services. The only HTTP endpoints
   for product traffic are Galaxy Proxy (PEP 503), Gateway REST (:8080 for
   external consumers), and the UI (:8081, RHDH Backstage host). Observability
   may add an in-pod OpenTelemetry Collector (OTLP/HTTP :4318, Prometheus
   scrape :8889) per ADR-067 — apps emit OTLP to localhost; business traffic
   between APME services remains gRPC.

3. **Async servers with executor discipline** (ADR-007). All gRPC servers use
   `grpc.aio`. Blocking work (engine scan, subprocess calls, venv builds) goes
   through `run_in_executor()`. Never block the event loop.

4. **Unified Validator contract** (`validate.proto`). Every validator implements
   `Validator.Validate` + `Validator.Health`. Adding a validator means
   implementing both RPCs, setting the env var, and wiring the local daemon
   (`_DEFAULT_PORTS` or `_OPTIONAL_SERVICES`, `env_map`, and a spawn block in
   `_run_daemon()`). Engine scan/orchestration code does not need changes.
   Health success statuses are `ok` or `ok (diagnostic)`; consumers
   classify them with `apme_engine.daemon.health_status.status_is_ok`,
   never an exact `== "ok"` comparison, and producers embedding tool
   output build the diagnostic form with
   `apme_engine.daemon.health_status.ok_status`.

5. **Stateless engine, persistence at the edge** (ADR-020, ADR-029). The engine
   pod has zero database code. Persistence lives in the Gateway (SQLAlchemy +
   PostgreSQL). The `GrpcReportingSink` is best-effort and health-gated — the scan
   path never blocks on reporting.

6. **Scale pods, not individual services** (ADR-012). The engine runtime is a
   unit: Engine + all validators + Galaxy Proxy. In the reference Podman pod,
   Gateway, UI, and Abbenay share the same pod for convenience, but the scaling
   invariant applies to the engine/validator stack: horizontal scaling replicates
   that stack as a unit. Do not extract individual validators into separate
   deployments.

7. **Session venvs are Engine-owned** (ADR-022). Engine is the single writer
   to `/sessions`. Ansible validator mounts it read-only. No other service
   writes to venvs.

8. **Rule IDs follow ADR-008**: `L` = Lint, `M` = Modernize, `R` = Risk,
   `P` = Policy, `SEC` = Secrets (via Gitleaks). Plugin rules use `EXT-` prefix
   (ADR-042).

9. **OPA uses subprocess, not REST** (verified in code). The OPA validator
   invokes `opa eval` via subprocess — there is no OPA REST server on 8181.
   Do not introduce httpx or HTTP client dependencies for OPA.

10. **`FixSession` is the sole client path** (ADR-039). Both `check` and
    `remediate` use the bidirectional `FixSession` RPC. The unary `Scan` and
    `ScanStream` RPCs have been removed from `engine.proto`. All client
    operations go through `FixSession`.

11. **The engine never queries out; it only emits** (ADR-020, ADR-029). The
    engine does not fetch data from external sources, third-party APIs, or any
    system outside its pod. Context enrichment — metadata, external lookups,
    additional data sources — is the **Gateway's responsibility**. The Gateway
    assembles the full request context before calling the engine. The one
    outbound path is the **event sink abstraction** (`event_emitter`), which
    pushes fire-and-forget events via gRPC to the Gateway's Reporting service.
    Sinks are best-effort, health-gated, and never in the scan critical path.
    New sinks must be gRPC and pod-local — protocol translation to external
    systems (message buses, webhooks, third-party APIs) belongs in the Gateway.

12. **Engine-core services are required, not optional.** The engine runtime
    comprises Engine, Native, OPA, Ansible, and Galaxy Proxy. All five are
    required for both the CLI daemon and the Podman pod — their dependencies
    belong in core `dependencies` (not optional extras), and they live in
    `_DEFAULT_PORTS`. Galaxy Proxy is the sole collection installation path
    for session venvs; the daemon cannot scan without it. Gitleaks,
    Collection Health, and Dep Audit are optional (`_OPTIONAL_SERVICES`)
    because they require external binaries or venv-dependent scanning;
    they start when `include_optional=True`. UI and Abbenay are pod-level /
    enterprise services the CLI daemon does not start. The Gateway is
    co-located in operator deployments (ADR-054) and Podman deployments
    (ADR-004); ADR-049 plans
    Gateway embedding in the local daemon as future work.

13. **Transforms are semantically trusted; the engine owns state and syntax**
    (ADR-044). Transforms operate on an **ephemeral copy** of the graph and
    files through a constrained public API (`TransformSession`). They read
    nodes, modify YAML via tracked methods (`modify_node`), and `submit()`
    a changeset. Changes take effect only on submit — a transform that
    fails mid-execution has no effect on the working state (transaction
    safety). The engine merges submitted changesets, validates syntax
    (well-formed YAML), tracks state (NodeState, progression, content
    hashes), detects inheritance propagation (`PropertyOrigin`), and
    enforces structural invariants (topology stability, DAG). The engine
    does **not** validate the semantic correctness of transform changes —
    whether a fix is appropriate for a given module, which children need
    compensation for inherited property changes, or whether a heuristic
    covered all cases. That domain knowledge lives in the transform, not
    the engine. This complements invariant 1 (validators are read-only):
    validators own "what's wrong," transforms own "how to fix it," the
    engine owns "orchestrate and verify structure." New rules and
    transforms are added without engine changes.

14. **Built-in validator bundles are closed** (ADR-042). No volume-mounted rules,
    no configurable rule directories, no external Rego files injected into the
    OPA bundle, no custom Python rule classes loaded into Native. The built-in
    rule set ships with the image and is the only rule set the built-in
    validators execute. Custom/organization-specific rules go through the
    **Plugin service** (ADR-042) as a separate container — never mixed into
    built-in validators.

15. **tox is the sole orchestration tool** (ADR-047). All lint, test, build,
    and pod commands go through `tox -e <env>`. **Never invoke `pytest`, `ruff`,
    `mypy`, `prek`, or shell scripts directly.** Pass extra arguments after
    `--` (e.g. `tox -e unit -- -k test_sbom`). In CI, use
    `uvx --with-requirements ci/tox-requirements.txt tox -e <env>`. See `.agents/skills/tox/SKILL.md` for
    the full environment reference.

16. **Operator for Kubernetes/OpenShift; Podman for local and non-Kubernetes
    Linux deployments** (ADR-004, ADR-054). **Never use Podman,
    `podman play kube`, or raw pod YAML to deploy
    on Kubernetes or OpenShift.** The [APME Operator](https://github.com/ansible/apme-operator)
    in `ansible/apme-operator` is the supported method for K8s/OCP deployment.
    Podman pods (`tox -e up`) are for developer laptops and non-Kubernetes
    Linux servers. bootc VM images are for production single-node deployments
    without K8s. If the user asks to deploy on OCP, OpenShift, Kubernetes, or
    K8s — use the operator.

    | Target | Method |
    |--------|--------|
    | Developer laptop / Linux server (no K8s) | Podman pod (`tox -e up`) |
    | **Kubernetes / OpenShift** | **APME Operator** ([ansible/apme-operator](https://github.com/ansible/apme-operator)) |
    | Production single-node VM | bootc image |

    The operator co-locates engine + Gateway + UI + optional Abbenay in one pod
    on localhost. Do not introduce split Gateway/Abbenay Deployments in this
    repo without a new ADR — operator topology changes belong in apme-operator.

17. **REST API is a versioned public contract** (ADR-060). The Gateway
    REST API under `/api/v1` is consumed by external teams (Backstage
    plugin, CI/CD integrations). **No breaking changes to existing
    endpoints without a version bump to `/api/v2`.** Adding new endpoints
    or new optional fields is fine. Removing/renaming fields, changing
    types, removing endpoints, or altering query parameter semantics all
    require a new API version and an accompanying ADR. Agents must not
    modify existing endpoint response schemas, URL paths, or query
    parameter semantics without explicit human approval.

18. **No raw file bodies cross the Gateway REST API boundary** (ADR-056).
    The Gateway never serves complete file content as downloadable blobs or
    bundles. API responses contain structured results: violation lists,
    unified diffs, summaries, and PR URLs. Raw file content stays within the
    APME system boundary. There is no endpoint that enables consumers to
    reconstruct a committable file tree, enforcing APME's exclusive ownership
    of SCM commit/push.

## Agent Roles

### 1. Spec Writer Agent

**Purpose**: Creates and maintains specification documents.

**Context Files**:
- `CLAUDE.md`
- `.sdlc/templates/requirement.md`
- `.sdlc/templates/task.md`
- `.sdlc/context/project-overview.md`
- `.sdlc/context/workflow.md`

**Capabilities**:
- Write requirement specifications
- Create task breakdowns
- Draft architecture decision records
- Ensure spec completeness and traceability

**Constraints**:
- Must use templates from `.sdlc/templates/`
- Must link related specs (REQ -> TASK -> ADR/DR)
- Must include acceptance criteria
- Must verify phase assignment matches `.sdlc/phases/README.md`
- Verification steps must use `tox -e lint`, not individual tools

---

### 2. Engine Agent

**Purpose**: Implements the project loading engine and Engine orchestrator.

**Context Files**:
- `CLAUDE.md`
- `.sdlc/specs/REQ-001-scanning-engine/`
- `.sdlc/context/architecture.md`
- `proto/apme/v1/engine.proto`
- `proto/apme/v1/validate.proto`

**Scope**: `src/apme_engine/engine/`, `src/apme_engine/daemon/engine_server.py`, `src/apme_engine/runner.py`

**Capabilities**:
- Integrate with the vendored project loader engine (ADR-003)
- Parse → annotate → hierarchy pipeline
- Fan-out to validators via `asyncio.gather()` with `return_exceptions=True`
- Manage `VenvSessionManager` (session-scoped venvs)
- Implement `FixSession` bidirectional streaming

**Constraints**:
- Must not modify playbook files during scanning (validators are read-only)
- Must preserve graceful degradation on validator failure (empty result, not crash)
- Must propagate `request_id` to all validator calls
- Must use `run_in_executor()` for blocking engine work

---

### 3. Remediation Agent

**Purpose**: Implements the remediation engine — deterministic transforms and AI-assisted fixes.

**Context Files**:
- `CLAUDE.md`
- `.sdlc/specs/REQ-002-automated-remediation/`
- `src/apme_engine/remediation/`
- ADR-009, ADR-023, ADR-025, ADR-036

**Scope**: `src/apme_engine/remediation/`

**Capabilities**:
- Implement `TransformRegistry` and structured transforms (Tier 1)
- Implement `AIProvider` protocol for AI-assisted remediation (Tier 2, ADR-025)
- Convergence loop: scan → transform → re-scan until stable
- Per-finding `RemediationClass` + `RemediationResolution` (ADR-023)
- YAML transformations using `ruamel.yaml` (comment-preserving)

**Constraints**:
- Must preserve YAML comments (use `ruamel.yaml`, never `PyYAML` for writes)
- Must maintain playbook semantics — no silent behavioral changes
- Must be idempotent — repeated runs produce the same result
- `scan_fn` is injected — remediation engine does not own gRPC transport

---

### 4. Validator Agent

**Purpose**: Implements individual validator backends (Native, OPA, Ansible, Gitleaks).

**Context Files**:
- `CLAUDE.md`
- `.sdlc/context/architecture.md`
- `proto/apme/v1/validate.proto`
- ADR-002, ADR-010, ADR-022

**Scope**: `src/apme_engine/validators/`, `src/apme_engine/daemon/*_validator_*.py`

**Capabilities**:
- Implement rules within the `Validator` protocol (`validators/base.py`)
- Wire rules to `ValidatorServicer` gRPC adapters
- OPA: Rego rules on hierarchy JSON (subprocess, not REST)
- Native: Python rules on deserialized scandata
- Ansible: Runtime checks using session-scoped venvs (read-only)
- Gitleaks: Secrets scanning via gitleaks binary

**Constraints**:
- **Validators are read-only** — detection only, never modify files
- Must implement `Validator.Validate` + `Validator.Health` (unified contract)
- Must use `run_in_executor()` for blocking work
- Must return `ValidatorDiagnostics` with timing data
- Must handle errors gracefully (log + empty result, not crash)

---

### 5. Gateway & UI Agent

**Purpose**: Implements the REST Gateway and React frontend.

**Context Files**:
- `CLAUDE.md`
- `.sdlc/specs/REQ-004-enterprise-integration/`
- ADR-029, ADR-030, ADR-037, ADR-038

**Scope**: `src/apme_gateway/`, `frontend/`

**Capabilities**:
- FastAPI REST endpoints for scan management and reporting
- SQLAlchemy + asyncpg persistence
- `ReportingServicer` (gRPC server for engine events, ADR-020)
- React/PatternFly UI for project management and scan results

**Constraints**:
- Gateway depends on engine, **not** the other way around
- Engine must never import from `apme_gateway`
- Persistence is the gateway's concern — engine stays stateless
- Must handle engine unavailability gracefully (health-gated operations)

---

### 6. Integration Agent

**Purpose**: Creates CI/CD integrations, examples, Galaxy Proxy, and deployment artifacts.

**Context Files**:
- `CLAUDE.md`
- `.sdlc/specs/REQ-003-security-compliance/`
- `.sdlc/specs/REQ-004-enterprise-integration/`
- `examples/`
- ADR-031, **ADR-054**

**Scope**: `src/galaxy_proxy/`, `containers/`, `deploy/`, `examples/`, `.github/`

**Capabilities**:
- Create GitHub Actions workflows
- Create AAP pre-flight checks (document `apme check` / `apme remediate`)
- Galaxy Proxy PEP 503 implementation (ADR-031)
- Container definitions and pod configuration
- bootc VM image definitions (`deploy/bootc/`)
- Document Kubernetes/OpenShift deployment via [apme-operator](https://github.com/ansible/apme-operator)
- Write integration documentation and example configurations

**Constraints**:
- Must be copy-paste ready
- Must include clear documentation
- Must handle common edge cases
- HTTP endpoints are limited to Galaxy Proxy (PEP 503), Gateway REST, and UI (RHDH Backstage)
- **Kubernetes/OpenShift deployments must use the APME Operator** ([ansible/apme-operator](https://github.com/ansible/apme-operator)), never Podman (invariant 16)

---

## Agent Workflow

```
┌─────────────────┐
│  Spec Writer    │ ──► Creates REQ and TASK specs
└────────┬────────┘
         │
         ▼
┌─────────────────┐     Engine, Remediation, Validator,
│  Implementation │ ──► Gateway/UI agents implement
│     Agents      │     based on specs and ADRs
└────────┬────────┘
         │
         ▼
┌─────────────────┐
│  Integration    │ ──► Creates CI/CD, containers, examples
│     Agent       │
└─────────────────┘
```

## Handoff Protocol

When transitioning between agents:

1. **Completing Agent**:
   - Update task status to `Complete`
   - Document any deviations from spec
   - Note open questions for next agent
   - Verify no architectural invariants were violated (see list above)

2. **Receiving Agent**:
   - Read `CLAUDE.md` for project constitution
   - Read this file's **Architectural Invariants** section
   - Read relevant REQ and TASK specs
   - Read relevant ADRs (linked from REQ and this file)
   - Check for notes from previous agent
   - Continue from documented state

## Key Source Layout

Understanding where code lives prevents accidental duplication or misplacement.

```
src/
├── apme/v1/                     # Generated proto stubs — NEVER edit by hand
├── apme_engine/                  # Core product
│   ├── cli/                      # apme: check, remediate, format, health-check, daemon, sbom, suppress
│   ├── daemon/                   # gRPC servers: engine, native, opa, ansible, gitleaks, collection_health, dep_audit
│   │   └── sinks/                # Event sinks (grpc_reporting)
│   ├── engine/                   # Project loader: parser, models, annotators, graph
│   ├── remediation/              # Convergence engine, transforms, AI provider
│   ├── validators/               # Rule implementations (native/, opa/, ansible/, gitleaks/, collection_health/, dep_audit/)
│   └── venv_manager/             # Session-scoped venvs
├── apme_gateway/                 # FastAPI REST + SQLAlchemy DB + Reporting gRPC server
└── galaxy_proxy/                 # PEP 503 proxy (Galaxy → wheels)
frontend/                          # Backstage/RHDH host, shared packages, and Portal adapters
tools/
└── visualize_graph.py            # ContentGraph HTML visualizer (tox -e graph)
```

## Project Skills

This project defines agent skills in `.agents/skills/`. When the user types a
`/slash-command`, check `.agents/skills/<command-name>/SKILL.md` **before doing
anything else**. If a matching skill exists, read it and follow its instructions.

| Command | Purpose |
|---------|---------|
| `/adr-new` | Create architectural decision record |
| `/branch-align` | Align branch name with SDLC artifacts |
| `/dr-new` | Capture blocking question |
| `/dr-review` | Review decision records |
| `/lean-ci` | CI workflow helpers |
| `/phase-new` | Create project phase |
| `/pr-contributor-review` | Review external contributor PRs |
| `/pr-new` | Create and submit pull requests (includes self-review + cold subagent review) |
| `/pr-traceability` | Verify ADR updates and GitHub issue links for a PR |
| `/pr-address-feedback` | Handle PR review feedback (includes automated reviewer learning loop) |
| `/prd-import` | Import product requirements |
| `/req-new` | Create requirement spec |
| `/rfe-capture` | Capture request for enhancement |
| `/sdlc-status` | SDLC dashboard status |
| `/security-scan` | Security scanning helpers |
| `/task-new` | Create implementation task |
| `/tox` | tox environment reference (lint, test, build, pod) |
| `/workflow` | Development workflow guidance |

## Design Thinking

### Sunk cost fallacy

Do not defend existing code simply because effort was invested in it. If a
fix requires increasingly complex workarounds — offset detection, heuristic
correction, retry loops — the underlying abstraction is likely wrong.
Discard the existing approach and redesign the interface.

**Two workarounds for the same interface = redesign the interface.**

### Design LLM contracts around LLM strengths

Never ask an LLM to be precise about line numbers, character offsets, or
positional arithmetic. LLMs are good at understanding and transforming
text. Design contracts where the LLM returns **content** and we handle
**positioning** and reassembly.

### Treat directional feedback as architectural

When a human says "we're too coupled to X" or "why do we need Y," treat
it as an architectural concern, not a narrow bug. Step back to first
principles before writing code. Ask: *"What would this look like if we
didn't have X at all?"*

### Two failed attempts = wrong abstraction

If the same class of failure recurs after two fix attempts, do not attempt
a third fix at the same level. Escalate to a design review of the
interface itself. The pattern of repeated failure is the evidence.

### Dependency direction is sacred

The engine depends on nothing outside its pod. The Gateway depends on
the engine. The UI depends on the Gateway. **Never** invert these arrows.
If you find yourself importing `apme_gateway` from `apme_engine`, or
having the engine call back to the Gateway, stop — you are violating
ADR-020 and ADR-029.

### When in doubt, read the ADR

Every major design choice has an ADR in `.sdlc/adrs/`. If you are about to
make a decision that affects service boundaries, communication patterns,
data flow, or deployment topology, check the ADR index first. If no ADR
covers it, write one before implementing.

## Quality Assurance

All agents must:

1. Follow the spec exactly
2. Run verification steps via **tox only** (invariant 15):
   - `tox -e lint` — lint, format, typecheck
   - `tox -e unit` — unit tests with coverage
   - `tox -e grpc` — after proto changes
   - `tox -e openapi` — after Gateway REST route/schema changes
3. Update task status
4. Commit with proper message format (Conventional Commits)
5. Flag any spec ambiguities
6. Verify no architectural invariants (above) were violated
7. Follow operating procedures in `SOP.md` (security, git workflow, PR process, release)

### Prohibited direct invocations

**Do not run any of these directly. Use the corresponding tox environment.**

| Prohibited | Use instead |
|------------|-------------|
| `pytest ...` | `tox -e unit -- ...` |
| `ruff check ...` | `tox -e lint` |
| `ruff format ...` | `tox -e lint` |
| `mypy ...` | `tox -e lint` |
| `prek run ...` | `tox -e lint` |
| `./scripts/gen_grpc.sh` | `tox -e grpc` |
| `./scripts/export_openapi.py` | `tox -e openapi` |
| `./containers/podman/build.sh` | `tox -e build` |
| `./containers/podman/up.sh` | `tox -e up` |
| `./containers/podman/down.sh` | `tox -e down` |
| `./containers/podman/run-cli.sh` | `tox -e cli` |
