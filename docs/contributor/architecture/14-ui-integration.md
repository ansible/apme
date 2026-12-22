# 14 — UI and WebSocket Integration

> Previous: [13 — Gateway and Persistence](13-gateway-and-persistence.md) | Next: [15 — Concurrency Model](15-concurrency-model.md)

> **Shared workflow package / Portal host / operation API sequence:** see
> [18 — Shared UI Workflow and Host Integration](18-shared-ui-workflow-and-hosts.md).
> This document covers the RHDH Backstage host, its shared APME page, and the
> authenticated upload session channel. Interactive Quality ops in
> `@apme/ui-workflow` use REST + SSE (ADR-052 / ADR-065).

## Purpose

The `apme-ui` image is an RHDH/Backstage host built from
`containers/ui/Dockerfile` on port 8081 (ADR-073). At image build time it
compiles the APME frontend and authenticated upload-backend dynamic plugins and
bakes them into the pinned RHDH host. The host mounts the APME plugin at
`/apme`, serves the Projects workbench, and proxies `/apme` to the Gateway at
`127.0.0.1:8080/api/v1`.

The shared APME package is `@apme/ui-workflow` under
`frontend/packages/ui-workflow`; the Gateway client is `@apme/client` under
`frontend/packages/apme-client`. Portal consumes the same released packages
inside its own Backstage host. Interactive check/remediate uses **REST +
fetch-stream SSE**; file-upload sandbox sessions use the authenticated upload
backend WebSocket.

## Stack

| Layer | Technology |
|-------|------------|
| Host | RHDH/Backstage 1.54 / React 18 host |
| UI primitives | Backstage UI (BUI) 0.17 with host theme bindings |
| Routing | Backstage routing; Local sections and project views |
| Shared workflow | `@apme/ui-workflow` (REST + SSE for project operations) |
| Gateway client | `@apme/client` via the host proxy |
| Real-time | SSE via `useProjectWorkflow`; upload WebSocket through the APME backend plugin |
| Build | Root npm workspace exported into RHDH dynamic plugins |
| Deployment | RHDH Backstage host in `containers/ui/Dockerfile` |

## Local Pages and Project Views

The Local RHDH wrapper registers five sections (`containers/ui/plugin/src/sections.tsx`):

| Section | Route | Purpose |
|---------|-------|---------|
| Projects | `/` | Repository list and project workbench |
| Rules | `/apme/rules` | Rule catalog with override management |
| Health | `/apme/health` | Gateway/component health |
| Paste / upload | `/apme/upload` | Authenticated upload workbench |
| Settings | `/apme/settings` | AI providers, model preferences, Galaxy servers |

A selected project exposes host-advertised views from the shared Backstage
plugin: Workflow, Findings, History, Dependencies, Graph, and Settings.
Individual exports (`./workflow`, `./findings`, `./activity`, `./dependencies`,
`./graph`) and capability descriptors let Portal compose the same views inside
its catalog while retaining Portal ownership of navigation and RBAC.

## API Service Layer

`@apme/client` provides typed Gateway calls over the host-supplied
`ApmeApiAdapter`. In Local, the adapter resolves
`discovery('proxy')/apme` and uses Backstage `fetchApi`; the RHDH proxy forwards
`/apme` to Gateway `/api/v1`. In Portal, the adapter uses
`/api/catalog/apme` through the Portal backend. REST paths remain relative to
that base and follow the Gateway `/api/v1` contract (ADR-060).

Key API groups include:

```
Health          → getHealth()
Projects        → createProject(), listProjects(), getProject(), updateProject(), deleteProject()
Project scoped  → listProjectActivity(), listProjectViolations(), getProjectTrend(),
                  getProjectDependencies(), getProjectGraph(), getProjectSbom(),
                  getProjectDepHealth()
Activity        → listActivity(), getActivity(), deleteActivity()
Dashboard       → getDashboardSummary(), getDashboardRankings()
Rules           → listRules(), getRule(), updateRuleConfig(), deleteRuleConfig(), getRuleStats()
Collections     → listCollections(), getCollectionDetail(), listCollectionProjects()
Packages        → listPythonPackages(), getPythonPackageDetail()
Analytics       → getTopViolations(), getRemediationRates(), getAiAcceptance()
Galaxy Servers  → listGalaxyServers(), createGalaxyServer(), updateGalaxyServer(), deleteGalaxyServer()
AI Models       → listAiModels()
```

## Project Operations (REST + SSE)

`useProjectWorkflow` from `@apme/ui-workflow` is the primary hook for
check/remediate via Gateway REST + SSE (ADR-052). All routes below are under
`/api/v1/projects/{project_id}/operation`; the Gateway resolves the active
operation by `project_id`.

```mermaid
sequenceDiagram
    participant UI as RHDH APME page
    participant GW as Gateway :8080
    participant Engine as Engine :50051

    UI->>GW: POST /api/v1/projects/{project_id}/operation
    Note right of UI: {"action": "check", "options": {...}}
    GW-->>UI: {"operation_id": "..."}

    UI->>GW: GET /api/v1/projects/{project_id}/operation/events
    Note right of UI: fetch-stream SSE (Accept: text/event-stream)

    GW->>GW: Clone repo from project.repo_url
    GW-->>UI: event: status_changed / progress
    GW->>Engine: FixSession gRPC stream
    GW-->>UI: event: snapshot / status_changed

    loop Progress events
        Engine-->>GW: SessionEvent(progress)
        GW-->>UI: event: progress
    end

    Engine-->>GW: SessionEvent(result)
    GW-->>UI: event: result
```

### Operation statuses (Gateway)

Backend `OperationStatus` values (ADR-052). The UI maps these to display labels
(e.g. `scanning` → "checking").

```text
queued → cloning → scanning → completed
                      ↓
                   assessed → awaiting_approval → applying → completed
                      ↓              ↓
              awaiting_ai_triage   failed / cancelled / expired
```

| Status | Meaning |
|--------|---------|
| `queued` | Operation accepted, not yet running |
| `cloning` | Gateway cloning the project repo |
| `scanning` | Engine scan / fix pipeline running |
| `assessed` | Assessment pause; awaiting begin-remediate |
| `awaiting_ai_triage` | AI escalation candidates ready |
| `awaiting_approval` | Proposals ready for review |
| `applying` | Approved proposals being applied |
| `completed` | Operation finished successfully |
| `submitting_pr` / `pr_submitted` | PR creation in progress / done |
| `failed` / `expired` / `cancelled` | Terminal failure or cancel |

### Control plane (browser → Gateway REST)

| Request | Purpose |
|---------|---------|
| `POST /api/v1/projects/{project_id}/operation` | Start check/remediate (`action` + `options`) |
| `POST /api/v1/projects/{project_id}/operation/approve` | Submit proposal decisions (`approved_ids`) |
| `POST /api/v1/projects/{project_id}/operation/begin-remediate` | Continue after assess pause |
| `POST /api/v1/projects/{project_id}/operation/escalate-ai` | Continue after AI triage with selected targets |
| `PATCH /api/v1/projects/{project_id}/operation/proposals` | Optimistic draft proposal status updates |
| `POST /api/v1/projects/{project_id}/operation/submit` | Create commit / open PR from working set |
| `POST /api/v1/projects/{project_id}/operation/cancel` | Cancel the in-flight operation |
| `GET /api/v1/projects/{project_id}/operation/events` | SSE stream for the project's active operation |

### Event plane (Gateway → browser SSE)

| SSE event | Purpose |
|-----------|---------|
| `snapshot` | Full operation state on connect |
| `status_changed` | Lifecycle status transition (including failures) |
| `progress` | Pipeline progress entry |
| `findings` | Assessment findings (ADR-064) |
| `ai_triage` | AI escalation candidates |
| `proposals` | AI / Tier 1 proposals ready |
| `proposal_updated` | Draft proposal status change (ADR-062) |
| `result` | Final results |
| `pr_created` | Pull request URL available |

### Upload Sessions

The Paste / upload workbench uses the APME backend plugin, mounted in RHDH at
`/apme`, which authenticates the request and opens the Gateway upload WebSocket
at `/api/v1/ws/session`. The Gateway bridges the session to Engine's FixSession
and forwards approval and cancellation events. File-upload sessions are
available only through a host that provides the authenticated backend plugin;
Portal does not expose uploads unless its backend mounts that contract.

## Deployment

The `apme-ui` image is an RHDH/Backstage image built from
`containers/ui/Dockerfile` (ADR-073):

```
Container: apme-ui (:8081)
├── RHDH Backstage backend + app
├── containers/ui/app-config.yaml (personal RHDH profile)
├── local-plugins/apme-frontend (exported dynamic frontend plugin)
├── local-plugins/apme-backend (exported upload backend plugin)
├── local-plugins/guest-provider
├── dynamic-plugins-root/ (installed at image build time)
└── Backstage proxy /apme → Gateway 127.0.0.1:8080/api/v1
```

RHDH handles browser auth (guest in the personal profile), the APME plugin at
`/apme`, dynamic-plugin federation assets, and the authenticated upload backend.
The `/apme` proxy carries REST and SSE requests to Gateway `/api/v1`.

## Key Source Files

| File | Purpose |
|------|---------|
| `containers/ui/Dockerfile` | Pinned RHDH host with baked APME plugins |
| `containers/ui/app-config.yaml` | Personal RHDH profile and Gateway proxy config |
| `containers/ui/plugin/src/` | Local navigation, sections, theme, and asset loading |
| `frontend/backstage/plugins/backstage-apme/` | Shared APME page, project views, and host API |
| `frontend/backstage/plugins/backstage-apme-backend/` | Authenticated upload backend plugin |
| `frontend/packages/apme-client/` | Typed Gateway REST/transport client |
| `frontend/packages/ui-workflow/src/useProjectWorkflow.ts` | SSE hook for project operations |
| `frontend/packages/ui-workflow/src/graph/GraphVisualization.tsx` | Shared ContentGraph and dependency graph D3 renderer |
| `frontend/packages/ui-workflow/src/graph/SvgExportButtons.tsx` | Branded PNG/SVG export controls and serialization |

## Related ADRs

- **ADR-029** — Stateless engine, persistence at the edge
- **ADR-037** — Project-centric UI and API
- **ADR-039** — Unified FixSession for check and remediate
- **ADR-040** — Dependency manifest and SBOM
- **ADR-041** — Rule catalog and overrides
- **ADR-045** — Galaxy server settings
- **ADR-073** — APME UI package ownership and host composition

---

> Next: [15 — Concurrency Model](15-concurrency-model.md)
