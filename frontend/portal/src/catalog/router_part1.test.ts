/*
 * Copyright Red Hat
 */

import express from "express";
import request from "supertest";
import os from "os";
import path from "path";
import fs from "fs/promises";
import { lookup } from "node:dns/promises";
import { ConfigReader } from "@backstage/config";
import { InputError, NotAllowedError } from "@backstage/errors";
import { AuthorizeResult } from "@backstage/plugin-permission-common";
import { createRouter } from "./router";
import { ApmePortalSettingsStore } from "./apmePortalSettingsStore";

jest.mock("node:dns/promises", () => ({ lookup: jest.fn() }));

const mockDnsLookup = lookup as jest.MockedFunction<typeof lookup>;

describe("catalog-backend-module-apme router" + " (part 1)", () => {
  const mockApmeService = {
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

  const logger = {
    child: () => logger,
    info: jest.fn(),
    debug: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
  };

  const mockPermissions = {
    authorize: jest.fn().mockResolvedValue([{ result: AuthorizeResult.ALLOW }]),
    authorizeConditional: jest.fn().mockResolvedValue([]),
  };
  const mockHttpAuthCredentials = jest.fn().mockResolvedValue({});
  const userCredentials = {
    principal: { type: "user" as const, userEntityRef: "user:default/test" },
  };
  const authorizeProjectOperation = jest.fn();
  const authorizeRepositoryOperation = jest.fn();

  let app: express.Express;
  let settingsPath: string;
  let portalSettingsStore: ApmePortalSettingsStore;

  beforeEach(async () => {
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
    settingsPath = path.join(
      os.tmpdir(),
      `apme-portal-settings-${Date.now()}-${Math.random()}.json`,
    );
    portalSettingsStore = new ApmePortalSettingsStore(settingsPath);
    const router = await createRouter({
      apmeService: mockApmeService as never,
      logger: logger as never,
      httpAuth: {
        credentials: mockHttpAuthCredentials,
      } as never,
      rootConfig: new ConfigReader({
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
      }),
      portalSettingsStore,
      permissions: mockPermissions as never,
      authorizeProjectOperation,
      authorizeRepositoryOperation,
    });
    app = express().use(router);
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
  });

  afterEach(async () => {
    await fs.unlink(settingsPath).catch(() => undefined);
  });

  it.each([
    ["post", "/apme/projects/proj-1/operation"],
    ["post", "/apme/projects/proj-1/operation/approve"],
    ["get", "/apme/projects/proj-1/operation/events"],
    ["post", "/apme/projects/proj-1/submit"],
  ] as const)(
    "denies %s %s before credential resolution or gateway forwarding",
    async (method, route) => {
      authorizeProjectOperation.mockRejectedValue(
        new NotAllowedError("Entitlement denied"),
      );
      const clientRequest = request(app);
      const response = await clientRequest[method](route).send({
        scm_token: "untrusted-token",
        activity_id: "activity-1",
      });
      expect(response.status).toBe(403);
      expect(authorizeProjectOperation).toHaveBeenCalledWith(
        "proj-1",
        expect.anything(),
        method !== "get",
      );
      expect(mockApmeService.getProject).not.toHaveBeenCalled();
      expect(mockApmeService.submitRemediation).not.toHaveBeenCalled();
      expect(global.fetch).not.toHaveBeenCalled();
    },
  );

  it.each(["", "/submit"])(
    "rejects explicit clone and publishing credentials for an alternate Gateway (%s)",
    async (suffix) => {
      await portalSettingsStore.updateGlobalSettings({
        gatewayBaseUrl: "https://other-gateway.example.test",
      });
      (global.fetch as jest.Mock).mockReset();

      const response = await request(app)
        .post(`/apme/projects/proj-1/operation${suffix}`)
        .set("X-SCM-Token", "explicit-token")
        .send(suffix ? { activity_id: "scan-1" } : { action: "check" });

      expect(response.status).toBe(403);
      expect(response.body.error).toMatch(/Gateway URL configured/);
      expect(global.fetch).not.toHaveBeenCalled();
    },
  );

  it.each([
    [undefined, "http://localhost:8080"],
    [
      "https://other-gateway.example.test",
      "https://other-gateway.example.test",
    ],
  ])(
    "makes the integration publish token optional at %s",
    async (override, gateway) => {
      if (override) {
        await portalSettingsStore.updateGlobalSettings({
          gatewayBaseUrl: override,
        });
      }
      const fetchMock = jest.mocked(global.fetch);
      fetchMock.mockReset();
      fetchMock.mockResolvedValueOnce(
        new Response(JSON.stringify({ branch_name: "apme/test" })),
      );
      await request(app)
        .post("/apme/projects/proj-1/operation/submit")
        .send({ activity_id: "scan-1" })
        .expect(200);
      const [url, init] = fetchMock.mock.calls[0];
      expect(url).toBe(`${gateway}/api/v1/projects/proj-1/operation/submit`);
      expect(JSON.parse(String(init?.body))).toEqual({
        activity_id: "scan-1",
        ...(override ? {} : { scm_token: "test-token" }),
      });
      if (override) {
        expect(init?.headers).not.toHaveProperty("X-SCM-Token");
      } else {
        expect(init?.headers).toHaveProperty("X-SCM-Token", "test-token");
        expect(init?.redirect).toBe("error");
      }
    },
  );

  it.each([
    "/apme/settings",
    "/apme/settings/galaxy-servers",
    "/apme/ai/config",
    "/apme/ai/engines",
  ])(
    "returns 403 on GET %s when view permission is DENY",
    async (route: string) => {
      mockPermissions.authorize.mockResolvedValueOnce([
        { result: AuthorizeResult.DENY },
      ]);

      const response = await request(app).get(route);

      expect(response.status).toBe(403);
      expect(response.body.error).toContain(
        "ansible.settings.view permission required for capability apme",
      );
    },
  );

  it("authorizes shared graph access before contacting the Gateway", async () => {
    authorizeProjectOperation.mockRejectedValueOnce(
      new NotAllowedError("Denied"),
    );
    (global.fetch as jest.Mock).mockReset();
    const response = await request(app).get(
      "/apme/shared/projects/proj-1/graph",
    );
    expect(response.status).toBe(403);
    expect(authorizeProjectOperation).toHaveBeenCalledWith(
      "proj-1",
      userCredentials,
      false,
    );
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("preserves certificate policy when updating a Galaxy server", async () => {
    mockApmeService.updateGalaxyServer.mockResolvedValue({
      id: 1,
      name: "hub",
      validate_certs: null,
    });
    const response = await request(app)
      .patch("/apme/settings/galaxy-servers/1")
      .send({ validate_certs: null });
    expect(response.status).toBe(200);
    expect(mockApmeService.updateGalaxyServer).toHaveBeenCalledWith(1, {
      validate_certs: null,
    });
  });

  it("rejects an invalid certificate policy rather than silently dropping it", async () => {
    const response = await request(app)
      .patch("/apme/settings/galaxy-servers/1")
      .send({ validate_certs: "false" });
    expect(response.status).toBe(400);
    expect(mockApmeService.updateGalaxyServer).not.toHaveBeenCalled();
  });

  it("rejects activity outside the authorized project", async () => {
    (global.fetch as jest.Mock).mockReset().mockResolvedValue({
      ok: true,
      json: async () => ({ project_id: "other-project", scan_id: "scan" }),
    });
    const response = await request(app).get(
      "/apme/shared/projects/proj-1/activity/scan",
    );
    expect(response.status).toBe(404);
    expect(response.body).not.toHaveProperty("scan_id");
    expect(authorizeProjectOperation).toHaveBeenCalledWith(
      "proj-1",
      userCredentials,
      false,
    );
  });

  it("preserves pagination and totals for authorized shared activity", async () => {
    const page = {
      items: [{ scan_id: "scan-3", project_id: "proj-1" }],
      total: 12,
      limit: 1,
      offset: 2,
    };
    const gatewayFetch = global.fetch as jest.Mock;
    gatewayFetch.mockReset().mockResolvedValue(Response.json(page));

    const response = await request(app).get(
      "/apme/shared/projects/proj-1/activity?limit=1&offset=2",
    );

    expect(response.status).toBe(200);
    expect(response.body).toEqual(page);
    expect(authorizeProjectOperation).toHaveBeenCalledWith(
      "proj-1",
      userCredentials,
      false,
    );
    expect(gatewayFetch).toHaveBeenCalledWith(
      "http://localhost:8080/api/v1/projects/proj-1/activity?limit=1&offset=2",
      expect.objectContaining({ signal: expect.any(AbortSignal) }),
    );
  });
});
