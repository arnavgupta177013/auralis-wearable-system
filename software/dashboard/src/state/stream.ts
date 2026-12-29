/**
 * Realtime stream state. Separate from the server cache (TanStack Query) and from local
 * preferences, as the handoff requires.
 *
 * Every message is validated against the contract before it can change state. Records are
 * deduplicated by record_key, ordered by device sequence, bounded in memory, and scoped to the
 * subscribed device. Nothing here computes inference or analytics; it only stores what arrives.
 */
import {
  RealtimeMessage,
  type CompatibilityReport,
  type ConnectionState,
  type DataGap,
  type DataOrigin,
  type DeviceEvent,
  type DeviceStatus,
  type Freshness,
  type InferenceWindow,
} from "../domain/contracts";

export const MAX_WINDOWS = 720; // 1 h of 5 s strides
export const MAX_EVENTS = 300;
export const MAX_GAPS = 120;
export const MAX_REJECTED_LOG = 25;
/** Two missed 15 s heartbeats means the gateway is unreachable (integration matrix 2.1). */
export const GATEWAY_SILENCE_MS = 30000;

export interface WindowRow {
  key: string;
  seq: number;
  bootId: string;
  receivedAt: string;
  endAt: string; // latest bound of window end (gateway receipt-bounded estimate)
  origin: DataOrigin;
  window: InferenceWindow;
}
export interface EventRow {
  key: string;
  at: string;
  origin: DataOrigin;
  event: DeviceEvent;
}
export interface GapRow {
  key: string;
  at: string;
  gap: DataGap;
}
export interface ConnectionRow {
  at: string;
  from: ConnectionState;
  to: ConnectionState;
  reason: string;
  attempt?: number;
}
export interface RejectedRow {
  at: number;
  reason: string;
}

export interface StreamState {
  deviceId: string | null;
  socket: "idle" | "open" | "closed";
  closedReason: string | null;
  lastMessageAtMs: number | null;
  lastMessageSentAt: string | null;
  connection: ConnectionState | null;
  connectionReason: string | null;
  reconnectAttempt: number | null;
  connectionLog: ConnectionRow[];
  compatibility: CompatibilityReport | null;
  freshness: { inference: Freshness; status: Freshness };
  lastInferenceAt: string | null;
  lastStatusAt: string | null;
  windows: WindowRow[];
  status: DeviceStatus | null;
  statusOrigin: DataOrigin | null;
  events: EventRow[];
  gaps: GapRow[];
  origin: DataOrigin | null;
  /** The records come from the diagnostic firmware build (provenance.diagnostic_build). */
  diagnosticBuild: boolean;
  /** The device reports its bench-only configuration (status.hardware.permissions.bench_only): fixtures, never a person. */
  benchOnly: boolean;
  bootId: string | null;
  resyncRequired: string | null;
  counters: { accepted: number; duplicates: number; reordered: number; rejected: number; foreign: number; bootChanges: number };
  rejectedLog: RejectedRow[];
  keys: Set<string>;
}

export function initialState(deviceId: string | null = null): StreamState {
  return {
    deviceId,
    socket: "idle",
    closedReason: null,
    lastMessageAtMs: null,
    lastMessageSentAt: null,
    connection: null,
    connectionReason: null,
    reconnectAttempt: null,
    connectionLog: [],
    compatibility: null,
    freshness: { inference: "unavailable", status: "unavailable" },
    lastInferenceAt: null,
    lastStatusAt: null,
    windows: [],
    status: null,
    statusOrigin: null,
    events: [],
    gaps: [],
    origin: null,
    diagnosticBuild: false,
    benchOnly: false,
    bootId: null,
    resyncRequired: null,
    counters: { accepted: 0, duplicates: 0, reordered: 0, rejected: 0, foreign: 0, bootChanges: 0 },
    rejectedLog: [],
    keys: new Set(),
  };
}

function reject(s: StreamState, reason: string, nowMs: number): StreamState {
  return {
    ...s,
    counters: { ...s.counters, rejected: s.counters.rejected + 1 },
    rejectedLog: [{ at: nowMs, reason }, ...s.rejectedLog].slice(0, MAX_REJECTED_LOG),
  };
}

function summarizeIssue(issues: { path: PropertyKey[]; message: string }[]): string {
  const first = issues[0];
  if (!first) return "invalid message";
  const path = first.path.map(String).join(".") || "(root)";
  return `${path}: ${first.message}`.slice(0, 140);
}

/** Pure reducer: apply one raw (unvalidated) message. */
export function ingest(s: StreamState, raw: unknown, nowMs: number): StreamState {
  const parsed = RealtimeMessage.safeParse(raw);
  if (!parsed.success) {
    const t = typeof raw === "object" && raw && "type" in raw ? String((raw as { type: unknown }).type).slice(0, 40) : "unknown";
    return reject(s, `${t}: ${summarizeIssue(parsed.error.issues)}`, nowMs);
  }
  const m = parsed.data;
  let next: StreamState = { ...s, lastMessageAtMs: nowMs, lastMessageSentAt: m.sent_at, socket: "open" };

  if ("device_id" in m && next.deviceId && m.device_id !== next.deviceId) {
    next = reject(next, `${m.type}: record for a device this view is not subscribed to`, nowMs);
    return { ...next, counters: { ...next.counters, foreign: next.counters.foreign + 1 } };
  }

  switch (m.type) {
    case "welcome":
    case "heartbeat":
      return next;
    case "closing":
      return { ...next, socket: "closed", closedReason: m.reason };
    case "resync_required":
      return { ...next, resyncRequired: m.reason };
    case "connection_state_changed": {
      const row: ConnectionRow = { at: m.sent_at, from: m.from_state, to: m.to_state, reason: m.reason, ...(m.attempt ? { attempt: m.attempt } : {}) };
      return {
        ...next,
        connection: m.to_state,
        connectionReason: m.reason,
        reconnectAttempt: m.to_state === "reconnecting" ? (m.attempt ?? 1) : null,
        connectionLog: [row, ...next.connectionLog].slice(0, 60),
      };
    }
    case "compatibility_assessed":
      return { ...next, compatibility: m.report };
    case "freshness_changed":
      return {
        ...next,
        freshness: { ...next.freshness, [m.stream]: m.freshness },
      };
    case "data_gap": {
      const key = `gap:${m.gap.boot_id}:${m.gap.kind}:${m.gap.detected_at}:${m.gap.first_missing_seq ?? ""}`;
      if (next.keys.has(key)) return { ...next, counters: { ...next.counters, duplicates: next.counters.duplicates + 1 } };
      const keys = new Set(next.keys).add(key);
      return { ...next, keys, gaps: [{ key, at: m.gap.detected_at, gap: m.gap }, ...next.gaps].slice(0, MAX_GAPS) };
    }
    case "inference_window": {
      const { provenance, window, window_end } = m.record;
      if (next.keys.has(provenance.record_key)) return { ...next, counters: { ...next.counters, duplicates: next.counters.duplicates + 1 } };
      next = adoptBoot(next, provenance.boot_id, provenance.origin);
      const row: WindowRow = {
        key: provenance.record_key,
        seq: window.device_seq,
        bootId: provenance.boot_id,
        receivedAt: provenance.received_at,
        endAt: window_end.latest,
        origin: provenance.origin,
        window,
      };
      next = provenance.diagnostic_build === next.diagnosticBuild ? next : { ...next, diagnosticBuild: provenance.diagnostic_build };
      const last = next.windows[next.windows.length - 1];
      let windows: WindowRow[];
      let reordered = 0;
      if (!last || row.seq > last.seq) windows = [...next.windows, row];
      else {
        reordered = 1;
        windows = [...next.windows, row].sort((a, b) => a.seq - b.seq);
      }
      if (windows.length > MAX_WINDOWS) windows = windows.slice(windows.length - MAX_WINDOWS);
      const keys = new Set(next.keys).add(row.key);
      if (keys.size > MAX_WINDOWS * 4) trimKeys(keys, windows);
      const newest = windows[windows.length - 1]!;
      return {
        ...next,
        keys,
        windows,
        lastInferenceAt: newest.receivedAt,
        counters: { ...next.counters, accepted: next.counters.accepted + 1, reordered: next.counters.reordered + reordered },
      };
    }
    case "device_status": {
      const { provenance, status } = m.record;
      if (next.keys.has(provenance.record_key)) return { ...next, counters: { ...next.counters, duplicates: next.counters.duplicates + 1 } };
      next = adoptBoot(next, provenance.boot_id, provenance.origin);
      const keys = new Set(next.keys).add(provenance.record_key);
      // keep the status with the highest window index (late status never overwrites newer)
      const newer = !next.status || status.window_index >= next.status.window_index;
      if (newer) next = { ...next, diagnosticBuild: provenance.diagnostic_build, benchOnly: status.hardware?.permissions?.bench_only === true };
      return {
        ...next,
        keys,
        status: newer ? status : next.status,
        statusOrigin: provenance.origin,
        lastStatusAt: newer ? provenance.received_at : next.lastStatusAt,
        counters: { ...next.counters, accepted: next.counters.accepted + 1 },
      };
    }
    case "device_event": {
      const { provenance, event, occurred } = m.record;
      if (next.keys.has(provenance.record_key)) return { ...next, counters: { ...next.counters, duplicates: next.counters.duplicates + 1 } };
      const keys = new Set(next.keys).add(provenance.record_key);
      return {
        ...next,
        keys,
        events: [{ key: provenance.record_key, at: occurred.latest, origin: provenance.origin, event }, ...next.events].slice(0, MAX_EVENTS),
        counters: { ...next.counters, accepted: next.counters.accepted + 1 },
      };
    }
  }
}

function adoptBoot(s: StreamState, bootId: string, origin: DataOrigin): StreamState {
  if (s.bootId === null) return { ...s, bootId, origin };
  if (s.bootId === bootId) return s.origin === origin ? s : { ...s, origin };
  // New boot: sequences restart. Earlier windows belong to a different recording session and are dropped from the live view.
  return { ...s, bootId, origin, windows: [], status: null, counters: { ...s.counters, bootChanges: s.counters.bootChanges + 1 } };
}

function trimKeys(keys: Set<string>, windows: WindowRow[]): void {
  const keep = new Set(windows.map((w) => w.key));
  for (const k of keys) if (k.startsWith("inf:") && !keep.has(k)) keys.delete(k);
}

/* ------------------------------ derived views ------------------------------ */

export type GatewayLink = "connected" | "unreachable" | "closed" | "idle";

export function gatewayLink(s: StreamState, nowMs: number): GatewayLink {
  if (s.socket === "closed") return "closed";
  if (s.lastMessageAtMs === null) return "idle";
  return nowMs - s.lastMessageAtMs > GATEWAY_SILENCE_MS ? "unreachable" : "connected";
}

/**
 * Effective freshness of the inference stream: the gateway's value, downgraded to stale when the
 * gateway itself has gone silent (we cannot claim "current" without hearing from it).
 */
export function effectiveFreshness(s: StreamState, stream: "inference" | "status", nowMs: number): Freshness {
  const f = s.freshness[stream];
  if (f === "current" && gatewayLink(s, nowMs) !== "connected") return "stale";
  return f;
}

export function latestWindow(s: StreamState): WindowRow | null {
  return s.windows[s.windows.length - 1] ?? null;
}

/* ------------------------------ external store ------------------------------ */

type Listener = () => void;

export class StreamStore {
  private state: StreamState;
  private listeners = new Set<Listener>();
  constructor(deviceId: string | null) {
    this.state = initialState(deviceId);
  }
  getState = (): StreamState => this.state;
  subscribe = (l: Listener): (() => void) => {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  };
  ingestBatch(batch: unknown[], nowMs: number): void {
    let s = this.state;
    for (const raw of batch) s = ingest(s, raw, nowMs);
    this.state = s;
    this.listeners.forEach((l) => l());
  }
  reset(deviceId: string | null): void {
    this.state = initialState(deviceId);
    this.listeners.forEach((l) => l());
  }
}
