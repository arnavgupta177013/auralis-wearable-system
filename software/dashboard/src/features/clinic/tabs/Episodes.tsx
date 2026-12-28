import { useMemo, useState } from "react";
import { CheckCircle2 } from "lucide-react";
import { useCohort } from "../../../data/cohort/hooks";
import { IDENTITIES, useApp } from "../../../state/context";
import { TimeSeries } from "../../../components/charts/TimeSeries";
import { Button, Segmented, cx } from "../../../components/ui";
import { Section, SimTag, when } from "../common";
import { markersFor } from "../markers";
import type { Episode } from "../../../data/cohort/model";

const MIN = 60_000;

export function EpisodesTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [days, setDays] = useState("30");
  const [open, setOpen] = useState<string | null>(null);
  const pd = cohort.get(pid);
  const list = useMemo(() => pd.episodes.filter((e) => e.start >= cohort.now - Number(days) * 86400_000).slice().sort((a, b) => b.start - a.start), [pd, days, cohort.now]);
  const sym = cohort.symptoms(pid);
  const nearby = (e: Episode) => sym.find((s) => s.at >= e.start - 15 * MIN && s.at <= e.end + 60 * MIN) ?? null;
  const stats = useMemo(() => {
    if (!list.length) return null;
    const avg = (f: (e: Episode) => number) => list.reduce((a, e) => a + f(e), 0) / list.length;
    const byHour = new Array(24).fill(0) as number[];
    for (const e of list) byHour[new Date(e.start).getHours()]!++;
    return { n: list.length, dur: avg((e) => e.durationMin), peak: avg((e) => e.peakHr), hrD: avg((e) => e.hrDelta), eda: avg((e) => e.edaRise), withSym: list.filter((e) => nearby(e)).length, byHour, reviewed: list.filter((e) => cohort.episodeReview(e.id)).length };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list, cohort.version]);

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-[70ch] text-[13.5px] leading-5 text-ink-2">An episode is a run of windows where the wearable's smoothed Model D output resembled the WESAD laboratory stressor response. It describes physiology, not a diagnosis or a feeling.</p>
        <Segmented label="Episode period" value={days} onChange={setDays} options={[{ value: "7", label: "7 days" }, { value: "30", label: "30 days" }, { value: "90", label: "90 days" }]} />
      </div>

      {stats && (
        <section aria-label="Episode summary" className="grid grid-cols-2 gap-px overflow-hidden rounded-[var(--radius-md)] border border-line bg-line sm:grid-cols-3 lg:grid-cols-6">
          {[
            ["Episodes", String(stats.n)],
            ["Average length", `${stats.dur.toFixed(0)} min`],
            ["Average peak HR", `${stats.peak.toFixed(0)} bpm`],
            ["HR above baseline", `+${stats.hrD.toFixed(0)} bpm`],
            ["EDA rise", `+${stats.eda.toFixed(2)} µS`],
            ["With a check-in", `${stats.withSym} of ${stats.n}`],
          ].map(([k, v]) => (
            <div key={k} className="bg-surface p-4">
              <div className="text-[12.5px] text-ink-3">{k}</div>
              <div className="mt-1 text-[22px] font-semibold tracking-[-0.02em] text-ink tabular">{v}</div>
            </div>
          ))}
        </section>
      )}

      {stats && (
        <Section id="hours" title="Time of day" sub="When episodes started, across the selected period.">
          <div className="px-5 pb-5">
            <div className="flex h-24 items-end gap-1" role="img" aria-label={`Episodes by start hour: ${stats.byHour.map((n, h) => (n ? `${h}:00 ${n}` : "")).filter(Boolean).join(", ")}`}>
              {stats.byHour.map((n, h) => (
                <span key={h} className="flex-1 rounded-t-[2px] bg-amber" style={{ height: `${n ? Math.max(6, (n / Math.max(...stats.byHour)) * 100) : 2}%`, opacity: n ? 1 : 0.2 }} />
              ))}
            </div>
            <div className="mt-1.5 flex justify-between text-[11px] text-ink-3 tabular">
              <span>00:00</span>
              <span>06:00</span>
              <span>12:00</span>
              <span>18:00</span>
              <span>23:00</span>
            </div>
          </div>
        </Section>
      )}

      <Section id="ep-list" title="Episode history" sub={stats ? `${stats.reviewed} of ${stats.n} reviewed` : undefined}>
        {list.length === 0 ? (
          <p className="px-5 pb-6 text-[14px] text-ink-3">No pattern episodes in this period.</p>
        ) : (
          <ul className="divide-y divide-line border-t border-line">
            {list.map((e) => {
              const s = nearby(e);
              const rv = cohort.episodeReview(e.id);
              const isOpen = open === e.id;
              return (
                <li key={e.id}>
                  <button type="button" aria-expanded={isOpen} onClick={() => setOpen(isOpen ? null : e.id)} className="grid w-full grid-cols-2 items-center gap-x-4 gap-y-2 px-5 py-3 text-left text-[13.5px] hover:bg-surface-2/60 sm:grid-cols-[minmax(0,1.4fr)_repeat(4,minmax(0,1fr))_11rem]">
                    <span>
                      <span className="block font-medium text-ink">{when(e.start, prefs.timeFormat)}</span>
                      <span className="block text-[12px] text-ink-3">{e.durationMin} min</span>
                    </span>
                    <Cell k="Peak HR" v={`${e.peakHr} bpm`} />
                    <Cell k="HR vs baseline" v={`${e.hrDelta >= 0 ? "+" : "−"}${Math.abs(e.hrDelta)} bpm`} amber={e.hrDelta >= 15} />
                    <Cell k="EDA rise" v={`${e.edaRise >= 0 ? "+" : "−"}${Math.abs(e.edaRise).toFixed(2)} µS`} />
                    <Cell k={<>HRV change <SimTag /></>} v={`${e.hrvChange >= 0 ? "+" : "−"}${Math.abs(e.hrvChange).toFixed(0)} ms`} />
                    <span className="col-span-2 flex flex-wrap items-center gap-2 sm:col-span-1 sm:justify-end">
                      {s && <span className="rounded-full bg-hrv-soft px-2 py-0.5 text-[12px] text-hrv">Check-in</span>}
                      {rv ? <CheckCircle2 className="size-4 text-teal" aria-label="Reviewed" /> : <span className="text-[12px] text-ink-3">Not reviewed</span>}
                    </span>
                  </button>
                  {isOpen && <EpisodeDetail e={e} pid={pid} />}
                </li>
              );
            })}
          </ul>
        )}
      </Section>
    </div>
  );
}

function Cell({ k, v, amber }: { k: React.ReactNode; v: string; amber?: boolean }) {
  return (
    <span>
      <span className="flex items-center gap-1 text-[11.5px] text-ink-3">{k}</span>
      <span className={cx("tabular", amber ? "font-medium text-amber" : "text-ink")}>{v}</span>
    </span>
  );
}

function EpisodeDetail({ e, pid }: { e: Episode; pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [note, setNote] = useState("");
  const rv = cohort.episodeReview(e.id);
  const range = { key: "custom" as const, from: e.start - 45 * MIN, to: Math.min(cohort.now, e.end + 45 * MIN) };
  const markers = markersFor(cohort, pid, range);
  const sym = cohort.symptoms(pid).filter((s) => s.at >= e.start - 15 * MIN && s.at <= e.end + 60 * MIN);
  return (
    <div className="border-t border-line bg-surface-2/40 px-3 pt-2 pb-4 sm:px-5">
      <TimeSeries patientId={pid} range={range} metrics={["hr", "hrv", "eda"]} markers={markers} panelHeight={96} zoom={false} />
      <div className="mt-3 grid grid-cols-[minmax(0,1fr)] gap-4 px-2 md:grid-cols-2">
        <div>
          <h3 className="text-[13px] font-semibold text-ink">Associated readings</h3>
          <dl className="mt-2 grid grid-cols-2 gap-2 text-[13px] tabular">
            <dt className="text-ink-3">Mean HR during</dt>
            <dd className="text-ink">{e.meanHr} bpm</dd>
            <dt className="text-ink-3">Peak HR</dt>
            <dd className="text-ink">{e.peakHr} bpm</dd>
            <dt className="text-ink-3">EDA rise vs 30 min before</dt>
            <dd className="text-ink">{e.edaRise.toFixed(2)} µS</dd>
            <dt className="text-ink-3">HRV change (simulated)</dt>
            <dd className="text-ink">{e.hrvChange.toFixed(1)} ms</dd>
          </dl>
          {sym.length > 0 && (
            <div className="mt-3">
              <h3 className="text-[13px] font-semibold text-ink">Patient-reported around this time</h3>
              <ul className="mt-1.5 space-y-1.5">
                {sym.map((s) => (
                  <li key={s.id} className="rounded-[var(--radius-sm)] bg-hrv-soft/60 px-3 py-2 text-[13px]">
                    <span className="font-medium text-ink">{s.symptoms.join(", ")}</span>
                    {s.intensity > 0 && <span className="text-ink-2">, intensity {s.intensity}/10</span>}
                    {s.note && <span className="block text-ink-2">“{s.note}”</span>}
                    <span className="block text-[12px] text-ink-3">{when(s.at, prefs.timeFormat)}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <div>
          <h3 className="text-[13px] font-semibold text-ink">Review</h3>
          {rv ? (
            <p className="mt-2 text-[13px] leading-5 text-ink-2">
              Reviewed by {rv.by}, {when(rv.at, prefs.timeFormat)}.{rv.note && <span className="block text-ink">“{rv.note}”</span>}
            </p>
          ) : (
            <form
              className="mt-2 space-y-2"
              onSubmit={(ev) => {
                ev.preventDefault();
                cohort.reviewEpisode(e.id, pid, IDENTITIES.clinician.name, note.trim());
              }}
            >
              <label className="block text-[12.5px] text-ink-3" htmlFor={`n-${e.id}`}>
                Review note (optional)
              </label>
              <textarea id={`n-${e.id}`} value={note} onChange={(ev) => setNote(ev.target.value)} rows={2} className="w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface p-2.5 text-[14px] text-ink" placeholder="For example: coincides with reported presentation at work" />
              <Button type="submit" size="sm" variant="primary">
                Mark episode reviewed
              </Button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
