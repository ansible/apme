# APME UI baseline

This is the Step 1 record for the [APME UI rollout plan](../APME-UI-rollout-plan.md). It records the behavior of the two current checkouts before the package cutover.

## Build identifiers

| Item | Baseline |
|---|---|
| `ansible/apme` | `67733490fc6e05bf936b99e2b58ebb32ae216491` |
| `ansible/ansible-backstage-plugins` | `7c54ae91c7e1d5522c113f10dbf1c927c456b6e4` |
| APME standalone packages | `@apme/client`, `@apme/ui-workflow`, `@apme/backstage-plugin`, and `@apme/backstage-plugin-backend`, all `0.0.0-dev` built from the checkout |
| Existing Portal packages | Frontend and catalog module `2026.8.0`, scaffolder module `0.1.0`, shared workflow `2026.9.3` |
| Frontend baseline | Node `24.15.0` for source checks, React `18.3.1` and Backstage UI `0.17.1` in both installs. Portal declares Backstage `1.54.9`. |
| Standalone RHDH image pin | `quay.io/rhdh-community/rhdh@sha256:be563de8b56deb0b7ccde68bfdff8d126de65229489c3883e836198f7504f45e` |
| Reference Portal development profile | `ansible-automation-platform/automation-portal-local` at `dd588eb9e65f34821b2cfc2106ad111ecabce916`, default `quay.io/rhdh-community/rhdh:1.10`. The tag resolved to `sha256:269ff3e70dca4952557656c71e612be4d38209e011a837101b375eac53e2ce3d` during this check. |
| Portal RHDH acceptance target | Record the image digest, plugin artifact versions, and installation method when the test environment is ready. |

The reference development deployment loads dynamic plugins. Its checked-in APME export and volume paths still reference the old top-level `plugins/` layout. The Portal checkout here uses `workspaces/apme/plugins/`; use the installer or export configuration for the selected test image. [Standalone Dockerfile](../../../../../containers/rhdh/Dockerfile) · [Reference Portal deployment](https://github.com/ansible-automation-platform/automation-portal-local/tree/dd588eb9e65f34821b2cfc2106ad111ecabce916)

## Checks completed

| Check | Result |
|---|---|
| Standalone build and RHDH plugin export | Locked npm install and `tox -e frontend-rhdh-export` passed, including frontend and backend packaging. |
| Standalone UI suite | `tox -e frontend-unit,frontend-dev-build` passed. Vitest reported 368 passing tests in 46 files. |
| Standalone browser | Chromium opened Projects and the Add repository dialog in the source development harness on port 3001. The dialog showed URL, name, provider, branch, and optional SCM token. Projects showed the unavailable state because no Gateway was running. [Projects](standalone-projects.png) · [Add repository](standalone-add-repository.png) |
| Portal dependencies | Yarn 4.12.0 immutable install completed with peer warnings. The SQLite native dependency was rebuilt for the local source app. |
| Portal discovery and existing plugin | 33 development composition tests, six APME contribution tests, and 20 focused Portal app tests passed. The app tests covered composition, source discovery, and catalog compatibility. |
| Portal browser | The local source app and backend returned HTTP 200. In Chromium, a guest opened Git Repositories and the catalog Quality tab showed 20 mock findings for one repository. The guest then opened the fixture repository. Its detail page showed Dependencies, while repository Quality remained unavailable to that guest. [Git Repositories](portal-git-repositories.png) · [Fleet Quality](portal-catalog-quality.png) · [Repository detail](portal-repository.png) |

## Git fixture

The [Git bundle](fixture.bundle) contains the complete history of a disposable fixture. From this baseline directory, run `git clone ./fixture.bundle apme-ui-fixture`. The two hosts use distinct branch names.

| Host | Clean branch | Finding branch |
|---|---|---|
| Standalone | `standalone-clean` | `standalone-finding` |
| Portal | `portal-clean` | `portal-finding` |

The clean baseline at `66f0f7cfed1ea3fec23c8956388d300c6ee1ecdf` uses `ansible.builtin.debug`. The finding branch at `07c43cb21ab20a425062d39f0fe3af7427c31bcf` uses the short name `debug`. The expected modernization result is an M001 finding with a fix to restore the qualified name. The bundle and branch diff were verified locally. Publish the branches to a disposable HTTPS repository reachable by the test Gateway for the live run. [M001 transform](../../../../../src/apme_engine/remediation/transforms/M001_fqcn.py)

## Remaining live baseline

- **Standalone RHDH:** Quay returned `manifest unknown` for the exact pinned image digest. This container also denied the nested OCI `/proc` mount even with the container’s cgroup disabled. The source browser run and successful export establish a build baseline. A real image launch and Gateway workflow still need a working host.
- **Portal RHDH:** Use the planned test install, record its actual image digest and loaded artifacts, and connect it to a live Gateway. Prepare an authorized repository user, a read-only user, and a user from another organization through the test environment’s identity provider. Local guest and mock-mode checks do not establish those permissions.
- **Live evidence:** Capture Projects and the Portal Git Repositories entry, repository and branch identity, clean and finding scan IDs, remediation output, and the resulting Git branch or PR. Keep the two hosts on separate fixture branches.
