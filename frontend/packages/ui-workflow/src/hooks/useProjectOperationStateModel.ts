/** Pure state, SSE event, and highlight helpers for project operations. */

import type { Dispatch, SetStateAction } from "react";
import {
  apmeApiUrl,
  getApmeApiAdapter,
  type ApmeApiAdapter,
} from "../api/apmeApiAdapter";
import type { SseEvent } from "../api/sseFetch";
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

export const TERMINAL_STATUSES = new Set<ProjectOperationStatus>([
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
export class OperationSnapshotError extends Error {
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

export type StartRecovery = {
  requestId: string;
  /** Undefined means the pre-start lookup failed. Null means it returned 404. */
  previousOperationId?: string | null;
  /** Null after the initial, fast polling window. */
  deadline: number | null;
  legacyOperationId?: string;
  unverifiedOperationId?: string;
};

export const START_RECOVERY_WINDOW_MS = 15_000;
export const START_RECOVERY_INTERVAL_MS = 1_000;
export const START_RECOVERY_PROBE_TIMEOUT_MS = 2_000;
export const START_RECOVERY_RECHECK_MS = 15_000;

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
