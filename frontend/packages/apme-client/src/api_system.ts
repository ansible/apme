// Error formatting, Gateway health and feature flags.
import type { HealthStatus } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { ApiError, request } from "./api_core.js";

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

/** Fetch the Gateway health report, including degraded component statuses. */
export function getHealth(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<HealthStatus> {
  return request<HealthStatus>("/health", undefined, adapter).then((health) => {
    if (health?.status !== "ok" && health?.status !== "degraded") {
      throw new Error("Gateway returned an invalid health status");
    }
    return health;
  });
}

/** Check whether user feedback collection is enabled. */
export function getFeedbackEnabled(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<{ enabled: boolean }> {
  return request("/feedback/enabled", undefined, adapter);
}
