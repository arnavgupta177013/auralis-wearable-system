import { useCallback, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import type { EChartsCoreOption } from "echarts/core";
import { Clock3, Droplets, HeartPulse, Move, Sparkles } from "lucide-react";
import { useApp } from "../../state/context";
import { useHistoryOrigin } from "../../data/gatewayHistory";
import { EChart, type ChartTokens } from "../../components/Chart";
import { ErrorNotice, KeyValues, Mono, Notice, Panel, PanelHeader, Pill, Skeleton, cx } from "../../components/ui";
import { CoverageBar } from "./Sessions";
import { WITHHELD_REASONS, describe } from "../../domain/codes";
import { clock, date, duration, humanize, share } from "../../lib/format";
import type { RecordingSession, SessionAnalytics, SessionTimeline } from "../../domain/contracts";

/**
 * One stored recording: its windows over time (heart rate, skin conductance, motion), stress-like pattern episodes,
 * coverage, withheld reasons and provenance. Uses list_sessions, get_session, list_session_inferences and
 * get_session_analytics (which needs the analytics consent). Values come from the data source of the build: the
 * gateway in backend mode, the simulator in demo mode; the strip and the origin chip say which.
 */
export function Recording() {
  const { source } = useApp();
  // The gateway lists device_live sessions unless another origin is named. When the records on screen are simulated
  // or synthetic (their provenance origin, or the gateway's transport before any record arrived), the recording of
  // that origin is the one asked for, and labelled as such.
  const origin = useHistoryOrigin();
  const named = source.kind === "http" && origin !== "device_live" ? origin : undefined;
  const list = useQuery({ queryKey: ["sessions", named ?? "device_live"], queryFn: () => source.rest.list_sessions(named ? { origin: named } : {}) });
  const chosen = list.data?.items.find((s) => !s.open) ?? null;
  const id = chosen?.session_id ?? "";
  const session = useQuery({ queryKey: ["session", id], queryFn: () => source.rest.get_session(id), enabled: Boolean(id) });
  const timeline = useQuery({ queryKey: ["timeline", id], queryFn: () => source.rest.list_session_inferences(id), enabled: Boolean(id) });
  const analytics = useQuery({ queryKey: ["analytics", id], queryFn: () => source.rest.get_session_analytics(id), enabled: Boolean(id), retry: false });

  if (list.isLoading || (id && session.isLoading)) return <Skeleton className="h-64" />;
  if (list.error) return <ErrorNotice error={list.error} onRetry={() => list.refetch()} />;
  if (!chosen) return <Notice title="No recording yet">A recording appears here after the wearable has streamed with the storage consent granted.</Notice>;
  if (session.error) return <ErrorNotice error={session.error} onRetry={() => session.refetch()} />;
  const s = session.data;
  if (!s) return null;
  return <RecordingView s={s} timeline={timeline.data ?? null} timelineLoading={timeline.isLoading} analytics={analytics.data ?? null} analyticsError={analytics.error} />;
}

function RecordingView({ s, timeline, timelineLoading, analytics: a, analyticsError }: { s: RecordingSession; timeline: SessionTimeline | null; timelineLoading: boolean; analytics: SessionAnalytics | null; analyticsError: unknown }) {
  const { prefs } = useApp();
  const span = Date.parse(s.last_received_at) - Date.parse(s.first_received_at);
  const stats = useMemo(() => {
    const pts = timeline?.points ?? [];
    const hr = pts.flatMap((p) => (p.hr_bpm === null ? [] : [p.hr_bpm]));
    const eda = pts.flatMap((p) => (p.eda_us === null || p.eda_us < 0.05 ? [] : [p.eda_us]));
    const mo = pts.flatMap((p) => (p.motion_sd_g === null ? [] : [p.motion_sd_g]));
    const mean = (x: number[]) => (x.length ? x.reduce((u, v) => u + v, 0) / x.length : null);
    return { hr: mean(hr), hrMin: hr.length ? Math.min(...hr) : null, hrMax: hr.length ? Math.max(...hr) : null, eda: mean(eda), motionPeak: mo.length ? Math.max(...mo) : null };
  }, [timeline]);

  return (
    <div>
      <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
        <div className="max-w-[64ch]">
          <h1 className="font-serif text-[34px] leading-[1.06] tracking-[-0.015em] text-ink sm:text-[44px]">Recording, {date(s.first_received_at)}</h1>
          <p className="mt-3 text-[15px] leading-6 text-ink-2">
            {clock(s.first_received_at, prefs.timeFormat)} to {clock(s.last_received_at, prefs.timeFormat)}, {duration(span)}. Every stored window of this session, as the wearable decided it.
          </p>
        </div>
        <Pill tone="amber">{s.origin === "simulated" ? "Simulated record set" : humanize(s.origin)}</Pill>
      </div>

      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat tint="bg-hr-soft" ink="text-hr" icon={<HeartPulse className="size-5" aria-hidden />} label="Heart rate, valid windows" value={stats.hr === null ? "—" : Math.round(stats.hr).toString()} unit="bpm" note={stats.hrMin === null ? "No valid windows" : `Range ${Math.round(stats.hrMin)} to ${Math.round(stats.hrMax!)}`} />
        <Stat tint="bg-eda-soft" ink="text-eda" icon={<Droplets className="size-5" aria-hidden />} label="Skin conductance" value={stats.eda === null ? "—" : stats.eda.toFixed(2)} unit="µS" note="Mean of windows with skin contact" />
        <Stat tint="bg-motion-soft" ink="text-motion" icon={<Move className="size-5" aria-hidden />} label="Motion, highest" value={stats.motionPeak === null ? "—" : stats.motionPeak.toFixed(3)} unit="g" note="Spread of acceleration in one window" />
        <Stat tint="bg-sand-soft" ink="text-sand" icon={<Sparkles className="size-5" aria-hidden />} label="Stress-like patterns" value={a ? String(a.alert_episodes.length) : "—"} unit={a && a.alert_episodes.length === 1 ? "episode" : "episodes"} note={a ? `${share(a.positive_fraction_of_valid, 1)} of valid windows` : "Needs the analytics consent"} />
      </div>

      <Panel className="mt-5" aria-labelledby="rec-chart">
        <PanelHeader id="rec-chart" title="Over the recording" sub="Peach shading marks stress-like pattern windows, grey columns withheld windows, dashed boxes missing windows. Drag the handles below the chart to zoom." />
        <div className="px-3 pb-3 sm:px-5">{timelineLoading ? <Skeleton className="h-[460px]" /> : timeline ? <RecordingChart timeline={timeline} timeFormat={prefs.timeFormat} /> : <p className="px-2 py-16 text-center text-[14px] text-ink-3">The windows of this recording could not be read.</p>}</div>
        {timeline && (
          <p className="border-t border-line px-5 py-4 text-[13.5px] leading-6 text-ink-2 sm:px-6">
            <span className="font-medium text-ink">Summary. </span>
            {describeTimeline(timeline, stats.hr)}
          </p>
        )}
      </Panel>

      {analyticsError ? (
        <div className="mt-5">
          <ErrorNotice error={analyticsError} />
          <p className="mt-2 text-[13px] text-ink-3">
            The episode summary needs the analytics consent. The stored windows above do not.{" "}
            <Link to="/app/consent" className="font-medium text-brand hover:underline">
              Open Consent
            </Link>
          </p>
        </div>
      ) : null}

      <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Panel aria-labelledby="rec-episodes">
          <PanelHeader id="rec-episodes" title="Stress-like pattern episodes" sub="Smoothed decisions: 4 of the last 5 windows above the model threshold." />
          <div className="px-5 pb-5 sm:px-6">
            {!a ? (
              <p className="text-[13.5px] text-ink-3">{analyticsError ? "Not available without the analytics consent." : "Loading…"}</p>
            ) : a.alert_episodes.length === 0 ? (
              <p className="text-[13.5px] text-ink-3">No stress-like pattern in this recording.</p>
            ) : (
              <ul className="divide-y divide-line">
                {a.alert_episodes.map((e) => (
                  <li key={e.first_device_seq} className="flex flex-wrap items-center justify-between gap-2 py-3 text-[13.5px] tabular">
                    <span className="flex items-center gap-3 text-ink">
                      <span className="grid size-8 place-items-center rounded-full bg-sand-soft text-sand">
                        <Clock3 className="size-4" aria-hidden />
                      </span>
                      {e.interval.earliest ? clock(e.interval.earliest, prefs.timeFormat) : "Unknown start"} to {clock(e.interval.latest, prefs.timeFormat)}
                    </span>
                    <span className="text-ink-3">
                      {e.windows} windows{e.interrupted_by !== "none" ? `, ended by ${humanize(e.interrupted_by).toLowerCase()}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p className="mt-3 text-[12.5px] leading-5 text-ink-3">An episode is a stretch where the model's output resembles the WESAD laboratory stressor response. It is not a diagnosis.</p>
          </div>
        </Panel>

        <Panel aria-labelledby="rec-cov">
          <PanelHeader id="rec-cov" title="Coverage" sub="Observed windows are valid, withheld or not ready." />
          <div className="px-5 pb-5 sm:px-6">
            <CoverageBar c={s.coverage} showLegend />
            <KeyValues
              className="mt-4"
              rows={[
                ["Expected windows", s.coverage.expected_windows?.toLocaleString() ?? "—"],
                ["Observed windows", s.coverage.windows.observed.toLocaleString()],
                ["Valid share of observed", share(s.coverage.valid_fraction_of_observed)],
                ["Missing windows reported", s.coverage.missing_windows_reported.toLocaleString()],
                ["Time not observed", duration(s.coverage.unobserved_ms)],
                ["Connections", String(s.connections)],
              ]}
            />
          </div>
        </Panel>

        <Panel aria-labelledby="rec-wr">
          <PanelHeader id="rec-wr" title="Why windows were withheld" />
          <div className="px-5 pb-5 sm:px-6">
            {a?.withheld_reasons.length ? (
              <ul className="space-y-3">
                {[...a.withheld_reasons]
                  .sort((x, y) => y.windows - x.windows)
                  .map((r) => {
                    const max = Math.max(...a.withheld_reasons.map((x) => x.windows));
                    return (
                      <li key={r.reason}>
                        <div className="mb-1 flex items-baseline justify-between text-[13.5px]">
                          <span className="text-ink">{describe(WITHHELD_REASONS, r.reason).title}</span>
                          <span className="text-ink-3 tabular">{r.windows}</span>
                        </div>
                        <div className="h-2 rounded-full bg-surface-2">
                          <div className="hatch h-full rounded-full bg-quiet-soft ring-1 ring-quiet/30" style={{ width: `${(r.windows / max) * 100}%` }} />
                        </div>
                      </li>
                    );
                  })}
              </ul>
            ) : (
              <p className="text-[13.5px] text-ink-3">{a ? "No withheld windows recorded." : "—"}</p>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="rec-prov">
          <PanelHeader id="rec-prov" title="Provenance" />
          <div className="px-5 pb-5 sm:px-6">
            <KeyValues
              rows={[
                ["Record origin", humanize(s.origin)],
                ["Session ID", <Mono key="s">{s.session_id}</Mono>],
                ["Hardware line", s.hardware_line],
                ["Firmware", s.firmware_version],
                ["Protocol", s.protocol_version],
                ["Model identity", <Mono key="m">{s.model_identity}</Mono>],
                ["Calibrations", a ? Object.entries(a.calibration_outcomes).map(([k, v]) => `${v} ${k}`).join(", ") || "None" : "—"],
              ]}
            />
          </div>
        </Panel>
      </div>

      {a && a.limitations.length > 0 && (
        <Panel className="mt-5 bg-sand-soft/50" aria-labelledby="rec-lim">
          <PanelHeader id="rec-lim" title="Read this recording with these limitations" />
          <ul className="list-disc space-y-1.5 px-5 pb-5 pl-10 text-[13.5px] leading-6 text-ink-2 sm:px-6 sm:pl-11">
            {a.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </Panel>
      )}
    </div>
  );
}

function Stat({ tint, ink, icon, label, value, unit, note }: { tint: string; ink: string; icon: React.ReactNode; label: string; value: string; unit: string; note: string }) {
  return (
    <section aria-label={label} className={cx("flex min-h-[150px] flex-col justify-between rounded-[22px] p-4 sm:p-5", tint)}>
      <div className="flex items-start justify-between gap-2">
        <h2 className="text-[13.5px] font-medium text-ink">{label}</h2>
        <span className={ink}>{icon}</span>
      </div>
      <div className="mt-3">
        <p className="flex items-baseline gap-1 tabular">
          <span className="figure text-[36px] leading-none text-ink">{value}</span>
          {value !== "—" && <span className="text-[13px] text-ink-2">{unit}</span>}
        </p>
        <p className="mt-1.5 text-[12.5px] leading-4 text-ink-2">{note}</p>
      </div>
    </section>
  );
}

function describeTimeline(t: SessionTimeline, hr: number | null): string {
  const n = t.points.length;
  const valid = t.points.filter((p) => p.state === "valid").length;
  const withheld = t.points.filter((p) => p.state === "withheld").length;
  const pattern = t.points.filter((p) => p.smoothed_alert).length;
  let gaps = 0;
  for (let i = 1; i < n; i++) if (t.points[i]!.seq - t.points[i - 1]!.seq > 1) gaps++;
  return `${n.toLocaleString()} windows stored: ${valid.toLocaleString()} valid, ${withheld} withheld, ${n - valid - withheld} not ready${gaps ? `, with ${gaps} gap${gaps > 1 ? "s" : ""} where windows were not received` : ""}. ${pattern} valid windows were part of a stress-like pattern.${hr === null ? "" : ` Mean heart rate in valid windows was ${Math.round(hr)} bpm.`}`;
}

function RecordingChart({ timeline, timeFormat }: { timeline: SessionTimeline; timeFormat: "24h" | "12h" }) {
  const build = useCallback((t: ChartTokens) => buildOption(t, timeline, timeFormat), [timeline, timeFormat]);
  const [h] = useState(470);
  return <EChart build={build} height={h} />;
}

function buildOption(t: ChartTokens, tl: SessionTimeline, timeFormat: "24h" | "12h"): EChartsCoreOption {
  type P = [number, number | null];
  const hr: P[] = [];
  const eda: P[] = [];
  const mo: P[] = [];
  const withheld: [{ xAxis: number }, { xAxis: number }][] = [];
  const pattern: [{ xAxis: number }, { xAxis: number }][] = [];
  const gaps: [{ xAxis: number; itemStyle: object }, { xAxis: number }][] = [];
  const half = tl.step_ms / 2;
  let prev: SessionTimeline["points"][number] | null = null;
  let runStart: number | null = null;
  let patStart: number | null = null;
  for (const p of tl.points) {
    const x = Date.parse(p.t);
    if (prev && p.seq - prev.seq > 1) {
      const px = Date.parse(prev.t);
      hr.push([px + 1, null]);
      eda.push([px + 1, null]);
      mo.push([px + 1, null]);
      gaps.push([{ xAxis: px, itemStyle: { color: t.surface, borderColor: t.ink3, borderType: "dashed", borderWidth: 1, opacity: 0.9 } }, { xAxis: x }]);
    }
    hr.push([x, p.hr_bpm]);
    eda.push([x, p.eda_us]);
    mo.push([x, p.motion_sd_g]);
    // merge consecutive withheld / pattern windows into one area
    if (p.state === "withheld") runStart ??= x - half;
    else if (runStart !== null) {
      withheld.push([{ xAxis: runStart }, { xAxis: x - half }]);
      runStart = null;
    }
    if (p.smoothed_alert) patStart ??= x - half;
    else if (patStart !== null) {
      pattern.push([{ xAxis: patStart }, { xAxis: x - half }]);
      patStart = null;
    }
    prev = p;
  }
  if (prev && runStart !== null) withheld.push([{ xAxis: runStart }, { xAxis: Date.parse(prev.t) + half }]);
  if (prev && patStart !== null) pattern.push([{ xAxis: patStart }, { xAxis: Date.parse(prev.t) + half }]);
  const fmt = (v: number) => new Date(v).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: timeFormat === "12h" });
  const axisCommon = { type: "time" as const, axisLine: { show: false }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11, formatter: fmt, hideOverlap: true } };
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
    { left: 48, right: 16, top: 28, height: 100 },
    { left: 48, right: 16, top: 160, height: 92 },
    { left: 48, right: 16, top: 286, height: 84 },
  ];
  const line = (name: string, data: P[], color: string, _soft: string, i: number) => ({
    name,
    type: "line",
    xAxisIndex: i,
    yAxisIndex: i,
    data,
    showSymbol: false,
    connectNulls: false,
    sampling: "lttb",
    lineStyle: { width: 1.6, color },
    itemStyle: { color },
    areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: alpha(color, 0.16) }, { offset: 1, color: alpha(color, 0) }] } },
    emphasis: { disabled: true },
    markArea: { silent: true, data: [...withheld, ...gaps], itemStyle: { color: t.quiet, opacity: 0.12 } },
  });
  const pat = (i: number) => ({ type: "line", xAxisIndex: i, yAxisIndex: i, data: [], markArea: { silent: true, data: pattern, itemStyle: { color: t.sand, opacity: 0.2 } } });
  return {
    textStyle: { fontFamily: t.font },
    grid: grids,
    axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: t.ink3, type: "dashed" } },
    tooltip: { trigger: "axis", backgroundColor: t.surface, borderColor: t.line, textStyle: { color: t.ink, fontFamily: t.font, fontSize: 12 }, valueFormatter: (v: unknown) => (typeof v === "number" ? v.toFixed(v < 1 ? 3 : 1) : "—") },
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2] },
      { type: "slider", xAxisIndex: [0, 1, 2], bottom: 8, height: 22, borderColor: t.line, fillerColor: "rgba(79,74,140,0.10)", handleStyle: { color: t.surface, borderColor: t.ink3 }, textStyle: { color: t.ink3, fontSize: 10.5 }, dataBackground: { lineStyle: { color: t.lineStrong }, areaStyle: { color: t.surface2 } } },
    ],
    xAxis: [0, 1, 2].map((i) => ({ ...axisCommon, gridIndex: i, axisLabel: { ...axisCommon.axisLabel, show: i === 2 } })),
    yAxis: [
      { ...yCommon("Heart rate, bpm"), gridIndex: 0 },
      { ...yCommon("Skin conductance, µS"), gridIndex: 1 },
      { ...yCommon("Motion, g"), gridIndex: 2, min: 0 },
    ],
    series: [line("Heart rate (bpm)", hr, t.hr, t.hrSoft, 0), line("Skin conductance (µS)", eda, t.eda, t.edaSoft, 1), line("Motion (g)", mo, t.motion, t.motionSoft, 2), pat(0), pat(1), pat(2)],
  };
}

/** Hex colour with an alpha channel, for chart fills. */
function alpha(hex: string, a: number): string {
  const h = hex.replace("#", "").trim();
  if (h.length !== 6) return hex;
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}
