import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download } from "lucide-react";
import { useApp } from "../../state/context";
import { Button, Dialog, ErrorNotice, KeyValues, Mono, Notice, PageHeader, Panel, PanelHeader, Pill, Segmented, Skeleton } from "../../components/ui";
import { CoverageBar } from "./Sessions";
import { WITHHELD_REASONS, describe } from "../../domain/codes";
import { clock, date, dateTime, duration, humanize, share } from "../../lib/format";
import type { ExportJob } from "../../domain/contracts";
import { saveFile } from "../../lib/save";

export function SessionDetail() {
  const { id = "" } = useParams();
  const { source, prefs } = useApp();
  const session = useQuery({ queryKey: ["session", id], queryFn: () => source.rest.get_session(id) });
  const analytics = useQuery({ queryKey: ["analytics", id], queryFn: () => source.rest.get_session_analytics(id), retry: false });
  const [exporting, setExporting] = useState(false);
  const s = session.data;
  const a = analytics.data;

  return (
    <div>
      <Link to="/app/sessions" className="mb-4 inline-flex items-center gap-1.5 text-[13.5px] font-medium text-ink-2 hover:text-ink">
        <ArrowLeft className="size-4" aria-hidden /> All sessions
      </Link>
      {session.isLoading ? (
        <Skeleton className="h-24" />
      ) : session.error ? (
        <ErrorNotice error={session.error} onRetry={() => session.refetch()} />
      ) : s ? (
        <>
          <PageHeader
            title={`Session, ${date(s.first_received_at)}`}
            lede={`${clock(s.first_received_at, prefs.timeFormat)} to ${clock(s.last_received_at, prefs.timeFormat)}, ${duration(Date.parse(s.last_received_at) - Date.parse(s.first_received_at))}.${s.open ? " Still recording." : ""}`}
            actions={
              <>
                <Pill tone={s.origin === "device_live" ? "teal" : "amber"}>{s.origin === "simulated" ? "Simulated record set" : s.origin === "device_synthetic" ? "Synthetic test records" : "Device records"}</Pill>
                {/* Exports are a planned gateway operation, not served yet: the button says so instead of failing. */}
                <Button onClick={() => setExporting(true)} disabled={source.kind === "http"} title={source.kind === "http" ? "Export is not served by the gateway yet" : undefined}>
                  <Download className="size-4" aria-hidden />
                  {source.kind === "http" ? "Export (not served yet)" : "Export"}
                </Button>
              </>
            }
          />

          {a && (
            <Panel className="mb-5 border-amber/40 bg-amber-soft/40" aria-labelledby="lim">
              <PanelHeader id="lim" title="Read this with these limitations" />
              <ul className="list-disc space-y-1.5 px-5 pb-5 pl-10 text-[13.5px] leading-6 text-ink-2">
                {a.limitations.map((l) => (
                  <li key={l}>{l}</li>
                ))}
              </ul>
            </Panel>
          )}
          {analytics.error && (
            <div className="mb-5">
              <ErrorNotice error={analytics.error} />
              <p className="mt-2 text-[13px] text-ink-3">
                Analytics needs the analytics consent. <Link to="/app/settings#privacy" className="font-medium text-teal-ink hover:underline">Open privacy settings</Link>
              </p>
            </div>
          )}

          <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
            <Panel aria-labelledby="cov">
              <PanelHeader id="cov" title="Coverage" sub="Observed windows = valid + withheld + not ready." />
              <div className="px-5 pb-5">
                <CoverageBar c={s.coverage} showLegend />
                <KeyValues
                  className="mt-4"
                  rows={[
                    ["Expected windows", s.coverage.expected_windows?.toLocaleString() ?? "—"],
                    ["Observed windows", s.coverage.windows.observed.toLocaleString()],
                    ["Valid share of observed", share(s.coverage.valid_fraction_of_observed)],
                    ["Missing windows reported", s.coverage.missing_windows_reported.toLocaleString()],
                    ["Time not observed", duration(s.coverage.unobserved_ms)],
                    ["Connections", String(s.connections)],
                  ]}
                />
              </div>
            </Panel>

            <Panel aria-labelledby="pat">
              <PanelHeader id="pat" title="Stress-like pattern" sub="Smoothed decisions (4 of the last 5 windows above threshold)." />
              <div className="px-5 pb-5">
                {analytics.isLoading ? (
                  <Skeleton className="h-40" />
                ) : a ? (
                  <>
                    <div className="flex items-baseline gap-2 tabular">
                      <span className="text-[34px] leading-none font-semibold tracking-[-0.03em] text-ink">{a.positive_smoothed_windows.toLocaleString()}</span>
                      <span className="text-[14px] text-ink-3">of {s.coverage.windows.valid.toLocaleString()} valid windows ({share(a.positive_fraction_of_valid, 1)})</span>
                    </div>
                    <h3 className="mt-5 mb-1 text-[13px] font-semibold text-ink">Episodes</h3>
                    {a.alert_episodes.length === 0 ? (
                      <p className="text-[13.5px] text-ink-3">No stress-like pattern episodes.</p>
                    ) : (
                      <ul className="divide-y divide-line">
                        {a.alert_episodes.map((e) => (
                          <li key={e.first_device_seq} className="flex flex-wrap items-baseline justify-between gap-2 py-2 text-[13.5px] tabular">
                            <span className="text-ink">
                              {e.interval.earliest ? clock(e.interval.earliest, prefs.timeFormat) : "Unknown start"} to {clock(e.interval.latest, prefs.timeFormat)}
                            </span>
                            <span className="text-ink-3">
                              {e.windows} windows{e.interrupted_by !== "none" ? `, ended by ${humanize(e.interrupted_by).toLowerCase()}` : ""}
                            </span>
                          </li>
                        ))}
                      </ul>
                    )}
                    <p className="mt-3 text-[12.5px] leading-5 text-ink-3">An episode is a stretch where the model's output resembles the WESAD laboratory stressor response. It is not a diagnosis.</p>
                  </>
                ) : null}
              </div>
            </Panel>

            <Panel aria-labelledby="wr">
              <PanelHeader id="wr" title="Why windows were withheld" />
              <div className="px-5 pb-5">
                {a?.withheld_reasons.length ? (
                  <ul className="space-y-3">
                    {[...a.withheld_reasons].sort((x, y) => y.windows - x.windows).map((r) => {
                      const max = Math.max(...a.withheld_reasons.map((x) => x.windows));
                      return (
                        <li key={r.reason}>
                          <div className="mb-1 flex items-baseline justify-between text-[13.5px]">
                            <span className="text-ink">{describe(WITHHELD_REASONS, r.reason).title}</span>
                            <span className="text-ink-3 tabular">{r.windows}</span>
                          </div>
                          <div className="h-2 rounded-full bg-surface-2">
                            <div className="hatch h-full rounded-full bg-quiet-soft ring-1 ring-quiet/30" style={{ width: `${(r.windows / max) * 100}%` }} />
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="text-[13.5px] text-ink-3">{a ? "No withheld windows recorded." : "—"}</p>
                )}
              </div>
            </Panel>

            <Panel aria-labelledby="prov">
              <PanelHeader id="prov" title="Provenance" />
              <div className="px-5 pb-5">
                <KeyValues
                  rows={[
                    ["Record origin", humanize(s.origin)],
                    ["Session ID", <Mono key="s">{s.session_id}</Mono>],
                    ["Boot", <Mono key="b">{s.boot_id}</Mono>],
                    ["Hardware line", s.hardware_line],
                    ["Firmware", s.firmware_version],
                    ["Protocol", s.protocol_version],
                    ["Model identity", <Mono key="m">{s.model_identity}</Mono>],
                    ["Calibrations", a ? Object.entries(a.calibration_outcomes).map(([k, v]) => `${v} ${k}`).join(", ") || "None" : "—"],
                  ]}
                />
              </div>
            </Panel>
          </div>
          <ExportDialog open={exporting} onClose={() => setExporting(false)} sessionId={s.session_id} />
        </>
      ) : null}
    </div>
  );
}

function ExportDialog({ open, onClose, sessionId }: { open: boolean; onClose: () => void; sessionId: string }) {
  const { source } = useApp();
  const qc = useQueryClient();
  const consents = useQuery({ queryKey: ["consents"], queryFn: () => source.rest.list_consents(), enabled: open });
  const exportConsent = consents.data?.find((c) => c.purpose === "export");
  const [format, setFormat] = useState<"jsonl" | "csv">("jsonl");
  const [job, setJob] = useState<ExportJob | null>(null);
  const [saveNote, setSaveNote] = useState<string | null>(null);
  const create = useMutation({ mutationFn: () => source.rest.create_export({ format, include_synthetic: true, session_id: sessionId }), onSuccess: setJob });
  const grant = useMutation({ mutationFn: () => source.rest.grant_consent({ purpose: "export", policy_version: exportConsent?.policy_version ?? "export-1" }), onSuccess: () => qc.invalidateQueries({ queryKey: ["consents"] }) });

  useEffect(() => {
    if (!open) {
      setJob(null);
      setSaveNote(null);
      create.reset();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  useEffect(() => {
    if (!job || job.status === "ready" || job.status === "failed") return;
    const t = setTimeout(() => source.rest.get_export(job.export_id).then(setJob), 700);
    return () => clearTimeout(t);
  }, [job, source]);

  const download = async () => {
    if (!job) return;
    const blob = await source.rest.download_export(job.export_id);
    const outcome = await saveFile(blob, `auralis-synthetic-${sessionId}.${job.format}`);
    setSaveNote(outcome === "saved" ? "Saved. The file and every record in it are labelled synthetic." : "The download was declined.");
  };

  return (
    <Dialog open={open} onClose={onClose} title="Export this session">
      {exportConsent && exportConsent.status !== "granted" ? (
        <div className="space-y-4">
          <p className="text-[14px] leading-6 text-ink-2">Exporting creates a copy of your records outside the gateway. It needs your consent for export, which you can withdraw at any time in Privacy settings.</p>
          <Button variant="primary" onClick={() => grant.mutate()} disabled={grant.isPending}>
            {grant.isPending ? "Saving…" : "Allow export"}
          </Button>
        </div>
      ) : (
        <div className="space-y-4">
          <Notice tone="amber" title="Synthetic records">Every row and the file header are labelled as simulated. The file contains no device measurements or participant data.</Notice>
          <div>
            <div className="mb-2 text-[13px] font-medium text-ink">Format</div>
            <Segmented label="Export format" value={format} onChange={setFormat} options={[{ value: "jsonl", label: "JSON Lines" }, { value: "csv", label: "CSV" }]} />
          </div>
          {create.error && <ErrorNotice error={create.error} />}
          {!job ? (
            <Button variant="primary" onClick={() => create.mutate()} disabled={create.isPending}>
              {create.isPending ? "Requesting…" : "Create export"}
            </Button>
          ) : (
            <div className="rounded-[var(--radius-sm)] border border-line p-3 text-[13.5px]" aria-live="polite">
              <div className="flex items-center justify-between gap-3">
                <span className="font-medium text-ink">Export {humanize(job.status).toLowerCase()}</span>
                {job.status === "ready" && (
                  <Button size="sm" variant="primary" onClick={download}>
                    <Download className="size-4" aria-hidden /> Download
                  </Button>
                )}
              </div>
              {saveNote && <p className="mt-2 text-[12.5px] text-teal-ink">{saveNote}</p>}
              {job.status === "ready" && (
                <p className="mt-2 text-[12.5px] leading-5 break-all text-ink-3">
                  {job.records?.toLocaleString()} records. SHA-256 <Mono>{job.sha256}</Mono>. Link expires {dateTime(job.expires_at)}.
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </Dialog>
  );
}
