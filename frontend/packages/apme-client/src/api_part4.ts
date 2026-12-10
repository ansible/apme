import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { apiFetch, discardResponse, request } from "./api_core.js";

/** Delete one notification. */
export async function deleteNotification(
  id: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/${id}`,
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
