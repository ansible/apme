/*
 * Copyright Red Hat
 */

import { Entity } from "@backstage/catalog-model";
import {
  defaultBranchFromEntity,
  normalizeRepoUrl,
  projectLookupKey,
  projectLookupKeyFromEntity,
  projectNameFromRepoUrl,
} from "./repositoryIdentity";

describe("catalogEntity", () => {
  it.each([
    ["", "repository"],
    ["solo", "solo"],
    ["org/repo", "org/repo"],
    ["https://github.com/org/repo.git/", "org/repo"],
  ])("derives a project name from %p", (url, expected) => {
    expect(projectNameFromRepoUrl(url)).toBe(expected);
  });
  const gitEntity = (branch?: string): Entity => ({
    apiVersion: "backstage.io/v1alpha1",
    kind: "Component",
    metadata: {
      name: "terrible-playbook-main",
      annotations: {
        "backstage.io/source-location":
          "url:https://github.com/acme/terrible-playbook.git",
      },
    },
    spec: {
      type: "git-repository",
      repository_default_branch: branch,
    },
  });

  it("builds a stable project lookup key from repo URL and branch", () => {
    expect(
      projectLookupKey("https://github.com/acme/terrible-playbook.git", "main"),
    ).toBe("https://github.com/acme/terrible-playbook#main");
    expect(
      projectLookupKey("https://github.com/acme/terrible-playbook", "backup"),
    ).toBe("https://github.com/acme/terrible-playbook#backup");
  });

  it("defaults branch to main when omitted", () => {
    expect(projectLookupKey("https://github.com/acme/repo")).toBe(
      "https://github.com/acme/repo#main",
    );
  });

  it("keeps the port and branch for an on-premises repository", () => {
    const entity = gitEntity("portal-finding");
    entity.metadata.annotations!["backstage.io/source-location"] =
      "url:https://Git.EXAMPLE:8443/acme/fixture.git";
    expect(projectLookupKeyFromEntity(entity)).toBe(
      "https://git.example:8443/acme/fixture#portal-finding",
    );
    expect(projectLookupKeyFromEntity(entity)).not.toBe(
      projectLookupKey("https://git.example/acme/fixture", "portal-finding"),
    );
  });

  it.each([
    [
      "https://Git.EXAMPLE:8443/Team/Subgroup/Repo-A.git",
      "https://git.example:8443/Team/Subgroup/Repo-A",
    ],
    [
      "https://git.example:8443/Team/Subgroup/Repo-B/-/tree/main",
      "https://git.example:8443/Team/Subgroup/Repo-B",
    ],
    [
      "https://github.com/Org/Repo/blob/main/site.yml",
      "https://github.com/Org/Repo",
    ],
    [
      "https://github.com/Org/Repo/blob/main/roles/-/tasks/main.yml",
      "https://github.com/Org/Repo",
    ],
  ])("preserves the clone identity in %s", (source, clone) => {
    const entity = gitEntity("main");
    entity.metadata.annotations!["backstage.io/source-location"] =
      `url:${source}`;
    expect(projectLookupKeyFromEntity(entity)).toBe(projectLookupKey(clone));
  });

  it.each([
    ["github", "acme/repo/tree/main", "acme/repo"],
    ["github", "acme/repo/blob/main/site.yml", "acme/repo"],
    ["gitlab", "acme/team/tree/repo/-/tree/main", "acme/team/tree/repo"],
    ["gitlab", "acme/team/blob/repo", "acme/team/blob/repo"],
  ])(
    "uses the %s catalog provider to resolve %s",
    (provider, source, clone) => {
      const entity = gitEntity("main");
      entity.metadata.annotations = {
        "ansible.io/scm-provider": provider,
        "backstage.io/source-location": `url:https://scm.example:8443/${source}`,
      };
      expect(projectLookupKeyFromEntity(entity)).toBe(
        `https://scm.example:8443/${clone}#main`,
      );
    },
  );

  it("strips userinfo and default ports while preserving the scheme", () => {
    expect(normalizeRepoUrl("https://user@git.example:443/Acme/Repo.git")).toBe(
      "https://git.example/Acme/Repo",
    );
    expect(normalizeRepoUrl("http://git.example:80/Acme/Repo.git")).toBe(
      "http://git.example/Acme/Repo",
    );
  });

  it("reads default branch from entity spec", () => {
    expect(defaultBranchFromEntity(gitEntity("backup"))).toBe("backup");
    expect(defaultBranchFromEntity(gitEntity())).toBe("main");
  });

  it("derives project lookup key from catalog entity", () => {
    expect(projectLookupKeyFromEntity(gitEntity("backup"))).toBe(
      "https://github.com/acme/terrible-playbook#backup",
    );
  });

  it("returns null when entity has no repo URL", () => {
    const entity: Entity = {
      apiVersion: "backstage.io/v1alpha1",
      kind: "Component",
      metadata: { name: "no-repo" },
      spec: { type: "git-repository" },
    };
    expect(projectLookupKeyFromEntity(entity)).toBeNull();
  });
});
