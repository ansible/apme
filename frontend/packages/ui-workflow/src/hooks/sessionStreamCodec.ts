/** Wire-payload validators and normalizers for FixSession stream events. */

import type {
  Patch,
  Proposal,
  SessionResult,
  SessionStatus,
  Tier1Result,
} from "./sessionStreamTypes";

// ── Helpers ────────────────────────────────────────────────────────

export function isRecord(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export function isPatchArray(v: unknown): v is Patch[] {
  return (
    Array.isArray(v) &&
    v.every(
      (p) =>
        isRecord(p) &&
        typeof p.file === "string" &&
        typeof p.diff === "string" &&
        // applied_rules is additive: old servers omit it. Accept
        // undefined/null here and normalize to [] where patches enter state
        // so mixed-version rollouts degrade instead of tearing down.
        (typeof p.applied_rules === "undefined" ||
          p.applied_rules === null ||
          (Array.isArray(p.applied_rules) &&
            (p.applied_rules as unknown[]).every(
              (r) => typeof r === "string",
            ))),
    )
  );
}

/** Fill additive patch fields old servers omit so state always holds arrays. */
export function normalizePatches(patches: Patch[]): Patch[] {
  return patches.map((p) => ({
    ...p,
    applied_rules: Array.isArray(p.applied_rules) ? p.applied_rules : [],
  }));
}

/** Validate a tier1_complete payload before it reaches state. */
export function isTier1Result(v: unknown): v is Tier1Result {
  if (!isRecord(v)) return false;
  return (
    typeof v.idempotency_ok === "boolean" &&
    isPatchArray(v.patches) &&
    Array.isArray(v.format_diffs) &&
    (v.report === null || isRecord(v.report))
  );
}

/** Finite number or an additive missing marker (undefined / JSON null). */
export function isFiniteOrNullish(v: unknown): boolean {
  return (
    typeof v === "undefined" ||
    v === null ||
    (typeof v === "number" && Number.isFinite(v))
  );
}

/** String or an additive missing marker (undefined / JSON null). */
export function isStringOrNullish(v: unknown): boolean {
  return typeof v === "undefined" || v === null || typeof v === "string";
}

/** Validate a proposals payload before it reaches state. */
export function isProposalArray(v: unknown): v is Proposal[] {
  return (
    Array.isArray(v) &&
    v.every(
      (p) =>
        isRecord(p) &&
        typeof p.id === "string" &&
        typeof p.file === "string" &&
        typeof p.rule_id === "string" &&
        // line_start/line_end/tier/confidence are additive: old servers and
        // third-party producers may omit them, and Python None serializes as
        // JSON null (not omission). Accept undefined/null here and normalize
        // to 0 at setProposals so mixed-version rollouts degrade instead of
        // tearing down. Numbers must be finite: NaN/Infinity would poison
        // downstream math (confidence %) and gate comparisons (tier).
        isFiniteOrNullish(p.line_start) &&
        isFiniteOrNullish(p.line_end) &&
        isFiniteOrNullish(p.tier) &&
        isFiniteOrNullish(p.confidence) &&
        // Text fields follow the same additive pattern: JSON null (Python
        // None) normalizes to "" at setProposals so state typed `string`
        // never holds null into downstream string ops.
        isStringOrNullish(p.before_text) &&
        isStringOrNullish(p.after_text) &&
        isStringOrNullish(p.diff_hunk),
    )
  );
}

/** Validate a result payload before it reaches state. */
export function isSessionResult(v: unknown): v is SessionResult {
  if (!isRecord(v)) return false;
  return (
    typeof v.scan_id === "string" &&
    isPatchArray(v.patches) &&
    (v.report === null || isRecord(v.report)) &&
    Array.isArray(v.remaining_violations)
  );
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const url = reader.result as string;
      const idx = url.indexOf(",");
      resolve(idx >= 0 ? url.slice(idx + 1) : url);
    };
    reader.onerror = reject;
    reader.readAsDataURL(file);
  });
}

/** Phases where a dropped WS can be recovered via session resume. */
export const RECONNECTABLE_PHASES: ReadonlySet<SessionStatus> = new Set([
  "tier1_done",
  "awaiting_approval",
]);
