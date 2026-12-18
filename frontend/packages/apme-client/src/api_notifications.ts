// Notifications.
import type { NotificationItem, PaginatedResponse } from "./types.js";
import { getApmeApiAdapter } from "./transport.js";
import type { ApmeApiAdapter } from "./transport.js";
import { apiFetch, discardResponse, request } from "./api_core.js";

/** List notifications, optionally limited to unread entries. */
export function listNotifications(
  limit = 50,
  offset = 0,
  unreadOnly = false,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<PaginatedResponse<NotificationItem>> {
  let url = `/notifications?limit=${limit}&offset=${offset}`;
  if (unreadOnly) url += "&unread_only=true";
  return request(url, undefined, adapter);
}

/** Mark a notification as read. */
export async function markNotificationRead(
  id: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/${id}/read`,
    { method: "PATCH" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}

/** Mark every notification as read. */
export async function markAllNotificationsRead(
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/read-all`,
    { method: "POST" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}

/** Delete one notification. */
export async function deleteNotification(
  id: number,
  adapter: ApmeApiAdapter = getApmeApiAdapter(),
): Promise<void> {
  const res = await apiFetch(
    `/notifications/${id}`,
    { method: "DELETE" },
    adapter,
  );
  try {
    if (!res.ok) throw new Error(`${res.status}`);
  } finally {
    await discardResponse(res);
  }
}
