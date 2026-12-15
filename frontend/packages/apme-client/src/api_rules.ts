// Rule catalog, overrides and statistics.
import type { RuleDetail, RuleOverrideRequest, RuleStats } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { RuleApiRow } from "./api_types.js";
import { ApiError, apiFetch, request, mapRuleApiToDetail } from "./api_core.js";

/** List rules with their configured severity and enablement state. */
export function listRules(
  params?: {
    category?: string;
    source?: string;
    enabled_only?: boolean;
  },
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<RuleDetail[]> {
  const sp = new URLSearchParams();
  if (params?.category) sp.set("category", params.category);
  if (params?.source) sp.set("source", params.source);
  if (params?.enabled_only === true) sp.set("enabled_only", "true");
  const q = sp.toString();
  return request<RuleApiRow[]>(
    `/rules${q ? `?${q}` : ""}`,
    undefined,
    adapter,
  ).then((rows) => rows.map(mapRuleApiToDetail));
}

/** Fetch a rule and its current override configuration. */
export function getRule(
  ruleId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<RuleDetail> {
  return request<RuleApiRow>(
    `/rules/${encodeURIComponent(ruleId)}`,
    undefined,
    adapter,
  ).then(mapRuleApiToDetail);
}

/** Save an override for one rule. */
export async function updateRuleConfig(
  ruleId: string,
  config: RuleOverrideRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/rules/${encodeURIComponent(ruleId)}/config`,
    {
      method: "PUT",
      headers: {
        Accept: "application/json",
        "Content-Type": "application/json",
      },
      body: JSON.stringify(config),
    },
    adapter,
  );
  if (!res.ok) {
    const text = await res.text();
    throw new ApiError(res.status, text);
  }
  await res.text();
}

/** Remove the override for one rule. */
export async function deleteRuleConfig(
  ruleId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/rules/${encodeURIComponent(ruleId)}/config`,
    { method: "DELETE", headers: { Accept: "application/json" } },
    adapter,
  );
  if (!res.ok) {
    const text = await res.text();
    throw new ApiError(res.status, text);
  }
  await res.text();
}

/** Fetch rule statistics for the current reporting period. */
export function getRuleStats(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<RuleStats> {
  return request("/rules/stats", undefined, adapter);
}
