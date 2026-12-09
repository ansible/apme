/*
 * Copyright Red Hat
 *
 * Licensed under the Apache License, Version 2.0 (the "License");
 * you may not use this file except in compliance with the License.
 * You may obtain a copy of the License at
 *
 *     http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software
 * distributed under the License is distributed on an "AS IS" BASIS,
 * WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 * See the License for the specific language governing permissions and
 * limitations under the License.
 */

import { ConfigReader } from "@backstage/config";
import { readApmeGitContentsSyncConfigs } from "./apmeSyncConfig";

function orgConfig(
  name: string,
  apme?: { enabled?: boolean; scanOnRegister?: boolean },
) {
  return { name, apme };
}

function gitContentsBlock({
  apmeEnabled = true,
  gitContentsEnabled,
  blockScanOnRegister,
  labels,
  orgs = [orgConfig("my-org", { enabled: true })],
}: {
  apmeEnabled?: boolean;
  gitContentsEnabled?: boolean;
  blockScanOnRegister?: boolean;
  labels?: string[];
  orgs?: ReturnType<typeof orgConfig>[];
}) {
  return {
    enabled: gitContentsEnabled,
    apme: { enabled: apmeEnabled, scanOnRegister: blockScanOnRegister, labels },
    providers: { github: [{ host: "github.com", orgs }] },
  };
}

function syncConfig(
  env: string,
  ansibleGitContents: ReturnType<typeof gitContentsBlock>,
  enabled = true,
) {
  return new ConfigReader({
    ansible: { apme: { enabled } },
    catalog: {
      providers: { rhaap: { [env]: { sync: { ansibleGitContents } } } },
    },
  });
}

describe("readApmeGitContentsSyncConfigs", () => {
  it("returns empty when ansible.apme.enabled is false", () => {
    expect(
      readApmeGitContentsSyncConfigs(
        syncConfig("prod", gitContentsBlock({}), false),
      ),
    ).toEqual([]);
  });

  it("returns empty when no rhaap providers exist", () => {
    const config = new ConfigReader({ ansible: { apme: { enabled: true } } });
    expect(readApmeGitContentsSyncConfigs(config)).toEqual([]);
  });

  it("skips envs without enabled apme block", () => {
    const gitContents = gitContentsBlock({ apmeEnabled: false });
    expect(
      readApmeGitContentsSyncConfigs(syncConfig("prod", gitContents)),
    ).toEqual([]);
  });

  it("reads org scopes only when org.apme.enabled is explicitly true", () => {
    const gitContents = gitContentsBlock({
      blockScanOnRegister: false,
      labels: ["ansible"],
      orgs: [
        orgConfig("org-a", { enabled: true }),
        orgConfig("org-b", { enabled: true, scanOnRegister: true }),
        orgConfig("org-c"),
        orgConfig("org-d", { enabled: false }),
      ],
    });

    expect(
      readApmeGitContentsSyncConfigs(syncConfig("stage", gitContents)),
    ).toEqual([
      {
        env: "stage",
        enabled: true,
        scanOnRegister: false,
        maxPerRun: 10,
        labels: ["ansible"],
        schedule: undefined,
        orgs: [
          {
            env: "stage",
            provider: "github",
            host: "github.com",
            organization: "org-a",
            scanOnRegister: false,
            labels: ["ansible"],
          },
          {
            env: "stage",
            provider: "github",
            host: "github.com",
            organization: "org-b",
            scanOnRegister: true,
            labels: ["ansible"],
          },
        ],
      },
    ]);
  });

  it("defaults scanOnRegister to false and maxPerRun to 10", () => {
    const gitContents = gitContentsBlock({
      orgs: [orgConfig("pilot-org", { enabled: true })],
    });

    expect(
      readApmeGitContentsSyncConfigs(syncConfig("prod", gitContents)),
    ).toMatchObject([{ scanOnRegister: false, maxPerRun: 10 }]);
  });

  it("skips gitContents blocks with enabled false", () => {
    const gitContents = gitContentsBlock({ gitContentsEnabled: false });

    expect(
      readApmeGitContentsSyncConfigs(syncConfig("prod", gitContents)),
    ).toEqual([]);
  });
});
