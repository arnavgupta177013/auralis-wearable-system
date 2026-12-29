import { Link } from "react-router-dom";
import type { ReactNode } from "react";
import { METRICS, type Metric } from "../../data/cohort/model";
import { cx } from "../../components/ui";
import { SimTag } from "../clinic/common";

export const PATIENT_ID = "AUR-007";

/** Plain-language comparison with the person's own usual range (baseline ±1 SD). */
export function comparePlain(value: number | null, mean: number, sd: number): { text: string; tone: "usual" | "higher" | "lower" | "none" } {
  if (value === null || !Number.isFinite(value) || !Number.isFinite(mean)) return { text: "No recent reading", tone: "none" };
  if (value > mean + sd) return { text: "Higher than your usual", tone: "higher" };
  if (value < mean - sd) return { text: "Lower than your usual", tone: "lower" };
  return { text: "Within your usual range", tone: "usual" };
}

const TINT: Record<Metric | "pattern", { bg: string; ink: string }> = {
  hr: { bg: "bg-hr-soft", ink: "text-hr" },
  hrv: { bg: "bg-hrv-soft", ink: "text-hrv" },
  eda: { bg: "bg-eda-soft", ink: "text-eda" },
  pattern: { bg: "bg-sand-soft", ink: "text-sand" },
};

export function MetricTile({ kind, title, value, unit, note, tone, icon, children, to, simTag = true }: { kind: Metric | "pattern"; title: string; value: string; unit?: string; note: string; tone?: "usual" | "higher" | "lower" | "none"; icon: ReactNode; children?: ReactNode; to?: string; /** Backend mode shows no value it would tag as simulated. */ simTag?: boolean }) {
  const t = TINT[kind];
  const body = (
    <div className={cx("relative flex h-full flex-col justify-between overflow-hidden rounded-[20px] p-4 sm:p-5", t.bg)}>
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-center gap-1.5 text-[13.5px] font-medium text-ink">
          {title}
          {simTag && kind !== "pattern" && METRICS[kind].simulated && <SimTag />}
        </div>
        <span className={cx("opacity-80", t.ink)}>{icon}</span>
      </div>
      <div className="mt-3">
        <div className="flex items-baseline gap-1 tabular">
          <span className="font-serif text-[38px] leading-none tracking-[-0.02em] text-ink">{value}</span>
          {unit && <span className="text-[13px] text-ink-2">{unit}</span>}
        </div>
        <div className={cx("mt-1.5 text-[12.5px]", tone === "higher" || tone === "lower" ? "font-medium text-ink" : "text-ink-2")}>{note}</div>
      </div>
      {children && <div className="mt-3">{children}</div>}
    </div>
  );
  return to ? (
    <Link to={to} className="block h-full rounded-[20px] transition-transform hover:-translate-y-0.5 focus-visible:outline-2">
      {body}
    </Link>
  ) : (
    body
  );
}

export function Ring({ value, size = 132, stroke = 10, label }: { value: number; size?: number; stroke?: number; label: string }) {
  const r = (size - stroke) / 2;
  const c = 2 * Math.PI * r;
  const v = Math.max(0, Math.min(1, value));
  return (
    <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} role="img" aria-label={label} className="shrink-0">
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="currentColor" strokeOpacity="0.16" strokeWidth={stroke} />
      <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="currentColor" strokeWidth={stroke} strokeLinecap="round" strokeDasharray={`${c * v} ${c}`} transform={`rotate(-90 ${size / 2} ${size / 2})`} style={{ transition: "stroke-dasharray 700ms cubic-bezier(.2,.8,.2,1)" }} />
    </svg>
  );
}

export function SerifTitle({ children, sub }: { children: ReactNode; sub?: ReactNode }) {
  return (
    <div className="mb-6">
      <h1 className="font-serif text-[34px] leading-[1.08] tracking-[-0.015em] text-ink sm:text-[42px]">{children}</h1>
      {sub && <p className="mt-2 max-w-[60ch] text-[15px] leading-6 text-ink-2">{sub}</p>}
    </div>
  );
}

export function Card({ children, className, title, aside, sub }: { children: ReactNode; className?: string; title?: string; aside?: ReactNode; sub?: string }) {
  return (
    <section className={cx("card rounded-[var(--radius-md)]", className)}>
      {title && (
        <header className="flex flex-wrap items-start justify-between gap-3 px-5 pt-5 pb-3">
          <div className="min-w-0 flex-1 basis-[12rem]">
            <h2 className="font-serif text-[21px] leading-tight tracking-[-0.01em] text-ink">{title}</h2>
            {sub && <p className="mt-1 text-[13px] leading-5 text-ink-3">{sub}</p>}
          </div>
          {aside}
        </header>
      )}
      {children}
    </section>
  );
}
