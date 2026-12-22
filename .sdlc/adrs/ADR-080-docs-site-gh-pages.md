# ADR-080: Documentation Site on `gh-pages` Alongside the Helm Chart

## Status

Implemented

## Date

2026-12-21

## Context

APME's documentation lives in `docs/` and renders on GitHub, but there is no
published, versioned docs site. Users have to browse the repository to read
guides, the architecture series, or the rule catalog.

Meanwhile the `gh-pages` branch already serves
<https://ansible.github.io/apme/> via **legacy branch-based GitHub Pages**.
That branch is a manually maintained **Helm chart repository**:

- `README.md`, `index.yaml`, `values-portal.yaml`, `values-standalone.yaml`
  at the branch root;
- chart tarballs are attached to GitHub Releases (`apme-0.1.2` … `apme-0.1.10`);
- the chart-releaser workflow was removed in **ADR-054**; `index.yaml` updates
   are manual pushes by chart maintainers (cidrblock, djdanielsson,
   Hrithik-Gavankar).

Constraints and drivers:

- **Keep the chart publishing model.** The chart must stay reachable at the
  Pages root for existing consumers (`helm repo add apme
  https://ansible.github.io/apme/`). Moving Pages to GitHub Actions or another
  branch would break chart URLs.
- **Docs update cadence should not require hand-publishing.** Documentation is
  edited continuously; asking a human to rebuild and push the site invites
  drift between prose and code.
- **Releases are the natural publish point.** The site should reflect the
  state of `docs/` at the most recent release, matching what users install.
- **Branch protection is required.** A deploy target that CI pushes to must
  not be force-pushed or deleted by accident, and pushes must be limited to
  the automation identity plus the chart maintainers who legitimately update
  `index.yaml`.
- **Strict builds gate correctness.** The site build must fail on broken
  links, orphan pages, or config warnings rather than publish a broken site.

### Invariant consistency check

- **Invariant 12 (no new Python files for BOM)** — no production code is
  added; `mkdocs_hooks.py` is a build-time hook for the docs site, outside
  `src/`.
- **Invariant 14 (closed validator bundles)** — publishing docs does not
  touch validator bundles.
- **ADR-054** — chart-releaser is gone and stays gone; this ADR does not
  reintroduce it, it only preserves its output.

## Decision

1. **Generator.** Build the site with **MkDocs** (Material not required; the
   built-in `readthedocs` theme keeps the dependency surface at
   `mkdocs==1.6.1`). Configuration lives in `mkdocs.yml`; the build is
   available as `tox -e docs` (strict). Mermaid diagrams render client-side
   via mermaid.js from a CDN.

2. **Link handling.** Docs freely link to repository files outside `docs/`
   (ADRs, `src/`, root documents). A build hook (`mkdocs_hooks.py`) rewrites
   those links to `github.com/ansible/apme/blob/main/…` URLs so the
   repository sources stay GitHub-correct and the published site has no dead
   relative links. Strict link validation catches everything else.

3. **Hosting.** Keep legacy branch-based Pages from `gh-pages`. The site is
   published **into the `docs/` subdirectory** of `gh-pages`, so Pages serves
   it at <https://ansible.github.io/apme/docs/> while the chart stays at the
   root. The root of `gh-pages` is **not** owned by automation: no `.nojekyll`
   is added, and the README/index/values files are never rewritten.

4. **Automation.** `.github/workflows/docs-site.yml` runs on
   **release published** (and manually via `workflow_dispatch`), builds the
   site with `tox -e docs`, then replaces only the `docs/` subtree of
   `gh-pages` (using a `git worktree` of the existing branch, never a force
   push) and pushes a `docs: publish site for <ref>` commit as
   `github-actions[bot]`. A concurrency group serializes deploys. The
   workflow requires no secrets beyond the default `GITHUB_TOKEN`
   (`contents: write`).

5. **Branch protection on `gh-pages`.** To make the deploy target safe:
   - **block force pushes and deletions** (applied);
   - no required status checks (the branch receives artifacts, not reviewed
     PRs);
   - **no push allowlist** — see the deviation note below.

   > **Deviation note (verified 2026-12-21).** The original intent was to
   > additionally restrict pushes to `github-actions[bot]` plus the chart
   > maintainers (cidrblock, djdanielsson, Hrithik-Gavankar). GitHub's
   > platform makes that combination impossible for a `GITHUB_TOKEN` deploy,
   > verified empirically on this repository with throwaway branches:
   >
   > 1. Classic branch protection "restrict who can push" rejects pushes
   >    from workflows using `GITHUB_TOKEN` (`GH006: You're not authorized
   >    to push to this branch`), and `github-actions[bot]` cannot be added
   >    to the users, teams, or apps restriction lists (it is silently
   >    dropped / not an installable app).
   > 2. A repository ruleset with the `update` rule ("only allow users with
   >    bypass permission to update matching refs") and
   >    `github-actions[bot]` (id 41898282) in `bypass_actors` **also**
   >    declines `GITHUB_TOKEN` pushes (`GH013: Cannot update this protected
   >    ref`).
   >
   > A control run confirmed the shipped configuration — force-push and
   > deletion blocks, no push allowlist — accepts `github-actions[bot]`
   > pushes. The residual exposure is that any repository write collaborator
   > could push to `gh-pages` directly; that is unchanged from the branch's
   > previously unprotected state and strictly safer than status quo.
   >
   > **Upgrade paths** if a push allowlist is ever required:
   > - store a fine-grained PAT (or GitHub App token) of a chart maintainer
   >   as a repository secret and push with it — then classic "restrict who
   >   can push" can be limited to the three maintainers; or
   > - switch Pages to Actions-mode artifact deployment
   >   (`actions/deploy-pages`), after which CI never pushes to `gh-pages`
   >   and the branch can be fully locked to maintainers.

## Consequences

- The docs site updates automatically on every release; urgent fixes can go
  out via `workflow_dispatch` from `main`.
- Docs changes land on the site only at the next release (or manual run) —
  same as the container images users install, which is the point: the site
  describes the released product.
- Chart maintainers keep their manual `index.yaml` workflow; the two publish
  paths (chart at root, site under `docs/`) never touch each other's files.
  Force pushes and branch deletion on `gh-pages` are blocked; the push
  allowlist originally desired is not expressible for `GITHUB_TOKEN`
  deploys (see the deviation note above) — direct pushes by write
  collaborators remain possible, as they were before protection was added.
- The site is a snapshot of `docs/` at build time; repository-relative links
  outside `docs/` are pinned to `main` at render time and may drift from the
  released snapshot. Acceptable for now; a versioned-site follow-up can pin
  the ref later.
- MkDocs becomes a build-time dependency (`tox -e docs`, skipped by default
  everywhere else). `site/` is gitignored.
- If the Helm chart is ever retired (per ADR-054's direction), the site
  takes over the Pages root — see "Retiring the Helm chart" below; it is a
  two-line change plus one workflow dispatch, not a migration.

## Retiring the Helm chart

The chart is expected to be short-lived (ADR-054). Every point where the
site design accommodates it is marked `CHART-SEAM` in the sources; when the
chart goes, the whole accommodation unwinds with it. Two options, in order
of preference:

**Option A — site takes over the Pages root (two lines, keeps branch-based
Pages).**

1. In `.github/workflows/docs-site.yml`, replace the whole `CHART-SEAM`
   block of the deploy step (copy target, dirty-check, and staging — not
   just the three copy lines) with a full-tree replacement:

   ```bash
   cd ../gh-pages-tree
   git rm -r --quiet --ignore-unmatch .   # drops the chart files too
   rm -rf docs                            # untracked leftovers
   cp -a "${GITHUB_WORKSPACE}/site/." .
   # Stage before checking: `git rm` has already staged every deletion, so a
   # worktree dirty-check would report changes even when the site is
   # identical to HEAD. Decide on the index instead, which `git add -A`
   # normalizes: an unchanged rerun skips the commit and still reaches the
   # Pages build request below.
   git add -A
   if git diff --cached --quiet; then
     echo "Site unchanged; nothing to commit."
   else
     git commit -m "docs: publish site for ${GITHUB_REF_NAME}"
     git push origin HEAD:gh-pages
   fi
   # Request the build on every run — reruns with an unchanged tree must
   # still complete a publication whose build request previously failed.
   # Accept only 201/202 (queued) or 409 (already in progress); fail otherwise.
   pages_status="$(gh api --method POST "/repos/${GITHUB_REPOSITORY}/pages/builds" \
     --include 2>/dev/null | head -n 1 | grep -oE '[0-9]{3}' | tail -n 1 || true)"
   case "$pages_status" in
     201 | 202 | 409) echo "Pages build requested (HTTP $pages_status)." ;;
     *) echo "::error::Pages build request failed (HTTP ${pages_status:-none})." >&2; exit 1 ;;
   esac
   ```

   The dirty-check and staging must widen with the copy: a docs-scoped
   `git status`/`git add` would skip root site files and never stage the
   chart-file deletions, so the first post-retirement deploy would
   publish nothing and later root-only updates would report "unchanged".

2. In `mkdocs.yml`, drop the `/docs/` suffix from `site_url`.

3. Run the workflow once (`workflow_dispatch`). The deploy replaces the
   whole tree, so the chart files disappear in that same commit — no manual
   branch surgery, no force push. Existing `docs/` URLs 301 nowhere; if
   that matters, add a redirect stub later.

**Option B — switch Pages to Actions-mode (recommended end state).**

1. Repo Settings → Pages → Source: *GitHub Actions*.
2. Replace the deploy job with `actions/upload-pages-artifact` +
   `actions/deploy-pages` (permissions `pages: write`, `id-token: write`;
   environment `github-pages`; artifact = the `site/` tree, nothing else).
3. Delete the `gh-pages` branch and its protection. CI never pushes to it
   again, so the branch protection deviation note above becomes moot.
4. Same `site_url` change as Option A.

Either way, give `helm repo` consumers a deprecation window first (a note
in the chart `README.md` and one final `index.yaml` release) — that is a
chart-maintainer action, not something this repository's automation does.

---

## Revision History

| Date | Author | Change |
|------|--------|--------|
| 2026-12-21 | Agent | Status → Implemented — `tox -e docs` strict build verified locally (66 pages); `.github/workflows/docs-site.yml` publishes to `gh-pages/docs` on release published, preserving the chart at the branch root; branch protection (force-push/deletion blocked) in place |
