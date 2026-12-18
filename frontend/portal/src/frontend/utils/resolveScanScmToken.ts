/* Copyright Red Hat. Licensed under the Apache License, Version 2.0. */
import type { Entity } from "@backstage/catalog-model";
import type { ScmAuthApi } from "@backstage/integration-react";
import {
  defaultBranchFromEntity,
  normalizeRepoUrlFromEntity,
} from "../../common/repositoryIdentity";
import type { ApmeApi } from "../api/ApmeApi";
import { isManuallyRegisteredRepository } from "./isGitRepositoryEntity";

export async function resolveScanScmToken(
  entity: Entity,
  apmeApi: Pick<ApmeApi, "getProjectByRepoUrl">,
  scmAuthApi?: Pick<ScmAuthApi, "getCredentials">,
): Promise<string | undefined> {
  if (!isManuallyRegisteredRepository(entity)) return undefined;

  const repoUrl = normalizeRepoUrlFromEntity(entity);
  if (!repoUrl) throw new Error("Repository has no source URL");
  return resolveRepositoryScanScmToken(
    repoUrl,
    defaultBranchFromEntity(entity),
    apmeApi,
    scmAuthApi,
  );
}

export async function resolveRepositoryScanScmToken(
  repoUrl: string,
  branch: string,
  apmeApi: Pick<ApmeApi, "getProjectByRepoUrl">,
  scmAuthApi?: Pick<ScmAuthApi, "getCredentials">,
): Promise<string | undefined> {
  // A registered project without a stored token or public access requires a
  // caller-provided token. Unknown cases — failed lookups and project-less
  // repositories (typically a first scan) — defer to the backend, which
  // enforces its own SCM access and public-access checks on the request.
  let requiresCallerToken = false;
  try {
    const project = await apmeApi.getProjectByRepoUrl(repoUrl, branch, {
      checkPublicAccess: true,
    });
    if (
      project?.has_scm_token === true ||
      project?.public_scm_access === true
    ) {
      return undefined;
    }
    requiresCallerToken = project != null;
  } catch {
    // Failed lookups defer the access decision to the backend.
  }

  if (scmAuthApi) {
    const credentials = await scmAuthApi.getCredentials({ url: repoUrl });
    const token = credentials.token?.trim();
    if (token) return token;
    if (requiresCallerToken) {
      throw new Error("SCM read access is required to scan this repository");
    }
  } else if (requiresCallerToken) {
    throw new Error("SCM authentication is unavailable for this repository");
  }

  // The operation still enforces caller SCM access when it uses an integration fallback.
  return undefined;
}
