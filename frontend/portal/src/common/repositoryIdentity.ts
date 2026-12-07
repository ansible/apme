/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { Entity } from "@backstage/catalog-model";

function stripTrailingSlashes(value: string): string {
  let end = value.length;
  while (end > 0 && value[end - 1] === "/") {
    end -= 1;
  }
  return end === value.length ? value : value.slice(0, end);
}

/** Normalizes a clone URL for project lookup with the Gateway's scheme and port semantics. */
export function normalizeRepoUrl(repoUrl: string): string {
  const value = stripTrailingSlashes(repoUrl.trim());

  try {
    const url = new URL(value);
    if (url.host) {
      const path = stripTrailingSlashes(url.pathname).replace(/\.git$/, "");
      return `${url.protocol}//${url.host.toLowerCase()}${path}`;
    }
  } catch {
    // Preserve the existing shorthand handling for non-URL inputs.
  }
  return value.replace(/\.git$/, "");
}

/** Derives a default project name from org/repo in a clone URL. */
export function projectNameFromRepoUrl(repoUrl: string): string {
  const normalized = normalizeRepoUrl(repoUrl);
  const segments = normalized.split("/").filter(Boolean);
  if (segments.length >= 2) {
    return `${segments.at(-2)}/${segments.at(-1)}`;
  }
  return segments.at(-1) ?? "repository";
}

/** Normalizes a raw annotation value to a repository root URL. */
export function normalizeSourceLocation(
  sourceLocation: string,
  provider?: string,
): string | null {
  let value = sourceLocation.trim();
  if (value.startsWith("url:")) {
    value = value.slice(4).trim();
  }

  try {
    const url = new URL(value);
    const segments = url.pathname.split("/").filter(Boolean);
    const gitlabView = segments.indexOf("-", 2);
    const githubView =
      (provider ?? (url.hostname === "github.com" ? "github" : undefined)) ===
        "github" &&
      ["blob", "tree", "commit", "pull", "issues", "releases", "wiki"].includes(
        segments[2],
      );
    const repositoryPath = segments.slice(
      0,
      githubView ? 2 : gitlabView >= 0 ? gitlabView : undefined,
    );
    url.pathname = `/${repositoryPath.join("/")}`;
    return normalizeRepoUrl(url.href);
  } catch {
    if (value.includes("/")) {
      const [org, repo] = value.split("/");
      if (org && repo) {
        return normalizeRepoUrl(
          `https://github.com/${org}/${repo.split("/")[0]}`,
        );
      }
    }
    return null;
  }
}

/** Normalizes catalog annotations to a clone URL for project matching. */
export function normalizeRepoUrlFromEntity(entity: Entity): string | null {
  const annotations = entity.metadata.annotations ?? {};
  const projectSlug = annotations["github.com/project-slug"];
  const sourceLocation = annotations["backstage.io/source-location"];
  if (sourceLocation) {
    const provider = annotations["ansible.io/scm-provider"]?.toLowerCase();
    return normalizeSourceLocation(
      sourceLocation,
      provider || (projectSlug ? "github" : undefined),
    );
  }

  if (projectSlug) {
    return normalizeRepoUrl(`https://github.com/${projectSlug}`);
  }

  const scmHost = annotations["ansible.io/scm-host"];
  const scmOrg = annotations["ansible.io/scm-organization"];
  const scmRepo = annotations["ansible.io/scm-repository"];
  if (scmHost && scmOrg && scmRepo) {
    const host = scmHost.replace(/^https?:\/\//, "").replace(/\/$/, "");
    return normalizeRepoUrl(`https://${host}/${scmOrg}/${scmRepo}`);
  }

  return null;
}

/** Reads default branch from a git-repository catalog entity. */
export function defaultBranchFromEntity(entity: Entity): string {
  const spec = entity.spec as
    { repository_default_branch?: string } | undefined;
  return spec?.repository_default_branch ?? "main";
}

/** Stable key for mapping catalog entities to APME projects (repo URL + branch). */
export function projectLookupKey(repoUrl: string, branch = "main"): string {
  return `${normalizeRepoUrl(repoUrl)}#${branch}`;
}

/** Project lookup key from a catalog git-repository entity. */
export function projectLookupKeyFromEntity(entity: Entity): string | null {
  const repoUrl = normalizeRepoUrlFromEntity(entity);
  if (!repoUrl) {
    return null;
  }
  return projectLookupKey(repoUrl, defaultBranchFromEntity(entity));
}

/** SCM organization annotation used for bulk sync scope filtering. */
export function scmOrganizationFromEntity(entity: Entity): string | undefined {
  return entity.metadata.annotations?.["ansible.io/scm-organization"];
}
