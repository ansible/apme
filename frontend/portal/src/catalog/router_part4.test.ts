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
import { ScmClientFactory } from "@ansible/portal-plugin-node";

jest.mock("node:dns/promises", () => ({ lookup: jest.fn() }));
jest.mock("@ansible/portal-plugin-node", () => ({
  ...jest.requireActual("@ansible/portal-plugin-node"),
  ScmClientFactory: jest.fn(),
}));

const MockScmClientFactory = ScmClientFactory as jest.MockedClass<
  typeof ScmClientFactory
>;
const ActualPortalPluginNode = jest.requireActual<
  typeof import("@ansible/portal-plugin-node")
>("@ansible/portal-plugin-node");

const mockDnsLookup = lookup as jest.MockedFunction<typeof lookup>;

describe("catalog-backend-module-apme router" + " (part 4)", () => {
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
  const repositoryExists = jest.fn();
  const createScmClient = jest.fn();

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
      rootConfig,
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

  it("creates galaxy server via POST /apme/settings/galaxy-servers", async () => {
    const created = {
      id: 2,
      name: "automation_hub",
      url: "https://console.redhat.com/api/automation-hub/",
      auth_url: "",
      has_token: true,
      created_at: "2026-01-02T00:00:00Z",
      updated_at: "2026-01-02T00:00:00Z",
    };
    mockApmeService.createGalaxyServer.mockResolvedValueOnce(created);

    const response = await request(app)
      .post("/apme/settings/galaxy-servers")
      .send({
        name: "automation_hub",
        url: "https://console.redhat.com/api/automation-hub/",
        token: "secret",
      });

    expect(response.status).toBe(201);
    expect(mockApmeService.createGalaxyServer).toHaveBeenCalledWith({
      name: "automation_hub",
      url: "https://console.redhat.com/api/automation-hub/",
      token: "secret",
      auth_url: undefined,
    });
    expect(response.body).toEqual(created);
  });

  it("deletes galaxy server via DELETE /apme/settings/galaxy-servers/:id", async () => {
    mockApmeService.deleteGalaxyServer.mockResolvedValueOnce(undefined);

    const response = await request(app).delete(
      "/apme/settings/galaxy-servers/3",
    );

    expect(response.status).toBe(204);
    expect(mockApmeService.deleteGalaxyServer).toHaveBeenCalledWith(3);
  });

  it("resolves per-project scan target with override", async () => {
    await portalSettingsStore.updateGlobal("2.17");
    await portalSettingsStore.updateProjectTarget("proj-1", "2.16");

    const response = await request(app).get(
      "/apme/projects/proj-1/scan-target",
    );

    expect(response.status).toBe(200);
    expect(response.body).toEqual({
      effective: "2.16",
      source: "project",
      globalDefault: "2.17",
      projectOverride: "2.16",
    });
  });

  it("clears project override when target is null", async () => {
    await portalSettingsStore.updateGlobal("2.17");
    await portalSettingsStore.updateProjectTarget("proj-1", "2.16");

    const response = await request(app)
      .put("/apme/projects/proj-1/scan-target")
      .send({ targetAnsibleCoreVersion: null });

    expect(response.status).toBe(200);
    expect(response.body.effective).toBe("2.17");
    expect(response.body.projectOverride).toBeUndefined();
  });

  it("passes resolved ansible_version when triggering scan", async () => {
    mockHttpAuthCredentials.mockResolvedValueOnce({
      principal: {
        type: "user",
        userEntityRef: "user:default/trusted-user",
      },
    });
    await portalSettingsStore.updateProjectTarget("proj-1", "2.16");
    (global.fetch as jest.Mock)
      .mockReset()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ default_branch: "main" }),
      })
      .mockResolvedValueOnce({ ok: true });
    (global.fetch as jest.Mock).mockReset().mockResolvedValueOnce({
      ok: true,
      status: 201,
      headers: new Headers({ "content-type": "application/json" }),
      body: new ReadableStream({
        start(controller) {
          controller.enqueue(
            new TextEncoder().encode(
              JSON.stringify({ operation_id: "scan-1" }),
            ),
          );
          controller.close();
        },
      }),
    });

    const response = await request(app)
      .post("/apme/projects/proj-1/operation")
      .set("X-User", "user:default/browser-user")
      .send({ action: "check" });

    expect(response.status).toBe(201);
    expect(response.body).toEqual({ operation_id: "scan-1" });
    expect(global.fetch).toHaveBeenCalledWith(
      "http://localhost:8080/api/v1/projects/proj-1/operation",
      expect.objectContaining({
        method: "POST",
        headers: expect.objectContaining({
          "X-SCM-Token": "test-token",
          "X-User": "user:default/trusted-user",
        }),
      }),
    );
    const body = JSON.parse(
      (global.fetch as jest.Mock).mock.calls[0][1].body as string,
    );
    expect(body.scm_token).toBe("test-token");
    expect(body.file_overrides).toBeUndefined();
  });

  it("scopes an explicit scan token to the authorized project as an override", async () => {
    const fetchMock = jest.mocked(global.fetch);
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ operation_id: "scan-1" }), { status: 201 }),
    );
    await request(app)
      .post("/apme/projects/proj-1/operation")
      .set("X-SCM-Token", "explicit-token")
      .send({
        action: "check",
        scm_token_repo_url: "https://github.com/acme/other",
        scm_token_fallback: true,
      })
      .expect(201);
    const body = fetchMock.mock.calls[0][1]?.body;
    expect(JSON.parse(String(body))).toEqual({
      action: "check",
      scm_token: "explicit-token",
      scm_token_repo_url: "https://github.com/acme/terrible-playbook",
    });
  });

  it("binds the scan credential to the original URL of the authorized snapshot", async () => {
    const authorizedRepo = "https://github.com/acme/./repo.git";
    mockApmeService.getProject
      .mockResolvedValueOnce({ repo_url: authorizedRepo, has_scm_token: false })
      .mockResolvedValueOnce({
        repo_url: "https://gitlab.example.com/another/repo",
      });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock
      .mockReset()
      .mockResolvedValueOnce(new Response(null, { status: 201 }));

    await request(app)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check" })
      .expect(201);

    expect(mockApmeService.getProject).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toMatchObject({
      scm_token: "test-token",
      scm_token_repo_url: authorizedRepo,
      scm_token_fallback: true,
    });
  });

  it("leaves the stored project credential in charge of publishing through both routes", async () => {
    mockApmeService.getProject.mockResolvedValue({
      repo_url: "https://github.com/acme/terrible-playbook",
      has_scm_token: true,
    });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock
      .mockReset()
      .mockResolvedValueOnce(new Response(null, { status: 200 }));
    mockApmeService.submitRemediation.mockResolvedValueOnce({
      branch_name: "remediation",
    });
    const body = { activity_id: "scan-1", create_pr: true };

    await request(app)
      .post("/apme/projects/proj-1/operation/submit")
      .send(body)
      .expect(200);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual(body);
    expect(fetchMock.mock.calls[0][1]?.headers).not.toHaveProperty(
      "X-SCM-Token",
    );

    await request(app)
      .post("/apme/projects/proj-1/submit")
      .send(body)
      .expect(200);
    expect(mockApmeService.submitRemediation).toHaveBeenCalledWith(
      "proj-1",
      expect.objectContaining({ ...body, scm_token: undefined }),
    );
  });

  it("denies a manually registered scan when the caller cannot read the repository in SCM", async () => {
    authorizeProjectOperation.mockResolvedValueOnce({
      repo_url: "https://github.com/acme/terrible-playbook",
      has_scm_token: false,
      manual: true,
    });
    repositoryExists.mockResolvedValueOnce(false);
    jest.mocked(global.fetch).mockReset();

    const response = await request(app)
      .post("/apme/projects/proj-1/operation")
      .set("X-SCM-Token", "user-token")
      .send({ action: "check" });

    expect(response.status).toBe(403);
    expect(response.body.error).toBe(
      "Current user cannot read this repository in SCM",
    );
    expect(createScmClient).toHaveBeenCalledWith(
      expect.objectContaining({
        organization: "acme",
        repository: "terrible-playbook",
        token: "user-token",
      }),
    );
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("verifies caller read access before forwarding an integration credential for a manual repository", async () => {
    authorizeProjectOperation.mockResolvedValueOnce({
      repo_url: "https://github.com/acme/terrible-playbook",
      has_scm_token: false,
      manual: true,
    });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock.mockReset().mockResolvedValueOnce(
      new Response(JSON.stringify({ operation_id: "scan-1" }), {
        status: 201,
      }),
    );

    await request(app)
      .post("/apme/projects/proj-1/operation")
      .set("X-SCM-Read-Token", "user-proof-token")
      .send({ action: "check" })
      .expect(201);

    expect(createScmClient).toHaveBeenCalledWith(
      expect.objectContaining({
        organization: "acme",
        repository: "terrible-playbook",
        token: "user-proof-token",
      }),
    );
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      action: "check",
      scm_token: "test-token",
      scm_token_repo_url: "https://github.com/acme/terrible-playbook",
      scm_token_fallback: true,
    });
  });

  it("starts a Quality scan of a verified public repository without forwarding SCM credentials", async () => {
    authorizeProjectOperation.mockResolvedValueOnce({
      repo_url: "https://github.com/acme/terrible-playbook",
      has_scm_token: false,
      manual: true,
    });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock
      .mockReset()
      .mockResolvedValueOnce(new Response(JSON.stringify({ private: false })))
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ operation_id: "scan-1" }), {
          status: 201,
        }),
      );

    await request(app)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check" })
      .expect(201);

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "https://api.github.com/repos/acme/terrible-playbook",
      expect.objectContaining({ redirect: "manual" }),
    );
    const requestInit = fetchMock.mock.calls[1][1];
    expect(requestInit?.headers).not.toHaveProperty("X-SCM-Token");
    expect(JSON.parse(String(requestInit?.body))).toEqual({ action: "check" });
  });

  it("strips a body read-proof token before forwarding the operation", async () => {
    authorizeProjectOperation.mockResolvedValueOnce({
      repo_url: "https://github.com/acme/terrible-playbook",
      has_scm_token: false,
      manual: true,
    });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock.mockReset().mockResolvedValueOnce(
      new Response(JSON.stringify({ operation_id: "scan-1" }), {
        status: 201,
      }),
    );

    await request(app)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check", scm_read_token: "user-proof-token" })
      .expect(201);

    expect(createScmClient).toHaveBeenCalledWith(
      expect.objectContaining({ token: "user-proof-token" }),
    );
    const forwarded = JSON.parse(String(fetchMock.mock.calls[0][1]?.body));
    expect(forwarded).toEqual({
      action: "check",
      scm_token: "test-token",
      scm_token_repo_url: "https://github.com/acme/terrible-playbook",
      scm_token_fallback: true,
    });
  });

  it("proxies operation subpaths to the Gateway", async () => {
    (global.fetch as jest.Mock).mockReset().mockResolvedValueOnce({
      ok: true,
      status: 200,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ status: "ok" }),
      body: null,
    });

    const response = await request(app)
      .post("/apme/projects/proj-1/operation/approve")
      .send({ approved_ids: ["p1"] });

    expect(response.status).toBe(200);
    expect(global.fetch).toHaveBeenCalledWith(
      "http://localhost:8080/api/v1/projects/proj-1/operation/approve",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("proxies operations without SCM credentials to a stored Gateway URL override", async () => {
    mockApmeService.getProject.mockResolvedValueOnce({
      id: "proj-1",
      repo_url: "https://no-integration.example.test/acme/repo.git",
    });
    await portalSettingsStore.updateGlobalSettings({
      gatewayBaseUrl: "http://host.containers.internal:8080",
    });
    (global.fetch as jest.Mock).mockReset().mockResolvedValueOnce({
      ok: true,
      status: 201,
      headers: new Headers({ "content-type": "application/json" }),
      text: async () => JSON.stringify({ operation_id: "scan-1" }),
      body: null,
    });

    const response = await request(app)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check" });

    expect(response.status).toBe(201);
    expect(global.fetch).toHaveBeenCalledWith(
      "http://host.containers.internal:8080/api/v1/projects/proj-1/operation",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("omits the automatic clone token when starting a scan at an alternate Gateway", async () => {
    await portalSettingsStore.updateGlobalSettings({
      gatewayBaseUrl: "https://other-gateway.example.test",
    });
    const fetchMock = jest.mocked(global.fetch);
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ operation_id: "scan-1" }), { status: 201 }),
    );
    await request(app)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check" })
      .expect(201);
    expect(fetchMock).toHaveBeenCalledWith(
      "https://other-gateway.example.test/api/v1/projects/proj-1/operation",
      expect.objectContaining({ body: JSON.stringify({ action: "check" }) }),
    );
    expect(fetchMock.mock.calls[0][1]?.headers).not.toHaveProperty(
      "X-SCM-Token",
    );
  });

  it("skips Gateway dispatch if the client disconnects during project authorization", async () => {
    let enteredLookup!: () => void;
    let finishLookup!: (value: unknown) => void;
    let disconnected!: () => void;
    const lookingUp = new Promise<void>((resolve) => {
      enteredLookup = resolve;
    });
    const closed = new Promise<void>((resolve) => {
      disconnected = resolve;
    });
    mockApmeService.getProject.mockImplementationOnce(() => {
      enteredLookup();
      return new Promise((resolve) => {
        finishLookup = resolve;
      });
    });
    jest.mocked(global.fetch).mockReset();
    const wrapped = express()
      .use((_req, res, next) => {
        res.once("close", disconnected);
        next();
      })
      .use(app);
    const pending = request(wrapped)
      .post("/apme/projects/proj-1/operation")
      .send({ action: "check" });
    pending.end(() => {});
    await lookingUp;
    pending.abort();
    await closed;
    finishLookup({ repo_url: "https://github.com/acme/repo" });
    // Let the handler resume after authorization. The response is already closed.
    await new Promise((resolve) => setImmediate(resolve));
    await new Promise((resolve) => setImmediate(resolve));
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it("rejects file_overrides on legacy submit (ADR-056)", async () => {
    const response = await request(app)
      .post("/apme/projects/proj-1/submit")
      .send({
        activity_id: "act-1",
        file_overrides: { "playbook.yml": "---\n" },
      });

    expect(response.status).toBe(400);
    expect(mockApmeService.submitRemediation).not.toHaveBeenCalled();
  });

  it("enriches project list rows with severity_breakdown from detail", async () => {
    authorizeProjectOperation.mockResolvedValueOnce({
      repo_url: "https://github.com/acme/demo",
      has_scm_token: false,
    });
    mockApmeService.getProjects.mockResolvedValueOnce([
      {
        id: "proj-1",
        name: "demo",
        repo_url: "https://github.com/acme/demo",
        branch: "main",
        total_violations: 5,
      },
    ]);
    mockApmeService.getProject.mockResolvedValueOnce({
      id: "proj-1",
      severity_breakdown: { critical: 5 },
    });

    const response = await request(app).get("/apme/projects");

    expect(response.status).toBe(200);
    expect(mockApmeService.getProject).toHaveBeenCalledWith("proj-1");
    expect(response.body.items[0].severity_breakdown).toEqual({
      critical: 5,
    });
  });

  it("filters project lists to catalog resources the user can read", async () => {
    mockApmeService.getProjects.mockResolvedValueOnce([
      {
        id: "visible",
        repo_url: "https://github.com/acme/visible",
        branch: "main",
        severity_breakdown: {},
      },
      {
        id: "private",
        repo_url: "https://github.com/acme/private",
        branch: "main",
        severity_breakdown: {},
      },
    ]);
    authorizeProjectOperation.mockImplementation(async (id: string) => {
      if (id === "private") throw new NotAllowedError("denied");
    });
    const response = await request(app).get("/apme/projects");
    expect(response.status).toBe(200);
    expect(response.body.items.map((item: { id: string }) => item.id)).toEqual([
      "visible",
    ]);
  });

  it("rejects createProject when the branch does not exist", async () => {
    (global.fetch as jest.Mock)
      .mockReset()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ default_branch: "master" }),
      })
      .mockResolvedValueOnce({ ok: false });

    const response = await request(app).post("/apme/projects").send({
      name: "test-repo",
      repo_url: "https://github.com/acme/terrible-playbook",
      branch: "main",
    });

    expect(response.status).toBe(400);
    expect(response.body.error).toContain("Requested branch is unavailable");
    expect(mockApmeService.createProject).not.toHaveBeenCalled();
  });

  it("validates branch via branch-check endpoint", async () => {
    (global.fetch as jest.Mock)
      .mockReset()
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ default_branch: "main" }),
      })
      .mockResolvedValueOnce({ ok: true });

    const response = await request(app).get(
      "/apme/repos/branch-check?repo_url=https%3A%2F%2Fgithub.com%2Facme%2Fterrible-playbook&branch=main",
    );

    expect(response.status).toBe(200);
    expect(response.body).toEqual({ valid: true });
    expect(authorizeRepositoryOperation).toHaveBeenCalledWith(
      "https://github.com/acme/terrible-playbook",
      "main",
      userCredentials,
      "read",
    );
  });
});
