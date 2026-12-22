# APME Gateway REST API (OpenAPI)

Machine-readable baseline for the Gateway HTTP surface under `/api/v1`
(ADR-060). Portal, the Backstage APME plugin, and other external consumers
can use [`openapi.v1.json`](openapi.v1.json) offline without a running stack.

Runtime FastAPI still serves live `/docs` and `/openapi.json` when the
Gateway is running.

## What this file guarantees

- **Freshness:** CI fails if the committed JSON does not match
  `create_app().openapi()` (`tox -e openapi -- --check`).
- **Versioning policy:** Additive-only changes under `/api/v1` without a
  version bump — enforced by ADR-060 review and by the CI break-diff
  guard (`scripts/check_openapi_breaks.py`, run in the `prek` workflow
  against the base branch). The guard flags removed endpoints, removed
  response fields, changed field types, removed response status codes,
  newly required request parameters / body properties, and removed enum
  values. It is smoke-level enforcement, not a full semantic diff —
  breaking `/api/v1` changes still require an `/api/v2` bump ADR.

## Known limitations (read before codegen)

- **WebSockets are not in the artifact.** FastAPI OpenAPI export omits
  `/api/v1/ws/session` and `/api/v1/projects/{id}/ws/operate`. Those
  remain live Gateway surfaces; treat them as out-of-band from this file.
- **SSE / some binary or stream responses may be under-specified.**
  Paths such as operation event streams may appear as
  `application/json` with an empty schema even though the runtime uses
  `text/event-stream` (or other media types). Prefer handler docs and
  ADR-052 for event shapes until schemas are annotated.
- **Do not hand-edit** `openapi.v1.json` — regenerate from the app.

## Regenerate

After changing Gateway routes or Pydantic response models:

```bash
tox -e openapi
```

Commit the updated `openapi.v1.json` with your PR.

## Check (CI / prek)

```bash
tox -e openapi -- --check
```

The `openapi-check` prek hook and the `prek` workflow both run this check.

## Breaking-change diff (CI)

The `prek` workflow also compares `docs/user/api/openapi.v1.json` against the
base branch and fails the build on breaking changes (ADR-060):

```bash
git fetch origin <base-branch> --depth=1
git show origin/<base-branch>:docs/user/api/openapi.v1.json > /tmp/openapi.base.json
python3 scripts/check_openapi_breaks.py /tmp/openapi.base.json docs/user/api/openapi.v1.json
```

Exit code 1 lists the offending contract changes. Requires explicit human
approval plus an `/api/v2` version-bump ADR to land them (invariant 17).

## Deprecation headers (RFC 9745 / RFC 8594)

`apme_gateway.api.deprecation` ships the `DeprecationHeaderMiddleware`
and the `DEPRECATED_ENDPOINTS` registry. Endpoints registered there make
responses carry `Deprecation: @<unix-timestamp>` (omitted when no deprecation date is known), `Sunset:
<HTTP-date>`, and `Link: <migration-doc>; rel="sunset"` automatically —
no route changes needed. The registry is intentionally empty until a real
endpoint is deprecated; populating it is the deprecation announcement.
