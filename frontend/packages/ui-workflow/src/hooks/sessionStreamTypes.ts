// Shared domain types for the FixSession WebSocket hook.
// Extracted from useSessionStream.ts so the hook file stays focused on
// transport/state logic; re-exported from there for compatibility.

export interface ProgressEntry {
  phase: string;
  message: string;
  level: number;
  timestamp: number;
}

export interface Patch {
  file: string;
  diff: string;
  applied_rules: string[];
  patched?: string;
}

export interface Tier1Result {
  idempotency_ok: boolean;
  patches: Patch[];
  format_diffs: Array<{ file: string; diff: string }>;
  report: Record<string, unknown> | null;
}

export interface Proposal {
  id: string;
  file: string;
  rule_id: string;
  // Additive: old servers and third-party producers may omit these (or send
  // JSON null for Python None). State always holds finite numbers
  // post-normalization (see the proposals handler), so readers can treat 0
  // as unknown.
  line_start?: number;
  line_end?: number;
  // Same additive contract as the line fields: missing/null tier/confidence
  // normalize to 0 and missing/null text normalizes to "". State always
  // holds a finite number / string post-normalization, so readers can treat
  // 0 as unknown and "" as absent without null checks.
  before_text: string;
  after_text: string;
  diff_hunk: string;
  confidence: number;
  explanation: string;
  tier: number;
  status?: "proposed" | "declined" | "pending" | "approved" | "rejected";
  suggestion?: string;
  path?: string;
  /** ContentGraph NodeType (task, block, play, …); empty when not graph-backed. */
  node_type?: string;
  source?: string;
}

export interface RemainingViolation {
  rule_id: string;
  level: string;
  message: string;
  file: string;
  /** File or graph-node path; Gitleaks findings carry their location here. */
  path?: string;
  /** 1-based line (start of a range) when the finding has one. */
  line?: number | null;
}

export interface SessionResult {
  scan_id: string;
  patches: Patch[];
  report: Record<string, unknown> | null;
  remaining_violations: RemainingViolation[];
}

export type SessionStatus =
  | "idle"
  | "connecting"
  | "uploading"
  | "checking"
  | "tier1_done"
  | "awaiting_approval"
  | "applying"
  | "complete"
  | "disconnected"
  | "error";

export interface SessionOptions {
  ansibleVersion?: string;
  collections?: string[];
  enableAi?: boolean;
  aiModel?: string;
  /** ADR-062 Option C: Gate 1 review when true (SPA remediate default). */
  interactive?: boolean;
}

export interface PersistedSession {
  sessionId: string;
  scanId: string;
  timestamp: number;
  ttlSeconds: number;
}
