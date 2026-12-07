# APME UI baseline handoff for Podman

Complete Step 1 of the [APME UI rollout plan](APME-UI-rollout-plan.md) in a Podman-enabled Linux test environment. Establish a live baseline for standalone APME and for the existing APME plugin in Automation Portal on RHDH. Keep the migration and downstream workspace removal for later steps.

The target architecture keeps APME implementation in `ansible/apme`. Standalone APME opens its own Projects workbench. Automation Portal keeps **Git Repositories → repository → Quality**. For the baseline, run each installation with its current implementation.

## Source revisions

- `ansible/apme` at `67733490fc6e05bf936b99e2b58ebb32ae216491`. The handoff commit on top of that revision contains only documentation and evidence.
- `ansible/ansible-backstage-plugins` at `7c54ae91c7e1d5522c113f10dbf1c927c456b6e4`.
- Reference Portal deployment is `ansible-automation-platform/automation-portal-local` at `dd588eb9e65f34821b2cfc2106ad111ecabce916`.

## Start both hosts

1. Read the repository instructions. Start standalone APME with `tox -e up` and run its browser checks with `tox -e ui`. Verify the UI on port 8081, the Gateway on port 8080, and the Engine. Record the actual RHDH image digest, platform, and plugin versions.
2. Recheck the standalone image pin. Quay previously returned `manifest unknown` for `quay.io/rhdh-community/rhdh@sha256:be563de8b56deb0b7ccde68bfdff8d126de65229489c3883e836198f7504f45e`. If it is still unavailable, use a compatible image pinned to a digest via a build override or disposable worktree. Record the substitution and confirm that both APME plugins load. Keep the source pin unchanged.
3. Use an existing Portal test install or build a local RHDH install with the current APME frontend, catalog backend module, and scaffolder module. The reference deployment uses dynamic plugins and defaults to RHDH 1.10. Some reference scripts and overlays still point to the old top-level `plugins/` layout. Check export and mount paths against the pinned Portal checkout, where the APME packages live under `workspaces/apme/plugins/`. Record the image digest, plugin artifacts, install method, and Gateway configuration.

## Run the live baseline

Clone the [fixture bundle](baseline/fixture.bundle) into a disposable checkout. It has separate clean and finding branches for each host, as described in the [baseline record](baseline/README.md#git-fixture). Publish those branches to a disposable HTTPS Git remote reachable by the Gateway. The expected M001 fix qualifies `debug` as `ansible.builtin.debug`.

For the standalone browser suite, set `APME_UI_FIXTURE_URL` to the fixture URL.
Leave the provider unset for a supported cloud URL. For a self-hosted fixture,
set `APME_UI_FIXTURE_PROVIDER` to `github`, `gitlab`, or `bitbucket` as appropriate.
Both variables pass through `tox -e ui`.

- **Standalone APME.** Sign in, open Projects, add the fixture by URL and branch, and scan `standalone-clean` and `standalone-finding`. Approve a proposed fix and verify the resulting branch or PR in Git.
- **Automation Portal.** Sign in as an entitled test user. Open **Git Repositories → fixture repository → Quality** and verify the repository and branch. Scan `portal-clean` and `portal-finding`, then verify findings, Quality Activity, and remediation publishing.
- **Portal permissions.** Where test accounts are available, confirm a read-only user cannot make changes and a user outside the fixture repository’s organization cannot access its results. Guest or mock-mode runs count as source smoke checks.

Update the [baseline record](baseline/README.md) with commands, revisions, image digests, plugin versions, screenshots or traces, scan IDs, resulting Git branches or PRs, and pass, fail, or pending status for each check. Use test accounts and repositories and keep credentials out of the evidence. If a live check is blocked, finish the independent checks and record the exact error and prerequisite.

The previous source baseline already includes 368 passing standalone UI tests, a successful standalone RHDH export, and 59 passing Portal checks. The remaining acceptance work is to run both real installations against a live Gateway.
