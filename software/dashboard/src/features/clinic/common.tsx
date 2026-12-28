import { useState } from "react";
import { Activity, AlertTriangle, ClipboardList, HeartPulse, WifiOff } from "lucide-react";
import type { CohortStore, MonitoringStatus, Range, RangeKey } from "../../data/cohort/store";
import { rangeFor } from "../../data/cohort/store";
import { METRICS, type Alert, type AlertKind, type Metric, type Patient } from "../../data/cohort/model";
import { addDays, isoDate, localDay } from "../../data/cohort/generate";
import { Pill, Segmented, cx } from "../../components/ui";
import type { Tone } from "../../domain/codes";

export const STATUS_META: Record<MonitoringStatus, { label: string; tone: Tone; detail: string }> = {
  live: { label: "Live", tone: "teal", detail: "Streaming through the gateway now" },
  monitoring: { label: "Monitoring", tone: "teal", detail: "Data received in the last 2 hours" },
  recent: { label: "Not worn now", tone: "quiet", detail: "Wearable connected, but no readings in the last 2 hours" },
  offline: { label: "Offline", tone: "red", detail: "No data beyond the offline threshold" },
  baseline_pending: { label: "Baseline pending", tone: "amber", detail: "Fewer than 7 days of data; baseline not yet established" },
};

export const ALERT_KIND: Record<AlertKind, { label: string; icon: typeof Activity }> = {
  pattern: { label: "Unusual pattern", icon: Activity },
  physiological_change: { label: "Physiological change", icon: HeartPulse },
  disconnection: { label: "Device offline", icon: WifiOff },
  missing_data: { label: "Missing data", icon: AlertTriangle },
  questionnaire: { label: "Questionnaire", icon: ClipboardList },
};

const AVATAR_TINTS = ["bg-hr-soft text-hr", "bg-hrv-soft text-hrv", "bg-eda-soft text-eda", "bg-sand-soft text-sand"];

export function Avatar({ patient, size = "md" }: { patient: Patient; size?: "sm" | "md" | "lg" }) {
  const n = Number(patient.id.slice(-3));
  return (
    <span className={cx("grid shrink-0 place-items-center rounded-full font-semibold tracking-tight", AVATAR_TINTS[n % 4], size === "sm" ? "size-8 text-[11.5px]" : size === "lg" ? "size-16 text-[20px]" : "size-10 text-[13px]")} aria-hidden>
      {patient.initials}
    </span>
  );
}

export function StatusPill({ status }: { status: MonitoringStatus }) {
  const m = STATUS_META[status];
  return (
    <Pill tone={m.tone} live={status === "live" || status === "monitoring"} icon={status !== "live" && status !== "monitoring"}>
      {m.label}
    </Pill>
  );
}

export function ago(ms: number | null, now: number): string {
  if (ms === null) return "—";
  const s = Math.max(0, (now - ms) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function when(ms: number, timeFormat: "24h" | "12h" = "24h"): string {
  const d = new Date(ms);
  const today = localDay(Date.now());
  const day = localDay(ms);
  const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: timeFormat === "12h" });
  if (day === today) return `Today, ${time}`;
  if (day === addDays(today, -1)) return `Yesterday, ${time}`;
  return `${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}, ${time}`;
}

/** A value with its difference from the participant's baseline. */
export function DeltaValue({ metric, value, baseline, sd, flagged, size = "md", label, stale, sim = true }: { metric: Metric; value: number | null; baseline: number; sd: number; flagged?: boolean; size?: "md" | "lg"; label?: boolean; stale?: boolean; sim?: boolean }) {
  const meta = METRICS[metric];
  const head = label ? <span className="mb-0.5 flex items-center gap-1 text-[11.5px] text-ink-3">{meta.short}{meta.simulated && <SimTag />}</span> : null;
  if (value === null || !Number.isFinite(value)) return <span className="inline-flex flex-col">{head}<span className="text-ink-3">—</span></span>;
  const d = value - baseline;
  const z = sd > 0 ? d / sd : 0;
  const away = Math.abs(z) >= 1.5;
  const zero = Math.abs(d) < 0.5 * 10 ** -meta.digits;
  return (
    <span className="inline-flex flex-col" title={stale ? "Older reading: the wearable has not sent data recently" : undefined}>
      {head}
      <span className="inline-flex items-baseline gap-1 tabular">
        <span className={cx("font-semibold", stale ? "text-ink-3" : "text-ink", size === "lg" ? "text-[26px] tracking-[-0.03em]" : "text-[15px]")}>{value.toFixed(meta.digits)}</span>
        <span className="text-[12px] text-ink-3">{meta.unit}</span>
        {meta.simulated && !label && sim && <SimTag className="self-center" />}
        {flagged && <AlertTriangle className="ml-0.5 size-3.5 self-center text-red" aria-label="Open alert on this measure" />}
      </span>
      {Number.isFinite(baseline) && (
        <span className={cx("text-[11.5px] tabular", away && !stale ? "text-amber" : "text-ink-3")}>
          {stale ? "older reading" : zero ? "at baseline" : `${d >= 0 ? "+" : "−"}${Math.abs(d).toFixed(meta.digits)} vs baseline`}
        </span>
      )}
    </span>
  );
}

export function SimTag({ className }: { className?: string }) {
  return <span className={cx("rounded-[4px] border border-dashed border-hrv/60 px-1 text-[10.5px] font-medium text-hrv", className)} title="Simulated: the P4 firmware does not measure HRV">sim</span>;
}

/** Date-range control: presets plus custom dates. */
export function RangeControl({ range, onChange, now, presets = ["24h", "7d", "30d", "90d"] }: { range: Range; onChange: (r: Range) => void; now: number; presets?: Exclude<RangeKey, "custom">[] }) {
  const [custom, setCustom] = useState(range.key === "custom");
  const minDate = isoDate(addDays(localDay(now), -89));
  const maxDate = isoDate(now);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Segmented
        label="Date range"
        value={custom ? "custom" : range.key}
        onChange={(v) => {
          if (v === "custom") {
            setCustom(true);
            return;
          }
          setCustom(false);
          onChange(rangeFor(v as Exclude<RangeKey, "custom">, now));
        }}
        options={[...presets.map((p) => ({ value: p, label: p === "24h" ? "24 h" : p.replace("d", " days") })), { value: "custom", label: "Custom" }]}
      />
      {custom && (
        <div className="flex items-center gap-1.5 text-[13px]">
          <label className="sr-only" htmlFor="rc-from">
            From
          </label>
          <input id="rc-from" type="date" min={minDate} max={maxDate} value={isoDate(range.from)} onChange={(e) => e.target.value && onChange({ key: "custom", from: Date.parse(e.target.value + "T00:00:00"), to: Math.max(range.to, Date.parse(e.target.value + "T00:00:00") + 86400_000) })} className="h-9 rounded-[var(--radius-sm)] border border-line-strong bg-surface px-2 text-[13px] text-ink" />
          <span className="text-ink-3">to</span>
          <label className="sr-only" htmlFor="rc-to">
            To
          </label>
          <input id="rc-to" type="date" min={minDate} max={maxDate} value={isoDate(range.to - 1)} onChange={(e) => e.target.value && onChange({ key: "custom", from: Math.min(range.from, Date.parse(e.target.value + "T00:00:00")), to: Math.min(now, addDays(Date.parse(e.target.value + "T00:00:00"), 1)) })} className="h-9 rounded-[var(--radius-sm)] border border-line-strong bg-surface px-2 text-[13px] text-ink" />
        </div>
      )}
    </div>
  );
}

export function openAlerts(store: CohortStore, pid: string): Alert[] {
  return store.alerts(pid).filter((a) => a.status === "new");
}

export function flaggedMetrics(store: CohortStore, pid: string): Set<Metric> {
  return new Set(openAlerts(store, pid).flatMap((a) => (a.kind === "physiological_change" && a.metric ? [a.metric] : [])));
}

export function last7(store: CohortStore, pid: string) {
  return store.get(pid).days.slice(-7);
}

export function Section({ title, sub, aside, children, className, id }: { title: string; sub?: string; aside?: React.ReactNode; children: React.ReactNode; className?: string; id?: string }) {
  return (
    <section aria-labelledby={id} className={cx("card rounded-[var(--radius-md)]", className)}>
      <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 px-5 pt-5 pb-3 sm:flex-nowrap sm:px-6">
        <div className="min-w-0 flex-1 basis-[14rem]">
          <h2 id={id} className="font-serif text-[20px] leading-tight font-normal tracking-[-0.01em] text-ink">
            {title}
          </h2>
          {sub && <p className="mt-0.5 text-[13px] leading-5 text-ink-3">{sub}</p>}
        </div>
        {aside && <div className="flex shrink-0 flex-wrap items-center gap-2">{aside}</div>}
      </header>
      {children}
    </section>
  );
}
