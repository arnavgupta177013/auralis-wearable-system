import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createHttpSource, query, toTimelinePoint, type InferenceWindowRecordWire } from "../src/data/http";
import { createPollingRealtime, IDLE_POLL_MS, STREAMING_POLL_MS } from "../src/data/live";
import { ApiError } from "../src/data/adapter";
import { LiveSnapshot, RealtimeMessage } from "../src/domain/contracts";
import { ingest, initialState } from "../src/state/stream";
import { liveView } from "../src/domain/view";
import gateway from "./fixtures/gateway_responses.json";

/**
 * Backend mode. The fixture holds responses of the real backend application (software/backend, create_app) served by
 * tools/frontend_dev_gateway.py with its scripted synthetic wearable: simulated records, no device and no person.
 */
const DEV = gateway.device.device_id;

describe("gateway contract", () => {
  it("the live snapshot of the real backend passes the app's schema", () => {
    expect(LiveSnapshot.safeParse(gateway.live_snapshot).success).toBe(true);
  });

  it("stored windows, status records and gaps of the real backend pass the realtime message schemas", () => {
    const env = (type: string, body: object, seq: number) => ({ v: 1, seq, sent_at: "2026-12-29T06:00:00Z", type, device_id: DEV, change_cursor: null, ...body });
    let seq = 0;
    const msgs = [
      ...gateway.inferences.items.map((record) => env("inference_window", { record }, ++seq)),
      ...gateway.device_status.items.map((record) => env("device_status", { record }, ++seq)),
      ...gateway.gaps.items.map((gap) => env("data_gap", { gap }, ++seq)),
      { v: 1, seq: ++seq, sent_at: "2026-12-29T06:00:00Z", type: "compatibility_assessed", device_id: DEV, report: gateway.compatibility },
    ];
    expect(gateway.inferences.items.length).toBeGreaterThan(0);
    expect(gateway.gaps.items.length).toBeGreaterThan(0);
    for (const m of msgs) {
      const r = RealtimeMessage.safeParse(m);
      expect(r.success, `${m.type}: ${r.success ? "" : JSON.stringify(r.error.issues[0])}`).toBe(true);
    }
  });

  it("records keep their gateway provenance: the simulated origin is never shown as device data", () => {
    for (const r of gateway.inferences.items) expect(r.provenance.origin).toBe("simulated");
    for (const s of gateway.sessions) expect(s.origin).toBe("simulated");
  });

  it("a stored window reduces to the recording point with the record's own values", () => {
    const r = gateway.inferences.items[0] as unknown as InferenceWindowRecordWire;
    const p = toTimelinePoint(r);
    expect(p.seq).toBe(r.window.device_seq);
    expect(p.t).toBe(r.window_end.latest);
    expect(p.eda_us).toBe(r.window.signal.eda_mean_us);
    expect(p.hr_bpm).toBe(r.window.inference.state === "valid" ? r.window.features.hr_mean_bpm : null);
  });
});

describe("live feed by polling", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  const snap = (over: Partial<Record<string, unknown>> = {}) => ({ ...(gateway.live_snapshot as Record<string, unknown>), ...over });
  const flush = async () => {
    for (let i = 0; i < 20; i++) await Promise.resolve();
  };

  it("turns the backend's snapshot and stored records into validated messages; freshness and state are the backend's", async () => {
    const batches: unknown[][] = [];
    const pages: (string | null)[] = [];
    const rt = createPollingRealtime({
      snapshot: async () => LiveSnapshot.parse(snap({ connection_state: "streaming", inference_freshness: "current", status_freshness: "current" })),
      compatibility: async () => gateway.compatibility as never,
      page: async (path, cursor) => {
        pages.push(`${path.split("/").pop()}@${cursor}`);
        if (path.endsWith("/inferences")) return { items: cursor ? [] : gateway.inferences.items, next_cursor: cursor ? null : "c2" };
        if (path.endsWith("/device-status")) return { items: gateway.device_status.items, next_cursor: null };
        return { items: [], next_cursor: null };
      },
      visible: () => true,
      onVisible: () => () => undefined,
    });
    const stop = rt.connect(DEV, (b) => batches.push(b));
    await flush();
    let s = initialState(DEV);
    for (const m of batches.flat()) s = ingest(s, m, Date.now());
    expect(s.counters.rejected).toBe(0);
    expect(s.connection).toBe("streaming");
    expect(s.freshness).toEqual({ inference: "current", status: "current" });
    expect(s.windows.length).toBe(gateway.inferences.items.length);
    expect(s.status).not.toBeNull();
    expect(s.origin).toBe("simulated");
    // the next poll re-reads from the cursor of the last page held, after the streaming interval
    await vi.advanceTimersByTimeAsync(STREAMING_POLL_MS);
    expect(pages.filter((p) => p?.startsWith("inferences"))).toEqual(["inferences@null", "inferences@c2", "inferences@c2"]);
    stop();
  });

  it("polls more slowly when not streaming, and pauses while the page is hidden", async () => {
    let calls = 0;
    let shown = true;
    let wake: () => void = () => undefined;
    const rt = createPollingRealtime({
      snapshot: async () => {
        calls++;
        return LiveSnapshot.parse(snap({ connection_state: "disconnected", session_id: null }));
      },
      compatibility: async () => gateway.compatibility as never,
      page: async () => ({ items: [], next_cursor: null }),
      visible: () => shown,
      onVisible: (cb) => ((wake = cb), () => undefined),
    });
    const stop = rt.connect(DEV, () => undefined);
    await flush();
    expect(calls).toBe(1);
    await vi.advanceTimersByTimeAsync(STREAMING_POLL_MS);
    expect(calls).toBe(1);
    await vi.advanceTimersByTimeAsync(IDLE_POLL_MS - STREAMING_POLL_MS);
    expect(calls).toBe(2);
    shown = false;
    await vi.advanceTimersByTimeAsync(IDLE_POLL_MS * 3);
    expect(calls).toBe(2);
    shown = true;
    wake();
    await flush();
    expect(calls).toBe(3);
    stop();
  });

  it("a failed read delivers nothing (no heartbeat), reports the problem, and waits out 429 Retry-After", async () => {
    const batches: unknown[][] = [];
    const problems: (ApiError | null)[] = [];
    let n = 0;
    const rt = createPollingRealtime({
      snapshot: async () => {
        n++;
        const e = new ApiError("rate_limited", 429, "x", true) as ApiError & { retryAfterS?: number };
        e.retryAfterS = 30;
        throw e;
      },
      compatibility: async () => gateway.compatibility as never,
      page: async () => ({ items: [], next_cursor: null }),
      visible: () => true,
      onVisible: () => () => undefined,
    });
    const stop = rt.connect(DEV, (b) => batches.push(b), (p) => problems.push(p));
    await flush();
    expect(batches).toEqual([]);
    expect(problems.map((p) => p?.code)).toEqual(["rate_limited"]);
    await vi.advanceTimersByTimeAsync(29_000);
    expect(n).toBe(1);
    await vi.advanceTimersByTimeAsync(1_000);
    expect(n).toBe(2);
    stop();
  });

  it("after the gateway was unreachable, polls as soon as the gateway answers again instead of waiting out the back-off", async () => {
    let n = 0;
    let down = true;
    let reachable: () => void = () => undefined;
    const rt = createPollingRealtime({
      snapshot: async () => {
        n++;
        if (down) throw new ApiError("gateway_unreachable", 0, "network", true);
        return LiveSnapshot.parse(snap({ connection_state: "disconnected", session_id: null }));
      },
      compatibility: async () => gateway.compatibility as never,
      page: async () => ({ items: [], next_cursor: null }),
      visible: () => true,
      onVisible: () => () => undefined,
      onReachable: (cb) => ((reachable = cb), () => undefined),
    });
    const states: unknown[] = [];
    const stop = rt.connect(DEV, (b) => states.push(...b.filter((m) => (m as { type: string }).type === "connection_state_changed")));
    await flush();
    await vi.advanceTimersByTimeAsync(STREAMING_POLL_MS * 2 + STREAMING_POLL_MS * 4); // two failures: the next read is 20 s away
    const failed = n;
    expect(failed).toBe(3);
    down = false;
    reachable(); // another request reached the gateway
    await flush();
    expect(n).toBe(failed + 1);
    expect(states.length).toBe(1);
    stop();
  });

  it("polls at the streaming interval while the device's state is changing", async () => {
    let calls = 0;
    const rt = createPollingRealtime({
      snapshot: async () => {
        calls++;
        return LiveSnapshot.parse(snap({ connection_state: "reconnecting", session_id: null }));
      },
      compatibility: async () => gateway.compatibility as never,
      page: async () => ({ items: [], next_cursor: null }),
      visible: () => true,
      onVisible: () => () => undefined,
    });
    const stop = rt.connect(DEV, () => undefined);
    await flush();
    expect(calls).toBe(1);
    await vi.advanceTimersByTimeAsync(STREAMING_POLL_MS);
    expect(calls).toBe(2);
    stop();
  });

  it("without new messages the live view stops claiming current values", () => {
    let s = initialState(DEV);
    const t0 = Date.parse("2026-12-29T06:00:00Z");
    s = ingest(s, { v: 1, seq: 1, sent_at: "2026-12-29T06:00:00Z", type: "connection_state_changed", device_id: DEV, from_state: "streaming", to_state: "streaming", reason: "" }, t0);
    s = ingest(s, { v: 1, seq: 2, sent_at: "2026-12-29T06:00:00Z", type: "freshness_changed", device_id: DEV, stream: "inference", freshness: "current", last_received_at: null }, t0);
    s = ingest(s, { v: 1, seq: 3, sent_at: "2026-12-29T06:00:00Z", type: "inference_window", device_id: DEV, change_cursor: null, record: gateway.inferences.items[0] }, t0);
    expect(liveView(s, t0 + 1000).kind).not.toBe("gateway_unreachable");
    expect(liveView(s, t0 + 31_000).kind).toBe("gateway_unreachable");
    expect(liveView(s, t0 + 31_000).showLiveValues).toBe(false);
  });

  it("a device whose interlock reports battery_not_fitted shows 'monitoring unavailable on this device'", () => {
    let s = initialState(DEV);
    const t0 = Date.now();
    s = ingest(s, { v: 1, seq: 1, sent_at: "2026-12-29T06:00:00Z", type: "connection_state_changed", device_id: DEV, from_state: "streaming", to_state: "streaming", reason: "" }, t0);
    s = ingest(s, { v: 1, seq: 2, sent_at: "2026-12-29T06:00:00Z", type: "device_status", device_id: DEV, change_cursor: null, record: gateway.device_status.items[0] }, t0);
    expect(gateway.device_status.items[0]!.status.hardware.power.interlock).toContain("battery_not_fitted");
    expect(liveView(s, t0).headline).toBe("Monitoring unavailable on this device");
  });

  it("no registered device: the live view says so instead of waiting", () => {
    expect(liveView(initialState(null), Date.now()).headline).toBe("No device registered");
  });
});

describe("HTTP adapter (authentication guide)", () => {
  const calls: { url: string; init: RequestInit }[] = [];
  let respond: (url: string, init: RequestInit) => Response;
  beforeEach(() => {
    calls.length = 0;
    vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
      calls.push({ url, init });
      return respond(url, init);
    });
  });
  afterEach(() => vi.unstubAllGlobals());
  const json = (status: number, body: unknown, headers: Record<string, string> = {}) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });
  const session = (token: string) => ({ access_token: token, token_type: "Bearer", expires_in_s: 900, expires_at: "2026-12-29T07:00:00Z", refresh_expires_at: "2027-01-28T06:00:00Z", client_id: "cli_x", scopes: ["read", "write", "export"] });
  const header = (i: RequestInit, name: string) => new Headers(i.headers).get(name);

  it("bootstrap operations carry X-Auralis-Request and credentials: include; the token stays in memory", async () => {
    respond = (url) => (url.endsWith("/auth/enrolment-codes") ? json(202, { code_ref: "0a0c7518", expires_at: "2026-12-29T06:10:00Z", delivery: "console" }) : url.endsWith("/auth/enrolment") ? json(201, session("tok-1")) : json(200, gateway.identity));
    const src = createHttpSource({ baseUrl: "http://127.0.0.1:8765" });
    await src.rest.request_enrolment_code({ label: "Review laptop" });
    await src.rest.enrol_client({ code: " aur_ec_x " });
    await src.rest.get_local_identity();
    const [code, enrol, identity] = calls;
    expect(header(code!.init, "X-Auralis-Request")).toBe("1");
    expect(enrol!.init.credentials).toBe("include");
    expect(JSON.parse(String(enrol!.init.body))).toEqual({ code: "aur_ec_x" });
    expect(header(identity!.init, "Authorization")).toBe("Bearer tok-1");
    expect(identity!.url).toBe("http://127.0.0.1:8765/api/v1/identity");
    expect(JSON.stringify({ ...localStorage })).not.toContain("tok-1");
    expect(JSON.stringify({ ...sessionStorage })).not.toContain("tok-1");
  });

  it("a 401 refreshes once and retries; a refused refresh ends the session without a loop", async () => {
    let refreshes = 0;
    respond = (url, init) => {
      if (url.endsWith("/auth/session/refresh")) return ++refreshes === 1 ? json(200, session("tok-2")) : json(401, { error: { code: "unauthenticated" } });
      if (url.endsWith("/auth/enrolment")) return json(201, session("tok-1"));
      return header(init, "Authorization") === "Bearer tok-2" ? json(200, gateway.features) : json(401, { error: { code: "unauthenticated" } });
    };
    const src = createHttpSource({ baseUrl: "http://127.0.0.1:8765" });
    let ended = 0;
    src.auth!.onEnded(() => ended++);
    await src.rest.enrol_client({ code: "aur_ec_x" });
    await expect(src.rest.list_feature_availability()).resolves.toHaveLength(gateway.features.length);
    expect(refreshes).toBe(1);
    respond = (url) => (url.endsWith("/auth/session/refresh") ? json(401, { error: { code: "unauthenticated" } }) : json(401, { error: { code: "unauthenticated" } }));
    await expect(src.rest.list_feature_availability()).rejects.toMatchObject({ status: 401 });
    expect(ended).toBe(1);
  });

  it("operations the gateway does not serve are refused locally, never answered with simulated data", async () => {
    respond = () => json(500, {});
    const src = createHttpSource({ baseUrl: "http://127.0.0.1:8765" });
    for (const op of [src.rest.list_notifications(), src.rest.get_preferences(), src.rest.get_link_diagnostics("dev"), src.rest.create_export({ format: "csv", include_synthetic: false })])
      await expect(op).rejects.toMatchObject({ code: "not_served" });
    expect(calls).toEqual([]);
  });

  it("query strings carry only the parameters that are set", () => {
    expect(query({ device_id: "dev_1", origin: undefined, cursor: null, limit: 100 })).toBe("?device_id=dev_1&limit=100");
    expect(query({})).toBe("");
  });

  it("an unreachable gateway is an error, not an empty answer", async () => {
    vi.stubGlobal("fetch", async () => {
      throw new TypeError("Failed to fetch");
    });
    const src = createHttpSource({ baseUrl: "http://127.0.0.1:8765" });
    await expect(src.rest.request_enrolment_code({ label: "x" })).rejects.toMatchObject({ code: "gateway_unreachable", status: 0 });
  });
});

describe("bench data labelling", () => {
  it("device records from the bench-only configuration are labelled bench data, never device data", async () => {
    const { originLabel } = await import("../src/domain/origin");
    expect(originLabel("http", "device_live", { diagnosticBuild: true, benchOnly: true }).chip).toBe("Bench data");
    expect(originLabel("http", "device_live", { diagnosticBuild: true, benchOnly: false }).chip).toBe("Diagnostic build");
    expect(originLabel("http", "device_live").chip).toBe("Device data");
    expect(originLabel("http", "device_synthetic", { diagnosticBuild: true, benchOnly: true }).chip).toBe("Synthetic bench data");
    expect(originLabel("mock", "device_live").chip).toBe("Simulated data");
  });

  it("the stream keeps the diagnostic-build and bench-only flags of the latest records", () => {
    let s = initialState(DEV);
    const t0 = Date.now();
    const rec = structuredClone(gateway.device_status.items[0]!) as { provenance: { diagnostic_build: boolean }; status: { hardware: { permissions: { bench_only: boolean } } } };
    rec.provenance.diagnostic_build = true;
    rec.status.hardware.permissions.bench_only = true;
    s = ingest(s, { v: 1, seq: 1, sent_at: "2026-12-29T06:00:00Z", type: "device_status", device_id: DEV, change_cursor: null, record: rec }, t0);
    expect(s.counters.rejected).toBe(0);
    expect(s.diagnosticBuild).toBe(true);
    expect(s.benchOnly).toBe(true);
  });
});

describe("demo stream stays valid", () => {
  it("every message of the simulator is accepted by the stream (no record rejected by the contract schemas)", async () => {
    const { Simulator } = await import("../src/data/mock/simulator");
    const msgs: unknown[] = [];
    const sim = new Simulator({ scenario: "typical_session", seed: 1, emit: (b) => msgs.push(...(b as unknown[])) });
    sim.start();
    sim.stop();
    let s = initialState(null);
    for (const m of msgs) s = ingest(s, m, Date.now());
    expect(msgs.length).toBeGreaterThan(10);
    expect(s.counters.rejected).toBe(0);
    expect(s.status).not.toBeNull();
  });
});

describe("bench-only configuration", () => {
  it("battery_not_fitted with the interlock bypassed (bench) does not claim that monitoring is unavailable", () => {
    let s = initialState(DEV);
    const t0 = Date.now();
    const rec = structuredClone(gateway.device_status.items[0]!) as { status: { hardware: { power: { interlock_active: boolean } } } };
    rec.status.hardware.power.interlock_active = false;
    s = ingest(s, { v: 1, seq: 1, sent_at: "2026-12-29T06:00:00Z", type: "connection_state_changed", device_id: DEV, from_state: "streaming", to_state: "streaming", reason: "" }, t0);
    s = ingest(s, { v: 1, seq: 2, sent_at: "2026-12-29T06:00:00Z", type: "device_status", device_id: DEV, change_cursor: null, record: rec }, t0);
    expect(liveView(s, t0).headline).not.toBe("Monitoring unavailable on this device");
  });
});
