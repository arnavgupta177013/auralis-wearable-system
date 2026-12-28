import { useMemo } from "react";
import { useCohort } from "../../../data/cohort/hooks";
import { useApp } from "../../../state/context";
import { Button, cx } from "../../../components/ui";
import { Section, when } from "../common";

export const FEELING_LABEL = { 1: "Very low", 2: "Low", 3: "Okay", 4: "Good", 5: "Very good" } as const;
const MIN = 60_000;

export function SymptomsTab({ pid, onShow }: { pid: string; onShow: (t: number) => void }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const list = cohort.symptoms(pid);
  const eps = cohort.get(pid).episodes;
  const freq = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of list.filter((x) => cohort.now - x.at < 30 * 86400_000)) for (const k of s.symptoms) if (k !== "Felt fine") m.set(k, (m.get(k) ?? 0) + 1);
    return [...m.entries()].sort((a, b) => b[1] - a[1]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list, cohort.version]);
  const max = Math.max(1, ...freq.map((f) => f[1]));
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)]">
      <Section id="sym" title="Patient-reported check-ins" sub="What the participant logged in the patient app, newest first. Linked episodes started up to 1 hour before.">
        {list.length === 0 ? (
          <p className="px-5 pb-5 text-[13.5px] text-ink-3">No check-ins yet.</p>
        ) : (
          <ol className="scrollbar-thin max-h-[640px] divide-y divide-line overflow-y-auto border-t border-line">
            {list.slice(0, 60).map((s) => {
              const ep = eps.find((e) => s.at >= e.start - 15 * MIN && s.at <= e.end + 60 * MIN);
              return (
                <li key={s.id} className="flex items-start gap-3 px-5 py-3">
                  <span className={cx("mt-0.5 grid h-7 min-w-16 place-items-center rounded-full px-2 text-[11.5px] font-medium", s.feeling <= 2 ? "bg-hr-soft text-hr" : s.feeling === 3 ? "bg-sand-soft text-sand" : "bg-eda-soft text-eda")}>{FEELING_LABEL[s.feeling]}</span>
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap gap-1.5">
                      {s.symptoms.map((k) => (
                        <span key={k} className="rounded-full border border-line px-2 py-0.5 text-[12.5px] text-ink">
                          {k}
                        </span>
                      ))}
                      {s.intensity > 0 && <span className="text-[12.5px] text-ink-3 tabular">intensity {s.intensity}/10</span>}
                    </div>
                    {s.note && <p className="mt-1 text-[13px] text-ink-2">“{s.note}”</p>}
                    <div className="mt-1 flex flex-wrap items-center gap-x-3 text-[12px] text-ink-3">
                      <span className="tabular">{when(s.at, prefs.timeFormat)}</span>
                      {s.id.startsWith("sym-new") && <span className="text-teal-ink">Logged this session</span>}
                      {ep && <span className="text-amber">Near a pattern episode ({ep.durationMin} min)</span>}
                    </div>
                  </div>
                  <Button size="sm" variant="ghost" onClick={() => onShow(s.at)}>
                    Show on chart
                  </Button>
                </li>
              );
            })}
          </ol>
        )}
      </Section>
      <Section id="freq" title="Most reported, 30 days">
        <ul className="space-y-2.5 px-5 pb-5">
          {freq.length === 0 && <li className="text-[13.5px] text-ink-3">No symptoms reported.</li>}
          {freq.map(([k, n]) => (
            <li key={k}>
              <div className="mb-1 flex justify-between text-[13.5px]">
                <span className="text-ink">{k}</span>
                <span className="text-ink-3 tabular">{n}</span>
              </div>
              <div className="h-2 rounded-full bg-surface-2">
                <div className="h-full rounded-full bg-hrv" style={{ width: `${(n / max) * 100}%` }} />
              </div>
            </li>
          ))}
        </ul>
      </Section>
    </div>
  );
}
