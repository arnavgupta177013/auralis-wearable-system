import { useCallback, useMemo, useRef } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { EChart, type ChartTokens } from "../Chart";
import { useCohort } from "../../data/cohort/hooks";
import { bucketFor, type Point, type Range } from "../../data/cohort/store";
import { METRICS, type Metric } from "../../data/cohort/model";
import { useApp } from "../../state/context";

export interface Marker {
  t: number;
  end?: number;
  kind: "episode" | "symptom" | "questionnaire" | "disconnect" | "alert";
  label: string;
}

const GAP_TEXT = { withheld: "Withheld (signal quality)", not_worn: "Not worn", no_link: "Not received (link lost)" } as const;

export interface TimeSeriesProps {
  patientId: string;
  range: Range;
  metrics: Metric[];
  mode?: "stacked" | "overlay";
  baseline?: boolean;
  compare?: boolean;
  markers?: Marker[];
  panelHeight?: number;
  zoom?: boolean;
  /** Called with the visible time window when the viewer zooms or pans. */
  onWindow?: (from: number, to: number) => void;
}

/**
 * Linked physiological time series. Stacked: one panel per metric sharing a time axis.
 * Overlay: all metrics on one axis as standard deviations from the personal baseline, for
 * comparing HR, HRV and EDA trends. Gaps are never bridged.
 */
export function TimeSeries({ patientId, range, metrics, mode = "stacked", baseline = true, compare = false, markers = [], panelHeight = 150, zoom = true, onWindow }: TimeSeriesProps) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const pd = cohort.get(patientId);
  const bucket = bucketFor(range);
  const span = range.to - range.from;
  const data = useMemo(() => {
    const cur = Object.fromEntries(metrics.map((m) => [m, cohort.series(patientId, m, range.from, range.to, bucket)])) as Record<Metric, Point[]>;
    const prev = compare ? (Object.fromEntries(metrics.map((m) => [m, cohort.series(patientId, m, range.from - span, range.to - span, bucket)])) as Record<Metric, Point[]>) : null;
    return { cur, prev };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version, patientId, metrics.join(","), range.from, range.to, bucket, compare]);

  const panels = mode === "overlay" ? 1 : metrics.length;
  const sliderH = zoom ? 34 : 0;
  const height = 24 + panels * (panelHeight + 34) + sliderH;
  const b = pd.baseline;

  const build = useCallback(
    (t: ChartTokens): EChartsCoreOption => {
      const color: Record<Metric, string> = { hr: t.hr, hrv: t.hrv, eda: t.eda };
      const soft: Record<Metric, string> = { hr: t.hrSoft, hrv: t.hrvSoft, eda: t.edaSoft };
      const fmtTime = (v: number) => {
        const d = new Date(v);
        const days = span / 86400_000;
        if (days <= 1.5) return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" });
        return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
      };
      const grids = Array.from({ length: panels }, (_, i) => ({ left: 52, right: 18, top: 24 + i * (panelHeight + 34), height: panelHeight }));
      const xAxes = grids.map((_, i) => ({
        type: "time",
        gridIndex: i,
        min: range.from,
        max: range.to,
        axisLine: { lineStyle: { color: t.line } },
        axisTick: { show: false },
        splitLine: { show: true, lineStyle: { color: t.grid, type: "dashed" } },
        axisLabel: { show: i === panels - 1, color: t.ink3, fontSize: 11, fontFamily: t.font, formatter: fmtTime, hideOverlap: true },
        axisPointer: { label: { show: false } },
      }));
      const z = (m: Metric, v: number | null) => (v === null ? null : b[m].sd > 0 ? (v - b[m].mean) / b[m].sd : 0);

      const episodeAreas = markers.filter((mk) => mk.kind === "episode" && mk.end).map((mk) => [{ xAxis: mk.t, itemStyle: { color: t.amber, opacity: 0.16 } }, { xAxis: mk.end }]);
      const disconnectAreas = markers.filter((mk) => mk.kind === "disconnect" && mk.end && (span <= 3 * 86400_000 || mk.end - mk.t >= 3 * 3600_000)).map((mk) => [{ xAxis: mk.t, itemStyle: { color: t.quiet, opacity: 0.12 } }, { xAxis: mk.end }]);
      const pointMarkers = markers.filter((mk) => mk.kind === "symptom" || mk.kind === "questionnaire" || mk.kind === "alert");
      const markLineFor = (first: boolean) => ({
        silent: false,
        symbol: ["none", first ? "circle" : "none"],
        symbolSize: 7,
        animation: false,
        label: { show: false },
        emphasis: { label: { show: true, formatter: (p: { name: string }) => p.name, color: t.ink, backgroundColor: t.surface, borderColor: t.line, borderWidth: 1, padding: [3, 6], fontSize: 11 } },
        data: pointMarkers.map((mk) => ({
          name: mk.label,
          xAxis: mk.t,
          lineStyle: { color: mk.kind === "symptom" ? t.hrv : mk.kind === "alert" ? t.red : t.tealInk, type: "dotted", width: 1.2, opacity: 0.85 },
          itemStyle: { color: mk.kind === "symptom" ? t.hrv : mk.kind === "alert" ? t.red : t.tealInk },
        })),
      });

      const series: unknown[] = [];
      const yAxes: unknown[] = [];
      if (mode === "overlay") {
        yAxes.push({ type: "value", gridIndex: 0, min: -4, max: 4, interval: 2, name: "SD from your baseline", nameTextStyle: { color: t.ink3, fontSize: 11, align: "left" }, axisLabel: { color: t.ink3, fontSize: 11, formatter: (v: number) => (v > 0 ? `+${v}` : `${v}`) }, splitLine: { lineStyle: { color: t.grid } } });
        metrics.forEach((m, i) => {
          series.push({
            name: METRICS[m].short,
            type: "line",
            xAxisIndex: 0,
            yAxisIndex: 0,
            data: data.cur[m].map((p) => [p.t, z(m, p.mean), p.mean]),
            showSymbol: false,
            connectNulls: false,
            smooth: 0.25,
            lineStyle: { width: 2, color: color[m], opacity: METRICS[m].simulated ? 0.85 : 1 },
            itemStyle: { color: color[m] },
            ...(i === 0
              ? {
                  markArea: { silent: true, data: [[{ yAxis: -1, itemStyle: { color: t.quietSoft, opacity: 0.55 } }, { yAxis: 1 }], ...episodeAreas, ...disconnectAreas] },
                  markLine: markLineFor(true),
                }
              : {}),
          });
        });
      } else {
        metrics.forEach((m, i) => {
          const pts = data.cur[m];
          const vals = pts.flatMap((p) => (p.mean === null ? [] : bucket > 5 ? [p.min!, p.max!] : [p.mean]));
          const lo = Math.min(...vals, b[m].mean - b[m].sd * 1.6);
          const hi = Math.max(...vals, b[m].mean + b[m].sd * 1.6);
          const step = niceStep((hi - lo) / 3);
          const meta = METRICS[m];
          yAxes.push({
            type: "value",
            gridIndex: i,
            min: Math.max(0, Math.floor(lo / step) * step),
            max: Math.ceil(hi / step) * step,
            interval: step,
            name: `${meta.label}, ${meta.unit}${meta.simulated ? " (simulated)" : ""}`,
            nameLocation: "end",
            nameGap: 10,
            nameTextStyle: { color: t.ink2, fontSize: 11.5, fontWeight: 500, align: "left", fontFamily: t.font },
            axisLabel: { color: t.ink3, fontSize: 11, fontFamily: t.font },
            splitLine: { lineStyle: { color: t.grid } },
          });
          if (bucket > 5) {
            series.push({ name: `${meta.short} min`, type: "line", xAxisIndex: i, yAxisIndex: i, data: pts.map((p) => [p.t, p.min]), stack: `band-${m}`, symbol: "none", lineStyle: { opacity: 0 }, connectNulls: false, silent: true, tooltip: { show: false } });
            series.push({ name: `${meta.short} range`, type: "line", xAxisIndex: i, yAxisIndex: i, data: pts.map((p) => [p.t, p.mean === null ? null : p.max! - p.min!]), stack: `band-${m}`, symbol: "none", lineStyle: { opacity: 0 }, areaStyle: { color: soft[m], opacity: 0.9 }, connectNulls: false, silent: true, tooltip: { show: false } });
          }
          if (data.prev) {
            series.push({ name: `${meta.short}, previous period`, type: "line", xAxisIndex: i, yAxisIndex: i, data: data.prev[m].map((p) => [p.t + span, p.mean]), showSymbol: false, connectNulls: false, lineStyle: { width: 1.3, color: t.ink3, type: [4, 3], opacity: 0.8 }, itemStyle: { color: t.ink3 }, z: 1 });
          }
          series.push({
            name: meta.short,
            type: "line",
            xAxisIndex: i,
            yAxisIndex: i,
            data: pts.map((p) => [p.t, p.mean, p.min, p.max, p.gap]),
            showSymbol: false,
            connectNulls: false,
            smooth: bucket > 5 ? 0.35 : 0.15,
            lineStyle: { width: 1.9, color: color[m], opacity: meta.simulated ? 0.85 : 1 },
            itemStyle: { color: color[m] },
            z: 3,
            markArea: { silent: true, data: [...(baseline && Number.isFinite(b[m].mean) ? [[{ yAxis: b[m].mean - b[m].sd, itemStyle: { color: t.quietSoft, opacity: 0.6 } }, { yAxis: b[m].mean + b[m].sd }]] : []), ...episodeAreas, ...disconnectAreas] },
            markLine: {
              ...markLineFor(i === 0),
              data: [
                ...(baseline && Number.isFinite(b[m].mean) ? [{ yAxis: b[m].mean, name: "Baseline", lineStyle: { color: t.ink3, type: "dashed", width: 1, opacity: 0.7 }, label: { show: true, position: "insideStartTop", formatter: `your baseline ${b[m].mean.toFixed(meta.digits)}`, color: t.ink3, fontSize: 10.5, backgroundColor: t.surface, padding: [1, 4] } }] : []),
                ...(i === 0 ? markLineFor(true).data : []),
              ],
            },
          });
        });
      }

      return {
        textStyle: { fontFamily: t.font },
        grid: grids,
        xAxis: xAxes,
        yAxis: yAxes,
        axisPointer: { link: [{ xAxisIndex: "all" }], lineStyle: { color: t.ink3, type: "dashed" } },
        tooltip: {
          trigger: "axis",
          confine: true,
          backgroundColor: t.surface,
          borderColor: t.line,
          padding: [8, 10],
          textStyle: { color: t.ink, fontFamily: t.font, fontSize: 12 },
          formatter: (params: { axisValue: number; seriesName: string; data: unknown[] }[]) => {
            const ts = params[0]?.axisValue ?? 0;
            const d = new Date(ts);
            const head = `${d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}, ${d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" })}${bucket > 5 ? ` <span style="color:${t.ink3}">(${bucket >= 60 ? `${bucket / 60} h` : `${bucket} min`} average)</span>` : ""}`;
            const rows: string[] = [];
            for (const m of metrics) {
              const p = params.find((x) => x.seriesName === METRICS[m].short);
              if (!p) continue;
              const meta = METRICS[m];
              const arr = p.data as [number, number | null, number | null, number | null, keyof typeof GAP_TEXT | null] | [number, number | null, number | null];
              const raw = mode === "overlay" ? (arr[2] as number | null) : (arr[1] as number | null);
              const dot = `<span style="display:inline-block;width:8px;height:8px;border-radius:2px;background:${color[m]};margin-right:6px"></span>`;
              if (raw === null || raw === undefined) {
                const pt = data.cur[m].find((x) => x.t === arr[0]);
                rows.push(`${dot}${meta.short} <span style="color:${t.ink3}">${pt?.gap ? GAP_TEXT[pt.gap] : "No data"}</span>`);
                continue;
              }
              const delta = raw - b[m].mean;
              const rng = mode === "stacked" && bucket > 5 && arr[2] != null ? ` <span style="color:${t.ink3}">range ${Number(arr[2]).toFixed(meta.digits)}–${Number(arr[3]).toFixed(meta.digits)}</span>` : "";
              rows.push(`${dot}${meta.short} <b>${raw.toFixed(meta.digits)}</b> ${meta.unit}${rng}<br/><span style="color:${t.ink3};margin-left:14px">${delta >= 0 ? "+" : "−"}${Math.abs(delta).toFixed(meta.digits)} vs baseline${meta.simulated ? ", simulated" : ""}</span>`);
            }
            const ep = markers.find((mk) => mk.kind === "episode" && mk.end && ts >= mk.t && ts <= mk.end);
            if (ep) rows.push(`<span style="color:${t.amber}">● ${ep.label}</span>`);
            return `<div style="min-width:180px"><div style="margin-bottom:6px;font-weight:600">${head}</div>${rows.join('<div style="height:5px"></div>')}</div>`;
          },
        },
        dataZoom: zoom
          ? [
              { type: "inside", xAxisIndex: grids.map((_, i) => i), filterMode: "none", minValueSpan: 30 * 60_000 },
              { type: "slider", xAxisIndex: grids.map((_, i) => i), filterMode: "none", height: 18, bottom: 8, borderColor: t.line, fillerColor: "rgba(120,130,140,0.12)", handleStyle: { color: t.surface, borderColor: t.ink3 }, moveHandleStyle: { color: t.lineStrong }, textStyle: { color: t.ink3, fontSize: 10 }, labelFormatter: (v: number) => fmtTime(v), dataBackground: { lineStyle: { color: t.lineStrong }, areaStyle: { color: t.surface2 } }, brushSelect: false },
            ]
          : [],
        series,
      };
    },
    [data, metrics, mode, baseline, markers, panelHeight, panels, bucket, span, range.from, range.to, zoom, b, prefs.timeFormat],
  );

  const live = useRef({ range, onWindow });
  live.current = { range, onWindow };
  const onReady = useCallback((chart: { on: (ev: string, cb: () => void) => void; getOption: () => unknown }) => {
    chart.on("datazoom", () => {
      const { range: r, onWindow: cb } = live.current;
      if (!cb) return;
      const opt = chart.getOption() as { dataZoom?: { start: number; end: number }[] };
      const dz = opt.dataZoom?.[0];
      if (!dz) return;
      cb(r.from + ((r.to - r.from) * dz.start) / 100, r.from + ((r.to - r.from) * dz.end) / 100);
    });
  }, []);

  return <EChart build={build} height={height} onReady={onReady as never} />;
}

/** Plain-language text alternative for a time-series view. */
function niceStep(raw: number): number {
  if (!(raw > 0)) return 1;
  const p = 10 ** Math.floor(Math.log10(raw));
  const f = raw / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}

export function describeSeries(points: Point[], metric: Metric, baselineMean: number): string {
  const vals = points.filter((p) => p.mean !== null).map((p) => p.mean!);
  const meta = METRICS[metric];
  if (!vals.length) return `No ${meta.label.toLowerCase()} data in this range.`;
  const mean = vals.reduce((a, b) => a + b, 0) / vals.length;
  const diff = mean - baselineMean;
  return `${meta.label} averaged ${mean.toFixed(meta.digits)} ${meta.unit}, ${Math.abs(diff).toFixed(meta.digits)} ${meta.unit} ${diff >= 0 ? "above" : "below"} baseline, ranging ${Math.min(...vals).toFixed(meta.digits)} to ${Math.max(...vals).toFixed(meta.digits)}.${meta.simulated ? " Simulated metric." : ""}`;
}
