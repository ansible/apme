import {
  normalizeApmeAiProviders,
  mergeApmeAiProviderLists,
} from "./aiProviders.js";
import type {
  ApmeAiEnginesResponse,
  ApmeAiProviderConfigureRequest,
} from "./aiProviders.js";
import type {
  ActivityDetail,
  ActivitySummary,
  AiAcceptanceEntry,
  AiModelInfo,
  HealthStatus,
  PaginatedResponse,
  RemediationRateEntry,
  SessionDetail,
  SessionSummary,
  SubmitResponse,
  TopViolation,
  TrendPoint,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import {
  ApiError,
  apiFetch,
  discardResponse,
  request,
  configRecord,
} from "./api_core.js";

/** Convert an API error into UI feedback, preferring useful Gateway details. */
export function apiErrorMessage(
  err: unknown,
  fallback = "Request failed",
): string {
  if (err instanceof ApiError) {
    const body = err.body;
    try {
      const parsed = JSON.parse(body) as {
        detail?: string | Array<{ msg?: string }>;
      };
      const detail = parsed.detail;
      if (typeof detail === "string" && detail.trim()) {
        return detail;
      }
      if (Array.isArray(detail)) {
        const messages = detail
          .map((item) => (typeof item?.msg === "string" ? item.msg : ""))
          .filter(Boolean);
        if (messages.length > 0) {
          return messages.join("; ");
        }
      }
    } catch {
      // Fall through to the raw body when JSON parsing fails.
    }
    if (body.trim()) {
      return body;
    }
  }
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return fallback;
}

/** Fetch Gateway health and reject responses that do not report `status: ok`. */
export function getHealth(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<HealthStatus> {
  return request<HealthStatus>("/health", undefined, adapter).then((health) => {
    if (!health || typeof health !== "object" || health.status !== "ok")
      throw new Error("Gateway health check did not report ok");
    return health;
  });
}

/** List scan sessions using limit and offset pagination. */
export function listSessions(
  limit = 50,
  offset = 0,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<SessionSummary>> {
  return request(
    `/sessions?limit=${limit}&offset=${offset}`,
    undefined,
    adapter,
  );
}

/** List activity records, optionally restricted to one session. */
export function listActivity(
  limit = 50,
  offset = 0,
  sessionId?: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<ActivitySummary>> {
  let url = `/activity?limit=${limit}&offset=${offset}`;
  if (sessionId) url += `&session_id=${sessionId}`;
  return request(url, undefined, adapter);
}

/** Fetch the activity detail for a scan. */
export function getActivity(
  scanId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ActivityDetail> {
  return request(`/activity/${encodeURIComponent(scanId)}`, undefined, adapter);
}

/** Delete an activity record by scan ID. */
export async function deleteActivity(
  scanId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/activity/${encodeURIComponent(scanId)}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}

/** Submit an activity to its project's operation workflow. */
export function submitActivity(
  projectId: string,
  activityId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<SubmitResponse> {
  return request(
    `/projects/${encodeURIComponent(projectId)}/operation/submit`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ activity_id: activityId }),
    },
    adapter,
  );
}

/** Fetch one session and its current scan state. */
export function getSession(
  sessionId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<SessionDetail> {
  return request(`/sessions/${sessionId}`, undefined, adapter);
}

/** Fetch the highest-frequency violations for the selected scope. */
export function getTopViolations(
  limit = 20,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<TopViolation[]> {
  return request(`/violations/top?limit=${limit}`, undefined, adapter);
}

/** Fetch the time series used by the session trend view. */
export function getSessionTrend(
  sessionId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<TrendPoint[]> {
  return request(`/sessions/${sessionId}/trend`, undefined, adapter);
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

/** List models available from configured AI providers. */
export function listAiModels(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<AiModelInfo[]> {
  return request(`/ai/models`, undefined, adapter);
}

/** Fetch provider settings, returning only public metadata because config may contain secrets. */
export async function getAiProviderSettings(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
) {
  const [providers, config] = await Promise.all([
    request<unknown>("/ai/providers", undefined, adapter),
    request<unknown>("/ai/config", undefined, adapter),
  ]);
  return mergeApmeAiProviderLists(
    normalizeApmeAiProviders(providers),
    normalizeApmeAiProviders(config),
  );
}

/** List AI engines supported by the Gateway. */
export function getAiEngines(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<ApmeAiEnginesResponse> {
  return request("/ai/engines", undefined, adapter);
}

/** Existing Portal configure + model merge, with visible partial-save failures. */
export async function saveAiProvider(
  id: string,
  configure: ApmeAiProviderConfigureRequest,
  models: string[],
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  if (!/^[A-Za-z0-9_-]+$/.test(id))
    throw new Error(
      "Provider name must contain only letters, numbers, underscores or hyphens",
    );
  const { baseUrl, ...configureFields } = configure;
  const configured = await apiFetch(
    `/ai/provider/${encodeURIComponent(id)}/configure`,
    {
      method: "POST",
      // `null` is this client API's clear sentinel, not an Abbenay configure field.
      body: JSON.stringify(baseUrl === null ? configureFields : configure),
      headers: { "Content-Type": "application/json" },
    },
    adapter,
  );
  try {
    if (!configured.ok)
      throw new ApiError(configured.status, await configured.text());
  } finally {
    await discardResponse(configured);
  }
  try {
    const config = configRecord(
      await request<unknown>("/ai/config", undefined, adapter),
    );
    const current = config.providers;
    if (
      current != null &&
      (typeof current !== "object" || Array.isArray(current))
    )
      throw new Error("Invalid provider configuration");
    const providers = { ...(current as Record<string, unknown> | undefined) };
    const previous = providers[id];
    const prior =
      previous && typeof previous === "object" && !Array.isArray(previous)
        ? previous
        : {};
    const modelOptions = (prior as Record<string, unknown>).models;
    const retainedModels =
      modelOptions &&
      typeof modelOptions === "object" &&
      !Array.isArray(modelOptions)
        ? (modelOptions as Record<string, unknown>)
        : {};
    const updatedProvider: Record<string, unknown> = {
      ...prior,
      engine: configure.engine,
      models: Object.fromEntries(
        models.map((model) => [
          model,
          Object.prototype.hasOwnProperty.call(retainedModels, model)
            ? retainedModels[model]
            : {},
        ]),
      ),
    };
    if (baseUrl === null) delete updatedProvider.base_url;
    else if (typeof baseUrl === "string" && baseUrl.length > 0)
      updatedProvider.base_url = baseUrl;
    Object.defineProperty(providers, id, {
      enumerable: true,
      configurable: true,
      writable: true,
      value: updatedProvider,
    });
    await request(
      "/ai/config",
      {
        method: "POST",
        body: JSON.stringify({
          location: "user",
          config: { ...config, providers },
        }),
        headers: { "Content-Type": "application/json" },
      },
      adapter,
    );
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw Object.assign(
      new Error(
        "Provider credentials were saved, but model configuration could not be saved. Refresh and retry the model update.",
      ),
      { cause: error },
    );
  }
}
