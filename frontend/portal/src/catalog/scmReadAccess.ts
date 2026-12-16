/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 */

import type { LoggerService } from "@backstage/backend-plugin-api";
import type { Config } from "@backstage/config";
import { NotAllowedError } from "@backstage/errors";
import { ScmClientFactory } from "@ansible/portal-plugin-node";
import { parseGitRepoUrl } from "./branchLookup";

/**
 * Verifies that a caller-supplied SCM credential can read the repository.
 * The credential is used only for this check and is never logged.
 */
export async function assertUserScmReadAccess(options: {
  rootConfig: Config;
  logger: LoggerService;
  repoUrl: string;
  token?: string;
}): Promise<void> {
  const token = options.token?.trim();
  if (!token) {
    throw new NotAllowedError(
      "SCM read access is required to scan this repository",
    );
  }

  let coordinates: ReturnType<typeof parseGitRepoUrl>;
  try {
    coordinates = parseGitRepoUrl(options.repoUrl, options.rootConfig);
  } catch {
    throw new NotAllowedError(
      "SCM read access could not be verified for this repository",
    );
  }

  const accessible = await (async () => {
    try {
      const client = await new ScmClientFactory({
        rootConfig: options.rootConfig,
        logger: options.logger,
      }).createClient({
        scmProvider: coordinates.provider,
        host: coordinates.host,
        organization: coordinates.owner,
        repository: coordinates.repo,
        token,
      });
      return await client.repositoryExists(coordinates.owner, coordinates.repo);
    } catch {
      return false;
    }
  })();

  if (!accessible) {
    options.logger.debug(
      `SCM read access denied for ${coordinates.host}/${coordinates.owner}/${coordinates.repo}`,
    );
    throw new NotAllowedError(
      "Current user cannot read this repository in SCM",
    );
  }
}
