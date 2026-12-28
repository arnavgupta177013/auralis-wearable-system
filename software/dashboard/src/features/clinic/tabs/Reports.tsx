import { useMemo, useState } from "react";
import { Download } from "lucide-react";
import { useCohort } from "../../../data/cohort/hooks";
import { Button, cx } from "../../../components/ui";
import { Section } from "../common";
import { buildReport, reportMarkdown, weeks, type PatientReport } from "../reports";
import { saveFile } from "../../../lib/save";
import { RangeControl } from "../common";
import { rangeFor, type Range } from "../../../data/cohort/store";

export function ReportsTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const ws = useMemo(() => weeks(cohort, 8), [cohort]);
  const [sel, setSel] = useState<{ from: number; to: number }>(ws[0]!);
  const [custom, setCustom] = useState<Range>(rangeFor("30d", cohort.now));
  const report = useMemo(() => buildReport(cohort, pid, sel.from, sel.to), [cohort, cohort.version, pid, sel]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[300px_minmax(0,1fr)]">
      <Section id="rl" title="Weekly reports" sub="Monday to Sunday. The current week runs to now.">
        <ul className="divide-y divide-line border-t border-line">
          {ws.map((w, i) => {
            const r = buildReport(cohort, pid, w.from, w.to);
            const active = sel.from === w.from && sel.to === w.to;
            return (
              <li key={w.from}>
                <button type="button" aria-current={active} onClick={() => setSel(w)} className={cx("flex w-full items-center justify-between gap-3 px-5 py-3 text-left hover:bg-surface-2/60", active && "bg-surface-2")}>
                  <span>
                    <span className="block text-[13.5px] font-medium text-ink">{i === 0 ? "This week" : `Week of ${new Date(w.from).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`}</span>
                    <span className="block text-[12px] text-ink-3 tabular">
                      {r.rows[1]!.value} episodes, {r.rows[0]!.value} valid
                    </span>
                  </span>
                  {r.rows.some((x) => x.flag) && <span className="rounded-full bg-amber-soft px-2 py-0.5 text-[11.5px] text-amber">Review</span>}
                </button>
              </li>
            );
          })}
        </ul>
        <div className="border-t border-line px-5 py-4">
          <div className="mb-2 text-[13px] font-medium text-ink">Custom period</div>
          <RangeControl range={custom} onChange={setCustom} now={cohort.now} presets={["7d", "30d", "90d"]} />
          <Button size="sm" className="mt-3" onClick={() => setSel({ from: custom.from, to: custom.to })}>
            Build report
          </Button>
        </div>
      </Section>
      <ReportView r={report} />
    </div>
  );
}

export function ReportView({ r }: { r: PatientReport }) {
  const [saved, setSaved] = useState<string | null>(null);
  return (
    <Section
      id="rv"
      title="Monitoring report"
      sub={r.title}
      aside={
        <Button
          size="sm"
          onClick={async () => {
            const out = await saveFile(new Blob([reportMarkdown(r)], { type: "text/markdown" }), `auralis-report-${r.pid}-${new Date(r.from).toISOString().slice(0, 10)}.md`);
            setSaved(out === "saved" ? "Report saved." : "Download declined.");
          }}
        >
          <Download className="size-3.5" aria-hidden /> Download
        </Button>
      }
    >
      <div className="px-5 pb-5">
        <p className="mb-4 rounded-[var(--radius-sm)] bg-amber-soft/60 px-3 py-2 text-[12.5px] text-amber">Synthetic data for a fictional participant. Patterns are model detections, not diagnoses. HRV is simulated.</p>
        <div className="scrollbar-thin overflow-x-auto" tabIndex={0} role="region" aria-label="Report measures">
          <table className="w-full min-w-[520px] text-left text-[13.5px] tabular">
            <thead className="text-[12.5px] text-ink-3">
              <tr className="border-b border-line">
                <th scope="col" className="py-2 font-medium">Measure</th>
                <th scope="col" className="py-2 font-medium">This period</th>
                <th scope="col" className="py-2 font-medium">Previous period</th>
                <th scope="col" className="py-2 font-medium">Change</th>
              </tr>
            </thead>
            <tbody>
              {r.rows.map((x) => (
                <tr key={x.label} className="border-b border-line last:border-0">
                  <th scope="row" className="py-2.5 pr-3 font-medium text-ink">{x.label}</th>
                  <td className="py-2.5 pr-3 text-ink">{x.value}</td>
                  <td className="py-2.5 pr-3 text-ink-3">{x.prev}</td>
                  <td className={cx("py-2.5", x.flag ? "font-medium text-amber" : "text-ink-2")}>
                    {x.change}
                    {x.flag && " review"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-5 sm:grid-cols-3">
          <div>
            <h3 className="text-[13px] font-semibold text-ink">Questionnaires</h3>
            <ul className="mt-1.5 space-y-1 text-[13px] text-ink-2">
              {r.questionnaires.length ? r.questionnaires.map((q) => <li key={q.label}>{q.label}: <span className="text-ink">{q.value}</span></li>) : <li className="text-ink-3">None in this period</li>}
            </ul>
          </div>
          <div>
            <h3 className="text-[13px] font-semibold text-ink">Alerts</h3>
            <p className="mt-1.5 text-[13px] text-ink-2">
              {r.alerts.total} raised, {r.alerts.open} open
            </p>
            <ul className="mt-1 space-y-0.5 text-[12.5px] text-ink-3">
              {Object.entries(r.alerts.kinds).map(([k, n]) => (
                <li key={k}>
                  {k.replace(/_/g, " ")}: {n}
                </li>
              ))}
            </ul>
          </div>
          <div>
            <h3 className="text-[13px] font-semibold text-ink">Check-ins</h3>
            <p className="mt-1.5 text-[13px] text-ink-2">{r.symptoms} logged</p>
            {r.topSymptoms.length > 0 && <p className="mt-1 text-[12.5px] text-ink-3">Most reported: {r.topSymptoms.join(", ")}</p>}
          </div>
        </div>
        {saved && (
          <p className="mt-4 text-[12.5px] text-teal-ink" role="status">
            {saved}
          </p>
        )}
      </div>
    </Section>
  );
}
