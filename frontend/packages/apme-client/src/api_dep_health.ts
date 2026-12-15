// Dependency health (ADR-051).
import type { DepHealthSummary } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { request } from "./api_core.js";

/** Fetch aggregate dependency health counts. */
export function getDepHealthSummary(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<DepHealthSummary> {
  return request("/dep-health", undefined, adapter);
}

/** Fetch dependency health findings for one project. */
export function getProjectDepHealth(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<DepHealthSummary> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/dep-health`,
    undefined,
    adapter,
  );
}
