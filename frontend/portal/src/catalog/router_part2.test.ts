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

describe("catalog-backend-module-apme router" + " (part 2)", () => {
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

  describe("request validation and endpoint contracts", () => {
    it.each([
      [{}, "At least one"],
      [{ targetAnsibleCoreVersion: "" }, "non-empty string"],
      [{ targetAnsibleCoreVersion: 17 }, "non-empty string"],
      [
        { targetAnsibleCoreVersion: "not-supported" },
        "Unsupported ansible-core version",
      ],
      [{ defaultAiModelId: 42 }, "string or null"],
      [{ enableAi: "true" }, "must be a boolean"],
      [{ gatewayBaseUrl: 17 }, "string or null"],
    ])("rejects malformed global settings %j", async (body, message) => {
      const response = await request(app).put("/apme/settings").send(body);
      expect(response.status).toBe(400);
      expect(response.body.error).toContain(message);
    });

    it.each([
      [{}, "name is required"],
      [
        { name: "bad name", url: "https://galaxy.example.com" },
        "name must match",
      ],
      [{ name: "valid" }, "url is required"],
    ])("rejects malformed Galaxy server creation %j", async (body, message) => {
      const response = await request(app)
        .post("/apme/settings/galaxy-servers")
        .send(body);
      expect(response.status).toBe(400);
      expect(response.body.error).toContain(message);
      expect(mockApmeService.createGalaxyServer).not.toHaveBeenCalled();
    });

    it.each([
      ["invalid", {}, "serverId must be a number"],
      ["3", {}, "At least one field"],
      ["3", { name: "bad name" }, "name must match"],
      ["3", { url: "file:///etc/passwd" }, "url"],
      ["3", { auth_url: "file:///etc/passwd" }, "auth_url"],
    ])(
      "rejects invalid Galaxy updates to %s with %j",
      async (id, body, message) => {
        const response = await request(app)
          .patch(`/apme/settings/galaxy-servers/${id}`)
          .send(body);
        expect(response.status).toBe(400);
        expect(response.body.error).toContain(message);
        expect(mockApmeService.updateGalaxyServer).not.toHaveBeenCalled();
      },
    );

    it("forwards validated and normalized Galaxy updates and permits clearing authentication", async () => {
      const updated = {
        id: 3,
        name: "private",
        url: "https://galaxy.example.com/api/",
      };
      mockApmeService.updateGalaxyServer.mockResolvedValue(updated);
      const response = await request(app)
        .patch("/apme/settings/galaxy-servers/3")
        .send({
          name: " private ",
          url: "https://galaxy.example.com/api/",
          token: "test-token",
          auth_url: "https://login.example.com/token",
        });
      expect(response.status).toBe(200);
      expect(response.body).toEqual(updated);
      expect(mockApmeService.updateGalaxyServer).toHaveBeenCalledWith(3, {
        name: "private",
        url: updated.url,
        token: "test-token",
        auth_url: "https://login.example.com/token",
      });
      await request(app)
        .patch("/apme/settings/galaxy-servers/3")
        .send({ auth_url: "" })
        .expect(200);
      expect(mockApmeService.updateGalaxyServer).toHaveBeenLastCalledWith(3, {
        auth_url: "",
      });
    });

    it("validates optional Galaxy authentication on creation", async () => {
      mockApmeService.createGalaxyServer.mockResolvedValue({ id: 7 });
      await request(app)
        .post("/apme/settings/galaxy-servers")
        .send({
          name: "private",
          url: "https://galaxy.example.com",
          auth_url: "https://login.example.com/token",
        })
        .expect(201);
      expect(mockApmeService.createGalaxyServer).toHaveBeenCalledWith(
        expect.objectContaining({
          auth_url: "https://login.example.com/token",
        }),
      );
      await request(app)
        .delete("/apme/settings/galaxy-servers/invalid")
        .expect(400);
      expect(mockApmeService.deleteGalaxyServer).not.toHaveBeenCalled();
    });

    it.each([
      {},
      { targetAnsibleCoreVersion: "" },
      { targetAnsibleCoreVersion: 17 },
      { targetAnsibleCoreVersion: "not-supported" },
    ])("rejects malformed per-project scan targets %j", async (body) => {
      await request(app)
        .put("/apme/projects/proj-1/scan-target")
        .send(body)
        .expect(400);
    });

    it.each([
      ["", undefined],
      ["?limit=10", { limit: 10 }],
      ["?offset=20", { offset: 20 }],
      ["?limit=10&offset=20", { limit: 10, offset: 20 }],
      ["?limit=invalid&offset=invalid", undefined],
      ["?limit=10&offset=invalid", { limit: 10 }],
      ["?limit=invalid&offset=20", { offset: 20 }],
      ["?limit=1&limit=2&offset=0", { offset: 0 }],
    ])(
      "forwards only numeric violation pagination for %s",
      async (query, options) => {
        mockApmeService.getViolations.mockResolvedValue([
          { id: 1, rule_id: "R001" },
        ]);
        const response = await request(app).get(
          `/apme/projects/proj-1/violations${query}`,
        );
        expect(response.status).toBe(200);
        expect(response.body).toEqual([{ id: 1, rule_id: "R001" }]);
        expect(mockApmeService.getViolations).toHaveBeenCalledWith(
          "proj-1",
          options,
        );
      },
    );

    it("forwards authenticated reads and denies deletion without a host policy", async () => {
      mockApmeService.getHealth.mockResolvedValue({ status: "ok" });
      const health = await request(app).get("/apme/health").expect(200);
      expect(health.body).toEqual({ status: "ok" });
      const project = await request(app)
        .get("/apme/projects/proj-1")
        .expect(200);
      expect(project.body.id).toBe("proj-1");
      expect(authorizeProjectOperation).toHaveBeenCalledWith(
        "proj-1",
        userCredentials,
        false,
      );
      await request(app).delete("/apme/projects/proj-1").expect(403);
      expect(mockApmeService.deleteProject).not.toHaveBeenCalled();
    });

    it.each([undefined, "org/repo"])(
      "lists suppressions with scope %s",
      async (scope) => {
        mockApmeService.getSuppressions.mockResolvedValue([{ id: 3 }]);
        const response = await request(app)
          .get("/apme/suppressions")
          .query(scope === undefined ? {} : { scope });
        expect(response.status).toBe(200);
        expect(response.body).toEqual([{ id: 3 }]);
        expect(mockApmeService.getSuppressions).toHaveBeenCalledWith(scope);
      },
    );

    it("authorizes project-scoped suppression reads with the actual request", async () => {
      mockApmeService.getSuppressions.mockResolvedValueOnce([{ id: 3 }]);

      const response = await request(app)
        .get("/apme/suppressions")
        .query({ scope: "project:proj-1" });

      expect(response.status).toBe(200);
      expect(mockApmeService.getSuppressions).toHaveBeenCalledWith(
        "project:proj-1",
      );
      expect(mockHttpAuthCredentials).toHaveBeenCalledWith(
        expect.objectContaining({
          url: expect.stringContaining("/apme/suppressions"),
        }),
        { allow: ["user"] },
      );
      expect(authorizeProjectOperation).toHaveBeenCalledWith(
        "proj-1",
        userCredentials,
        false,
      );
    });

    it("validates suppression identifiers before removing a suppression", async () => {
      await request(app).delete("/apme/suppressions/invalid").expect(400);
      expect(mockApmeService.deleteSuppression).not.toHaveBeenCalled();
      mockApmeService.getSuppressions.mockResolvedValueOnce([
        { id: 3, scope: "global" },
      ]);
      await request(app).delete("/apme/suppressions/3").expect(204);
      expect(mockApmeService.deleteSuppression).toHaveBeenCalledWith(3);
    });

    it("authorizes project-scoped suppression changes against that project", async () => {
      authorizeProjectOperation.mockRejectedValueOnce(
        new NotAllowedError("Project access denied"),
      );
      const create = await request(app).post("/apme/suppressions").send({
        rule_id: "R001",
        scope: "project:private-project",
      });
      expect(create.status).toBe(403);
      expect(mockApmeService.createSuppression).not.toHaveBeenCalled();

      mockApmeService.getSuppressions.mockResolvedValueOnce([
        { id: 7, scope: "project:private-project" },
      ]);
      authorizeProjectOperation.mockRejectedValueOnce(
        new NotAllowedError("Project access denied"),
      );
      const remove = await request(app).delete("/apme/suppressions/7");
      expect(remove.status).toBe(403);
      expect(mockApmeService.deleteSuppression).not.toHaveBeenCalled();
    });

    it("requires settings permission for global suppression mutations", async () => {
      mockPermissions.authorize.mockResolvedValueOnce([
        { result: AuthorizeResult.DENY },
      ]);
      const response = await request(app).post("/apme/suppressions").send({
        rule_id: "R001",
        scope: "global",
      });
      expect(response.status).toBe(403);
      expect(mockApmeService.createSuppression).not.toHaveBeenCalled();
    });

    it.each([
      {},
      { rule_id: 1 },
      { rule_id: "R001" },
      { rule_id: "R001", scope: 1 },
    ])("rejects malformed suppression creation %j", async (body) => {
      await request(app).post("/apme/suppressions").send(body).expect(400);
      expect(mockApmeService.createSuppression).not.toHaveBeenCalled();
    });

    it("rejects rule configuration without a supported field", async () => {
      await request(app)
        .put("/apme/rules/R001/config")
        .send({ unexpected: true })
        .expect(400);
      expect(mockApmeService.updateRuleConfig).not.toHaveBeenCalled();
    });

    it.each([
      ["/apme/lookup", {}],
      ["/apme/repos/branch-check", {}],
      [
        "/apme/repos/branch-check",
        { repo_url: "https://github.com/acme/repo" },
      ],
    ])(
      "rejects a missing repository/branch query on %s",
      async (url, query) => {
        await request(app).get(url).query(query).expect(400);
      },
    );

    it.each([
      {},
      { name: 17 },
      { name: "repo" },
      { name: "repo", repo_url: 17 },
      { name: "repo", repo_url: "https://github.com/acme/repo" },
    ])("rejects incomplete project registration %j", async (body) => {
      await request(app).post("/apme/projects").send(body).expect(400);
      expect(mockApmeService.createProject).not.toHaveBeenCalled();
    });

    it("registers a validated project and accepts an explicitly supplied SCM token", async () => {
      const body = {
        name: "repo",
        repo_url: "https://github.com/acme/repo",
        branch: "main",
        scm_token: "scoped-test-token",
      };
      mockApmeService.createProject.mockResolvedValue({
        id: "registered",
        ...body,
      });
      const response = await request(app)
        .post("/apme/projects")
        .send(body)
        .expect(201);
      expect(response.body.id).toBe("registered");
      expect(mockApmeService.createProject).toHaveBeenCalledWith({
        ...body,
        scm_provider: "github",
      });
    });

    it("rejects disagreements between header and stored credentials", async () => {
      await request(app)
        .post("/apme/projects")
        .set("X-SCM-Token", "header-token")
        .send({
          name: "repo",
          repo_url: "https://github.com/acme/repo",
          branch: "main",
          scm_token: "body-token",
        })
        .expect(400);
      expect(mockApmeService.createProject).not.toHaveBeenCalled();
    });

    it("uses the Portal GitLab integration for validation and scan without storing its token", async () => {
      const body = {
        name: "repo",
        repo_url: "https://gitlab.example.com/acme/team/repo",
        branch: "main",
      };
      const project = { id: "registered", ...body };
      mockApmeService.createProject.mockResolvedValue(project);
      await request(app).post("/apme/projects").send(body).expect(201);
      expect(global.fetch).toHaveBeenCalledWith(
        "https://gitlab.example.com/api/v4/projects/acme%2Fteam%2Frepo",
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: "Bearer gitlab-test-token",
          }),
        }),
      );
      expect(mockApmeService.createProject).toHaveBeenCalledWith({
        ...body,
        scm_provider: "gitlab",
      });
      mockApmeService.getProject.mockResolvedValue(project);
      jest
        .mocked(global.fetch)
        .mockReset()
        .mockResolvedValueOnce(
          new Response(JSON.stringify({ operation_id: "operation" }), {
            status: 201,
          }),
        );
      await request(app)
        .post("/apme/projects/registered/operation")
        .send({ action: "check" })
        .expect(201);
      expect(global.fetch).toHaveBeenCalledWith(
        "http://localhost:8080/api/v1/projects/registered/operation",
        expect.objectContaining({
          redirect: "error",
          body: JSON.stringify({
            action: "check",
            scm_token: "gitlab-test-token",
            scm_token_repo_url: body.repo_url,
            scm_token_fallback: true,
          }),
        }),
      );
    });
  });

  it("denies workflow forwarding when the host authorizer is missing", async () => {
    const router = await createRouter({
      apmeService: mockApmeService as never,
      logger: logger as never,
      httpAuth: { credentials: jest.fn().mockResolvedValue({}) } as never,
      rootConfig: new ConfigReader({
        ansible: { apme: { enabled: true, baseUrl: "http://localhost:8080" } },
      }),
      permissions: mockPermissions as never,
    });
    const isolatedApp = express()
      .use(router)
      .use(
        (
          error: Error,
          _req: express.Request,
          res: express.Response,
          _next: express.NextFunction,
        ) => {
          res
            .status(error instanceof NotAllowedError ? 403 : 500)
            .json({ error: error.message });
        },
      );
    const response = await request(isolatedApp)
      .post("/apme/projects/proj-1/operation")
      .send({});
    expect(response.status).toBe(403);
    expect(mockApmeService.getProject).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("looks up projects by repo URL and branch", async () => {
    const project = {
      id: "proj-main",
      name: "terrible-playbook-main",
      repo_url: "https://github.com/acme/terrible-playbook",
      branch: "main",
    };
    mockApmeService.getProjectByRepoUrl.mockResolvedValueOnce(project);

    const response = await request(app).get(
      "/apme/lookup?repo_url=https%3A%2F%2Fgithub.com%2Facme%2Fterrible-playbook&branch=main",
    );

    expect(response.status).toBe(200);
    expect(mockApmeService.getProjectByRepoUrl).toHaveBeenCalledWith(
      "https://github.com/acme/terrible-playbook",
      "main",
    );
    expect(response.body).toEqual(project);
  });

  it("checks public visibility for the authorized project on a scan lookup", async () => {
    mockApmeService.getProjectByRepoUrl.mockResolvedValueOnce({
      id: "proj-main",
      repo_url: "https://github.com/acme/terrible-playbook",
      branch: "main",
      has_scm_token: false,
    });
    (global.fetch as jest.Mock)
      .mockReset()
      .mockResolvedValueOnce(new Response(JSON.stringify({ private: false })));
    const response = await request(app).get("/apme/lookup").query({
      repo_url: "https://github.com/acme/terrible-playbook",
      branch: "main",
      check_public_access: "1",
    });
    expect(response.status).toBe(200);
    expect(response.body.public_scm_access).toBe(true);
    expect(global.fetch).toHaveBeenCalledWith(
      "https://api.github.com/repos/acme/terrible-playbook",
      expect.objectContaining({ redirect: "manual" }),
    );
  });

  it("conceals a project lookup when its catalog resource is inaccessible", async () => {
    mockApmeService.getProjectByRepoUrl.mockResolvedValueOnce({
      id: "private-project",
      repo_url: "https://github.com/acme/private",
      branch: "main",
    });
    authorizeProjectOperation.mockRejectedValueOnce(
      new NotAllowedError("Repository access denied"),
    );
    const response = await request(app).get(
      "/apme/lookup?repo_url=https%3A%2F%2Fgithub.com%2Facme%2Fprivate&check_public_access=1",
    );
    expect(response.status).toBe(404);
    expect(response.body).toEqual({ error: "Project not found" });
    expect(global.fetch).not.toHaveBeenCalled();
  });
});
