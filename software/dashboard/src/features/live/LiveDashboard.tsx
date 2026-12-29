import { useCallback, useMemo, useState, type ReactNode } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { BatteryWarning, BellOff, Droplets, Gauge, HeartPulse, Move, Thermometer } from "lucide-react";
import { useApp, useNow, useStream } from "../../state/context";
import { SENSOR_BEAT_NOTE, useSensorBeat } from "../../state/sensorBeat";
import { EChart, type ChartTokens } from "../../components/Chart";
import { Ribbon, RibbonLegend } from "../../components/Ribbon";
import { Sparkline } from "../../components/Sparkline";
import { Button, Notice, Panel, PanelHeader, Pill, Segmented, cx } from "../../components/ui";
import { classify, liveView } from "../../domain/view";
import { originLabel } from "../../domain/origin";
import type { WindowRow } from "../../state/stream";
import { age, bpm, clock, microSiemens, temperature } from "../../lib/format";
import { WITHHELD_REASONS, describe } from "../../domain/codes";

const RANGES = [
  { value: "5", label: "5 min" },
  { value: "15", label: "15 min" },
  { value: "30", label: "30 min" },
  { value: "60", label: "1 h" },
];

/**
 * Live dashboard for the as-built P4 perfboard (XIAO ESP32-C3, MAX30100, MPU6500, ADS1115): heart rate, skin
 * conductance, motion, signal quality and alert state for each 30 s window, every 5 s. Skin temperature comes from
 * the device status diagnostics and is uncalibrated. All values in this build are simulated.
 */
export function LiveDashboard() {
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
  const recent = windows.slice(-36);
  const w = v.window?.window ?? null;
  const st = state.status;
  const live = v.showLiveValues;
  const build = useCallback((t: ChartTokens) => buildOption(t, windows, prefs.timeFormat), [windows, prefs.timeFormat]);
  const summary = useMemo(() => summarize(windows), [windows]);

  const valid = w?.inference.state === "valid";
  const reason = w?.inference.state === "withheld" ? w.inference.reasons[0] : undefined;
  const quality = w?.signal.ppg_quality ?? null;
  const motion = w?.signal.motion_sd_g ?? null;
  const skin = st?.diagnostic_measurements ?? null;
  const actuatorConfigured = Boolean((st?.hardware as { actuator?: { configured?: boolean } } | null | undefined)?.actuator?.configured);

  return (
    <div>
      <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
        <div className="max-w-[64ch]">
          <h1 className="font-serif text-[34px] leading-[1.06] tracking-[-0.015em] text-ink sm:text-[44px]">Live dashboard</h1>
          <p className="mt-3 text-[15px] leading-6 text-ink-2">The wearable decides on each 30-second window and sends it every 5 seconds. A window that fails its quality checks is shown as withheld, never as calm.</p>
        </div>
        <Segmented label="Time range" value={range} onChange={setRange} options={RANGES} />
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <AlertStateCard v={v} lastAt={state.lastInferenceAt} now={now} actuatorConfigured={actuatorConfigured} />
        <div className="grid grid-cols-2 gap-4">
          <Tile kind="hr" title="Heart rate" icon={<HeartPulse className="size-5" aria-hidden />} value={valid ? bpm(w!.features.hr_mean_bpm) : beat != null ? bpm(beat) : "—"} unit="bpm" stale={!live && (valid || beat == null)} note={valid ? "MAX30100 pulse sensor" : beat != null ? SENSOR_BEAT_NOTE : w && w.signal.ppg_beats != null ? `Valid windows only; ${w.signal.ppg_beats} pulse beats detected in this one` : "Shown for valid windows only"}>
            <Sparkline values={recent.map((x) => (x.window.inference.state === "valid" ? x.window.features.hr_mean_bpm : null))} tone="current" className="h-8 text-hr" stale={!live} />
          </Tile>
          <Tile kind="eda" title="Skin conductance" icon={<Droplets className="size-5" aria-hidden />} value={w ? microSiemens(w.signal.eda_mean_us) : "—"} unit="µS" stale={!live} note="Wrist electrodes, ADS1115">
            <Sparkline values={recent.map((x) => x.window.signal.eda_mean_us)} tone="current" className="h-8 text-eda" stale={!live} />
          </Tile>
          <Tile kind="motion" title="Motion" icon={<Move className="size-5" aria-hidden />} value={motion === null ? "—" : motion.toFixed(3)} unit="g" stale={!live} note={`MPU6500, spread of acceleration${st?.motion_quality === "unvalidated" ? ", unvalidated" : ""}`}>
            <Sparkline values={recent.map((x) => x.window.signal.motion_sd_g)} tone="current" className="h-8 text-motion" stale={!live} />
          </Tile>
          <Tile kind="sand" title="Signal quality" icon={<Gauge className="size-5" aria-hidden />} value={quality === null ? "—" : quality.toFixed(2)} unit="of 1" stale={!live} note={!w ? "No window yet" : valid ? "Window passed the wearable's checks" : reason ? `Withheld: ${describe(WITHHELD_REASONS, reason).title.toLowerCase()}` : w.inference.state === "not_ready" ? "Not ready yet" : "Withheld"}>
            <Sparkline values={recent.map((x) => x.window.signal.ppg_quality)} tone="current" className="h-8 text-sand" stale={!live} />
          </Tile>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-3">
        <SmallCard icon={<Thermometer className="size-5" aria-hidden />} title="Skin temperature" tag="Uncalibrated">
          <p className={cx("figure text-[30px] leading-none", live ? "text-ink" : "text-ink-3")}>
            {skin && skin.skin_temp_status !== "unavailable" && skin.skin_temp_c != null ? temperature(skin.skin_temp_c, prefs.temperatureUnit) : "—"}
          </p>
          <p className="mt-2 text-[12.5px] leading-5 text-ink-3">Diagnostic reading from the device status (ADS1115). Not used by the model and not a body temperature.</p>
        </SmallCard>
        <SmallCard icon={<BellOff className="size-5" aria-hidden />} title="Vibration alert">
          <p className="text-[15px] font-medium text-ink">Not available on this board</p>
          <p className="mt-2 text-[12.5px] leading-5 text-ink-3">No actuator is configured on the as-built P4 perfboard, so the wearable cannot vibrate. The alert state is shown here only.</p>
        </SmallCard>
        <SmallCard icon={<BatteryWarning className="size-5" aria-hidden />} title="Battery">
          <p className="text-[15px] font-medium text-ink">Battery reading unavailable</p>
          <p className="mt-2 text-[12.5px] leading-5 text-ink-3">This board has no battery-sensing circuit, so the gateway reports no battery value.</p>
        </SmallCard>
      </div>

      {!live && v.kind !== "withheld" && (
        <div className="mt-5">
          <Notice tone={v.tone} title={v.headline}>
            {v.detail} {state.lastInferenceAt && <>Last window received {age(state.lastInferenceAt, now)}.</>}
          </Notice>
        </div>
      )}

      <Panel className="mt-5" aria-labelledby="dash-chart">
        <PanelHeader
          id="dash-chart"
          title={`Last ${RANGES.find((r) => r.value === range)?.label}`}
          sub="Grey columns mark withheld windows and dashed boxes mark missing ones; peach shading marks windows that were part of a stress-like pattern."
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
            <EChart build={build} height={440} className={cx(!live && v.kind !== "withheld" && "opacity-60 grayscale")} />
          )}
        </div>
        <div className="border-t border-line px-5 py-4 sm:px-6">
          <p className="text-[13.5px] leading-6 text-ink-2" aria-live="polite">
            <span className="font-medium text-ink">Summary. </span>
            {summary}
          </p>
        </div>
      </Panel>

      <Panel className="mt-5" aria-labelledby="dash-ribbon">
        <PanelHeader id="dash-ribbon" title="Alert state over time" sub="Each mark is one 30 s window, stepping every 5 s. Height shows how far the model output was from its threshold." />
        <div className="px-5 pb-5 sm:px-6">
          <Ribbon windows={windows} slots={slots} height={84} stale={!live && v.kind !== "withheld"} />
          <RibbonLegend className="mt-3" />
        </div>
      </Panel>

      {w && w.inference.state === "withheld" && (
        <Panel className="mt-5" aria-labelledby="dash-why">
          <PanelHeader id="dash-why" title="Why the latest window was withheld" />
          <ul className="space-y-3 px-5 pb-5 sm:px-6">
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

const TINT = {
  hr: { bg: "bg-hr-soft", ink: "text-hr" },
  eda: { bg: "bg-eda-soft", ink: "text-eda" },
  motion: { bg: "bg-motion-soft", ink: "text-motion" },
  sand: { bg: "bg-sand-soft", ink: "text-sand" },
} as const;

function Tile({ kind, title, icon, value, unit, note, stale, children }: { kind: keyof typeof TINT; title: string; icon: ReactNode; value: string; unit: string; note: string; stale: boolean; children?: ReactNode }) {
  const t = TINT[kind];
  return (
    <section aria-label={title} className={cx("flex min-h-[188px] flex-col justify-between rounded-[22px] p-4 sm:p-5", t.bg)}>
      <div className="flex items-start justify-between gap-2">
        <h2 className="text-[13.5px] font-medium text-ink">{title}</h2>
        <span className={t.ink}>{icon}</span>
      </div>
      <div className="mt-3">
        <p className="flex items-baseline gap-1 tabular" aria-live="off">
          <span className={cx("figure text-[38px] leading-none", stale ? "text-ink-3" : "text-ink")}>{value}</span>
          {value !== "—" && <span className="text-[13px] text-ink-2">{unit}</span>}
        </p>
        <p className="mt-1.5 text-[12.5px] leading-4 text-ink-2">{stale && value !== "—" ? "Last value, not current. " : ""}{note}</p>
      </div>
      <div className="mt-3">{children}</div>
    </section>
  );
}

function SmallCard({ icon, title, tag, children }: { icon: ReactNode; title: string; tag?: string; children: ReactNode }) {
  return (
    <section aria-label={title} className="card rounded-[22px] p-5">
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-[13.5px] font-medium text-ink-2">
          <span className="text-ink-3">{icon}</span>
          {title}
        </h2>
        {tag && <span className="rounded-full border border-dashed border-sand/60 px-2 py-0.5 text-[11.5px] font-medium text-sand">{tag}</span>}
      </div>
      {children}
    </section>
  );
}

function AlertStateCard({ v, lastAt, now, actuatorConfigured }: { v: ReturnType<typeof liveView>; lastAt: string | null; now: number; actuatorConfigured: boolean }) {
  const pattern = v.kind === "pattern";
  const { source } = useApp();
  const origin = useStream((s) => s.origin);
  const diagnosticBuild = useStream((s) => s.diagnosticBuild);
  const benchOnly = useStream((s) => s.benchOnly);
  const label = originLabel(source.kind, origin, { diagnosticBuild, benchOnly });
  return (
    <section aria-labelledby="alert-state" aria-live="polite" className="relative flex min-h-[392px] flex-col justify-between overflow-hidden rounded-[28px] bg-surface text-ink ring-1 ring-inset ring-line shadow-[var(--shadow-card)] p-6 sm:p-8">
      <div aria-hidden className={cx("pointer-events-none absolute -top-24 -right-20 size-80 rounded-full blur-[80px] transition-colors duration-700", pattern ? "bg-sand-soft" : "bg-brand-soft")} />
      <div className="relative flex items-center justify-between gap-3">
        <h2 id="alert-state" className="text-[14px] font-medium text-ink-2">
          Alert state
        </h2>
        <span className={cx("rounded-full px-2.5 py-0.5 text-[12px] font-medium", label.tone === "teal" ? "bg-teal-soft text-teal" : label.tone === "quiet" ? "bg-surface-2 text-ink-2" : "bg-sand-soft text-sand")}>{label.chip === "Simulated data" ? "Simulated" : label.chip}</span>
      </div>
      <div className="relative mt-6 flex items-end justify-between gap-6">
        <div className="min-w-0">
          <p className="font-serif text-[36px] leading-[1.05] sm:text-[44px]">{v.headline}</p>
          <p className="mt-3 max-w-[46ch] text-[14px] leading-6 text-ink-2">{v.detail}</p>
        </div>
        <StateRing kind={v.kind} />
      </div>
      <div className="relative mt-8 flex flex-wrap items-center gap-x-5 gap-y-2 border-t border-line pt-4 text-[12.5px] text-ink-2">
        <span className="flex items-center gap-2">
          <span className={cx("size-2 rounded-full", v.showLiveValues ? "bg-teal" : "bg-quiet")} aria-hidden />
          {lastAt ? `Last window ${age(lastAt, now)}` : "No window yet"}
        </span>
        <span>{actuatorConfigured ? "Vibration output configured" : "Vibration: not available on this board"}</span>
        <span>Not a diagnosis</span>
      </div>
    </section>
  );
}

function StateRing({ kind }: { kind: string }) {
  const pattern = kind === "pattern";
  const ok = kind === "no_pattern";
  return (
    <svg viewBox="0 0 120 120" className="hidden size-28 shrink-0 sm:block" aria-hidden>
      <circle cx="60" cy="60" r="50" fill="none" stroke="var(--line)" strokeWidth="9" />
      <circle cx="60" cy="60" r="50" fill="none" stroke={pattern ? "var(--m-sand)" : ok ? "var(--teal)" : "var(--brand)"} strokeWidth="9" strokeLinecap="round" strokeDasharray={pattern ? "250 400" : ok ? "314 400" : "60 400"} transform="rotate(-90 60 60)" />
      <path d="M38 64h10l5-12 7 22 6-16 4 6h12" fill="none" stroke="var(--brand-deep)" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function summarize(ws: WindowRow[]): string {
  if (!ws.length) return "No windows in this range.";
  const counts = { pattern: 0, window_positive: 0, no_pattern: 0, withheld: 0, not_ready: 0 };
  const hrs: number[] = [];
  const motions: number[] = [];
  for (const w of ws) {
    counts[classify(w)] += 1;
    if (w.window.inference.state === "valid" && w.window.features.hr_mean_bpm != null) hrs.push(w.window.features.hr_mean_bpm);
    if (w.window.signal.motion_sd_g != null) motions.push(w.window.signal.motion_sd_g);
  }
  const first = ws[0]!.seq;
  const last = ws[ws.length - 1]!.seq;
  const missing = last - first + 1 - ws.length;
  const valid = counts.pattern + counts.window_positive + counts.no_pattern;
  const hrPart = hrs.length ? ` Heart rate in valid windows ranged from ${Math.round(Math.min(...hrs))} to ${Math.round(Math.max(...hrs))} bpm.` : " No valid heart-rate values in this range.";
  const motionPart = motions.length ? ` Motion peaked at ${Math.max(...motions).toFixed(3)} g.` : "";
  return `${ws.length} windows received${missing > 0 ? ` and ${missing} missing` : ""}. ${valid} valid, of which ${counts.pattern} were part of a stress-like pattern; ${counts.withheld} withheld; ${counts.not_ready} not ready.${hrPart}${motionPart}`;
}

function WindowTable({ windows, timeFormat }: { windows: WindowRow[]; timeFormat: "24h" | "12h" }) {
  const rows = windows.slice().reverse().slice(0, 120);
  return (
    <div className="scrollbar-thin max-h-[440px] overflow-auto" tabIndex={0} role="region" aria-label="Window table">
      <table className="w-full min-w-[760px] text-left text-[13px] tabular">
        <caption className="sr-only">Most recent windows, newest first</caption>
        <thead className="sticky top-0 bg-surface text-ink-3">
          <tr className="border-b border-line">
            {["Window", "Ended", "State", "Heart rate", "Skin conductance", "Motion", "Signal quality", "Stress-like pattern"].map((h) => (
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
                <td className="px-2 py-1.5">{x.signal.motion_sd_g == null ? "—" : `${x.signal.motion_sd_g.toFixed(3)} g`}</td>
                <td className="px-2 py-1.5">{x.signal.ppg_quality == null ? "—" : x.signal.ppg_quality.toFixed(2)}</td>
                <td className="px-2 py-1.5">{x.decision.smoothed_alert == null ? "—" : x.decision.smoothed_alert ? <Pill tone="amber" icon={false}>Yes</Pill> : "No"}</td>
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
  const mo: P[] = [];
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
      mo.push([px + 1, null]);
      gapAreas.push([{ xAxis: px, itemStyle: { color: t.surface, borderColor: t.ink3, borderType: "dashed", borderWidth: 1, opacity: 0.9 } }, { xAxis: x }]);
    }
    const cls = classify(w);
    const valid = w.window.inference.state === "valid";
    hr.push([x, valid ? w.window.features.hr_mean_bpm : null]);
    eda.push([x, w.window.signal.eda_mean_us]);
    mo.push([x, w.window.signal.motion_sd_g]);
    if (cls === "withheld") withheldAreas.push([{ xAxis: x - 2500 }, { xAxis: x + 2500 }]);
    if (cls === "pattern") patternAreas.push([{ xAxis: x - 2500 }, { xAxis: x + 2500 }]);
    prev = w;
  }
  const fmt = (v: number) => new Date(v).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: timeFormat === "12h" });
  const axisCommon = {
    type: "time" as const,
    axisLine: { show: false },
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
    nameTextStyle: { color: t.ink2, fontFamily: t.font, fontSize: 11.5, align: "left" as const },
    splitNumber: 3,
    axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11 },
    splitLine: { lineStyle: { color: t.grid } },
  });
  const grids = [
    { left: 48, right: 16, top: 28, height: 104 },
    { left: 48, right: 16, top: 170, height: 96 },
    { left: 48, right: 16, top: 304, height: 92 },
  ];
  const marks = (extra: unknown[] = []) => ({ silent: true, data: [...withheldAreas, ...gapAreas, ...extra], itemStyle: { color: t.quiet, opacity: 0.12 } });
  const line = (name: string, data: P[], color: string, _soft: string, i: number) => ({
    name,
    type: "line",
    xAxisIndex: i,
    yAxisIndex: i,
    data,
    showSymbol: false,
    connectNulls: false,
    smooth: 0.2,
    lineStyle: { width: 2, color },
    itemStyle: { color },
    areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: alpha(color, 0.16) }, { offset: 1, color: alpha(color, 0) }] } },
    emphasis: { disabled: true },
    markArea: marks(),
  });
  const patternSeries = (i: number) => ({ type: "line", xAxisIndex: i, yAxisIndex: i, data: [], markArea: { silent: true, data: patternAreas, itemStyle: { color: t.sand, opacity: 0.18 } } });
  return {
    textStyle: { fontFamily: t.font },
    grid: grids,
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: t.ink3, type: "dashed" } },
    tooltip: {
      trigger: "axis",
      backgroundColor: t.surface,
      borderColor: t.line,
      textStyle: { color: t.ink, fontFamily: t.font, fontSize: 12 },
      valueFormatter: (val: unknown) => (typeof val === "number" ? val.toFixed(val < 1 ? 3 : 1) : "—"),
    },
    xAxis: [0, 1, 2].map((i) => ({ ...axisCommon, gridIndex: i, axisLabel: { ...axisCommon.axisLabel, show: i === 2 } })),
    yAxis: [
      { ...yCommon("Heart rate, bpm"), gridIndex: 0 },
      { ...yCommon("Skin conductance, µS"), gridIndex: 1 },
      { ...yCommon("Motion, g"), gridIndex: 2, min: 0 },
    ],
    series: [line("Heart rate (bpm)", hr, t.hr, t.hrSoft, 0), line("Skin conductance (µS)", eda, t.eda, t.edaSoft, 1), line("Motion (g)", mo, t.motion, t.motionSoft, 2), patternSeries(0), patternSeries(1), patternSeries(2)],
  };
}

/** Hex colour with an alpha channel, for chart fills. */
function alpha(hex: string, a: number): string {
  const h = hex.replace("#", "").trim();
  if (h.length !== 6) return hex;
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}
