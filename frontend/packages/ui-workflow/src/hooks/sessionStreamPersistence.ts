/** sessionStorage persistence for resumable FixSession identifiers. */

import type { PersistedSession } from "./sessionStreamTypes";

// ── Session persistence ────────────────────────────────────────────

const SESSION_STORAGE_KEY = "apme_active_session";
const DEFAULT_TTL_SECONDS = 1800;

export function isPersistedSession(v: unknown): v is PersistedSession {
  if (typeof v !== "object" || v === null) return false;
  const o = v as Record<string, unknown>;
  return (
    typeof o.sessionId === "string" &&
    typeof o.scanId === "string" &&
    typeof o.timestamp === "number" &&
    typeof o.ttlSeconds === "number"
  );
}

export function persistSession(
  sessionId: string,
  scanId: string,
  ttlSeconds?: number,
): void {
  try {
    const data: PersistedSession = {
      sessionId,
      scanId,
      timestamp: Date.now(),
      ttlSeconds: ttlSeconds ?? DEFAULT_TTL_SECONDS,
    };
    sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(data));
  } catch {
    // sessionStorage may be unavailable (private browsing, quota)
  }
}

export function clearPersistedSession(): void {
  try {
    sessionStorage.removeItem(SESSION_STORAGE_KEY);
  } catch {
    // ignore
  }
}

/**
 * Check for an active session persisted across navigation.
 * Returns null if none exists, is malformed, or has exceeded its TTL.
 */
export function getPersistedSession(): PersistedSession | null {
  try {
    const raw = sessionStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) return null;
    const data: unknown = JSON.parse(raw);
    if (!isPersistedSession(data)) {
      clearPersistedSession();
      return null;
    }
    if (Date.now() - data.timestamp > data.ttlSeconds * 1000) {
      clearPersistedSession();
      return null;
    }
    return data;
  } catch {
    clearPersistedSession();
    return null;
  }
}
