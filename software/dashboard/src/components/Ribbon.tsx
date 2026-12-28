import { useId, useMemo } from "react";
import type { WindowRow } from "../state/stream";
import { classify, type WindowClass } from "../domain/view";
import { cx } from "./ui";

/**
 * The window ribbon: one mark per 5 s stride, each summarising a 30 s Model D window.
 * Height encodes the uncalibrated logit relative to the fixed threshold (dashed line);
 * colour plus pattern encodes state, so it never relies on colour alone.
 * Missing sequence numbers are drawn as empty slots: gaps are never filled.
 */
export function Ribbon({ windows, slots = 120, height = 72, className, stale, label = "Recent windows" }: { windows: WindowRow[]; slots?: number; height?: number; className?: string; stale?: boolean; label?: string }) {
  const uid = useId().replace(/:/g, "");
  const { cells, counts, threshold } = useMemo(() => build(windows, slots), [windows, slots]);
  const w = 1000;
  const slotW = w / slots;
  const barW = Math.max(1.5, slotW * 0.62);
  const y = (v: number) => height - 6 - v * (height - 12);
  const thY = y(threshold);
  const summary = `${label}: ${counts.observed} windows received, ${counts.no_pattern + counts.window_positive} valid without a stress-like pattern, ${counts.pattern} with a stress-like pattern, ${counts.withheld} withheld, ${counts.not_ready} not ready, ${counts.missing} missing.`;

  return (
    <figure className={cx("m-0", className)}>
      <svg viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" className={cx("block h-auto w-full", stale && "opacity-50 grayscale")} style={{ height }} role="img" aria-label={summary}>
        <defs>
          <pattern id={`h${uid}`} width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="5" height="5" fill="var(--quiet-soft)" />
            <line x1="0" y1="0" x2="0" y2="5" stroke="var(--quiet)" strokeWidth="1.6" />
          </pattern>
        </defs>
        <line x1="0" x2={w} y1={height - 5} y2={height - 5} stroke="var(--line-strong)" strokeWidth="1" strokeDasharray="2 4" vectorEffect="non-scaling-stroke" />
        <line x1="0" x2={w} y1={thY} y2={thY} stroke="var(--ink-3)" strokeOpacity="0.55" strokeWidth="1" strokeDasharray="5 4" vectorEffect="non-scaling-stroke" />
        {cells.map((c, i) => {
          if (!c) return null;
          const x = i * slotW + (slotW - barW) / 2;
          const isNew = i === cells.length - 1;
          if (c.cls === "not_ready") return <rect key={c.key} x={x} y={height - 12} width={barW} height={6} rx={1} fill="var(--quiet)" opacity={0.45} />;
          if (c.cls === "withheld") return <rect key={c.key} x={x} y={height * 0.42} width={barW} height={height * 0.58 - 5} rx={1} fill={`url(#h${uid})`} />;
          const top = y(c.v);
          const fill = c.cls === "pattern" ? "var(--amber)" : c.cls === "window_positive" ? "var(--teal-ink)" : "var(--teal)";
          return <rect key={c.key} className={isNew ? "ribbon-new" : undefined} x={x} y={top} width={barW} height={Math.max(3, height - 5 - top)} rx={1} fill={fill} opacity={c.cls === "no_pattern" ? 0.78 : 1} />;
        })}
      </svg>
    </figure>
  );
}

export function RibbonLegend({ className }: { className?: string }) {
  const item = (swatch: string, text: string) => (
    <li className="flex items-center gap-2">
      <span className={cx("inline-block h-3 w-2.5 rounded-[2px]", swatch)} aria-hidden />
      {text}
    </li>
  );
  return (
    <ul className={cx("flex flex-wrap gap-x-5 gap-y-1.5 text-[12.5px] text-ink-3", className)}>
      {item("bg-teal opacity-80", "Valid, no stress-like pattern")}
      {item("bg-amber", "Stress-like pattern (4 of 5 windows)")}
      {item("hatch bg-quiet-soft border border-quiet/40", "Withheld")}
      {item("bg-quiet/45 h-1.5", "Not ready")}
      <li className="flex items-center gap-2">
        <span className="inline-block w-4 border-t border-dashed border-ink-3" aria-hidden />
        Model threshold
      </li>
      <li className="flex items-center gap-2">
        <span className="inline-block w-4 border-t border-dotted border-line-strong" aria-hidden />
        Empty slot = missing window
      </li>
    </ul>
  );
}

type Cell = { key: string; cls: WindowClass; v: number } | null;

function norm(logit: number | null): number {
  if (logit === null) return 0.1;
  return Math.max(0.08, Math.min(1, (logit + 3) / 6));
}

function build(windows: WindowRow[], slots: number) {
  const counts = { observed: 0, pattern: 0, window_positive: 0, no_pattern: 0, withheld: 0, not_ready: 0, missing: 0 };
  const cells: Cell[] = new Array(slots).fill(null);
  const threshold = norm(windows[windows.length - 1]?.window.score.threshold ?? 0.064);
  const last = windows[windows.length - 1];
  if (!last) return { cells, counts, threshold };
  const maxSeq = last.seq;
  const minSeq = maxSeq - slots + 1;
  const bySeq = new Map<number, WindowRow>();
  for (const w of windows) if (w.seq >= minSeq) bySeq.set(w.seq, w);
  const firstSeq = Math.max(minSeq, windows.find((w) => w.seq >= minSeq)?.seq ?? minSeq);
  for (let seq = minSeq; seq <= maxSeq; seq++) {
    const w = bySeq.get(seq);
    const i = seq - minSeq;
    if (!w) {
      if (seq >= firstSeq) counts.missing += 1;
      continue;
    }
    const cls = classify(w);
    counts.observed += 1;
    counts[cls] += 1;
    cells[i] = { key: w.key, cls, v: norm(w.window.score.logit) };
  }
  return { cells, counts, threshold };
}
