import { useMemo } from "react";
import { cx } from "./ui";

/** Minimal trend line; nulls break the line (gaps are never bridged). Decorative: values are stated in text nearby. */
export function Sparkline({ values, className, tone = "teal", stale }: { values: (number | null)[]; className?: string; tone?: "teal" | "ink" | "current"; stale?: boolean }) {
  const { d, last } = useMemo(() => {
    const nums = values.filter((v): v is number => v !== null && Number.isFinite(v));
    if (nums.length < 2) return { d: "", last: null as null | [number, number] };
    const min = Math.min(...nums);
    const max = Math.max(...nums);
    const span = max - min || 1;
    const n = values.length;
    let path = "";
    let pen = false;
    let lastPt: [number, number] | null = null;
    values.forEach((v, i) => {
      if (v === null || !Number.isFinite(v)) {
        pen = false;
        return;
      }
      const x = (i / (n - 1)) * 100;
      const y = 28 - ((v - min) / span) * 24;
      path += `${pen ? "L" : "M"}${x.toFixed(2)} ${y.toFixed(2)} `;
      pen = true;
      lastPt = [x, y];
    });
    return { d: path, last: lastPt };
  }, [values]);
  if (!d) return <div className={cx("h-8", className)} aria-hidden />;
  const color = tone === "teal" ? "var(--teal)" : tone === "current" ? "currentColor" : "var(--ink-2)";
  return (
    <svg viewBox="0 0 100 32" preserveAspectRatio="none" className={cx("block h-8 w-full overflow-visible", stale && "opacity-40", className)} aria-hidden>
      <path d={d} fill="none" stroke={color} strokeWidth="1.6" vectorEffect="non-scaling-stroke" strokeLinejoin="round" strokeLinecap="round" />
      {last && <circle cx={last[0]} cy={last[1]} r="2.2" fill={color} vectorEffect="non-scaling-stroke" />}
    </svg>
  );
}
