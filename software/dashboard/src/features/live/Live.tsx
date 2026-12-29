import { useCallback, useMemo, useState } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { useApp, useNow, useStream } from "../../state/context";
import { SENSOR_BEAT_NOTE, useSensorBeat } from "../../state/sensorBeat";
import { EChart, type ChartTokens } from "../../components/Chart";
import { Ribbon, RibbonLegend } from "../../components/Ribbon";
import { Button, Notice, PageHeader, Panel, PanelHeader, Pill, Reading, Segmented, cx } from "../../components/ui";
import { classify, liveView } from "../../domain/view";
import type { WindowRow } from "../../state/stream";
import { age, bpm, clock, fixed, logit, microSiemens, temperature } from "../../lib/format";
import { WITHHELD_REASONS, describe } from "../../domain/codes";

const RANGES = [
  { value: "5", label: "5 min" },
  { value: "15", label: "15 min" },
  { value: "30", label: "30 min" },
  { value: "60", label: "1 h" },
];

export function Live() {
  const beat = useSensorBeat();
  const now = useNow();
  const state = useStream((s) => s);
  const { prefs } = useApp();
  const [range, setRange] = useState("15");
  const [table, setTable] = useState(false);
  const v = liveView(state, now);
  const slots = Number(range) * 12;
  const windows = useMemo(() => {
    const last = state.windows[state.windows.length - 1];
    if (!last) return [];
    return state.windows.filter((w) => w.seq > last.seq - slots);
  }, [state.windows, slots]);
  const w = v.window?.window ?? null;
  const st = state.status;
  const summary = useMemo(() => summarize(windows), [windows]);
  const build = useCallback((t: ChartTokens) => buildOption(t, windows, prefs.timeFormat), [windows, prefs.timeFormat]);

  return (
    <div>
      <PageHeader
        title="Live monitoring"
        lede="Heart rate, wrist skin conductance and the model's decision for each 30 s window, every 5 s. Gaps stay gaps; withheld windows are shown as withheld, never as calm."
        actions={<Segmented label="Time range" value={range} onChange={setRange} options={RANGES} />}
      />

      {!v.showLiveValues && v.kind !== "withheld" && (
        <div className="mb-5">
          <Notice tone={v.tone} title={v.headline}>
            {v.detail} {state.lastInferenceAt && <>Last window received {age(state.lastInferenceAt, now)}.</>}
          </Notice>
        </div>
      )}

      <div className="mb-5 grid grid-cols-2 gap-x-6 gap-y-5 rounded-[var(--radius-md)] border border-line bg-surface p-5 sm:grid-cols-3 lg:grid-cols-6">
        <Reading label="Heart rate" value={w?.inference.state === "valid" ? bpm(w.features.hr_mean_bpm) : beat != null ? bpm(beat) : "—"} unit="bpm" stale={!v.showLiveValues && (w?.inference.state === "valid" || beat == null)} missingReason="Valid windows only." note={w?.inference.state !== "valid" && beat != null ? SENSOR_BEAT_NOTE : undefined} />
        <Reading label="Wrist EDA" value={w ? microSiemens(w.signal.eda_mean_us) : "—"} unit="µS" stale={!v.showLiveValues} />
        <Reading label="EDA slope" value={w ? fixed(w.features.eda_slope_rel, 2) : "—"} unit="relative" stale={!v.showLiveValues} note="Relative to calibration, not µS." missingReason="Not computed in this phase." />
        <Reading label="SCR count" value={w ? fixed(w.features.scr_count_rel, 0) : "—"} unit="in window" stale={!v.showLiveValues} note="Peaks above your calibrated threshold." missingReason="Not computed in this phase." />
        <Reading label="Skin temperature" value={st?.diagnostic_measurements ? temperature(st.diagnostic_measurements.skin_temp_c, prefs.temperatureUnit).replace(/ °[CF]$/, "") : "—"} unit={prefs.temperatureUnit === "celsius" ? "°C" : "°F"} stale={!v.showLiveValues} note="Uncalibrated. Diagnostics only." missingReason="Not reported." />
        <Reading label="Model score" value={w?.inference.state === "valid" ? logit(w.score.logit) : "—"} unit="logit" stale={!v.showLiveValues} note={w ? <>Threshold {fixed(w.score.threshold, 3)}. Not a probability.</> : null} missingReason="Only for valid windows." />
      </div>

      <Panel aria-labelledby="live-chart">
        <PanelHeader
          id="live-chart"
          title={`Timeline, last ${RANGES.find((r) => r.value === range)?.label}`}
          sub="Times are the gateway's receipt-bounded estimate of each window's end. Shaded columns mark withheld windows; amber marks smoothed pattern windows."
          aside={
            <Button size="sm" variant="ghost" onClick={() => setTable((x) => !x)} aria-pressed={table}>
              {table ? "Show chart" : "Show as table"}
            </Button>
          }
        />
        <div className="px-3 pb-2 sm:px-5">
          {windows.length === 0 ? (
            <p className="px-2 py-16 text-center text-[14px] text-ink-3">No windows received yet.</p>
          ) : table ? (
            <WindowTable windows={windows} timeFormat={prefs.timeFormat} />
          ) : (
            <EChart build={build} height={460} className={cx(!v.showLiveValues && v.kind !== "withheld" && "opacity-60 grayscale")} />
          )}
        </div>
        <div className="border-t border-line px-5 py-4">
          <p className="text-[13.5px] leading-6 text-ink-2" aria-live="polite">
            <span className="font-medium text-ink">Summary. </span>
            {summary}
          </p>
        </div>
      </Panel>

      <Panel className="mt-5" aria-labelledby="live-ribbon">
        <PanelHeader id="live-ribbon" title="Window ribbon" sub="Each mark is one 30 s window, stepping every 5 s. Height shows the model score relative to its threshold." />
        <div className="px-5 pb-5">
          <Ribbon windows={windows} slots={slots} height={84} stale={!v.showLiveValues && v.kind !== "withheld"} />
          <RibbonLegend className="mt-3" />
        </div>
      </Panel>

      {w && w.inference.state === "withheld" && (
        <Panel className="mt-5" aria-labelledby="live-why">
          <PanelHeader id="live-why" title="Why the latest window was withheld" />
          <ul className="space-y-3 px-5 pb-5">
            {w.inference.reasons.map((r) => {
              const t = describe(WITHHELD_REASONS, r);
              return (
                <li key={r} className="text-[13.5px] leading-5">
                  <div className="font-medium text-ink">{t.title}</div>
                  <div className="text-ink-3">
                    {t.detail} {t.action && <span className="text-ink-2">{t.action}</span>}
                  </div>
                </li>
              );
            })}
          </ul>
        </Panel>
      )}
    </div>
  );
}

function summarize(ws: WindowRow[]): string {
  if (!ws.length) return "No windows in this range.";
  const counts = { pattern: 0, window_positive: 0, no_pattern: 0, withheld: 0, not_ready: 0 };
  const hrs: number[] = [];
  for (const w of ws) {
    counts[classify(w)] += 1;
    if (w.window.inference.state === "valid" && w.window.features.hr_mean_bpm != null) hrs.push(w.window.features.hr_mean_bpm);
  }
  const first = ws[0]!.seq;
  const last = ws[ws.length - 1]!.seq;
  const missing = last - first + 1 - ws.length;
  const valid = counts.pattern + counts.window_positive + counts.no_pattern;
  const hrPart = hrs.length ? ` Heart rate in valid windows ranged from ${Math.round(Math.min(...hrs))} to ${Math.round(Math.max(...hrs))} bpm.` : " No valid heart-rate values in this range.";
  return `${ws.length} windows received${missing > 0 ? ` and ${missing} missing` : ""}. ${valid} valid, of which ${counts.pattern} were part of a smoothed pattern; ${counts.withheld} withheld; ${counts.not_ready} not ready.${hrPart}`;
}

function WindowTable({ windows, timeFormat }: { windows: WindowRow[]; timeFormat: "24h" | "12h" }) {
  const rows = windows.slice().reverse().slice(0, 120);
  return (
    <div className="scrollbar-thin max-h-[460px] overflow-auto" tabIndex={0} role="region" aria-label="Window table">
      <table className="w-full min-w-[720px] text-left text-[13px] tabular">
        <caption className="sr-only">Most recent windows, newest first</caption>
        <thead className="sticky top-0 bg-surface text-ink-3">
          <tr className="border-b border-line">
            {["Window", "Ended", "State", "Heart rate", "Wrist EDA", "Score (logit)", "Window decision", "Smoothed"].map((h) => (
              <th key={h} scope="col" className="px-2 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const x = r.window;
            const reason = x.inference.reasons[0];
            return (
              <tr key={r.key} className="border-b border-line last:border-0">
                <td className="px-2 py-1.5">{r.seq}</td>
                <td className="px-2 py-1.5">{clock(r.endAt, timeFormat, true)}</td>
                <td className="px-2 py-1.5">{x.inference.state === "withheld" ? `Withheld${reason ? `: ${describe(WITHHELD_REASONS, reason).title.toLowerCase()}` : ""}` : x.inference.state === "not_ready" ? "Not ready" : "Valid"}</td>
                <td className="px-2 py-1.5">{x.inference.state === "valid" ? `${bpm(x.features.hr_mean_bpm)} bpm` : "—"}</td>
                <td className="px-2 py-1.5">{microSiemens(x.signal.eda_mean_us)} µS</td>
                <td className="px-2 py-1.5">{logit(x.score.logit)}</td>
                <td className="px-2 py-1.5">{x.decision.window_alert == null ? "—" : x.decision.window_alert ? "Above threshold" : "Below"}</td>
                <td className="px-2 py-1.5">{x.decision.smoothed_alert == null ? "—" : x.decision.smoothed_alert ? <Pill tone="amber" icon={false}>Stress-like pattern</Pill> : "No"}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function buildOption(t: ChartTokens, ws: WindowRow[], timeFormat: "24h" | "12h"): EChartsCoreOption {
  type P = [number, number | null];
  const hr: P[] = [];
  const eda: P[] = [];
  const lg: P[] = [];
  const withheldAreas: [{ xAxis: number }, { xAxis: number }][] = [];
  const patternAreas: [{ xAxis: number }, { xAxis: number }][] = [];
  const gapAreas: [{ xAxis: number; itemStyle: object }, { xAxis: number }][] = [];
  let prev: WindowRow | null = null;
  for (const w of ws) {
    const x = Date.parse(w.endAt);
    if (prev && w.seq - prev.seq > 1) {
      const px = Date.parse(prev.endAt);
      hr.push([px + 1, null]);
      eda.push([px + 1, null]);
      lg.push([px + 1, null]);
      gapAreas.push([{ xAxis: px, itemStyle: { color: t.surface, borderColor: t.ink3, borderType: "dashed", borderWidth: 1, opacity: 0.9 } }, { xAxis: x }]);
    }
    const cls = classify(w);
    const valid = w.window.inference.state === "valid";
    hr.push([x, valid ? w.window.features.hr_mean_bpm : null]);
    eda.push([x, w.window.signal.eda_mean_us]);
    lg.push([x, valid ? w.window.score.logit : null]);
    if (cls === "withheld") withheldAreas.push([{ xAxis: x - 2500 }, { xAxis: x + 2500 }]);
    if (cls === "pattern") patternAreas.push([{ xAxis: x - 2500 }, { xAxis: x + 2500 }]);
    prev = w;
  }
  const threshold = ws[ws.length - 1]?.window.score.threshold ?? 0.064;
  const fmt = (v: number) => {
    const d = new Date(v);
    return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: timeFormat === "12h" });
  };
  const axisCommon = {
    type: "time" as const,
    axisLine: { lineStyle: { color: t.line } },
    axisTick: { show: false },
    splitLine: { show: false },
    axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11, formatter: fmt, hideOverlap: true },
  };
  const yCommon = (name: string) => ({
    type: "value" as const,
    scale: true,
    name,
    nameLocation: "end" as const,
    nameGap: 8,
    nameTextStyle: { color: t.ink3, fontFamily: t.font, fontSize: 11, align: "left" as const },
    splitNumber: 3,
    axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11 },
    splitLine: { lineStyle: { color: t.grid } },
  });
  const area = (data: unknown[], color: string, opacity: number) => ({ silent: true, itemStyle: { color, opacity }, data });
  const grids = [
    { left: 46, right: 16, top: 26, height: 108 },
    { left: 46, right: 16, top: 178, height: 96 },
    { left: 46, right: 16, top: 318, height: 108 },
  ];
  const line = (name: string, data: P[], color: string, i: number, extra: Record<string, unknown> = {}) => ({
    name,
    type: "line",
    xAxisIndex: i,
    yAxisIndex: i,
    data,
    showSymbol: false,
    connectNulls: false,
    lineStyle: { width: 1.8, color },
    itemStyle: { color },
    emphasis: { disabled: true },
    ...extra,
  });
  return {
    textStyle: { fontFamily: t.font },
    grid: grids,
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: t.ink3, type: "dashed" } },
    tooltip: {
      trigger: "axis",
      backgroundColor: t.surface,
      borderColor: t.line,
      textStyle: { color: t.ink, fontFamily: t.font, fontSize: 12 },
      valueFormatter: (v: unknown) => (typeof v === "number" ? v.toFixed(2) : "—"),
    },
    xAxis: [0, 1, 2].map((i) => ({ ...axisCommon, gridIndex: i, axisLabel: { ...axisCommon.axisLabel, show: i === 2 } })),
    yAxis: [
      { ...yCommon("Heart rate, bpm"), gridIndex: 0 },
      { ...yCommon("Wrist EDA, µS"), gridIndex: 1 },
      { ...yCommon("Model score, uncalibrated logit"), gridIndex: 2, scale: false, min: -3.5, max: 3.5 },
    ],
    series: [
      line("Heart rate (bpm)", hr, t.ink2, 0, { markArea: area([...withheldAreas, ...gapAreas], t.quiet, 0.14) }),
      line("Wrist EDA (µS)", eda, t.teal, 1, { markArea: area([...withheldAreas, ...gapAreas], t.quiet, 0.14) }),
      line("Model score (logit)", lg, t.tealInk, 2, {
        markArea: { silent: true, data: [...patternAreas, ...gapAreas], itemStyle: { color: t.amber, opacity: 0.24 } },
        markLine: { silent: true, symbol: "none", label: { formatter: "model threshold", color: t.ink3, fontSize: 10, position: "insideStartTop", distance: 4 }, lineStyle: { color: t.ink3, type: "dashed", width: 1 }, data: [{ yAxis: threshold }] },
      }),
    ],
  };
}
