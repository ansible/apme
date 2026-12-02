---
name: tox
description: >
  Reference for running lint, test, build, and pod commands via tox.
  Agents MUST use tox for all quality gates — never invoke pytest, ruff,
  mypy, prek, or shell scripts directly. This skill is the canonical
  lookup table for which tox environment to use.
argument-hint: "[environment-name]"
user-invocable: true
metadata:
  author: APME Team
  version: 1.0.0
---

# tox — Sole Developer & Agent Orchestration Tool (ADR-047)

## Usage

```
/tox                  # Show full environment reference
/tox lint             # How to run lint
/tox unit             # How to run unit tests
/tox up               # How to start the pod
/tox build-clean      # How to do a clean rebuild
/tox <env>            # Lookup any tox environment
```

tox is the **only** way to run lint, test, build, and pod commands in this
project. Do not invoke `pytest`, `ruff`, `mypy`, `prek`, or shell scripts
directly. Every task maps to a `tox -e <env>` command.

## Hard Rules

1. **Never run `pytest` directly.** Use `tox -e unit`, `tox -e integration`,
   `tox -e ai`, or `tox -e ui`.
2. **Never run `ruff`, `mypy`, or `prek` directly.** Use `tox -e lint`.
3. **Never run `./scripts/gen_grpc.sh` directly.** Use `tox -e grpc`.
4. **Never run `./containers/podman/*.sh` directly.** Use `tox -e build`,
   `tox -e up`, `tox -e down`, or `tox -e cli`.
5. **Pass extra arguments after `--`.** Example: `tox -e unit -- -k test_sbom`.
6. **In CI, use `uvx --with-requirements ci/tox-requirements.txt tox -e <env>`** instead of installing tox (#591).

## Environment Reference

### Quality gates

| Environment | What it runs | When to use |
|-------------|-------------|-------------|
| `tox -e lint` | `prek run --all-files` (ruff, mypy, pydoclint, uv-lock) | Before every commit. Verification step for all tasks. |

`tox -e frontend-audit` reports npm workspace advisories; pass `-- --omit=dev`
to restrict the report to production dependencies. Findings produce a nonzero exit.

### Test suites

| Environment | What it runs | When to use |
|-------------|-------------|-------------|
| `tox -e unit` | `pytest` with `--cov-fail-under=70` | After any code change. |
| `tox -e unit -- -k <pattern>` | Single test or test pattern | Debugging a specific test. |
| `tox -e unit -- --no-cov` | Tests without coverage overhead | Quick iteration. |
| `tox -e integration` | `pytest tests/integration/` against an externally managed PostgreSQL (needs OPA binary) | After engine or validator changes. |
| `tox -e integration-local` | Disposable PostgreSQL container, then `tox -e integration` | Repeatable local integration setup when PostgreSQL is not already running. |
| `tox -e e2e` | Full pod lifecycle e2e: rebuild, start pod, scan, assert violations | After container/pod/deployment changes. |
| `tox -e ai` | `pytest` with AI extras (abbenay) | After AI/remediation changes. |
| `tox -e ui` | Playwright checks for the RHDH Local UI (needs `tox -e up`) | After Local host or UI changes. |
| `tox -e ui-native` | Legacy native UI Playwright checks (needs its separate native UI + Gateway) | Only when changing or checking the legacy native host. |
| `tox -e ui-workflow-browser` | Chromium smoke for the shared BUI harness; the test serves `frontend/backstage/dist-dev` itself | After shared workflow browser or harness changes; build first with `tox -e frontend-ci,frontend-dev-build`. |
| `tox -e ui-workflow-pack` | Build/test the BUI host workspace and pack `@apme/ui-workflow` | After `frontend/packages/ui-workflow` or TypeScript changes. |

### Code generation

| Environment | What it runs | When to use |
|-------------|-------------|-------------|
| `tox -e openapi` | Export `docs/api/openapi.v1.json` from FastAPI | After Gateway REST route/schema changes. |
| `tox -e openapi -- --check` | Fail if the committed OpenAPI artifact is stale | CI / prek freshness check. |
| `tox -e grpc` | `scripts/gen_grpc.sh` | After modifying any `.proto` file. |

### Developer tools

| Environment | What it runs | When to use |
|-------------|-------------|-------------|
| `tox -e graph` | `tools/visualize_graph.py` | Visualize a project's ContentGraph as interactive HTML. |
| `tox -e graph -- path/to/project` | Visualize a specific project | Inspect execution flow of any Ansible content. |

### Pod lifecycle

| Environment | What it runs | When to use |
|-------------|-------------|-------------|
| `tox -e up` | Build images + start the pod | After any code/config change. The common case. |
| `tox -e up -- --no-cache` | Full rebuild + start | When cached layers are stale. |
| `tox -e build` | `containers/podman/build.sh` | Build images including checkout APME plugins baked into RHDH (no start). |
| `tox -e build-ui` | Build only the RHDH Local UI image | No host Node or published APME release needed. |
| `tox -e frontend-rhdh-export` | Build packages and export RHDH dynamic plugins | Host-side export development; requires Node/npm and `frontend-ci`. |
| `tox -e down` | `containers/podman/down.sh` | Stop the APME pod. |
| `tox -e wipe` | Stop + wipe DB, sessions, and Abbenay `secrets.json` | Preserve images, wipe state. |
| `tox -e build-clean` | Wipe + rebuild `--no-cache` | Full clean rebuild (no start). |
| `tox -e up-clean` | Wipe + rebuild `--no-cache` + start | Nuclear option — clean slate. |
| `tox -e cli -- <args>` | `containers/podman/run-cli.sh` | Run CLI commands in the pod. |
| `tox -e pm` | Build + start + health-check + open browser | Demo the product. |

### Default set

Running `tox` with no `-e` flag executes: `lint`, `unit`, `integration`, `ai`,
`ui`. CI also runs `ui-workflow-pack` (needs Node/npm); run it locally after
`frontend/packages/ui-workflow` changes.

## Common Agent Workflows

### "I changed Python code, what do I run?"

```bash
tox -e lint              # check style + types
tox -e unit              # run tests
```

### "I changed frontend/packages/ui-workflow or TypeScript in that package"

```bash
tox -e ui-workflow-pack   # root React 18/BUI workspace tests + package; no native install
```

tox substitutes `{name}` in `commands =`. Only use braces for tox placeholders
(`{env_tmp_dir}`, `{posargs}`). Python set literals and f-strings in
`python -c` must use `set((...))` / `%s`, not `{...}`.


### "I changed a proto file"

```bash
tox -e grpc              # regenerate stubs
tox -e lint              # check generated code compiles
tox -e unit              # verify nothing broke
```

### "I need to run one specific test"

```bash
tox -e unit -- -k test_scan_detects_fqcn
tox -e unit -- tests/test_validators.py::test_native_rule_discovery
```

### "I need to verify the full pod works"

```bash
tox -e up                        # builds + starts
tox -e cli -- health-check
tox -e cli -- check /workspace
tox -e down
```

### "List all available environments"

```bash
tox l
```

## Installation

From the repository root, install the tox and tox-uv versions pinned in
[`ci/tox-requirements.txt`](../../../ci/tox-requirements.txt), the same file CI uses.

```bash
uv tool install --python 3.12 --with-requirements ci/tox-requirements.txt tox
```

## Interpreters

`tox.ini` pins `base_python = python3.12` for local parity with the container
images. CI runs `tox -e unit` once per Python version and selects the
interpreter with an override, so there is no per-version environment table:

```bash
tox -e unit -x testenv.base_python=python3.13
```

## Configuration

All tox configuration lives in `tox.ini` at the repo root. Environment
definitions, extras, pass-through env vars, and commands are all there.
Do not scatter test/lint invocations across Makefiles, scripts, or
workflow YAML.
