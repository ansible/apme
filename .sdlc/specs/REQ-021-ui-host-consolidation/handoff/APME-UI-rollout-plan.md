# APME UI rollout plan

Keep all APME implementation in `ansible/apme`. Standalone APME opens its own Projects workbench. Automation Portal on RHDH keeps **Git Repositories → repository → Quality** and uses the APME-owned Portal adapter to render the shared UI inside its catalog. `ansible-backstage-plugins` owns package pins, host composition, and deployment configuration. [Standalone UI](../../../../frontend/backstage/README.md) · [Portal adapters](../../../../frontend/portal/README.md)

**Estimated effort** is 3–5 engineering days for the first real scan in RHDH, and 2–3 weeks total for the cutover and acceptance work, assuming a working Portal/RHDH test environment. Release and review wait time is separate.

## 1. Establish the baseline

See the [baseline record](baseline/README.md) for source check results, screenshots, the Git fixture, and the remaining RHDH run. Use the [Podman handoff](PODMAN-HANDOFF.md) to continue the baseline on a host with Podman.

- Record the APME and Portal commits, RHDH image, and package versions used for acceptance. Run the current standalone UI and current Portal plugin once to capture the behavior the replacement must preserve.
- Prepare a disposable Git repository with a clean branch and a branch with a known finding and an eligible fix. Use separate test projects or branches for the two hosts to keep their inputs independent. In Portal, prepare an authorized user, a read-only user, and a user outside the repository’s organization.
- Confirm the deployment path used by the target Portal image. Exercise that path for acceptance, including plugin export and loading if the deployment installs dynamic artifacts. A successful source app build is one checkpoint. [Portal composition guide](https://github.com/ansible/ansible-backstage-plugins/blob/7c54ae91c7e1d5522c113f10dbf1c927c456b6e4/docs/next/portal-sdk-nfs-composition.md)

## 2. Update `ansible/apme`

- **Bring the Portal adapter up to date.** Replace imports from the removed `@ansible/backstage-rhaap-common`, update SDK declarations and peer dependencies for the target Portal revision, and carry forward any downstream behavior that changed after the original transfer. Preserve the `apme` plugin ID, existing catalog contributions, `/api/catalog/apme/*` routes, and permission and entitlement checks. Update the pinned Portal build fixture in both PR and release CI. [Adapter manifests](../../../../frontend/portal/manifests) · [Release workflow](../../../../.github/workflows/ui-workflow-release.yml)
- **Share the views behind the two presentations.** Start with the existing shared workflow panel. Wire findings, activity, and dependencies to the shared views where they fit, preserving Portal’s repository context, catalog summaries, and **Edit in Dev Spaces** action. Keep standalone navigation and Portal Git Repositories placement in their respective APME-owned host adapters. [Shared component exports](../../../../frontend/backstage/plugins/backstage-apme/README.md#standard-host)
- **Check the host API contract.** Verify repository and branch resolution, authenticated REST and streaming, and pagination through the Portal proxy. Expose graph, SBOM, settings writes, and uploads only where the installed profile has the corresponding authorized backend support. Cover failures and permission denials at the backend as well as in the UI. [Runtime acceptance requirements](../../../../.sdlc/specs/REQ-021-ui-host-consolidation/tasks/TASK-005-host-integration-acceptance.md)

## 3. Rehearse the downstream cutover

- Update the adoption generator for the current checkout, including app and backend imports, manifests, host composition tests, and obsolete plugin configuration. Use an isolated Portal worktree and locally packed APME artifacts to test the replacement.
- In that worktree, remove `workspaces/apme` and its workspace, TypeScript, and build references. Regenerate the Yarn lockfile and build the app and backend from a clean install. Confirm the Portal host loads one APME frontend feature and the required backend modules from the packaged artifacts.
- Run the first live pilot in RHDH. Open **Git Repositories → repository → Quality**, start a scan, and confirm progress and findings arrive through the authorized Portal backend. [Adoption tooling](../../../../frontend/portal/README.md#build-and-pack)

## 4. Verify both installations

| Scenario | Standalone APME | Automation Portal on RHDH |
|---|---|---|
| Entry and repository | Sign in, open Projects, add a repository by URL and branch, and reopen it after refresh. | Sign in, open an existing Git Repositories entry, and verify Quality resolves the right repository and branch. Exercise existing registration and deregistration. |
| Scan and remediation | Run clean and failing scans. Review findings and proposals, approve a fix, and verify the resulting branch or PR in Git. | Run the same workflow through Quality. Verify Activity and any configured Dev Spaces link refer to the right run or branch. |
| Session lifecycle | Navigate away, resume a running scan, and exercise cancellation, a dropped connection, and Gateway failure. | Repeat through Portal’s authenticated stream. Verify reconnect, session expiry, and permission denial are visible. Check that recovery does not submit duplicate work. |
| Results and settings | Check findings, history, dependencies, rules, and enabled graph, SBOM, settings, and upload functions. | Check Quality Activity, Dependencies, Fleet Quality, catalog summaries, and settings with real role differences. Verify unsupported controls are absent. |
| Access and presentation | Check keyboard navigation, light and dark modes, and the standalone layout. | Check the same inside the catalog. Verify disabled APME, missing entitlement, read-only access, and cross-organization denial in the UI and API. |

Use the existing `frontend-unit`, `frontend-pack-smoke`, `portal-unit` (backend and `--frontend`), and `portal-pack-smoke` checks for fast feedback. Extend the standalone `tox -e ui` browser suite and add an APME acceptance scenario that targets the deployed Portal through its Playwright harness. Run Portal’s `yarn test:composition`, `yarn tsc`, and app and backend build and lint checks against the candidate packages. Record the artifact versions, browser traces, and resulting run or PR IDs for the live tests. [APME test commands](../../../../tox.ini) · [Portal Playwright harness](https://github.com/ansible/ansible-backstage-plugins/blob/7c54ae91c7e1d5522c113f10dbf1c927c456b6e4/e2e-tests/playwright/README.md)

## 5. Release and remove the old workspace

Publish the matching APME artifacts through the existing release workflow. Update Portal to pin those release URLs, repeat the clean install and RHDH smoke test using the published files, then merge the switch and old workspace removal together. Keep the previous Portal image and config available for rollback.

**Acceptance criteria.** Both installations pass the same live scan and remediation checks from the same APME source revision. Portal still opens APME from Git Repositories. A fresh Portal build works with the old APME workspace removed.
