/**
 * HTTP + WebSocket adapter for the gateway (planned).
 *
 * Not wired into the app yet: at baseline 72ed46a only /health/* is served. This file fixes the
 * integration shape agreed in ADR-B11 so swapping the mock is mechanical:
 *  - access credential held in memory only (never localStorage/sessionStorage, never in URLs);
 *  - refresh via the gateway's HttpOnly SameSite=Strict cookie, with a custom header for the
 *    Origin/CSRF check;
 *  - realtime via a single-use ticket from POST /api/v1/realtime/tickets;
 *  - errors decoded from the ErrorResponse envelope; X-Request-ID kept as the correlation id.
 * Each operation is enabled only when its x-implementation-status becomes "implemented".
 */
import { ApiError, type DataSource, type RestClient } from "./adapter";

export interface HttpConfig {
  baseUrl: string; // exact origin agreed with the gateway, e.g. http://127.0.0.1:8765
  getAccessToken: () => string | null; // in-memory holder owned by the auth layer
}

const PLANNED: Record<keyof RestClient, [method: string, path: string]> = {
  request_enrolment_code: ["POST", "/api/v1/auth/enrolment-codes"],
  enrol_client: ["POST", "/api/v1/auth/enrolment"],
  get_local_identity: ["GET", "/api/v1/identity"],
  request_connection: ["POST", "/api/v1/devices/{device_id}/connection-attempts"],
  list_devices: ["GET", "/api/v1/devices"],
  get_device: ["GET", "/api/v1/devices/{device_id}"],
  get_device_capabilities: ["GET", "/api/v1/devices/{device_id}/capabilities"],
  get_link_diagnostics: ["GET", "/api/v1/devices/{device_id}/status"],
  list_feature_availability: ["GET", "/api/v1/features"],
  get_sync_status: ["GET", "/api/v1/sync/status"],
  list_sessions: ["GET", "/api/v1/sessions"],
  get_session: ["GET", "/api/v1/sessions/{session_id}"],
  get_session_analytics: ["GET", "/api/v1/sessions/{session_id}/analytics"],
  list_session_inferences: ["GET", "/api/v1/sessions/{session_id}/inferences"],
  get_trends: ["GET", "/api/v1/analytics/trends"],
  list_notifications: ["GET", "/api/v1/notifications"],
  acknowledge_notification: ["POST", "/api/v1/notifications/{notification_id}/acknowledgement"],
  get_preferences: ["GET", "/api/v1/preferences"],
  replace_preferences: ["PUT", "/api/v1/preferences"],
  list_consents: ["GET", "/api/v1/consents"],
  grant_consent: ["POST", "/api/v1/consents"],
  withdraw_consent: ["POST", "/api/v1/consents/{purpose}/withdrawal"],
  get_privacy_summary: ["GET", "/api/v1/privacy"],
  replace_retention: ["PUT", "/api/v1/privacy/retention"],
  create_export: ["POST", "/api/v1/exports"],
  get_export: ["GET", "/api/v1/exports/{export_id}"],
  download_export: ["GET", "/api/v1/exports/{export_id}/content"],
  create_deletion_request: ["POST", "/api/v1/deletion-requests"],
  get_deletion_request: ["GET", "/api/v1/deletion-requests/{deletion_id}"],
};

export async function request<T>(cfg: HttpConfig, method: string, path: string, body?: unknown, headers: Record<string, string> = {}): Promise<T> {
  const token = cfg.getAccessToken();
  const res = await fetch(cfg.baseUrl + path, {
    method,
    credentials: "include",
    cache: "no-store",
    headers: {
      Accept: "application/json",
      "X-Auralis-Client": "web",
      ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  if (!res.ok) {
    const cid = res.headers.get("X-Request-ID") ?? "unknown";
    let code = "internal_error";
    let retryable = false;
    try {
      const j = (await res.json()) as { error?: { code?: string; retryable?: boolean } };
      code = j.error?.code ?? code;
      retryable = Boolean(j.error?.retryable);
    } catch {
      /* non-JSON error body: keep the generic code */
    }
    throw new ApiError(code, res.status, cid, retryable);
  }
  return (await res.json()) as T;
}

export function createHttpSource(_cfg: HttpConfig): DataSource {
  const notServed = (op: string) => () => Promise.reject(new ApiError("not_implemented_in_gateway", 501, `planned:${op}`, false));
  const rest = Object.fromEntries(Object.keys(PLANNED).map((op) => [op, notServed(op)])) as unknown as RestClient;
  return {
    kind: "http",
    rest,
    now: () => Date.now(),
    realtime: {
      connect() {
        // 1. POST /api/v1/realtime/tickets -> single-use ticket; 2. open ws with the ticket in the
        // first message (not the URL); 3. send subscribe; 4. pass raw frames to onBatch.
        throw new Error("Realtime gateway not available at this baseline.");
      },
    },
  };
}

export { PLANNED as PLANNED_OPERATIONS };
