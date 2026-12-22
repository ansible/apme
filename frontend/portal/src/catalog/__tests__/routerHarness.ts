/*
 * Copyright Red Hat
 */

import express from "express";
import os from "os";
import path from "path";
import fs from "fs/promises";
import { lookup } from "node:dns/promises";
import { ConfigReader } from "@backstage/config";
import { InputError, NotAllowedError } from "@backstage/errors";
import { AuthorizeResult } from "@backstage/plugin-permission-common";
import { ScmClientFactory } from "@ansible/portal-plugin-node";
import { createRouter } from "../router";
import { ApmePortalSettingsStore } from "../apmePortalSettingsStore";

export const mockDnsLookup = lookup as jest.MockedFunction<typeof lookup>;

export const mockApmeService = {
  getHealth: jest.fn(),
  getProjects: jest.fn(),
  getProject: jest.fn(),
  getProjectByRepoUrl: jest.fn(),
  getViolations: jest.fn(),
  getProjectDependencies: jest.fn(),
  getRules: jest.fn(),
  updateRuleConfig: jest.fn(),
  deleteRuleConfig: jest.fn(),
  createSuppression: jest.fn(),
  deleteSuppression: jest.fn(),
  getSuppressions: jest.fn(),
  triggerScan: jest.fn(),
  createProject: jest.fn(),
  deleteProject: jest.fn(),
  getActivity: jest.fn(),
  getActivityDetail: jest.fn(),
  getOperationState: jest.fn(),
  triggerRemediate: jest.fn(),
  approveProposals: jest.fn(),
  submitRemediation: jest.fn(),
  createPullRequest: jest.fn(),
  getAiModels: jest.fn(),
  getAiConfig: jest.fn(),
  updateAiConfig: jest.fn(),
  getAiProviders: jest.fn(),
  getAiEngines: jest.fn(),
  configureAiProvider: jest.fn(),
  deleteAiProvider: jest.fn(),
  listGalaxyServers: jest.fn(),
  createGalaxyServer: jest.fn(),
  updateGalaxyServer: jest.fn(),
  deleteGalaxyServer: jest.fn(),
};

export const logger = {
  child: () => logger,
  info: jest.fn(),
  debug: jest.fn(),
  warn: jest.fn(),
  error: jest.fn(),
};

export const mockPermissions = {
  authorize: jest.fn().mockResolvedValue([{ result: AuthorizeResult.ALLOW }]),
  authorizeConditional: jest.fn().mockResolvedValue([]),
};

export const mockHttpAuthCredentials = jest.fn().mockResolvedValue({});
export const userCredentials = {
  principal: { type: "user" as const, userEntityRef: "user:default/test" },
};
export const authorizeProjectOperation = jest.fn();
export const authorizeRepositoryOperation = jest.fn();
export const repositoryExists = jest.fn();
export const createScmClient = jest.fn();

const MockScmClientFactory = ScmClientFactory as jest.MockedClass<
  typeof ScmClientFactory
>;
const ActualPortalPluginNode = jest.requireActual<
  typeof import("@ansible/portal-plugin-node")
>("@ansible/portal-plugin-node");

export interface RouterHarness {
  app: express.Express;
  settingsPath: string;
  portalSettingsStore: ApmePortalSettingsStore;
}

export async function setupRouterHarness(): Promise<RouterHarness> {
  jest.resetAllMocks();
  mockHttpAuthCredentials.mockResolvedValue(userCredentials);
  mockDnsLookup.mockResolvedValue([
    { address: "93.184.216.34", family: 4 },
  ] as never);
  mockPermissions.authorize.mockResolvedValue([
    { result: AuthorizeResult.ALLOW },
  ]);
  mockPermissions.authorizeConditional.mockResolvedValue([]);
  authorizeProjectOperation
    .mockReset()
    .mockImplementation((projectId) => mockApmeService.getProject(projectId));
  authorizeRepositoryOperation.mockReset().mockResolvedValue(undefined);
  const rootConfig = new ConfigReader({
    ansible: { apme: { enabled: true, baseUrl: "http://localhost:8080" } },
    integrations: {
      github: [{ host: "github.com", token: "test-token" }],
      gitlab: [
        {
          host: "gitlab.example.com",
          apiBaseUrl: "https://gitlab.example.com/api/v4",
          token: "gitlab-test-token",
        },
      ],
    },
  });
  repositoryExists.mockResolvedValue(true);
  createScmClient.mockResolvedValue({ repositoryExists });
  MockScmClientFactory.mockImplementation(() => {
    const integrationFactory = new ActualPortalPluginNode.ScmClientFactory({
      rootConfig,
      logger: logger as never,
    });
    return {
      integrations: integrationFactory.integrations,
      githubCredentialsProvider: integrationFactory.githubCredentialsProvider,
      createClient: createScmClient,
    } as never;
  });
  mockApmeService.getProject.mockResolvedValue({
    id: "proj-1",
    name: "terrible-playbook",
    repo_url: "https://github.com/acme/terrible-playbook",
    branch: "main",
  });
  global.fetch = jest
    .fn()
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({ default_branch: "main" }),
    })
    .mockResolvedValueOnce({ ok: true }) as jest.Mock;
  const settingsPath = path.join(
    os.tmpdir(),
    `apme-portal-settings-${Date.now()}-${Math.random()}.json`,
  );
  const portalSettingsStore = new ApmePortalSettingsStore(settingsPath);
  const router = await createRouter({
    apmeService: mockApmeService as never,
    logger: logger as never,
    httpAuth: {
      credentials: mockHttpAuthCredentials,
    } as never,
    rootConfig,
    portalSettingsStore,
    permissions: mockPermissions as never,
    authorizeProjectOperation,
    authorizeRepositoryOperation,
  });
  const app = express().use(router);
  app.use(
    (
      err: unknown,
      _req: express.Request,
      res: express.Response,
      next: express.NextFunction,
    ) => {
      if (err instanceof InputError) {
        res.status(400).json({ error: err.message });
        return;
      }
      if (err instanceof NotAllowedError) {
        res.status(403).json({ error: err.message });
        return;
      }
      next(err);
    },
  );
  return { app, settingsPath, portalSettingsStore };
}

export async function teardownRouterHarness(
  settingsPath: string,
): Promise<void> {
  await fs.unlink(settingsPath).catch(() => undefined);
}
