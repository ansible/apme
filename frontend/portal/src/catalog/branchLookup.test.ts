/*
 * Copyright Red Hat
 */

import { ConfigReader } from "@backstage/config";
import { InputError } from "@backstage/errors";
import {
  isPublicGitHubRepository,
  lastPathSegment,
  parseGitRepoUrl,
  validateRepoBranch,
} from "./branchLookup";

describe("branchLookup", () => {
  it("accepts only explicitly public GitHub metadata obtained without credentials", async () => {
    const request = jest
      .spyOn(global, "fetch")
      .mockResolvedValueOnce(new Response(JSON.stringify({ private: false })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ private: true })))
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    try {
      const githubUrl = "https://github.com/acme/repo.git";
      await expect(isPublicGitHubRepository(githubUrl)).resolves.toBe(true);
      await expect(isPublicGitHubRepository(githubUrl)).resolves.toBe(false);
      await expect(isPublicGitHubRepository(githubUrl)).resolves.toBe(false);
      await expect(
        isPublicGitHubRepository("https://gitlab.com/acme/repo"),
      ).resolves.toBe(false);
      expect(request).toHaveBeenCalledTimes(3);
      expect(request).toHaveBeenCalledWith(
        "https://api.github.com/repos/acme/repo",
        expect.objectContaining({
          headers: { Accept: "application/vnd.github+json" },
          redirect: "manual",
        }),
      );
    } finally {
      request.mockRestore();
    }
  });

  describe("parseGitRepoUrl", () => {
    it("parses GitHub URLs", () => {
      expect(
        parseGitRepoUrl("https://github.com/craig-br/ans-tower-devsecops.git"),
      ).toEqual({
        provider: "github",
        host: "github.com",
        owner: "craig-br",
        repo: "ans-tower-devsecops",
      });
    });

    it("parses GitLab group URLs", () => {
      expect(
        parseGitRepoUrl("https://gitlab.com/my-group/subgroup/my-repo"),
      ).toEqual({
        provider: "gitlab",
        host: "gitlab.com",
        owner: "my-group/subgroup",
        repo: "my-repo",
      });
    });

    it("throws for invalid URLs", () => {
      expect(() => parseGitRepoUrl("not-a-url")).toThrow(InputError);
      expect(() =>
        parseGitRepoUrl("https://github.bad.test/acme/repo"),
      ).toThrow(/configured SCM integration/);
      expect(() => parseGitRepoUrl("http://github.com/acme/repo")).toThrow(
        /HTTPS/,
      );
    });

    it("returns an empty last path segment for empty lists", () => {
      expect(lastPathSegment([])).toBe("");
      expect(lastPathSegment(["group", "repo"])).toBe("repo");
    });
  });

  describe("validateRepoBranch", () => {
    const rootConfig = new ConfigReader({
      integrations: {
        github: [{ host: "github.com", token: "test-token" }],
      },
    });

    beforeEach(() => {
      global.fetch = jest.fn();
    });

    it("passes when the branch exists", async () => {
      (global.fetch as jest.Mock)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({ default_branch: "master" }),
        })
        .mockResolvedValueOnce({ ok: true, status: 200 });

      await expect(
        validateRepoBranch({
          rootConfig,
          repoUrl: "https://github.com/craig-br/ans-tower-devsecops",
          branch: "master",
        }),
      ).resolves.toBe("github");
      expect(global.fetch).toHaveBeenNthCalledWith(
        1,
        expect.any(String),
        expect.objectContaining({ redirect: "manual" }),
      );
      expect(global.fetch).toHaveBeenNthCalledWith(
        2,
        expect.any(String),
        expect.objectContaining({ redirect: "manual" }),
      );
    });

    it("throws when the branch does not exist", async () => {
      (global.fetch as jest.Mock)
        .mockResolvedValueOnce({
          ok: true,
          status: 200,
          json: async () => ({ default_branch: "master" }),
        })
        .mockResolvedValueOnce({ ok: false, status: 404 });

      await expect(
        validateRepoBranch({
          rootConfig,
          repoUrl: "https://github.com/craig-br/ans-tower-devsecops",
          branch: "main",
        }),
      ).rejects.toThrow("Requested branch is unavailable");
    });

    it("does not expose SCM status when metadata cannot be loaded", async () => {
      (global.fetch as jest.Mock).mockResolvedValueOnce({
        ok: false,
        status: 403,
      });

      await expect(
        validateRepoBranch({
          rootConfig,
          repoUrl: "https://github.com/acme-scm/apme",
          branch: "main",
          scmToken: "bad-token",
        }),
      ).rejects.toThrow(/Could not validate this repository/);
      expect(global.fetch).toHaveBeenCalledTimes(1);
      expect(global.fetch).toHaveBeenCalledWith(
        expect.any(String),
        expect.objectContaining({ redirect: "manual" }),
      );
    });

    it("rejects an unconfigured host before making a network request", async () => {
      await expect(
        validateRepoBranch({
          rootConfig,
          repoUrl: "https://github.evil.test/acme/repo",
          branch: "main",
        }),
      ).rejects.toThrow(/configured SCM integration/);
      expect(global.fetch).not.toHaveBeenCalled();
    });
  });
});
