import type { ApmeSessionSocket } from "@apme/client";
import { vi } from "vitest";

export class MockWebSocket implements ApmeSessionSocket {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSING = 2;
  static readonly CLOSED = 3;
  static instances: MockWebSocket[] = [];

  readyState = MockWebSocket.OPEN;
  onopen: ApmeSessionSocket["onopen"] = null;
  onmessage: ApmeSessionSocket["onmessage"] = null;
  onerror: ApmeSessionSocket["onerror"] = null;
  onclose: ApmeSessionSocket["onclose"] = null;
  send = vi.fn<(data: string) => void>();
  close = vi.fn((_code?: number) => {
    this.readyState = MockWebSocket.CLOSED;
  });

  constructor(readonly url: string) {
    MockWebSocket.instances.push(this);
  }
}

export function lastSocket(): MockWebSocket {
  const socket = MockWebSocket.instances[MockWebSocket.instances.length - 1];
  if (!socket) throw new Error("expected a WebSocket to have been created");
  return socket;
}
