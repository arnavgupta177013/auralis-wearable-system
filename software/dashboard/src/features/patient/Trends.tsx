import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { useCohort } from "../../data/cohort/hooks";
import { useApp } from "../../state/context";
import { TimeSeries } from "../../components/charts/TimeSeries";
import { CalendarHeat, DailyBars } from "../../components/charts/Charts";
import { Segmented, cx } from "../../components/ui";
import { METRICS, type DaySummary, type Metric } from "../../data/cohort/model";
import { addDays, localDay } from "../../data/cohort/generate";
import type { Range } from "../../data/cohort/store";
import { markersFor } from "../clinic/markers";
import { SimTag } from "../clinic/common";
import { Card, PATIENT_ID, SerifTitle } from "./shared";

type Period = "day" | "week" | "month";

export function Trends() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [params, setParams] = useSearchParams();
  const metric = ((params.get("metric") as Metric) ?? "hr") as Metric;
  const period = ((params.get("period") as Period) ?? "week") as Period;
  const [offset, setOffset] = useState(0);
  const [compareAll, setCompareAll] = useState(false);
  const [comparePrev, setComparePrev] = useState(false);
  const pd = cohort.get(PATIENT_ID);
  const today = localDay(cohort.now);
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(params);
    n.set(k, v);
    setParams(n, { replace: true });
  };

  const range: Range = useMemo(() => {
    if (period === "day") {
      const d = addDays(today, -offset);
      return { key: "custom", from: d, to: Math.min(cohort.now, addDays(d, 1)) };
    }
    const len = period === "week" ? 7 : 30;
    const end = offset === 0 ? cohort.now : addDays(today, -len * offset + 1);
    return { key: "custom", from: addDays(localDay(end), -(len - 1)), to: end };
  }, [period, offset, today, cohort.now]);
  const earliest = addDays(today, -89);
  const canBack = range.from > earliest;
  const label =
    period === "day"
      ? offset === 0
        ? "Today"
        : offset === 1
          ? "Yesterday"
          : new Date(range.from).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })
      : `${new Date(range.from).toLocaleDateString(undefined, { day: "numeric", month: "short" })} to ${new Date(range.to - 1).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;

  const meta = METRICS[metric];
  const b = pd.baseline[metric];
  const span = range.to - range.from;
  const cur = cohort.periodStats(PATIENT_ID, range.from, range.to);
  const prev = cohort.periodStats(PATIENT_ID, range.from - span, range.from);
  const pts = cohort.series(PATIENT_ID, metric, range.from, range.to, period === "day" ? 5 : 30).filter((p) => p.mean !== null);
  const avg = pts.length ? pts.reduce((a, p) => a + p.mean!, 0) / pts.length : null;
  const hi = pts.length ? pts.reduce((a, p) => (p.max! > a.max! ? p : a)) : null;
  const lo = pts.length ? pts.reduce((a, p) => (p.min! < a.min! ? p : a)) : null;
  const prevAvg = metric === "hr" ? prev.hr : metric === "hrv" ? prev.hrv : prev.eda;
  const markers = useMemo(() => markersFor(cohort, PATIENT_ID, range), [cohort, cohort.version, range]); // eslint-disable-line react-hooks/exhaustive-deps
  const days = pd.days.filter((d) => d.start >= range.from - 1 && d.start < range.to);
  const monthDays = pd.days.slice(-35);
  const fmtT = (t: number) => (period === "day" ? new Date(t).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" }) : new Date(t).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" }));
  const pickDay = (d: DaySummary) => {
    set("period", "day");
    setOffset(Math.round((today - d.start) / 86400_000));
  };

  return (
    <div className="mx-auto max-w-[1180px] space-y-5">
      <SerifTitle sub="See how your readings change over the day, the week and the month, compared with what is usual for you.">Your trends</SerifTitle>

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
        {(["hr", "hrv", "eda"] as Metric[]).map((m) => (
          <button key={m} role="tab" type="button" aria-selected={metric === m && !compareAll} onClick={() => { set("metric", m); setCompareAll(false); }} className={cx("inline-flex h-10 items-center gap-2 rounded-full px-4 text-[14px] font-medium transition-colors", metric === m && !compareAll ? "text-ink" : "border border-line text-ink-2 hover:text-ink")} style={metric === m && !compareAll ? { background: METRICS[m].soft } : undefined}>
            <span className="size-2 rounded-full" style={{ background: METRICS[m].color }} aria-hidden />
            {METRICS[m].label}
            {METRICS[m].simulated && <SimTag />}
          </button>
        ))}
        <button type="button" role="tab" aria-selected={compareAll} onClick={() => setCompareAll(true)} className={cx("inline-flex h-10 items-center rounded-full px-4 text-[14px] font-medium", compareAll ? "bg-brand-deep text-white" : "border border-line text-ink-2 hover:text-ink")}>
          All three together
        </button>
      </div>

      {!compareAll && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <Stat label="Average" value={avg === null ? "—" : avg.toFixed(meta.digits)} unit={meta.unit} note={avg === null ? "No readings" : `Your usual is ${b.mean.toFixed(meta.digits)}`} tint={meta.soft} />
          <Stat label={`Compared with the previous ${period}`} value={avg === null || prevAvg === null ? "—" : Math.abs(avg - prevAvg) < 0.5 * 10 ** -meta.digits ? "0" : `${avg - prevAvg >= 0 ? "+" : "−"}${Math.abs(avg - prevAvg).toFixed(meta.digits)}`} unit={meta.unit} note={prevAvg === null ? "No earlier data" : `Was ${prevAvg.toFixed(meta.digits)}`} />
          <Stat label="Highest" value={hi ? hi.max!.toFixed(meta.digits) : "—"} unit={meta.unit} note={hi ? fmtT(hi.t) : ""} />
          <Stat label="Lowest" value={lo ? lo.min!.toFixed(meta.digits) : "—"} unit={meta.unit} note={lo ? fmtT(lo.t) : ""} />
        </div>
      )}

      <Card
        title={compareAll ? "Heart rate, HRV and skin conductance together" : `${meta.label}${meta.simulated ? " (simulated)" : ""}`}
        sub={compareAll ? "Each line shows how far you were from your own usual, so the three can be read on one scale. The grey band is your usual range." : `${meta.plain} The grey band is your usual range.`}
        aside={
          !compareAll && (
            <label className="flex items-center gap-2 text-[13px] text-ink-2">
              <input type="checkbox" checked={comparePrev} onChange={(e) => setComparePrev(e.target.checked)} className="size-4 accent-[var(--teal)]" />
              Show previous {period}
            </label>
          )
        }
      >
        <div className="px-2 pb-2 sm:px-3">
          <TimeSeries key={`${range.from}-${range.to}-${metric}-${compareAll}`} patientId={PATIENT_ID} range={range} metrics={compareAll ? ["hr", "hrv", "eda"] : [metric]} mode={compareAll ? "overlay" : "stacked"} compare={comparePrev && !compareAll} markers={markers} panelHeight={compareAll ? 260 : 230} zoom={period !== "day"} />
        </div>
        <p className="border-t border-line px-5 py-3 text-[13px] leading-5 text-ink-2">
          {cur.daysWithData === 0 ? "No readings in this period." : `In this ${period} you wore your wearable with a readable signal for ${cur.validHours.toFixed(1)} hours and it noticed ${cur.episodes} pattern${cur.episodes === 1 ? "" : "s"}. ${avg !== null ? `Your average ${meta.label.toLowerCase()} was ${Math.abs(avg - b.mean) <= b.sd * 0.5 ? "close to" : avg > b.mean ? "above" : "below"} your usual.` : ""}`}
        </p>
      </Card>

      <div className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <Card title={period === "day" ? "Last 14 days" : "Day by day"} sub="Hours of readings and patterns noticed each day. Select a day to open it.">
          <div className="px-2 pb-2 sm:px-3">
            <DailyBars days={period === "day" ? pd.days.slice(-14) : days} goalHours={prefs.wearGoalHours} onPick={pickDay} />
          </div>
        </Card>
        <Card title="Last five weeks" sub="Darker days had more hours of readings. Select a day to open it.">
          <div className="px-5 pb-5">
            <CalendarHeat days={monthDays} selected={period === "day" ? pd.days.find((d) => d.start === range.from)?.date ?? null : null} onPick={pickDay} />
          </div>
        </Card>
      </div>

      <Card title="Your usual" sub={pd.baseline.established ? "Learned from your first two weeks of readings. Your care team sees the same values." : "Still learning: your usual range appears after 7 days of readings."}>
        <dl className="grid grid-cols-2 gap-px border-t border-line bg-line sm:grid-cols-4">
          {[
            ["Resting heart rate", `${pd.baseline.restingHr.toFixed(0)} bpm`],
            ["Daytime heart rate", `${pd.baseline.hr.mean.toFixed(0)} ± ${pd.baseline.hr.sd.toFixed(0)} bpm`],
            ["HRV (simulated)", `${pd.baseline.hrv.mean.toFixed(0)} ± ${pd.baseline.hrv.sd.toFixed(0)} ms`],
            ["Skin conductance", `${pd.baseline.eda.mean.toFixed(2)} ± ${pd.baseline.eda.sd.toFixed(2)} µS`],
          ].map(([k, v]) => (
            <div key={k} className="bg-surface px-5 py-4 first:rounded-bl-[20px] last:rounded-br-[20px]">
              <dt className="text-[12.5px] text-ink-3">{k}</dt>
              <dd className="mt-1 font-serif text-[22px] text-ink tabular">{v}</dd>
            </div>
          ))}
        </dl>
      </Card>
    </div>
  );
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
