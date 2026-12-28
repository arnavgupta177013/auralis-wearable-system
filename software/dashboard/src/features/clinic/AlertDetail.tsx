import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useCohort } from "../../data/cohort/hooks";
import { IDENTITIES, useApp } from "../../state/context";
import { TimeSeries } from "../../components/charts/TimeSeries";
import { DailyBars, ScoreChart } from "../../components/charts/Charts";
import { Button, Pill } from "../../components/ui";
import type { Alert } from "../../data/cohort/model";
import { ALERT_KIND, Avatar, when } from "./common";
import { markersFor } from "./markers";

export function AlertDetail({ a, showPatient }: { a: Alert; showPatient?: boolean }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [note, setNote] = useState(a.note);
  useEffect(() => setNote(a.note), [a.id, a.note]);
  const p = cohort.patient(a.patientId)!;
  const K = ALERT_KIND[a.kind];
  const range = { key: "custom" as const, from: a.window.from, to: a.window.to };
  const me = IDENTITIES.clinician.name;
  const days = cohort.get(a.patientId).days.filter((d) => d.start + 86400_000 > a.window.from && d.start < a.window.to);

  return (
    <div className="space-y-4">
      {showPatient && (
        <Link to={`/clinic/patients/${p.id}?tab=alerts`} className="flex items-center gap-3 rounded-[var(--radius-sm)] border border-line p-3 hover:bg-surface-2/60">
          <Avatar patient={p} />
          <span className="min-w-0">
            <span className="block font-medium text-ink">{p.name}</span>
            <span className="block text-[12px] text-ink-3 tabular">
              {p.id}, {p.age} {p.sex === "Female" ? "F" : "M"}, {p.program}
            </span>
          </span>
          <span className="ml-auto text-[13px] font-medium text-teal-ink">Open record</span>
        </Link>
      )}
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <Pill tone={a.severity === "attention" ? "amber" : "quiet"}>{a.severity === "attention" ? "Needs attention" : "For information"}</Pill>
          <span className="text-[12.5px] text-ink-3">
            {K.label}, {when(a.at, prefs.timeFormat)}
          </span>
        </div>
        <h3 className="mt-2 text-[18px] font-semibold tracking-[-0.015em] text-ink">{a.title}</h3>
        <p className="mt-1 text-[13.5px] leading-6 text-ink-2">{a.detail}</p>
      </div>

      <div className="rounded-[var(--radius-sm)] border border-line">
        <div className="border-b border-line px-3 py-2 text-[12.5px] font-medium text-ink-2">Context</div>
        <div className="px-1 pb-1">
          {a.kind === "questionnaire" ? (
            <ScoreChart results={cohort.questionnaires(a.patientId)} instrument="GAD-7" height={200} />
          ) : a.kind === "disconnection" || a.kind === "missing_data" ? (
            <DailyBars days={days} height={130} goalHours={cohort.thresholdsFor(a.patientId).minWearHours} />
          ) : (
            <TimeSeries patientId={a.patientId} range={range} metrics={a.metric === "hrv" ? ["hrv", "hr"] : ["hr", "eda"]} markers={markersFor(cohort, a.patientId, range)} panelHeight={100} zoom={false} />
          )}
        </div>
      </div>

      <div>
        <div className="text-[13px] font-semibold text-ink">Review</div>
        {a.status !== "new" && (
          <p className="mt-1 text-[13px] text-ink-2">
            {a.status === "resolved" ? "Resolved" : "Acknowledged"} by {a.reviewedBy}
            {a.reviewedAt ? `, ${when(a.reviewedAt, prefs.timeFormat)}` : ""}.{a.note && <span className="block text-ink">“{a.note}”</span>}
          </p>
        )}
        <label htmlFor={`note-${a.id}`} className="mt-2 block text-[12.5px] text-ink-3">
          Note
        </label>
        <textarea id={`note-${a.id}`} value={note} onChange={(e) => setNote(e.target.value)} rows={2} placeholder="What was done, for the care-team record" className="mt-1 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface p-2.5 text-[14px] text-ink" />
        <div className="mt-2 flex flex-wrap gap-2">
          {a.status === "new" && (
            <Button variant="primary" size="sm" onClick={() => cohort.review([a.id], "acknowledged", me, note.trim())}>
              Acknowledge
            </Button>
          )}
          {a.status !== "resolved" && (
            <Button size="sm" onClick={() => cohort.review([a.id], "resolved", me, note.trim())}>
              Resolve
            </Button>
          )}
          {a.status !== "new" && (
            <Button size="sm" variant="ghost" onClick={() => cohort.review([a.id], "new", me, "")}>
              Reopen
            </Button>
          )}
        </div>
        <p className="mt-2 text-[12px] text-ink-3">The participant sees when their alert has been reviewed, not the note.</p>
      </div>
    </div>
  );
}
