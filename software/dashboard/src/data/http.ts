/**
 * HTTP adapter for the Auralis gateway (software/backend), following the frontend integration guides in
 * documentation/system-architecture/:
 *
 *  - frontend-authentication-integration.md: enrolment with a code printed on the gateway console; the access
 *    credential in memory only (never web storage, URLs or logs); the HttpOnly refresh cookie with
 *    `credentials: "include"`; `X-Auralis-Request: 1` on the bootstrap operations; one refresh at a time per browser
 *    (Web Locks) shared between tabs (BroadcastChannel); refresh once after a 401, never in a loop.
 *  - frontend-device-integration.md: device operations, Idempotency-Key on registration, live snapshot polling.
 *  - frontend-session-integration.md: pages, strict query parameters, tail refresh and reconciliation.
 *  - frontend-privacy-consent-integration.md: consent decisions are never repeated automatically.
 *
 * Only operations in contracts/openapi/implemented-v1.json are called. Planned operations (exports, notifications,
 * preferences, deletion, sync, link diagnostics, the WebSocket stream) reject with `not_served`, so their screens show
 * "not available in this version" instead of invented data. Nothing here falls back to simulated data.
 */
import { ApiError, type DataSource, type Page, type RealtimeClient, type RestClient } from "./adapter";
import {
  LiveSnapshot,
  type AuthSession,
  type CapabilityView,
  type CompatibilityReport,
  type ConnectionAttempt,
  type ConsentRecord,
  type DeviceHealth,
  type DiscoveryState,
  type EnrolmentCodeReceipt,
  type FeatureAvailability,
  type LocalIdentity,
  type PrivacySummary,
  type RecordingSession,
  type RegisteredDevice,
  type SessionAnalytics,
  type SessionTimeline,
  type TrendBucket,
  type DataGap,
  type UserAnnotation,
  type AuthClient,
  type UsbPortList,
  type UsbRawSamples,
} from "../domain/contracts";
import { createPollingRealtime } from "./live";

export interface HttpConfig {
  /** Backend origin, e.g. http://127.0.0.1:8765. Must use the same host name as the page (refresh cookie). */
  baseUrl: string;
}

export interface InferenceWindowRecordWire {
  record?: "inference_window";
  provenance: { record_key: string; boot_id: string; origin: string; received_at: string; [k: string]: unknown };
  window: {
    device_seq: number;
    inference: { state: "valid" | "withheld" | "not_ready"; reasons: string[] };
    features: { hr_mean_bpm: number | null };
    signal: { eda_mean_us: number | null; motion_sd_g: number | null; ppg_quality: number | null };
    decision: { smoothed_alert: boolean | null };
    [k: string]: unknown;
  };
  window_end: { earliest: string | null; latest: string };
}

interface WirePage<T> {
  items: T[];
  page: { next_cursor: string | null; has_more: boolean; limit: number };
}

type Access = { token: string; expiresAt: number };

/** Events the app listens to: the session ended (refresh refused) or another tab enrolled / logged out. */
export type AuthEvent = { type: "ended" } | { type: "access" };

const BOOTSTRAP = { "X-Auralis-Request": "1", "Content-Type": "application/json" };

/** Only the listed query parameters, each once; unset ones left out (authentication guide section 3). */
export function query(params: Record<string, string | number | null | undefined>): string {
  const q = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) if (value != null && value !== "") q.set(name, String(value));
  const text = q.toString();
  return text ? `?${text}` : "";
}

async function problem(r: Response): Promise<ApiError> {
  const cid = r.headers.get("X-Request-ID") ?? "unknown";
  let code = r.status === 404 ? "not_found" : "internal_error";
  let retryable = false;
  try {
    const j = (await r.json()) as { error?: { code?: string; retryable?: boolean } };
    code = j.error?.code ?? code;
    retryable = Boolean(j.error?.retryable);
  } catch {
    /* non-JSON error body: keep the generic code */
  }
  const e = new ApiError(code, r.status, cid, retryable);
  const after = Number(r.headers.get("Retry-After"));
  if (Number.isFinite(after) && after > 0) (e as ApiError & { retryAfterS?: number }).retryAfterS = after;
  return e;
}

/**
 * A hint, not a credential: whether this browser has a gateway session it could restore after a reload. It saves a
 * refresh request (and a 401 in the console) on a first visit. The session itself lives only in the HttpOnly cookie.
 */
const SESSION_HINT = "auralis.gateway-session-hint";
const hint = {
  get: () => {
    try {
      return localStorage.getItem(SESSION_HINT) === "1";
    } catch {
      return true; // without storage, always try the cookie
    }
  },
  set: (on: boolean) => {
    try {
      if (on) localStorage.setItem(SESSION_HINT, "1");
      else localStorage.removeItem(SESSION_HINT);
    } catch {
      /* nothing kept */
    }
  },
};

export function createHttpSource(cfg: HttpConfig): DataSource {
  const API = cfg.baseUrl.replace(/\/$/, "");
  let access: Access | null = null; // memory only, per tab
  const listeners = new Set<(e: AuthEvent) => void>();
  const emit = (e: AuthEvent) => listeners.forEach((l) => l(e));
  const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("auralis-auth") : null;
  if (channel)
    channel.onmessage = (e: MessageEvent<{ type: string; access?: Access }>) => {
      if (e.data.type === "access" && e.data.access) {
        access = e.data.access; // another tab refreshed or enrolled
        emit({ type: "access" });
      }
      if (e.data.type === "ended") {
        access = null; // logout or end of session elsewhere
        emit({ type: "ended" });
      }
    };

  const api = (path: string, init: RequestInit = {}): Promise<Response> => {
    const headers = new Headers(init.headers);
    if (access) headers.set("Authorization", `Bearer ${access.token}`);
    return fetch(API + path, { ...init, headers, credentials: "include", cache: "no-store" });
  };

  type Refreshed = "ok" | "ended" | "retry";
  let inThisTab: Promise<Refreshed> | null = null;
  const refreshHoldingLock = async (refused: string | null): Promise<Refreshed> => {
    if (access && access.token !== refused && access.expiresAt - Date.now() > 60_000) return "ok";
    let r: Response;
    try {
      r = await fetch(`${API}/api/v1/auth/session/refresh`, { method: "POST", credentials: "include", headers: { "X-Auralis-Request": "1" } });
    } catch {
      return "retry"; // gateway unreachable: the session may still be intact
    }
    if (r.status === 200) {
      const s = (await r.json()) as AuthSession;
      access = { token: s.access_token, expiresAt: Date.now() + s.expires_in_s * 1000 };
      hint.set(true);
      channel?.postMessage({ type: "access", access });
      return "ok";
    }
    if (r.status === 401) {
      access = null;
      hint.set(false);
      channel?.postMessage({ type: "ended" });
      emit({ type: "ended" });
      return "ended";
    }
    return "retry"; // 403 configuration error, 429 or 503: the session is intact
  };
  const refresh = (refused: string | null = null): Promise<Refreshed> => {
    const run = () => refreshHoldingLock(refused);
    if (!inThisTab) {
      const held: Promise<Refreshed> = typeof navigator !== "undefined" && navigator.locks ? (navigator.locks.request("auralis-refresh", run) as unknown as Promise<Refreshed>) : run();
      inThisTab = held.finally(() => {
        inThisTab = null;
      });
    }
    return inThisTab;
  };

  // Whether the last bearer request failed to reach the gateway; the first one that reaches it again tells the
  // live feed, which then reads at once instead of waiting out its back-off.
  let unreachable = false;
  const onReachable = new Set<() => void>();
  const reached = () => {
    if (!unreachable) return;
    unreachable = false;
    for (const cb of [...onReachable]) cb();
  };

  /** A bearer operation: refresh before expiry and once after a 401; never in a loop. */
  const call = async (path: string, init: RequestInit = {}): Promise<Response> => {
    if (!access || access.expiresAt - Date.now() < 60_000) await refresh();
    const sent = access?.token ?? null;
    let r: Response;
    try {
      r = await api(path, init);
    } catch {
      unreachable = true;
      throw new ApiError("gateway_unreachable", 0, "network", true);
    }
    reached();
    if (r.status !== 401) return r;
    return (await refresh(sent)) === "ok" ? api(path, init) : r;
  };
  const json = async <T>(path: string, init: RequestInit = {}, ok: number[] = [200]): Promise<T> => {
    const r = await call(path, init);
    if (!ok.includes(r.status)) throw await problem(r);
    return (await r.json()) as T;
  };
  const post = <T>(path: string, body?: unknown, extra: Record<string, string> = {}, ok: number[] = [200, 201, 202]): Promise<T> =>
    json<T>(path, { method: "POST", headers: { ...(body !== undefined ? { "Content-Type": "application/json" } : {}), ...extra }, ...(body !== undefined ? { body: JSON.stringify(body) } : {}) }, ok);
  /** Every page of a list, one after another (at most `max` items). */
  const all = async <T>(path: string, params: Record<string, string | number | null | undefined> = {}, max = 5000): Promise<T[]> => {
    const out: T[] = [];
    let cursor: string | null = null;
    do {
      const body: WirePage<T> = await json<WirePage<T>>(path + query({ ...params, limit: 500, cursor }));
      out.push(...body.items);
      cursor = body.page.next_cursor;
    } while (cursor !== null && out.length < max);
    return out;
  };
  const notServed = (op: string) => () => Promise.reject(new ApiError("not_served", 404, `planned:${op}`, false));

  const rest: RestClient = {
    // ---------------------------------------------------------------- authentication
    async request_enrolment_code({ label, scopes }) {
      let r: Response;
      try {
        r = await fetch(`${API}/api/v1/auth/enrolment-codes`, { method: "POST", credentials: "include", headers: BOOTSTRAP, body: JSON.stringify(scopes ? { label, scopes } : { label }) });
      } catch {
        throw new ApiError("gateway_unreachable", 0, "network", true);
      }
      if (r.status !== 202) throw await problem(r);
      return (await r.json()) as EnrolmentCodeReceipt;
    },
    async enrol_client({ code }) {
      let r: Response;
      try {
        r = await fetch(`${API}/api/v1/auth/enrolment`, { method: "POST", credentials: "include", headers: BOOTSTRAP, body: JSON.stringify({ code: code.trim() }) });
      } catch {
        throw new ApiError("gateway_unreachable", 0, "network", true);
      }
      if (r.status !== 201) throw await problem(r);
      const s = (await r.json()) as AuthSession;
      access = { token: s.access_token, expiresAt: Date.now() + s.expires_in_s * 1000 };
      hint.set(true);
      channel?.postMessage({ type: "access", access });
      return s;
    },
    async end_session() {
      try {
        await fetch(`${API}/api/v1/auth/session/logout`, { method: "POST", credentials: "include", headers: { "X-Auralis-Request": "1" } });
      } finally {
        access = null;
        hint.set(false);
        channel?.postMessage({ type: "ended" });
      }
    },
    get_local_identity: () => json<LocalIdentity>("/api/v1/identity"),

    // ---------------------------------------------------------------- devices (frontend-device-integration.md)
    list_feature_availability: () => json<FeatureAvailability[]>("/api/v1/features"),
    async list_devices(): Promise<Page<RegisteredDevice>> {
      const items = await all<RegisteredDevice>("/api/v1/devices", {}, 64);
      return { items, next_cursor: null };
    },
    get_device: (id) => json<RegisteredDevice>(`/api/v1/devices/${encodeURIComponent(id)}`),
    update_device: (id, body) => json<RegisteredDevice>(`/api/v1/devices/${encodeURIComponent(id)}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    get_device_capabilities: (id) => json<CapabilityView>(`/api/v1/devices/${encodeURIComponent(id)}/capabilities`),
    get_device_compatibility: (id) => json<CompatibilityReport>(`/api/v1/devices/${encodeURIComponent(id)}/compatibility`),
    get_device_health: (id) => json<DeviceHealth>(`/api/v1/devices/${encodeURIComponent(id)}/status`),
    async get_live_snapshot(id) {
      const raw = await json<unknown>(`/api/v1/devices/${encodeURIComponent(id)}/live`);
      const parsed = LiveSnapshot.safeParse(raw);
      if (!parsed.success) throw new ApiError("response_validation_failed", 200, "live", false);
      return parsed.data;
    },
    request_connection: (id) => post<ConnectionAttempt>(`/api/v1/devices/${encodeURIComponent(id)}/connection-attempts`, undefined, {}, [202]),
    get_discovery: () => json<DiscoveryState>("/api/v1/discovery"),
    async get_transport() {
      let r: Response;
      try {
        r = await fetch(`${API}/health/ready`, { cache: "no-store", credentials: "omit" });
      } catch {
        throw new ApiError("gateway_unreachable", 0, "network", true);
      }
      const body = (await r.json().catch(() => null)) as { components?: { name: string; state: string | null }[] } | null;
      const state = body?.components?.find((c) => c.name === "ble_transport")?.state ?? null;
      return { link: state === "usb_serial_bench" ? "usb_serial_bench" : state === "simulated" ? "simulated" : state ? "ble" : "none" };
    },
    start_scan: (durationS) => post<DiscoveryState>("/api/v1/discovery/scans", { duration_s: durationS }, {}, [202]),
    register_device: (body, key) => post<RegisteredDevice>("/api/v1/devices", body, { "Idempotency-Key": key }, [201]),
    get_link_diagnostics: notServed("get_link_diagnostics") as RestClient["get_link_diagnostics"],

    // ---------------------------------------------------------------- sessions (frontend-session-integration.md)
    async list_sessions(params = {}): Promise<Page<RecordingSession>> {
      const items = await all<RecordingSession>("/api/v1/sessions", { device_id: params.device_id, origin: params.origin, started_after: params.started_after, started_before: params.started_before }, 500);
      return { items, next_cursor: null };
    },
    list_session_gaps: (id) => all<DataGap>(`/api/v1/sessions/${encodeURIComponent(id)}/gaps`),
    list_session_annotations: (id) => all<UserAnnotation>(`/api/v1/sessions/${encodeURIComponent(id)}/annotations`, {}, 1000),
    create_session_annotation: (id, body, key) => post<UserAnnotation>(`/api/v1/sessions/${encodeURIComponent(id)}/annotations`, body, { "Idempotency-Key": key }, [200, 201]),
    list_auth_clients: () => json<AuthClient[]>("/api/v1/auth/clients"),
    revoke_auth_client: (id) => post<AuthClient>(`/api/v1/auth/clients/${encodeURIComponent(id)}/revocation`, undefined, {}, [200]),
    disconnect_device: (id) => post<ConnectionAttempt>(`/api/v1/devices/${encodeURIComponent(id)}/disconnection`, undefined, {}, [200]),
    list_usb_ports: () => json<UsbPortList>("/api/v1/bench/usb/ports"),
    list_usb_raw_samples: () => json<UsbRawSamples>("/api/v1/bench/usb/raw"),
    select_usb_port: (port) => json<UsbPortList>("/api/v1/bench/usb/port", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ port }) }),
    revoke_device: (id, key) => post<RegisteredDevice>(`/api/v1/devices/${encodeURIComponent(id)}/revocation`, undefined, { "Idempotency-Key": key }, [200]),
    get_session: (id) => json<RecordingSession>(`/api/v1/sessions/${encodeURIComponent(id)}`),
    get_session_analytics: (id) => json<SessionAnalytics>(`/api/v1/sessions/${encodeURIComponent(id)}/analytics`),
    async list_session_inferences(id): Promise<SessionTimeline> {
      const records = await all<InferenceWindowRecordWire>(`/api/v1/sessions/${encodeURIComponent(id)}/inferences`);
      return { session_id: id, step_ms: 5000, points: records.map(toTimelinePoint) };
    },
    async get_trends(p) {
      if (!p.device_id) throw new ApiError("device_required", 422, "trends", false);
      const day = 86_400_000;
      const to = new Date(Math.ceil(Date.now() / day) * day);
      const from = new Date(to.getTime() - p.days * day);
      return json<TrendBucket[]>(`/api/v1/analytics/trends${query({ device_id: p.device_id, from: from.toISOString().replace(".000Z", "Z"), to: to.toISOString().replace(".000Z", "Z"), bucket: "day", origin: p.origin })}`);
    },

    // ---------------------------------------------------------------- consent and privacy
    list_consents: () => json<ConsentRecord[]>("/api/v1/consents"),
    grant_consent: (change) => post<ConsentRecord>("/api/v1/consents", change, {}, [200, 201]),
    withdraw_consent: (purpose) => post<ConsentRecord>(`/api/v1/consents/${encodeURIComponent(purpose)}/withdrawal`, undefined, {}, [200]),
    get_privacy_summary: () => json<PrivacySummary>("/api/v1/privacy"),
    async replace_retention(recordsDays) {
      const current = await json<PrivacySummary>("/api/v1/privacy");
      await json<unknown>("/api/v1/privacy/retention", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ records_days: recordsDays, logs_days: current.retention.logs_days }) });
      return json<PrivacySummary>("/api/v1/privacy");
    },

    // ---------------------------------------------------------------- planned in the backend: not served
    get_sync_status: notServed("get_sync_status") as RestClient["get_sync_status"],
    list_notifications: notServed("list_notifications") as RestClient["list_notifications"],
    acknowledge_notification: notServed("acknowledge_notification") as RestClient["acknowledge_notification"],
    get_preferences: notServed("get_preferences") as RestClient["get_preferences"],
    replace_preferences: notServed("replace_preferences") as RestClient["replace_preferences"],
    create_export: notServed("create_export") as RestClient["create_export"],
    get_export: notServed("get_export") as RestClient["get_export"],
    download_export: notServed("download_export") as RestClient["download_export"],
    create_deletion_request: notServed("create_deletion_request") as RestClient["create_deletion_request"],
    get_deletion_request: notServed("get_deletion_request") as RestClient["get_deletion_request"],
  };

  const realtime: RealtimeClient = createPollingRealtime({
    onReachable: (cb) => {
      onReachable.add(cb);
      return () => void onReachable.delete(cb);
    },
    snapshot: (id) => rest.get_live_snapshot(id),
    compatibility: (id) => rest.get_device_compatibility(id),
    async page(path, cursor) {
      const body = await json<WirePage<unknown>>(path + query({ limit: 100, cursor }));
      return { items: body.items, next_cursor: body.page.next_cursor };
    },
  });

  return {
    kind: "http",
    rest,
    realtime,
    now: () => Date.now(),
    auth: {
      /** After a page reload: the refresh cookie may still hold a session (authentication guide section 4). */
      async restore() {
        if (!hint.get()) return false; // never signed in from this browser: nothing to restore
        return (await refresh()) === "ok";
      },
      onEnded(l) {
        const f = (e: AuthEvent) => e.type === "ended" && l();
        listeners.add(f);
        return () => listeners.delete(f);
      },
    },
  };
}

/** One stored window, reduced to what the recording screen draws. Values are the record's own; nothing is derived. */
export function toTimelinePoint(r: InferenceWindowRecordWire): SessionTimeline["points"][number] {
  const w = r.window;
  const valid = w.inference.state === "valid";
  return {
    seq: w.device_seq,
    t: r.window_end.latest,
    state: w.inference.state,
    reason: w.inference.reasons[0] ?? null,
    hr_bpm: valid ? w.features.hr_mean_bpm : null,
    eda_us: w.signal.eda_mean_us,
    motion_sd_g: w.signal.motion_sd_g,
    ppg_quality: w.signal.ppg_quality,
    smoothed_alert: valid ? w.decision.smoothed_alert : null,
  };
}
