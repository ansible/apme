# APME Portal adapters

APME owns the source in this directory. It preserves the original Portal guest
integration while keeping the standalone Local packages free of Portal SDK/AAP
dependencies. Do not install these adapters in the personal Local image.

- `@apme/portal-plugin/alpha`: static NFS contributions, manifest, catalog actions,
  entity tabs/cards, fleet views, settings and scaffolder field/workflow.
- `@apme/portal-plugin/api`: API factory for the legacy development shell.
- `@apme/portal-plugin-backend/catalog`: entity/Gateway sync, authorized HTTP/SSE
  proxy, health, settings, repository lifecycle and Portal operations.
- `@apme/portal-plugin-backend/scaffolder`: repository registration action.

Both adapters use plugin owner `apme`. Capability and entry-point IDs keep their
`apme.` prefixes. The catalog module continues to mount `/api/catalog/apme/*`;
`apme` remains the settings resource identifier recognized by Portal. This keeps
existing clients, permissions and host OpenAPI documentation compatible.

The frontend declares config, entitlement and content-type restrictions. Entity
contributions check source annotations; deregistration retains its stricter
manual-registration condition. Catalog loaders also enforce the entitlement
before loading their content because not every 0.1.0 SDK descriptor has a native
entitlement field. Backend operations independently enforce permissions and
entitlements. A UI declaration never grants server access.

Portal runtime manifest discovery currently validates/logs but does not mount
surfaces. Install the `/alpha` static NFS feature. Settings remain contributed
through the existing catalog settings surface; navigation is host-configured.
The Local Settings tab and sidebar branding are independent of these adapters.

## Development fixture mode

`ansible.apme.mockMode` is disabled by default. It serves in-memory data through
the Portal API factory and pauses catalog and Galaxy synchronization. The shared
project workflow still uses the Gateway, so host tests that exercise a scan or
submission need a Gateway.

The settings response still includes the deprecated `publishViaGateway` field.
Both Portal submission routes always use the Gateway.

## Build and pack

PR and release CI build against `ansible/ansible-backstage-plugins` at
`7c54ae91c7e1d5522c113f10dbf1c927c456b6e4` (Backstage 1.54.9 and Portal SDK
0.1.0-alpha.2). The frontend uses the SDK's Portal and native Scaffolder field
registrations. Repository identity and settings rules live in APME, and SCM
clients come from `@ansible/portal-plugin-node`.

Check out that revision and run the following commands from APME.

```sh
export APME_PORTAL_CHECKOUT=/path/to/ansible-backstage-plugins
tox -e frontend-ci,portal-sdk-install,portal-build
tox -e portal-pack -- --version X.Y.Z --output dist/ui-packages
```

`portal-sdk-install` disables bulk SDK lifecycle scripts, then explicitly rebuilds
`better-sqlite3` for the catalog integration tests. This needs the native compiler
toolchain when a prebuilt binary is unavailable. Tests and builds prepare the same
SDK module link, so running tests first works on a fresh checkout.

The four standalone artifacts are built first. Two Portal-only tarballs are added
to the same release manifest/checksums. Adapter dependencies on APME artifacts
use immutable URLs for that release. SDK/AAP packages are host-provided peer
dependencies, not `workspace:^` references. No private SDK publication is needed
to build Local. `--local` replaces APME dependency URLs with local tarball paths
for installation verification only.

The build checks real SDK source/types, emits portable declarations, bundles
APME's internal common contracts into each adapter, and leaves host packages
external. The generated `dist/build.json` records the SDK checkout revision.
The development-only `node_modules` link resolves the installed SDK checkout;
it is never packaged. A fresh build rejects a missing SDK checkout.

Run authorization/lifecycle regressions with `tox -e portal-unit`, native UI and
frontend regressions with `tox -e portal-unit -- --frontend`, and clean tarball
installation/browser/backend/type checks with `tox -e portal-pack-smoke`.

Generate and apply Portal's cutover patch from a clean checkout of the CI
revision and the downloaded release assets. Run the commands from APME with
`APME_PORTAL_CHECKOUT` set to the Portal worktree you intend to build.

```sh
portal_adoption_patch="$PWD/dist/portal-adoption.patch"
tox -e portal-adoption -- --version X.Y.Z --release-dir "$release_dir" &&
  git -C "$APME_PORTAL_CHECKOUT" apply --check "$portal_adoption_patch" &&
  git -C "$APME_PORTAL_CHECKOUT" apply "$portal_adoption_patch"
```

The patch selects the native frontend feature and both backend modules in the
source app, updates its composition tests, and removes the obsolete catalog
compatibility test, workspace globs, and dynamic overlay entries. It also
places **Last Scan Status** above **About** and moves **View in source** into
**Actions** in the repository overview. All catalog UI contributions use the
Portal SDK blueprints in `src/frontend/alpha.tsx`.
For a rehearsal, run `portal-pack-smoke`
and generate the patch with
`--version 0.0.0-portal --artifacts dist/portal-packages`. In the isolated
Portal worktree, apply the patch, remove `workspaces/apme`, regenerate
`yarn.lock`, then run an immutable install and the host composition and build
checks. The rehearsal lockfile contains local paths. Generate a release patch
and lockfile from the published tarballs for the production cutover.

### Repository overview update

The Portal host owns the overview layout and the **Actions** menu. To ship
those changes on their own, apply the repository overview patch to the Portal
source checkout used for the target deployment. Run these commands from APME.

```sh
portal_overview_patch="$PWD/frontend/portal/patches/repository-overview.patch"
git -C "$APME_PORTAL_CHECKOUT" apply --check "$portal_overview_patch" &&
  git -C "$APME_PORTAL_CHECKOUT" apply "$portal_overview_patch"
```

Build and deploy Portal from the patched source, including its automation
content plugin and extension host. Verify on a Git repository overview that
**Actions** contains **View in source** and the APME status card appears above
**About** when it is enabled. The full adoption patch includes this update
automatically when the host checkout still needs it.

### Release cutover

The APME release workflow attaches all six tarballs and `SHA256SUMS` to the
release. Wait for that workflow to succeed and verify the published bytes
before generating the downstream patch. Set `version` to the published
version without the `v` prefix and run from the APME checkout.

```sh
(
  set -eu
  release_dir=$(mktemp -d)
  trap 'rm -rf "$release_dir"' EXIT
  gh release download "v${version}" --repo ansible/apme --dir "$release_dir" \
    --pattern SHA256SUMS --pattern 'apme-*.tgz'
  tox -e portal-adoption -- --version "$version" --release-dir "$release_dir"
)
```

Patch generation requires all six versioned tarballs and verifies each
against its entry in `SHA256SUMS`.

Rehearse against both the pinned SDK revision and current Portal `main`. Fetch
`origin/main`, create a clean worktree at that revision, and set
`APME_PORTAL_CHECKOUT` to that worktree when generating its patch. Apply each
patch, remove `workspaces/apme`, and regenerate the Yarn lockfile. Use the
published URLs for the cutover. Check for `workspaces/apme` references in
`.github/workflows/` and `sonar-project.properties`, then run the immutable
install, app tests, and host builds.

Portal's trusted Sonar job uses the workflow from default-branch `main` for
`workflow_run`. The old workflow can report a partial workspace layout on the
removal PR. The adoption patch updates the fixed source layout for subsequent
runs after merge.

For deployments using RHDH's dynamic installer, export the frontend
feature and the catalog and scaffolder modules from the installed release
packages. Update the installer overlay to load those exports before starting
the RHDH smoke test. Verify that the deployed UI opens Quality from Git
Repositories and completes a scan and remediation against a writable test
repository before merging the pins and workspace removal together.

Keep the previous deployed Portal image digest, plugin configuration, and any
externally mounted plugin archives available for rollback.

Portal sends SCM credentials for scan starts and submission only to
`ansible.apme.baseUrl` in the deployment configuration. A different Gateway
URL in Portal settings receives scan and publish requests without automatic
integration credentials. Use a trusted private connection or verified TLS to the
Gateway. For scan starts, Portal resolves integration credentials against the
authorized repository host when the project has no stored token. It leaves a
stored project token in charge of scans and publishing. For manually
registered repositories that need an integration fallback, Portal verifies
that the signed-in user can read the repository in SCM with a caller-supplied
token before using integration credentials. The Quality workflow acquires the
caller token through Backstage SCM auth and sends it as `X-SCM-Token`; the
resolver verifies manual read access and forwards that caller token as the scan
credential, so the Gateway uses it without an integration fallback. The
repository scan action opens an APME workflow page that acquires the caller
token and passes it to `apme.quality.scan` as a one-time `scmToken` input; the
operation uses that token to verify manual read access before forwarding an
integration credential when the project has no stored token. Gateway proxy
routes also accept a separate read-proof token (`X-SCM-Read-Token`, or
`scm_read_token` in the request body) when an integration fallback is selected.
The Gateway requires a matching clone URL
for each request token and prefers an explicit request token, then a project or
deployment token, then the integration fallback. Git
requirements use their own configured credential policy. Project registration
stores an SCM credential only when the request body supplies it explicitly.

The pinned SDK supports operation and workflow actions in repository menus.
The repository overview provides the configured **Open in Dev Spaces** link
for the default branch, including before the first scan.

## Provenance

The `src/common`, `src/frontend`, `src/catalog`, `src/scaffolder` and registration
template were transferred from `ansible/ansible-backstage-plugins`, branch
`feat/apme-shared-host-integration`, revision
`f8bb34f25e63182a26c3ed653024347e2a2e3370` (based on upstream
`6ab7fce5a37406c8958d1dc0291a4bc96eb1d3f5`). Apache-2.0 notices and tests for
the retained behavior are preserved. Internal common imports use relative paths so release
artifacts require no downstream APME workspace package.

The adapter source is authoritative here after adoption. Portal should retain
only generic SDK/composition code and pinned APME package references. Release the
artifacts before switching production dependencies and delete the downstream
APME workspace only after packed-artifact and host workflow acceptance.

## Project deletion authorization

The Portal catalog module does not grant direct Gateway project deletion.
`DELETE /apme/projects/:projectId` denies access unless an embedding host supplies
`authorizeProjectDeletion`, a dedicated policy covering entitlement, repository
access and destructive permission. Sign-in and scan permission do not grant
project deletion. Portal repository deregistration remains a separate supported
operation. No Gateway API path or schema changes are required.
