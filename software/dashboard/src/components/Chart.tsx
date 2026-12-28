import { useEffect, useRef } from "react";
import * as echarts from "echarts/core";
import { BarChart, LineChart, ScatterChart } from "echarts/charts";
import { DataZoomComponent, GridComponent, MarkAreaComponent, MarkLineComponent, TooltipComponent, AxisPointerComponent } from "echarts/components";
import { SVGRenderer } from "echarts/renderers";
import type { EChartsCoreOption } from "echarts/core";
import { useApp } from "../state/context";

echarts.use([LineChart, BarChart, ScatterChart, GridComponent, TooltipComponent, MarkAreaComponent, MarkLineComponent, DataZoomComponent, AxisPointerComponent, SVGRenderer]);

/** Reads design tokens so charts follow the active theme. */
export function chartTokens() {
  const cs = getComputedStyle(document.documentElement);
  const v = (n: string) => cs.getPropertyValue(n).trim();
  return { brand: v("--brand"), brandDeep: v("--brand-deep"), motion: v("--m-motion"), motionSoft: v("--m-motion-soft"), sand: v("--m-sand"), sandSoft: v("--m-sand-soft"), serif: v("--font-serif") || "Newsreader Variable, serif", hr: v("--m-hr"), hrSoft: v("--m-hr-soft"), hrv: v("--m-hrv"), hrvSoft: v("--m-hrv-soft"), eda: v("--m-eda"), edaSoft: v("--m-eda-soft"), paper: v("--paper"), surface2: v("--surface-2"), lineStrong: v("--line-strong"), ink: v("--ink"), ink2: v("--ink-2"), ink3: v("--ink-3"), line: v("--line"), grid: v("--chart-grid"), teal: v("--teal"), tealInk: v("--teal-ink"), amber: v("--amber"), amberSoft: v("--amber-soft"), red: v("--red"), quiet: v("--quiet"), quietSoft: v("--quiet-soft"), surface: v("--surface"), font: v("--font-sans") || "Geist Variable, sans-serif" };
}
export type ChartTokens = ReturnType<typeof chartTokens>;

/**
 * Thin ECharts wrapper (SVG renderer, tree-shaken). The option is rebuilt from tokens whenever
 * the theme changes. Charts are decorative to assistive tech; every chart has a text alternative
 * rendered next to it by the caller.
 */
export function EChart({ build, height, className, ariaHidden = true, onReady }: { build: (t: ChartTokens) => EChartsCoreOption; height: number; className?: string; ariaHidden?: boolean; onReady?: (chart: echarts.ECharts) => void }) {
  const el = useRef<HTMLDivElement>(null);
  const inst = useRef<echarts.ECharts | null>(null);
  const { resolvedTheme, prefs } = useApp();
  useEffect(() => {
    if (!el.current) return;
    inst.current = echarts.init(el.current, undefined, { renderer: "svg" });
    onReady?.(inst.current);
    const ro = new ResizeObserver(() => inst.current?.resize());
    ro.observe(el.current);
    return () => {
      ro.disconnect();
      inst.current?.dispose();
      inst.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    const reduced = prefs.motion === "reduced" || matchMedia("(prefers-reduced-motion: reduce)").matches;
    const opt = build(chartTokens());
    inst.current?.setOption({ animation: !reduced, animationDuration: 300, animationDurationUpdate: 250, ...opt }, { notMerge: true, lazyUpdate: true });
  }, [build, resolvedTheme, prefs.motion]);
  return <div ref={el} className={className} style={{ height }} aria-hidden={ariaHidden} />;
}
