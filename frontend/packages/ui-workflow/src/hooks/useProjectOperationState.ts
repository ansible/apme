/**
 * SSE hook for real-time project operation state (ADR-052).
 *
 * Connects to GET …/projects/{id}/operation/events via **fetch + stream**
 * (adapter.fetch) so authenticated hosts (Portal Bearer) work. On connect
 * receives a full snapshot, then applies delta events. Reconnects on
 * disconnect while the operation is non-terminal (Gateway closes the
 * stream after terminal statuses). Returns null when no operation is active.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import type { Dispatch, SetStateAction } from "react";
import {
  apmeApiUrl,
  getApmeApiAdapter,
  useApmeApi,
  type ApmeApiAdapter,
} from "../api/apmeApiAdapter";
import { readSseStream, type SseEvent } from "../api/sseFetch";
import { withRequestTimeout } from "../api/withRequestTimeout";
import type {
  OperationProgress,
  OperationProposal,
  OperationResult,
} from "../types/operation";

export type ProjectOperationStatus =
  | "queued"
  | "cloning"
  | "scanning"
  | "assessed"
  | "awaiting_ai_triage"
  | "awaiting_approval"
  | "applying"
  | "completed"
  | "submitting_pr"
  | "pr_submitted"
  | "failed"
  | "expired"
  | "cancelled";

const TERMINAL_STATUSES = new Set<ProjectOperationStatus>([
  "completed",
  "pr_submitted",
  "failed",
  "expired",
  "cancelled",
]);

/** Non-terminal statuses where Activity can offer Resume / Start over. */
export const LIVE_OPERATION_STATUSES = new Set<ProjectOperationStatus>([
  "queued",
  "cloning",
  "scanning",
  "assessed",
  "awaiting_ai_triage",
  "awaiting_approval",
  "applying",
  "submitting_pr",
]);

/**
 * Gateway wire shape for operation progress. Shares field names/types with
 * the `OperationProgress` contract so renames propagate at compile time;
 * `timestamp` arrives as an ISO string (panels convert to epoch ms), and
 * the Gateway may attach AI budget fields the shared view type omits.
 * (Shared optional additions flow in silently — review Gateway payload
 * changes, don't rely on the compiler alone.)
 */
export interface ProgressEntry
  extends Omit<OperationProgress, "timestamp" | "progress" | "level"> {
  timestamp: string;
  progress?: number | null;
  level?: number | null;
  budget_seconds?: number | null;
  ai_completed?: number | null;
  ai_total?: number | null;
}

/**
 * Gateway wire shape for proposals. Field-for-field identical to the
 * shared `OperationProposal` contract — aliased so panel components and
 * the SSE hook cannot drift.
 */
export type Proposal = OperationProposal;

/**
 * Gateway wire shape for operation results. Shares field names/types with
 * the `OperationResult` contract, plus engine payload the result card does
 * not display (fixed violation detail, patch diffs). The Gateway omits
 * `ai_candidate`; panels fall back to `ai_proposed` for that cell, and a
 * Gateway-sent `ai_candidate` is not surfaced — extend here if needed.
 */
export interface OperationResultData
  extends Omit<OperationResult, "ai_candidate" | "remediated_count"> {
  remediated_count: number;
  fixed_violations: Array<Record<string, unknown>>;
  patches: Array<{ file: string; diff: string }>;
}

export interface AssessFinding {
  rule_id: string;
  severity?: string;
  message: string;
  file: string;
  line?: number | null;
  path?: string;
  /** ContentGraph NodeType (task, block, play, …); empty when not graph-backed. */
  node_type?: string;
  remediation_class?: number;
  source?: string;
  original_yaml?: string;
  fixed_yaml?: string;
  co_fixes?: string[];
  /** File line where the node YAML snippet starts (maps ``line`` into the snippet). */
  node_line_start?: number | null;
  /** Human/gate decision from durable activity (ADR-062). */
  review_status?: string | null;
}

/** Map a file-absolute finding line into 1-based snippet line numbers. */
export function snippetHighlightLine(
  fileLine: number | null | undefined,
  nodeLineStart: number | null | undefined,
  snippetLineCount: number,
): number | null {
  if (fileLine == null || fileLine < 1 || snippetLineCount < 1) {
    return null;
  }
  // Without node_line_start we cannot safely map absolute file lines into the
  // snippet — fall through to message-based refine instead of guessing.
  if (nodeLineStart == null || nodeLineStart < 1) {
    return null;
  }
  const rel = fileLine - nodeLineStart + 1;
  if (rel < 1 || rel > snippetLineCount) {
    return null;
  }
  return rel;
}

const _HIGHLIGHT_STOPWORDS = new Set([
  'the',
  'and',
  'for',
  'with',
  'from',
  'that',
  'this',
  'should',
  'have',
  'has',
  'are',
  'was',
  'use',
  'using',
  'into',
  'your',
  'when',
  'without',
  'avoid',
  'consider',
  'missing',
  'found',
  'play',
  'task',
  'role',
  'file',
  'name',
  'value',
  'true',
  'false',
  'null',
  'instead',
  'collection',
  'module',
  'variable',
  'variables',
  'deprecated',
  'setting',
  'output',
]);

function _escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

/**
 * Find a 1-based snippet line by matching distinctive tokens from the
 * finding message (quoted strings, paths, FQCNs, YAML keys named in the
 * message). No rule-id-specific lookups.
 *
 * Many rules stamp ``line`` as the node start, so the file-line mapping
 * alone always lands on snippet line 1; this recovers a better target when
 * the message itself names the offending content.
 */
export function refineHighlightFromMessage(
  snippet: string,
  message: string,
): number | null {
  if (!snippet.trim() || !message.trim()) {
    return null;
  }
  const lines = snippet.replace(/\n$/, '').split('\n');
  if (lines.length === 0) {
    return null;
  }

  const tokens: string[] = [];
  for (const m of message.matchAll(/`([^`]+)`|"([^"]+)"|'([^']+)'/g)) {
    const t = m[1] || m[2] || m[3];
    if (t && t.length >= 2) {
      tokens.push(t);
    }
  }
  for (const m of message.matchAll(/\/[\w./-]{4,}/g)) {
    tokens.push(m[0]);
  }
  const afterColon = message.match(
    /:\s*([A-Za-z_][\w]*(?:\s*,\s*[A-Za-z_][\w]*)+)/,
  );
  if (afterColon?.[1]) {
    for (const part of afterColon[1].split(',')) {
      const t = part.trim();
      if (t.length > 1) {
        tokens.push(t);
      }
    }
  }
  for (const m of message.matchAll(/\b[a-z_]+\.[a-z_]+\.[a-z0-9_]+\b/g)) {
    tokens.push(m[0]);
  }

  let bestLine: number | null = null;
  let bestLen = 0;
  for (const token of tokens) {
    for (let i = 0; i < lines.length; i++) {
      if (lines[i]!.includes(token) && token.length > bestLen) {
        bestLen = token.length;
        bestLine = i + 1;
      }
    }
  }
  if (bestLine != null) {
    return bestLine;
  }

  for (const key of message.matchAll(/\b([a-z_][a-z0-9_]{2,})\b/g)) {
    const k = key[1]!;
    if (_HIGHLIGHT_STOPWORDS.has(k)) {
      continue;
    }
    const re = new RegExp(`^\\s*${_escapeRegExp(k)}\\s*:`);
    for (let i = 0; i < lines.length; i++) {
      if (re.test(lines[i]!)) {
        return i + 1;
      }
    }
  }
  return null;
}

/** Resolve the best snippet line to highlight for a finding. */
export function resolveSnippetHighlight(opts: {
  fileLine?: number | null;
  nodeLineStart?: number | null;
  snippet: string;
  message?: string;
}): number | null {
  const snippet = opts.snippet ?? '';
  const count = snippet.trim()
    ? snippet.replace(/\n$/, '').split('\n').length
    : 0;
  const mapped = snippetHighlightLine(
    opts.fileLine,
    opts.nodeLineStart,
    count,
  );
  const refined = refineHighlightFromMessage(snippet, opts.message ?? '');

  // Engine gave a mid-snippet line — trust it.
  if (mapped != null && mapped > 1) {
    return mapped;
  }
  // Node-start (or missing) line: prefer a message match inside the snippet.
  if (refined != null) {
    return refined;
  }
  return mapped;
}

export interface ProjectOperationState {
  operation_id: string;
  project_id: string;
  scan_id: string;
  start_request_id?: string | null;
  status: ProjectOperationStatus;
  scan_type: "check" | "remediate";
  started_at: string;
  progress: ProgressEntry[];
  proposals?: Proposal[];
  findings?: AssessFinding[];
  /** ADR-062: class-2 findings eligible for AI escalation triage. */
  ai_triage_candidates?: AssessFinding[];
  result?: OperationResultData;
  pr_url?: string;
  error?: string;
  /** ADR-068: machine-readable failure code when status is failed. */
  error_code?: string;
  /** ADR-068: creation-time operation budget from SessionCreated. */
  operation_budget_seconds?: number;
  clone_commit?: string;
  /** Opaque approval-round id; sent with POST /approve after proposals arrive. */
  approval_gate_id?: string;
}

/**
 * Poll for current operation state. Returns the state snapshot, or null
 * if no operation exists (404). Non-OK responses and network failures
 * reject so callers can distinguish "absent" from "probe failed".
 *
 * Pass the `useApmeApi()` value when calling from React so nested
 * providers resolve correctly; the module default applies otherwise.
 */
class OperationSnapshotError extends Error {
  constructor(readonly status: number, statusText: string) {
    super(`Failed to fetch project operation (${status} ${statusText})`);
  }
}

export async function fetchProjectOperationState(
  projectId: string,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
  signal?: AbortSignal,
): Promise<ProjectOperationState | null> {
  const { fetch: doFetch } = adapter;
  const url = apmeApiUrl(`/projects/${encodeURIComponent(projectId)}/operation`, adapter);
  const res = await (signal ? doFetch(url, { signal }) : doFetch(url));
  if (res.status === 404) return null;
  if (!res.ok) {
    throw new OperationSnapshotError(res.status, res.statusText);
  }
  return (await res.json()) as ProjectOperationState;
}

export interface UseProjectOperationStateOptions {
  /** When false, skip poll/SSE and clear local state. Default true. */
  enabled?: boolean;
}

type StartRecovery = {
  requestId: string;
  /** Undefined means the pre-start lookup failed. Null means it returned 404. */
  previousOperationId?: string | null;
  /** Null after the initial, fast polling window. */
  deadline: number | null;
  legacyOperationId?: string;
  unverifiedOperationId?: string;
};

const START_RECOVERY_WINDOW_MS = 15_000;
const START_RECOVERY_INTERVAL_MS = 1_000;
const START_RECOVERY_PROBE_TIMEOUT_MS = 2_000;
const START_RECOVERY_RECHECK_MS = 15_000;

/** Apply one Gateway operation SSE event to React state (exported for tests). */
export function applyOperationSseEvent(
  setState: Dispatch<SetStateAction<ProjectOperationState | null>>,
  setConnected: Dispatch<SetStateAction<boolean>>,
  ev: SseEvent,
): void {
  try {
    switch (ev.event) {
      case "snapshot": {
        const data = JSON.parse(ev.data) as ProjectOperationState;
        setState(data);
        setConnected(true);
        break;
      }
      case "status_changed": {
        const data = JSON.parse(ev.data) as {
          status: string;
          previous: string;
          error?: string;
          error_code?: string;
          operation_budget_seconds?: number;
        };
        setState((prev) => {
          if (!prev) return prev;
          const newStatus = data.status as ProjectOperationStatus;
          // Ignore stale APPLYING while Gate 1/2 proposals await review.
          // approval_ack drives applying + clears proposals after user clicks Next.
          if (
            prev.status === "awaiting_approval" &&
            newStatus === "applying" &&
            (prev.proposals?.length ?? 0) > 0
          ) {
            return prev;
          }
          return {
            ...prev,
            status: newStatus,
            ...(data.error ? { error: data.error } : {}),
            ...(data.error_code ? { error_code: data.error_code } : {}),
            ...(data.operation_budget_seconds
              ? { operation_budget_seconds: data.operation_budget_seconds }
              : {}),
          };
        });
        break;
      }
      case "progress": {
        const entry = JSON.parse(ev.data) as ProgressEntry;
        setState((prev) =>
          prev
            ? { ...prev, progress: [...(prev.progress ?? []), entry] }
            : prev,
        );
        break;
      }
      case "proposals": {
        const data = JSON.parse(ev.data) as {
          proposals: Proposal[];
          approval_gate_id?: string;
        };
        // Gateway always transitions to awaiting_approval before broadcasting
        // proposals. Set status here too so a missed/out-of-order status_changed
        // cannot leave the UI on applying/progress and skip Gate 2 review.
        setState((prev) => {
          if (!prev) return prev;
          if (TERMINAL_STATUSES.has(prev.status)) {
            return prev;
          }
          return {
            ...prev,
            status: "awaiting_approval",
            proposals: data.proposals,
            ...(data.approval_gate_id != null
              ? { approval_gate_id: data.approval_gate_id }
              : {}),
          };
        });
        break;
      }
      case "findings": {
        const data = JSON.parse(ev.data) as { findings: AssessFinding[] };
        setState((prev) =>
          prev
            ? {
                ...prev,
                status: "assessed",
                findings: data.findings,
              }
            : prev,
        );
        break;
      }
      // Gateway broadcasts status_changed(awaiting_ai_triage) then ai_triage
      // with {candidates}. Without this handler the Session triage UI stays empty.
      case "ai_triage": {
        const data = JSON.parse(ev.data) as { candidates?: AssessFinding[] };
        setState((prev) =>
          prev
            ? {
                ...prev,
                status: "awaiting_ai_triage",
                ai_triage_candidates: data.candidates ?? [],
              }
            : prev,
        );
        break;
      }
      case "proposal_updated": {
        const data = JSON.parse(ev.data) as {
          proposals?: Array<Record<string, unknown>>;
        };
        const updates = data.proposals ?? [];
        if (updates.length === 0) return;
        setState((prev) => {
          if (!prev?.proposals) return prev;
          const byId = new Map(prev.proposals.map((p) => [p.id, p]));
          for (const item of updates) {
            const eng = String(item.engine_proposal_id || item.id || "");
            if (!eng || !byId.has(eng)) continue;
            const cur = byId.get(eng)!;
            byId.set(eng, {
              ...cur,
              status: String(item.status || cur.status) as Proposal["status"],
              path: typeof item.path === "string" ? item.path : cur.path,
              source:
                typeof item.source === "string" ? item.source : cur.source,
            });
          }
          return { ...prev, proposals: Array.from(byId.values()) };
        });
        break;
      }
      case "result": {
        const result = JSON.parse(ev.data) as OperationResultData;
        setState((prev) => (prev ? { ...prev, result } : prev));
        break;
      }
      case "approval_ack": {
        const data = JSON.parse(ev.data) as { applied_count: number };
        setState((prev) =>
          prev
            ? {
                ...prev,
                status: "applying",
                proposals: undefined,
                result: prev.result
                  ? { ...prev.result, ai_accepted: data.applied_count }
                  : prev.result,
              }
            : prev,
        );
        break;
      }
      case "pr_created": {
        const data = JSON.parse(ev.data) as { pr_url: string };
        setState((prev) => (prev ? { ...prev, pr_url: data.pr_url } : prev));
        break;
      }
      case "error_event": {
        const data = JSON.parse(ev.data) as { error: string };
        setState((prev) => (prev ? { ...prev, error: data.error } : prev));
        break;
      }
      default:
        break;
    }
  } catch {
    /* ignore parse errors */
  }
}

export function useProjectOperationState(
  projectId: string,
  options: UseProjectOperationStateOptions = {},
) {
  const enabled = options.enabled ?? true;
  const api = useApmeApi();
  // Live ref so SSE resubscription is gated on apiBase/origin identity:
  // a host re-creating its `fetch` closure must not reconnect the stream.
  const apiRef = useRef(api);
  apiRef.current = api;
  const [state, setState] = useState<ProjectOperationState | null>(null);
  const [connected, setConnected] = useState(false);
  const [recoveryRevision, setRecoveryRevision] = useState(0);
  const [startRecoveryExpired, setStartRecoveryExpired] = useState(false);
  const [unverifiedStartId, setUnverifiedStartId] = useState<string>();
  const startRecoveryRef = useRef<StartRecovery | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const snapshotRetryTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);
  const connectGenRef = useRef(0);
  /** Bumped on clear/cleanup so in-flight poll() results cannot update stale opState. */
  const pollGenRef = useRef(0);
  /** Latest operation status for reconnect gating (SSE ends on terminal). */
  const statusRef = useRef<ProjectOperationStatus | null>(null);
  const errorBackoffRef = useRef(0);
  const connectRef = useRef<() => void>(() => {});
  const scopeKey = `${api.apiBase}\0${api.origin}\0${projectId}`;
  const scopeKeyRef = useRef(scopeKey);

  const setStateTracked = useCallback(
    (next: SetStateAction<ProjectOperationState | null>) => {
      setState((prev) => {
        const resolved = typeof next === "function" ? next(prev) : next;
        statusRef.current = resolved?.status ?? null;
        return resolved;
      });
    },
    [],
  );

  const cleanup = useCallback(() => {
    pollGenRef.current += 1;
    connectGenRef.current += 1;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    if (reconnectTimer.current) {
      clearTimeout(reconnectTimer.current);
      reconnectTimer.current = null;
    }
    if (snapshotRetryTimer.current) {
      clearTimeout(snapshotRetryTimer.current);
      snapshotRetryTimer.current = null;
    }
    setConnected(false);
  }, []);

  const scheduleReconnect = useCallback((gen: number, kind: "end" | "error") => {
    if (!mountedRef.current || gen !== connectGenRef.current) return;
    setConnected(false);
    // Gateway closes the SSE after a terminal snapshot/status — do not loop.
    const status = statusRef.current;
    if (status && TERMINAL_STATUSES.has(status)) {
      errorBackoffRef.current = 0;
      return;
    }
    const delayMs =
      kind === "error"
        ? Math.min(30_000, 1_000 * 2 ** Math.min(errorBackoffRef.current, 4))
        : 3_000;
    if (kind === "error") {
      errorBackoffRef.current += 1;
    } else {
      errorBackoffRef.current = 0;
    }
    reconnectTimer.current = setTimeout(() => {
      if (mountedRef.current && gen === connectGenRef.current) {
        connectRef.current();
      }
    }, delayMs);
  }, []);

  const connect = useCallback(() => {
    cleanup();
    const gen = connectGenRef.current;
    const ac = new AbortController();
    abortRef.current = ac;

    const adapter = apiRef.current;
    // Use apmeApiUrl (not EventSource-only helper) so absolute discovery
    // bases and adapter.fetch auth both apply.
    const url = apmeApiUrl(`/projects/${encodeURIComponent(projectId)}/operation/events`, adapter);

    void (async () => {
      try {
        const res = await adapter.fetch(url, {
          method: "GET",
          headers: { Accept: "text/event-stream" },
          signal: ac.signal,
        });
        if (!mountedRef.current || gen !== connectGenRef.current) return;
        if (!res.ok) {
          throw new Error(
            `SSE connect failed (${res.status} ${res.statusText})`,
          );
        }
        if (!res.body) {
          throw new Error("SSE connect failed: empty response body");
        }
        errorBackoffRef.current = 0;
        await readSseStream(
          res.body,
          (ev) => {
            if (!mountedRef.current || gen !== connectGenRef.current) return;
            applyOperationSseEvent(setStateTracked, setConnected, ev);
          },
          ac.signal,
        );
        scheduleReconnect(gen, "end");
      } catch {
        if (ac.signal.aborted) return;
        scheduleReconnect(gen, "error");
      }
    })();
  }, [projectId, api.apiBase, api.origin, cleanup, scheduleReconnect, setStateTracked]);

  connectRef.current = connect;

  const poll = useCallback(
    async (opts?: {
      force?: boolean;
      retryAttempt?: number;
    }) => {
      const force = opts?.force === true;
      const retryAttempt = opts?.retryAttempt ?? 0;
      if ((!enabled && !force) || !projectId) {
        if (!force) {
          setStateTracked(null);
        }
        return;
      }
      if (snapshotRetryTimer.current) {
        clearTimeout(snapshotRetryTimer.current);
        snapshotRetryTimer.current = null;
      }
      const recovery = startRecoveryRef.current;
      if (recovery?.unverifiedOperationId) return;
      const deadline = recovery?.deadline;
      const pollGen = recovery ? ++pollGenRef.current : pollGenRef.current;
      const retryRecovery = (transient: boolean, unverifiedId?: string) => {
        if (!recovery) return;
        const remaining = (deadline ?? 0) - Date.now();
        if (remaining <= 0 || !transient) {
          startRecoveryRef.current = {
            ...recovery,
            deadline: null,
            unverifiedOperationId: unverifiedId,
          };
          setStartRecoveryExpired(true);
          setUnverifiedStartId(unverifiedId);
        }
        if (transient) {
          // A disconnected start can still be accepted. Keep checking while
          // this session is open, with fewer requests after the initial window.
          snapshotRetryTimer.current = setTimeout(() => {
            snapshotRetryTimer.current = null;
            if (mountedRef.current && pollGen === pollGenRef.current) {
              void poll({ force: true });
            }
          }, remaining > 0
            ? Math.min(START_RECOVERY_INTERVAL_MS, remaining)
            : START_RECOVERY_RECHECK_MS);
        }
      };
      try {
        const s = deadline !== undefined
          ? await withRequestTimeout(
              (signal) => fetchProjectOperationState(projectId, apiRef.current, signal),
              deadline === null
                ? START_RECOVERY_PROBE_TIMEOUT_MS
                : Math.max(1, Math.min(START_RECOVERY_PROBE_TIMEOUT_MS, deadline - Date.now())),
              new Error("Timed out reading the Gateway operation."),
            )
          : await fetchProjectOperationState(projectId, apiRef.current);
        // Never update React state after unmount or after clear/cleanup invalidated this poll.
        if (!mountedRef.current || pollGen !== pollGenRef.current) return;
        if (recovery && s?.start_request_id !== recovery.requestId) {
          const legacyId =
            s && s.start_request_id === undefined && s.status !== "cancelled" &&
            recovery.previousOperationId !== undefined &&
            s.operation_id !== recovery.previousOperationId
              ? s.operation_id
              : undefined;
          if (!legacyId || legacyId !== recovery.legacyOperationId) {
            retryRecovery(!legacyId, legacyId);
            return;
          }
        }
        if (!s) {
          setStateTracked(null);
          return;
        }
        startRecoveryRef.current = null;
        setStartRecoveryExpired(false);
        setUnverifiedStartId(undefined);
        setStateTracked(s);
        if (!TERMINAL_STATUSES.has(s.status)) {
          connect();
        }
      } catch (err) {
        if (!mountedRef.current || pollGen !== pollGenRef.current) return;
        const transient =
          !(err instanceof OperationSnapshotError) ||
          err.status >= 500 ||
          err.status === 408 ||
          err.status === 429;
        if (recovery) {
          retryRecovery(transient);
          return;
        }
        // Until the first snapshot arrives there is no stream to reconnect.
        if (transient && statusRef.current === null && !snapshotRetryTimer.current) {
          const delayMs = Math.min(
            30_000,
            1_000 * 2 ** Math.min(retryAttempt, 5),
          );
          snapshotRetryTimer.current = setTimeout(() => {
            snapshotRetryTimer.current = null;
            if (mountedRef.current && pollGen === pollGenRef.current) {
              void poll({
                force: true,
                retryAttempt: retryAttempt + 1,
              });
            }
          }, delayMs);
        }
        // Transient Gateway/network error against the same gateway — keep
        // prior state; SSE reconnect or a later refresh can recover.
      }
    },
    [projectId, connect, enabled, setStateTracked],
  );

  useEffect(() => {
    mountedRef.current = true;
    const scopeChanged = scopeKeyRef.current !== scopeKey;
    scopeKeyRef.current = scopeKey;

    if (!enabled || !projectId) {
      startRecoveryRef.current = null;
      setStartRecoveryExpired(false);
      setUnverifiedStartId(undefined);
      cleanup();
      setStateTracked(null);
      return () => {
        mountedRef.current = false;
        cleanup();
      };
    }
    if (scopeChanged) {
      startRecoveryRef.current = null;
      setStartRecoveryExpired(false);
      setUnverifiedStartId(undefined);
      setStateTracked(null);
    }
    void poll();
    return () => {
      mountedRef.current = false;
      cleanup();
    };
  }, [
    poll,
    cleanup,
    enabled,
    recoveryRevision,
    projectId,
    setStateTracked,
    scopeKey,
  ]);

  // Explicit refresh must not depend on ``enabled``: startScan calls
  // refreshOp from a closure where attachOp was still false (no-op).
  const refresh = useCallback(() => {
    void poll({ force: true });
  }, [poll]);

  const clear = useCallback(() => {
    startRecoveryRef.current = null;
    setStartRecoveryExpired(false);
    setUnverifiedStartId(undefined);
    cleanup();
    setStateTracked(null);
  }, [cleanup, setStateTracked]);

  const recoverStart = useCallback(
    (requestId: string, previousOperationId?: string | null, legacyOperationId?: string) => {
      cleanup();
      setStateTracked(null);
      setStartRecoveryExpired(false);
      setUnverifiedStartId(undefined);
      startRecoveryRef.current = {
        requestId,
        previousOperationId,
        legacyOperationId,
        deadline: Date.now() + START_RECOVERY_WINDOW_MS,
      };
      setRecoveryRevision((revision) => revision + 1);
    },
    [cleanup, setStateTracked],
  );

  const retryStartRecovery = useCallback(() => {
    const recovery = startRecoveryRef.current;
    if (recovery?.deadline === null) {
      recoverStart(recovery.requestId, recovery.previousOperationId);
    }
  }, [recoverStart]);

  const resumeUnverifiedStart = useCallback(() => {
    const recovery = startRecoveryRef.current;
    if (recovery?.deadline === null && unverifiedStartId) {
      recoverStart(recovery.requestId, recovery.previousOperationId, unverifiedStartId);
    }
  }, [recoverStart, unverifiedStartId]);

  /** Optimistic transition after POST approve — operation SSE has no approval_ack event. */
  const applyLocalApprovalAck = useCallback(() => {
    setStateTracked((prev) =>
      prev
        ? {
            ...prev,
            status: "applying",
            proposals: undefined,
          }
        : prev,
    );
  }, [setStateTracked]);

  return {
    state, connected, refresh, clear, recoverStart, startRecoveryExpired,
    unverifiedStartId, retryStartRecovery, resumeUnverifiedStart, applyLocalApprovalAck,
  };
}
