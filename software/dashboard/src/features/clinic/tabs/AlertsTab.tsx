import { useState } from "react";
import { useCohort } from "../../../data/cohort/hooks";
import { IDENTITIES, useApp } from "../../../state/context";
import { Button, Notice, Segmented, cx } from "../../../components/ui";
import { DEFAULT_THRESHOLDS, type Alert, type Thresholds } from "../../../data/cohort/model";
import { ALERT_KIND, Section, when } from "../common";
import { AlertDetail } from "../AlertDetail";

export function AlertsTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [status, setStatus] = useState<"open" | "all">("open");
  const list = cohort.alerts(pid).filter((a) => (status === "open" ? a.status !== "resolved" : true));
  const [sel, setSel] = useState<string | null>(null);
  const picked: Alert | null = list.find((a) => a.id === sel) ?? list[0] ?? null;
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.25fr)]">
        <Section id="pal" title="Alerts for this participant" aside={<Segmented label="Alert status" value={status} onChange={setStatus} options={[{ value: "open", label: "Open" }, { value: "all", label: "All, 30 days" }]} />}>
          {list.length === 0 ? (
            <p className="px-5 pb-6 text-[13.5px] text-ink-3">No {status === "open" ? "open " : ""}alerts.</p>
          ) : (
            <ul className="divide-y divide-line border-t border-line">
              {list.map((a) => {
                const K = ALERT_KIND[a.kind];
                return (
                  <li key={a.id}>
                    <button type="button" onClick={() => setSel(a.id)} aria-current={picked?.id === a.id} className={cx("flex w-full items-start gap-3 px-5 py-3 text-left hover:bg-surface-2/60", picked?.id === a.id && "bg-surface-2")}>
                      <span className={cx("mt-0.5 grid size-8 shrink-0 place-items-center rounded-full", a.severity === "attention" ? "bg-amber-soft text-amber" : "bg-quiet-soft text-ink-2")}>
                        <K.icon className="size-4" aria-hidden />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block text-[13.5px] font-medium text-ink">{a.title}</span>
                        <span className="block text-[12px] text-ink-3">
                          {K.label}, {when(a.at, prefs.timeFormat)}
                        </span>
                      </span>
                      <StatusTag a={a} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </Section>
        <Section id="pad" title="Alert detail">
          <div className="px-5 pb-5">{picked ? <AlertDetail a={picked} /> : <p className="text-[13.5px] text-ink-3">Select an alert.</p>}</div>
        </Section>
      </div>
      <ThresholdEditor pid={pid} />
    </div>
  );
}

export function StatusTag({ a }: { a: Alert }) {
  return <span className={cx("shrink-0 rounded-full px-2 py-0.5 text-[11.5px] font-medium", a.status === "new" ? "bg-amber-soft text-amber" : a.status === "acknowledged" ? "bg-quiet-soft text-ink-2" : "bg-teal-soft text-teal-ink")}>{a.status === "new" ? "New" : a.status === "acknowledged" ? "Acknowledged" : "Resolved"}</span>;
}

const FIELDS: { key: keyof Thresholds; label: string; unit: string; min: number; max: number; step: number; hint: string }[] = [
  { key: "episodesPerDay", label: "Pattern episodes in one day", unit: "or more", min: 1, max: 8, step: 1, hint: "Raises an unusual-pattern alert." },
  { key: "restingHrRiseBpm", label: "Resting heart rate rise", unit: "bpm above baseline", min: 2, max: 20, step: 1, hint: "7-day average of daily resting HR." },
  { key: "hrvDropPct", label: "HRV drop (simulated)", unit: "% below baseline", min: 5, max: 50, step: 5, hint: "7-day average; preview metric." },
  { key: "offlineHours", label: "Device offline", unit: "hours", min: 1, max: 48, step: 1, hint: "No data reaching the gateway." },
  { key: "minWearHours", label: "Minimum valid data", unit: "hours per day", min: 1, max: 12, step: 1, hint: "Alert after two days below this." },
  { key: "gad7Rise", label: "GAD-7 increase", unit: "points", min: 2, max: 10, step: 1, hint: "Also alerts when a score reaches 10." },
];

function ThresholdEditor({ pid }: { pid: string }) {
  const cohort = useCohort();
  const current = cohort.thresholdsFor(pid);
  const [draft, setDraft] = useState<Thresholds>(current);
  const [saved, setSaved] = useState<number | null>(null);
  const dirty = FIELDS.some((f) => draft[f.key] !== current[f.key]);
  const before = cohort.alerts(pid).length;
  return (
    <Section id="thr" title="Alert thresholds for this participant" sub="Saving recomputes this participant's alerts over the last 30 days. Thresholds are monitoring rules, not clinical limits.">
      <form
        className="px-5 pb-5"
        onSubmit={(e) => {
          e.preventDefault();
          cohort.setThresholds(pid, draft);
          setSaved(cohort.alerts(pid).length - before);
        }}
      >
        <div className="grid grid-cols-[minmax(0,1fr)] gap-x-8 gap-y-4 sm:grid-cols-2 lg:grid-cols-3">
          {FIELDS.map((f) => (
            <label key={f.key} className="block">
              <span className="flex items-baseline justify-between gap-2">
                <span className="text-[13.5px] font-medium text-ink">{f.label}</span>
                <span className="text-[13px] text-ink tabular">
                  {draft[f.key]} <span className="text-ink-3">{f.unit}</span>
                </span>
              </span>
              <input type="range" min={f.min} max={f.max} step={f.step} value={draft[f.key]} onChange={(e) => setDraft({ ...draft, [f.key]: Number(e.target.value) })} className="mt-2 w-full accent-[var(--teal)]" aria-describedby={`h-${f.key}`} />
              <span id={`h-${f.key}`} className="text-[12px] text-ink-3">
                {f.hint} Default {DEFAULT_THRESHOLDS[f.key]}.
              </span>
            </label>
          ))}
        </div>
        <div className="mt-5 flex flex-wrap items-center gap-2">
          <Button type="submit" variant="primary" disabled={!dirty}>
            Save thresholds
          </Button>
          <Button onClick={() => setDraft(DEFAULT_THRESHOLDS)}>Reset to defaults</Button>
          {saved !== null && !dirty && (
            <span className="text-[13px] text-teal-ink" role="status">
              Saved by {IDENTITIES.clinician.name}. {saved === 0 ? "Alert list unchanged." : `${Math.abs(saved)} ${saved > 0 ? "more" : "fewer"} alerts in the last 30 days.`}
            </span>
          )}
        </div>
        {current.offlineHours !== DEFAULT_THRESHOLDS.offlineHours && (
          <div className="mt-3">
            <Notice title="Custom offline rule">This participant's offline alert uses {current.offlineHours} h instead of {DEFAULT_THRESHOLDS.offlineHours} h.</Notice>
          </div>
        )}
      </form>
    </Section>
  );
}
