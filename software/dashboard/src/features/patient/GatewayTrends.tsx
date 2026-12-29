import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useApp } from "../../state/context";
import { CalendarHeat, DailyBars } from "../../components/charts/Charts";
import { GatewaySeries, type GatewayMetric } from "../../components/charts/GatewaySeries";
import { ErrorNotice, Notice, ButtonLink, Segmented, Skeleton, cx } from "../../components/ui";
import type { DaySummary } from "../../data/cohort/model";
import { bucketMeans, checkinsIn, episodesIn, startOfLocalDay, useGatewayRange, type GatewayRange } from "../../data/gatewayHistory";
import { Card, SerifTitle } from "./shared";

type Period = "day" | "week" | "month";
const DAY = 86_400_000;
const SPAN_DAYS = 35;

const META: Record<GatewayMetric, { label: string; unit: string; digits: number; soft: string; color: string; plain: string; key: "hr_bpm" | "eda_us" | "motion_sd_g" }> = {
  hr: { label: "Heart rate", unit: "bpm", digits: 0, soft: "var(--m-hr-soft)", color: "var(--m-hr)", plain: "The wearable's heart rate over each 30-second window, from windows that passed its checks.", key: "hr_bpm" },
  eda: { label: "Skin conductance", unit: "µS", digits: 2, soft: "var(--m-eda-soft)", color: "var(--m-eda)", plain: "Wrist electrodermal activity, which rises with sweat-gland activity.", key: "eda_us" },
  motion: { label: "Motion", unit: "g", digits: 3, soft: "var(--m-motion-soft)", color: "var(--m-motion)", plain: "Spread of the accelerometer reading in each window. Not validated, and not a model input.", key: "motion_sd_g" },
};

/**
 * Backend mode: trends from the stored windows of the last five weeks, with the demo trends' layout. There is no
 * usual range (the gateway learns no baseline) and no heart-rate variability (the wearable does not measure it).
 */
export function GatewayTrends() {
  const { prefs, deviceId } = useApp();
  const [params, setParams] = useSearchParams();
  const requested = params.get("metric");
  const metric: GatewayMetric = requested === "eda" || requested === "motion" ? requested : "hr";
  const period = ((params.get("period") as Period) ?? "week") as Period;
  const [offset, setOffset] = useState(0);
  const [now] = useState(() => Date.now());
  const today = startOfLocalDay(now);
  const from35 = today - (SPAN_DAYS - 1) * DAY;
  const all = useGatewayRange(from35, today + DAY, { refetchMs: 60_000 });
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(params);
    n.set(k, v);
    setParams(n, { replace: true });
  };

  const range = useMemo(() => {
    if (period === "day") {
      const d = today - offset * DAY;
      return { from: d, to: Math.min(now, d + DAY) };
    }
    const len = period === "week" ? 7 : 30;
    const end = offset === 0 ? now : today - len * offset * DAY + DAY;
    return { from: startOfLocalDay(end) - (len - 1) * DAY, to: end };
  }, [period, offset, today, now]);
  const canBack = range.from - (range.to - range.from) >= from35;
  const label =
    period === "day"
      ? offset === 0
        ? "Today"
        : offset === 1
          ? "Yesterday"
          : new Date(range.from).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })
      : `${new Date(range.from).toLocaleDateString(undefined, { day: "numeric", month: "short" })} to ${new Date(range.to - 1).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;

  const header = <SerifTitle sub="How your stored readings change over the day, the week and the month. Every value comes from the windows the gateway stored.">Your trends</SerifTitle>;
  if (!deviceId)
    return (
      <div className="mx-auto max-w-[1180px] space-y-5">
        {header}
        <Notice title="No wearable registered yet" action={<ButtonLink to="/app/device" variant="primary" size="sm">Pair a device</ButtonLink>}>Trends appear once the wearable has streamed with your storage consent.</Notice>
      </div>
    );
  if (all.isLoading) return <div className="mx-auto max-w-[1180px] space-y-5">{header}<Skeleton className="h-72" /></div>;
  if (all.error || !all.data) return <div className="mx-auto max-w-[1180px] space-y-5">{header}<ErrorNotice error={all.error} onRetry={() => all.refetch()} /></div>;

  const r = all.data;
  const meta = META[metric];
  const bucket = period === "day" ? 5 * 60_000 : period === "week" ? 3_600_000 : 6 * 3_600_000;
  const span = range.to - range.from;
  const series = bucketMeans(r.points, meta.key, range.from, range.to, bucket);
  const prevSeries = bucketMeans(r.points, meta.key, range.from - span, range.from, bucket);
  const vals = series.filter((p): p is [number, number] => p[1] !== null);
  const prevVals = prevSeries.map((p) => p[1]).filter((v): v is number => v !== null);
  const avg = vals.length ? vals.reduce((a, p) => a + p[1], 0) / vals.length : null;
  const prevAvg = prevVals.length ? prevVals.reduce((a, v) => a + v, 0) / prevVals.length : null;
  const hi = vals.length ? vals.reduce((a, p) => (p[1] > a[1] ? p : a)) : null;
  const lo = vals.length ? vals.reduce((a, p) => (p[1] < a[1] ? p : a)) : null;
  const days = daySummaries(r, today, now);
  const inPeriod = days.filter((d) => d.start >= range.from - 1 && d.start < range.to);
  const validH = inPeriod.reduce((a, d) => a + d.validMinutes, 0) / 60;
  const eps = episodesIn({ ...r, from: range.from, to: range.to });
  const fmtT = (t: number) => (period === "day" ? new Date(t).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" }) : new Date(t).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" }));
  const digits = meta.digits;
  const pickDay = (d: DaySummary) => {
    set("period", "day");
    setOffset(Math.round((today - d.start) / DAY));
  };

  return (
    <div className="mx-auto max-w-[1180px] space-y-5">
      {header}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented label="Period" value={period} onChange={(v) => { set("period", v); setOffset(0); }} options={[{ value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} />
        <div className="flex items-center gap-1">
          <button type="button" onClick={() => setOffset((o) => o + 1)} disabled={!canBack} className="grid size-9 place-items-center rounded-full border border-line text-ink-2 hover:bg-surface-2 disabled:opacity-40" aria-label="Previous period">
            <ChevronLeft className="size-4" />
          </button>
          <span className="min-w-[13rem] text-center text-[14px] font-medium text-ink tabular">{label}</span>
          <button type="button" onClick={() => setOffset((o) => Math.max(0, o - 1))} disabled={offset === 0} className="grid size-9 place-items-center rounded-full border border-line text-ink-2 hover:bg-surface-2 disabled:opacity-40" aria-label="Next period">
            <ChevronRight className="size-4" />
          </button>
        </div>
      </div>

      <div role="tablist" aria-label="Measure" className="flex flex-wrap gap-2">
        {(["hr", "eda", "motion"] as GatewayMetric[]).map((m) => (
          <button key={m} role="tab" type="button" aria-selected={metric === m} onClick={() => set("metric", m)} className={cx("inline-flex h-10 items-center gap-2 rounded-full px-4 text-[14px] font-medium transition-colors", metric === m ? "text-ink" : "border border-line text-ink-2 hover:text-ink")} style={metric === m ? { background: META[m].soft } : undefined}>
            <span className="size-2 rounded-full" style={{ background: META[m].color }} aria-hidden />
            {META[m].label}
          </button>
        ))}
      </div>

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Average" value={avg === null ? "—" : avg.toFixed(digits)} unit={meta.unit} note={avg === null ? "No readings" : `${vals.length} ${period === "day" ? "5-minute" : period === "week" ? "hourly" : "6-hour"} means`} tint={meta.soft} />
        <Stat label={`Compared with the previous ${period}`} value={avg === null || prevAvg === null ? "—" : `${avg - prevAvg >= 0 ? "+" : "−"}${Math.abs(avg - prevAvg).toFixed(digits)}`} unit={meta.unit} note={prevAvg === null ? "No earlier data" : `Was ${prevAvg.toFixed(digits)}`} />
        <Stat label="Highest" value={hi ? hi[1].toFixed(digits) : "—"} unit={meta.unit} note={hi ? fmtT(hi[0]) : ""} />
        <Stat label="Lowest" value={lo ? lo[1].toFixed(digits) : "—"} unit={meta.unit} note={lo ? fmtT(lo[0]) : ""} />
      </div>

      <Card title={meta.label} sub={`${meta.plain} Shaded stretches are patterns the gateway recorded.`}>
        <div className="px-2 pb-2 sm:px-3">
          <GatewaySeries key={`${range.from}-${range.to}-${metric}`} metric={metric} data={series} from={range.from} to={range.to} patterns={eps} checkins={checkinsIn({ ...r, from: range.from, to: range.to }).map((a) => Date.parse(a.occurred_at ?? a.created_at))} height={230} timeFormat={prefs.timeFormat} dayAxis={period !== "day"} />
        </div>
        <p className="border-t border-line px-5 py-3 text-[13px] leading-5 text-ink-2">
          {validH === 0 && avg === null
            ? "No readings in this period."
            : `In this ${period} the gateway stored ${validH.toFixed(1)} hours of valid windows${r.analyticsRefused ? "" : ` and ${eps.length} pattern${eps.length === 1 ? "" : "s"}`}.${avg !== null ? ` Your average ${meta.label.toLowerCase()} was ${avg.toFixed(digits)} ${meta.unit}.` : ""}`}
          {r.analyticsRefused && (
            <>
              {" "}Patterns need the analytics consent.{" "}
              <Link to="/app/consent" className="font-medium text-teal-ink hover:underline">Consent and privacy</Link>
            </>
          )}
        </p>
      </Card>

      <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <Card title={period === "day" ? "Last 14 days" : "Day by day"} sub="Hours of valid windows and patterns recorded each day. Select a day to open it.">
          <div className="px-2 pb-2 sm:px-3">
            <DailyBars days={period === "day" ? days.slice(-14) : inPeriod} goalHours={prefs.wearGoalHours} onPick={pickDay} />
          </div>
        </Card>
        <Card title="Last five weeks" sub="Darker days had more hours of valid windows. Select a day to open it.">
          <div className="px-5 pb-5">
            <CalendarHeat days={days} selected={period === "day" ? days.find((d) => d.start === range.from)?.date ?? null : null} onPick={pickDay} />
          </div>
        </Card>
      </div>

      <Card title="Your usual" sub="Not available from the gateway yet.">
        <p className="border-t border-line px-5 py-4 text-[13.5px] leading-5 text-ink-2">
          The gateway does not learn a usual range, so these trends show your stored readings without comparing them with a personal baseline. Heart-rate variability is not measured by this wearable, so it has no trend.
        </p>
      </Card>
    </div>
  );
}

/** One summary per local day of the range, from stored windows, gaps and the gateway's alert episodes. */
function daySummaries(r: GatewayRange, today: number, now: number): DaySummary[] {
  const out: DaySummary[] = [];
  const eps = episodesIn(r);
  for (let start = r.from; start <= today; start += DAY) {
    const end = start + DAY;
    const pts = r.points.filter((p) => {
      const t = Date.parse(p.t);
      return t >= start && t < end;
    });
    const valid = pts.filter((p) => p.state === "valid");
    const stats = (k: "hr_bpm" | "eda_us") => {
      const v = valid.map((p) => p[k]).filter((x): x is number => x !== null && Number.isFinite(x));
      return v.length ? { mean: v.reduce((a, x) => a + x, 0) / v.length, min: Math.min(...v), max: Math.max(...v) } : null;
    };
    const missing = r.sessions
      .flatMap((s) => s.gaps)
      .filter((g) => {
        const t = Date.parse(g.detected_at);
        return t >= start && t < end;
      })
      .reduce((a, g) => a + (g.records_missing ?? 0), 0);
    const dayEps = eps.filter((e) => e.start >= start && e.start < end);
    const d = new Date(start);
    const eda = stats("eda_us");
    out.push({
      date: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`,
      start,
      wornMinutes: (pts.length * r.step_ms) / 60_000,
      validMinutes: (valid.length * r.step_ms) / 60_000,
      missingMinutes: (missing * r.step_ms) / 60_000,
      hr: null, // the day's tooltip would print a resting rate, which the gateway does not compute
      hrv: null,
      eda,
      episodes: dayEps.length,
      patternMinutes: (dayEps.reduce((a, e) => a + e.windows, 0) * r.step_ms) / 60_000,
      partial: start === today && now < end,
    });
  }
  return out;
}

function Stat({ label, value, unit, note, tint }: { label: string; value: string; unit: string; note: string; tint?: string }) {
  return (
    <div className="rounded-[18px] border border-line p-4" style={tint ? { background: tint, borderColor: "transparent" } : undefined}>
      <div className="text-[12.5px] text-ink-3">{label}</div>
      <div className="mt-1 flex items-baseline gap-1 tabular">
        <span className="font-serif text-[30px] leading-none text-ink">{value}</span>
        <span className="text-[12.5px] text-ink-2">{unit}</span>
      </div>
      <div className="mt-1 text-[12px] text-ink-3">{note}</div>
    </div>
  );
}
