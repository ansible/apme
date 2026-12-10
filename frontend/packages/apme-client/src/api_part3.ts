import type {
  CreateGalaxyServerRequest,
  CreateSuppressionRequest,
  DepHealthSummary,
  GalaxyServer,
  NotificationItem,
  PaginatedResponse,
  RuleDetail,
  RuleOverrideRequest,
  RuleStats,
  SuppressionRecord,
  UpdateGalaxyServerRequest,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { RuleApiRow } from "./api_types.js";
import {
  ApiError,
  apiFetch,
  discardResponse,
  request,
  mapRuleApiToDetail,
} from "./api_core.js";

// ── Dependency health (ADR-051) ─────────────────────────────────────────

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

// ── Galaxy server settings (ADR-045) ────────────────────────────────────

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

// ── Suppressions (ADR-055) ──────────────────────────────────────────────

/** List suppression records, optionally filtered by scope. */
export function listSuppressions(
  scope?: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<SuppressionRecord[]> {
  const params = scope ? `?scope=${encodeURIComponent(scope)}` : "";
  return request(`/suppressions${params}`, undefined, adapter);
}

/** Create a suppression record. */
export function createSuppression(
  body: CreateSuppressionRequest,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<SuppressionRecord> {
  return request(
    "/suppressions",
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    },
    adapter,
  );
}

/** Delete a suppression record by its numeric ID. */
export async function deleteSuppression(
  id: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/suppressions/${id}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!res.ok) {
      const text = await res.text();
      throw new ApiError(res.status, text);
    }
  } finally {
    await discardResponse(res);
  }
}

// ── Feedback (POC) ─────────────────────────────────────────────────────

/** Check whether user feedback collection is enabled. */
export function getFeedbackEnabled(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<{ enabled: boolean }> {
  return request("/feedback/enabled", undefined, adapter);
}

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

// ── Notifications ───────────────────────────────────────────────────────

/** List notifications, optionally limited to unread entries. */
export function listNotifications(
  limit = 50,
  offset = 0,
  unreadOnly = false,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<NotificationItem>> {
  let url = `/notifications?limit=${limit}&offset=${offset}`;
  if (unreadOnly) url += "&unread_only=true";
  return request(url, undefined, adapter);
}

/** Mark a notification as read. */
export async function markNotificationRead(
  id: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/${id}/read`,
    { method: "PATCH" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}

/** Mark every notification as read. */
export async function markAllNotificationsRead(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/read-all`,
    { method: "POST" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}
