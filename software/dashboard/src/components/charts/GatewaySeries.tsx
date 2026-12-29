import { useCallback } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { EChart, type ChartTokens } from "../Chart";

export type GatewayMetric = "hr" | "eda" | "motion";

const META: Record<GatewayMetric, { name: string; unit: string; digits: number; color: (t: ChartTokens) => string }> = {
  hr: { name: "Heart rate", unit: "bpm", digits: 0, color: (t) => t.hr },
  eda: { name: "Skin conductance", unit: "µS", digits: 2, color: (t) => t.eda },
  motion: { name: "Motion", unit: "g", digits: 3, color: (t) => t.motion },
};

/**
 * One measure over a time range from the gateway's stored windows (bucket means; a bucket without a value is a
 * break, never zero), with the gateway's alert episodes shaded and the user's check-ins marked.
 */
export function GatewaySeries({
  metric,
  data,
  from,
  to,
  patterns = [],
  checkins = [],
  height = 200,
  timeFormat,
  dayAxis = false,
}: {
  metric: GatewayMetric;
  data: [number, number | null][];
  from: number;
  to: number;
  patterns?: { start: number; end: number }[];
  checkins?: number[];
  height?: number;
  timeFormat: "24h" | "12h";
  /** Label the axis by day (week and month views) instead of by time of day. */
  dayAxis?: boolean;
}) {
  const build = useCallback((t: ChartTokens): EChartsCoreOption => {
    const m = META[metric];
    const color = m.color(t);
    const fmt = (v: number) =>
      dayAxis ? new Date(v).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : new Date(v).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: timeFormat === "12h" });
    return {
      textStyle: { fontFamily: t.font },
      grid: { left: 48, right: 16, top: 26, bottom: 28 },
      tooltip: {
        trigger: "axis",
        backgroundColor: t.surface,
        borderColor: t.line,
        textStyle: { color: t.ink, fontFamily: t.font, fontSize: 12 },
        valueFormatter: (v: unknown) => (typeof v === "number" ? `${v.toFixed(m.digits)} ${m.unit}` : "—"),
      },
      xAxis: { type: "time", min: from, max: to, axisLine: { show: false }, axisTick: { show: false }, splitLine: { show: false }, axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11, formatter: fmt, hideOverlap: true } },
      yAxis: {
        type: "value",
        scale: true,
        name: `${m.name}, ${m.unit}`,
        nameLocation: "end",
        nameGap: 8,
        nameTextStyle: { color: t.ink2, fontFamily: t.font, fontSize: 11.5, align: "left" },
        splitNumber: 3,
        axisLabel: { color: t.ink3, fontFamily: t.font, fontSize: 11 },
        splitLine: { lineStyle: { color: t.grid } },
      },
      series: [
        {
          name: m.name,
          type: "line",
          data,
          showSymbol: false,
          connectNulls: false,
          lineStyle: { width: 1.6, color },
          itemStyle: { color },
          areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: alpha(color, 0.16) }, { offset: 1, color: alpha(color, 0) }] } },
          emphasis: { disabled: true },
          markArea: { silent: true, data: patterns.map((p) => [{ xAxis: p.start }, { xAxis: Math.max(p.end, p.start + 30_000) }]), itemStyle: { color: t.sand, opacity: 0.22 } },
          markLine: checkins.length
            ? { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: t.hrv, type: "dotted", width: 1.2 }, data: checkins.map((x) => ({ xAxis: x })) }
            : undefined,
        },
      ],
    };
  }, [metric, data, from, to, patterns, checkins, timeFormat, dayAxis]);
  return <EChart build={build} height={height} />;
}

function alpha(hex: string, a: number): string {
  const h = hex.replace("#", "").trim();
  if (h.length !== 6) return hex;
  const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
}
