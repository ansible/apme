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

import { resolveGatewayBaseUrl } from "../common/index";
import type { ApmePortalSettingsStore } from "./apmePortalSettingsStore";
import { LoggerService } from "@backstage/backend-plugin-api";
import { Config } from "@backstage/config";
import { InputError } from "@backstage/errors";
import { validateRepoBranch } from "./branchLookup";
import type { ApmeHttpRequest } from "./router_types";

export const GALAXY_SERVER_NAME_RE = /^[A-Za-z0-9_-]+$/;

export function certificatePolicy(body: Record<string, unknown>): {
  validate_certs?: boolean | null;
} {
  if (!Object.prototype.hasOwnProperty.call(body, "validate_certs")) return {};
  if (body.validate_certs !== null && typeof body.validate_certs !== "boolean")
    throw new InputError("validate_certs must be boolean or null");
  return { validate_certs: body.validate_certs };
}

function scmTokenFromBody(body: unknown): string | undefined {
  if (!body || typeof body !== "object") {
    return undefined;
  }
  const raw = (body as { scm_token?: unknown }).scm_token;
  if (typeof raw !== "string") {
    return undefined;
  }
  const token = raw.trim();
  return token || undefined;
}

export function scmTokenFromRequest(req: ApmeHttpRequest): string | undefined {
  const raw =
    (req.headers["x-scm-token"] as string | undefined) ??
    (req.headers["x-github-token"] as string | undefined) ??
    (req.headers["x-gitlab-token"] as string | undefined);
  const token = raw?.trim();
  return token || undefined;
}

/** Caller-supplied SCM token used only to prove read access before an integration fallback. */
export function scmReadTokenFromRequest(
  req: ApmeHttpRequest,
): string | undefined {
  const header =
    (req.headers["x-scm-read-token"] as string | undefined) ??
    (req.headers["x-scm-user-token"] as string | undefined) ??
    (req.headers["x-scm-access-token"] as string | undefined);
  const headerToken = header?.trim();
  if (headerToken) return headerToken;
  const body = req.body;
  if (!body || typeof body !== "object") return undefined;
  const raw = (body as { scm_read_token?: unknown }).scm_read_token;
  if (typeof raw !== "string") return undefined;
  const token = raw.trim();
  return token || undefined;
}

export function explicitScmToken(req: ApmeHttpRequest): string | undefined {
  const header = scmTokenFromRequest(req);
  const body = scmTokenFromBody(req.body);
  if (header && body && header !== body) {
    throw new InputError(
      "Conflicting SCM credentials in request header and body",
    );
  }
  return header ?? body;
}

export async function ensureRepoBranchValid(
  rootConfig: Config,
  logger: LoggerService,
  repoUrl: string,
  branch: string | undefined,
  scmToken?: string,
) {
  const resolvedBranch = branch?.trim();
  if (!resolvedBranch) {
    throw new InputError("branch is required");
  }
  return validateRepoBranch({
    rootConfig,
    repoUrl,
    branch: resolvedBranch,
    scmToken,
    logger,
  });
}

export async function resolveEffectiveGatewayBaseUrlForRouter(
  portalSettingsStore: ApmePortalSettingsStore,
  configSnapshot: { baseUrl: string },
): Promise<string> {
  const store = await portalSettingsStore.read();
  return resolveGatewayBaseUrl({ store, configBaseUrl: configSnapshot.baseUrl })
    .effective;
}

export function outboundUrlOptionsForRouter(rootConfig: Config) {
  return {
    allowHttp:
      rootConfig.getOptionalBoolean("ansible.apme.allowHttpOutboundUrls") ??
      false,
    allowPrivateHosts:
      rootConfig.getOptionalBoolean("ansible.apme.allowPrivateOutboundUrls") ??
      false,
  };
}
