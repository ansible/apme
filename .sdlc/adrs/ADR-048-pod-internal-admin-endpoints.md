# ADR-048: Pod-Internal Admin Endpoints Rely on Network Isolation

## Status

Partially Implemented (Galaxy Proxy process binding and hostPort removal pending)

## Date

2026-04-01

## Context

The Galaxy Proxy exposes a `POST /admin/galaxy-config` endpoint that
accepts Galaxy server credentials pushed from the Gateway (ADR-045).
This endpoint stores authentication tokens in memory and controls which
upstream Galaxy/Automation Hub servers are used for collection downloads.

The endpoint is **unauthenticated** — it has no shared-secret header,
mTLS, or middleware guard.  This was flagged during code review as a
potential security concern: anyone with network access to the proxy
could overwrite credentials and redirect downloads.

The intended deployment topology (ADR-004, ADR-005) places all engine
services in a single pod. However, the current deployment starts the
Galaxy Proxy on `0.0.0.0:8765` and Podman publishes `hostPort: 8765`,
so the localhost-only boundary is not yet in place. The primary caller
is the co-located Gateway, also inside the pod.

Adding authentication for pod-internal HTTP endpoints would introduce
complexity (secret rotation, env-var plumbing, failure modes) with no
meaningful security benefit under the current topology.  The risk
emerges only if the topology changes — specifically if the Galaxy Proxy
is extracted to a shared deployment (noted as a possibility in ADR-012)
or exposed on a routable network.

### Constraints

- ADR-004: All backend services share localhost within the pod.
- ADR-005: No service discovery; services are found by fixed
  `localhost:port` assignments.
- ADR-012: Pods are the scaling unit; Galaxy Proxy extraction to a
  shared service is an acknowledged future possibility.
- ADR-034 (proposed): Multi-pod health registration introduces
  inter-pod addressing, but does not change intra-pod assumptions.

### Decision Drivers

- Simplicity: avoid unnecessary auth plumbing for localhost traffic.
- Defence in depth: ensure the assumption is documented and traceable
  so it is revisited when topology evolves.
- ADR-012 explicitly notes Galaxy Proxy may be extracted.

## Decision

**Pod-internal admin endpoints (e.g. `POST /admin/galaxy-config`) do
not require authentication while all communicating services share a
single pod's localhost network and admin surfaces bind only to
loopback.**

Before this ADR can be **Implemented**, the Galaxy Proxy must bind to
`127.0.0.1` (not `0.0.0.0`) and Podman must not publish `hostPort`
8765. If the deployment topology changes such that an admin endpoint
becomes reachable from outside its pod — for example, Galaxy Proxy
extraction to a shared service (ADR-012) or multi-pod routing
(ADR-034) — then authentication **must** be added before that change
ships.

Acceptable mechanisms at that point include:
- Shared-secret header validated against an env var
- mTLS between Gateway and Proxy
- Network policy restricting the route to known callers

## Alternatives Considered

### Alternative 1: Add shared-secret auth now

**Description**: Require a `X-Admin-Token` header on `/admin/galaxy-config`,
validated against an env var injected into both Gateway and Proxy containers.

**Pros**:
- Defence in depth even under current topology
- No future work when topology changes

**Cons**:
- Adds secret management (env var, rotation) with no current threat
- Extra failure mode: misconfigured secret silently breaks config sync
- Violates YAGNI — the attack surface doesn't exist today

**Why not chosen**: The current topology provides equivalent isolation.
The cost of the mechanism exceeds the risk it mitigates.  This ADR
ensures the assumption is revisited when that changes.

### Alternative 2: Do nothing (no ADR)

**Description**: Leave the endpoint unauthenticated without documenting
the assumption.

**Pros**:
- No effort

**Cons**:
- The topology assumption is invisible; future developers may extract
  the proxy without realising the endpoint needs hardening
- Review feedback recurs on every related PR

**Why not chosen**: Undocumented security assumptions are a liability.
An ADR makes the assumption explicit and links it to the ADRs that
could invalidate it.

## Consequences

### Positive

- Zero additional complexity for pod-internal admin traffic.
- The assumption is documented and cross-referenced in every ADR that
  could change the topology (ADR-004, ADR-005, ADR-012, ADR-034,
  ADR-045), reducing the chance it is overlooked.

### Negative

- If a topology change ships without updating this ADR, the admin
  endpoint would be exposed without auth.  Mitigation: cross-references
  in related ADRs and the AGENTS.md invariant on pod scaling (invariant 6).

### Neutral

- This ADR does not prescribe which auth mechanism to use when the time
  comes — that decision should be captured in a new ADR at that point.

## Implementation Notes

- **No code changes required now.**  The endpoint remains unauthenticated.
- When ADR-012's "Galaxy Proxy Exception" is implemented, or ADR-034's
  multi-pod registration introduces routable inter-pod traffic, revisit
  this ADR and add auth before merging the topology change.
- A lightweight check: any PR that changes the Galaxy Proxy's listen
  address away from `127.0.0.1` or modifies pod networking should
  trigger a review of this ADR.

## Related Decisions

- [ADR-004](ADR-004-podman-pod-deployment.md): Podman Pod as Deployment
  Unit — establishes the shared-localhost assumption
- [ADR-005](ADR-005-no-service-discovery.md): No Service Discovery —
  fixed `localhost:port` assignments within a pod
- [ADR-012](ADR-012-scale-pods-not-services.md): Scale Pods, Not
  Services — notes Galaxy Proxy extraction as a future possibility
- [ADR-034](ADR-034-multi-pod-health-registration.md): Multi-Pod Health
  Registration — introduces inter-pod addressing (proposed)
- [ADR-045](ADR-045-galaxy-auth-delegation.md): Galaxy Auth Delegation —
  the admin endpoint this ADR covers

## References

- [PR #183 review comment](https://github.com/ansible/apme/pull/183#discussion_r3023457489):
  Copilot review flagging unauthenticated admin endpoint

---

## Revision History

## Amendment (2026-10-02, PR #708 follow-up)

Shared-token auth was added on `/admin/*` ahead of the topology trigger
(`APME_PROXY_ADMIN_TOKEN` / `x-apme-proxy-token`), and the default is now
**fail-closed**: unconfigured tokens reject admin requests unless the
operator explicitly opts out with `APME_PROXY_ALLOW_UNAUTH_ADMIN=1`
(single-host local daemon only). Pushed Galaxy server URLs (`url` and the
optional `auth_url`) are validated (https, no userinfo, no loopback/link-local
targets) before storage. Hostnames are not restricted, so a compromised push
can still send downloads or token-exchange requests to a public host it names.
Gateway sync omits unsafe legacy `auth_url` values from pushes so remaining
safe servers still restore. Gateway-first
rollout order is unchanged. Secret wiring for Podman/Helm deployments
landed with the shared token env in Gateway and Galaxy Proxy containers
(`APME_PROXY_ADMIN_TOKEN` via `engine.galaxyProxy.adminToken` /
`existingSecret`); deployments that
do not set it stay fail-closed and surface failed pushes as degraded
Galaxy Proxy health instead of silent stale config. Podman `up.sh` now injects
the token into Engine, Gateway, and Galaxy Proxy via envsubst, preserving a
host-supplied value and generating an ephemeral per-run token when it is
unset, and publishes hostPort 8765 on host loopback only
(`hostIP: 127.0.0.1`). Bootc/Quadlet loads `/etc/apme/env/apme.env` into
Engine, Gateway, and Galaxy Proxy; set `APME_PROXY_ADMIN_TOKEN` in that shared
file (`deploy/bootc/apme.env.example`) so all three receive the same token.
Without that setting, Gateway pushes to `/admin/galaxy-config` receive 403 and
Galaxy server updates do not reach the proxy.

| Date | Author | Change |
|------|--------|--------|
| 2026-04-01 | APME Team | Initial proposal — accepted |
| 2026-09-22 | Agent | Status → Implemented — pod-internal admin endpoints rely on network isolation as designed; no auth layer required until topology changes |
| 2026-09-22 | Agent | Status → Partially Implemented — Galaxy Proxy still binds `0.0.0.0` and Podman publishes `hostPort` 8765; localhost-only binding required before Implemented |
| 2026-10-02 | Agent | Amendment — shared-token auth added; fail-closed default with explicit local-daemon opt-out; pushed URL validation (PR #708 review finding #1) |
| 2026-10-03 | Agent | Amendment — Podman/Helm secret wiring landed (shared token env in both containers); unset token stays fail-closed with degraded-health signal |
| 2026-10-04 | Agent | Amendment — Bootc/Quadlet gap documented; Helm chart generates stable proxy-admin-token when operator supplies none |
| 2026-12-19 | Agent | Amendment — Podman token wired to Engine/Gateway/Galaxy Proxy by `up.sh` (ephemeral per-run default); hostPort 8765 bound to host loopback only |
| 2026-12-19 | AI-assisted | Amendment — Pushed Galaxy URL validation covers `auth_url`; hostnames remain unrestricted; Gateway sync omits unsafe legacy `auth_url` values (finding F12) |
