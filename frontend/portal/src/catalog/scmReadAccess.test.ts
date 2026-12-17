/*
 * Copyright Red Hat
 */

import { ConfigReader } from "@backstage/config";
import { NotAllowedError } from "@backstage/errors";
import { ScmClientFactory } from "@ansible/portal-plugin-node";
import { assertUserScmReadAccess } from "./scmReadAccess";

jest.mock("@ansible/portal-plugin-node", () => ({
  ...jest.requireActual("@ansible/portal-plugin-node"),
  ScmClientFactory: jest.fn(),
}));

const MockScmClientFactory = ScmClientFactory as jest.MockedClass<
  typeof ScmClientFactory
>;

describe("assertUserScmReadAccess", () => {
  const logger = {
    debug: jest.fn(),
    info: jest.fn(),
    warn: jest.fn(),
    error: jest.fn(),
    child: jest.fn(),
  };
  logger.child.mockReturnValue(logger);
  const rootConfig = new ConfigReader({
    integrations: {
      github: [{ host: "github.com" }],
      gitlab: [
        {
          host: "gitlab.example.com",
          apiBaseUrl: "https://gitlab.example.com/api/v4",
        },
      ],
    },
  });
  const repositoryExists = jest.fn();
  const createClient = jest.fn();

  beforeEach(() => {
    jest.clearAllMocks();
    repositoryExists.mockResolvedValue(true);
    createClient.mockResolvedValue({ repositoryExists });
    MockScmClientFactory.mockImplementation(
      () =>
        ({
          createClient,
        }) as never,
    );
  });

  it("checks the repository with the caller token", async () => {
    await expect(
      assertUserScmReadAccess({
        rootConfig,
        logger: logger as never,
        repoUrl: "https://gitlab.example.com/acme/team/playbooks",
        token: " user-token ",
      }),
    ).resolves.toBeUndefined();
    expect(MockScmClientFactory).toHaveBeenCalledWith({
      rootConfig,
      logger,
    });
    expect(createClient).toHaveBeenCalledWith(
      expect.objectContaining({
        scmProvider: "gitlab",
        host: "gitlab.example.com",
        organization: "acme/team",
        repository: "playbooks",
        token: "user-token",
      }),
    );
    expect(repositoryExists).toHaveBeenCalledWith("acme/team", "playbooks");
  });

  it.each([undefined, "", "   "])(
    "denies access without a caller token (%j)",
    async (token) => {
      await expect(
        assertUserScmReadAccess({
          rootConfig,
          logger: logger as never,
          repoUrl: "https://github.com/acme/repo",
          token,
        }),
      ).rejects.toThrow(NotAllowedError);
      expect(MockScmClientFactory).not.toHaveBeenCalled();
    },
  );

  it("denies inaccessible repositories", async () => {
    repositoryExists.mockResolvedValue(false);
    await expect(
      assertUserScmReadAccess({
        rootConfig,
        logger: logger as never,
        repoUrl: "https://github.com/acme/repo",
        token: "user-token",
      }),
    ).rejects.toThrow("cannot read this repository in SCM");
    expect(logger.debug).toHaveBeenCalledWith(
      "SCM read access denied for github.com/acme/repo",
    );
  });

  it("fails closed and logs details for SCM client failures", async () => {
    repositoryExists.mockRejectedValue(new Error("network down"));
    await expect(
      assertUserScmReadAccess({
        rootConfig,
        logger: logger as never,
        repoUrl: "https://github.com/acme/repo",
        token: "user-token",
      }),
    ).rejects.toThrow("could not be verified");
    expect(logger.warn).toHaveBeenCalledWith(
      "SCM read access verification failed for github.com/acme/repo: network down",
    );
    expect(logger.warn).not.toHaveBeenCalledWith(
      expect.stringContaining("user-token"),
    );
  });
});
