// Scan sessions.
import type {
  PaginatedResponse,
  SessionDetail,
  SessionSummary,
  TrendPoint,
} from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { request } from "./api_core.js";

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

/** Fetch one session and its current scan state. */
export function getSession(
  sessionId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<SessionDetail> {
  return request(`/sessions/${sessionId}`, undefined, adapter);
}

/** Fetch the time series used by the session trend view. */
export function getSessionTrend(
  sessionId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<TrendPoint[]> {
  return request(`/sessions/${sessionId}/trend`, undefined, adapter);
}
