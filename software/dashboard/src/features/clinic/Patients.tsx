import { useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { ArrowDown, ArrowUp, Search } from "lucide-react";
import { useCohort, useLatest } from "../../data/cohort/hooks";
import { PageHeader, Segmented, cx } from "../../components/ui";
import { MiniBars } from "../../components/charts/Charts";
import { bandFor, INSTRUMENTS } from "../../data/cohort/instruments";
import type { Patient } from "../../data/cohort/model";
import type { CohortStore } from "../../data/cohort/store";
import { Avatar, DeltaValue, StatusPill, ago, flaggedMetrics, last7, openAlerts } from "./common";

type Filter = "all" | "attention" | "streaming" | "offline" | "pending";
type Sort = "attention" | "name" | "sync" | "patterns";

function matches(store: CohortStore, p: Patient, f: Filter): boolean {
  const s = store.status(p.id);
  if (f === "attention") return openAlerts(store, p.id).length > 0;
  if (f === "streaming") return s === "live" || s === "monitoring";
  if (f === "offline") return s === "offline";
  if (f === "pending") return s === "baseline_pending";
  return true;
}

export function PatientList() {
  const cohort = useCohort();
  const [params, setParams] = useSearchParams();
  const [q, setQ] = useState(params.get("q") ?? "");
  const filter = (params.get("filter") as Filter) ?? "all";
  const view = (params.get("view") as "vitals" | "activity") ?? "vitals";
  const [sort, setSort] = useState<{ by: Sort; dir: 1 | -1 }>({ by: "attention", dir: 1 });
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(params);
    n.set(k, v);
    setParams(n, { replace: true });
  };

  const counts = useMemo(() => {
    const c: Record<Filter, number> = { all: 0, attention: 0, streaming: 0, offline: 0, pending: 0 };
    for (const p of cohort.patients) for (const f of Object.keys(c) as Filter[]) if (matches(cohort, p, f)) c[f]++;
    return c;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version]);

  const rows = useMemo(() => {
    const t = q.trim().toLowerCase();
    const list = cohort.patients.filter((p) => matches(cohort, p, filter) && (!t || p.name.toLowerCase().includes(t) || p.id.toLowerCase().includes(t) || p.program.toLowerCase().includes(t)));
    const key = (p: Patient): number | string => {
      if (sort.by === "name") return p.name;
      if (sort.by === "sync") return -cohort.lastSyncAt(p.id);
      if (sort.by === "patterns") return -last7(cohort, p.id).reduce((a, d) => a + d.episodes, 0);
      const open = openAlerts(cohort, p.id);
      return -(open.filter((a) => a.severity === "attention").length * 10 + open.length);
    };
    return list.sort((a, b) => {
      const ka = key(a);
      const kb = key(b);
      return (ka < kb ? -1 : ka > kb ? 1 : a.name.localeCompare(b.name)) * sort.dir;
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version, q, filter, sort]);

  const sortBtn = (by: Sort, label: string) => (
    <button type="button" onClick={() => setSort((s) => ({ by, dir: s.by === by ? ((-s.dir) as 1 | -1) : 1 }))} className={cx("inline-flex items-center gap-1 font-medium", sort.by === by ? "text-ink" : "text-ink-3 hover:text-ink")} aria-label={`Sort by ${label}`}>
      {label}
      {sort.by === by && (sort.dir === 1 ? <ArrowDown className="size-3" aria-hidden /> : <ArrowUp className="size-3" aria-hidden />)}
    </button>
  );

  return (
    <div>
      <PageHeader title="Patients" lede={`${cohort.patients.length} fictional participants across Pilot cohorts A and B. Latest values are compared with each participant's own baseline.`} />

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <label className="relative min-w-[240px] flex-1 sm:max-w-sm">
          <span className="sr-only">Search patients</span>
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-ink-3" aria-hidden />
          <input
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              set("q", e.target.value);
            }}
            placeholder="Search by name, ID or cohort"
            className="h-10 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface pr-3 pl-9 text-[14px] text-ink placeholder:text-ink-3"
          />
        </label>
        <div className="scrollbar-thin -mx-1 max-w-full overflow-x-auto px-1">
          <Segmented
            label="Filter patients"
            value={filter}
            onChange={(v) => set("filter", v)}
            options={[
              { value: "all", label: `All ${counts.all}` },
              { value: "attention", label: `Need review ${counts.attention}` },
              { value: "streaming", label: `Streaming ${counts.streaming}` },
              { value: "offline", label: `Offline ${counts.offline}` },
              { value: "pending", label: `New ${counts.pending}` },
            ]}
          />
        </div>
        <div className="ml-auto">
          <Segmented label="Table view" value={view} onChange={(v) => set("view", v)} options={[{ value: "vitals", label: "Vitals" }, { value: "activity", label: "Activity" }]} />
        </div>
      </div>

      <div className="overflow-hidden rounded-[var(--radius-md)] border border-line bg-surface">
        {rows.length === 0 ? (
          <p className="px-5 py-10 text-center text-[14px] text-ink-3">No participants match. Clear the search or choose another filter.</p>
        ) : (
          <>
            <div className="hidden lg:block">
              <table className="w-full text-left text-[13.5px]">
                <caption className="sr-only">Participants, {view} view</caption>
                <thead className="border-b border-line bg-surface-2/50 text-[12.5px] text-ink-3">
                  {view === "vitals" ? (
                    <tr>
                      <th scope="col" className="py-2.5 pr-3 pl-5">{sortBtn("name", "Participant")}</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Status</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Heart rate</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">HRV</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Skin conductance</th>
                      <th scope="col" className="px-3 py-2.5">{sortBtn("patterns", "Patterns, 7 days")}</th>
                      <th scope="col" className="px-3 py-2.5">{sortBtn("sync", "Last sync")}</th>
                      <th scope="col" className="py-2.5 pr-5 pl-3">{sortBtn("attention", "Open alerts")}</th>
                    </tr>
                  ) : (
                    <tr>
                      <th scope="col" className="py-2.5 pr-3 pl-5">{sortBtn("name", "Participant")}</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Programme</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Valid data, 7 days</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Last check-in</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Latest GAD-7</th>
                      <th scope="col" className="px-3 py-2.5 font-medium">Next questionnaire</th>
                      <th scope="col" className="py-2.5 pr-5 pl-3">{sortBtn("attention", "Open alerts")}</th>
                    </tr>
                  )}
                </thead>
                <tbody>{rows.map((p) => (view === "vitals" ? <VitalsRow key={p.id} p={p} /> : <ActivityRow key={p.id} p={p} />))}</tbody>
              </table>
            </div>
            <ul className="divide-y divide-line lg:hidden">
              {rows.map((p) => (
                <MobileRow key={p.id} p={p} />
              ))}
            </ul>
          </>
        )}
      </div>
      <p className="mt-3 text-[12.5px] text-ink-3">Values are from the most recent valid 5-minute period; grey values marked "older reading" are more than 2 hours old. Amber differences are more than 1.5 standard deviations from the participant's baseline. HRV is simulated.</p>
    </div>
  );
}

function useRow(p: Patient) {
  const cohort = useCohort();
  const nav = useNavigate();
  const latest = useLatest(p.id);
  const pd = cohort.get(p.id);
  return { cohort, nav, latest, pd, b: pd.baseline, status: cohort.status(p.id), open: openAlerts(cohort, p.id), flagged: flaggedMetrics(cohort, p.id), week: last7(cohort, p.id) };
}

function NameCell({ p }: { p: Patient }) {
  return (
    <td className="py-3 pr-3 pl-5">
      <Link to={`/clinic/patients/${p.id}`} className="flex items-center gap-3 rounded-md">
        <Avatar patient={p} />
        <span className="min-w-0">
          <span className="block truncate font-medium text-ink">{p.name}</span>
          <span className="block text-[12px] text-ink-3 tabular">
            {p.id}, {p.age} {p.sex === "Female" ? "F" : "M"}
          </span>
        </span>
      </Link>
    </td>
  );
}

function AlertCount({ n, attention }: { n: number; attention: boolean }) {
  if (!n) return <span className="text-ink-3">None</span>;
  return <span className={cx("inline-flex min-w-7 justify-center rounded-full px-2 py-0.5 text-[12.5px] font-semibold tabular", attention ? "bg-amber-soft text-amber" : "bg-quiet-soft text-ink-2")}>{n}</span>;
}

function VitalsRow({ p }: { p: Patient }) {
  const { nav, latest, b, status, open, flagged, week, cohort } = useRow(p);
  return (
    <tr className="cursor-pointer border-b border-line last:border-0 hover:bg-surface-2/60" onClick={(e) => (e.target as HTMLElement).closest("a") || nav(`/clinic/patients/${p.id}`)}>
      <NameCell p={p} />
      <td className="px-3 py-3">
        <StatusPill status={status} />
      </td>
      <td className="px-3 py-3">
        <DeltaValue stale={!latest.fresh} metric="hr" value={latest.hr} baseline={b.hr.mean} sd={b.hr.sd} flagged={flagged.has("hr")} />
      </td>
      <td className="px-3 py-3">
        <DeltaValue stale={!latest.fresh} metric="hrv" value={latest.hrv} baseline={b.hrv.mean} sd={b.hrv.sd} flagged={flagged.has("hrv")} />
      </td>
      <td className="px-3 py-3">
        <DeltaValue stale={!latest.fresh} metric="eda" value={latest.eda} baseline={b.eda.mean} sd={b.eda.sd} />
      </td>
      <td className="px-3 py-3">
        <div className="flex items-center gap-2">
          <MiniBars values={week.map((d) => (d.wornMinutes ? d.episodes : null))} tone="amber" className="h-6 w-20" />
          <span className="text-ink tabular">{week.reduce((a, d) => a + d.episodes, 0)}</span>
        </div>
      </td>
      <td className={cx("px-3 py-3 tabular", status === "offline" ? "text-red" : "text-ink-2")}>{ago(latest.source === "live" ? latest.t : cohort.lastSyncAt(p.id), Date.now())}</td>
      <td className="py-3 pr-5 pl-3">
        <AlertCount n={open.length} attention={open.some((a) => a.severity === "attention")} />
      </td>
    </tr>
  );
}

function ActivityRow({ p }: { p: Patient }) {
  const { nav, cohort, open, week } = useRow(p);
  const sym = cohort.symptoms(p.id)[0];
  const gad = cohort.questionnaires(p.id).filter((x) => x.instrument === "GAD-7");
  const g = gad[gad.length - 1];
  const prev = gad[gad.length - 2];
  const next = g ? g.at + 14 * 86400_000 : null;
  const due = next !== null && next < cohort.now;
  return (
    <tr className="cursor-pointer border-b border-line last:border-0 hover:bg-surface-2/60" onClick={(e) => (e.target as HTMLElement).closest("a") || nav(`/clinic/patients/${p.id}?tab=questionnaires`)}>
      <NameCell p={p} />
      <td className="px-3 py-3 text-ink-2">
        {p.program}
        <div className="text-[12px] text-ink-3">{p.clinician}</div>
      </td>
      <td className="px-3 py-3">
        <div className="flex items-center gap-2">
          <MiniBars values={week.map((d) => d.validMinutes / 60)} className="h-6 w-20" />
          <span className="text-ink tabular">{(week.reduce((a, d) => a + d.validMinutes, 0) / 60 / 7).toFixed(1)} h/day</span>
        </div>
      </td>
      <td className="px-3 py-3 text-ink-2">{sym ? <>{ago(sym.at, Date.now())}<div className="max-w-[16ch] truncate text-[12px] text-ink-3">{sym.symptoms.join(", ")}</div></> : "None"}</td>
      <td className="px-3 py-3">
        {g ? (
          <span className="tabular">
            <span className="font-semibold text-ink">{g.score}</span> <span className="text-[12px] text-ink-3">{bandFor("GAD-7", g.score).label}</span>
            {prev && <span className={cx("ml-1 text-[12px]", g.score - prev.score >= 5 ? "text-amber" : "text-ink-3")}>{g.score - prev.score >= 0 ? "+" : "−"}{Math.abs(g.score - prev.score)}</span>}
          </span>
        ) : (
          <span className="text-ink-3">Not yet</span>
        )}
      </td>
      <td className={cx("px-3 py-3 tabular", due ? "text-amber" : "text-ink-2")}>{next ? (due ? "GAD-7 overdue" : `GAD-7 ${new Date(next).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`) : "—"}</td>
      <td className="py-3 pr-5 pl-3">
        <AlertCount n={open.length} attention={open.some((a) => a.severity === "attention")} />
      </td>
    </tr>
  );
}

function MobileRow({ p }: { p: Patient }) {
  const { latest, b, status, open, week } = useRow(p);
  return (
    <li>
      <Link to={`/clinic/patients/${p.id}`} className="block px-4 py-3.5">
        <div className="flex items-center gap-3">
          <Avatar patient={p} />
          <div className="min-w-0 flex-1">
            <div className="flex items-baseline justify-between gap-2">
              <span className="truncate font-medium text-ink">{p.name}</span>
              <AlertCount n={open.length} attention={open.some((a) => a.severity === "attention")} />
            </div>
            <div className="text-[12px] text-ink-3 tabular">
              {p.id}, {p.age} {p.sex === "Female" ? "F" : "M"}
            </div>
          </div>
        </div>
        <div className="mt-3 grid grid-cols-3 gap-2">
          <DeltaValue label stale={!latest.fresh} metric="hr" value={latest.hr} baseline={b.hr.mean} sd={b.hr.sd} />
          <DeltaValue label stale={!latest.fresh} metric="hrv" value={latest.hrv} baseline={b.hrv.mean} sd={b.hrv.sd} />
          <DeltaValue label stale={!latest.fresh} metric="eda" value={latest.eda} baseline={b.eda.mean} sd={b.eda.sd} />
        </div>
        <div className="mt-2.5 flex items-center justify-between gap-2">
          <StatusPill status={status} />
          <span className="text-[12px] text-ink-3 tabular">{week.reduce((a, d) => a + d.episodes, 0)} patterns in 7 days</span>
        </div>
      </Link>
    </li>
  );
}

export { INSTRUMENTS };
