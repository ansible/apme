// Dashboard aggregates, statistics and active operations.
import type {
  AiAcceptanceEntry,
  DashboardSummary,
  ProjectRanking,
  RemediationRateEntry,
  TopViolation,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { ActiveOperation } from "./api_types.js";
import { request } from "./api_core.js";

/** Fetch aggregate counts and health for the dashboard. */
export function getDashboardSummary(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<DashboardSummary> {
  return request("/dashboard/summary", undefined, adapter);
}

/** Fetch project rankings for the dashboard. */
export function getDashboardRankings(
  sortBy = "health_score",
  order = "desc",
  limit = 10,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ProjectRanking[]> {
  return request(
    `/dashboard/rankings?sort_by=${sortBy}&order=${order}&limit=${limit}`,
    undefined,
    adapter,
  );
}

/** List currently running Gateway operations. */
export function getActiveOperations(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ActiveOperation[]> {
  return request("/operations/active", undefined, adapter);
}

/** Fetch the highest-frequency violations for the selected scope. */
export function getTopViolations(
  limit = 20,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<TopViolation[]> {
  return request(`/violations/top?limit=${limit}`, undefined, adapter);
}

/** Fetch remediation success and completion rates. */
export function getRemediationRates(
  limit = 20,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<RemediationRateEntry[]> {
  return request(`/stats/remediation-rates?limit=${limit}`, undefined, adapter);
}

/** Fetch AI proposal acceptance metrics. */
export function getAiAcceptance(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<AiAcceptanceEntry[]> {
  return request(`/stats/ai-acceptance`, undefined, adapter);
}
