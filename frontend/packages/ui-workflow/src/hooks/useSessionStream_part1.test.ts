import {
  assert,
  describe,
  it,
  expect,
  vi,
  beforeEach,
  afterEach,
} from "vitest";
import { renderHook, act } from "@testing-library/react";
import { lastSocket, MockWebSocket } from "../../test/mockWebSocket";
import { useSessionStream } from "./useSessionStream";

const STORAGE_KEY = "apme_active_session";

function sendMsg(ws: MockWebSocket, msg: unknown): void {
  act(() => {
    ws.onmessage?.(new MessageEvent("message", { data: JSON.stringify(msg) }));
  });
}

async function startSessionWithSocket() {
  const { result, unmount } = renderHook(() => useSessionStream());
  await act(async () => {
    await result.current.startSession([], {});
  });
  const ws = lastSocket();
  act(() => {
    ws.onopen?.(new Event("open"));
  });
  return { result, unmount, ws };
}

function validTier1() {
  return {
    type: "tier1_complete",
    idempotency_ok: true,
    patches: [],
    format_diffs: [],
    report: null,
  };
}

function proposalBase() {
  return {
    id: "p1",
    file: "site.yml",
    rule_id: "R1",
    before_text: "before",
    after_text: "after",
    diff_hunk: "@@",
    confidence: 0.9,
    explanation: "fix",
    tier: 2,
  };
}

describe("useSessionStream hardening" + " (part 1)", () => {
  beforeEach(() => {
    sessionStorage.clear();
    MockWebSocket.instances = [];
    vi.stubGlobal("WebSocket", MockWebSocket);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    sessionStorage.clear();
  });

  it("binds empty approvals to the proposal gate captured by the callback", async () => {
    const { result, unmount, ws } = await startSessionWithSocket();
    try {
      sendMsg(ws, {
        type: "proposals",
        proposals: [proposalBase()],
        approval_token: "gate-1",
      });
      const oldApprove = result.current.approve;
      sendMsg(ws, {
        type: "proposals",
        proposals: [proposalBase()],
        approval_token: "gate-2",
      });
      act(() => {
        oldApprove([]);
        result.current.approve([]);
      });
      const approvals = ws.send.mock.calls
        .map(([raw]) => JSON.parse(raw))
        .filter((msg) => msg.type === "approve");
      expect(approvals).toEqual([
        { type: "approve", approved_ids: [], approval_token: "gate-1" },
        { type: "approve", approved_ids: [], approval_token: "gate-2" },
      ]);
    } finally {
      unmount();
    }
  });

  it("keeps the active offer and socket usable after a recoverable approval error", async () => {
    const { result, unmount, ws } = await startSessionWithSocket();
    try {
      sendMsg(ws, {
        type: "proposals",
        proposals: [proposalBase()],
        approval_token: "current",
      });
      sendMsg(ws, {
        type: "error",
        code: "stale_approval_gate",
        message: "Retry current gate",
        recoverable: true,
      });
      expect(result.current.status).toBe("awaiting_approval");
      expect(result.current.proposals).toHaveLength(1);
      expect(result.current.error).toBe("Retry current gate");
      expect(ws.close).not.toHaveBeenCalled();
      act(() => {
        result.current.approve([]);
      });
      expect(result.current.error).toBeNull();
      expect(
        JSON.parse(ws.send.mock.calls[ws.send.mock.calls.length - 1]![0]),
      ).toEqual({
        type: "approve",
        approved_ids: [],
        approval_token: "current",
      });
    } finally {
      unmount();
    }
  });

  it("accepts proposals omitting line_start and normalizes to 0", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      sendMsg(lastSocket(), {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(lastSocket(), validTier1());
      sendMsg(lastSocket(), {
        type: "proposals",
        proposals: [{ ...proposalBase(), line_end: 5 }],
      });

      expect(result.current.error).toBeNull();
      expect(result.current.status).toBe("awaiting_approval");
      expect(result.current.proposals).toHaveLength(1);
      expect(result.current.proposals[0]?.line_start).toBe(0);
      expect(result.current.proposals[0]?.line_end).toBe(5);
    } finally {
      unmount();
    }
  });

  it("accepts proposals omitting line_end and both line fields", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      sendMsg(lastSocket(), {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(lastSocket(), validTier1());
      sendMsg(lastSocket(), {
        type: "proposals",
        proposals: [
          { ...proposalBase(), line_start: 3 },
          { ...proposalBase(), id: "p2" },
        ],
      });

      expect(result.current.error).toBeNull();
      expect(result.current.proposals).toHaveLength(2);
      expect(result.current.proposals[0]?.line_end).toBe(0);
      expect(result.current.proposals[1]?.line_start).toBe(0);
      expect(result.current.proposals[1]?.line_end).toBe(0);
    } finally {
      unmount();
    }
  });

  it("malformed proposals preserves the persisted session and reconnect affordance", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, validTier1());
      expect(result.current.status).toBe("tier1_done");

      sendMsg(ws, { type: "proposals", proposals: [{ id: 123 }] });

      expect(result.current.error).toBe(
        "Received malformed proposals from server",
      );
      // Server session is alive: resume material must survive.
      expect(sessionStorage.getItem(STORAGE_KEY)).not.toBeNull();
      expect(ws.close).not.toHaveBeenCalled();
      // tier1_done is reconnectable → reconnect affordance per phase logic.
      expect(result.current.canReconnect).toBe(true);
      expect(result.current.status).toBe("disconnected");
    } finally {
      unmount();
    }
  });

  it("malformed tier1_complete closes the socket but preserves the persisted session", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });

      sendMsg(ws, {
        type: "tier1_complete",
        idempotency_ok: "yes",
        patches: [],
        format_diffs: [],
        report: null,
      });

      expect(result.current.error).toBe(
        "Received malformed tier1 result from server",
      );
      expect(result.current.tier1).toBeNull();
      // Non-reconnectable ("checking"): the socket must close so a later
      // valid frame cannot flip error→complete behind a dead UI.
      expect(ws.close).toHaveBeenCalledWith(1000);
      // The server session is still alive: resume material must survive
      // (unlike the terminal teardown).
      expect(sessionStorage.getItem(STORAGE_KEY)).not.toBeNull();
      // "checking" is not reconnectable → error without reconnect.
      expect(result.current.canReconnect).toBe(false);
      expect(result.current.status).toBe("error");
    } finally {
      unmount();
    }
  });

  it("malformed terminal result still tears down the session", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, validTier1());
      sendMsg(ws, {
        type: "proposals",
        proposals: [{ ...proposalBase(), line_start: 1, line_end: 2 }],
      });
      expect(result.current.status).toBe("awaiting_approval");

      sendMsg(ws, {
        type: "result",
        scan_id: 123,
        patches: [],
        report: null,
        remaining_violations: [],
      });

      expect(result.current.error).toBe(
        "Received malformed result from server",
      );
      expect(result.current.status).toBe("error");
      expect(result.current.canReconnect).toBe(false);
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
      expect(ws.close).toHaveBeenCalledWith(1000);
    } finally {
      unmount();
    }
  });

  it("rejects an array report on tier1_complete", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, {
        type: "tier1_complete",
        idempotency_ok: true,
        patches: [],
        format_diffs: [],
        report: [],
      });

      expect(result.current.tier1).toBeNull();
      expect(result.current.error).toBe(
        "Received malformed tier1 result from server",
      );
      // Non-terminal: resume material survives, but the non-reconnectable
      // socket still closes so the dead UI cannot flip to complete later.
      expect(sessionStorage.getItem(STORAGE_KEY)).not.toBeNull();
      expect(ws.close).toHaveBeenCalledWith(1000);
    } finally {
      unmount();
    }
  });

  it("rejects an array report on terminal result with teardown", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, {
        type: "result",
        scan_id: "scan-1",
        patches: [],
        report: [],
        remaining_violations: [],
      });

      expect(result.current.result).toBeNull();
      expect(result.current.error).toBe(
        "Received malformed result from server",
      );
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
      expect(ws.close).toHaveBeenCalledWith(1000);
    } finally {
      unmount();
    }
  });

  it("treats session_created with empty ids as malformed without persisting", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "",
        scan_id: "scan-1",
      });

      expect(result.current.error).toBe(
        "Received malformed session from server",
      );
      expect(result.current.sessionId).toBeNull();
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();

      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "",
      });

      expect(result.current.sessionId).toBeNull();
      expect(sessionStorage.getItem(STORAGE_KEY)).toBeNull();
    } finally {
      unmount();
    }
  });

  it("persists valid session_created ids", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      sendMsg(lastSocket(), {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });

      expect(result.current.sessionId).toBe("sess-1");
      expect(result.current.scanId).toBe("scan-1");
      const raw = sessionStorage.getItem(STORAGE_KEY);
      assert.isNotNull(raw);
      expect(JSON.parse(raw)).toMatchObject({
        sessionId: "sess-1",
        scanId: "scan-1",
      });
    } finally {
      unmount();
    }
  });

  it("accepts explicit-null line fields (Python None) and normalizes to 0", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      sendMsg(lastSocket(), {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(lastSocket(), validTier1());
      sendMsg(lastSocket(), {
        type: "proposals",
        proposals: [
          { ...proposalBase(), line_start: null, line_end: null },
          { ...proposalBase(), id: "p2", line_start: null, line_end: 7 },
        ],
      });

      expect(result.current.error).toBeNull();
      expect(result.current.status).toBe("awaiting_approval");
      expect(result.current.proposals).toHaveLength(2);
      expect(result.current.proposals[0]?.line_start).toBe(0);
      expect(result.current.proposals[0]?.line_end).toBe(0);
      expect(result.current.proposals[1]?.line_start).toBe(0);
      expect(result.current.proposals[1]?.line_end).toBe(7);
    } finally {
      unmount();
    }
  });

  it("accepts patches omitting applied_rules and normalizes to []", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      // Old servers omit applied_rules on tier1_complete patches.
      sendMsg(ws, {
        type: "tier1_complete",
        idempotency_ok: true,
        patches: [{ file: "site.yml", diff: "@@ -1 +1 @@" }],
        format_diffs: [],
        report: null,
      });

      expect(result.current.error).toBeNull();
      expect(result.current.status).toBe("tier1_done");
      expect(result.current.tier1?.patches).toHaveLength(1);
      expect(result.current.tier1?.patches[0]?.applied_rules).toEqual([]);

      sendMsg(ws, {
        type: "proposals",
        proposals: [{ ...proposalBase(), line_start: 1, line_end: 2 }],
      });
      // Old servers omit applied_rules on terminal result patches too.
      sendMsg(ws, {
        type: "result",
        scan_id: "scan-1",
        patches: [{ file: "site.yml", diff: "@@ -1 +1 @@" }],
        report: null,
        remaining_violations: [],
      });

      expect(result.current.error).toBeNull();
      expect(result.current.status).toBe("complete");
      expect(result.current.result?.patches).toHaveLength(1);
      expect(result.current.result?.patches[0]?.applied_rules).toEqual([]);
    } finally {
      unmount();
    }
  });

  it("malformed proposals clears a previously accepted stale set", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, validTier1());
      sendMsg(ws, {
        type: "proposals",
        proposals: [{ ...proposalBase(), line_start: 1, line_end: 2 }],
      });
      expect(result.current.status).toBe("awaiting_approval");
      expect(result.current.proposals).toHaveLength(1);

      sendMsg(ws, { type: "proposals", proposals: [{ id: 123 }] });

      // Approving the stale set must be impossible.
      expect(result.current.proposals).toHaveLength(0);
      expect(result.current.error).toBe(
        "Received malformed proposals from server",
      );
      expect(ws.close).not.toHaveBeenCalled();
    } finally {
      unmount();
    }
  });

  it("ignores a consecutive same-type malformed frame after taint (no re-error)", async () => {
    const { result, unmount } = await startSessionWithSocket();
    try {
      const ws = lastSocket();
      sendMsg(ws, {
        type: "session_created",
        session_id: "sess-1",
        scan_id: "scan-1",
      });
      sendMsg(ws, validTier1());
      sendMsg(ws, {
        type: "proposals",
        proposals: [{ ...proposalBase(), line_start: 1, line_end: 2 }],
      });

      // First malformed frame: surfaces and clears the stale set.
      sendMsg(ws, { type: "proposals", proposals: [{ id: 123 }] });
      expect(result.current.error).toBe(
        "Received malformed proposals from server",
      );
      expect(result.current.proposals).toHaveLength(0);

      // A consecutive same-type malformed frame is tainted: fully ignored —
      // no re-error, no extra close, socket kept open.
      sendMsg(ws, { type: "proposals", proposals: [{ id: 456 }] });
      expect(result.current.error).toBe(
        "Received malformed proposals from server",
      );
      expect(result.current.proposals).toHaveLength(0);
      expect(result.current.status).toBe("disconnected");
      expect(ws.close).not.toHaveBeenCalled();
    } finally {
      unmount();
    }
  });
});
