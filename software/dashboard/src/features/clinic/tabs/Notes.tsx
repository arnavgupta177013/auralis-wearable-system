import { useMemo, useState } from "react";
import { useCohort } from "../../../data/cohort/hooks";
import { IDENTITIES, useApp } from "../../../state/context";
import { Button, KeyValues } from "../../../components/ui";
import { Section, when } from "../common";

export function NotesTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [text, setText] = useState("");
  const notes = cohort.notes(pid);
  const pd = cohort.get(pid);
  const p = pd.patient;
  const log = useMemo(() => {
    const items: { at: number; text: string }[] = [];
    for (const a of cohort.alerts(pid)) if (a.reviewedAt && a.reviewedBy) items.push({ at: a.reviewedAt, text: `${a.status === "resolved" ? "Resolved" : "Acknowledged"} “${a.title}” (${a.reviewedBy})` });
    for (const q of cohort.questionnaires(pid).slice(-6)) items.push({ at: q.at, text: `${q.instrument} completed, score ${q.score}` });
    for (const e of pd.syncs.filter((x) => x.kind !== "calibration").slice(-8)) items.push({ at: e.at, text: e.detail });
    items.push({ at: Date.parse(p.enrolledAt + "T09:00:00"), text: `Enrolled in ${p.program}; wearable ${p.deviceId} assigned` });
    return items.sort((a, b) => b.at - a.at).slice(0, 25);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version, pid]);
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
      <div className="space-y-5">
        <Section id="nt" title="Care-team notes" sub="Visible to the care team only.">
          <form
            className="px-5 pb-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!text.trim()) return;
              cohort.addNote(pid, IDENTITIES.clinician.name, text.trim());
              setText("");
            }}
          >
            <label htmlFor="note" className="sr-only">
              New note
            </label>
            <textarea id="note" value={text} onChange={(e) => setText(e.target.value)} rows={3} placeholder="Add a note about this participant's monitoring" className="w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface p-3 text-[14px] text-ink" />
            <Button type="submit" variant="primary" size="sm" className="mt-2" disabled={!text.trim()}>
              Add note
            </Button>
          </form>
          {notes.length === 0 ? (
            <p className="border-t border-line px-5 py-4 text-[13.5px] text-ink-3">No notes yet.</p>
          ) : (
            <ol className="divide-y divide-line border-t border-line">
              {notes.map((n) => (
                <li key={n.id} className="px-5 py-3">
                  <p className="text-[14px] leading-6 whitespace-pre-wrap text-ink">{n.text}</p>
                  <p className="mt-1 text-[12px] text-ink-3">
                    {n.author}, {when(n.at, prefs.timeFormat)}
                  </p>
                </li>
              ))}
            </ol>
          )}
        </Section>
        <Section id="info" title="Participant information">
          <div className="px-5 pb-5">
            <KeyValues
              rows={[
                ["Participant ID", p.id],
                ["Age and sex", `${p.age}, ${p.sex.toLowerCase()}`],
                ["Programme", p.program],
                ["Enrolled", new Date(p.enrolledAt + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" })],
                ["Care team", p.clinician],
                ["Baseline window", pd.baseline.established ? `${pd.baseline.from} to ${pd.baseline.to}` : "Not yet established"],
                ["Questionnaires", p.profile.instruments.join(", ")],
                ["Record type", "Synthetic, fictional participant"],
              ]}
            />
          </div>
        </Section>
      </div>
      <Section id="log" title="Activity history">
        <ol className="divide-y divide-line border-t border-line">
          {log.map((x, i) => (
            <li key={i} className="px-5 py-2.5">
              <p className="text-[13.5px] text-ink">{x.text}</p>
              <p className="text-[12px] text-ink-3 tabular">{when(x.at, prefs.timeFormat)}</p>
            </li>
          ))}
        </ol>
      </Section>
    </div>
  );
}
