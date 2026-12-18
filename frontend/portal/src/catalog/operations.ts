import type { CatalogClient } from "@backstage/catalog-client";
import type { Config } from "@backstage/config";
import type {
  AuthService,
  LoggerService,
  PermissionsService,
} from "@backstage/backend-plugin-api";
import { catalogEntityReadPermission } from "@backstage/plugin-catalog-common/alpha";
import { AuthorizeResult } from "@backstage/plugin-permission-common";
import { InputError, NotAllowedError, NotFoundError } from "@backstage/errors";
import type { PortalOperations } from "@ansible/portal-plugin-node";
import type { ManualGitRepositoryProvider } from "./providers/ManualGitRepositoryProvider";
import { apmeRepositoryDeregisterOperation } from "../common/operations";
import {
  apmeQualityScanOperation,
  type IApmeService,
  normalizeRepoUrlFromEntity,
  defaultBranchFromEntity,
  createProjectRequestFromEntity,
} from "../common/index";

import { registerOrResolveApmeProject } from "../common/registerOrResolveApmeProject";
import { resolveIntegrationScmToken } from "./resolveIntegrationScmToken";
import { assertUserScmReadAccess } from "./scmReadAccess";
import { isPublicGitHubRepository, parseGitRepoUrl } from "./branchLookup";
import type { RepositoryOperationAuthorizer } from "./projectOperationAuthorization";

export function registerApmeOperations(options: {
  operations: PortalOperations;
  rootConfig: Config;
  logger: LoggerService;
  authorizeRepositoryOperation: RepositoryOperationAuthorizer;
  catalogClient: CatalogClient;
  auth: AuthService;
  permissions: PermissionsService;
  apmeService: IApmeService;
  resolveScanVersion(projectId: string): Promise<string | undefined>;
  resolveEnableAi(): Promise<boolean>;
  manualProvider?: ManualGitRepositoryProvider;
}) {
  options.operations.register({
    pluginId: "apme",
    descriptor: apmeQualityScanOperation,
    async handler({ subject, input }, context) {
      const [decision] = await options.permissions.authorize(
        [
          {
            permission: catalogEntityReadPermission,
            resourceRef: subject.entityRef,
          },
        ],
        { credentials: context.credentials },
      );
      if (decision?.result !== AuthorizeResult.ALLOW) {
        throw new NotAllowedError("Repository access denied");
      }
      const { token } = await options.auth.getPluginRequestToken({
        onBehalfOf: context.credentials,
        targetPluginId: "catalog",
      });
      const entity = await options.catalogClient.getEntityByRef(
        subject.entityRef,
        { token },
      );
      if (!entity) throw new NotFoundError("Repository not found");
      if (
        entity.kind.toLowerCase() !== "component" ||
        entity.spec?.type !== "git-repository"
      ) {
        throw new InputError("Quality scan requires a Git repository");
      }
      const repoUrl = normalizeRepoUrlFromEntity(entity);
      if (options.manualProvider?.isTrackingStopped(entity)) {
        throw new NotFoundError("Repository is no longer tracked by Portal");
      }
      if (!repoUrl) throw new InputError("Repository has no source URL");
      const branch = defaultBranchFromEntity(entity);
      let project = await options.apmeService.getProjectByRepoUrl(
        repoUrl,
        branch,
      );
      if (!project) {
        if (
          entity.metadata.annotations?.["ansible.io/registration-method"] !==
          "manual"
        ) {
          throw new NotFoundError("Repository has no APME project yet");
        }
        await options.authorizeRepositoryOperation(
          repoUrl,
          branch,
          context.credentials,
          "register",
        );
        const request = createProjectRequestFromEntity(entity);
        if (!request) throw new InputError("Repository has no source URL");
        // Manual registration already checked access with the caller's
        // credential. The Gateway validates the branch when it clones.
        const { provider: scmProvider } = parseGitRepoUrl(
          repoUrl,
          options.rootConfig,
        );
        if (options.manualProvider?.isTrackingStopped(entity)) {
          throw new NotFoundError("Repository is no longer tracked by Portal");
        }
        project = await registerOrResolveApmeProject(options.apmeService, {
          ...request,
          scm_provider: scmProvider,
        });
      }
      const ansibleVersion = await options.resolveScanVersion(project.id);
      const enableAi = await options.resolveEnableAi();
      const manual =
        entity.metadata.annotations?.["ansible.io/registration-method"] ===
        "manual";
      let userScmToken: string | undefined;
      let publicAccess = false;
      if (manual && !project.has_scm_token) {
        const provided = input as
          | { scmToken?: unknown; token?: unknown; scm_token?: unknown }
          | undefined;
        userScmToken =
          typeof provided?.scmToken === "string"
            ? provided.scmToken
            : typeof provided?.token === "string"
              ? provided.token
              : typeof provided?.scm_token === "string"
                ? provided.scm_token
                : undefined;
        publicAccess =
          !userScmToken?.trim() && (await isPublicGitHubRepository(repoUrl));
        if (!publicAccess) {
          await assertUserScmReadAccess({
            rootConfig: options.rootConfig,
            logger: options.logger,
            repoUrl,
            token: userScmToken,
          });
        }
      }
      const integrationToken =
        project.has_scm_token || publicAccess
          ? undefined
          : await resolveIntegrationScmToken({
              rootConfig: options.rootConfig,
              logger: options.logger,
              repoUrl,
            });
      const scmToken = integrationToken ?? userScmToken;
      if (options.manualProvider?.isTrackingStopped(entity)) {
        throw new NotFoundError("Repository is no longer tracked by Portal");
      }
      return options.apmeService.triggerScan(project.id, {
        ansibleVersion,
        enableAi,
        ...(scmToken
          ? {
              scmToken,
              scmTokenRepoUrl: repoUrl,
              scmTokenFallback: Boolean(integrationToken),
            }
          : {}),
        userIdentity: { userEntityRef: context.userEntityRef },
      });
    },
  });
  if (options.manualProvider) {
    const provider = options.manualProvider;
    options.operations.register({
      pluginId: "apme",
      descriptor: apmeRepositoryDeregisterOperation,
      async handler({ subject }, context) {
        const [decision] = await options.permissions.authorize(
          [
            {
              permission: catalogEntityReadPermission,
              resourceRef: subject.entityRef,
            },
          ],
          { credentials: context.credentials },
        );
        if (decision?.result !== AuthorizeResult.ALLOW)
          throw new NotAllowedError("Repository access denied");
        const { token } = await options.auth.getPluginRequestToken({
          onBehalfOf: context.credentials,
          targetPluginId: "catalog",
        });
        const entity = await options.catalogClient.getEntityByRef(
          subject.entityRef,
          { token },
        );
        if (!entity) throw new NotFoundError("Repository not found");
        if (
          entity.kind.toLowerCase() !== "component" ||
          entity.spec?.type !== "git-repository" ||
          entity.metadata.annotations?.["ansible.io/registration-method"] !==
            "manual"
        ) {
          throw new InputError(
            "Only manually registered Git repositories can be deregistered",
          );
        }
        await provider.deregisterRepository(entity);
        // Deliberately no gateway project deletion or schedule mutation.
        return { entityRef: subject.entityRef, subjectRemoved: true };
      },
    });
  }
}
