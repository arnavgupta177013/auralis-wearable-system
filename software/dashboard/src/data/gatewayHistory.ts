import { useQuery } from "@tanstack/react-query";
import { useApp, useStream } from "../state/context";
import { ApiError } from "./adapter";
import type { DataGap, RecordingSession, SessionAnalytics, SessionTimeline, UserAnnotation } from "../domain/contracts";

/**
 * Backend mode: the stored record of a time range, read from the gateway (sessions, their windows, gaps, analytics
 * and annotations). Nothing here is estimated or filled in: a window that was not stored is not in `points`, a session
 * whose analytics the gateway refuses (for example without the analytics consent) has `analytics: null`, and
 * `analyticsRefused` says why.
 */
export type Point = SessionTimeline["points"][number] & { session_id: string };

export interface SessionRecord {
  session: RecordingSession;
  analytics: SessionAnalytics | null;
  gaps: DataGap[];
  annotations: UserAnnotation[];
}

export interface GatewayRange {
  from: number;
  to: number;
  origin: string;
  sessions: SessionRecord[];
  /** Every stored window of the range, oldest first. */
  points: Point[];
  /** Code of the first analytics refusal (for example "consent_required"), or null. */
  analyticsRefused: string | null;
  step_ms: number;
}

/** Sessions that overlap the range, at most this many (newest first), so a long range stays responsive. */
const MAX_SESSIONS = 40;
/** The gateway allows a client about 20 reads a second (burst 40); batches are paced to stay inside that. */
const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** The record origin the screens show: the live stream's own, or the device's acquisition (device_live). */
export function useHistoryOrigin(): string {
  const { source } = useApp();
  const streamed = useStream((s) => s.origin);
  // Until a record has arrived in this tab (after a reload or a gateway restart, or while the wearable is
  // disconnected) the stream names no origin. The gateway's transport then says which origin its records have: the
  // simulated transport writes only `simulated`; every other link writes device records (`device_live`, or
  // `device_synthetic` for a bench board flagged SYNTHETIC, which only its first record can tell).
  const transport = useQuery({
    queryKey: ["transport"],
    queryFn: () => source.rest.get_transport(),
    enabled: source.kind === "http" && !streamed,
    staleTime: 60_000,
  });
  if (streamed) return streamed;
  return transport.data?.link === "simulated" ? "simulated" : "device_live";
}

export function useGatewayRange(from: number, to: number, opts: { refetchMs?: number; withDetails?: boolean } = {}) {
  const { source, deviceId, session } = useApp();
  const origin = useHistoryOrigin();
  const withDetails = opts.withDetails ?? true;
  return useQuery<GatewayRange, ApiError>({
    queryKey: ["gateway-range", deviceId, origin, from, to, withDetails],
    enabled: Boolean(session) && Boolean(deviceId) && source.kind === "http",
    refetchInterval: opts.refetchMs,
    staleTime: 15_000,
    queryFn: async () => {
      const page = await source.rest.list_sessions({
        device_id: deviceId ?? undefined,
        origin: origin === "device_live" ? undefined : origin,
        started_before: new Date(to).toISOString(),
      });
      const overlapping = page.items
        .filter((s) => Date.parse(s.first_received_at) < to && (s.open || Date.parse(s.last_received_at) >= from))
        .slice(0, MAX_SESSIONS);
      let analyticsRefused: string | null = null;
      const sessions: SessionRecord[] = [];
      const points: Point[] = [];
      let step_ms = 5000;
      // A few sessions at a time: the gateway rate-limits reads per client.
      for (let i = 0; i < overlapping.length; i += 4) {
        if (i > 0) await pause(900);
        const batch = overlapping.slice(i, i + 4);
        const loaded = await Promise.all(
          batch.map(async (s) => {
            const [timeline, gaps, analytics, annotations] = await Promise.all([
              source.rest.list_session_inferences(s.session_id),
              withDetails ? source.rest.list_session_gaps(s.session_id).catch(() => [] as DataGap[]) : Promise.resolve([] as DataGap[]),
              withDetails
                ? source.rest.get_session_analytics(s.session_id).catch((e: unknown) => {
                    analyticsRefused ??= e instanceof ApiError ? e.code : "unavailable";
                    return null;
                  })
                : Promise.resolve(null),
              withDetails ? source.rest.list_session_annotations(s.session_id).catch(() => [] as UserAnnotation[]) : Promise.resolve([] as UserAnnotation[]),
            ]);
            return { s, timeline, gaps, analytics, annotations };
          }),
        );
        for (const { s, timeline, gaps, analytics, annotations } of loaded) {
          step_ms = timeline.step_ms;
          sessions.push({ session: s, analytics, gaps, annotations });
          for (const p of timeline.points) {
            const t = Date.parse(p.t);
            if (t >= from && t < to) points.push({ ...p, session_id: s.session_id });
          }
        }
      }
      points.sort((a, b) => Date.parse(a.t) - Date.parse(b.t));
      return { from, to, origin, sessions, points, analyticsRefused, step_ms };
    },
  });
}

/* ------------------------------------------------------------------ derived, from stored records only */

/** Hours of valid windows: each stored window advances the record by one step (5 s). */
export function validHours(points: Point[], stepMs: number): number {
  return (points.filter((p) => p.state === "valid").length * stepMs) / 3_600_000;
}

/** The gateway's alert episodes (session analytics) that start inside the range. */
export function episodesIn(r: GatewayRange): { start: number; end: number; windows: number; session_id: string }[] {
  const out: { start: number; end: number; windows: number; session_id: string }[] = [];
  for (const s of r.sessions)
    for (const e of s.analytics?.alert_episodes ?? []) {
      const first = e.interval.earliest ?? e.interval.latest;
      if (!first) continue; // an episode whose time the gateway could not bound is not placed on a timeline
      const start = Date.parse(first);
      if (start >= r.from && start < r.to) out.push({ start, end: Date.parse(e.interval.latest ?? first), windows: e.windows, session_id: s.session.session_id });
    }
  return out.sort((a, b) => a.start - b.start);
}

/** Mean of a value over fixed buckets; a bucket with no value is null (drawn as a break), never zero. */
export function bucketMeans(points: Point[], key: "hr_bpm" | "eda_us" | "motion_sd_g", from: number, to: number, bucketMs: number): [number, number | null][] {
  const n = Math.max(1, Math.ceil((to - from) / bucketMs));
  const sum = new Array<number>(n).fill(0);
  const cnt = new Array<number>(n).fill(0);
  for (const p of points) {
    const v = p[key];
    if (v === null || !Number.isFinite(v)) continue;
    const i = Math.floor((Date.parse(p.t) - from) / bucketMs);
    if (i < 0 || i >= n) continue;
    sum[i]! += v;
    cnt[i]! += 1;
  }
  return sum.map((s, i) => [from + i * bucketMs + bucketMs / 2, cnt[i] ? s / cnt[i]! : null]);
}

/** Check-ins are stored as annotations whose text starts with this prefix (see GatewayCheckIns). */
export const CHECKIN_PREFIX = "Check-in: ";

export function checkinsIn(r: GatewayRange): UserAnnotation[] {
  return r.sessions
    .flatMap((s) => s.annotations)
    .filter((a) => a.text.startsWith(CHECKIN_PREFIX))
    .filter((a) => {
      const t = Date.parse(a.occurred_at ?? a.created_at);
      return t >= r.from && t < r.to;
    })
    .sort((a, b) => Date.parse(b.occurred_at ?? b.created_at) - Date.parse(a.occurred_at ?? a.created_at));
}

export function startOfLocalDay(t: number): number {
  const d = new Date(t);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}
