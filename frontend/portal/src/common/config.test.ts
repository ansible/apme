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
import {
  getApmeConfig,
  isApmeEnabled,
  isApmePublishViaGateway,
} from "./config";

function apmeConfig(
  overrides: {
    enabled?: boolean;
    baseUrl?: string;
    publishViaGateway?: boolean;
    submitTimeoutMs?: number;
  } = {},
) {
  return new ConfigReader({
    ansible: { apme: { baseUrl: "http://localhost:8080", ...overrides } },
  });
}

describe("getApmeConfig", () => {
  it("returns disabled defaults when no apme config exists", () => {
    expect(getApmeConfig(new ConfigReader({}))).toEqual({
      enabled: false,
      baseUrl: "http://localhost:8080",
      checkSSL: false,
      publishViaGateway: false,
      submitTimeoutMs: 300_000,
      targetAnsibleCoreVersion: "2.16",
      portalSettingsPath: undefined,
    });
  });

  it("returns config from ansible.apme section with trailing slash trimmed", () => {
    const config = apmeConfig({
      enabled: true,
      baseUrl: "https://apme.example.com/",
    });
    expect(getApmeConfig(config)).toEqual({
      enabled: true,
      baseUrl: "https://apme.example.com",
      checkSSL: true,
      publishViaGateway: true,
      submitTimeoutMs: 300_000,
      targetAnsibleCoreVersion: "2.16",
      portalSettingsPath: undefined,
    });
  });

  it("defaults checkSSL to true when not specified", () => {
    expect(getApmeConfig(apmeConfig()).checkSSL).toBe(true);
  });

  it("defaults publishViaGateway to true when omitted", () => {
    const config = apmeConfig({ enabled: true });
    expect(getApmeConfig(config).publishViaGateway).toBe(true);
    expect(isApmePublishViaGateway(config)).toBe(true);
  });

  it("honors explicit publishViaGateway false", () => {
    expect(
      getApmeConfig(apmeConfig({ publishViaGateway: false })).publishViaGateway,
    ).toBe(false);
  });

  it("defaults submitTimeoutMs to 5 minutes when omitted", () => {
    expect(getApmeConfig(apmeConfig()).submitTimeoutMs).toBe(300_000);
  });

  it("honors explicit submitTimeoutMs", () => {
    expect(
      getApmeConfig(apmeConfig({ submitTimeoutMs: 120_000 })).submitTimeoutMs,
    ).toBe(120_000);
  });

  it("rejects non-positive submitTimeoutMs and falls back to default", () => {
    expect(
      getApmeConfig(apmeConfig({ submitTimeoutMs: 0 })).submitTimeoutMs,
    ).toBe(300_000);
  });
});

describe("isApmeEnabled", () => {
  it("returns true only when enabled flag is set", () => {
    expect(isApmeEnabled(apmeConfig({ enabled: true }))).toBe(true);
  });
});
