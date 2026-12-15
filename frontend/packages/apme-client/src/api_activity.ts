// Activity records.
import type {
  ActivityDetail,
  ActivitySummary,
  PaginatedResponse,
  SubmitResponse,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { apiFetch, discardResponse, request } from "./api_core.js";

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
