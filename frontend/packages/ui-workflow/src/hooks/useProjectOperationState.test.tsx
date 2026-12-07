import { describe, it, expect, vi, afterEach } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import type { ReactNode, SetStateAction } from 'react';
import findingEvents from '../test-fixtures/operation-finding-events.json';
import {
  ApmeApiProvider,
  createDefaultApmeApiAdapter,
  setApmeApiAdapter,
} from '../api/apmeApiAdapter';
import {
  applyOperationSseEvent,
  useProjectOperationState,
  type ProjectOperationState,
} from './useProjectOperationState';

function opSnapshot(
  scanId: string,
  status: ProjectOperationState['status'] = 'completed',
): ProjectOperationState {
  return {
    operation_id: 'op-1',
    project_id: 'p1',
    scan_id: scanId,
    status,
    scan_type: 'check',
    started_at: new Date(0).toISOString(),
    progress: [],
  };
}

function okResponse(body: unknown) {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    json: async () => body,
  };
}

/** Mutable provider props so rerender() can switch gateway identity. */
let providerProps: { apiBase: string; fetch: typeof fetch; origin?: string };

function wrapper({ children }: { children: ReactNode }) {
  return (
    <ApmeApiProvider adapter={providerProps}>{children}</ApmeApiProvider>
  );
}

async function flush() {
  await act(async () => {});
}

describe('useProjectOperationState gateway lifecycle (#447)', () => {
  afterEach(() => {
    vi.useRealTimers();
    setApmeApiAdapter(createDefaultApmeApiAdapter());
  });

  it.each([false, true])(
    'retries the first operation snapshot after a start (rerun: %s)',
    async (rerun) => {
      vi.useFakeTimers();
      const fetchOperation = vi.fn();
      if (rerun) fetchOperation.mockResolvedValueOnce(okResponse(opSnapshot('previous')));
      fetchOperation
        .mockResolvedValueOnce({ ok: false, status: 503, statusText: 'Unavailable' })
        .mockResolvedValueOnce(okResponse(opSnapshot('accepted')));
      providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
      const { result, rerender, unmount } = renderHook(
        ({ enabled }) => useProjectOperationState('p1', { enabled }),
        { initialProps: { enabled: rerun }, wrapper },
      );
      try {
        await flush();
        if (rerun) {
          act(() => {
            result.current.clear();
            result.current.refresh();
          });
        } else {
          rerender({ enabled: true });
        }
        await flush();
        expect(result.current.state).toBeNull();
        await act(async () => vi.advanceTimersByTimeAsync(1000));
        expect(result.current.state?.scan_id).toBe('accepted');
      } finally {
        unmount();
      }
    },
  );

  it('recovers a late start after 404 and a stale operation snapshot', async () => {
    vi.useFakeTimers();
    const fetchOperation = vi.fn()
      .mockResolvedValueOnce(okResponse(opSnapshot('previous')))
      .mockResolvedValueOnce({ ok: false, status: 404 })
      .mockResolvedValueOnce(okResponse(opSnapshot('previous')))
      .mockResolvedValueOnce(okResponse({
        ...opSnapshot('accepted'),
        operation_id: 'op-2',
        start_request_id: 'start-request',
      }));
    providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
    const { result, rerender } = renderHook(
      ({ enabled }) => useProjectOperationState('p1', { enabled }),
      { initialProps: { enabled: true }, wrapper },
    );
    await flush();
    expect(result.current.state?.scan_id).toBe('previous');
    act(() => result.current.recoverStart('start-request', 'op-1'));
    rerender({ enabled: true });
    await flush();
    expect(result.current.state).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(1_000));
    expect(result.current.state).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(1_000));
    expect(result.current.state?.scan_id).toBe('accepted');
    await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(fetchOperation).toHaveBeenCalledTimes(4);
  });

  it('slows down recovery when every status request stalls and stops on dismissal', async () => {
    vi.useFakeTimers();
    const fetchOperation = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 404 })
      .mockReturnValue(new Promise(() => {}));
    providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
    const { result } = renderHook(() => useProjectOperationState('p1'), { wrapper });
    await flush();
    act(() => result.current.recoverStart('start-request'));
    await act(async () => vi.advanceTimersByTimeAsync(15_001));
    expect(result.current.state).toBeNull();
    expect(result.current.startRecoveryExpired).toBe(true);
    const requests = fetchOperation.mock.calls.length;
    await act(async () => vi.advanceTimersByTimeAsync(30_000));
    expect(fetchOperation).toHaveBeenCalledTimes(requests + 1);
    act(() => result.current.clear());
    await act(async () => vi.advanceTimersByTimeAsync(30_000));
    expect(fetchOperation).toHaveBeenCalledTimes(requests + 1);
  });

  it.each([false, true])('finds a late start after fast recovery (manual: %s)', async (manual) => {
    vi.useFakeTimers();
    const fetchOperation = vi.fn().mockResolvedValue({ ok: false, status: 404 });
    providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
    const { result } = renderHook(() => useProjectOperationState('p1'), { wrapper });
    await flush();

    act(() => result.current.recoverStart('start-request', null));
    await act(async () => vi.advanceTimersByTimeAsync(15_001));
    expect(result.current.startRecoveryExpired).toBe(true);

    fetchOperation.mockResolvedValueOnce(okResponse({
      ...opSnapshot('accepted-later'),
      start_request_id: 'start-request',
    }));
    if (manual) await act(async () => result.current.retryStartRecovery());
    else await act(async () => vi.advanceTimersByTimeAsync(15_000));
    expect(result.current.state?.scan_id).toBe('accepted-later');
    expect(result.current.startRecoveryExpired).toBe(false);
  });

  it.each([false, true])(
    'ignores a retained cancelled snapshot after a detached rerun (older Gateway: %s)',
    async (legacyGateway) => {
      vi.useFakeTimers();
      const fetchOperation = vi.fn()
        .mockResolvedValueOnce(okResponse({
          ...opSnapshot('cancelled', 'cancelled'),
          ...(legacyGateway ? {} : { start_request_id: 'previous-request' }),
        }))
        .mockResolvedValue(okResponse({
          ...opSnapshot('replacement'),
          operation_id: 'op-2',
          ...(legacyGateway ? {} : { start_request_id: 'start-request' }),
        }));
      providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
      const { result, rerender } = renderHook(
        ({ enabled }) => useProjectOperationState('p1', { enabled }),
        { initialProps: { enabled: false }, wrapper },
      );
      act(() => {
        result.current.recoverStart('start-request', legacyGateway ? 'op-1' : undefined);
        rerender({ enabled: true });
      });
      await flush();
      expect(result.current.state).toBeNull();
      await act(async () => vi.advanceTimersByTimeAsync(1_000));
      if (legacyGateway) {
        expect(result.current.unverifiedStartId).toBe('op-2');
        expect(result.current.state).toBeNull();
        await act(async () => result.current.refresh());
        expect(result.current.state).toBeNull();
        await act(async () => result.current.resumeUnverifiedStart());
      }
      expect(result.current.state?.scan_id).toBe('replacement');
    },
  );

  it('asks again if a different legacy operation replaces the one selected for resume', async () => {
    const fetchOperation = vi.fn()
      .mockResolvedValueOnce({ ok: false, status: 404 })
      .mockResolvedValueOnce(okResponse(opSnapshot('unverified')))
      .mockResolvedValueOnce(okResponse({ ...opSnapshot('replacement'), operation_id: 'op-2' }));
    providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
    const { result } = renderHook(() => useProjectOperationState('p1'), { wrapper });
    await flush();

    await act(async () => result.current.recoverStart('start-request', null));
    expect(result.current.unverifiedStartId).toBe('op-1');
    expect(result.current.state).toBeNull();
    await act(async () => result.current.resumeUnverifiedStart());
    expect(result.current.unverifiedStartId).toBe('op-2');
    expect(result.current.state).toBeNull();
  });

  it('does not confirm an old uncorrelated result when the pre-start lookup failed', async () => {
    vi.useFakeTimers();
    const fetchOperation = vi.fn().mockResolvedValue(okResponse(opSnapshot('old-result')));
    providerProps = { apiBase: '/api/v1', fetch: fetchOperation };
    const { result } = renderHook(() => useProjectOperationState('p1'), { wrapper });
    await flush();

    act(() => result.current.recoverStart('start-request'));
    await act(async () => vi.advanceTimersByTimeAsync(15_001));
    expect(result.current.state).toBeNull();
    expect(result.current.startRecoveryExpired).toBe(true);
  });

  it('clears state and polls the new gateway when apiBase changes', async () => {
    const fetchA = vi
      .fn()
      .mockResolvedValue(okResponse(opSnapshot('s-A'))) as unknown as typeof fetch;
    // Gateway B never answers: the cleared (null) state stays observable.
    const fetchB = vi.fn().mockReturnValue(
      new Promise(() => {}),
    ) as unknown as typeof fetch;

    providerProps = { apiBase: '/api/v1', fetch: fetchA };
    const { result, rerender, unmount } = renderHook(
      () => useProjectOperationState('p1'),
      { wrapper },
    );
    try {
      await flush();
      expect(result.current.state?.scan_id).toBe('s-A');
      expect(fetchA).toHaveBeenCalledWith('/api/v1/projects/p1/operation');

      providerProps = { apiBase: '/b/v1', fetch: fetchB };
      rerender();
      await flush();

      // Gateway swap wipes the old snapshot and polls the new base.
      expect(result.current.state).toBeNull();
      expect(fetchB).toHaveBeenCalledWith('/b/v1/projects/p1/operation');
    } finally {
      unmount();
    }
  });

  it('does not clear or refetch when only the fetch closure changes', async () => {
    const fetchA1 = vi
      .fn()
      .mockResolvedValue(okResponse(opSnapshot('s-A'))) as unknown as typeof fetch;
    const fetchA2 = vi
      .fn()
      .mockResolvedValue(okResponse(opSnapshot('s-A'))) as unknown as typeof fetch;

    providerProps = { apiBase: '/api/v1', fetch: fetchA1 };
    const { result, rerender, unmount } = renderHook(
      () => useProjectOperationState('p1'),
      { wrapper },
    );
    try {
      await flush();
      expect(result.current.state?.scan_id).toBe('s-A');
      expect(fetchA1).toHaveBeenCalledTimes(1);

      // Same apiBase/origin, new fetch identity: no reconnect storm.
      providerProps = { apiBase: '/api/v1', fetch: fetchA2 };
      rerender();
      await flush();

      expect(result.current.state?.scan_id).toBe('s-A');
      expect(fetchA2).not.toHaveBeenCalled();
    } finally {
      unmount();
    }
  });

  it('retries once on the new gateway after a failed gateway-change poll', async () => {
    vi.useFakeTimers();
    const fetchA = vi
      .fn()
      .mockResolvedValue(okResponse(opSnapshot('s-A'))) as unknown as typeof fetch;
    const fetchB = vi
      .fn()
      .mockRejectedValueOnce(new Error('gateway B down'))
      .mockResolvedValue(okResponse(opSnapshot('s-B'))) as unknown as typeof fetch;

    providerProps = { apiBase: '/api/v1', fetch: fetchA };
    const { result, rerender, unmount } = renderHook(
      () => useProjectOperationState('p1'),
      { wrapper },
    );
    try {
      await act(async () => {});
      expect(result.current.state?.scan_id).toBe('s-A');

      providerProps = { apiBase: '/b/v1', fetch: fetchB };
      rerender();
      await act(async () => {});
      // First poll against B failed after a gateway change: state cleared.
      expect(fetchB).toHaveBeenCalledTimes(1);
      expect(result.current.state).toBeNull();

      // The one-shot 1s retry recovers on the new gateway.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1_000);
      });
      expect(fetchB).toHaveBeenCalledTimes(2);
      expect(fetchB).toHaveBeenLastCalledWith('/b/v1/projects/p1/operation');
      expect(result.current.state?.scan_id).toBe('s-B');
    } finally {
      unmount();
    }
  });

  it('keeps prior state when a same-gateway poll fails', async () => {
    const fetchAMock = vi
      .fn()
      .mockResolvedValue(okResponse(opSnapshot('s-A')));
    const fetchA = fetchAMock as unknown as typeof fetch;

    providerProps = { apiBase: '/api/v1', fetch: fetchA };
    const { result, unmount } = renderHook(
      () => useProjectOperationState('p1'),
      { wrapper },
    );
    try {
      await flush();
      expect(result.current.state?.scan_id).toBe('s-A');

      // Transient failure against the same gateway: no wipe, no null.
      fetchAMock.mockRejectedValueOnce(new Error('blip'));
      await act(async () => {
        await result.current.refresh();
      });
      expect(result.current.state?.scan_id).toBe('s-A');
    } finally {
      unmount();
    }
  });
});


describe('Gateway finding SSE contract', () => {
  it('applies assessment and AI triage events from the Gateway fixture', () => {
    let state: ProjectOperationState | null = opSnapshot('scan', 'scanning');
    const setState = (action: SetStateAction<ProjectOperationState | null>) => {
      state = typeof action === 'function' ? action(state) : action;
    };

    for (const { event, data } of findingEvents) {
      applyOperationSseEvent(setState, vi.fn(), {
        event,
        data: JSON.stringify(data),
      });
      if ('findings' in data) {
        expect(state).toMatchObject({
          status: 'assessed',
          findings: data.findings,
        });
      } else {
        expect(state).toMatchObject({
          status: 'awaiting_ai_triage',
          ai_triage_candidates: data.candidates,
        });
      }
    }
  });
});
