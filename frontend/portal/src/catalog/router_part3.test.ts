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

describe("catalog-backend-module-apme router" + " (part 3)", () => {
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

  it("returns 404 when lookup misses", async () => {
    mockApmeService.getProjectByRepoUrl.mockResolvedValueOnce(null);

    const response = await request(app).get(
      "/apme/lookup?repo_url=https%3A%2F%2Fgithub.com%2Facme%2Fmissing",
    );

    expect(response.status).toBe(404);
    expect(response.body).toEqual({ error: "Project not found" });
  });

  it("returns project dependencies", async () => {
    const deps = {
      ansible_core_version: "2.16.0",
      collections: [
        { fqcn: "ansible.posix", version: "1.5.4", source: "specified" },
      ],
      python_packages: [{ name: "cryptography", version: "41.0.0" }],
      requirements_files: ["requirements.txt"],
      dependency_tree: "",
    };
    mockApmeService.getProjectDependencies.mockResolvedValueOnce(deps);

    const response = await request(app).get(
      "/apme/projects/proj-1/dependencies",
    );

    expect(response.status).toBe(200);
    expect(mockApmeService.getProjectDependencies).toHaveBeenCalledWith(
      "proj-1",
    );
    expect(response.body).toEqual(deps);
  });

  it("creates a suppression", async () => {
    const suppression = {
      id: 1,
      fingerprint_hash: "abc",
      fingerprint_mode: "rule_only",
      rule_id: "R200",
      scope: "project:proj-1",
      reason: "Acknowledged from portal",
      created_by: "",
      created_at: "2026-07-06T00:00:00Z",
    };
    mockApmeService.createSuppression.mockResolvedValueOnce(suppression);

    const response = await request(app).post("/apme/suppressions").send({
      rule_id: "R200",
      fingerprint_mode: "rule_only",
      original_yaml: "",
      scope: "project:proj-1",
      reason: "Acknowledged from portal",
    });

    expect(response.status).toBe(201);
    expect(mockApmeService.createSuppression).toHaveBeenCalledWith({
      rule_id: "R200",
      fingerprint_mode: "rule_only",
      original_yaml: "",
      scope: "project:proj-1",
      reason: "Acknowledged from portal",
    });
    expect(response.body).toEqual(suppression);
  });

  it("submits remediation via gateway SCM endpoint", async () => {
    const submitResult = {
      branch_name: "apme/remediate-abc12345",
      commit_sha: "deadbeef",
      pr_url: "https://github.com/org/repo/pull/1",
      provider: "github",
    };
    mockApmeService.submitRemediation.mockResolvedValueOnce(submitResult);

    const response = await request(app)
      .post("/apme/projects/proj-1/submit")
      .set("X-SCM-Token", "ghp_test")
      .send({
        activity_id: "scan-1",
        create_pr: true,
      });

    expect(response.status).toBe(200);
    expect(mockApmeService.submitRemediation).toHaveBeenCalledWith("proj-1", {
      activity_id: "scan-1",
      branch_name: undefined,
      create_pr: true,
      title: undefined,
      body: undefined,
      scm_token: "ghp_test",
    });
    expect(response.body).toEqual(submitResult);

    const stored = await portalSettingsStore.read();
    expect(stored.activities?.["scan-1"]).toEqual({
      branch_name: "apme/remediate-abc12345",
      pr_url: "https://github.com/org/repo/pull/1",
      commit_sha: "deadbeef",
    });
  });

  it("merges persisted activity outcomes into GET activity", async () => {
    await portalSettingsStore.updateActivityOutcome("scan-rem-1", {
      branch_name: "apme/remediate-stored",
      pr_url: null,
    });

    const activity = [
      {
        scan_id: "scan-rem-1",
        scan_type: "remediate",
        created_at: "2026-07-08T00:00:00Z",
        remediated_count: 5,
      },
    ];
    mockApmeService.getActivity.mockResolvedValueOnce(activity);

    const response = await request(app).get("/apme/projects/proj-1/activity");

    expect(response.status).toBe(200);
    expect(response.body[0]).toEqual(
      expect.objectContaining({
        scan_id: "scan-rem-1",
        branch_name: "apme/remediate-stored",
        pr_url: null,
      }),
    );
  });

  it("resolves integration token when X-SCM-Token is absent", async () => {
    const submitResult = {
      branch_name: "apme/remediate-abc12345",
      commit_sha: "deadbeef",
      pr_url: "https://github.com/org/repo/pull/2",
      provider: "github",
    };
    mockApmeService.submitRemediation.mockResolvedValueOnce(submitResult);
    mockApmeService.getProject.mockResolvedValueOnce({
      id: "proj-1",
      name: "terrible-playbook",
      repo_url: "https://github.com/acme/terrible-playbook",
      branch: "main",
    });

    const response = await request(app)
      .post("/apme/projects/proj-1/submit")
      .send({
        activity_id: "scan-1",
        create_pr: true,
      });

    expect(response.status).toBe(200);
    expect(mockApmeService.getProject).toHaveBeenCalledWith("proj-1");
    expect(mockApmeService.submitRemediation).toHaveBeenCalledWith(
      "proj-1",
      expect.objectContaining({
        activity_id: "scan-1",
        create_pr: true,
        // ConfigReader in beforeEach has integrations.github token: test-token
        scm_token: "test-token",
      }),
      { scmTokenFallback: true },
    );
    expect(response.body).toEqual(submitResult);
  });

  it("returns project activity history", async () => {
    const activity = [
      {
        scan_id: "scan-1",
        scan_type: "check",
        status: "completed",
        created_at: "2026-07-08T00:00:00Z",
      },
    ];
    mockApmeService.getActivity.mockResolvedValueOnce(activity);

    const response = await request(app).get("/apme/projects/proj-1/activity");

    expect(response.status).toBe(200);
    expect(mockApmeService.getActivity).toHaveBeenCalledWith("proj-1");
    expect(response.body).toEqual(activity);
  });

  it("returns activity detail with proposals", async () => {
    const detail = {
      project_id: "proj-1",
      scan_id: "scan-1",
      scan_type: "remediate",
      status: "completed",
      proposals: [{ id: "p1", tier: 2 }],
      violations: [],
    };
    mockApmeService.getActivityDetail.mockResolvedValueOnce(detail);

    const response = await request(app).get("/apme/activity/scan-1");

    expect(response.status).toBe(200);
    expect(mockApmeService.getActivityDetail).toHaveBeenCalledWith("scan-1");
    expect(authorizeProjectOperation).toHaveBeenCalledWith(
      "proj-1",
      userCredentials,
      false,
    );
    expect(response.body).toEqual(detail);
  });

  it("checks activity detail access with credentials from the original request", async () => {
    mockHttpAuthCredentials.mockImplementation(async (req) => {
      if (req.headers.authorization !== "Bearer test-user") {
        throw new NotAllowedError("Missing user credentials");
      }
      return userCredentials;
    });
    mockApmeService.getActivityDetail.mockResolvedValue({
      project_id: "other-project",
      scan_id: "scan-1",
      proposals: [],
      violations: [],
    });
    authorizeProjectOperation.mockRejectedValue(
      new NotAllowedError("Repository access denied"),
    );
    const response = await request(app)
      .get("/apme/activity/scan-1")
      .set("Authorization", "Bearer test-user");
    expect(response.status).toBe(403);
    expect(response.body).toEqual({ error: "Repository access denied" });
    expect(mockHttpAuthCredentials).toHaveBeenCalledTimes(1);
  });

  it("merges persisted activity outcomes into GET activity detail", async () => {
    await portalSettingsStore.updateActivityOutcome("scan-rem-1", {
      branch_name: "apme/remediate-stored",
      pr_url: "https://github.com/org/repo/pull/9",
      commit_sha: "feedface",
    });

    const detail = {
      project_id: "proj-1",
      scan_id: "scan-rem-1",
      scan_type: "remediate",
      status: "completed",
      proposals: [],
      violations: [],
    };
    mockApmeService.getActivityDetail.mockResolvedValueOnce(detail);

    const response = await request(app).get("/apme/activity/scan-rem-1");

    expect(response.status).toBe(200);
    expect(response.body).toEqual(
      expect.objectContaining({
        scan_id: "scan-rem-1",
        branch_name: "apme/remediate-stored",
        pr_url: "https://github.com/org/repo/pull/9",
        commit_sha: "feedface",
      }),
    );
  });

  it("returns merged portal settings with persisted global default", async () => {
    await portalSettingsStore.updateGlobal("2.17");

    const response = await request(app).get("/apme/settings");

    expect(response.status).toBe(200);
    expect(response.body.targetAnsibleCoreVersion).toBe("2.17");
    expect(response.body.gatewayBaseUrl).toBe("http://localhost:8080");
  });

  it("requires settings-view permission to read gateway settings", async () => {
    mockPermissions.authorize.mockResolvedValueOnce([
      { result: AuthorizeResult.DENY },
    ]);

    const response = await request(app).get("/apme/settings");

    expect(response.status).toBe(403);
  });

  it("persists global default via PUT /apme/settings", async () => {
    const response = await request(app)
      .put("/apme/settings")
      .send({ targetAnsibleCoreVersion: "2.18" });

    expect(response.status).toBe(200);
    expect(response.body.targetAnsibleCoreVersion).toBe("2.18");

    const stored = await portalSettingsStore.read();
    expect(stored.global?.targetAnsibleCoreVersion).toBe("2.18");
  });

  it("persists Gateway URL override via PUT /apme/settings", async () => {
    const response = await request(app)
      .put("/apme/settings")
      .send({ gatewayBaseUrl: "http://host.containers.internal:8080/" });

    expect(response.status).toBe(200);
    expect(response.body.gatewayBaseUrl).toBe(
      "http://host.containers.internal:8080",
    );

    const stored = await portalSettingsStore.read();
    expect(stored.global?.gatewayBaseUrl).toBe(
      "http://host.containers.internal:8080",
    );
  });

  it("rejects an invalid Gateway URL", async () => {
    const response = await request(app)
      .put("/apme/settings")
      .send({ gatewayBaseUrl: "ftp://not-valid" });

    expect(response.status).toBe(400);
  });

  it("clears Gateway URL override with null", async () => {
    await portalSettingsStore.updateGlobalSettings({
      gatewayBaseUrl: "http://host.containers.internal:8080",
    });

    const response = await request(app)
      .put("/apme/settings")
      .send({ gatewayBaseUrl: null });

    expect(response.status).toBe(200);
    expect(response.body.gatewayBaseUrl).toBe("http://localhost:8080");

    const stored = await portalSettingsStore.read();
    expect(stored.global?.gatewayBaseUrl).toBeUndefined();
  });

  it("persists default AI model via PUT /apme/settings", async () => {
    const response = await request(app)
      .put("/apme/settings")
      .send({ defaultAiModelId: "test/gpt-oss-120b" });

    expect(response.status).toBe(200);
    expect(response.body.defaultAiModelId).toBe("test/gpt-oss-120b");

    const stored = await portalSettingsStore.read();
    expect(stored.global?.defaultAiModelId).toBe("test/gpt-oss-120b");
  });

  it("persists enableAi override via PUT /apme/settings", async () => {
    const response = await request(app)
      .put("/apme/settings")
      .send({ enableAi: false });

    expect(response.status).toBe(200);
    expect(response.body.enableAi).toBe(false);
    const stored = await portalSettingsStore.read();
    expect(stored.global?.enableAi).toBe(false);
  });

  it("GET /apme/settings defaults enableAi to false when store unset", async () => {
    const unset = await request(app).get("/apme/settings");
    expect(unset.status).toBe(200);
    expect(unset.body.enableAi).toBe(false);

    await portalSettingsStore.updateGlobalSettings({ enableAi: true });

    const response = await request(app).get("/apme/settings");

    expect(response.status).toBe(200);
    expect(response.body.enableAi).toBe(true);
  });

  it("GET /apme/settings coerces invalid persisted enableAi to false", async () => {
    await fs.writeFile(
      settingsPath,
      JSON.stringify({ global: { enableAi: "false" } }),
    );
    portalSettingsStore.clearCache();

    const response = await request(app).get("/apme/settings");

    expect(response.status).toBe(200);
    expect(response.body.enableAi).toBe(false);
  });

  it("lists galaxy servers via GET /apme/settings/galaxy-servers", async () => {
    const servers = [
      {
        id: 1,
        name: "galaxy",
        url: "https://galaxy.ansible.com/api/",
        auth_url: "",
        has_token: false,
        created_at: "2026-01-01T00:00:00Z",
        updated_at: "2026-01-01T00:00:00Z",
      },
    ];
    mockApmeService.listGalaxyServers.mockResolvedValueOnce(servers);

    const response = await request(app).get("/apme/settings/galaxy-servers");

    expect(response.status).toBe(200);
    expect(mockApmeService.listGalaxyServers).toHaveBeenCalled();
    expect(response.body).toEqual(servers);
  });
});
