import { afterEach, describe, expect, it, vi } from "vitest";
import { bucketMeans, checkinsIn, episodesIn, validHours, CHECKIN_PREFIX, type GatewayRange, type Point } from "../src/data/gatewayHistory";
import { checkInText } from "../src/features/patient/GatewayCheckIns";
import { createHttpSource } from "../src/data/http";

/** Backend-mode history helpers and the USB bench operations of the HTTP adapter. Synthetic inputs only. */
const T0 = Date.parse("2026-12-29T06:00:00Z");
const pt = (i: number, over: Partial<Point> = {}): Point => ({
  seq: i,
  t: new Date(T0 + i * 5000).toISOString(),
  state: "valid",
  reason: null,
  hr_bpm: 70 + (i % 3),
  eda_us: 1.0,
  motion_sd_g: 0.01,
  ppg_quality: 0.9,
  smoothed_alert: false,
  session_id: "ses_a",
  ...over,
});

function range(points: Point[], extra: Partial<GatewayRange> = {}): GatewayRange {
  return { from: T0, to: T0 + 3_600_000, origin: "device_live", sessions: [], points, analyticsRefused: null, step_ms: 5000, ...extra };
}

describe("history from stored windows", () => {
  it("valid hours count only valid windows, each one 5 s step", () => {
    const pts = [pt(0), pt(1), pt(2, { state: "withheld", hr_bpm: null }), pt(3, { state: "not_ready", hr_bpm: null })];
    expect(validHours(pts, 5000)).toBeCloseTo((2 * 5000) / 3_600_000, 10);
  });

  it("bucket means skip missing values and leave empty buckets null, never zero", () => {
    const pts = [pt(0, { hr_bpm: 60 }), pt(1, { hr_bpm: 80 }), pt(2, { hr_bpm: null }), pt(130, { hr_bpm: 90 })];
    const b = bucketMeans(pts, "hr_bpm", T0, T0 + 15 * 60_000, 5 * 60_000);
    expect(b.map((x) => x[1])).toEqual([70, null, 90]);
  });

  it("episodes come from the gateway's analytics only, inside the range; an unbounded one is not placed", () => {
    const analytics = (earliest: string | null) => ({ alert_episodes: [{ interval: { earliest, latest: earliest }, windows: 6 }] });
    const sessions = [
      { session: { session_id: "ses_a" }, analytics: analytics("2026-12-29T06:10:00Z"), gaps: [], annotations: [] },
      { session: { session_id: "ses_b" }, analytics: analytics("2026-12-29T09:10:00Z"), gaps: [], annotations: [] },
      { session: { session_id: "ses_c" }, analytics: analytics(null), gaps: [], annotations: [] },
      { session: { session_id: "ses_d" }, analytics: null, gaps: [], annotations: [] },
    ] as unknown as GatewayRange["sessions"];
    const e = episodesIn(range([], { sessions }));
    expect(e).toHaveLength(1);
    expect(e[0]!.windows).toBe(6);
  });

  it("check-ins are the annotations with the check-in prefix, newest first", () => {
    const ann = (text: string, at: string) => ({ annotation_id: `ann_${at}`, session_id: "ses_a", created_at: at, occurred_at: at, category: "context" as const, text });
    const sessions = [{ session: { session_id: "ses_a" }, analytics: null, gaps: [], annotations: [ann(`${CHECKIN_PREFIX}Good.`, "2026-12-29T06:05:00Z"), ann("A plain note", "2026-12-29T06:06:00Z"), ann(`${CHECKIN_PREFIX}Low.`, "2026-12-29T06:20:00Z")] }] as unknown as GatewayRange["sessions"];
    expect(checkinsIn(range([], { sessions })).map((a) => a.text)).toEqual([`${CHECKIN_PREFIX}Low.`, `${CHECKIN_PREFIX}Good.`]);
  });

  it("a check-in is stored as plain text within the gateway's 500 characters", () => {
    expect(checkInText(4, ["Racing heart", "Sweating"], 6, " walking ")).toBe("Check-in: Good. Noticing: Racing heart, Sweating (6 of 10). Note: walking");
    expect(checkInText(3, [], 4, "")).toBe("Check-in: Okay.");
    expect(checkInText(1, [], 4, "x".repeat(900)).length).toBe(500);
  });
});

describe("USB bench operations of the HTTP adapter", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("lists ports, selects one, reads raw lines and disconnects with the documented requests", async () => {
    const calls: { url: string; method: string; body: unknown }[] = [];
    vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
      calls.push({ url, method: init.method ?? "GET", body: init.body ? JSON.parse(String(init.body)) : null });
      if (url.endsWith("/auth/session/refresh")) return new Response(JSON.stringify({ access_token: "aur_at_x", expires_in_s: 900 }), { status: 200 });
      if (url.endsWith("/disconnection")) return new Response(JSON.stringify({ device_id: "dev_1", accepted: true, state: "disconnected", reason: null }), { status: 200 });
      if (url.endsWith("/bench/usb/raw")) return new Response(JSON.stringify({ enabled: true, connected: true, synthetic: false, port: "COM5", samples: [] }), { status: 200 });
      return new Response(JSON.stringify({ enabled: true, selected_port: "COM5", ports: [], guidance: [] }), { status: 200 });
    });
    const src = createHttpSource({ baseUrl: "http://127.0.0.1:8765" });
    expect((await src.rest.list_usb_ports()).enabled).toBe(true);
    expect((await src.rest.select_usb_port("COM5")).selected_port).toBe("COM5");
    expect((await src.rest.list_usb_raw_samples()).port).toBe("COM5");
    expect((await src.rest.disconnect_device("dev_1")).state).toBe("disconnected");
    const api = calls.filter((c) => !c.url.endsWith("/refresh"));
    expect(api.map((c) => `${c.method} ${c.url.replace("http://127.0.0.1:8765", "")}`)).toEqual([
      "GET /api/v1/bench/usb/ports",
      "PUT /api/v1/bench/usb/port",
      "GET /api/v1/bench/usb/raw",
      "POST /api/v1/devices/dev_1/disconnection",
    ]);
    expect(api[1]!.body).toEqual({ port: "COM5" });
  });
});
