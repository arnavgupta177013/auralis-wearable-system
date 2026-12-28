import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { ClipboardList, MessageSquareText, Unplug, Zap } from "lucide-react";
import { useCohort } from "../../../data/cohort/hooks";
import { useApp } from "../../../state/context";
import { TimeSeries, describeSeries } from "../../../components/charts/TimeSeries";
import { DailyBars } from "../../../components/charts/Charts";
import { Segmented, Switch, cx } from "../../../components/ui";
import { METRICS, type Metric } from "../../../data/cohort/model";
import { bucketFor, rangeFor, type Range } from "../../../data/cohort/store";
import { RangeControl, Section, SimTag, when } from "../common";
import { markersFor } from "../markers";

const H = 3600_000;

export function MonitoringTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [params] = useSearchParams();
  const at = Number(params.get("at")) || null;
  const [range, setRange] = useState<Range>(() => (at ? { key: "custom", from: at - 3 * H, to: Math.min(cohort.now, at + 3 * H) } : rangeFor("7d", cohort.now)));
  useEffect(() => {
    if (at) setRange({ key: "custom", from: at - 3 * H, to: Math.min(cohort.now, at + 3 * H) });
  }, [at, cohort.now]);
  const [metrics, setMetrics] = useState<Metric[]>(["hr", "hrv", "eda"]);
  const [mode, setMode] = useState<"stacked" | "overlay">("stacked");
  const [baseline, setBaseline] = useState(true);
  const [compare, setCompare] = useState(false);
  const [visible, setVisible] = useState<{ from: number; to: number } | null>(null);
  const pd = cohort.get(pid);
  const markers = useMemo(() => markersFor(cohort, pid, range), [cohort, cohort.version, pid, range]); // eslint-disable-line react-hooks/exhaustive-deps
  const win = visible ?? range;
  const events = markers.filter((m) => m.t >= win.from - 1 && m.t <= win.to + 1).slice().reverse();
  const bucket = bucketFor(range);
  const summaries = useMemo(() => metrics.map((m) => describeSeries(cohort.series(pid, m, range.from, range.to, bucket), m, pd.baseline[m].mean)), [cohort, pid, range, bucket, metrics, pd]); // eslint-disable-line react-hooks/exhaustive-deps
  const days = pd.days.filter((d) => d.start + 86400_000 > range.from && d.start < range.to);
  const cov = cohort.coverage(pid, range.from, range.to);
  const total = cov.valid + cov.withheld + cov.noLink + cov.notWorn;

  const toggle = (m: Metric) => setMetrics((xs) => (xs.includes(m) ? (xs.length > 1 ? xs.filter((x) => x !== m) : xs) : (["hr", "hrv", "eda"] as Metric[]).filter((x) => x === m || xs.includes(x))));
  const focus = (t: number, end?: number) => setRange({ key: "custom", from: t - 90 * 60_000, to: Math.min(cohort.now, (end ?? t) + 90 * 60_000) });

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <RangeControl range={range} onChange={(r) => { setRange(r); setVisible(null); }} now={cohort.now} />
        <div className="flex flex-wrap items-center gap-2">
          <div role="group" aria-label="Metrics shown" className="flex gap-1.5">
            {(["hr", "hrv", "eda"] as Metric[]).map((m) => (
              <button key={m} type="button" aria-pressed={metrics.includes(m)} onClick={() => toggle(m)} className={cx("inline-flex h-9 items-center gap-1.5 rounded-full border px-3 text-[13px] font-medium transition-colors", metrics.includes(m) ? "border-transparent text-ink" : "border-line text-ink-3")} style={metrics.includes(m) ? { background: METRICS[m].soft } : undefined}>
                <span className="size-2 rounded-full" style={{ background: METRICS[m].color }} aria-hidden />
                {METRICS[m].short}
                {METRICS[m].simulated && <SimTag />}
              </button>
            ))}
          </div>
          <Segmented label="Chart layout" value={mode} onChange={setMode} options={[{ value: "stacked", label: "Separate" }, { value: "overlay", label: "Compare" }]} />
        </div>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 xl:grid-cols-[minmax(0,1fr)_320px]">
        <Section
          id="ts"
          title={mode === "overlay" ? "HR, HRV and EDA against baseline" : "Physiological trends"}
          sub={mode === "overlay" ? "Each line shows standard deviations from this participant's own baseline, so the three measures can be compared on one scale. The shaded band is ±1 SD." : `Grey band: usual range (baseline ±1 SD). ${bucket > 5 ? `Lines are ${bucket >= 60 ? `${bucket / 60}-hour` : `${bucket}-minute`} averages with the min–max envelope.` : "5-minute values."} Amber: pattern episodes. Drag or scroll to zoom.`}
          aside={
            <div className="flex flex-wrap gap-x-4">
              {mode === "stacked" && (
                <label className="flex items-center gap-2 text-[13px] text-ink-2">
                  <input type="checkbox" checked={baseline} onChange={(e) => setBaseline(e.target.checked)} className="size-4 accent-[var(--teal)]" />
                  Baseline
                </label>
              )}
              {mode === "stacked" && (
                <label className="flex items-center gap-2 text-[13px] text-ink-2">
                  <input type="checkbox" checked={compare} onChange={(e) => setCompare(e.target.checked)} className="size-4 accent-[var(--teal)]" />
                  Previous period
                </label>
              )}
            </div>
          }
        >
          <div className="px-2 pb-2 sm:px-3">
            <TimeSeries key={`${range.from}-${range.to}-${mode}`} patientId={pid} range={range} metrics={metrics} mode={mode} baseline={baseline} compare={compare && mode === "stacked"} markers={markers} panelHeight={mode === "overlay" ? 260 : 140} onWindow={(from, to) => setVisible({ from, to })} />
          </div>
          <div className="space-y-1 border-t border-line px-5 py-3 text-[13px] leading-5 text-ink-2">
            <div className="mb-1 flex flex-wrap gap-x-4 gap-y-1 text-[12px] text-ink-3">
              <span>Valid {(cov.valid / 60).toFixed(1)} h</span>
              <span>Withheld {(cov.withheld / 60).toFixed(1)} h</span>
              <span>Not received {(cov.noLink / 60).toFixed(1)} h</span>
              <span>Not worn {(cov.notWorn / 60).toFixed(1)} h</span>
              {total > 0 && <span>Coverage {Math.round((cov.valid / total) * 100)}% of the range</span>}
            </div>
            {summaries.map((s) => (
              <p key={s}>{s}</p>
            ))}
            {compare && <p className="text-ink-3">Dashed grey: the previous {Math.round((range.to - range.from) / 86400_000) || "24-hour"} {range.to - range.from >= 2 * 86400_000 ? "days" : "period"}, shifted onto this range.</p>}
          </div>
        </Section>

        <Section id="tl" title="Event timeline" sub={visible ? "Within the zoomed window" : "Within the selected range"}>
          {events.length === 0 ? (
            <p className="px-5 pb-5 text-[13.5px] text-ink-3">No episodes, check-ins, questionnaires or link losses in this window.</p>
          ) : (
            <ol className="scrollbar-thin max-h-[520px] overflow-y-auto border-t border-line">
              {events.map((m, i) => {
                const Icon = m.kind === "episode" ? Zap : m.kind === "symptom" ? MessageSquareText : m.kind === "questionnaire" ? ClipboardList : Unplug;
                return (
                  <li key={i}>
                    <button type="button" onClick={() => focus(m.t, m.end)} className="flex w-full items-start gap-3 px-5 py-2.5 text-left hover:bg-surface-2/70">
                      <span className={cx("mt-0.5 grid size-7 shrink-0 place-items-center rounded-full", m.kind === "episode" ? "bg-amber-soft text-amber" : m.kind === "symptom" ? "bg-hrv-soft text-hrv" : m.kind === "questionnaire" ? "bg-teal-soft text-teal-ink" : "bg-quiet-soft text-ink-2")}>
                        <Icon className="size-3.5" aria-hidden />
                      </span>
                      <span className="min-w-0">
                        <span className="block text-[13px] leading-5 text-ink">{m.label}</span>
                        <span className="block text-[12px] text-ink-3 tabular">{when(m.t, prefs.timeFormat)}</span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ol>
          )}
          <p className="border-t border-line px-5 py-2.5 text-[12px] text-ink-3">Select an event to zoom the chart to it.</p>
        </Section>
      </div>

      {days.length > 1 && (
        <Section id="daily" title="Daily summary" sub="Valid data and pattern episodes per day. Select a day to open it.">
          <div className="px-2 pb-2 sm:px-3">
            <DailyBars days={days} goalHours={8} onPick={(d) => setRange({ key: "custom", from: d.start, to: Math.min(cohort.now, d.start + 86400_000) })} />
          </div>
        </Section>
      )}

      <BaselinePanel pid={pid} />
    </div>
  );
}

function BaselinePanel({ pid }: { pid: string }) {
  const cohort = useCohort();
  const b = cohort.get(pid).baseline;
  const last30 = cohort.periodStats(pid, cohort.now - 30 * 86400_000, cohort.now);
  const last7 = cohort.periodStats(pid, cohort.now - 7 * 86400_000, cohort.now);
  const rows: { m: Metric | "rest"; label: string; base: number; unit: string; d: number; w7: number | null; w30: number | null }[] = [
    { m: "rest", label: "Resting heart rate", base: b.restingHr, unit: "bpm", d: 0, w7: last7.restingHr, w30: last30.restingHr },
    { m: "hr", label: "Heart rate, daytime mean", base: b.hr.mean, unit: "bpm", d: 0, w7: last7.hr, w30: last30.hr },
    { m: "hrv", label: "HRV (simulated)", base: b.hrv.mean, unit: "ms", d: 0, w7: last7.hrv, w30: last30.hrv },
    { m: "eda", label: "Skin conductance", base: b.eda.mean, unit: "µS", d: 2, w7: last7.eda, w30: last30.eda },
  ];
  return (
    <Section id="bl" title="Personal baseline and historical comparison" sub={b.established ? `Computed from valid data ${new Date(b.from + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })} to ${new Date(b.to + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" })}, the first 14 days after enrolment.` : "Not yet established: fewer than 7 days of data."}>
      <div className="scrollbar-thin overflow-x-auto px-5 pb-5" tabIndex={0} role="region" aria-label="Baseline comparison table">
        <table className="w-full min-w-[560px] text-left text-[13.5px] tabular">
          <thead className="text-[12.5px] text-ink-3">
            <tr className="border-b border-line">
              <th scope="col" className="py-2 font-medium">Measure</th>
              <th scope="col" className="py-2 font-medium">Baseline</th>
              <th scope="col" className="py-2 font-medium">Last 7 days</th>
              <th scope="col" className="py-2 font-medium">Last 30 days</th>
              <th scope="col" className="w-[30%] py-2 font-medium">7 days vs baseline</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const diff = r.w7 === null ? null : r.w7 - r.base;
              const pct = diff === null ? 0 : (diff / r.base) * 100;
              return (
                <tr key={r.label} className="border-b border-line last:border-0">
                  <th scope="row" className="py-2.5 pr-3 font-medium text-ink">{r.label}</th>
                  <td className="py-2.5 pr-3 text-ink-2">{Number.isFinite(r.base) ? `${r.base.toFixed(r.d)} ${r.unit}` : "—"}</td>
                  <td className="py-2.5 pr-3 text-ink">{r.w7 === null ? "—" : `${r.w7.toFixed(r.d)} ${r.unit}`}</td>
                  <td className="py-2.5 pr-3 text-ink-2">{r.w30 === null ? "—" : `${r.w30.toFixed(r.d)} ${r.unit}`}</td>
                  <td className="py-2.5">
                    {diff === null || !Number.isFinite(pct) ? (
                      "—"
                    ) : (
                      <div className="flex items-center gap-2">
                        <div className="relative h-2 flex-1 rounded-full bg-surface-2">
                          <span className="absolute top-0 left-1/2 h-full w-px bg-ink-3" aria-hidden />
                          <span className={cx("absolute top-0 h-full rounded-full", Math.abs(pct) > 8 ? "bg-amber" : "bg-teal")} style={pct >= 0 ? { left: "50%", width: `${Math.min(50, Math.abs(pct) * 2.5)}%` } : { right: "50%", width: `${Math.min(50, Math.abs(pct) * 2.5)}%` }} />
                        </div>
                        <span className={cx("w-16 text-right text-[12.5px]", Math.abs(pct) > 8 ? "text-amber" : "text-ink-3")}>
                          {pct >= 0 ? "+" : "−"}
                          {Math.abs(pct).toFixed(0)}%
                        </span>
                      </div>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

export { Switch };
