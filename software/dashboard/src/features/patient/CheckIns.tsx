import { useEffect, useRef, useState } from "react";
import { useLocation, useSearchParams } from "react-router-dom";
import { CheckCircle2 } from "lucide-react";
import { useCohort } from "../../data/cohort/hooks";
import { useApp } from "../../state/context";
import { ScoreChart } from "../../components/charts/Charts";
import { Button, Dialog, Notice, cx } from "../../components/ui";
import { GAD7_ITEMS, GAD7_OPTIONS, GAD7_STEM, INSTRUMENTS, bandFor } from "../../data/cohort/instruments";
import type { Feeling } from "../../data/cohort/model";
import { FEELING_LABEL } from "../clinic/tabs/Symptoms";
import { when } from "../clinic/common";
import { Card, PATIENT_ID, SerifTitle } from "./shared";

const SYMPTOMS = ["Racing heart", "Palpitations", "Sweating", "Restlessness", "Muscle tension", "Short of breath", "Light-headed", "Trouble sleeping", "Headache", "Tired"];

export function CheckIns() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const loc = useLocation();
  const [params] = useSearchParams();
  const formRef = useRef<HTMLDivElement>(null);
  const [gadOpen, setGadOpen] = useState(false);
  const [shown, setShown] = useState(10);
  useEffect(() => {
    if (params.get("new")) formRef.current?.scrollIntoView({ block: "start" });
    if (loc.hash === "#gad7") document.getElementById("gad7")?.scrollIntoView({ block: "start" });
  }, [params, loc.hash]);
  const history = cohort.symptoms(PATIENT_ID);
  const qs = cohort.questionnaires(PATIENT_ID);
  const gad = qs.filter((q) => q.instrument === "GAD-7");
  const g = gad[gad.length - 1];
  const due = !g || cohort.now - g.at > 14 * 86400_000 || Date.now() - g.at > 14 * 86400_000;
  const others = qs.filter((q) => q.instrument !== "GAD-7").slice().reverse();

  return (
    <div className="mx-auto max-w-[1080px] space-y-5">
      <SerifTitle sub="Tell us how you feel. Your check-ins sit next to your wearable's readings, so you and your care team can see them together.">Check-ins</SerifTitle>
      <div ref={formRef} className="scroll-mt-32">
        <CheckInForm />
      </div>

      <div id="gad7" className="grid scroll-mt-32 grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
        <Card title="GAD-7 questionnaire" sub="Seven questions about the last two weeks. It takes about two minutes. Done every two weeks.">
          <div className="px-5 pb-5">
            {g ? (
              <>
                <div className="flex items-baseline gap-2 tabular">
                  <span className="font-serif text-[44px] leading-none text-ink">{g.score}</span>
                  <span className="text-[14px] text-ink-2">of 21, {bandFor("GAD-7", g.score).label.toLowerCase()} range</span>
                </div>
                <p className="mt-1 text-[13px] text-ink-3">Last completed {when(g.at, prefs.timeFormat)}</p>
              </>
            ) : (
              <p className="text-[14px] text-ink-2">You haven't completed one yet.</p>
            )}
            <Button variant={due ? "primary" : "secondary"} className="mt-4 rounded-full" onClick={() => setGadOpen(true)}>
              {due ? "Start GAD-7" : "Take it again"}
            </Button>
            <p className="mt-3 text-[12px] leading-5 text-ink-3">A questionnaire score is not a diagnosis. Your care team reviews it with you. GAD-7 by Spitzer, Kroenke, Williams and Löwe; free to use.</p>
          </div>
        </Card>
        <Card title="Your GAD-7 over time">
          <div className="px-2 pb-3 sm:px-3">
            <ScoreChart results={qs} instrument="GAD-7" height={230} />
          </div>
        </Card>
      </div>

      {others.length > 0 && (
        <Card title="Other questionnaires" sub="Completed with or for your care team.">
          <ul className="divide-y divide-line border-t border-line">
            {others.slice(0, 6).map((q) => (
              <li key={q.id} className="flex items-center justify-between gap-3 px-5 py-3 text-[13.5px]">
                <span>
                  <span className="font-medium text-ink">{INSTRUMENTS[q.instrument].full}</span>
                  <span className="block text-[12px] text-ink-3">
                    {when(q.at, prefs.timeFormat)}, {q.administeredBy === "self" ? "completed by you" : "rated by your clinician"}
                  </span>
                </span>
                <span className="text-right tabular">
                  <span className="font-semibold text-ink">{q.score}</span>
                  <span className="text-ink-3"> / {INSTRUMENTS[q.instrument].max}</span>
                  <span className="block text-[12px] text-ink-3">{bandFor(q.instrument, q.score).label}</span>
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}

      <Card title="Your check-ins" sub="Newest first.">
        <ol className="divide-y divide-line border-t border-line">
          {history.slice(0, shown).map((s) => (
            <li key={s.id} className="flex items-start gap-3 px-5 py-3">
              <span className={cx("mt-0.5 rounded-full px-2.5 py-1 text-[12px] font-medium whitespace-nowrap", s.feeling <= 2 ? "bg-hr-soft text-hr" : s.feeling === 3 ? "bg-sand-soft text-sand" : "bg-eda-soft text-eda")}>{FEELING_LABEL[s.feeling]}</span>
              <div className="min-w-0 flex-1">
                <div className="text-[14px] text-ink">{s.symptoms.join(", ")}{s.intensity > 0 && <span className="text-ink-3">, {s.intensity}/10</span>}</div>
                {s.note && <div className="text-[13px] text-ink-2">“{s.note}”</div>}
                <div className="text-[12px] text-ink-3 tabular">{when(s.at, prefs.timeFormat)}</div>
              </div>
            </li>
          ))}
        </ol>
        {history.length > shown && (
          <div className="border-t border-line px-5 py-3">
            <Button size="sm" variant="ghost" onClick={() => setShown((n) => n + 15)}>
              Show older check-ins ({history.length - shown} more)
            </Button>
          </div>
        )}
      </Card>
      <Gad7Dialog open={gadOpen} onClose={() => setGadOpen(false)} />
    </div>
  );
}

function CheckInForm() {
  const cohort = useCohort();
  const [feeling, setFeeling] = useState<Feeling | null>(null);
  const [symptoms, setSymptoms] = useState<string[]>([]);
  const [intensity, setIntensity] = useState(4);
  const [note, setNote] = useState("");
  const [saved, setSaved] = useState(false);
  const toggle = (s: string) => setSymptoms((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]));
  if (saved) {
    return (
      <section className="rounded-[24px] bg-eda-soft p-6" role="status">
        <CheckCircle2 className="size-7 text-eda" aria-hidden />
        <h2 className="mt-3 font-serif text-[28px] text-ink">Thanks, your check-in is saved.</h2>
        <p className="mt-1 text-[14px] text-ink-2">It now appears on your timeline and in your care team's view of your record.</p>
        <Button className="mt-4 rounded-full" onClick={() => { setSaved(false); setFeeling(null); setSymptoms([]); setNote(""); }}>
          Add another
        </Button>
      </section>
    );
  }
  return (
    <section className="rounded-[24px] bg-hr-soft p-5 sm:p-7" aria-labelledby="ci-h">
      <h2 id="ci-h" className="font-serif text-[30px] leading-tight tracking-[-0.01em] text-ink sm:text-[36px]">
        How are you feeling right now?
      </h2>
      <form
        className="mt-5 space-y-6"
        onSubmit={(e) => {
          e.preventDefault();
          if (!feeling) return;
          cohort.addSymptom({ patientId: PATIENT_ID, feeling, symptoms: symptoms.length ? symptoms : ["Felt fine"], intensity: symptoms.length ? intensity : 0, note: note.trim() });
          setSaved(true);
        }}
      >
        <fieldset>
          <legend className="mb-2.5 text-[13.5px] font-medium text-ink">Overall</legend>
          <div className="flex flex-wrap gap-2">
            {([5, 4, 3, 2, 1] as Feeling[]).map((f) => (
              <label key={f} className={cx("cursor-pointer rounded-full border px-4 py-2.5 text-[14px] transition-colors has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-teal", feeling === f ? "border-brand-deep bg-brand-deep text-white" : "border-ink/15 bg-surface/70 text-ink hover:bg-surface")}>
                <input type="radio" name="feeling" className="sr-only" checked={feeling === f} onChange={() => setFeeling(f)} />
                {FEELING_LABEL[f]}
              </label>
            ))}
          </div>
        </fieldset>
        <fieldset>
          <legend className="mb-2.5 text-[13.5px] font-medium text-ink">Anything you're noticing? Optional</legend>
          <div className="flex flex-wrap gap-2">
            {SYMPTOMS.map((s) => (
              <label key={s} className={cx("cursor-pointer rounded-full border px-3.5 py-2 text-[13.5px] transition-colors has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-teal", symptoms.includes(s) ? "border-hr bg-hr text-white dark:text-paper" : "border-ink/15 bg-surface/70 text-ink hover:bg-surface")}>
                <input type="checkbox" className="sr-only" checked={symptoms.includes(s)} onChange={() => toggle(s)} />
                {s}
              </label>
            ))}
          </div>
        </fieldset>
        {symptoms.length > 0 && (
          <label className="block max-w-md">
            <span className="flex justify-between text-[13.5px] font-medium text-ink">
              How strong? <span className="tabular">{intensity} of 10</span>
            </span>
            <input type="range" min={1} max={10} value={intensity} onChange={(e) => setIntensity(Number(e.target.value))} className="mt-2 w-full accent-[var(--m-hr)]" />
            <span className="flex justify-between text-[12px] text-ink-3">
              <span>Mild</span>
              <span>Very strong</span>
            </span>
          </label>
        )}
        <label className="block">
          <span className="text-[13.5px] font-medium text-ink">Note, optional</span>
          <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} maxLength={280} placeholder="What were you doing? For example: walking to class, a meeting" className="mt-2 w-full rounded-[14px] border border-ink/15 bg-surface/80 p-3 text-[15px] text-ink" />
        </label>
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" className="rounded-full px-6" disabled={!feeling}>
            Save check-in
          </Button>
          {!feeling && <span className="text-[12.5px] text-ink-2">Choose how you feel overall to save.</span>}
        </div>
      </form>
    </section>
  );
}

function Gad7Dialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const cohort = useCohort();
  const [ans, setAns] = useState<(number | null)[]>(new Array(7).fill(null));
  const [result, setResult] = useState<number | null>(null);
  useEffect(() => {
    if (open) {
      setAns(new Array(7).fill(null));
      setResult(null);
    }
  }, [open]);
  const done = ans.every((a) => a !== null);
  return (
    <Dialog open={open} onClose={onClose} title="GAD-7" wide footer={result === null ? <Button variant="primary" disabled={!done} onClick={() => { const score = ans.reduce<number>((a, v) => a + (v ?? 0), 0); cohort.addQuestionnaire({ patientId: PATIENT_ID, instrument: "GAD-7", score, items: ans as number[], administeredBy: "self" }); setResult(score); }}>Submit answers</Button> : <Button variant="primary" onClick={onClose}>Done</Button>}>
      {result === null ? (
        <div>
          <p className="text-[14.5px] leading-6 text-ink">{GAD7_STEM}</p>
          <ol className="mt-4 space-y-5">
            {GAD7_ITEMS.map((item, i) => (
              <li key={item}>
                <fieldset>
                  <legend className="text-[14px] font-medium text-ink">
                    {i + 1}. {item}
                  </legend>
                  <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-4">
                    {GAD7_OPTIONS.map((o, v) => (
                      <label key={o} className={cx("cursor-pointer rounded-[10px] border px-3 py-2 text-center text-[13px] leading-5 has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-teal", ans[i] === v ? "border-brand-deep bg-brand-deep text-white" : "border-line text-ink-2 hover:bg-surface-2")}>
                        <input type="radio" name={`gad-${i}`} className="sr-only" checked={ans[i] === v} onChange={() => setAns((a) => a.map((x, k) => (k === i ? v : x)))} />
                        {o}
                      </label>
                    ))}
                  </div>
                </fieldset>
              </li>
            ))}
          </ol>
          <p className="mt-4 text-[12.5px] text-ink-3 tabular">{ans.filter((a) => a !== null).length} of 7 answered</p>
        </div>
      ) : (
        <div role="status">
          <div className="flex items-baseline gap-2 tabular">
            <span className="font-serif text-[52px] leading-none text-ink">{result}</span>
            <span className="text-[15px] text-ink-2">of 21, {bandFor("GAD-7", result).label.toLowerCase()} range</span>
          </div>
          <p className="mt-3 text-[14px] leading-6 text-ink-2">Your answers are saved and shared with your care team, who will look at them alongside your wearable readings. A score on its own is not a diagnosis.</p>
          {result >= 10 && (
            <div className="mt-4">
              <Notice tone="amber" title="Consider talking with your care team">
                Scores of 10 or more are usually followed up with a conversation. If you feel unsafe or in crisis, contact your local emergency number now.
              </Notice>
            </div>
          )}
        </div>
      )}
    </Dialog>
  );
}
