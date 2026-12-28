import { useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { Search } from "lucide-react";
import { useCohort } from "../../data/cohort/hooks";
import { IDENTITIES, useApp } from "../../state/context";
import { Button, Dialog, PageHeader, Segmented, cx } from "../../components/ui";
import type { AlertKind, AlertStatus } from "../../data/cohort/model";
import { ALERT_KIND, Avatar, Section, when } from "./common";
import { AlertDetail } from "./AlertDetail";
import { StatusTag } from "./tabs/AlertsTab";

export function AlertsInbox() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const [params, setParams] = useSearchParams();
  const status = (params.get("status") as AlertStatus | "all") ?? "new";
  const kind = (params.get("kind") as AlertKind | "all") ?? "all";
  const [q, setQ] = useState("");
  const [sel, setSel] = useState<string | null>(null);
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [mobileOpen, setMobileOpen] = useState(false);
  const set = (k: string, v: string) => {
    const n = new URLSearchParams(params);
    n.set(k, v);
    setParams(n, { replace: true });
    setChecked(new Set());
  };
  const all = cohort.allAlerts();
  const counts = { new: 0, acknowledged: 0, resolved: 0, all: all.length } as Record<AlertStatus | "all", number>;
  for (const a of all) counts[a.status]++;
  const list = useMemo(() => {
    const t = q.trim().toLowerCase();
    return all.filter((a) => (status === "all" || a.status === status) && (kind === "all" || a.kind === kind) && (!t || cohort.patient(a.patientId)!.name.toLowerCase().includes(t) || a.patientId.toLowerCase().includes(t) || a.title.toLowerCase().includes(t)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [all, status, kind, q]);
  const picked = list.find((a) => a.id === sel) ?? list[0] ?? null;
  const allChecked = list.length > 0 && list.every((a) => checked.has(a.id));

  return (
    <div>
      <PageHeader title="Alert inbox" lede="Monitoring alerts across the cohort. Acknowledge to show you have seen an alert; resolve when nothing more is needed. Alerts are rule-based notifications, not clinical triage." />
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <div className="scrollbar-thin max-w-full overflow-x-auto">
          <Segmented
            label="Status"
            value={status}
            onChange={(v) => set("status", v)}
            options={[
              { value: "new", label: `New ${counts.new}` },
              { value: "acknowledged", label: `Acknowledged ${counts.acknowledged}` },
              { value: "resolved", label: `Resolved ${counts.resolved}` },
              { value: "all", label: `All ${counts.all}` },
            ]}
          />
        </div>
        <label className="flex items-center gap-2 text-[13px] text-ink-2">
          <span>Type</span>
          <select value={kind} onChange={(e) => set("kind", e.target.value)} className="h-9 rounded-[var(--radius-sm)] border border-line-strong bg-surface px-2 text-[13.5px] text-ink">
            <option value="all">All types</option>
            {(Object.keys(ALERT_KIND) as AlertKind[]).map((k) => (
              <option key={k} value={k}>
                {ALERT_KIND[k].label}
              </option>
            ))}
          </select>
        </label>
        <label className="relative min-w-[200px] flex-1 sm:max-w-xs">
          <span className="sr-only">Search alerts</span>
          <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-ink-3" aria-hidden />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Patient or alert" className="h-9 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface pr-3 pl-9 text-[14px] text-ink placeholder:text-ink-3" />
        </label>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
        <Section
          id="inbox"
          title={`${list.length} alert${list.length === 1 ? "" : "s"}`}
          aside={
            checked.size > 0 && (
              <div className="flex gap-2">
                <Button size="sm" variant="primary" onClick={() => { cohort.review([...checked], "acknowledged", IDENTITIES.clinician.name); setChecked(new Set()); }}>
                  Acknowledge {checked.size}
                </Button>
                <Button size="sm" onClick={() => { cohort.review([...checked], "resolved", IDENTITIES.clinician.name); setChecked(new Set()); }}>
                  Resolve {checked.size}
                </Button>
              </div>
            )
          }
        >
          {list.length === 0 ? (
            <p className="border-t border-line px-5 py-10 text-center text-[14px] text-ink-3">{status === "new" ? "Inbox clear. New alerts appear here as the rules fire." : "No alerts match these filters."}</p>
          ) : (
            <>
              <label className="flex items-center gap-3 border-y border-line bg-surface-2/50 px-5 py-2 text-[12.5px] text-ink-3">
                <input type="checkbox" className="size-4 accent-[var(--teal)]" checked={allChecked} onChange={() => setChecked(allChecked ? new Set() : new Set(list.map((a) => a.id)))} />
                Select all shown
              </label>
              <ul className="scrollbar-thin max-h-[760px] divide-y divide-line overflow-y-auto">
                {list.map((a) => {
                  const p = cohort.patient(a.patientId)!;
                  const K = ALERT_KIND[a.kind];
                  return (
                    <li key={a.id} className={cx("flex items-start gap-3 px-5 py-3", picked?.id === a.id && "bg-surface-2")}>
                      <input type="checkbox" aria-label={`Select ${a.title} for ${p.name}`} className="mt-2.5 size-4 shrink-0 accent-[var(--teal)]" checked={checked.has(a.id)} onChange={() => setChecked((s) => { const n = new Set(s); if (n.has(a.id)) n.delete(a.id); else n.add(a.id); return n; })} />
                      <button
                        type="button"
                        onClick={() => {
                          setSel(a.id);
                          if (matchMedia("(max-width: 1023px)").matches) setMobileOpen(true);
                        }}
                        className="flex min-w-0 flex-1 items-start gap-3 text-left"
                      >
                        <Avatar patient={p} size="sm" />
                        <span className="min-w-0 flex-1">
                          <span className="flex flex-wrap items-baseline gap-x-2">
                            <span className="text-[13.5px] font-medium text-ink">{p.name}</span>
                            <span className="text-[12px] text-ink-3">{K.label}</span>
                          </span>
                          <span className={cx("block text-[13.5px]", a.severity === "attention" ? "text-amber" : "text-ink-2")}>{a.title}</span>
                          <span className="block text-[12px] text-ink-3 tabular">{when(a.at, prefs.timeFormat)}</span>
                        </span>
                        <StatusTag a={a} />
                      </button>
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </Section>
        <div className="hidden lg:block">
          <div className="sticky top-28">
            <Section id="det" title="Alert detail">
              <div className="px-5 pb-5">{picked ? <AlertDetail a={picked} showPatient /> : <p className="text-[13.5px] text-ink-3">Select an alert to review it.</p>}</div>
            </Section>
          </div>
        </div>
      </div>
      <Dialog open={mobileOpen && Boolean(picked)} onClose={() => setMobileOpen(false)} title="Alert detail" wide>
        {picked && <AlertDetail a={picked} showPatient />}
      </Dialog>
    </div>
  );
}
