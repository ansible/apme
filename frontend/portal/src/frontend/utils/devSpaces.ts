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

import { joinUrlFragment as joinDevSpacesFactoryUrl } from "@ansible/portal-extension-common";

/** OpenShift Dev Spaces factory URL (shared with scaffolder ansible action). */
export function generateDevSpacesUrl(
  devSpacesBaseUrl: string,
  sourceControl: string,
  repoOwner: string,
  repoName: string,
  branch?: string,
): string {
  const repoPath = branch
    ? `https://${sourceControl}/${repoOwner}/${repoName}/tree/${branch}`
    : `https://${sourceControl}/${repoOwner}/${repoName}`;
  return joinDevSpacesFactoryUrl(devSpacesBaseUrl, repoPath);
}

export function buildDevSpacesUrlFromRepoUrl(
  devSpacesBaseUrl: string,
  repoUrl: string,
  branch?: string,
): string | null {
  try {
    const value = repoUrl.trim().replace(/^url:/, "").trim();
    const url = new URL(
      /^https?:\/\//i.test(value) ? value : `https://${value}`,
    );
    const path = url.pathname.split("/").filter(Boolean);
    if (path.length < 2) return null;
    const repo = path.pop()!.replace(/\.git$/, "");
    return generateDevSpacesUrl(
      devSpacesBaseUrl,
      url.host,
      path.join("/"),
      repo,
      branch,
    );
  } catch {
    return null;
  }
}

export type BuildDevSpacesRemediationUrlOptions = {
  branch?: string | null;
  prUrl?: string | null;
};

/**
 * Dev Spaces factory URL for a remediation branch or pull request.
 * Prefers an explicit branch; otherwise uses the PR/MR URL directly.
 */
export function buildDevSpacesRemediationUrl(
  devSpacesBaseUrl: string,
  repoUrl: string,
  options: BuildDevSpacesRemediationUrlOptions = {},
): string | null {
  const branch = options.branch?.trim();
  if (branch) {
    return buildDevSpacesUrlFromRepoUrl(devSpacesBaseUrl, repoUrl, branch);
  }

  const prUrl = options.prUrl?.trim();
  if (prUrl) {
    return joinDevSpacesFactoryUrl(devSpacesBaseUrl, prUrl);
  }

  return null;
}
