# APME bootc VM Deployment

Deploy APME as an atomic, image-based Linux VM using
[bootc](https://containers.github.io/bootc/). The VM ships Podman and quadlet definitions for all APME services. Container images are pulled from the registry on first boot. Systemd quadlet files manage automatic startup and lifecycle management.

## Architecture

The bootc image builds on **RHEL 10 image mode** (`rhel10/rhel-bootc`, ADR-061) and includes:

- **Podman** for container runtime
- **Quadlet files** that define each APME service as a systemd-managed container
- **Persistent storage** under `/var/lib/apme/` for sessions, Gateway DB, and
  proxy cache
- **Firewall rules** that open only the UI port (8081) in the public zone;
  Gateway REST (8080) and Engine gRPC (50051) are published on host loopback
  only

All containers run in a single Podman pod (`apme-pod`), matching the reference
topology from `containers/podman/pod.yaml` and preserving ADR-005 localhost
networking.

## Prerequisites

- A host capable of building OCI images (`podman build`)
- **`podman login registry.redhat.io`** for production bootc builds (RHEL 10
  bootc base requires Red Hat registry authentication)
- `bootc-image-builder` for converting to disk images (qcow2, raw, AMI)
- Target hypervisor or cloud for deploying the disk image

Contributors without RHEL registry access can build with the CentOS Stream 10
bootc fallback:

```bash
podman build -f deploy/bootc/Containerfile \
  --build-arg BOOTC_BASE_IMAGE=quay.io/centos-bootc/centos-bootc:stream10 \
  -t apme-bootc:latest .
```

APME **application** container images build on UBI10 where applicable
(`ubi10/python-312-minimal`, `ubi10/nodejs-24-minimal`); the UI uses the pinned
RHDH Backstage host with APME dynamic plugins. The bootc image is the **host OS**
layer and uses `rhel-bootc`, not a UBI application base.

## Build

Build the bootc OCI image from the repository root:

```bash
podman build -f deploy/bootc/Containerfile -t apme-bootc:latest .
```

## Convert to Disk Image

Use `bootc-image-builder` to produce a deployable disk image:

```bash
# qcow2 for KVM/libvirt/OpenStack
sudo podman run --rm -it --privileged \
  --pull=newer \
  -v ./output:/output \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type qcow2 \
  --local \
  apme-bootc:latest

# raw for bare metal or Azure
sudo podman run --rm -it --privileged \
  --pull=newer \
  -v ./output:/output \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type raw \
  --local \
  apme-bootc:latest

# AMI for AWS
sudo podman run --rm -it --privileged \
  --pull=newer \
  -v ./output:/output \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type ami \
  --local \
  apme-bootc:latest
```

The disk image will be written to `./output/`.

## Deploy

### Fresh Install

Boot the VM from the generated disk image. APME starts automatically on boot
via the quadlet-generated systemd units.

### Upgrade an Existing VM

If the VM was originally deployed from a bootc image:

```bash
sudo bootc switch --transport containers-storage apme-bootc:latest
sudo systemctl reboot
```

This performs an atomic upgrade — if the new image fails to boot, the system
automatically rolls back to the previous version.

## Configuration

On first boot, create `/etc/apme/env/apme.env` from the shipped template before
starting APME. The bootc image does **not** include database credentials.

```bash
sudo install -o apme -g apme -m 0600 /usr/share/apme/apme.env.example /etc/apme/env/apme.env
sudo vi /etc/apme/env/apme.env
# Set APME_DATABASE_URL and APME_PROXY_ADMIN_TOKEN.
sudo systemctl restart apme-pod.service
```

Edit `/etc/apme/env/apme.env` on the running VM and restart
`apme-pod.service` to apply configuration changes. The Gateway Quadlet also
reads the image-shipped defaults at `/usr/share/apme/apme.env.defaults`
first, so every variable there (for example the token key path) has a safe
default that `apme.env` can override.

For browser access from another host, set `APME_PUBLIC_BASE_URL` to that
browser-facing origin (for example `http://192.0.2.10:8081`) in
`/etc/apme/env/apme.env` and restart the pod. The UI entrypoint applies it to
`app.baseUrl`, `backend.baseUrl`, and `backend.cors.origin`. Without it the
image uses loopback-only defaults. The personal RHDH guest profile has no
authentication or permission checks; restrict port 8081 to trusted networks
or place it behind an authenticating proxy. The UI proxies `/api/v1` requests
to the Gateway on loopback, so ordinary browser use does not require exposing
the Gateway REST port.

The Gateway REST API (8080) and Engine gRPC (50051) are published only on host
loopback by default. Gateway REST has no application authentication (ADR-048,
ADR-070) and the Engine `FixSession` RPC is unauthenticated (#664), so the
public firewall zone does not open either port. Never expose them directly to
an untrusted network. To use the API from an operator workstation, open an SSH
tunnel:

```bash
ssh -L 8080:127.0.0.1:8080 admin@<vm-ip>
# Use http://127.0.0.1:8080 from the workstation
```

For shared API access, install an authenticating TLS reverse proxy on the VM
that forwards to `127.0.0.1:8080`, open only the proxy's port in firewalld, and
point clients at the proxy. Reach Engine gRPC only through an SSH tunnel or VPN
(for example `ssh -L 50051:127.0.0.1:50051 admin@<vm-ip>`); do not put
unauthenticated Engine gRPC behind a public port. To intentionally change the
bindings, copy `apme.pod` to `/etc/containers/systemd/`, update
`PublishPort=`, add any matching firewalld port, and run
`systemctl daemon-reload && systemctl restart apme-pod.service`.

### Git collections and roles

The Gateway Quadlet mounts a private 512 MiB tmpfs with an 8192-inode limit at
`/run/apme-git` and sets `APME_GIT_FETCH_ROOT=/run/apme-git`. This satisfies the
bounded storage requirement in ADR-077 for Git dependencies; without it Git
dependency fetches fail closed. Keep the tmpfs limits within 512 MiB and 65,536
inodes, and do not replace it with a disk-backed volume. The shared quota covers
all concurrent fetches and counts toward VM memory usage.

Only public HTTPS Git servers are allowed by default. If a Git dependency server
uses a private address, set `APME_GIT_PRIVATE_CIDRS` in
`/etc/apme/env/apme.env` to the exact allowed CIDRs (for example
`10.20.30.40/32,fd00:1234::10/128`). Loopback, link-local, multicast,
unspecified, NAT64, 6to4, and Teredo destinations remain prohibited. See
[Gateway Git fetch safeguards](../../docs/admin/SAFE_GIT_FETCH.md) and
[Git requirements](../../docs/user/GIT_REQUIREMENTS.md).

### Optional AI remediation

The bootc image does not deploy Abbenay. To enable AI remediation, provision
Abbenay separately, configure its providers and credentials there, and make its
gRPC endpoint accessible to the Engine container. Set `APME_ABBENAY_ADDR` in
`/etc/apme/env/apme.env` and supply a model when requesting AI remediation or
set `APME_AI_MODEL` as the default.

If Abbenay requires consumer authentication, set `APME_ABBENAY_TOKEN` in the
same environment file to the token configured for the Engine in Abbenay's
`consumers` section. Token-authenticated gRPC requires a Unix socket or TLS.
For a Unix endpoint, mount its socket directory into the Engine container.

The [Abbenay guide](../../docs/admin/ABBENAY_AI.md) shows the shared Unix
socket and separate Gateway HTTP admin configuration used by the reference
Podman deployment.

### Container Images

The shipped Quadlets pin the APME `2026.10.4` application images by their
multi-platform manifest digests; the UI entry tracks `apme-ui:latest` until the
first Backstage release publishes its digest. When updating the bundled release,
resolve each new release tag (including the Backstage `apme-ui` image) to its
manifest digest after publication and update all `Image=` entries together.

To override an image, copy its Quadlet from `/usr/share/containers/systemd/`
to `/etc/containers/systemd/`, update its `Image=` entry, and run
`systemctl daemon-reload && systemctl restart apme-pod.service`.

When upgrading only the Gateway image, wait for the Gateway to start, then
restart the authority Engine so it registers the full rule catalog with the
Gateway again:

```bash
sudo systemctl restart apme-engine.service
```

A full bootc image upgrade already reboots the VM, so the Engine registers its
catalog during normal startup and does not need a separate restart.

### Environment Variables

| Variable | Purpose |
|----------|---------|
| `APME_DATABASE_URL` | Required external PostgreSQL connection URL |
| `APME_PROXY_ADMIN_TOKEN` | Required shared ASCII admin token for Engine, Gateway, and Galaxy Proxy |
| `APME_GATEWAY_TOKEN_KEY_FILE` | Fernet key file for encrypting Galaxy server tokens at rest (issue #628), default `/var/lib/apme/gateway/token.key` from the shipped `apme.env.defaults` (persistent volume). Set it in `apme.env` to mount a key from elsewhere. |
| `APME_GATEWAY_TOKEN_KEY` | Optional direct comma-separated Fernet key list (first key encrypts, all decrypt) for secret-store injection instead of the key file; takes precedence |
| `APME_PUBLIC_BASE_URL` | Optional browser-facing UI origin (`http://<vm-ip>:8081`) |
| `APME_ABBENAY_ADDR` | Optional gRPC endpoint of a separately provisioned Abbenay service |
| `APME_ABBENAY_TOKEN` | Engine gRPC consumer token required when Abbenay enforces consumer authentication |
| `APME_AI_MODEL` | Optional default model for requests that enable AI |
| `APME_GIT_FETCH_ROOT` | Set by the Gateway Quadlet to `/run/apme-git`; backed by the bounded tmpfs for Git dependency fetches. Do not override |
| `APME_GIT_PRIVATE_CIDRS` | Optional comma-separated CIDRs allowed for private HTTPS Git dependency servers |
| `APME_FEEDBACK_ENABLED` | Enable Gateway feedback feature |
| `APME_FEEDBACK_GITHUB_REPO` | GitHub repo for feedback issues |
| `APME_FEEDBACK_GITHUB_TOKEN` | GitHub token for feedback |

Galaxy Proxy waits for authenticated Gateway configuration before serving
collections, including after a restart. Set a random ASCII
`APME_PROXY_ADMIN_TOKEN` in the shared environment file before starting the pod;
an empty token causes configuration pushes to be rejected and collection
requests to remain unavailable.

## Service Management

The quadlet files generate systemd units. Standard systemd commands work:

```bash
# Check pod status
systemctl status apme-pod.service

# View logs for a specific service
journalctl -u apme-engine.service -f

# Restart the entire pod
systemctl restart apme-pod.service

# Stop APME
systemctl stop apme-pod.service

# Disable APME from starting on boot
systemctl disable apme-pod.service
```

## Persistent Data

| Path | Purpose | Backup? |
|------|---------|---------|
| `/var/lib/apme/sessions/` | Session venvs (ephemeral, rebuilt on scan) | No |
| `/var/lib/apme/gateway/` | Gateway state: token encryption key (`token.key`, issue #628); previously the pre-PostgreSQL SQLite file (rollback only) | Yes |
| `/var/lib/apme/proxy-cache/` | Galaxy Proxy wheel cache | No |
| `/run/apme-git` | Ephemeral 512 MiB tmpfs for Gateway Git dependency fetches (8192 inodes; not persistent) | No |

Gateway scan history lives in the **external PostgreSQL** service configured by
`APME_DATABASE_URL` — bootc does not mount a local PostgreSQL data directory.
Back up that database with your PostgreSQL provider's tooling. `pg_dump` uses
libpq URIs (`postgresql://`), not SQLAlchemy's `postgresql+asyncpg://` scheme.
Convert the DSN from `/etc/apme/env/apme.env` while preserving host,
credentials, database, and TLS query parameters:

```bash
libpq_url="$(grep '^APME_DATABASE_URL=' /etc/apme/env/apme.env | cut -d= -f2- | sed 's#^postgresql+asyncpg://#postgresql://#')"
pg_dump --dbname="$libpq_url" -F c -f apme-gateway.dump
```

### Galaxy token encryption key

Galaxy server tokens are encrypted at rest (issue #628) with the key from
`APME_GATEWAY_TOKEN_KEY`, or from the file at `APME_GATEWAY_TOKEN_KEY_FILE`
(default `/var/lib/apme/gateway/token.key`). **Back up that configured key
material with the PostgreSQL dump** — without it, stored tokens cannot be
recovered. The Gateway refuses to replace a missing key when encrypted rows
already exist, and refuses to start when no stored token decrypts with the
active keys.

Key rotation and rollback require care: add the new key to every replica
before promoting it to primary, and keep the old key until all rows are
re-encrypted. Re-entering tokens through the Gateway API is required after
rolling back to a release without decryption support (the older release
would send the stored `enc:v1:...` string to Galaxy as the credential). The
full rotation, rolling-upgrade, and rollback procedure lives in
[DEPLOYMENT.md](../../docs/admin/DEPLOYMENT.md#galaxy-token-encryption-key-lifecycle).

### Upgrading from SQLite (pre-PostgreSQL-only Gateway)

Gateway persistence now requires PostgreSQL. **SQLite scan history retention is
unsupported** — the Gateway provides no export/import path and this repository
ships no SQLite-to-PostgreSQL migration tool.

#### Podman / local development (`tox -e up`)

Podman upgrades rename the database PVC from `apme-gateway-data` to
`apme-postgres-data` and start a `postgres:16` sidecar.

Before upgrading:

1. Archive the `apme-gateway-data` Podman volume if you need a pre-cutover
   rollback hold point. Run `tox -e down` before copying `apme.db` so
   filesystem copies include WAL/journal data.
2. `tox -e wipe` removes both `apme-postgres-data` and `apme-gateway-data`.
3. After `tox -e up`, the Gateway starts with an empty PostgreSQL database.

#### bootc VM deployments

bootc images do not ship `tox` or Podman volume names. Before upgrading:

1. Stop the pod: `sudo systemctl stop apme-pod.service`.
2. Archive the legacy SQLite file if present at `/var/lib/apme/gateway/apme.db`
   (pre-PostgreSQL installs) for rollback only.
3. Back up the external PostgreSQL database referenced by `APME_DATABASE_URL`
   before cutover (see above).
4. Set `APME_DATABASE_URL` in `/etc/apme/env/apme.env` to a valid
   `postgresql+asyncpg://...` URL pointing at your external PostgreSQL service.
   Pre-PostgreSQL installs may not have this variable; the Gateway will not
   start without it. Then restart: `sudo systemctl start apme-pod.service`.

Automated SQLite-to-PostgreSQL migration tooling is tracked in ansible/apme#627.

## Network Exposure

| Port | Service | Host binding | Protocol |
|------|---------|--------------|----------|
| 8081 | UI (dashboard) | All interfaces (`PublishPort=8081:8081`), opened in the public firewalld zone | HTTP |
| 8080 | Gateway REST API | Loopback only (`127.0.0.1`) | HTTP |
| 50051 | Engine gRPC | Loopback only (`127.0.0.1`) | gRPC |

Only the UI is reachable outside the VM by default. Set
`APME_PUBLIC_BASE_URL=http://<vm-ip>:8081` as described above, then access the
UI at `http://<vm-ip>:8081`. The UI proxies `/api/v1` requests to the loopback
Gateway, so normal browser use does not require exposing port 8080. The RHDH
personal guest profile has no authentication or permission checks; restrict
port 8081 to trusted networks or place it behind an authenticating proxy.

Gateway REST (`127.0.0.1:8080`) and Engine gRPC (`127.0.0.1:50051`) are
published on host loopback only and are not opened by the public firewall zone.
Neither has application-layer authentication (ADR-048, ADR-070, #664). Use an
SSH tunnel or a host-local authenticating TLS reverse proxy for the API, and
use an SSH tunnel or VPN for Engine gRPC. Publishing either port directly on an
untrusted network is unsupported.

## File Layout

```
deploy/bootc/
├── Containerfile                     # bootc image definition
├── README.md                         # This file
├── apme-firewall.xml                 # firewalld service definition (UI 8081 only)
├── apme.env.example                  # Runtime configuration → /etc/apme/env/apme.env
├── apme.env.defaults                 # Image defaults, read before the operator file
└── quadlet/
    ├── apme.pod                      # Pod definition (ports, dependencies)
    ├── apme-engine.container        # Engine orchestrator
    ├── apme-native.container         # Native validator
    ├── apme-opa.container            # OPA validator
    ├── apme-ansible.container        # Ansible validator
    ├── apme-gitleaks.container       # Gitleaks validator
    ├── apme-collection-health.container  # Collection health
    ├── apme-dep-audit.container      # Dependency audit
    ├── apme-galaxy-proxy.container   # Galaxy Proxy (PEP 503)
    ├── apme-gateway.container        # Gateway (REST + gRPC + DB)
    └── apme-ui.container             # UI (RHDH Backstage)
```

## Troubleshooting

### Containers not starting

Check that images are available locally:

```bash
podman images | grep apme
```

If the Engine image is missing, pull the image specified in its override
Quadlet when present. Otherwise, use the shipped Quadlet:

```bash
quadlet=/etc/containers/systemd/apme-engine.container
if [ ! -f "$quadlet" ]; then
  quadlet=/usr/share/containers/systemd/apme-engine.container
fi
sudo podman pull "$(sed -n 's/^Image=//p' "$quadlet")"
```

### Port conflicts

If host ports 8081/8080/50051 are in use, either stop the conflicting service
or copy the relevant quadlet from `/usr/share/containers/systemd/` to
`/etc/containers/systemd/`, update its `PublishPort=` entry, and run
`systemctl daemon-reload`.

### Viewing generated systemd units

Quadlet files are converted to systemd units at generator time. To see the
generated unit:

```bash
/usr/lib/systemd/system-generators/podman-system-generator --dryrun
```
