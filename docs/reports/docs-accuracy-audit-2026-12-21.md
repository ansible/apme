# Documentation Accuracy Audit — 2026-12-21

**Scope:** Every user-facing document under `docs/` plus `README.md`, `SOP.md`,
and `examples/ci/` was checked for **factual accuracy** against the code and
configuration it describes (`src/`, `containers/podman/pod.yaml`, `tox.ini`,
`pyproject.toml`, `action.yml`, `.github/workflows/`). This is a different
lens from the two prior QA audits (`docs-qa-audit-2026-05-21.md`,
`docs-qa-audit-2026-06-10.md`), which focused on Q&A coverage and structure.

**Method:** concrete claims (commands, flags, ports, counts, image names, env
vars, file paths, version tags) were extracted from each document and
verified against the current implementation. Anything that could not be
verified was either corrected or removed.

## Findings and resolutions

### README.md

| # | Stale claim | Reality (verified) | Fix |
|---|-------------|--------------------|-----|
| 1 | `apme daemon start --include-optional` starts optional validators | `parser.py` / `daemon_cmd.py` define no such flag. Only the Python API `start_daemon(include_optional=True)` (`launcher.py`) supports it | Replaced with pod / Python API guidance |
| 2 | `pip install apme-engine@git+...@v2026.8.2` | Latest release is `v2026.9.4`; CLI.md already pinned `v2026.9.4` | Tag updated, "PyPI" wording dropped (package is not on PyPI — `pypi.org/pypi/apme-engine/json` → 404) |

### SOP.md

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 3 | "full list of 14 non-negotiable invariants" | AGENTS.md now defines **17** architectural invariants | Count corrected |

### docs/guides/TESTING.md

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 4 | `tox -e cli -- --version` smoke test; "Include the APME version (`apme --version`)" | The CLI has no `--version` flag (checked `parser.py`) | Replaced with `--help`; report the git/image tag instead |
| 5 | "Build and start the pod (9 containers)" | `containers/podman/pod.yaml` defines **13** containers (engine, native, opa, ansible, gitleaks, collection-health, dep-audit, postgres, gateway, ui, abbenay, galaxy-proxy, otel-collector) | Count corrected |
| 6 | `apme suppress add L026 --fingerprint …` / `apme suppress remove L026 --fingerprint …` | `--rule-id` is a **required option**, not a positional; `remove` takes a positional **fingerprint prefix** (see `parser.py`, `suppress_cmd.py`, and CLI.md's correct examples) | Examples rewritten to match the real syntax |
| 7 | GitHub Actions example `uses: ansible/apme@v1` with inputs `path` / `fail-on-violations` | No `v1` tag exists (repo tags are `v2026.x.y`); `action.yml` inputs are `engine-address` (required), `target`, `sarif`, `comment`, etc., and its header says to pin a commit SHA until `@v1` (issue #501) | Example rewritten from `action.yml`'s real surface and `examples/ci/github-actions/apme-hosted.yml` |
| 8 | GitLab example with `ghcr.io/ansible/apme-primary:latest` service, `APME_PRIMARY_HOST`/`APME_PRIMARY_PORT` | No `apme-primary` image exists (`containers/ci/images.txt` publishes `apme-engine`, `apme-cli`, …); no `APME_PRIMARY_*` env vars exist anywhere in `src/`. The engine address variable is `APME_ENGINE_ADDRESS` (`cli/discovery.py`) | Example rewritten around the real CLI image + `APME_ENGINE_ADDRESS` |
| 9 | Env-var table row `APME_PRIMARY_ADDRESS` | Variable is `APME_ENGINE_ADDRESS` | Corrected (table and troubleshooting snippet) |
| 10 | Fixtures table missing `sensitive-vars.yml` | Fixture exists and demonstrates M031 (`register_secret`) | Row added |

### docs/guides/DEVELOPMENT.md

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 11 | Source tree lists `cli/_convert.py` ("Internal proto ↔ dict conversion") | No such file; the `cli/` package contains `gateway_client.py`, `sarif.py`, `sbom_cmd.py`, `suppress_cmd.py`, `_exit_codes.py`, `_galaxy_config.py`, `_project_root.py`, `_rules_yml.py`, `_suppressions.py`, `_models.py` (proto conversion lives in `daemon/violation_convert.py`) | Tree listing updated to the actual files |
| 12 | Entry-point table lists 6 of 11 console scripts | `pyproject.toml` defines 11: also `apme-collection-health-validator`, `apme-dep-audit-validator`, `galaxy-proxy`, `apme-gateway`, `apme-mcp` | Table completed; `apme` purpose text now lists all subcommands |
| 13 | Rule ID examples "L002–L119" | Catalog's lowest L rule is L003 | Corrected |

### docs/guides/RULE_CONFIGURATION.md

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 14 | "OPA Custom Bundles … the primary method for adding custom rules today" (with full bundle recipe) | Contradicts AGENTS.md invariant 14 / ADR-042: built-in validator bundles are **closed** — no volume-mounted rules or external Rego injection in shipped deployments | Section reframed: sanctioned path is ADR-042 plugin services; programmatic `OpaValidator(bundle_path=…)` documented as unsupported embedding surface |
| 15 | Per-rule `severity` override values listed as `info…critical` (no `error`) | `cli/_rules_yml.py` accepts `unspecified, info, low, medium, high, error, critical` | `error` added |
| 16 | Rule ID examples "L002–L119" | Same as #13 | Corrected |

### docs/guides/README.md

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 17 | Contents table lists 6 of 11 guides | Directory contains 11 guides (also TESTING, MCP_SERVER, ABBENAY_AI, GIT_REQUIREMENTS, SAFE_GIT_FETCH) | All rows added |

### examples/ci/

| # | Stale claim | Reality | Fix |
|---|-------------|---------|-----|
| 18 | `pip install apme-engine` / `uv pip install --system apme-engine` (README.md, pre-commit/README.md, github-actions/apme-format.yml) | `apme-engine` is **not published to PyPI** (404); README.md's own install line uses a git tag | All install commands switched to the pinned git-tag form |
| 19 | "APME requires Python 3.10+" (README.md, github-actions/README.md) | `pyproject.toml` declares `requires-python = ">=3.12"` | Corrected to 3.12+ |

## Verified as accurate (no changes needed)

- **DEPLOYMENT.md** — 13-container pod inventory, all daemon ports
  (engine 50051, native 50055, opa 50054, ansible 50053, galaxy_proxy 8765;
  optional gitleaks 50056, collection_health 50058, dep_audit 50059), OPA
  base image `openpolicyagent/opa:1.17.1`, Abbenay loopback topology,
  no-Gateway-in-`launcher.py` (ADR-049 co-location not implemented).
- **CLI.md** — subcommands, flags, `APME_ENGINE_ADDRESS` discovery order,
  suppress syntax, GitHub Actions example (pinned git-tag install +
  `upload-sarif`), CLI-vs-deployment capability matrix.
- **MCP_SERVER.md** — tool inventory and workflows match `src/apme_mcp/`;
  `apme-mcp` entry point, `plugins/apme/` bundle, loopback-only Gateway URL
  policy all verified.
- **ABBENAY_AI.md** — Gateway admin proxy route table matches
  `src/apme_gateway/api/abbenay_proxy.py`; `ABBENAY_HTTP_AUTH=0`, host port
  8787, Unix-socket `APME_ABBENAY_ADDR` match `containers/podman/pod.yaml`.
- **MOLECULE.md**, **PODMAN_OPA_ISSUES.md**, **GIT_REQUIREMENTS.md**,
  **SAFE_GIT_FETCH.md** — spot-checked against code; no discrepancies found
  (512 MiB / inode tmpfs quotas match `scm/safe_fetch.py`).
- **architecture/00–18** — every port reference in the series matches
  `containers/podman/pod.yaml`; stage documents are internally consistent and
  cross-linked.
- **api/README.md** — `tox -e openapi` env exists; `docs/api/openapi.v1.json`
  present; WebSocket/SSE caveats accurate.
- **Gateway routes** referenced from RULE_CONFIGURATION.md
  (`PUT /api/v1/rules/{id}/config`, `GET /api/v1/stats/ai-acceptance`) exist
  in `src/apme_gateway/api/router.py`; severity numeric mapping (0–6) matches
  `graph/severity.py`.

## Non-docs finding (flagged for maintainers)

- **`action.yml` installs `apme-engine` from PyPI** (`uv pip install --system
  "apme-engine[==$version]"`), but the package is not published to PyPI. The
  action is documented as unreleased (pin by SHA, issue #501); the install
  step needs the git-tag form (or a PyPI publishing workflow) before `@v1`
  can ship. Not changed in this audit — tracked here so it is not lost.

## Ongoing risks

- Pinned example versions (e.g. `v2026.9.4`) will drift as releases ship;
  the docs-site workflow added alongside this audit rebuilds the site on
  every release, which is a natural hook for a future "latest tag" rewrite.
- `docs/rules/RULE_CATALOG.md` and `REMEDIATION_TIER_REPORT.md` are
  auto-generated — never hand-edit them.
