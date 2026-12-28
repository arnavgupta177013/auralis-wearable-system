import { useCallback, useMemo } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { EChart, type ChartTokens } from "../Chart";
import type { DaySummary, Instrument, QuestionnaireResult } from "../../data/cohort/model";
import { INSTRUMENTS } from "../../data/cohort/instruments";
import { cx } from "../ui";

const shortDate = (ms: number) => new Date(ms).toLocaleDateString(undefined, { day: "numeric", month: "short" });

/* ---------------------------- questionnaire scores ---------------------------- */

const BAND_ALPHA = [0.0, 0.08, 0.15, 0.24];

export function ScoreChart({ results, instrument, height = 240 }: { results: QuestionnaireResult[]; instrument: Instrument; height?: number }) {
  const meta = INSTRUMENTS[instrument];
  const rows = useMemo(() => results.filter((r) => r.instrument === instrument), [results, instrument]);
  const build = useCallback(
    (t: ChartTokens): EChartsCoreOption => ({
      textStyle: { fontFamily: t.font },
      grid: { left: 40, right: 112, top: 16, bottom: 30 },
      xAxis: { type: "time", axisLine: { lineStyle: { color: t.line } }, axisTick: { show: false }, axisLabel: { color: t.ink3, fontSize: 11, formatter: (v: number) => shortDate(v), hideOverlap: true }, splitLine: { show: false } },
      yAxis: { type: "value", min: 0, max: meta.max, splitNumber: 4, axisLabel: { color: t.ink3, fontSize: 11 }, splitLine: { lineStyle: { color: t.grid } } },
      tooltip: {
        trigger: "item",
        backgroundColor: t.surface,
        borderColor: t.line,
        textStyle: { color: t.ink, fontSize: 12 },
        formatter: (p: { data: [number, number, string] }) => {
          const band = meta.bands.find((b) => p.data[1] >= b.from && p.data[1] <= b.to);
          return `<b>${meta.name} ${p.data[1]}</b> of ${meta.max}<br/>${band?.label ?? ""} range<br/><span style="color:${t.ink3}">${new Date(p.data[0]).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}, ${p.data[2]}</span>`;
        },
      },
      series: [
        {
          type: "line",
          data: rows.map((r) => [r.at, r.score, r.administeredBy === "self" ? "self-report" : "clinician-rated"]),
          symbol: "circle",
          symbolSize: 8,
          lineStyle: { color: t.ink2, width: 2 },
          itemStyle: { color: t.surface, borderColor: t.ink, borderWidth: 2 },
          markArea: {
            silent: true,
            data: meta.bands.map((b, i) => [
              { yAxis: b.from, itemStyle: { color: t.amber, opacity: BAND_ALPHA[i] ?? 0.24 }, label: { show: true, position: "right", formatter: b.label, color: t.ink3, fontSize: 11, distance: 8 } },
              { yAxis: i === meta.bands.length - 1 ? meta.max : b.to + 1 },
            ]),
          },
        },
      ],
    }),
    [rows, meta],
  );
  if (!rows.length) return <p className="py-10 text-center text-[13.5px] text-ink-3">No {meta.name} results yet.</p>;
  return <EChart build={build} height={height} />;
}

/* ------------------------------- daily summaries ------------------------------- */

export function DailyBars({ days, goalHours, height = 170, onPick }: { days: DaySummary[]; goalHours?: number; height?: number; onPick?: (d: DaySummary) => void }) {
  const build = useCallback(
    (t: ChartTokens): EChartsCoreOption => ({
      textStyle: { fontFamily: t.font },
      grid: [
        { left: 40, right: 12, top: 20, height: height * 0.5 },
        { left: 40, right: 12, top: 20 + height * 0.5 + 40, height: height * 0.22 },
      ],
      xAxis: [
        { type: "category", gridIndex: 0, data: days.map((d) => d.date), axisLabel: { show: false }, axisTick: { show: false }, axisLine: { lineStyle: { color: t.line } } },
        { type: "category", gridIndex: 1, data: days.map((d) => d.date), axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: t.ink3, fontSize: 10.5, formatter: (v: string) => shortDate(Date.parse(v + "T00:00:00")), hideOverlap: true, interval: "auto" } },
      ],
      yAxis: [
        { type: "value", gridIndex: 0, name: "Valid data, h", nameTextStyle: { color: t.ink3, fontSize: 11, align: "left" }, splitNumber: 2, axisLabel: { color: t.ink3, fontSize: 10.5 }, splitLine: { lineStyle: { color: t.grid } } },
        { type: "value", gridIndex: 1, name: "Pattern episodes", nameTextStyle: { color: t.ink3, fontSize: 11, align: "left" }, splitNumber: 1, minInterval: 1, axisLabel: { color: t.ink3, fontSize: 10.5 }, splitLine: { show: false } },
      ],
      tooltip: {
        trigger: "axis",
        backgroundColor: t.surface,
        borderColor: t.line,
        textStyle: { color: t.ink, fontSize: 12 },
        formatter: (ps: { dataIndex: number }[]) => {
          const d = days[ps[0]!.dataIndex]!;
          return `<b>${new Date(d.start).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}${d.partial ? " (so far)" : ""}</b><br/>Valid data ${(d.validMinutes / 60).toFixed(1)} h of ${(d.wornMinutes / 60).toFixed(1)} h worn${d.missingMinutes ? `<br/><span style="color:${t.ink3}">${(d.missingMinutes / 60).toFixed(1)} h not received</span>` : ""}<br/>Pattern episodes ${d.episodes}${d.hr ? `<br/>Mean HR ${d.hr.mean.toFixed(0)} bpm, resting ${d.hr.resting.toFixed(0)}` : ""}`;
        },
      },
      series: [
        {
          type: "bar",
          xAxisIndex: 0,
          yAxisIndex: 0,
          barMaxWidth: 16,
          data: days.map((d) => ({ value: +(d.validMinutes / 60).toFixed(2), itemStyle: { color: goalHours && d.validMinutes / 60 >= goalHours ? t.eda : t.edaSoft, borderRadius: [3, 3, 0, 0], borderColor: goalHours && d.validMinutes / 60 < goalHours ? t.eda : undefined, borderWidth: goalHours && d.validMinutes / 60 < goalHours ? 1 : 0 } })),
          ...(goalHours ? { markLine: { silent: true, symbol: "none", data: [{ yAxis: goalHours }], lineStyle: { color: t.ink3, type: "dashed" }, label: { formatter: `goal ${goalHours} h`, color: t.ink3, fontSize: 10, position: "insideEndTop" } } } : {}),
        },
        { type: "bar", xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 16, data: days.map((d) => ({ value: d.episodes, itemStyle: { color: t.amber, borderRadius: [2, 2, 0, 0] } })) },
      ],
    }),
    [days, goalHours, height],
  );
  const onReady = useCallback(
    (chart: { on: (ev: string, cb: (p: { dataIndex: number }) => void) => void }) => {
      if (onPick) chart.on("click", (p) => days[p.dataIndex] && onPick(days[p.dataIndex]!));
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  return <EChart build={build} height={height + 62} onReady={onReady as never} />;
}

/* ------------------------------- calendar heatmap ------------------------------- */

export function CalendarHeat({ days, selected, onPick, className }: { days: DaySummary[]; selected?: string | null; onPick?: (d: DaySummary) => void; className?: string }) {
  const first = days[0];
  if (!first) return null;
  const lead = (new Date(first.start).getDay() + 6) % 7; // Monday first
  const cells: (DaySummary | null)[] = [...new Array(lead).fill(null), ...days];
  const level = (d: DaySummary) => {
    const h = d.validMinutes / 60;
    return h === 0 ? 0 : h < 3 ? 1 : h < 7 ? 2 : h < 11 ? 3 : 4;
  };
  const bg = ["bg-surface-2", "bg-eda/15", "bg-eda/30", "bg-eda/50", "bg-eda"];
  return (
    <div className={className}>
      <div className="grid grid-cols-7 gap-1.5 text-center text-[11px] text-ink-3">
        {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => (
          <div key={d}>{d}</div>
        ))}
      </div>
      <div className="mt-1.5 grid grid-cols-7 gap-1.5" role="group" aria-label="Monitoring calendar">
        {cells.map((d, i) =>
          d ? (
            <button
              key={d.date}
              type="button"
              onClick={() => onPick?.(d)}
              aria-pressed={selected === d.date}
              aria-label={`${new Date(d.start).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}: ${(d.validMinutes / 60).toFixed(1)} hours of valid data, ${d.episodes} pattern episodes`}
              className={cx("relative aspect-square rounded-[6px] text-[11px] tabular transition-shadow", bg[level(d)], level(d) >= 4 ? "text-paper" : level(d) === 3 ? "font-semibold text-ink" : "text-ink-2", selected === d.date && "ring-2 ring-ink ring-offset-2 ring-offset-surface", d.partial && "outline-1 outline-dashed outline-ink-3")}
            >
              {new Date(d.start).getDate()}
              {d.episodes > 0 && <span className="absolute top-1 right-1 size-1.5 rounded-full bg-amber" aria-hidden />}
            </button>
          ) : (
            <span key={`x${i}`} />
          ),
        )}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1 text-[11.5px] text-ink-3">
        <span className="flex items-center gap-1.5">
          Less
          {bg.map((c) => (
            <span key={c} className={cx("inline-block size-3 rounded-[3px]", c)} />
          ))}
          More valid data
        </span>
        <span className="flex items-center gap-1.5">
          <span className="size-1.5 rounded-full bg-amber" /> Pattern episode that day
        </span>
      </div>
    </div>
  );
}

/* ------------------------- cohort coverage (clinic overview) ------------------------- */

export function CohortCoverage({ rows, height = 200 }: { rows: { date: string; full: number; partial: number; low: number; none: number }[]; height?: number }) {
  const build = useCallback(
    (t: ChartTokens): EChartsCoreOption => ({
      textStyle: { fontFamily: t.font },
      grid: { left: 34, right: 10, top: 14, bottom: 26 },
      xAxis: { type: "category", data: rows.map((r) => r.date), axisTick: { show: false }, axisLine: { lineStyle: { color: t.line } }, axisLabel: { color: t.ink3, fontSize: 10.5, formatter: (v: string) => shortDate(Date.parse(v + "T00:00:00")), hideOverlap: true } },
      yAxis: { type: "value", minInterval: 1, splitNumber: 3, axisLabel: { color: t.ink3, fontSize: 10.5 }, splitLine: { lineStyle: { color: t.grid } } },
      tooltip: { trigger: "axis", backgroundColor: t.surface, borderColor: t.line, textStyle: { color: t.ink, fontSize: 12 } },
      series: [
        { name: "8 h or more", type: "bar", stack: "c", data: rows.map((r) => r.full), itemStyle: { color: t.eda }, barMaxWidth: 22 },
        { name: "3 to 8 h", type: "bar", stack: "c", data: rows.map((r) => r.partial), itemStyle: { color: t.eda, opacity: 0.5 } },
        { name: "Under 3 h", type: "bar", stack: "c", data: rows.map((r) => r.low), itemStyle: { color: t.edaSoft } },
        { name: "No data", type: "bar", stack: "c", data: rows.map((r) => r.none), itemStyle: { color: t.surface2, borderColor: t.lineStrong, borderWidth: 1, borderType: "dashed", borderRadius: [3, 3, 0, 0] } },
      ],
    }),
    [rows],
  );
  return <EChart build={build} height={height} />;
}

export function MiniBars({ values, className, tone = "eda" }: { values: (number | null)[]; className?: string; tone?: "eda" | "amber" | "ink" }) {
  const max = Math.max(1, ...values.map((v) => v ?? 0));
  return (
    <div className={cx("flex h-8 items-end gap-[3px]", className)} aria-hidden>
      {values.map((v, i) => (
        <span key={i} className={cx("min-w-[3px] flex-1 rounded-t-[2px]", v === null ? "h-[2px] bg-line-strong" : tone === "amber" ? "bg-amber" : tone === "ink" ? "bg-ink/70" : "bg-eda")} style={v === null ? undefined : { height: `${Math.max(6, (v / max) * 100)}%` }} />
      ))}
    </div>
  );
}
