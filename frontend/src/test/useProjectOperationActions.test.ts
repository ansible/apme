import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, act } from "@testing-library/react";
import { useProjectOperationActions } from '@apme/ui-workflow';

describe("useProjectOperationActions start payload", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ operation_id: "op-1" }),
      }),
    );
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("includes interactive: true for remediate by default (caller)", async () => {
    const { result } = renderHook(() => useProjectOperationActions("proj-1"));
    await act(async () => {
      await result.current.start("remediate", {
        enable_ai: true,
        interactive: true,
      });
    });
    expect(fetch).toHaveBeenCalledWith(
      "/api/v1/projects/proj-1/operation",
      expect.objectContaining({
        method: "POST",
      }),
    );
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0]?.[1]?.body))).toEqual({
      action: "remediate",
      start_request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      options: { enable_ai: true, interactive: true },
    });
  });

  it("passes abandon_working_set at the request top level", async () => {
    const { result } = renderHook(() => useProjectOperationActions("proj-1"));
    await act(async () => {
      await result.current.start("remediate", {
        interactive: true,
        abandon_working_set: true,
      });
    });
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0]?.[1]?.body))).toEqual({
      action: "remediate",
      start_request_id: expect.stringMatching(/^[0-9a-f]{32}$/),
      options: { interactive: true },
      abandon_working_set: true,
    });
  });

  it("times out and aborts an operation start when the request never settles", async () => {
    vi.useFakeTimers();
    const stalledFetch = vi.fn(() => new Promise<Response>(() => {}));
    vi.stubGlobal("fetch", stalledFetch);
    const { result } = renderHook(() => useProjectOperationActions("proj-1"));

    const start = result.current.start("check");
    const signal = vi.mocked(fetch).mock.calls[0]?.[1]?.signal;
    const body = JSON.parse(String(vi.mocked(fetch).mock.calls[0]?.[1]?.body));
    const outcome = expect(start).rejects.toMatchObject({
      message: "Timed out waiting for the Gateway to start the operation.",
      requestId: body.start_request_id,
    });
    expect(signal?.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(30_000);
    await outcome;
    expect(signal?.aborted).toBe(true);
  });

  it("surfaces structured 409 detail.message instead of raw JSON", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        text: async () =>
          JSON.stringify({
            detail: {
              code: "invalid_status",
              message: "Operation is in 'scanning', not 'assessed'",
            },
          }),
      }),
    );
    const { result } = renderHook(() => useProjectOperationActions("proj-1"));
    await expect(result.current.beginRemediate()).rejects.toThrow(
      "Operation is in 'scanning', not 'assessed'",
    );
  });
});
