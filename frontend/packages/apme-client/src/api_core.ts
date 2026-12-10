import type { RuleDetail } from "./types.js";
import { apmeApiUrl, getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import type { RuleApiRow } from "./api_types.js";

// NOTE (#447): adapter resolution is injectable per call. `apiFetch` and
// `request` take an optional trailing `ApmeApiAdapter` (module default
// otherwise). All exported helpers accept the same optional adapter for
// React callers under `ApmeApiProvider`; pass `useApmeApi()` from components.
// Module defaults remain for non-React callers and tests (`setApmeApiAdapter()`).

/** Error thrown for non-2xx Gateway responses, carrying status and raw body. */
export class ApiError extends Error {
  status: number;
  body: string;
  constructor(status: number, body: string) {
    super(`${status}: ${body}`);
    this.status = status;
    this.body = body;
  }
}

/** Fetch a Gateway API path via the given adapter and return the raw Response. */
export async function apiFetch(
  path: string,
  init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<Response> {
  const { fetch: doFetch } = adapter;
  return doFetch(apmeApiUrl(path, adapter), init);
}

/** Cancel (and otherwise discard) a response body without reading it. */
export async function discardResponse(response: Response): Promise<void> {
  await response.body?.cancel().catch(() => undefined);
}

/** Fetch a Gateway API path and parse the JSON body, throwing {@link ApiError} on failure. */
export async function request<T>(
  path: string,
  init?: Omit<RequestInit, "headers"> & { headers?: Record<string, string> },
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<T> {
  const { headers: extraHeaders, ...rest } = init ?? {};
  const res = await apiFetch(
    path,
    {
      ...rest,
      headers: { Accept: "application/json", ...extraHeaders },
    },
    adapter,
  );
  if (!res.ok) {
    const text = await res.text();
    throw new ApiError(res.status, text);
  }
  return res.json() as Promise<T>;
}

/** Coerce an AI configuration response (optionally `{config: ...}`-wrapped) to a record. */
export function configRecord(raw: unknown): Record<string, unknown> {
  if (!raw || typeof raw !== "object" || Array.isArray(raw))
    throw new Error("Invalid AI configuration response");
  const root = "config" in raw ? raw.config : raw;
  if (!root || typeof root !== "object" || Array.isArray(root))
    throw new Error("Invalid AI configuration response");
  return root as Record<string, unknown>;
}

/** Map a Gateway rule-catalog row onto the UI-facing {@link RuleDetail} shape. */
export function mapRuleApiToDetail(r: RuleApiRow): RuleDetail {
  return {
    rule_id: r.rule_id,
    default_severity: r.default_severity_label,
    effective_severity: r.resolved_severity_label,
    default_severity_int: r.default_severity ?? 1,
    effective_severity_int: r.resolved_severity ?? 1,
    category: r.category,
    source: r.source,
    description: r.description,
    scope: String(r.scope),
    enabled: r.resolved_enabled,
    enforced: r.override?.enforced ?? false,
    has_override: r.override != null,
    registered_at: r.registered_at,
  };
}
