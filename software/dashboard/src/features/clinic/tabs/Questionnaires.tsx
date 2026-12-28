import { useState } from "react";
import { useCohort } from "../../../data/cohort/hooks";
import { useApp } from "../../../state/context";
import { ScoreChart } from "../../../components/charts/Charts";
import { Button, Notice, Segmented, cx } from "../../../components/ui";
import { GAD7_ITEMS, GAD7_OPTIONS, INSTRUMENTS, bandFor } from "../../../data/cohort/instruments";
import type { Instrument, QuestionnaireResult } from "../../../data/cohort/model";
import { Section, when } from "../common";

export function QuestionnairesTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const all = cohort.questionnaires(pid);
  const available = (["GAD-7", "BAI", "HAM-A"] as Instrument[]).filter((i) => all.some((q) => q.instrument === i) || i === "HAM-A");
  const [inst, setInst] = useState<Instrument>(available[0] ?? "GAD-7");
  const rows = all.filter((q) => q.instrument === inst).slice().reverse();
  const [sel, setSel] = useState<string | null>(null);
  const picked = rows.find((r) => r.id === sel) ?? rows[0] ?? null;
  const meta = INSTRUMENTS[inst];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented label="Instrument" value={inst} onChange={(v) => { setInst(v); setSel(null); }} options={available.map((i) => ({ value: i, label: `${i} ${all.filter((q) => q.instrument === i).length}` }))} />
        <p className="text-[12.5px] text-ink-3">Scores and bands describe questionnaire answers. They are separate from wearable data and are not a diagnosis.</p>
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <Section id="sc" title={`${meta.name} over time`} sub={`${meta.full}. ${meta.note}`}>
          <div className="px-2 pb-3 sm:px-3">
            <ScoreChart results={all} instrument={inst} height={260} />
          </div>
        </Section>
        <Section id="det" title={picked ? `${meta.name} on ${new Date(picked.at).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}` : "Result detail"}>
          <div className="px-5 pb-5">
            {picked ? <ResultDetail r={picked} prev={rows[rows.indexOf(picked) + 1] ?? null} /> : <p className="text-[13.5px] text-ink-3">No results yet.</p>}
          </div>
        </Section>
      </div>
      <Section id="hist" title="History">
        {rows.length === 0 ? (
          <p className="px-5 pb-5 text-[13.5px] text-ink-3">No {meta.name} results recorded.</p>
        ) : (
          <div className="scrollbar-thin overflow-x-auto" tabIndex={0} role="region" aria-label={`${meta.name} history table`}>
            <table className="w-full min-w-[560px] text-left text-[13.5px] tabular">
              <thead className="border-y border-line text-[12.5px] text-ink-3">
                <tr>
                  <th scope="col" className="py-2 pr-3 pl-5 font-medium">Date</th>
                  <th scope="col" className="px-3 py-2 font-medium">Score</th>
                  <th scope="col" className="px-3 py-2 font-medium">Band</th>
                  <th scope="col" className="px-3 py-2 font-medium">Change</th>
                  <th scope="col" className="px-3 py-2 pr-5 font-medium">Completed by</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => {
                  const prev = rows[i + 1];
                  const d = prev ? r.score - prev.score : null;
                  return (
                    <tr key={r.id} onClick={() => setSel(r.id)} className={cx("cursor-pointer border-b border-line last:border-0 hover:bg-surface-2/60", picked?.id === r.id && "bg-surface-2/80")}>
                      <td className="py-2.5 pr-3 pl-5 text-ink">{when(r.at, prefs.timeFormat)}</td>
                      <td className="px-3 py-2.5 font-semibold text-ink">
                        {r.score}
                        <span className="font-normal text-ink-3"> / {meta.max}</span>
                      </td>
                      <td className="px-3 py-2.5 text-ink-2">{bandFor(inst, r.score).label}</td>
                      <td className={cx("px-3 py-2.5", d !== null && d >= 5 ? "text-amber" : "text-ink-3")}>{d === null ? "First" : `${d >= 0 ? "+" : "−"}${Math.abs(d)}`}</td>
                      <td className="px-3 py-2.5 pr-5 text-ink-2">{r.administeredBy === "self" ? "Participant" : "Clinician"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </Section>
      {inst === "HAM-A" && <HamaEntry pid={pid} />}
    </div>
  );
}

function ResultDetail({ r, prev }: { r: QuestionnaireResult; prev: QuestionnaireResult | null }) {
  const meta = INSTRUMENTS[r.instrument];
  const band = bandFor(r.instrument, r.score);
  return (
    <div>
      <div className="flex items-baseline gap-2 tabular">
        <span className="text-[40px] leading-none font-semibold tracking-[-0.035em] text-ink">{r.score}</span>
        <span className="text-[14px] text-ink-3">of {meta.max}</span>
      </div>
      <div className="mt-1 text-[13.5px] text-ink-2">
        {band.label} range{prev && `, ${r.score - prev.score >= 0 ? "up" : "down"} ${Math.abs(r.score - prev.score)} from the previous result`}
      </div>
      <div className="mt-3 flex h-2 overflow-hidden rounded-full" aria-hidden>
        {meta.bands.map((b, i) => (
          <span key={b.label} className="h-full" style={{ width: `${((b.to - b.from + 1) / (meta.max + 1)) * 100}%`, background: `color-mix(in srgb, var(--amber) ${[12, 30, 55, 85][i]}%, var(--surface-2))` }} />
        ))}
      </div>
      <div className="relative h-3" aria-hidden>
        <span className="absolute -top-1 size-0 border-x-[5px] border-b-[6px] border-x-transparent border-b-ink" style={{ left: `calc(${(r.score / meta.max) * 100}% - 5px)` }} />
      </div>
      {r.items ? (
        <div className="mt-2">
          <h3 className="mb-2 text-[13px] font-semibold text-ink">Item responses</h3>
          <ol className="space-y-1.5">
            {r.items.map((v, i) => (
              <li key={i} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-3 text-[13px]">
                <span className="text-ink-2">{GAD7_ITEMS[i]}</span>
                <span className="flex items-center gap-1.5">
                  <span className="flex gap-0.5" aria-hidden>
                    {[1, 2, 3].map((k) => (
                      <span key={k} className={cx("h-2.5 w-2 rounded-[1px]", k <= v ? "bg-amber" : "bg-surface-2")} />
                    ))}
                  </span>
                  <span className="w-28 text-right text-[12px] text-ink-3">{GAD7_OPTIONS[v]}</span>
                </span>
              </li>
            ))}
          </ol>
        </div>
      ) : (
        <p className="mt-2 text-[12.5px] leading-5 text-ink-3">{meta.note}</p>
      )}
    </div>
  );
}

function HamaEntry({ pid }: { pid: string }) {
  const cohort = useCohort();
  const [score, setScore] = useState("");
  const [done, setDone] = useState<number | null>(null);
  const n = Number(score);
  const valid = score !== "" && Number.isInteger(n) && n >= 0 && n <= 56;
  return (
    <Section id="hama" title="Record a HAM-A rating" sub="Clinician-rated after an interview. Enter the total score (0 to 56).">
      <form
        className="flex flex-wrap items-end gap-3 px-5 pb-5"
        onSubmit={(e) => {
          e.preventDefault();
          if (!valid) return;
          cohort.addQuestionnaire({ patientId: pid, instrument: "HAM-A", score: n, items: null, administeredBy: "clinician" });
          setDone(n);
          setScore("");
        }}
      >
        <label className="block">
          <span className="text-[12.5px] text-ink-3">Total score</span>
          <input inputMode="numeric" value={score} onChange={(e) => setScore(e.target.value.replace(/[^0-9]/g, ""))} aria-invalid={score !== "" && !valid} className="mt-1 block h-10 w-28 rounded-[var(--radius-sm)] border border-line-strong bg-surface px-3 text-[15px] text-ink tabular" />
        </label>
        <Button type="submit" variant="primary" disabled={!valid}>
          Save rating
        </Button>
        {score !== "" && !valid && <span className="text-[13px] text-red">Enter a whole number from 0 to 56.</span>}
        {done !== null && (
          <div className="w-full">
            <Notice tone="teal" title={`HAM-A ${done} saved`}>
              Added to the history above ({bandFor("HAM-A", done).label.toLowerCase()} range).
            </Notice>
          </div>
        )}
      </form>
    </Section>
  );
}
