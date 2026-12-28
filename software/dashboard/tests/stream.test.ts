import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { ingest, initialState, gatewayLink, effectiveFreshness, MAX_WINDOWS, type StreamState } from "../src/state/stream";
import { liveView } from "../src/domain/view";
import { Simulator, SIM_DEVICE_ID } from "../src/data/mock/simulator";
import type { ScenarioId } from "../src/data/mock/scenarios";

const T0 = Date.parse("2026-12-01T09:12:00Z");

/** Contract examples copied verbatim from software/backend/contracts/examples/realtime. */
const fixture = (name: string) => JSON.parse(readFileSync(resolve(__dirname, "fixtures", name), "utf8"));
const EX_DEVICE = "dev_0000000000examplep4dev";

function run(scenario: ScenarioId, ticks = 0, seed = 1): { state: StreamState; sim: Simulator; batches: unknown[][] } {
  let state = initialState(SIM_DEVICE_ID);
  const batches: unknown[][] = [];
  const apply = (b: unknown[]) => {
    batches.push(b);
    for (const m of b) state = ingest(state, m, sim.now());
  };
  const sim: Simulator = new Simulator({ scenario, seed, emit: apply, now: T0 });
  sim.start();
  sim.stop(); // drive ticks manually so tests do not depend on timers
  const tick = (sim as unknown as { tick(b: unknown[], backfill: boolean): void }).tick.bind(sim);
  for (let i = 0; i < ticks; i++) {
    const b: unknown[] = [];
    tick(b, false);
    apply(b);
  }
  return { state, sim, batches };
}

describe("contract examples", () => {
  it("accepts the repository's realtime examples", () => {
    let s = initialState(EX_DEVICE);
    for (const f of ["welcome.json", "connection-state-changed.json", "inference-window.json", "data-gap.json", "freshness-changed.json", "heartbeat.json"]) s = ingest(s, fixture(f), T0);
    expect(s.counters.rejected).toBe(0);
    expect(s.windows).toHaveLength(1);
    expect(s.windows[0]!.window.score.kind).toBe("uncalibrated_logit");
    expect(s.gaps).toHaveLength(1);
    expect(s.freshness.inference).toBe("stale");
  });
});

describe("validation and adversarial input", () => {
  const good = () => fixture("inference-window.json");
  it("rejects a non-numeric logit", () => {
    const m = good();
    m.record.window.score.logit = "NaN";
    const s = ingest(initialState(EX_DEVICE), m, T0);
    expect(s.windows).toHaveLength(0);
    expect(s.counters.rejected).toBe(1);
  });
  it("rejects unknown message types and versions", () => {
    let s = initialState(EX_DEVICE);
    s = ingest(s, { v: 1, seq: 1, sent_at: "2026-12-01T09:12:00Z", type: "firmware_override" }, T0);
    s = ingest(s, { v: 2, seq: 2, sent_at: "2026-12-01T09:12:00Z", type: "heartbeat" }, T0);
    expect(s.counters.rejected).toBe(2);
  });
  it("rejects oversize free text (markup injection) instead of storing it", () => {
    const m = fixture("connection-state-changed.json");
    m.reason = `<img src=x onerror="alert(1)">${"x".repeat(240)}`;
    const s = ingest(initialState(EX_DEVICE), m, T0);
    expect(s.connection).toBeNull();
    expect(s.counters.rejected).toBe(1);
  });
  it("refuses records for a device it did not subscribe to", () => {
    const m = good();
    m.device_id = "dev_someoneelsesdevice000000001";
    const s = ingest(initialState(EX_DEVICE), m, T0);
    expect(s.windows).toHaveLength(0);
    expect(s.counters.foreign).toBe(1);
  });
  it("rejects a percentage-style score kind", () => {
    const m = good();
    m.record.window.score.kind = "probability";
    expect(ingest(initialState(EX_DEVICE), m, T0).counters.rejected).toBe(1);
  });
});

describe("delivery faults", () => {
  it("deduplicates, orders and bounds windows", () => {
    const { state } = run("delivery_faults", 150);
    const seqs = state.windows.map((w) => w.seq);
    expect([...seqs].sort((a, b) => a - b)).toEqual(seqs);
    expect(new Set(seqs).size).toBe(seqs.length);
    expect(state.counters.duplicates).toBeGreaterThan(0);
    expect(state.counters.reordered).toBeGreaterThan(0);
    expect(state.gaps.some((g) => g.gap.kind === "inference_sequence_gap")).toBe(true);
    expect(state.windows.length).toBeLessThanOrEqual(MAX_WINDOWS);
  });
  it("never fills a skipped window", () => {
    const { state } = run("delivery_faults", 150);
    for (const g of state.gaps.filter((x) => x.gap.kind === "inference_sequence_gap")) {
      expect(state.windows.find((w) => w.seq === g.gap.first_missing_seq)).toBeUndefined();
    }
  });
  it("rejects every malformed message in the malformed scenario", () => {
    const { state } = run("malformed_messages", 80);
    expect(state.counters.rejected).toBeGreaterThan(5);
    expect(state.rejectedLog.every((r) => !r.reason.includes("<img"))).toBe(true);
  });
});

describe("state mapping: no false live values", () => {
  it("shows a stale state, not current, when windows stop", () => {
    const { state, sim } = run("stale_data", 15);
    const v = liveView(state, sim.now());
    expect(v.kind).toBe("stale");
    expect(v.showLiveValues).toBe(false);
  });
  it("reports gateway unreachable after two missed heartbeats", () => {
    const { state, sim } = run("typical_session", 2);
    const later = sim.now() + 31_000;
    expect(gatewayLink(state, later)).toBe("unreachable");
    expect(effectiveFreshness(state, "inference", later)).toBe("stale");
    expect(liveView(state, later).showLiveValues).toBe(false);
  });
  it("never shows live values for an incompatible device", () => {
    const { state, sim } = run("incompatible_device", 10);
    expect(state.windows).toHaveLength(0);
    expect(liveView(state, sim.now()).kind).toBe("incompatible");
  });
  it("maps withheld windows to 'no reading', never to no pattern", () => {
    let s = initialState(EX_DEVICE);
    const m = fixture("inference-window.json");
    m.record.window.inference = { state: "withheld", reasons: ["ppg_contact"], reasons_raw: 8 };
    m.record.window.decision = { window_alert: null, smoothed_alert: null };
    s = ingest(s, fixture("connection-state-changed.json"), T0);
    s = ingest(s, m, T0);
    s = { ...s, freshness: { inference: "current", status: "current" } };
    const v = liveView(s, T0);
    expect(v.kind).toBe("withheld");
    expect(v.headline.toLowerCase()).toContain("no reading");
    expect(v.headline.toLowerCase()).not.toMatch(/calm|relaxed|no stress/);
  });
  it("reports reconnection attempts and a disconnected gap", () => {
    const { state } = run("connection_loss", 40);
    expect(state.connectionLog.some((c) => c.to === "reconnecting")).toBe(true);
    expect(state.gaps.some((g) => g.gap.kind === "disconnected_interval")).toBe(true);
  });
});

describe("simulator", () => {
  it("is deterministic for a scenario and seed", () => {
    const strip = (b: unknown[][]) => JSON.stringify(b).replace(/"sent_at":"[^"]+"|"received_at":"[^"]+"/g, "");
    expect(strip(run("typical_session", 20, 3).batches)).toBe(strip(run("typical_session", 20, 3).batches));
  });
  it("labels every record as simulated", () => {
    const { state } = run("typical_session", 5);
    expect(state.windows.every((w) => w.origin === "simulated")).toBe(true);
  });
  it("pausing keeps the gateway alive but turns data stale", () => {
    const { sim } = run("typical_session", 2);
    let state = run("typical_session", 2).state;
    const idle = (sim as unknown as { idleTick(b: unknown[]): void }).idleTick.bind(sim);
    for (let i = 0; i < 6; i++) {
      const b: unknown[] = [];
      idle(b);
      for (const m of b) state = ingest(state, m, sim.now());
    }
    expect(gatewayLink(state, sim.now())).toBe("connected");
    expect(liveView(state, sim.now()).kind).toBe("stale");
  });
  it("reports the period the gateway was offline as a gap", () => {
    const r = run("typical_session", 2);
    let state = r.state;
    const emitted: unknown[][] = [];
    (r.sim as unknown as { emit: (b: unknown[]) => void }).emit = (b) => emitted.push(b);
    const tick = (r.sim as unknown as { tick(b: unknown[], bf: boolean): void }).tick.bind(r.sim);
    r.sim.setGatewayDown(true);
    for (let i = 0; i < 4; i++) tick([], false); // produced but never delivered
    r.sim.setGatewayDown(false);
    for (const b of emitted) for (const m of b) state = ingest(state, m, r.sim.now());
    const gap = state.gaps.find((g) => g.gap.records_missing === 4);
    expect(gap).toBeDefined();
  });
});
