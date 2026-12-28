import { useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { ArrowLeft, FileText, SlidersHorizontal } from "lucide-react";
import { useCohort, useLatest } from "../../data/cohort/hooks";
import { useApp } from "../../state/context";
import { Button, Pill, cx } from "../../components/ui";
import { Avatar, DeltaValue, SimTag, StatusPill, ago, flaggedMetrics, last7, openAlerts } from "./common";
import { bandFor } from "../../data/cohort/instruments";
import { MonitoringTab } from "./tabs/Monitoring";
import { EpisodesTab } from "./tabs/Episodes";
import { QuestionnairesTab } from "./tabs/Questionnaires";
import { SymptomsTab } from "./tabs/Symptoms";
import { AlertsTab } from "./tabs/AlertsTab";
import { DeviceTab } from "./tabs/DeviceTab";
import { ReportsTab } from "./tabs/Reports";
import { NotesTab } from "./tabs/Notes";

const TABS = [
  ["monitoring", "Monitoring"],
  ["episodes", "Episodes"],
  ["questionnaires", "Questionnaires"],
  ["symptoms", "Symptoms"],
  ["alerts", "Alerts"],
  ["device", "Device"],
  ["reports", "Reports"],
  ["notes", "Notes and history"],
] as const;
export type TabKey = (typeof TABS)[number][0];

export function PatientProfile() {
  const { id = "" } = useParams();
  const cohort = useCohort();
  const p = cohort.patient(id);
  const [params, setParams] = useSearchParams();
  const tab = (params.get("tab") as TabKey) ?? "monitoring";
  const setTab = (t: TabKey, extra: Record<string, string> = {}) => {
    const n = new URLSearchParams({ tab: t, ...extra });
    setParams(n, { replace: false });
  };
  if (!p) {
    return (
      <div className="py-16 text-center">
        <p className="text-[15px] text-ink">No participant with ID {id}.</p>
        <Link to="/clinic/patients" className="mt-2 inline-block text-[14px] font-medium text-teal-ink hover:underline">
          Back to patients
        </Link>
      </div>
    );
  }
  return (
    <div>
      <Link to="/clinic/patients" className="mb-4 inline-flex items-center gap-1.5 text-[13.5px] font-medium text-ink-2 hover:text-ink">
        <ArrowLeft className="size-4" aria-hidden /> Patients
      </Link>
      <Header pid={p.id} onTab={setTab} />
      <div role="tablist" aria-label="Patient record" className="scrollbar-thin sticky top-[133px] z-10 -mx-4 mt-5 flex gap-1 overflow-x-auto border-b border-line bg-paper/95 px-4 backdrop-blur sm:-mx-6 sm:px-6 sm:top-[92px] lg:-mx-8 lg:px-8">
        {TABS.map(([k, label]) => {
          const n = k === "alerts" ? openAlerts(cohort, p.id).length : 0;
          return (
            <button key={k} role="tab" type="button" aria-selected={tab === k} aria-controls={`panel-${k}`} id={`tab-${k}`} onClick={() => setTab(k)} className={cx("relative h-11 shrink-0 px-3 text-[14px] whitespace-nowrap transition-colors", tab === k ? "font-semibold text-ink" : "text-ink-3 hover:text-ink")}>
              {label}
              {n > 0 && <span className="ml-1.5 rounded-full bg-amber px-1.5 text-[11px] font-semibold text-surface tabular">{n}</span>}
              {tab === k && <span className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-ink" aria-hidden />}
            </button>
          );
        })}
      </div>
      <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="pt-5">
        {tab === "monitoring" && <MonitoringTab pid={p.id} />}
        {tab === "episodes" && <EpisodesTab pid={p.id} />}
        {tab === "questionnaires" && <QuestionnairesTab pid={p.id} />}
        {tab === "symptoms" && <SymptomsTab pid={p.id} onShow={(t) => setTab("monitoring", { at: String(t) })} />}
        {tab === "alerts" && <AlertsTab pid={p.id} />}
        {tab === "device" && <DeviceTab pid={p.id} />}
        {tab === "reports" && <ReportsTab pid={p.id} />}
        {tab === "notes" && <NotesTab pid={p.id} />}
      </div>
    </div>
  );
}

function Header({ pid, onTab }: { pid: string; onTab: (t: TabKey) => void }) {
  const cohort = useCohort();
  const { session } = useApp();
  const p = cohort.patient(pid)!;
  const pd = cohort.get(pid);
  const latest = useLatest(pid);
  const status = cohort.status(pid);
  const open = openAlerts(cohort, pid);
  const flagged = flaggedMetrics(cohort, pid);
  const week = last7(cohort, pid);
  const gad = cohort.questionnaires(pid).filter((q) => q.instrument === "GAD-7");
  const g = gad[gad.length - 1];
  const b = pd.baseline;
  const validWeek = week.reduce((a, d) => a + d.validMinutes, 0) / 60;
  const [now] = useState(() => Date.now());
  const enrolledDays = Math.round((cohort.now - Date.parse(p.enrolledAt + "T00:00:00")) / 86400_000);
  const facts = useMemo(
    () => [
      `${p.age} years, ${p.sex.toLowerCase()}`,
      `${p.program}, enrolled ${new Date(p.enrolledAt + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })} (day ${enrolledDays})`,
      `Care team: ${p.clinician}`,
    ],
    [p, enrolledDays],
  );
  return (
    <section aria-label="Participant summary" className="overflow-hidden rounded-[var(--radius-lg)] border border-line bg-surface">
      <div className="flex flex-wrap items-start justify-between gap-5 p-5 sm:p-6">
        <div className="flex min-w-0 items-start gap-4">
          <Avatar patient={p} size="lg" />
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="text-[26px] leading-tight font-semibold tracking-[-0.025em] text-ink">{p.name}</h1>
              <span className="rounded-full border border-dashed border-line-strong px-2 py-0.5 text-[11.5px] text-ink-3">Fictional participant</span>
            </div>
            <div className="mt-1 text-[13.5px] text-ink-2 tabular">{p.id}</div>
            <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[13px] text-ink-3">
              {facts.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          </div>
        </div>
        <div className="flex flex-col items-end gap-2">
          <div className="flex flex-wrap items-center justify-end gap-2">
            <StatusPill status={status} />
            <span className="text-[12.5px] text-ink-3 tabular">{latest.source === "live" ? "Streaming now" : `Last sync ${ago(cohort.lastSyncAt(pid), now)}`}</span>
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <Button size="sm" variant="ghost" onClick={() => onTab("alerts")}>
              <SlidersHorizontal className="size-3.5" aria-hidden /> Alert thresholds
            </Button>
            <Button size="sm" onClick={() => onTab("reports")}>
              <FileText className="size-3.5" aria-hidden /> Reports
            </Button>
            {open.length > 0 && (
              <Button size="sm" variant="primary" onClick={() => onTab("alerts")}>
                Review {open.length} alert{open.length > 1 ? "s" : ""}
              </Button>
            )}
          </div>
        </div>
      </div>
      <dl className="grid grid-cols-2 border-t border-line sm:grid-cols-3 lg:grid-cols-6 [&>div]:border-line [&>div]:p-4 [&>div]:sm:px-5 max-lg:[&>div]:border-b lg:[&>div:not(:last-child)]:border-r sm:max-lg:[&>div:not(:nth-child(3n))]:border-r max-sm:[&>div:nth-child(odd)]:border-r">
        <div>
          <dt className="text-[12.5px] text-ink-3">Heart rate, {latest.fresh ? "latest" : `last ${latest.t ? ago(latest.t, cohort.now) : ""}`}</dt>
          <dd className="mt-1">
            <DeltaValue metric="hr" value={latest.hr} baseline={b.hr.mean} sd={b.hr.sd} flagged={flagged.has("hr")} size="lg" stale={!latest.fresh} />
          </dd>
        </div>
        <div>
          <dt className="flex items-center gap-1 text-[12.5px] text-ink-3">
            HRV, latest <SimTag />
          </dt>
          <dd className="mt-1">
            <DeltaValue sim={false} metric="hrv" value={latest.hrv} baseline={b.hrv.mean} sd={b.hrv.sd} flagged={flagged.has("hrv")} size="lg" stale={!latest.fresh} />
          </dd>
        </div>
        <div>
          <dt className="text-[12.5px] text-ink-3">Skin conductance, latest</dt>
          <dd className="mt-1">
            <DeltaValue metric="eda" value={latest.eda} baseline={b.eda.mean} sd={b.eda.sd} size="lg" stale={!latest.fresh} />
          </dd>
        </div>
        <div>
          <dt className="text-[12.5px] text-ink-3">Pattern episodes, 7 days</dt>
          <dd className="mt-1 text-[26px] font-semibold tracking-[-0.03em] text-ink tabular">{week.reduce((a, d) => a + d.episodes, 0)}</dd>
          <dd className="text-[11.5px] text-ink-3">{(week.reduce((a, d) => a + d.patternMinutes, 0) / 60).toFixed(1)} h in total</dd>
        </div>
        <div>
          <dt className="text-[12.5px] text-ink-3">Valid data, 7 days</dt>
          <dd className="mt-1 text-[26px] font-semibold tracking-[-0.03em] text-ink tabular">
            {validWeek.toFixed(0)}
            <span className="ml-1 text-[12px] font-normal text-ink-3">h</span>
          </dd>
          <dd className="text-[11.5px] text-ink-3">{(validWeek / 7).toFixed(1)} h per day</dd>
        </div>
        <div>
          <dt className="text-[12.5px] text-ink-3">GAD-7, latest</dt>
          <dd className="mt-1 text-[26px] font-semibold tracking-[-0.03em] text-ink tabular">{g ? g.score : "—"}</dd>
          <dd className="text-[11.5px] text-ink-3">{g ? `${bandFor("GAD-7", g.score).label}, ${ago(g.at, now)}` : "No result yet"}</dd>
        </div>
      </dl>
      {!b.established && (
        <div className="border-t border-line bg-amber-soft/50 px-5 py-3 text-[13px] text-amber">
          Baseline not yet established: fewer than 7 days of data. Comparisons use the data available so far.
        </div>
      )}
      {session?.role === "clinician" && p.live && (
        <div className="border-t border-line bg-teal-soft/40 px-5 py-2.5 text-[12.5px] text-teal-ink">
          This participant's wearable is the app's live simulator stream. Latest heart rate and skin conductance update in real time. <Pill tone="teal" live className="ml-1">Live</Pill>
        </div>
      )}
    </section>
  );
}
