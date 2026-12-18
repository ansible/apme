import { mockServices } from "@backstage/backend-test-utils";
import { ConfigReader } from "@backstage/config";
import type { CatalogClient } from "@backstage/catalog-client";
import { AuthorizeResult } from "@backstage/plugin-permission-common";
import type { IApmeService } from "../common/index";
import { PortalOperations } from "@ansible/portal-plugin-node";
import { registerApmeOperations } from "./operations";
import { isPublicGitHubRepository, validateRepoBranch } from "./branchLookup";
import { assertUserScmReadAccess } from "./scmReadAccess";

jest.mock("./branchLookup", () => ({
  ...jest.requireActual("./branchLookup"),
  validateRepoBranch: jest.fn(),
  isPublicGitHubRepository: jest.fn(),
}));
jest.mock("./scmReadAccess", () => ({
  assertUserScmReadAccess: jest.fn(),
}));
import { ManualGitRepositoryProvider } from "./providers/ManualGitRepositoryProvider";
import type { EntityProviderConnection } from "@backstage/plugin-catalog-node";

describe("APME scan operation", () => {
  const getEntityByRef = jest.fn();
  const getProjectByRepoUrl = jest.fn();
  const getProjects = jest.fn();
  const createProject = jest.fn();
  const authorizeRepositoryOperation = jest.fn();
  const triggerScan = jest.fn();
  const applyMutation = jest.fn();
  const deleteProject = jest.fn();
  let manualProvider: ManualGitRepositoryProvider;
  const permissions = mockServices.permissions.mock();
  const entitlements = { check: jest.fn() };
  const registry = (rootConfig = new ConfigReader({})) => {
    const operations = new PortalOperations(
      mockServices.logger.mock(),
      { resolve: async () => "acme" },
      entitlements,
    );
    registerApmeOperations({
      manualProvider,
      operations,
      rootConfig,
      permissions,
      logger: mockServices.logger.mock(),
      authorizeRepositoryOperation,
      auth: mockServices.auth(),
      catalogClient: { getEntityByRef } as unknown as CatalogClient,
      apmeService: {
        getProjectByRepoUrl,
        getProjects,
        createProject,
        triggerScan,
        deleteProject,
      } as unknown as IApmeService,
      resolveScanVersion: async () => "2.16",
      resolveEnableAi: async () => false,
    });
    return operations;
  };
  const context = {
    credentials: {
      $$type: "@backstage/BackstageCredentials" as const,
      principal: { type: "user", userEntityRef: "user:acme/alice" },
    },
    userId: "alice",
    userEntityRef: "user:acme/alice",
    organizationId: "acme",
  };
  const subject = { entityRef: "component:acme/repo" };
  const entity = {
    apiVersion: "backstage.io/v1alpha1",
    kind: "Component",
    metadata: {
      name: "repo",
      namespace: "acme",
      annotations: {
        "backstage.io/source-location": "url:https://github.com/acme/repo",
      },
    },
    spec: { type: "git-repository", repository_default_branch: "main" },
  };
  beforeEach(async () => {
    jest.clearAllMocks();
    entitlements.check.mockResolvedValue({
      allowed: true,
      organizationId: "acme",
    });
    manualProvider = new ManualGitRepositoryProvider();
    await manualProvider.connect({
      applyMutation,
    } as unknown as EntityProviderConnection);
    permissions.authorize.mockResolvedValue([
      { result: AuthorizeResult.ALLOW },
    ]);
    getEntityByRef.mockResolvedValue(entity);
    jest.mocked(isPublicGitHubRepository).mockReset().mockResolvedValue(false);
    authorizeRepositoryOperation.mockReset().mockResolvedValue(undefined);
    jest
      .mocked(assertUserScmReadAccess)
      .mockReset()
      .mockResolvedValue(undefined);
    getProjects.mockResolvedValue([]);
    createProject.mockResolvedValue({ id: "new-project" });
    getProjectByRepoUrl.mockResolvedValue({ id: "trusted-project" });
    triggerScan.mockResolvedValue({
      projectId: "trusted-project",
      scanId: "scan-1",
      status: "pending",
    });
  });
  const manualEntity = {
    ...entity,
    metadata: {
      ...entity.metadata,
      annotations: {
        ...entity.metadata.annotations,
        "ansible.io/registration-method": "manual",
      },
    },
  };
  it("deregisters only the Portal provider entry and preserves gateway data", async () => {
    getEntityByRef.mockResolvedValue(manualEntity);
    await expect(
      registry().execute(
        "apme.repository.deregister",
        { subject },
        context,
        permissions,
      ),
    ).resolves.toEqual({ entityRef: subject.entityRef, subjectRemoved: true });
    expect(applyMutation).toHaveBeenCalledWith({
      type: "delta",
      added: [],
      removed: [
        { entity: manualEntity, locationKey: "ManualGitRepositoryProvider" },
      ],
    });
    expect(deleteProject).not.toHaveBeenCalled();
    expect(triggerScan).not.toHaveBeenCalled();
  });
  it("requires deregistration permission before catalog lookup", async () => {
    permissions.authorize.mockResolvedValue([{ result: AuthorizeResult.DENY }]);
    await expect(
      registry().execute(
        "apme.repository.deregister",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow();
    expect(getEntityByRef).not.toHaveBeenCalled();
    expect(applyMutation).not.toHaveBeenCalled();
  });
  it("rejects crawler-owned registration and allows authorized manual entries in any namespace", async () => {
    await expect(
      registry().execute(
        "apme.repository.deregister",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("manually");
    getEntityByRef.mockResolvedValue({
      ...manualEntity,
      metadata: { ...manualEntity.metadata, namespace: "default" },
    });
    await expect(
      registry().execute(
        "apme.repository.deregister",
        { subject },
        context,
        permissions,
      ),
    ).resolves.toEqual({ entityRef: subject.entityRef, subjectRemoved: true });
    expect(applyMutation).toHaveBeenCalled();
  });
  it("rejects scan requests against stale catalog data after removal", async () => {
    getEntityByRef.mockResolvedValue(manualEntity);
    const operations = registry();
    await operations.execute(
      "apme.repository.deregister",
      { subject },
      context,
      permissions,
    );
    await expect(
      operations.execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("no longer tracked");
    expect(triggerScan).not.toHaveBeenCalled();
  });
  it("resolves the project from authoritative catalog data and forwards identity", async () => {
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).resolves.toEqual({
      projectId: "trusted-project",
      scanId: "scan-1",
      status: "pending",
    });
    expect(getProjectByRepoUrl).toHaveBeenCalledWith(
      "https://github.com/acme/repo",
      "main",
    );
    expect(triggerScan).toHaveBeenCalledWith("trusted-project", {
      ansibleVersion: "2.16",
      enableAi: false,
      userIdentity: { userEntityRef: "user:acme/alice" },
    });
  });

  it.each([true, false])(
    "uses the integration fallback only when the project has no stored credential (has_scm_token=%s)",
    async (hasStoredToken) => {
      getProjectByRepoUrl.mockResolvedValue({
        id: "trusted-project",
        has_scm_token: hasStoredToken,
      });
      const operations = registry(
        new ConfigReader({
          integrations: {
            github: [{ host: "github.com", token: "integration-token" }],
          },
        }),
      );
      await operations.execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      );
      expect(triggerScan).toHaveBeenCalledWith("trusted-project", {
        ansibleVersion: "2.16",
        enableAi: false,
        userIdentity: { userEntityRef: "user:acme/alice" },
        ...(hasStoredToken
          ? {}
          : {
              scmToken: "integration-token",
              scmTokenRepoUrl: "https://github.com/acme/repo",
              scmTokenFallback: true,
            }),
      });
    },
  );
  it.each(["scmToken", "token"] as const)(
    "verifies caller SCM read access before scanning a manually registered repository with integration credentials (%s)",
    async (field) => {
      getEntityByRef.mockResolvedValue(manualEntity);
      getProjectByRepoUrl.mockResolvedValue({
        id: "trusted-project",
        has_scm_token: false,
      });
      const operations = registry(
        new ConfigReader({
          integrations: {
            github: [{ host: "github.com", token: "integration-token" }],
          },
        }),
      );
      await operations.execute(
        "apme.quality.scan",
        { subject, input: { [field]: "user-scm-token" } },
        context,
        permissions,
      );
      expect(assertUserScmReadAccess).toHaveBeenCalledWith(
        expect.objectContaining({
          repoUrl: "https://github.com/acme/repo",
          token: "user-scm-token",
        }),
      );
      expect(triggerScan).toHaveBeenCalledWith("trusted-project", {
        ansibleVersion: "2.16",
        enableAi: false,
        userIdentity: { userEntityRef: "user:acme/alice" },
        scmToken: "integration-token",
        scmTokenRepoUrl: "https://github.com/acme/repo",
        scmTokenFallback: true,
      });
    },
  );

  it("starts a scan for a publicly readable manual repository without caller or integration credentials", async () => {
    getEntityByRef.mockResolvedValue(manualEntity);
    getProjectByRepoUrl.mockResolvedValue({
      id: "trusted-project",
      has_scm_token: false,
    });
    jest.mocked(isPublicGitHubRepository).mockResolvedValue(true);
    await registry().execute(
      "apme.quality.scan",
      { subject },
      context,
      permissions,
    );
    expect(isPublicGitHubRepository).toHaveBeenCalledWith(
      "https://github.com/acme/repo",
    );
    expect(assertUserScmReadAccess).not.toHaveBeenCalled();
    expect(triggerScan).toHaveBeenCalledWith("trusted-project", {
      ansibleVersion: "2.16",
      enableAi: false,
      userIdentity: { userEntityRef: "user:acme/alice" },
    });
  });

  it("denies scanning a manually registered repository when SCM read access is denied", async () => {
    getEntityByRef.mockResolvedValue(manualEntity);
    getProjectByRepoUrl.mockResolvedValue({
      id: "trusted-project",
      has_scm_token: false,
    });
    jest
      .mocked(assertUserScmReadAccess)
      .mockRejectedValueOnce(new Error("denied"));
    const operations = registry(
      new ConfigReader({
        integrations: {
          github: [{ host: "github.com", token: "integration-token" }],
        },
      }),
    );
    await expect(
      operations.execute(
        "apme.quality.scan",
        { subject, input: { scmToken: "user-scm-token" } },
        context,
        permissions,
      ),
    ).rejects.toThrow("denied");
    expect(triggerScan).not.toHaveBeenCalled();
  });

  it("provisions a verified .git/ registration without repeating Portal branch validation", async () => {
    getEntityByRef.mockResolvedValue({
      ...manualEntity,
      metadata: {
        ...manualEntity.metadata,
        annotations: {
          ...manualEntity.metadata.annotations,
          "backstage.io/source-location":
            "url:https://github.com/acme/repo.git/",
        },
      },
    });
    getProjectByRepoUrl.mockResolvedValue(null);
    await registry().execute(
      "apme.quality.scan",
      { subject },
      context,
      permissions,
    );

    expect(authorizeRepositoryOperation).toHaveBeenCalledWith(
      "https://github.com/acme/repo",
      "main",
      context.credentials,
      "register",
    );
    expect(createProject).toHaveBeenCalledWith({
      name: "repo",
      repo_url: "https://github.com/acme/repo",
      branch: "main",
      scm_provider: "github",
    });
    expect(validateRepoBranch).not.toHaveBeenCalled();
    expect(triggerScan).toHaveBeenCalledWith("new-project", {
      ansibleVersion: "2.16",
      enableAi: false,
      userIdentity: { userEntityRef: "user:acme/alice" },
    });
  });

  it("does not provision when the scanner lacks registration permission", async () => {
    getEntityByRef.mockResolvedValue(manualEntity);
    getProjectByRepoUrl.mockResolvedValue(null);
    authorizeRepositoryOperation.mockRejectedValue(
      new Error("registration denied"),
    );
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("registration denied");
    expect(createProject).not.toHaveBeenCalled();
    expect(triggerScan).not.toHaveBeenCalled();
  });

  it("denies scanning without a server-side entitlement before catalog or gateway access", async () => {
    entitlements.check.mockResolvedValue({
      allowed: false,
      organizationId: "acme",
    });
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("entitlement denied");
    expect(getEntityByRef).not.toHaveBeenCalled();
    expect(triggerScan).not.toHaveBeenCalled();
  });
  it("does not require a scanning entitlement to remove a manual registration", async () => {
    entitlements.check.mockResolvedValue({ allowed: false });
    getEntityByRef.mockResolvedValue(manualEntity);
    await registry().execute(
      "apme.repository.deregister",
      { subject },
      context,
      permissions,
    );
    expect(entitlements.check).not.toHaveBeenCalled();
    expect(applyMutation).toHaveBeenCalled();
  });
  it("rejects caller-provided project IDs", async () => {
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject, input: { projectId: "someone-elses-project" } },
        context,
        permissions,
      ),
    ).rejects.toThrow("schema");
    expect(triggerScan).not.toHaveBeenCalled();
  });
  it("rejects a subject the user cannot read", async () => {
    permissions.authorize
      .mockResolvedValueOnce([{ result: AuthorizeResult.ALLOW }])
      .mockResolvedValueOnce([{ result: AuthorizeResult.DENY }]);
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("access denied");
    expect(getEntityByRef).not.toHaveBeenCalled();
    expect(triggerScan).not.toHaveBeenCalled();
  });
  it("scans a shared default-namespace repository without assigning an AAP owner", async () => {
    getEntityByRef.mockResolvedValue({
      ...entity,
      metadata: { ...entity.metadata, namespace: "default" },
    });
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject: { entityRef: "component:default/repo" } },
        context,
        permissions,
      ),
    ).resolves.toEqual({
      projectId: "trusted-project",
      scanId: "scan-1",
      status: "pending",
    });
    expect(triggerScan).toHaveBeenCalledTimes(1);
  });
  it("rejects unsupported entities and missing APME projects", async () => {
    getEntityByRef.mockResolvedValue({
      ...entity,
      spec: { type: "collection" },
    });
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("Git repository");
    getEntityByRef.mockResolvedValue(entity);
    getProjectByRepoUrl.mockResolvedValue(null);
    await expect(
      registry().execute(
        "apme.quality.scan",
        { subject },
        context,
        permissions,
      ),
    ).rejects.toThrow("no APME project");
    expect(triggerScan).not.toHaveBeenCalled();
  });
});
