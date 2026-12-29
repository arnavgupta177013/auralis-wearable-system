import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { useApp } from "../../state/context";
import { Button, ButtonLink, ErrorNotice, Notice, Skeleton, cx } from "../../components/ui";
import type { Feeling } from "../../data/cohort/model";
import { FEELING_LABEL } from "../clinic/tabs/Symptoms";
import { CHECKIN_PREFIX, checkinsIn, startOfLocalDay, useGatewayRange } from "../../data/gatewayHistory";
import { clock, date } from "../../lib/format";
import { Card, SerifTitle } from "./shared";

const SYMPTOMS = ["Racing heart", "Palpitations", "Sweating", "Restlessness", "Muscle tension", "Short of breath", "Light-headed", "Trouble sleeping", "Headache", "Tired"];
const DAY = 86_400_000;

/** The annotation text of a check-in: plain text, at most 500 characters, as the gateway stores it. */
export function checkInText(feeling: Feeling, symptoms: string[], intensity: number, note: string): string {
  const parts = [`${CHECKIN_PREFIX}${FEELING_LABEL[feeling]}.`];
  if (symptoms.length) parts.push(`Noticing: ${symptoms.join(", ")} (${intensity} of 10).`);
  if (note.trim()) parts.push(`Note: ${note.trim()}`);
  return parts.join(" ").slice(0, 500);
}

/**
 * Backend mode: check-ins saved as user annotations of the latest recording (the gateway's annotation operation,
 * category "context"), so they sit next to the wearable's windows. Questionnaires have no gateway operation yet.
 */
export function GatewayCheckIns() {
  const { deviceId, prefs } = useApp();
  const [params] = useSearchParams();
  const formRef = useRef<HTMLDivElement>(null);
  const [now] = useState(() => Date.now());
  const from = startOfLocalDay(now) - 34 * DAY;
  const range = useGatewayRange(from, startOfLocalDay(now) + DAY, { refetchMs: 60_000 });
  const [shown, setShown] = useState(10);
  useEffect(() => {
    if (params.get("new")) formRef.current?.scrollIntoView({ block: "start" });
  }, [params]);
  const latest = range.data?.sessions.find((s) => s.session.open) ?? range.data?.sessions[0] ?? null;
  const history = range.data ? checkinsIn(range.data) : [];

  return (
    <div className="mx-auto max-w-[1080px] space-y-5">
      <SerifTitle sub="Tell us how you feel. Each check-in is saved by the gateway as a note on your latest recording, so it sits next to your wearable's readings.">Check-ins</SerifTitle>
      <div ref={formRef} className="scroll-mt-32">
        {!deviceId ? (
          <Notice title="No wearable registered yet" action={<ButtonLink to="/app/device" variant="primary" size="sm">Pair a device</ButtonLink>}>A check-in is saved on a recording, so the wearable needs to have streamed first.</Notice>
        ) : range.isLoading ? (
          <Skeleton className="h-72" />
        ) : range.error ? (
          <ErrorNotice error={range.error} onRetry={() => range.refetch()} />
        ) : !latest ? (
          <Notice title="No recording yet">A check-in is saved on a recording. Connect the wearable and let it stream with your storage consent, then check in.</Notice>
        ) : (
          <CheckInForm sessionId={latest.session.session_id} open={latest.session.open} />
        )}
      </div>

      <Card title="GAD-7 questionnaire" sub="Not available from the gateway yet.">
        <p className="border-t border-line px-5 py-4 text-[13.5px] leading-5 text-ink-2">
          The gateway has no operation for questionnaires, so the GAD-7 cannot be taken, stored or shown here yet. The demonstration shows how it will work.
        </p>
      </Card>

      <Card title="Your check-ins" sub="The last five weeks, newest first.">
        {range.isLoading ? (
          <div className="px-5 pb-5"><Skeleton className="h-24" /></div>
        ) : history.length === 0 ? (
          <p className="border-t border-line px-5 py-4 text-[13.5px] text-ink-3">No check-ins yet.</p>
        ) : (
          <ol className="divide-y divide-line border-t border-line">
            {history.slice(0, shown).map((a) => {
              const body = a.text.slice(CHECKIN_PREFIX.length);
              const feeling = body.split(".")[0] ?? "";
              const rest = body.slice(feeling.length + 1).trim();
              const low = feeling === "Very low" || feeling === "Low";
              return (
                <li key={a.annotation_id} className="flex items-start gap-3 px-5 py-3">
                  <span className={cx("mt-0.5 rounded-full px-2.5 py-1 text-[12px] font-medium whitespace-nowrap", low ? "bg-hr-soft text-hr" : feeling === "Okay" ? "bg-sand-soft text-sand" : "bg-eda-soft text-eda")}>{feeling || "Check-in"}</span>
                  <div className="min-w-0 flex-1">
                    {/* The text is exactly what was entered: rendered as text, never as HTML. */}
                    <div className="text-[14px] break-words text-ink">{rest || "No symptoms noted."}</div>
                    <div className="text-[12px] text-ink-3 tabular">
                      {date(a.occurred_at ?? a.created_at)}, {clock(a.occurred_at ?? a.created_at, prefs.timeFormat)}
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
        {history.length > shown && (
          <div className="border-t border-line px-5 py-3">
            <Button size="sm" variant="ghost" onClick={() => setShown((n) => n + 15)}>
              Show older check-ins ({history.length - shown} more)
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
}

function CheckInForm({ sessionId, open }: { sessionId: string; open: boolean }) {
  const { source } = useApp();
  const qc = useQueryClient();
  const [feeling, setFeeling] = useState<Feeling | null>(null);
  const [symptoms, setSymptoms] = useState<string[]>([]);
  const [intensity, setIntensity] = useState(4);
  const [note, setNote] = useState("");
  const [saved, setSaved] = useState(false);
  const toggle = (s: string) => setSymptoms((xs) => (xs.includes(s) ? xs.filter((x) => x !== s) : [...xs, s]));
  const save = useMutation({
    mutationFn: () => source.rest.create_session_annotation(sessionId, { occurred_at: new Date().toISOString().replace(/\.\d{3}Z$/, "Z"), category: "context", text: checkInText(feeling!, symptoms, intensity, note) }, crypto.randomUUID()),
    onSuccess: () => {
      setSaved(true);
      void qc.invalidateQueries({ queryKey: ["gateway-range"] });
    },
  });
  if (saved) {
    return (
      <section className="rounded-[24px] bg-eda-soft p-6" role="status">
        <CheckCircle2 className="size-7 text-eda" aria-hidden />
        <h2 className="mt-3 font-serif text-[28px] text-ink">Thanks, your check-in is saved.</h2>
        <p className="mt-1 text-[14px] text-ink-2">The gateway stored it on your {open ? "current" : "latest"} recording. It appears on your Home timeline and in this list.</p>
        <Button className="mt-4 rounded-full" onClick={() => { setSaved(false); setFeeling(null); setSymptoms([]); setNote(""); save.reset(); }}>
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
          if (feeling) save.mutate();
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
        {save.error && <ErrorNotice error={save.error} />}
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" className="rounded-full px-6" disabled={!feeling || save.isPending}>
            {save.isPending ? "Saving…" : "Save check-in"}
          </Button>
          {!feeling && <span className="text-[12.5px] text-ink-2">Choose how you feel overall to save.</span>}
          <span className="text-[12px] text-ink-3">
            Needs your storage consent.{" "}
            <Link to="/app/consent" className="font-medium text-teal-ink hover:underline">Consent and privacy</Link>
          </span>
        </div>
      </form>
    </section>
  );
}
