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
import type { SetStateAction } from "react";
import { apmeApiUrl, useApmeApi } from "../api/apmeApiAdapter";
import { readSseStream } from "../api/sseFetch";
import { withRequestTimeout } from "../api/withRequestTimeout";
import {
  OperationSnapshotError,
  START_RECOVERY_INTERVAL_MS,
  START_RECOVERY_PROBE_TIMEOUT_MS,
  START_RECOVERY_RECHECK_MS,
  START_RECOVERY_WINDOW_MS,
  TERMINAL_STATUSES,
  applyOperationSseEvent,
  fetchProjectOperationState,
  type ProjectOperationState,
  type ProjectOperationStatus,
  type StartRecovery,
  type UseProjectOperationStateOptions,
} from "./useProjectOperationStateModel";

export * from "./useProjectOperationStateModel";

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
