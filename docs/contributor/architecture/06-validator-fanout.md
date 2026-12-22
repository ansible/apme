# 06 — Validator Fan-out and Violation Detection

> Previous: [05 — Collection Resolution](05-collection-resolution.md) | Next: [07 — Tier 1 Deterministic Remediation](07-tier1-remediation.md)

## Purpose

After the engine produces a `ContentGraph` and hierarchy payload, the Engine
fans out validation requests to all configured validators in parallel. Each
validator applies its rules and returns violations. Results are merged,
deduplicated, and optionally filtered by rule configs.
Configuration-only uploads also reach fan-out with an empty hierarchy so
Native file checks can assess Molecule content without an Ansible graph.

## Sequence

```mermaid
sequenceDiagram
    participant Engine as EngineServicer
    participant Native as Native :50055
    participant OPA as OPA :50054
    participant Ansible as Ansible :50053
    participant Gitleaks as Gitleaks :50056
    participant CollHealth as Collection Health :50058
    participant DepAudit as Dep Audit :50059

    Engine->>Engine: Serialize ContentGraph (slim JSON)
    Engine->>Engine: Build ValidateRequest

    par asyncio.gather
        Engine->>Native: Validate(hierarchy, graph, files)
        Engine->>OPA: Validate(hierarchy)
        Engine->>Ansible: Validate(hierarchy, venv_path)
        Engine->>Gitleaks: Validate(graph)
        Engine->>CollHealth: Validate(venv_path)
        Engine->>DepAudit: Validate(venv_path)
    end

    Native-->>Engine: ValidatorResult (violations, diagnostics)
    OPA-->>Engine: ValidatorResult
    Ansible-->>Engine: ValidatorResult
    Gitleaks-->>Engine: ValidatorResult
    CollHealth-->>Engine: ValidatorResult (collection findings)
    DepAudit-->>Engine: ValidatorResult (Python CVEs)

    Engine->>Engine: Merge + deduplicate violations
    Engine->>Engine: Apply rule_configs (ADR-041)
    Engine->>Engine: Attach source snippets
```

## Unified Validator Contract

Every validator implements the same gRPC service defined in
`proto/apme/v1/validate.proto`:

```protobuf
service Validator {
  rpc Validate(ValidateRequest) returns (ValidateResponse);
  rpc Health(HealthRequest) returns (HealthResponse);
}
```

**ValidateRequest** carries:

| Field | Used By |
|-------|---------|
| `hierarchy_payload` (JSON bytes) | OPA, Ansible |
| `content_graph_data` (slim JSON bytes) | Native, Gitleaks |
| `files` (File protos) | Native static file checks, Ansible project files, other validator source context |
| `venv_path` | Ansible (read-only) |
| `session_id` | Ansible (session context) |
| `ansible_core_version` | Ansible |
| `request_id` | All (correlation) |

**ValidateResponse** returns:
- `violations[]` — `Violation` protos
- `diagnostics` — `ValidatorDiagnostics` with timing/counts
- `logs[]` — `ProgressUpdate` entries (ADR-033)

## Validator Discovery

Validators are discovered via environment variables:

| Env Var | Validator |
|---------|-----------|
| `NATIVE_GRPC_ADDRESS` | Native (graph and static file rules) |
| `OPA_GRPC_ADDRESS` | OPA (Rego policy rules) |
| `ANSIBLE_GRPC_ADDRESS` | Ansible (runtime checks) |
| `GITLEAKS_GRPC_ADDRESS` | Gitleaks (secrets detection) |
| `COLLECTION_HEALTH_GRPC_ADDRESS` | Collection Health (installed collection checks) |
| `DEP_AUDIT_GRPC_ADDRESS` | Dep Audit (Python CVE scanning) |

Only validators with configured addresses are called. Missing required
validators (`native`, `opa`, `ansible`) fail the scan (ADR-005). Missing
optional validators are skipped when their address is unset.

## Per-Validator Details

### Native Validator (:50055)

Runs independent static Molecule checks over uploaded `files`, and deserializes
`content_graph_data`, when present, into a `ContentGraph` for `GraphRule`
evaluation via `graph_scanner.scan()`. Both run in the Native executor.
Graph rules live under `src/apme_engine/graph/rules/`; the static Molecule
analysis the file rules and Ansible `L057` both need lives in the neutral
`src/apme_engine/molecule/` package with bundled schemas/defaults.

L115–L119 assess effective configuration, local references, lifecycle actions,
unavailable context, and playbook structure. Findings retain original file/line
and YAML paths, use manual review, and remain visible during graph-only
remediation rescans. See [static Molecule validation](../../user/MOLECULE.md).
Local playbook imports are followed statically with cycle/depth guards. L057
reuses the snapshot assessment helper for its runtime exclusion set, including
resolved shared and imported playbooks outside scenario directories.

Rule ID prefixes: **L** (lint), **M** (modernize), **R** (risk).

### OPA Validator (:50054)

Runs `opa eval` via subprocess on the hierarchy JSON payload. Rego policy
rules live in the OPA bundle shipped with the container image.

Rule IDs follow the bundled Rego rules and use **L**, **M**, and **R**
prefixes. No HTTP REST server — OPA is invoked as a subprocess
(architectural invariant 9).

### Ansible Validator (:50053)

Runtime checks using the session-scoped venv. Validates module arguments,
deprecated modules, and runtime behavior against the installed `ansible-core`
version. Mounts the session venv **read-only** (ADR-022).

### Gitleaks Validator (:50056)

Invokes the `gitleaks` binary on serialized content from `content_graph_data`.
Detects hardcoded secrets, tokens, and credentials.

Rule ID prefix: **SEC** (secrets). Optional — requires the external `gitleaks`
binary.

### Collection Health Validator (:50058)

Scans installed Ansible collections in the session venv for lint and
modernization issues. Runs the APME engine against each collection's
content inside `site-packages/ansible_collections/`. Produces findings
tagged with the collection FQCN so violations are attributed to
dependencies rather than the user's project.

Optional — skipped if `COLLECTION_HEALTH_GRPC_ADDRESS` is unset or
`--skip-dep-scan` / `--skip-collection-scan` is passed.

### Dep Audit Validator (:50059)

Scans the session venv's installed Python packages for known CVEs using
`pip-audit`. Returns one violation per CVE with the affected package
name, installed version, fixed version (if available), and advisory ID.

Optional — skipped if `DEP_AUDIT_GRPC_ADDRESS` is unset or
`--skip-dep-scan` / `--skip-python-audit` is passed.

## Fan-out Mechanics

`execute_scan()` in `engine_scan.py` uses `asyncio.gather()` with
`return_exceptions=True` for graceful degradation:

- Each validator call is wrapped in `_call_validator()` which opens an async
  gRPC channel, sends the request, and returns a `_ValidatorResult`.
- A required validator RPC failure aborts the scan with
  `RequiredValidatorDependencyError` instead of returning partial results.
- An optional validator RPC failure (for example Gitleaks or Dep Audit) does
  not abort the scan, but it is surfaced as an `R902` infrastructure
  violation with a fixed client-safe message and validator `source`, so
  failed coverage is never reported as a clean zero-finding scan.
  Scanner-level failures such as a missing binary, timeout, unexpected exit,
  invalid report JSON, or a collection load failure raise through the
  validator servicer to the same `R902` path. Collection Health reports one
  `R902` for each failed collection while retaining findings from collections
  that were assessed. Optional failures during remediation rescans surface the
  same `R902` violation and defer resolution only for findings from the
  validator that failed. Retained failures from the initial scan or a rescan
  are replaced only when a later successful assessment covers the failed
  scope, so a dirty-node rescan does not clear a full-project failure and
  stale outages do not persist in reports after scoped recovery.
- Transport failures (`GraphTransportError`, such as an unencodable input or
  one exceeding transport limits) abort the scan for required and optional
  validators alike. They are excluded from optional-validator graceful
  degradation because the complete assessment request could not be dispatched.
- Progress callbacks report per-validator completion with violation counts
  and rule IDs.

## Post-Fan-out Processing

After all validators return:

1. **Merge** — all violations are concatenated.
2. **Sort** — by file path then line number for stable ordering.
3. **Deduplicate** — by `(rule_id, file, line, diagnostic discriminator)` tuple.
4. **Rule configs** — if `ScanOptions.rule_configs` is set:
   - Disabled rules are filtered out, except validator infrastructure failures
     (`R901`/`R902`), which cannot be suppressed
   - Severity overrides are applied
   - Enforced rules are marked (bypasses `# noqa` for native graph, OPA, and file findings)
5. **Snippets** — `_attach_snippets()` extracts ~10 lines of context around
   each violation from the uploaded file content.

## Diagnostics

`ScanDiagnostics` aggregates timing data:

- `engine_parse_ms`, `engine_total_ms` — from ARI scanner
- `fan_out_ms` — wall clock time for the `asyncio.gather` call
- `validators[]` — per-validator `ValidatorDiagnostics` with rule timings
- `total_ms` — end-to-end scan pipeline time

Displayed with `apme check -v` (summary) or `-vv` (per-rule breakdown).

## Key Source Files

| File | Key types/functions |
|------|---------------------|
| `src/apme_engine/daemon/engine_scan.py` | `execute_scan()`, `_call_validator()`, `VALIDATOR_ENV_VARS` |
| `src/apme_engine/validators/base.py` | `Validator` protocol, `ScanContext` |
| `proto/apme/v1/validate.proto` | `Validator` service, `ValidateRequest`, `ValidateResponse` |
| `src/apme_engine/graph/rules/` | Native graph rule implementations |
| `src/apme_engine/validators/native/` | Native static file rules and bundled Molecule profiles |
| `src/apme_engine/validators/opa/` | OPA subprocess integration |
| `src/apme_engine/validators/ansible/` | Ansible runtime validator |
| `src/apme_engine/validators/gitleaks/` | Gitleaks binary integration |
| `src/apme_engine/validators/collection_health/` | Collection health rule implementations |
| `src/apme_engine/validators/dep_audit/` | Python CVE scanning via pip-audit |

## Related ADRs

- **ADR-001** — gRPC for inter-service communication
- **ADR-002** — OPA subprocess (not REST)
- **ADR-007** — Async gRPC servers
- **ADR-008** — Rule ID conventions (L/M/R/P/SEC)
- **ADR-010** — Unified validator contract
- **ADR-041** — Rule catalog and overrides
- **ADR-076** — Native static file validation alongside graph rules

---

> Next: [07 — Tier 1 Deterministic Remediation](07-tier1-remediation.md)
