/**
 * The live feed in backend mode, read by polling the served HTTP API.
 *
 * The gateway does not serve its WebSocket stream yet (realtime-event-contract.md: "planned"), so the device
 * integration guide (section 8) says to poll `get_live_snapshot`: every 5 s while the device is streaming, every 10 to
 * 15 s otherwise, one request at a time, paused while the tab is hidden, and waiting out 429 Retry-After.
 *
 * Each poll turns what the backend returned into the realtime message shapes that the stream store already validates
 * (src/domain/contracts.ts RealtimeMessage), so every screen keeps its existing rules:
 *  - connection state and freshness are the backend's own values, never recomputed here;
 *  - windows and status records are the stored records of the current session (list_session_inferences,
 *    list_session_status), read by re-requesting the cursor of the last page held, as the session integration guide
 *    (section 5) says, and reconciled from the start about every 5 minutes;
 *  - an open gap comes from the snapshot, closed gaps from list_session_gaps.
 * Nothing is invented: when a read fails, no heartbeat is delivered, so the live view turns "unreachable" and shows the
 * last values greyed with their age instead of as current.
 */
import { ApiError, type RealtimeClient } from "./adapter";
import type { CompatibilityReport, ConnectionState, Freshness, LiveSnapshot } from "../domain/contracts";

export interface LiveFeedDeps {
  snapshot(deviceId: string): Promise<LiveSnapshot>;
  page(path: string, cursor: string | null): Promise<{ items: unknown[]; next_cursor: string | null }>;
  compatibility(deviceId: string): Promise<CompatibilityReport>;
  /** Whether the page is visible (polling pauses while hidden). */
  visible?: () => boolean;
  /** Registers a callback for the page becoming visible again; returns its removal. */
  onVisible?: (cb: () => void) => () => void;
  /**
   * Registers a callback for the gateway answering again after a request could not reach it (another request got
   * through); returns its removal. A feed backing off after failures reads at once instead of waiting out the delay.
   */
  onReachable?: (cb: () => void) => () => void;
}

export const STREAMING_POLL_MS = 5_000;
export const IDLE_POLL_MS = 12_000;
export const RECONCILE_MS = 5 * 60_000;
const MAX_BACKOFF_MS = 60_000;
/** States the gateway is moving through: read at the streaming interval so the screens follow them closely. */
const CHANGING: ReadonlySet<ConnectionState> = new Set<ConnectionState>(["discovered", "connecting", "compatibility_checking", "compatible", "reconnecting"]);
/** Windows delivered from a session read for the first time (the live view keeps about an hour). */
const FIRST_READ_WINDOWS = 720;

type Tail = { cursor: string | null; read: boolean };

const isoNow = () => new Date().toISOString().replace(/\.(\d{3})\d*Z$/, ".$1Z");

const browserVisible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
const browserOnVisible = (cb: () => void) => {
  if (typeof document === "undefined") return () => undefined;
  const h = () => document.visibilityState === "visible" && cb();
  document.addEventListener("visibilitychange", h);
  return () => document.removeEventListener("visibilitychange", h);
};

export function createPollingRealtime(deps: LiveFeedDeps): RealtimeClient {
  const visible = deps.visible ?? browserVisible;
  const onVisible = deps.onVisible ?? browserOnVisible;

  return {
    connect(deviceId, onBatch, onProblem) {
      let stopped = false;
      let timer: ReturnType<typeof setTimeout> | null = null;
      let inFlight = false;
      let seq = 0;
      let failures = 0;
      let lastConnection: ConnectionState | null = null;
      const lastFreshness: Record<"inference" | "status", Freshness | null> = { inference: null, status: null };
      let sessionId: string | null = null;
      let tails: Record<"inferences" | "status" | "gaps", Tail> = fresh();
      let lastReconcileAt = Date.now();
      let problem: ApiError | null = null;

      function fresh(): Record<"inferences" | "status" | "gaps", Tail> {
        return { inferences: { cursor: null, read: false }, status: { cursor: null, read: false }, gaps: { cursor: null, read: false } };
      }
      const msg = (type: string, body: Record<string, unknown> = {}) => ({ v: 1, seq: ++seq, sent_at: isoNow(), type, ...body });
      const report = (p: ApiError | null) => {
        if (p?.code === problem?.code && p?.status === problem?.status) return;
        problem = p;
        onProblem?.(p);
      };

      /** Re-reads from the cursor of the last page held and follows next_cursor to the end. */
      async function readTail(t: Tail, path: string): Promise<unknown[]> {
        const items: unknown[] = [];
        let cursor = t.cursor;
        for (let pages = 0; ; pages++) {
          let page: { items: unknown[]; next_cursor: string | null };
          try {
            page = await deps.page(path, cursor);
          } catch (e) {
            if (e instanceof ApiError && e.status === 410) {
              // The cursor expired: read the session again from its start. The store drops records it already holds.
              t.cursor = null;
              t.read = false;
              return readTail(t, path);
            }
            throw e;
          }
          items.push(...page.items);
          if (page.next_cursor === null || pages >= 200) {
            t.cursor = cursor;
            break;
          }
          cursor = page.next_cursor;
        }
        const first = !t.read;
        t.read = true;
        return first ? items.slice(-FIRST_READ_WINDOWS) : items;
      }

      async function poll(): Promise<number> {
        const snap = await deps.snapshot(deviceId);
        const batch: unknown[] = [msg("heartbeat")];

        if (snap.connection_state !== lastConnection) {
          batch.push(msg("connection_state_changed", { device_id: deviceId, from_state: lastConnection ?? snap.connection_state, to_state: snap.connection_state, reason: "" }));
          lastConnection = snap.connection_state;
          if (snap.connection_state === "compatible" || snap.connection_state === "streaming" || snap.connection_state === "incompatible") {
            try {
              batch.push(msg("compatibility_assessed", { device_id: deviceId, report: await deps.compatibility(deviceId) }));
            } catch {
              /* not assessed yet: the device page shows "not assessed" */
            }
          }
        }
        for (const stream of ["inference", "status"] as const) {
          const f = stream === "inference" ? snap.inference_freshness : snap.status_freshness;
          if (f !== lastFreshness[stream]) {
            batch.push(msg("freshness_changed", { device_id: deviceId, stream, freshness: f, last_received_at: stream === "inference" ? snap.inference_received_at : null }));
            lastFreshness[stream] = f;
          }
        }

        if (snap.session_id !== sessionId) {
          sessionId = snap.session_id;
          tails = fresh();
        }
        if (Date.now() - lastReconcileAt > RECONCILE_MS) {
          lastReconcileAt = Date.now();
          tails = fresh();
        }
        if (sessionId) {
          const base = `/api/v1/sessions/${encodeURIComponent(sessionId)}`;
          for (const record of await readTail(tails.inferences, `${base}/inferences`)) batch.push(msg("inference_window", { device_id: deviceId, change_cursor: null, record }));
          for (const record of (await readTail(tails.status, `${base}/device-status`)).slice(-5)) batch.push(msg("device_status", { device_id: deviceId, change_cursor: null, record }));
          for (const gap of await readTail(tails.gaps, `${base}/gaps`)) batch.push(msg("data_gap", { device_id: deviceId, change_cursor: null, gap }));
        }
        if (snap.open_gap) batch.push(msg("data_gap", { device_id: deviceId, change_cursor: null, gap: snap.open_gap }));

        onBatch(batch);
        return lastConnection === "streaming" || (lastConnection !== null && CHANGING.has(lastConnection)) ? STREAMING_POLL_MS : IDLE_POLL_MS;
      }

      function schedule(ms: number) {
        if (stopped) return;
        if (timer) clearTimeout(timer);
        timer = setTimeout(run, ms);
      }

      async function run() {
        timer = null;
        if (stopped || inFlight) return;
        if (!visible()) return; // resumes on visibilitychange
        inFlight = true;
        let next: number;
        try {
          next = await poll();
          failures = 0;
          report(null);
        } catch (e) {
          const err = e instanceof ApiError ? e : new ApiError("live_read_failed", 0, "live", true);
          failures += 1;
          report(err);
          const after = (err as ApiError & { retryAfterS?: number }).retryAfterS;
          next = err.status === 429 && after ? after * 1000 : Math.min(MAX_BACKOFF_MS, STREAMING_POLL_MS * 2 ** Math.min(failures, 4));
        } finally {
          inFlight = false;
        }
        schedule(next);
      }

      const offVisible = onVisible(() => {
        if (!timer && !inFlight) void run();
      });
      const offReachable =
        deps.onReachable?.(() => {
          if (stopped || inFlight || failures === 0) return;
          if (timer) clearTimeout(timer);
          timer = null;
          void run();
        }) ?? (() => undefined);
      void run();

      return () => {
        stopped = true;
        if (timer) clearTimeout(timer);
        offVisible();
        offReachable();
      };
    },
  };
}
