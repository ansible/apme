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

describe("catalog-backend-module-apme router" + " (part 5)", () => {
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

  it("authorizes repository visibility before branch-check network access", async () => {
    authorizeRepositoryOperation.mockRejectedValueOnce(
      new NotAllowedError("Repository access denied"),
    );
    (global.fetch as jest.Mock).mockReset();
    const response = await request(app).get(
      "/apme/repos/branch-check?repo_url=https%3A%2F%2Fgithub.com%2Facme%2Frepo&branch=main",
    );
    expect(response.status).toBe(403);
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("requires repository registration permission before creating a project", async () => {
    authorizeRepositoryOperation.mockRejectedValueOnce(
      new NotAllowedError("Registration denied"),
    );
    (global.fetch as jest.Mock).mockReset();
    const response = await request(app).post("/apme/projects").send({
      name: "repo",
      repo_url: "https://github.com/acme/repo",
      branch: "main",
    });
    expect(response.status).toBe(403);
    expect(authorizeRepositoryOperation).toHaveBeenCalledWith(
      "https://github.com/acme/repo",
      "main",
      userCredentials,
      "register",
    );
    expect(global.fetch).not.toHaveBeenCalled();
    expect(mockApmeService.createProject).not.toHaveBeenCalled();
  });

  it("does not return activity detail without a project authorization subject", async () => {
    mockApmeService.getActivityDetail.mockResolvedValueOnce({
      scan_id: "unknown",
      violations: [],
      proposals: [],
    });
    const response = await request(app).get("/apme/activity/unknown");
    expect(response.status).toBe(404);
    expect(response.body).toEqual({ error: "Activity not found" });
  });

  // US-016: AI provider CRUD routes
  it("returns normalised AI providers list", async () => {
    mockApmeService.getAiProviders.mockResolvedValueOnce([
      { id: "my-openrouter", engine: "openrouter", models: { "gpt-4o": {} } },
    ]);

    const response = await request(app).get("/apme/ai/providers");

    expect(response.status).toBe(200);
    expect(mockApmeService.getAiProviders).toHaveBeenCalled();
    expect(response.body).toEqual([
      { id: "my-openrouter", engine: "openrouter", models: ["gpt-4o"] },
    ]);
  });

  it("proxies configureAiProvider with apiKey + secretStore file (Abbenay ≥ v2026.8.6)", async () => {
    mockApmeService.configureAiProvider.mockResolvedValueOnce({ ok: true });

    const response = await request(app)
      .post("/apme/ai/provider/my-openrouter/configure")
      .send({
        engine: "openrouter",
        apiKey: "sk-xxx",
        secretStore: "file",
        secretName: "OPENROUTER_API_KEY",
      });

    expect(response.status).toBe(200);
    expect(mockApmeService.configureAiProvider).toHaveBeenCalledWith(
      "my-openrouter",
      {
        engine: "openrouter",
        apiKey: "sk-xxx",
        secretStore: "file",
        secretName: "OPENROUTER_API_KEY",
      },
    );
  });

  it("proxies configureAiProvider envVarName body through (deploy-time secrets)", async () => {
    mockApmeService.configureAiProvider.mockResolvedValueOnce({ ok: true });

    const response = await request(app)
      .post("/apme/ai/provider/my-openrouter/configure")
      .send({
        engine: "openrouter",
        envVarName: "OPENROUTER_API_KEY",
      });

    expect(response.status).toBe(200);
    expect(mockApmeService.configureAiProvider).toHaveBeenCalledWith(
      "my-openrouter",
      {
        engine: "openrouter",
        envVarName: "OPENROUTER_API_KEY",
      },
    );
  });

  it("rejects unsafe AI provider ids on configure", async () => {
    const response = await request(app)
      .post("/apme/ai/provider/bad;id/configure")
      .send({ engine: "openrouter", envVarName: "OPENROUTER_API_KEY" });

    expect(response.status).toBe(400);
    expect(mockApmeService.configureAiProvider).not.toHaveBeenCalled();
  });

  it("deletes an AI provider and returns 204", async () => {
    mockApmeService.deleteAiProvider.mockResolvedValueOnce(undefined);

    const response = await request(app).delete(
      "/apme/ai/provider/my-openrouter",
    );

    expect(response.status).toBe(204);
    expect(mockApmeService.deleteAiProvider).toHaveBeenCalledWith(
      "my-openrouter",
    );
  });

  it("returns AI status connected from Abbenay health when models list is empty", async () => {
    mockApmeService.getAiModels.mockResolvedValueOnce([]);
    mockApmeService.getAiConfig.mockRejectedValueOnce(new Error("config down"));
    mockApmeService.getAiEngines.mockRejectedValueOnce(
      new Error("engines down"),
    );
    mockApmeService.getHealth.mockResolvedValueOnce({
      status: "healthy",
      components: [{ name: "Abbenay AI", status: "ok" }],
    });

    const response = await request(app).get("/apme/ai/status");

    expect(response.status).toBe(200);
    expect(response.body.connected).toBe(true);
    expect(response.body.modelCount).toBe(0);
  });

  it("reports configuredModelCount without using it as inference modelCount", async () => {
    mockApmeService.getAiModels.mockResolvedValueOnce([]);
    mockApmeService.getAiConfig.mockResolvedValueOnce({
      config: {
        providers: {
          test: {
            engine: "openai",
            models: {
              "gpt-oss-120b": {},
              "deepseek-r1-distill-qwen-14b": {},
            },
          },
        },
      },
    });

    const response = await request(app).get("/apme/ai/status");

    expect(response.status).toBe(200);
    expect(response.body.connected).toBe(true);
    expect(response.body.modelCount).toBe(0);
    expect(response.body.configuredModelCount).toBe(2);
  });

  it("falls back to config models when inference list is empty (AAP-89202)", async () => {
    mockApmeService.getAiModels.mockResolvedValueOnce([]);
    mockApmeService.getAiConfig.mockResolvedValueOnce({
      config: {
        providers: {
          ollama: { engine: "ollama", models: { "qwen2.5:0.5b": {} } },
        },
      },
    });

    const response = await request(app).get("/apme/ai/models");

    expect(response.status).toBe(200);
    expect(response.body).toEqual([
      { id: "ollama/qwen2.5:0.5b", provider: "ollama", name: "qwen2.5:0.5b" },
    ]);
    expect(mockApmeService.getAiConfig).toHaveBeenCalled();
  });

  it("returns empty AI models when both inference and config are empty", async () => {
    mockApmeService.getAiModels.mockResolvedValueOnce([]);
    mockApmeService.getAiConfig.mockResolvedValueOnce({
      config: { providers: {} },
    });

    const response = await request(app).get("/apme/ai/models");

    expect(response.status).toBe(200);
    expect(response.body).toEqual([]);
  });

  it("returns AI config", async () => {
    const cfg = { config: { providers: {} } };
    mockApmeService.getAiConfig.mockResolvedValueOnce(cfg);

    const response = await request(app).get("/apme/ai/config");

    expect(response.status).toBe(200);
    expect(response.body).toEqual(cfg);
  });

  it("returns AI engines list from GET /apme/ai/engines", async () => {
    const engines = {
      engines: [
        { id: "openai", requiresKey: true, defaultEnvVar: "OPENAI_API_KEY" },
        {
          id: "ollama",
          requiresKey: false,
          defaultBaseUrl: "http://localhost:11434",
        },
        { id: "redhat", requiresKey: true },
      ],
    };
    mockApmeService.getAiEngines.mockResolvedValueOnce(engines);

    const response = await request(app).get("/apme/ai/engines");

    expect(response.status).toBe(200);
    expect(mockApmeService.getAiEngines).toHaveBeenCalled();
    expect(response.body).toEqual(engines);
  });

  /**
   * Regression: APME shares the catalog plugin HTTP stack. A global
   * `router.use(json())` consumes POST bodies before core catalog routes
   * (e.g. /entities/by-refs) can parse them → 500 "stream is not readable".
   * This test fails if that anti-pattern is reintroduced.
   */
  it("does not consume request bodies for non-APME catalog POSTs (by-refs)", async () => {
    const composed = express();
    composed.use(app);
    composed.post("/entities/by-refs", express.json(), (req, res) => {
      res.status(200).json({ entityRefs: req.body?.entityRefs ?? null });
    });

    const response = await request(composed)
      .post("/entities/by-refs")
      .set("Content-Type", "application/json")
      .send({ entityRefs: ["component:default/demo-repo"] });

    expect(response.status).toBe(200);
    expect(response.body.entityRefs).toEqual(["component:default/demo-repo"]);
  });

  it("updates rule config via PUT /apme/rules/:ruleId/config", async () => {
    const updated = { id: "M001", enabled: false, hasOverride: true };
    mockApmeService.updateRuleConfig.mockResolvedValueOnce(updated);

    const response = await request(app)
      .put("/apme/rules/M001/config")
      .send({ enabled_override: false });

    expect(response.status).toBe(200);
    expect(mockApmeService.updateRuleConfig).toHaveBeenCalledWith("M001", {
      enabled_override: false,
    });
    expect(response.body).toEqual(updated);
  });

  it("resets rule config via DELETE /apme/rules/:ruleId/config", async () => {
    mockApmeService.deleteRuleConfig.mockResolvedValueOnce(undefined);

    const response = await request(app).delete("/apme/rules/M001/config");

    expect(response.status).toBe(204);
    expect(mockApmeService.deleteRuleConfig).toHaveBeenCalledWith("M001");
  });

  it("returns 403 on PUT /apme/settings when permission is DENY", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);

    const response = await request(app)
      .put("/apme/settings")
      .send({ targetAnsibleCoreVersion: "2.18" });

    expect(response.status).toBe(403);
    expect(response.body.error).toContain(
      "ansible.settings.edit permission required for capability apme",
    );
  });

  it("returns 403 on POST /apme/settings/galaxy-servers when permission is DENY", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);

    const response = await request(app)
      .post("/apme/settings/galaxy-servers")
      .send({ name: "test", url: "https://galaxy.example.com/api/" });

    expect(response.status).toBe(403);
    expect(response.body.error).toContain(
      "ansible.settings.edit permission required for capability apme",
    );
  });

  it("returns 403 on PUT /apme/rules/:ruleId/config when permission is DENY", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);

    const response = await request(app)
      .put("/apme/rules/M001/config")
      .send({ enabled_override: false });

    expect(response.status).toBe(403);
    expect(mockApmeService.updateRuleConfig).not.toHaveBeenCalled();
    expect(response.body.error).toContain(
      "ansible.settings.edit permission required for capability apme",
    );
  });

  it("returns 403 on DELETE /apme/rules/:ruleId/config when permission is DENY", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);

    const response = await request(app).delete("/apme/rules/M001/config");

    expect(response.status).toBe(403);
    expect(mockApmeService.deleteRuleConfig).not.toHaveBeenCalled();
    expect(response.body.error).toContain(
      "ansible.settings.edit permission required for capability apme",
    );
  });

  it("still allows GET /apme/rules regardless of settings permission", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);
    mockApmeService.getRules.mockResolvedValueOnce([{ id: "M001" }]);

    const response = await request(app).get("/apme/rules");

    expect(response.status).toBe(200);
    expect(response.body).toEqual({ items: [{ id: "M001" }] });
  });

  it("still allows shared GET routes regardless of settings view permission", async () => {
    mockPermissions.authorize.mockResolvedValue([
      { result: AuthorizeResult.DENY },
    ]);

    mockApmeService.getAiModels.mockResolvedValueOnce([]);
    const modelsRes = await request(app).get("/apme/ai/models");
    expect(modelsRes.status).toBe(200);

    mockApmeService.getAiProviders.mockResolvedValueOnce([]);
    const providersRes = await request(app).get("/apme/ai/providers");
    expect(providersRes.status).toBe(200);

    // Restore default ALLOW for subsequent tests
    mockPermissions.authorize.mockResolvedValue([
      { result: AuthorizeResult.ALLOW },
    ]);
  });
});

describe("project deletion authorization", () => {
  async function setupDeletion(
    authorizeProjectDeletion?: (
      projectId: string,
      credentials: unknown,
    ) => Promise<void>,
    deleteProject: jest.Mock = jest.fn().mockResolvedValue(undefined),
  ) {
    const credentials = {
      principal: { type: "user", userEntityRef: "user:default/owner" },
    };
    const authenticate = jest.fn().mockResolvedValue(credentials);
    const logger = {
      info: jest.fn(),
      debug: jest.fn(),
      warn: jest.fn(),
      error: jest.fn(),
    };
    const router = await createRouter({
      apmeService: { deleteProject } as never,
      logger: logger as never,
      httpAuth: { credentials: authenticate } as never,
      rootConfig: new ConfigReader({
        ansible: { apme: { enabled: true, baseUrl: "http://localhost:8080" } },
      }),
      permissions: {} as never,
      authorizeProjectDeletion,
    });
    const app = express().use(router);
    app.use(
      (
        error: unknown,
        _req: express.Request,
        res: express.Response,
        _next: express.NextFunction,
      ) => {
        res
          .status(error instanceof NotAllowedError ? 403 : 500)
          .json({ error: String(error) });
      },
    );
    return { app, credentials, authenticate, deleteProject };
  }

  it("denies deletion without a dedicated host authorization policy", async () => {
    const { app, deleteProject } = await setupDeletion();
    await request(app).delete("/apme/projects/other-project").expect(403);
    expect(deleteProject).not.toHaveBeenCalled();
  });

  it("does not forward a deletion denied by the host", async () => {
    const authorize = jest
      .fn()
      .mockRejectedValue(new NotAllowedError("Repository deletion denied"));
    const { app, credentials, deleteProject } = await setupDeletion(authorize);
    await request(app).delete("/apme/projects/other-project").expect(403);
    expect(authorize).toHaveBeenCalledWith("other-project", credentials);
    expect(deleteProject).not.toHaveBeenCalled();
  });

  it("authenticates before invoking the deletion policy", async () => {
    const authorize = jest.fn().mockResolvedValue(undefined);
    const { app, authenticate, deleteProject } = await setupDeletion(authorize);
    authenticate.mockRejectedValueOnce(new NotAllowedError("User required"));
    await request(app).delete("/apme/projects/proj-1").expect(403);
    expect(authorize).not.toHaveBeenCalled();
    expect(deleteProject).not.toHaveBeenCalled();
  });

  it("awaits the dedicated policy before forwarding an authorized deletion", async () => {
    const deleteProject = jest.fn().mockResolvedValue(undefined);
    const authorize = jest.fn(async () => {
      await Promise.resolve();
      expect(deleteProject).not.toHaveBeenCalled();
    });
    const state = await setupDeletion(authorize, deleteProject);
    await request(state.app).delete("/apme/projects/proj-1").expect(204);
    expect(authorize).toHaveBeenCalledWith("proj-1", state.credentials);
    expect(deleteProject).toHaveBeenCalledWith("proj-1");
    expect(deleteProject).toHaveBeenCalledTimes(1);
  });
});
