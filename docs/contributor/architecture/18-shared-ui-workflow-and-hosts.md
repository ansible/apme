# 18 — Shared UI Workflow and Host Integration

> Previous: [17 — Scaling and Deployment Topology](17-scaling-and-deployment.md) | Next: (end)

## Purpose

APME’s interactive **scan → pause → choose → remediate** experience is shipped
once as `@apme/ui-workflow` (BUI) and mounted by more than one host.
This document covers:

- The package and **adapter** contract (pluggable transport / auth)
- How the **Local RHDH Backstage host** and **Portal** hosts wire that adapter
- An end-to-end **API call sequence** for a Quality / project-operation run

It does **not** replace [14 — UI and WebSocket Integration](14-ui-integration.md)
(host chrome, pages, upload sessions). Prefer this document for the shared
workflow package and dual-host auth path. Live operation transport for the
shared UI is **REST + fetch-stream SSE** (ADR-052 / ADR-065).

## Package

| Item | Detail |
|------|--------|
| Package | `@apme/ui-workflow` |
| Source | `frontend/packages/ui-workflow` |
| Local (RHDH Backstage) | npm workspace (`workspace:*`), baked into `apme-ui` |
| External hosts (Portal) | GitHub Release `npm pack` tarball (ADR-066), pin URL in consumer `package.json` |

The package owns workflow UI and client orchestration (`useProjectWorkflow`,
`ProjectWorkflowPanel`, `CheckOptionsForm`, assess / proposal / AI panels).
It does **not** own Backstage catalog APIs, Portal RBAC policy, or SCM
commit/push (Gateway owns SCM — ADR-056).

## Adapter contract

The UI never hard-codes a Gateway origin or auth scheme. Network access goes
through an **`ApmeApiAdapter`** supplied by the host via `ApmeApiProvider`:

| Field | Role |
|-------|------|
| `apiBase` | Prefix for REST paths (e.g. `/api/v1` or `https://…/api/catalog/apme`) |
| `fetch` | `fetch`-compatible function (cookies, Bearer, etc.) |
| `origin` | Absolute origin for SSE / absolute URLs when needed |

Helpers such as `apmeApiUrl('/projects/:id/operation')` resolve against
`apiBase`. Hosts plug in **how** calls are made; the **operation API shape**
stays the Gateway `/api/v1` contract (ADR-060).

Providers are context-isolated: `ApmeApiProvider` never writes the module
default, so nested providers resolve per-subtree and unmounting an inner
provider cannot clobber the outer one. Hooks consume the nearest provider
via `useApmeApi()`; plain service modules fall back to the module default
(set with `setApmeApiAdapter()` for tests and non-React hosts).

```text
┌─────────────────────────────────────────────────────────────┐
│  @apme/ui-workflow                                          │
│  ProjectWorkflowPanel / useProjectWorkflow / panels         │
│         │                                                   │
│         ▼                                                   │
│  ApmeApiAdapter  (apiBase + fetch + origin)                 │
└─────────┬───────────────────────────────────────────────────┘
          │
     ┌────┴────────────────────┐
     │                         │
     ▼                         ▼
 Local RHDH host             Portal thin host
 apiBase=/apme               apiBase=…/api/catalog/apme
 fetch=Backstage fetchApi    fetch=Backstage fetchApi
 RHDH proxy → Gateway        catalog-backend-module-apme
 /api/v1                     → Gateway (service call)
```

## Hosts

### Local APME (RHDH Backstage)

- Shell: RHDH Backstage host on `:8081` from `containers/ui/Dockerfile`, with APME frontend and upload-backend dynamic plugins and the personal guest profile (ADR-073).
- Default adapter: `apiBase` via Backstage `discovery('proxy')/apme`; the RHDH backend proxy forwards `/apme` to Gateway `127.0.0.1:8080/api/v1`.
- Theme: RHDH/Backstage app theme (BUI plus host styling), loopback-only personal deployment.

### Portal (thin Quality host)

- Shell: `@ansible/plugin-backstage-apme` mounts the package on catalog /
  self-service Quality surfaces.
- Adapter: absolute discovery URL `catalogBase + '/apme'` + Backstage
  `fetchApi` (identity Bearer). Browser does **not** call Gateway `:8080`
  directly.
- Backend: `@ansible/catalog-backend-module-apme` requires a Backstage **user**
  credential, injects SCM token, strips `file_overrides` (ADR-056), proxies
  to Gateway `/api/v1/…`.
- Portal auth / RBAC therefore still gate the workflow: UI → Portal backend →
  Gateway. Pointing the adapter at Gateway would bypass that path; eap-next
  does not.

Portal host detail (mount rules, dark-theme sync, config knobs) lives in the
Portal plugin’s `ARCHITECTURE.md` on the consuming branch.

## Auth implication (FAQ)

> If Portal is only a shell around `@apme/ui-workflow`, do UI API calls still
> go through Portal auth?

**Yes, when the host injects the catalog adapter** as above. The package is
pluggable for transport/auth; Portal chooses the proxy. The Local RHDH host
uses the Backstage proxy edge.

## Quality workflow — API sequence

Paths below are **relative to `apiBase`**. On the Local RHDH host that is
`/apme`; on Portal that is `/api/catalog/apme` (both forward to Gateway
`/api/v1`).

Typical interactive path: **assess-pause** + **interactive** Tier-1 review
(ADR-062 / ADR-064), optional AI escalation, then Gateway submit (ADR-056).

```mermaid
sequenceDiagram
  participant Host as Host chrome
  participant UI as ui-workflow
  participant API as apiBase proxy or Gateway
  participant GW as APME Gateway

  Host->>UI: Mount ProjectWorkflowPanel / CheckOptionsForm
  Note over Host,API: Portal may GET /projects lookup or register first
  UI->>API: GET /projects/{id}/operation
  API->>GW: Portal backend or Local RHDH proxy to Gateway
  UI->>API: POST /projects/{id}/operation action=check assess_pause interactive
  UI->>API: GET /projects/{id}/operation/events (fetch SSE)
  Note over UI,GW: Scan runs; pause after findings
  UI->>API: POST /projects/{id}/operation/begin-remediate
  Note over UI,GW: Tier-1 proposals; user Accept/Decline
  UI->>API: PATCH /projects/{id}/operation/proposals
  UI->>API: POST /projects/{id}/operation/approve
  opt AI escalation
    UI->>API: POST /projects/{id}/operation/escalate-ai
    UI->>API: PATCH /projects/{id}/operation/proposals
    UI->>API: POST /projects/{id}/operation/approve
  end
  UI->>API: POST /projects/{id}/operation/submit
  Note over GW: SCM commit / PR (Gateway owns push)
```

### Step table

| Step | Method + path | When |
|------|----------------|------|
| Resolve project | Host-specific (`POST/GET /projects`, lookup) | Before panel; Portal registers from catalog SCM annotations |
| Read live op | `GET /projects/{id}/operation` | Attach / refresh |
| Subscribe | `GET /projects/{id}/operation/events` | Fetch + ReadableStream SSE (not `EventSource` — auth headers) |
| Start scan | `POST /projects/{id}/operation` body `{ action: "check", options: { assess_pause, interactive, enable_ai, … } }` | User clicks Scan |
| Continue after assess-pause | `POST /projects/{id}/operation/begin-remediate` | User continues past findings |
| Draft decisions | `PATCH /projects/{id}/operation/proposals` | Accept/Decline while reviewing |
| Gate approve | `POST /projects/{id}/operation/approve` `{ approved_ids }` | Apply selected proposals |
| AI (optional) | `POST /projects/{id}/operation/escalate-ai` `{ targets }` | Leave triage / run AI |
| Cancel | `POST /projects/{id}/operation/cancel` | User abort |
| Commit / PR | `POST /projects/{id}/operation/submit` | Gateway SCM (no Portal `file_overrides`) |

Portal-only helpers used by the shell (not required by the package core):

| Path under catalog `/apme` | Role |
|----------------------------|------|
| `GET /settings`, `GET /ai/models` | AI enablement / model list for CheckOptionsForm |
| `GET /lookup`, `POST /projects` | Resolve or register project from repo URL |

## Related ADRs

| ADR | Relevance |
|-----|-----------|
| [ADR-052](../../../.sdlc/adrs/ADR-052-project-operation-sse-architecture.md) | Project operation + SSE |
| [ADR-056](../../../.sdlc/adrs/ADR-056-apme-owns-scm-commit-push.md) | Gateway owns SCM commit/push |
| [ADR-060](../../../.sdlc/adrs/ADR-060-rest-api-versioning-contract.md) | `/api/v1` contract |
| [ADR-062](../../../.sdlc/adrs/ADR-062-ephemeral-proposal-working-set.md) | Interactive proposal gates |
| [ADR-064](../../../.sdlc/adrs/ADR-064-assess-pause-session-continue.md) | Assess-pause Scan → Remediate |
| [ADR-065](../../../.sdlc/adrs/ADR-065-spa-gateway-live-state-ownership.md) | Live operation state ownership |
| [ADR-066](../../../.sdlc/adrs/ADR-066-ui-workflow-github-release-artifacts.md) | Release tarball publish |

## Key source files

| Path | Role |
|------|------|
| `frontend/packages/ui-workflow/` | Shared package |
| `frontend/packages/ui-workflow/src/api/apmeApiAdapter.tsx` | Adapter types / defaults |
| `frontend/packages/ui-workflow/src/useProjectWorkflow.ts` | Host-facing workflow hook |
| `frontend/packages/ui-workflow/src/hooks/useProjectOperationActions.ts` | REST actions |
| `frontend/packages/ui-workflow/src/hooks/useProjectOperationState.ts` | Op state + SSE |
| `ansible-backstage-plugins`: `plugins/backstage-apme/src/api/createApmeUiWorkflowAdapter.ts` | Portal catalog + `fetchApi` adapter (external repo) |
| `ansible-backstage-plugins`: `plugins/catalog-backend-module-apme/` | Portal `/api/catalog/apme` → Gateway (external repo) |

---

> Previous: [17 — Scaling and Deployment Topology](17-scaling-and-deployment.md) | (end of series)
