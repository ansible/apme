# Deployment Guide

APME supports multiple deployment methods depending on your environment and needs.

| Target environment | Method | Details |
|--------------------|--------|---------|
| Developer laptop / Linux server (no K8s) | **Podman pod** | [Below](#podman-pod) |
| **Kubernetes / OpenShift** | **APME Operator** | [Kubernetes section](#kubernetes-and-openshift) / [apme-operator](https://github.com/ansible/apme-operator) |
| Production single-node VM | **bootc VM** | [bootc section](#bootc-vm) / [full guide](../../deploy/bootc/README.md) |
| Quick evaluation / CI | **CLI daemon** | [CLI Guide](../user/CLI.md) |

> **Deploying on Kubernetes or OpenShift?** Use the [APME Operator](https://github.com/ansible/apme-operator)
> in the `ansible/apme-operator` repository. Do not use Podman on K8s/OCP.

All full deployments run the core engine stack (Engine, Native, OPA, Ansible,
Galaxy Proxy). **Podman** and **bootc** reference manifests also start optional
validators (Gitleaks, Collection Health, Dep Audit) by default. **Operator**
deployments run core validators plus Gitleaks, Collection Health, and Dep Audit
only when enabled in the custom resource (ADR-054). The **CLI daemon** runs
Engine plus core validators; optional validators are not started unless
`include_optional=True`. Gateway HTTP/Reporting gRPC co-location in the local
daemon is planned (ADR-049) but not implemented in `launcher.py` yet — use the
Podman pod or start Gateway separately for REST-backed commands such as
`apme sbom`. The difference from full deployment is lifecycle management and
additional pod-level services (Gateway, UI, Abbenay AI; the Podman pod also
ships an in-pod OTel Collector — operator v1 uses an external collector instead).

---

## Podman pod

The primary deployment target is a Podman pod. All backend services run in a single pod sharing `localhost`; the CLI is run on-the-fly outside the pod with the project directory mounted.

### Prerequisites

- Podman (rootless)
- `loginctl enable-linger $USER` (for rootless runtime directory)
- SELinux: volume mounts use `:Z` for private labeling

### Build

From the repo root:

```bash
tox -e build
```

This builds a shared base image, eleven service images, and pulls two official images:

| Image | Source | Purpose |
|-------|--------|---------|
| `apme-engine:latest` | `containers/engine/Dockerfile` | Orchestrator + engine + session venv manager |
| `apme-native:latest` | `containers/native/Dockerfile` | Native Python validator |
| `apme-opa:latest` | `containers/opa/Dockerfile` | OPA + gRPC wrapper |
| `apme-ansible:latest` | `containers/ansible/Dockerfile` | Ansible validator (reads session venvs) |
| `apme-gitleaks:latest` | `containers/gitleaks/Dockerfile` | Gitleaks secret scanner + gRPC wrapper |
| `apme-collection-health:latest` | `containers/collection-health/Dockerfile` | Installed collection health scanner |
| `apme-dep-audit:latest` | `containers/dep-audit/Dockerfile` | Python CVE scanner (pip-audit) |
| `apme-galaxy-proxy:latest` | `containers/galaxy-proxy/Dockerfile` | PEP 503 proxy: Galaxy tarballs → Python wheels |
| `apme-gateway:latest` | `containers/gateway/Dockerfile` | REST API + gRPC Reporting service (PostgreSQL) |
| `apme-ui:latest` | `containers/ui/Dockerfile` | RHDH Local Backstage host with the APME plugins (proxies `/api/v1` to Gateway) |
| `apme-cli:latest` | `containers/cli/Dockerfile` | CLI client |
| `postgres:16` | [Official image](https://hub.docker.com/_/postgres) (pulled) | PostgreSQL sidecar for Gateway persistence (`tox -e up`; preload for offline use) |
| `ghcr.io/redhat-developer/abbenay:v2026.9.0` | [Official image](https://github.com/redhat-developer/abbenay/pkgs/container/abbenay) (pulled) | Abbenay AI daemon (LLM gateway for Tier 2 remediation) |

### Configure Abbenay AI (optional)

Abbenay provides LLM-backed AI remediation (Tier 2). Each developer supplies their own API key:

```bash
cp containers/abbenay/.env.example containers/abbenay/.env
# Edit .env and set your LLM provider API key (e.g., OPENROUTER_API_KEY)
```

The `.env` file is gitignored. Abbenay config is **seeded** from
`containers/abbenay/config/` (or legacy `config.yaml` /
`config.yaml.example`) into `${XDG_CONFIG_HOME:-$HOME/.config}/abbenay/`.
An existing legacy config under `${XDG_CACHE_HOME:-$HOME/.cache}/apme` (or
`APME_CACHE_HOST_PATH`) is migrated there once. That user config directory is
the writable hostPath mount (`0700` / `0600`). Rootful Podman chowns it to UID
1001; rootless keeps host ownership and grants UID 1001 a POSIX ACL so you can
still edit the files. The git checkout is never chowned. Edit
`${XDG_CONFIG_HOME:-$HOME/.config}/abbenay/config.yaml` (or use the Gateway
admin proxy) to change providers/models — runtime configure writes persist
across container restarts.

If `.env` is missing or the key is empty, the Abbenay container starts but model queries return empty results. AI remediation gracefully degrades — Tier 1 deterministic fixes still work.

#### Custom CA certificates

When the pod needs to trust an internal or self-signed CA for outbound HTTPS, set `ABBENAY_CA_BUNDLE` in your `.env` to the absolute path of a PEM CA bundle:

```bash
ABBENAY_CA_BUNDLE=/path/to/ca-bundle.pem
```

The start script (`up.sh`) automatically mounts the bundle into the `abbenay`, `gateway`, and `galaxy-proxy` containers. It sets `NODE_EXTRA_CA_CERTS` for Abbenay and the standard git/HTTP CA variables (`SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `GIT_SSL_CAINFO`) for the gateway and Galaxy Proxy so repo cloning, Galaxy downloads, and API calls trust the same bundle. This is only needed when your network uses non-public CAs.

### Start the pod

```bash
tox -e up
```

This runs `podman play kube containers/podman/pod.yaml`, which starts the pod `apme-pod` with thirteen service containers (Engine, Native, OPA, Ansible, Gitleaks, Collection Health, Dep Audit, Galaxy Proxy, PostgreSQL, Gateway, UI, Abbenay, OTel Collector). The `up.sh` script sources `containers/abbenay/.env` to inject LLM API keys into the Abbenay container. A sessions directory is created for session-scoped venvs.

`up.sh` also injects the same `APME_PROXY_ADMIN_TOKEN` into Engine,
Gateway, and Galaxy Proxy. A host-supplied token is preserved; when it is
unset or blank, `up.sh` generates a random ephemeral token for that pod run
(the token is not printed). Set `APME_PROXY_ADMIN_TOKEN` before
`tox -e up` to use a stable operator-managed value. Podman publishes Galaxy
Proxy port 8765 on host loopback only (`hostIP: 127.0.0.1`).

### Run CLI commands

```bash
tox -e cli                              # default: check .
tox -e cli -- check --json .            # JSON output
tox -e cli -- check --diff .            # dry-run with diffs
tox -e cli -- remediate .               # Tier 1 fixes
tox -e cli -- format --check .          # YAML format check
tox -e cli -- health-check              # health check
```

The CLI container joins `apme-pod`, mounts CWD as `/workspace:Z` (read-write for `remediate`/`format`), and communicates with Engine at `127.0.0.1:50051` via gRPC.

The `remediate` command uses a bidirectional streaming RPC (`FixSession`, ADR-028, ADR-039) for real-time progress and interactive AI proposal review. **`check`** uses the same `FixSession` RPC in check mode.

### Stop the pod

```bash
tox -e down
tox -e wipe    # also delete database and session cache; preserve Abbenay config/secrets
```

### Health check

```bash
apme health-check
```

The CLI discovers the Engine via `APME_ENGINE_ADDRESS` env var, a running daemon, or auto-starts one locally.

Reports status of Engine-core services (Engine, Native, OPA, Ansible, Galaxy
Proxy, Gateway HTTP, Gateway Reporting gRPC) plus optional validators
(Gitleaks, Collection Health, Dep Audit) with latency.

## Container configuration

### Environment variables

#### Engine

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_ENGINE_LISTEN` | `0.0.0.0:50051` | gRPC listen address |
| `NATIVE_GRPC_ADDRESS` | — | Native validator address (e.g., `127.0.0.1:50055`) |
| `OPA_GRPC_ADDRESS` | — | OPA validator address (e.g., `127.0.0.1:50054`) |
| `ANSIBLE_GRPC_ADDRESS` | — | Ansible validator address (e.g., `127.0.0.1:50053`) |
| `GITLEAKS_GRPC_ADDRESS` | — | Gitleaks validator address (e.g., `127.0.0.1:50056`) |
| `COLLECTION_HEALTH_GRPC_ADDRESS` | — | Collection Health validator address (e.g., `127.0.0.1:50058`) |
| `DEP_AUDIT_GRPC_ADDRESS` | — | Dep Audit validator address (e.g., `127.0.0.1:50059`) |
| `APME_REPORTING_ENDPOINT` | — | Gateway gRPC Reporting address (e.g., `127.0.0.1:50060`). Events are pushed after each check or remediate run. |
| `APME_PROXY_ADMIN_TOKEN` | — | Shared admin token sent to Galaxy Proxy `/admin/prepare-collections`. Must match the Gateway and Galaxy Proxy values. In the Podman pod, `up.sh` supplies it to all three containers. |
| `APME_ABBENAY_ADDR` | — | Abbenay AI daemon address. Podman default is `unix:///tmp/abbenay-run/abbenay/daemon.sock` (required when a consumer token is set; `abbenay-client` ≥ 2026.8.7 rejects tokens on plaintext TCP). Also accepts `host:port`. |
| `APME_ABBENAY_TOKEN` | — | Consumer token for Abbenay authentication. Must match a token in Abbenay's `config.yaml`. |
| `APME_AI_MODEL` | — | Default AI model ID (e.g., `anthropic/claude-sonnet-4`). Overridden by UI Settings or CLI `--model`. |
| `APME_RULE_AUTHORITY` | `true` | Set to `true` on exactly one Engine in multi-pod deployments. Only the authority registers the rule catalog to the Gateway (ADR-041). |
| `APME_ENGINE_TLS_CERT_FILE` | — | Server TLS certificate (PEM) for the Engine gRPC server (issue #509, ADR-081). Must be set together with `APME_ENGINE_TLS_KEY_FILE`; switches the bind to a secure port. |
| `APME_ENGINE_TLS_KEY_FILE` | — | Server TLS private key (PEM); must be set together with `APME_ENGINE_TLS_CERT_FILE`. |
| `APME_ENGINE_TLS_CLIENT_CA_FILE` | — | CA bundle (PEM) whose client certificates may connect. Setting it enables mutual TLS (clients must present a certificate). |
| `APME_ENGINE_CLIENT_TLS_CA_FILE` | — | Client-side trust anchor (PEM) for connections **to** the Engine (Gateway, CLI, health probes). When unset, grpc uses its bundled default roots, which do not include private CAs — set this explicitly in production. |
| `APME_ENGINE_CLIENT_TLS_CERT_FILE` | — | Client certificate (PEM) for mutual TLS to the Engine; must be set together with `APME_ENGINE_CLIENT_TLS_KEY_FILE`. |
| `APME_ENGINE_CLIENT_TLS_KEY_FILE` | — | Client private key (PEM) for mutual TLS to the Engine. |

If a validator address is unset, that validator is skipped during fan-out. If Abbenay is unreachable, AI remediation is skipped (Tier 1 deterministic fixes still run).

#### Native

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_NATIVE_VALIDATOR_LISTEN` | `0.0.0.0:50055` | gRPC listen address |

#### OPA

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_OPA_VALIDATOR_LISTEN` | `0.0.0.0:50054` | gRPC listen address |

The OPA validator evaluates Rego policies by invoking ``opa eval`` via subprocess
(see ``opa_validator_server.py``). A local OPA REST server on ``:8181`` may still
start in the container image for readiness probes, but application code does not
proxy gRPC requests to it.

#### Ansible

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_ANSIBLE_VALIDATOR_LISTEN` | `0.0.0.0:50053` | gRPC listen address |

#### Collection Health

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_COLLECTION_HEALTH_VALIDATOR_LISTEN` | `0.0.0.0:50058` | gRPC listen address |

#### Dep Audit

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_DEP_AUDIT_VALIDATOR_LISTEN` | `0.0.0.0:50059` | gRPC listen address |

#### Galaxy Proxy

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_GALAXY_PROXY_URL` | `http://127.0.0.1:8765` | Galaxy proxy base URL |
| `APME_PROXY_ADMIN_TOKEN` | Deployment-managed secret | Shared token used by Engine to request collection preparation and by Gateway to sync Hub configuration |
| `APME_PROXY_REQUIRE_GATEWAY_CONFIG` | `1` in managed pods | Wait for authenticated Gateway configuration before collection access, including when the cache is empty or unavailable. Standalone CLI proxies omit this setting. |
| `LOG_LEVEL` | `INFO` | Galaxy Proxy logging level: `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`. Invalid values fail startup. |

At `INFO` level, Galaxy Proxy logs collection requests, wheel cache
hits/misses, sanitized upstream Galaxy operations and responses, HTTP
response status, download duration, and download size. Tokens, authorization
headers, and response bodies are not logged. Set `LOG_LEVEL=DEBUG` while
diagnosing Galaxy or Automation Hub connectivity.

Collection installation uses the proxy's cached wheels first. On a cache
miss or a cache read failure, the proxy downloads from the configured Galaxy
servers with `ansible-galaxy`, converts the collection to a wheel, and serves
it even if saving the wheel to cache fails.

Portal supplies its connected Private Automation Hub repositories and tokens
through Gateway. Identical configuration refreshes, including the first push
after a proxy restart, preserve the cache. A persisted digest identifies the
sources, credentials, and TLS settings without storing credentials on the
cache volume. Changed configuration invalidates cached wheels; caches from
older releases without a digest are invalidated once. A proxy awaiting its
previous Hub configuration returns 503 for collection requests until Gateway
restores it. Gateway reconciles every 15 seconds, so proxy-only restarts and
failed startup pushes recover. Managed pods wait for that configuration even
when the cache marker is missing; standalone CLI proxies track their active
native configuration. A native daemon preserves unmatched cached artifacts with
reads disabled at startup, binding them only once a collection request establishes
the active scan source. Cache storage failures bypass disk caching and allow fresh Hub
downloads. Before pip resolves the proxy index,
Engine sends the scan's collection specs to the authenticated proxy prepare
endpoint. The proxy calls `ansible-galaxy collection download` with each exact
pin or unpinned FQCN, lets the CLI resolve collection dependencies, converts
the returned tarballs to wheels, and serves them from the cache. No remote
version catalog is fetched. Configured Hub failures do not trigger an implicit
public Galaxy fallback.

When a scan includes Git collections, uv uses the proxy as its sole package
index. The APME images include uv. The proxy relays required Python wheels
from the configured PyPI-compatible index origin. The default public PyPI
configuration also allows `files.pythonhosted.org`. A custom index used by
a mixed scan must serve wheel URLs from its own origin without redirects or
signed query strings.

The engine, Gateway, and proxy share `APME_PROXY_ADMIN_TOKEN`; deployment
configuration injects the same secret into each container. In the Podman pod,
`up.sh` preserves a host-supplied value and otherwise generates a random
ephemeral token per run. Downloads verify TLS certificates by default.
Galaxy server creation/update accepts `validate_certs: true`, `false`, or
`null` (inherit the deployment default). Gateway persists and forwards this
setting to the proxy and scan metadata. Explicit per-server policy takes
precedence over the deployment default. Portal should forward its connected
Hub's `ansible.rhaap.checkSSL` setting.

For a private Hub, configure the platform's CA trust bundle for the Galaxy
Proxy. On Podman, `up.sh` mounts the configured CA bundle into the proxy and
sets its trust environment; for Kubernetes/OpenShift, follow the operator
repository's current configuration guidance. An explicit lab opt-out can use
`validate_certs: false` on an individual Hub. TLS defaults affect only servers
without a per-server override.

Collection installation repositories must include every required collection
and its dependencies. Catalog synchronization repositories may cover only a
subset. Configure installation sources explicitly when necessary and mirror
required community collections into the connected Hub. Missing required
collections continue to abort scans; no implicit public Galaxy fallback is added.

#### Gateway

| Variable | Default | Description |
|----------|---------|-------------|
| `APME_DATABASE_URL` | *(required)* | SQLAlchemy URL for PostgreSQL. Loopback example: `postgresql+asyncpg://user:pass@127.0.0.1:5432/apme`. Remote production hosts require TLS with certificate verification (`?sslmode=verify-full` and a configured CA). `sslmode=require` encrypts traffic but does not validate the server certificate. |
| `APME_GATEWAY_TOKEN_KEY_FILE` | `/var/lib/apme/gateway/token.key` in the reference Podman pod and bootc Gateway | File holding the Fernet key that encrypts Galaxy server tokens at rest (issue #628). Created with mode 0600 when missing **and no encrypted rows exist**; startup fails instead of replacing a lost key once ciphertext is stored. Must live on persistent storage: a key lost between restarts makes stored tokens undecryptable. Multi-replica deployments must share one key. |
| `APME_GATEWAY_TOKEN_KEY` | — | Comma-separated Fernet key list injected directly (secret-store friendly); takes precedence over the key file. The first key encrypts new writes; every key may decrypt (key rotation). Add a new key to every replica before promoting it to the first position. |
| `APME_GATEWAY_GRPC_LISTEN` | `0.0.0.0:50060` | gRPC Reporting service listen address |
| `APME_GATEWAY_HTTP_HOST` | `0.0.0.0` | REST API bind host |
| `APME_GATEWAY_HTTP_PORT` | `8080` | REST API bind port |
| `APME_GIT_FETCH_ROOT` | `/run/apme-git` in the Podman pod and bootc Gateway | Gateway Git dependency checkout directory. The reference Podman and bootc configurations mount a private tmpfs with limits of 512 MiB and 8192 inodes. See [Git fetch safeguards](SAFE_GIT_FETCH.md) for other deployments. |

#### Galaxy token encryption key lifecycle

Galaxy server API tokens are encrypted at rest (issue #628). The Gateway
resolves the key at startup with these safeguards:

- An empty database with no key configured boots normally and creates the
  key lazily when the first token is written.
- If ciphertext already exists, a missing key file is **never** replaced by
  a newly generated key: startup fails instead of making every stored token
  permanently unreadable.
- If encrypted rows exist but none decrypts with the active keys, startup
  fails. Restore the original key.

**Backups.** The configured key material (`APME_GATEWAY_TOKEN_KEY`, or the
file at `APME_GATEWAY_TOKEN_KEY_FILE`) is as important as the Gateway
database: without it, stored tokens cannot be recovered. The key file
defaults to `/var/lib/apme/gateway/token.key` in the reference Podman pod and
bootc deployments, and to `apme-gateway-token.key` in the Gateway working
directory elsewhere — set an explicit `APME_GATEWAY_TOKEN_KEY_FILE` in any
non-reference deployment so the key has a known, persistent location. Back it
up together with the PostgreSQL dump.

**Rotation.** Every replica must be able to decrypt with the new key before
any replica starts encrypting with it:

1. Append the new key after the current primary on **every** replica
   (`APME_GATEWAY_TOKEN_KEY=<old>,<new>`, or add a line to the shared key
   file) and restart them all. No row is rewritten while the old key stays
   primary.
2. Promote the new key to the primary position on all replicas
   (`<new>,<old>`) and restart them. The startup pass re-encrypts rows to the
   new primary.
3. Once no rows remain under the old key, remove it everywhere and restart.

Never promote a key on one replica while another replica still runs without
it: the startup pass rewrites rows with the new primary and the old-only
replica cannot read them.

**Rolling upgrade from a release without token encryption.** Old Gateway
replicas write plaintext tokens. The startup pass sweeps rows that exist when
it runs, so an old replica can write plaintext after the sweep. Stop all
old-version replicas before the final sweep, or restart one upgraded Gateway
after the last old replica is gone, so no plaintext row is left behind.

**Rollback and key retirement.** Keep the key until the encrypted rows are no
longer needed. A release without decryption support would send
`enc:v1:...` strings to Galaxy as literal credentials, so a downgrade
requires re-entering the tokens through the Gateway API after rolling back.
To retire a rotation key, re-encrypt every row with the new primary (startup
pass or a PATCH), confirm no row still needs the old key (for example by
starting once with the old key removed and checking for undecryptable-row
errors), then remove it from `APME_GATEWAY_TOKEN_KEY` and restart.

#### Abbenay AI

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENROUTER_API_KEY` | — | OpenRouter API key (from `containers/abbenay/.env`) |
| `VERTEX_ANTHROPIC_API_KEY` | — | Vertex AI Anthropic proxy API key (from `containers/abbenay/.env`) |
| `APME_ABBENAY_TOKEN` | `apme-dev-token` | Consumer token (must match `config.yaml` consumers section) |
| `NODE_EXTRA_CA_CERTS` | — | CA bundle path inside container (auto-set by `up.sh` when `ABBENAY_CA_BUNDLE` is configured) |

#### Python vulnerability audit

The optional dependency audit validator uses pip-audit's PyPI service by
default. To query OSV.dev, set `PIP_AUDIT_VULNERABILITY_SERVICE=osv` in
the environment of `apme-dep-audit-validator` before starting it. For a
container deployment, add the setting to the `dep-audit` container's
environment configuration and redeploy it. OSV queries send Python package
names and installed versions to the advisory service.

#### Gateway and Galaxy Proxy outbound trust

| Variable | Default | Description |
|----------|---------|-------------|
| `SSL_CERT_FILE` | — | CA bundle path inside the gateway and galaxy-proxy containers (auto-set by `up.sh` when `ABBENAY_CA_BUNDLE` is configured) |
| `REQUESTS_CA_BUNDLE` | — | Shared CA bundle for Python HTTP clients in the gateway and Galaxy Proxy |
| `CURL_CA_BUNDLE` | — | Shared CA bundle for curl/libcurl consumers in the gateway and Galaxy Proxy |
| `GIT_SSL_CAINFO` | — | Shared CA bundle for `git ls-remote`, `git clone`, and `ansible-galaxy` git fetches |

Abbenay uses `${XDG_CONFIG_HOME:-$HOME/.config}/abbenay/` as a
**writable** hostPath mount (`abbenay-config` → `/home/abbenay/.config/abbenay`).
`up.sh` seeds that user config dir from `containers/abbenay/config/` (or legacy
files) and never chowns the git checkout. The config defines LLM providers and
models. Deploy-time API keys are injected from environment variables — never
committed to the config file. Runtime file-store keys (Abbenay ≥ v2026.8.6,
`secretStore: file`) are written to `secrets.json` on this same cache
directory (treat as secret material). On macOS, `up.sh` requires rootless
Podman and runs only Abbenay as UID 0 so it maps to the virtiofs owner. Its
Unix socket remains accessible to Engine and Gateway through group 0; gRPC
consumer-token authentication stays enabled. The config and secret files
remain owner-only. `tox -e down` leaves that file in place; `tox -e wipe`
preserves it. To add providers or models, edit the user
config `config.yaml` or POST via the Gateway admin proxy
(`/api/v1/ai/provider/{id}/configure`); writes survive Abbenay restarts.

**Local Podman dev UI:** `tox -e up` publishes Abbenay HTTP admin on
`http://127.0.0.1:8787` (`hostPort` with `hostIP: 127.0.0.1` only — not LAN).
`pod.yaml` sets `ABBENAY_HTTP_AUTH=0` so the dashboard loads without a Bearer
token on that localhost bind. The operator deployment keeps Abbenay HTTP/gRPC on
loopback within the pod (ADR-070). gRPC for Engine/Gateway remains the shared
Unix socket.

The Abbenay daemon still binds gRPC TCP on `127.0.0.1:50057`. Engine AI RPCs, Gateway `/health`, and health probes use `APME_ABBENAY_ADDR=unix:///tmp/abbenay-run/abbenay/daemon.sock` (shared `emptyDir`) because `abbenay-client` ≥ 2026.8.7 rejects consumer tokens on plaintext TCP. On macOS, the startup wrapper exposes this socket to the Engine and Gateway container group while retaining token authentication.

#### UI

The UI container is the RHDH Local Backstage host (`containers/ui/Dockerfile`) with the APME frontend/backend dynamic plugins baked in at build time. It listens on `:8081`, mounts the APME plugin at `/apme`, and proxies `/api/v1` requests to the Gateway at `127.0.0.1:8080` (same pod network namespace). It has no direct Engine connection.

The baked `app-config.yaml` targets loopback (`http://127.0.0.1:8081`). A deployment that serves the UI on another origin overrides it with `APP_CONFIG_` environment variables (Backstage env config uses single-underscore nesting): the operator sets `APP_CONFIG_app_baseUrl`, `APP_CONFIG_backend_baseUrl` and `APP_CONFIG_backend_cors_origin` to the CR's `spec.exposure.uiBaseURL`. Every CSP directive already includes `'self'`, so a same-origin `app.baseUrl`/`backend.baseUrl` pair needs no CSP changes.

The Local profile uses guest sign-in and an in-memory RHDH database; APME projects, scans, and settings remain in the Gateway's PostgreSQL database. APME Settings and Rules views are exposed through the APME plugin.

### Volumes

| Name | Host Path | Container Mount | Services | Access |
|------|-----------|-----------------|----------|--------|
| `sessions` | `apme-sessions/` | `/sessions` | Engine (rw), Ansible, Collection Health, Dep Audit (ro) | rw / ro |
| `proxy-cache` | `<cache>/proxy/` | `/cache` | Galaxy Proxy | rw |
| `postgres-data` | Podman volume `apme-postgres-data` | `/var/lib/postgresql/data` | PostgreSQL | rw |
| `abbenay-config` | `<cache>/abbenay/config/` | `/home/abbenay/.config/abbenay` | Abbenay | rw |
| `abbenay-run` | emptyDir | `/tmp/abbenay-run` | Engine + Gateway + Abbenay | rw |
| `workspace` | CWD (CLI only) | `/workspace` | CLI | rw |

#### Upgrading an existing PostgreSQL Gateway

The first Gateway start applies pending PostgreSQL schema upgrades inside a
transaction. Concurrent Gateway starts wait for the same schema lock. The
Gateway records completed versions in `apme_schema_migrations` and applies
later upgrades in version order. See [ADR-079](../../.sdlc/adrs/ADR-079-version-gateway-schema-migrations.md).

#### Upgrading from SQLite (pre-PostgreSQL-only Gateway)

Podman upgrades rename the database PVC from `apme-gateway-data` to
`apme-postgres-data` and provision a `postgres:16` sidecar. **SQLite scan
history retention is unsupported** — the Gateway provides no export/import path
and this repository ships no SQLite-to-PostgreSQL migration tool. Before
upgrading, archive the legacy `apme-gateway-data` volume if you need a
pre-cutover rollback hold point (`tox -e down` before copying `apme.db` so
filesystem copies include WAL/journal data). After `tox -e up`, the Gateway
starts with an empty PostgreSQL database. See [bootc README](../../deploy/bootc/README.md#upgrading-from-sqlite-pre-postgresql-only-gateway)
for the same guidance on VM deployments.

#### Observability (Podman pod only)

The reference Podman pod also runs an **OpenTelemetry Collector** (ADR-067) that
receives OTLP on `:4318` and exposes Prometheus metrics on `:8889`. This is not
included in the operator deployment by default.

## OPA container details

The OPA container uses a multi-stage Dockerfile:

1. **Stage 1**: Copies the `opa` binary from `docker.io/openpolicyagent/opa:1.17.1`
2. **Stage 2**: Python 3.12 UBI10 base image with `grpcio`, project code, and the Rego bundle

At runtime, `entrypoint.sh` may start OPA as a REST server for readiness
(`opa run --server --addr :8181 /bundle`), then starts the Python gRPC validator
(`apme-opa-validator`), which evaluates policies via ``opa eval`` subprocess —
not via the REST API.

The Rego bundle is baked into the image at build time (no volume mount needed).

### Ansible container details

The Ansible container receives session-scoped venvs via the `/sessions` volume (read-only). The Engine builds and manages these venvs using `VenvSessionManager`; the Ansible validator simply uses the `venv_path` provided in each `ValidateRequest`.

Collections are installed into the venv's `site-packages/ansible_collections/` directory by `uv pip install` through the Galaxy Proxy — they're on the Python path natively (no `ANSIBLE_COLLECTIONS_PATH` or `ansible.cfg` needed).

The Ansible validator requires a `venv_path` from the Engine. If none is provided (e.g., standalone testing without Engine), the validator returns an infrastructure error and skips validation.

### Galaxy Proxy index strategy (`unsafe-best-match`)

When the venv manager installs collections into session-scoped venvs via
`uv pip install`, it defaults to `--index-strategy unsafe-best-match`.  This is
a deliberate trade-off:

- Galaxy Proxy serves collection tarballs as Python wheels under
  collection-namespaced package names (e.g.
  `ansible-collection-community-vmware`).  These names do not exist on PyPI,
  so dependency-confusion risk is low in practice.
- The alternative strategy (`first-match`) causes transitive dependencies to
  fail resolution when they exist only on PyPI but not on the Galaxy Proxy
  index.

**Risk assessment:** Because the Galaxy Proxy acts as a `--extra-index-url`
alongside PyPI, `unsafe-best-match` picks the highest version across both
indexes.  In theory an attacker who registered matching package names on PyPI
could hijack resolution.  In practice the collection-namespaced names are not
on PyPI, and the transitive deps (standard Python packages) resolve correctly
from PyPI.

If your environment has stricter dependency policies (e.g. air-gapped or
internal registries), note that the `UV_INDEX_STRATEGY` environment variable
**will not** override this setting because the CLI flag takes precedence.
To change the strategy, set the `APME_UV_INDEX_STRATEGY` environment variable
in the Engine container — the venv manager reads this at runtime and passes
it as the `--index-strategy` argument to `uv pip install`.

## Local development (daemon mode)

For development and testing without the Podman pod, the CLI can start a
local daemon that runs Engine, Native, OPA, and Ansible as localhost gRPC
servers and Galaxy Proxy as an HTTP service. Gateway HTTP plus Reporting gRPC
co-location is planned (ADR-049) but not implemented in `launcher.py` yet —
use the Podman pod or an external Gateway at `APME_GATEWAY_URL` for REST-backed
commands such as `apme sbom`. Optional validators (Gitleaks, Collection Health,
Dep Audit) start only when `include_optional=True`.

```bash
# Install tox + project (one-time)
uv tool install --python 3.12 --with-requirements ci/tox-requirements.txt tox
uv sync --extra dev --extra gateway

# Start the local daemon
apme daemon start

# Run commands (thin CLI talks to local daemon via gRPC)
apme check /path/to/project
apme check --diff .
apme remediate .

# Stop the daemon
apme daemon stop
```

**Daemon mode** starts a local Engine with Native, OPA, and Ansible validators as in-process gRPC servers and Galaxy Proxy as an HTTP service (uvicorn). Gateway HTTP plus Reporting gRPC co-location is planned (ADR-049) but not started by `launcher.py` yet — REST-backed commands need a Podman pod Gateway or `APME_GATEWAY_URL`. Optional validators (Gitleaks, Collection Health, Dep Audit) start only when `include_optional=True`. The OPA validator gRPC server is always started; policy evaluation uses Podman by default or a local `opa` binary when `OPA_USE_PODMAN=0`. OPA infrastructure failures surface as validator R902 errors so `check` and `remediate` cannot return silently incomplete results.

## Troubleshooting

See [PODMAN_OPA_ISSUES.md](PODMAN_OPA_ISSUES.md) for common Podman rootless issues:

- `/run/libpod: permission denied` — run in a real login shell, enable linger
- Short-name resolution — use fully qualified image names (`docker.io/...`)
- `/bundle: permission denied` — use `--userns=keep-id` and `:z` volume suffix

## Port Map quick reference

| Port | Service | Listen Variable |
|------|---------|-----------------|
| 50051 | Engine | `APME_ENGINE_LISTEN` |
| 50053 | Ansible | `APME_ANSIBLE_VALIDATOR_LISTEN` |
| 50054 | OPA | `APME_OPA_VALIDATOR_LISTEN` |
| 50055 | Native | `APME_NATIVE_VALIDATOR_LISTEN` |
| 50056 | Gitleaks | `APME_GITLEAKS_VALIDATOR_LISTEN` |
| 50057 | Abbenay AI gRPC (pod-local) | `--grpc-host 127.0.0.1 --grpc-port` (no hostPort) |
| 50058 | Collection Health | `APME_COLLECTION_HEALTH_VALIDATOR_LISTEN` |
| 50059 | Dep Audit | `APME_DEP_AUDIT_VALIDATOR_LISTEN` |
| 50060 | Gateway (gRPC) | `APME_GATEWAY_GRPC_LISTEN` |
| 8080 | Gateway (HTTP) | `APME_GATEWAY_HTTP_PORT` |
| 8081 | UI (RHDH Local Backstage host) | — |
| 8765 | Galaxy Proxy (Podman `hostPort`, `hostIP: 127.0.0.1`) | `APME_GALAXY_PROXY_URL` |
| 8787 | Abbenay HTTP admin UI (Podman `hostPort`, `hostIP: 127.0.0.1`) | `--host 0.0.0.0 --port` |

## Related Documents

- [CLI Guide](../user/CLI.md) — CLI installation, commands, and limitations
- [bootc full guide](../../deploy/bootc/README.md) — Complete bootc VM documentation
- [APME Operator](https://github.com/ansible/apme-operator) — Kubernetes/OpenShift deployment
- [ADR-006](../../.sdlc/adrs/ADR-006-ephemeral-venvs.md) — Ephemeral venvs for Ansible (superseded by ADR-022/ADR-031)
- [ADR-054](../../.sdlc/adrs/ADR-054-production-deployment.md) — Production Deployment (operator + bootc)

---

## bootc VM

Deploy APME as an atomic, image-based Linux VM using
[bootc](https://containers.github.io/bootc/). The VM ships Podman and quadlet
definitions for all APME services. Container images are pulled from the registry
on first boot. Systemd manages automatic startup and lifecycle.

**Highlights:**

- RHEL 10 image mode base (ADR-061)
- Systemd quadlet files for each service (automatic restart, dependency ordering)
- Atomic upgrades with automatic rollback on failure (`bootc switch`)
- Persistent storage at `/var/lib/apme/`
- Firewall rules open only the UI port 8081; Gateway REST (8080) and Engine
  gRPC (50051) publish on host loopback only because neither has application
  authentication (ADR-048, ADR-070, #664). Use an SSH tunnel or an
  authenticating host-local reverse proxy to reach them. The public UI on
  port 8081 proxies `/api/v1` to the Gateway with guest sign-in, so restrict
  port 8081 to trusted networks or place it behind an authenticating proxy.
- Gateway Git dependency fetches use a private 512 MiB / 8192-inode tmpfs at
  `/run/apme-git` provisioned by the Gateway Quadlet (ADR-077)

### Quick start

```bash
# Build the bootc OCI image
podman build -f deploy/bootc/Containerfile -t apme-bootc:latest .

# Convert to disk image (qcow2, raw, or AMI)
sudo podman run --rm -it --privileged \
  -v ./output:/output \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type qcow2 --local apme-bootc:latest

# Boot the VM — APME starts automatically
```

### Upgrading

```bash
sudo bootc switch --transport containers-storage apme-bootc:latest
sudo systemctl reboot
```

See [deploy/bootc/README.md](../../deploy/bootc/README.md) for full
configuration, service management, and troubleshooting.

---

## Kubernetes and OpenShift

Deploy APME on Kubernetes or OpenShift using the **APME Operator** in the
[`ansible/apme-operator`](https://github.com/ansible/apme-operator) repository.
The operator manages APME custom resources and reconciles the full service
stack (engine, validators, Galaxy Proxy, Gateway, UI, and optional Abbenay)
using the same localhost co-located pod model as the Podman reference deployment
(ADR-005, ADR-012).

**Highlights:**

- Operator-managed lifecycle (install, upgrade, reconcile)
- All-in-one pod topology: engine stack + Gateway + UI + optional Abbenay on localhost
- Ingress/Route support for external REST and UI access
- PVCs for sessions, Gateway database, and Galaxy Proxy cache
- Published container images are multi-arch (`linux/amd64` + `linux/arm64`) per ADR-063

The `apme-ui` image is the RHDH Backstage host built from
`containers/ui/Dockerfile`. Set `spec.exposure.uiBaseURL` to the browser-facing
origin of the UI (scheme plus optional port, no path or trailing slash). The
managed Route or Ingress host defaults to that origin's DNS hostname, but
exposure must be explicit:

```yaml
spec:
  version: "<APME release tag with Backstage>"
  exposure:
    uiBaseURL: https://apme.apps.example.com
    route:
      enabled: true
```

For a headless API-only deployment (`components.ui: false`), set
`spec.exposure.apiBaseURL`; the Gateway API is served at `/` instead of
`/api/v1`. On OpenShift, `exposure.route.enabled: true` is required for
Backstage: the operator does not enable a managed Route by default in Backstage
mode and removes an existing managed Route when Route exposure is left
disabled. A Backstage Route also requires an HTTPS origin with a DNS hostname.
On vanilla Kubernetes configure `exposure.ingress` explicitly (or disable
managed exposure when port-forwarding locally); an IP origin produces a
hostless Ingress.

> **Security:** The published Backstage image uses the personal RHDH profile:
> guest sign-in (`auth.environment: development`) and Backstage permission
> checks disabled. Use it on a trusted cluster or behind access controls that
> authenticate and authorize every connection; do not expose it directly to
> untrusted networks. The Gateway REST API remains the only product API edge.
### Quick start

See the operator repository for installation prerequisites, CRD definitions,
and example manifests:

- Repository: [https://github.com/ansible/apme-operator](https://github.com/ansible/apme-operator)
- Install the operator using its published release or source instructions
- Create an `Apme` custom resource with your desired configuration

For Abbenay AI provider setup, secrets, and troubleshooting on Kubernetes, see
[ABBENAY_AI.md](ABBENAY_AI.md) (Podman/operator sections) and the operator
documentation.

### Container images

Application images published by CI after
[ADR-063](../../.sdlc/adrs/ADR-063-multi-platform-container-images.md) are
**multi-arch** (`linux/amd64` and `linux/arm64`) under the same registry tags.
The operator references these images; pin tags explicitly for production
environments.
