import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApmeApiAdapter } from '../../packages/ui-workflow/src/api/apmeApiAdapter';

const workflowMocks = vi.hoisted(() => {
  class MockSessionExpiredError extends Error {}
  class MockWorkingSetConflictError extends Error {}
  class MockOperationStartTimeoutError extends Error {
    constructor(readonly requestId: string) {
      super();
    }
  }
  return {
    start: vi.fn(),
    beginRemediate: vi.fn(),
    cancel: vi.fn(),
    refresh: vi.fn(),
    recoverStart: vi.fn(),
    clear: vi.fn(),
    SessionExpiredError: MockSessionExpiredError,
    WorkingSetConflictError: MockWorkingSetConflictError,
    OperationStartTimeoutError: MockOperationStartTimeoutError,
  };
});

vi.mock('../../packages/ui-workflow/src/api/listAiModels', () => ({
  listAiModels: vi.fn(),
}));
vi.mock('../../packages/ui-workflow/src/hooks/useProjectOperationState', () => ({
  fetchProjectOperationState: vi.fn(),
  LIVE_OPERATION_STATUSES: new Set(),
  useProjectOperationState: () => ({
    state: null,
    refresh: workflowMocks.refresh,
    recoverStart: workflowMocks.recoverStart,
    clear: workflowMocks.clear,
    applyLocalApprovalAck: vi.fn(),
  }),
}));
vi.mock('../../packages/ui-workflow/src/hooks/useProjectOperationActions', () => ({
  SessionExpiredError: workflowMocks.SessionExpiredError,
  WorkingSetConflictError: workflowMocks.WorkingSetConflictError,
  OperationStartTimeoutError: workflowMocks.OperationStartTimeoutError,
  useProjectOperationActions: () => ({
    start: workflowMocks.start,
    approve: vi.fn(),
    beginRemediate: workflowMocks.beginRemediate,
    cancel: workflowMocks.cancel,
    createPR: vi.fn(),
    patchProposals: vi.fn(),
    escalateAi: vi.fn(),
  }),
}));

import {
  listAiModels,
  type AiModelInfo,
} from '../../packages/ui-workflow/src/api/listAiModels';
import { SessionExpiredError } from '../../packages/ui-workflow/src/hooks/useProjectOperationActions';
import { fetchProjectOperationState } from '../../packages/ui-workflow/src/hooks/useProjectOperationState';
import {
  resolveAiModel,
  useProjectWorkflow,
  type UseProjectWorkflowOptions,
} from '../../packages/ui-workflow/src/useProjectWorkflow';

const api = {} as ApmeApiAdapter;

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
});

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined);
  workflowMocks.start.mockReset().mockResolvedValue(undefined);
  workflowMocks.beginRemediate.mockReset().mockResolvedValue(undefined);
  workflowMocks.cancel.mockReset().mockResolvedValue(undefined);
  workflowMocks.refresh.mockReset();
  workflowMocks.recoverStart.mockReset();
  workflowMocks.clear.mockReset();
  vi.mocked(fetchProjectOperationState).mockReset().mockResolvedValue(null);
  vi.mocked(listAiModels).mockReset();
});

function renderWorkflow(
  options: Pick<UseProjectWorkflowOptions, 'onOpenSession' | 'onDismissSession'> = {},
) {
  return renderHook(() =>
    useProjectWorkflow('proj-1', {
      checkOptions: {
        ansibleVersion: '',
        collections: '',
        enableAi: true,
        autoApplyTier1: false,
      },
      ...options,
    }),
  );
}

function deferModelCatalog() {
  let resolve!: (models: AiModelInfo[]) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<AiModelInfo[]>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  vi.mocked(listAiModels).mockReturnValue(promise);
  return { resolve, reject };
}

describe('resolveAiModel', () => {
  it('keeps a selected model when it appears in the current catalog', async () => {
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'model-a', provider: 'provider', name: 'Model A' },
      { id: 'model-b', provider: 'provider', name: 'Model B' },
    ]);

    await expect(resolveAiModel(api, () => 'model-b')).resolves.toBe('model-b');
  });

  it('passes the selected browser-storage model to the operation request', async () => {
    localStorage.setItem('apme-ai-model', 'model-b');
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'model-a', provider: 'provider', name: 'Model A' },
      { id: 'model-b', provider: 'provider', name: 'Model B' },
    ]);
    const { result } = renderWorkflow();

    await act(async () => result.current.startScan());

    expect(workflowMocks.start).toHaveBeenCalledWith(
      'check',
      expect.objectContaining({ ai_model: 'model-b' }),
    );
  });

  it('replaces a stored model that is missing from the current catalog', async () => {
    localStorage.setItem('apme-ai-model', 'removed-model');
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'current-model', provider: 'provider', name: 'Current Model' },
    ]);

    await expect(resolveAiModel(api)).resolves.toBe('current-model');
  });

  it('uses the catalog default when browser storage access throws', async () => {
    vi.stubGlobal('localStorage', {
      getItem: () => {
        throw new DOMException('Storage is blocked', 'SecurityError');
      },
    });
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'current-model', provider: 'provider', name: 'Current Model' },
    ]);

    await expect(resolveAiModel(api)).resolves.toBe('current-model');
  });

  it('does not submit a stored model when the catalog cannot validate it', async () => {
    localStorage.setItem('apme-ai-model', 'possibly-stale-model');
    vi.mocked(listAiModels).mockRejectedValue(new Error('catalog unavailable'));

    await expect(resolveAiModel(api)).rejects.toThrow(/Could not verify an AI model/);
  });

  it('rejects an empty catalog instead of returning an unverified model', async () => {
    vi.mocked(listAiModels).mockResolvedValue([]);

    await expect(resolveAiModel(api)).rejects.toThrow(/No AI model is available/);
  });

  it('reports catalog errors and does not start a scan', async () => {
    vi.mocked(listAiModels).mockResolvedValue([]);
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    const { result } = renderWorkflow();

    await act(async () => result.current.startScan());

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(alert).toHaveBeenCalledWith(expect.stringMatching(/No AI model is available/));
  });

  it('reports catalog errors and does not start over', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    vi.mocked(listAiModels).mockRejectedValue(new Error('catalog unavailable'));
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    const { result } = renderWorkflow();

    await act(async () => result.current.startOver());

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(alert).toHaveBeenCalledWith(expect.stringMatching(/Could not verify an AI model/));
  });

  it('reports catalog errors and does not restart an expired session', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    workflowMocks.beginRemediate.mockRejectedValue(new SessionExpiredError('expired'));
    vi.mocked(listAiModels).mockResolvedValue([]);
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    const { result } = renderWorkflow();

    await act(async () => result.current.beginRemediate());

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(alert).toHaveBeenCalledWith(expect.stringMatching(/No AI model is available/));
  });

  it('does not reopen a dismissed session when scan model lookup finishes', async () => {
    const catalog = deferModelCatalog();
    const onOpenSession = vi.fn();
    const onDismissSession = vi.fn();
    const { result } = renderWorkflow({ onOpenSession, onDismissSession });
    let startPromise!: Promise<void>;

    await act(async () => {
      startPromise = result.current.startScan();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.resolve([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => startPromise);

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(onOpenSession).not.toHaveBeenCalled();
    expect(onDismissSession).toHaveBeenCalledOnce();
  });

  it('waits for scan creation before attaching to the operation stream', async () => {
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'model-a', provider: 'provider', name: 'Model A' },
    ]);
    let accept!: (result: { operation_id: string }) => void;
    workflowMocks.start.mockReturnValueOnce(
      new Promise<{ operation_id: string }>((resolve) => {
        accept = resolve;
      }),
    );
    const onOpenSession = vi.fn();
    const { result } = renderWorkflow({ onOpenSession });
    let starting!: Promise<void>;

    await act(async () => {
      starting = result.current.startScan();
    });
    expect(workflowMocks.start).toHaveBeenCalledOnce();
    expect(onOpenSession).not.toHaveBeenCalled();
    expect(result.current.attachOp).toBe(false);
    expect(result.current.isStarting).toBe(true);
    await act(async () => result.current.startScan());
    expect(workflowMocks.start).toHaveBeenCalledOnce();

    await act(async () => {
      accept({ operation_id: 'new-operation' });
      await starting;
    });
    expect(onOpenSession).toHaveBeenCalledOnce();
    expect(result.current.attachOp).toBe(true);
    expect(workflowMocks.refresh).toHaveBeenCalledOnce();
    expect(result.current.isStarting).toBe(false);
  });

  it('releases the scan guard if the model catalog never responds', async () => {
    vi.useFakeTimers();
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    vi.mocked(listAiModels).mockReturnValueOnce(new Promise(() => {}));
    const { result } = renderWorkflow();
    let start!: Promise<void>;
    act(() => { start = result.current.startScan(); });
    expect(result.current.isStarting).toBe(true);

    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    await start;
    expect(result.current.isStarting).toBe(false);
    expect(vi.mocked(listAiModels).mock.calls[0]?.[1]?.aborted).toBe(true);
    expect(alert).toHaveBeenCalledWith(expect.stringContaining('Could not verify an AI model'));
    expect(workflowMocks.start).not.toHaveBeenCalled();

    vi.mocked(listAiModels).mockResolvedValue([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => result.current.startScan());
    expect(workflowMocks.start).toHaveBeenCalledOnce();
  });

  it.each(['startScan', 'startOver', 'beginRemediate'] as const)(
    'reconciles a timed-out %s without resubmitting',
    async (action) => {
      vi.spyOn(window, 'confirm').mockReturnValue(true);
      vi.mocked(listAiModels).mockResolvedValue([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
      workflowMocks.beginRemediate.mockRejectedValueOnce(new SessionExpiredError('expired'));
      workflowMocks.start.mockRejectedValueOnce(new workflowMocks.OperationStartTimeoutError('start-request'));
      const { result } = renderWorkflow();
      await act(async () => result.current[action]());
      expect(result.current.attachOp).toBe(true);
      expect(workflowMocks.recoverStart).toHaveBeenCalledWith('start-request', null);
      expect(workflowMocks.start).toHaveBeenCalledOnce();
    },
  );

  it('starts after a stalled baseline lookup and marks recovery as unconfirmed', async () => {
    vi.useFakeTimers();
    vi.mocked(listAiModels).mockResolvedValue([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    vi.mocked(fetchProjectOperationState).mockReturnValueOnce(new Promise(() => {}));
    workflowMocks.start.mockRejectedValueOnce(new workflowMocks.OperationStartTimeoutError('request'));
    const { result } = renderWorkflow();
    let pending!: Promise<void>;
    await act(async () => { pending = result.current.startScan(); });
    expect(workflowMocks.start).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2_000);
      await pending;
    });
    expect(workflowMocks.start).toHaveBeenCalledOnce();
    expect(workflowMocks.recoverStart).toHaveBeenCalledWith('request', undefined);
    expect(vi.mocked(fetchProjectOperationState).mock.calls[0]?.[2]?.aborted).toBe(true);
  });

  it.each(['unmounts', 'changes project'] as const)(
    'drops the pending scan if the workflow %s before the baseline resolves',
    async (departure) => {
      let finishBaseline!: (state: null) => void;
      vi.mocked(fetchProjectOperationState).mockReturnValueOnce(
        new Promise((resolve) => { finishBaseline = resolve; }),
      );
      const onOpenSession = vi.fn();
      const { result, rerender, unmount } = renderHook(
        ({ projectId }) => useProjectWorkflow(projectId, {
          checkOptions: {
            ansibleVersion: '', collections: '', enableAi: false, autoApplyTier1: false,
          },
          onOpenSession,
        }),
        { initialProps: { projectId: 'proj-1' } },
      );
      let pending!: Promise<void>;
      await act(async () => { pending = result.current.startScan(); });
      expect(fetchProjectOperationState).toHaveBeenCalledOnce();
      if (departure === 'unmounts') unmount();
      else rerender({ projectId: 'proj-2' });
      await act(async () => {
        finishBaseline(null);
        await pending;
      });

      expect(workflowMocks.start).not.toHaveBeenCalled();
      expect(onOpenSession).not.toHaveBeenCalled();
      if (departure === 'changes project') {
        expect(result.current.isStarting).toBe(false);
        await act(async () => result.current.startScan());
        expect(workflowMocks.start).toHaveBeenCalledOnce();
      }
    },
  );

  it('reattaches when the response to a discard-and-retry start is lost', async () => {
    vi.mocked(listAiModels).mockResolvedValue([
      { id: 'model-a', provider: 'provider', name: 'Model A' },
    ]);
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    const onOpenSession = vi.fn();
    workflowMocks.start
      .mockRejectedValueOnce(new workflowMocks.WorkingSetConflictError('Discard draft'))
      .mockRejectedValueOnce(new Error('Connection lost'));
    const { result } = renderWorkflow({ onOpenSession });

    await act(async () => result.current.startScan());

    expect(confirm).toHaveBeenCalledOnce();
    expect(workflowMocks.start).toHaveBeenLastCalledWith(
      'check', expect.objectContaining({ abandon_working_set: true }),
    );
    expect(result.current.attachOp).toBe(true);
    expect(onOpenSession).toHaveBeenCalledOnce();
    expect(workflowMocks.refresh).toHaveBeenCalledOnce();
    expect(alert).toHaveBeenCalledWith('Connection lost');
  });

  it('does not restart expired-session remediation after dismissal during model lookup', async () => {
    const catalog = deferModelCatalog();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const onOpenSession = vi.fn();
    const onDismissSession = vi.fn();
    workflowMocks.beginRemediate.mockRejectedValueOnce(new SessionExpiredError('expired'));
    const { result } = renderWorkflow({ onOpenSession, onDismissSession });
    let remediatePromise!: Promise<void>;

    await act(async () => {
      remediatePromise = result.current.beginRemediate();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(confirm).toHaveBeenCalledOnce();
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.resolve([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => remediatePromise);

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(onOpenSession).toHaveBeenCalledOnce();
    expect(onDismissSession).toHaveBeenCalledOnce();
  });

  it('does not start over after dismissal during model lookup', async () => {
    const catalog = deferModelCatalog();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const onOpenSession = vi.fn();
    const onDismissSession = vi.fn();
    const { result } = renderWorkflow({ onOpenSession, onDismissSession });
    let startOverPromise!: Promise<void>;

    await act(async () => {
      startOverPromise = result.current.startOver();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.resolve([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => startOverPromise);

    expect(workflowMocks.start).not.toHaveBeenCalled();
    expect(onOpenSession).not.toHaveBeenCalled();
    expect(onDismissSession).toHaveBeenCalledOnce();
  });

  it('ignores a scan catalog error after dismissal', async () => {
    const catalog = deferModelCatalog();
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    const { result } = renderWorkflow();
    let startPromise!: Promise<void>;

    await act(async () => {
      startPromise = result.current.startScan();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.reject(new Error('catalog unavailable'));
    await act(async () => startPromise);

    expect(console.error).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
    expect(workflowMocks.refresh).not.toHaveBeenCalled();
    expect(workflowMocks.start).not.toHaveBeenCalled();
  });

  it('ignores an expired-session catalog error after dismissal', async () => {
    const catalog = deferModelCatalog();
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    workflowMocks.beginRemediate.mockRejectedValueOnce(new SessionExpiredError('expired'));
    const { result } = renderWorkflow();
    let remediatePromise!: Promise<void>;

    await act(async () => {
      remediatePromise = result.current.beginRemediate();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(confirm).toHaveBeenCalledOnce();
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.reject(new Error('catalog unavailable'));
    await act(async () => remediatePromise);

    expect(console.error).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
    expect(workflowMocks.start).not.toHaveBeenCalled();
  });

  it('ignores a start-over catalog error after dismissal', async () => {
    const catalog = deferModelCatalog();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => undefined);
    const { result } = renderWorkflow();
    let startOverPromise!: Promise<void>;

    await act(async () => {
      startOverPromise = result.current.startOver();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();
    act(() => result.current.dismiss());
    catalog.reject(new Error('catalog unavailable'));
    await act(async () => startOverPromise);

    expect(console.error).not.toHaveBeenCalled();
    expect(alert).not.toHaveBeenCalled();
    expect(workflowMocks.start).not.toHaveBeenCalled();
  });

  it('invalidates pending start-over when cancellation begins', async () => {
    const catalog = deferModelCatalog();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    let finishCancel!: () => void;
    workflowMocks.cancel.mockImplementation(
      () => new Promise<void>((resolve) => {
        finishCancel = resolve;
      }),
    );
    const { result } = renderWorkflow();
    let startOverPromise!: Promise<void>;

    await act(async () => {
      startOverPromise = result.current.startOver();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();

    let cancelPromise!: Promise<void>;
    await act(async () => {
      cancelPromise = result.current.cancel();
      await Promise.resolve();
    });
    catalog.resolve([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => startOverPromise);

    expect(workflowMocks.start).not.toHaveBeenCalled();
    finishCancel();
    await act(async () => cancelPromise);
  });

  it('invalidates pending expired-session remediation when cancellation begins', async () => {
    const catalog = deferModelCatalog();
    vi.spyOn(window, 'confirm').mockReturnValue(true);
    workflowMocks.beginRemediate.mockRejectedValueOnce(new SessionExpiredError('expired'));
    let finishCancel!: () => void;
    workflowMocks.cancel.mockImplementation(
      () => new Promise<void>((resolve) => {
        finishCancel = resolve;
      }),
    );
    const { result } = renderWorkflow();
    let remediatePromise!: Promise<void>;

    await act(async () => {
      remediatePromise = result.current.beginRemediate();
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(listAiModels).toHaveBeenCalledOnce();

    let cancelPromise!: Promise<void>;
    await act(async () => {
      cancelPromise = result.current.cancel();
      await Promise.resolve();
    });
    catalog.resolve([{ id: 'model-a', provider: 'provider', name: 'Model A' }]);
    await act(async () => remediatePromise);

    expect(workflowMocks.start).not.toHaveBeenCalled();
    finishCancel();
    await act(async () => cancelPromise);
  });
});
