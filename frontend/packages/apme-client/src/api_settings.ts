// Deployment settings: Galaxy servers (ADR-045) and Git requirements.
import type {
  CreateGalaxyServerRequest,
  GalaxyServer,
  UpdateGalaxyServerRequest,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { apiFetch, discardResponse, request } from "./api_core.js";

/** List configured Galaxy servers. */
export function listGalaxyServers(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<GalaxyServer[]> {
  return request("/settings/galaxy-servers", undefined, adapter);
}

/** Add a Galaxy server configuration. */
export function createGalaxyServer(
  body: CreateGalaxyServerRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<GalaxyServer> {
  return request(
    "/settings/galaxy-servers",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    adapter,
  );
}

/** Update a Galaxy server configuration. */
export function updateGalaxyServer(
  serverId: number,
  body: UpdateGalaxyServerRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<GalaxyServer> {
  return request(
    `/settings/galaxy-servers/${serverId}`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    adapter,
  );
}

/** Delete a Galaxy server and dispose of the mutation response body. */
export async function deleteGalaxyServer(
  serverId: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/settings/galaxy-servers/${serverId}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}

/** Read the deployment-wide policy for Git role and collection requirements. */
export function getGitRequirementsPolicy(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<{ enabled: boolean }> {
  return request("/settings/git-requirements", undefined, adapter);
}

/** Enable or disable Git requirements for project operations. */
export function setGitRequirementsPolicy(
  enabled: boolean,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<{ enabled: boolean }> {
  return request(
    "/settings/git-requirements",
    {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled }),
    },
    adapter,
  );
}
