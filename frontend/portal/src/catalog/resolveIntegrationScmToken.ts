/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 */

import type { LoggerService } from "@backstage/backend-plugin-api";
import type { Config } from "@backstage/config";
import { ScmIntegrations } from "@backstage/integration";
import {
  ScmClientFactory,
  resolveGithubToken,
} from "@ansible/portal-plugin-node";
import { parseGitRepoUrl } from "./branchLookup";

/**
 * Resolves a request-scoped token for the project’s configured SCM host.
 * Uses a GitHub App or an integration token scoped to that host.
 * Returns undefined when no credentials can be resolved (gateway may still
 * use APME_SCM_TOKEN).
 */
export async function resolveIntegrationScmToken(options: {
  rootConfig: Config;
  logger: LoggerService;
  repoUrl: string;
  purpose?: "clone" | "publish";
}): Promise<string | undefined> {
  const { rootConfig, logger, repoUrl } = options;
  let parsed;
  try {
    parsed = parseGitRepoUrl(repoUrl, rootConfig);
  } catch {
    logger.debug("Repository URL has no matching SCM integration");
    return undefined;
  }

  if (parsed.provider === "gitlab") {
    // Keep existing publishing credentials separate from clone fallback.
    if (options.purpose === "publish") return undefined;
    return (
      ScmIntegrations.fromConfig(rootConfig)
        .gitlab.byHost(parsed.host)
        ?.config.token?.trim() || undefined
    );
  }

  try {
    const scmFactory = new ScmClientFactory({ rootConfig, logger });
    const resolved = await resolveGithubToken({
      integrations: scmFactory.integrations,
      credentialsProvider: scmFactory.githubCredentialsProvider,
      logger,
      host: parsed.host,
      organization: parsed.owner,
      repository: parsed.repo,
    });
    return resolved.token?.trim() || undefined;
  } catch {
    logger.debug("Unable to resolve GitHub integration credentials");
    return undefined;
  }
}
