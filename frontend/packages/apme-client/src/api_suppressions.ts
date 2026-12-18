// Suppressions (ADR-055).
import type { CreateSuppressionRequest, SuppressionRecord } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { ApiError, apiFetch, discardResponse, request } from "./api_core.js";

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
