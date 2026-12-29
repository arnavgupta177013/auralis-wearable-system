import { useMemo } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useApp } from "../../state/context";
import { useHistoryOrigin } from "../../data/gatewayHistory";
import { ErrorNotice, PageHeader, Panel, PanelHeader, Pill, Skeleton, ButtonLink, cx } from "../../components/ui";
import type { Coverage, TrendBucket } from "../../domain/contracts";
import { DASH, clock, date, duration, share } from "../../lib/format";

export function Sessions() {
  const { source, prefs, deviceId } = useApp();
  // Backend mode: the sessions of the origin on screen (the gateway lists device_live unless another is named).
  const origin = useHistoryOrigin();
  const named = source.kind === "http" && origin !== "device_live" ? origin : undefined;
  const list = useQuery({ queryKey: ["sessions", named ?? "default"], queryFn: () => source.rest.list_sessions(named ? { origin: named } : {}), refetchInterval: 15000 });
  const trends = useQuery({ queryKey: ["trends", 14, deviceId, origin], queryFn: () => source.rest.get_trends({ days: 14, device_id: deviceId ?? undefined, origin }), enabled: source.kind === "mock" || Boolean(deviceId) });
  const historyLabel = source.kind === "mock" ? "Synthetic history" : origin === "device_live" ? "Device records" : origin === "device_synthetic" ? "Synthetic test records" : "Simulated records";

  return (
    <div>
      <PageHeader title="Sessions" lede="Each recording session is one continuous boot of the wearable. Shares are always of valid windows; windows that were withheld, not ready or never received are counted separately, not as calm." />

      <Panel className="mb-5" aria-labelledby="tr">
        <PanelHeader id="tr" title="Last 14 days" sub="Valid wear time per day, and the share of valid windows that were part of a smoothed pattern." aside={<Pill tone={source.kind === "http" && origin === "device_live" ? "teal" : "amber"}>{historyLabel}</Pill>} />
        <div className="px-5 pb-5">
          {source.kind === "http" && !deviceId ? <p className="text-[13.5px] text-ink-3">The trend appears once a wearable is registered.</p> : trends.isLoading ? <Skeleton className="h-56" /> : trends.error ? <ErrorNotice error={trends.error} onRetry={() => trends.refetch()} /> : trends.data ? <TrendChart buckets={trends.data} goalHours={prefs.wearGoalHours} /> : null}
        </div>
      </Panel>

      <Panel aria-labelledby="sl">
        <PanelHeader id="sl" title="Recording sessions" sub={list.data ? `${list.data.items.length} sessions` : undefined} />
        {list.isLoading ? (
          <div className="space-y-2 px-5 pb-5">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-14" />
            ))}
          </div>
        ) : list.error ? (
          <div className="px-5 pb-5">
            <ErrorNotice error={list.error} onRetry={() => list.refetch()} />
          </div>
        ) : !list.data?.items.length ? (
          <div className="px-5 pb-8 text-[14px] text-ink-3">No sessions yet. Sessions appear here once the wearable has streamed through the gateway.</div>
        ) : (
          <>
          <ul className="divide-y divide-line border-t border-line sm:hidden">
            {list.data.items.map((s) => (
              <li key={s.session_id}>
                <Link to={`/app/sessions/${s.session_id}`} className="block px-5 py-4 active:bg-surface-2">
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="font-medium text-ink">{date(s.first_received_at)}{s.open && <span className="ml-2 text-[12.5px] font-normal text-teal-ink">Recording</span>}</span>
                    <span className="text-[13px] text-ink-3 tabular">{duration(Date.parse(s.last_received_at) - Date.parse(s.first_received_at))}</span>
                  </div>
                  <div className="mt-2.5"><CoverageBar c={s.coverage} /></div>
                  <div className="mt-2 text-[12.5px] text-ink-3 tabular">{clock(s.first_received_at, prefs.timeFormat)}. Valid {share(s.coverage.valid_fraction_of_observed)} of observed windows.{s.origin === "device_live" ? "" : s.origin === "device_synthetic" ? " Synthetic test." : " Simulated."}</div>
                </Link>
              </li>
            ))}
          </ul>
          <div className="scrollbar-thin hidden overflow-x-auto sm:block" tabIndex={0} role="region" aria-label="Recording sessions table">
            <table className="w-full min-w-[760px] text-left text-[13.5px] tabular">
              <caption className="sr-only">Recording sessions, newest first</caption>
              <thead className="text-[12.5px] text-ink-3">
                <tr className="border-y border-line">
                  <th scope="col" className="px-5 py-2 font-medium">Started</th>
                  <th scope="col" className="px-3 py-2 font-medium">Length</th>
                  <th scope="col" className="w-[34%] px-3 py-2 font-medium">Coverage</th>
                  <th scope="col" className="px-3 py-2 font-medium">Valid</th>
                  <th scope="col" className="px-3 py-2 font-medium">Source</th>
                  <th scope="col" className="px-5 py-2 font-medium"><span className="sr-only">Open</span></th>
                </tr>
              </thead>
              <tbody>
                {list.data.items.map((s) => {
                  const len = Date.parse(s.last_received_at) - Date.parse(s.first_received_at);
                  return (
                    <tr key={s.session_id} className="border-b border-line last:border-0 hover:bg-surface-2/60">
                      <td className="px-5 py-3">
                        <div className="font-medium text-ink">{date(s.first_received_at)}</div>
                        <div className="text-[12.5px] text-ink-3">{clock(s.first_received_at, prefs.timeFormat)}{s.open && ", recording now"}</div>
                      </td>
                      <td className="px-3 py-3 text-ink-2">{duration(len)}</td>
                      <td className="px-3 py-3">
                        <CoverageBar c={s.coverage} />
                      </td>
                      <td className="px-3 py-3 text-ink-2">{share(s.coverage.valid_fraction_of_observed)}</td>
                      <td className="px-3 py-3">
                        <Pill tone="amber" icon={false}>{s.origin === "simulated" ? "Simulated" : s.origin === "device_synthetic" ? "Synthetic test" : "Device"}</Pill>
                      </td>
                      <td className="px-5 py-3 text-right">
                        <Link to={`/app/sessions/${s.session_id}`} className="font-medium text-teal-ink hover:underline">
                          Details<span className="sr-only"> for session started {date(s.first_received_at)}</span>
                        </Link>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          </>
        )}
      </Panel>
    </div>
  );
}

export function CoverageBar({ c, showLegend }: { c: Coverage; showLegend?: boolean }) {
  const total = Math.max(c.expected_windows ?? 0, c.windows.observed + c.missing_windows_reported, 1);
  const seg = [
    { n: c.windows.valid, cls: "bg-teal", label: "Valid" },
    { n: c.windows.withheld, cls: "hatch bg-quiet-soft", label: "Withheld" },
    { n: c.windows.not_ready, cls: "bg-quiet/45", label: "Not ready" },
    { n: Math.max(0, total - c.windows.observed), cls: "border border-dashed border-line-strong bg-surface", label: "Not received" },
  ];
  const text = seg.map((s) => `${s.label} ${s.n}`).join(", ");
  return (
    <div>
      <div className="flex h-2.5 w-full gap-px overflow-hidden rounded-full" role="img" aria-label={`Window coverage: ${text}`}>
        {seg.map((s) => (s.n > 0 ? <span key={s.label} className={cx("h-full", s.cls)} style={{ width: `${(s.n / total) * 100}%` }} /> : null))}
      </div>
      {showLegend && (
        <ul className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-[12.5px] text-ink-3">
          {seg.map((s) => (
            <li key={s.label} className="flex items-center gap-2 tabular">
              <span className={cx("inline-block h-2.5 w-3 rounded-[2px]", s.cls)} aria-hidden />
              {s.label} <span className="text-ink">{s.n.toLocaleString()}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

function TrendChart({ buckets, goalHours }: { buckets: TrendBucket[]; goalHours: number }) {
  const rows = useMemo(
    () =>
      buckets.map((b) => ({
        b,
        hours: (b.windows.valid * 5) / 3600,
        label: new Date(b.start).toLocaleDateString(undefined, { weekday: "short", day: "numeric" }),
        day: String(new Date(b.start).getDate()),
      })),
    [buckets],
  );
  const maxH = Math.max(goalHours * 1.25, ...rows.map((r) => r.hours), 1);
  const maxShare = Math.max(0.15, ...rows.map((r) => r.b.positive_fraction_of_valid ?? 0));
  const met = rows.filter((r) => r.hours >= goalHours).length;
  return (
    <div>
      <div className="grid grid-cols-[48px_minmax(0,1fr)] gap-x-2">
        <div className="relative h-36 text-right text-[11px] text-ink-3 tabular">
          <span className="absolute top-0 right-0">{maxH.toFixed(1)} h</span>
          <span className="absolute right-0 bottom-0">0</span>
        </div>
        <div className="relative h-36 border-b border-line">
          <div className="pointer-events-none absolute inset-x-0 z-10 border-t border-dashed border-ink-3/60" style={{ bottom: `${(goalHours / maxH) * 100}%` }}>
            <span className="absolute -top-5 right-0 bg-surface pl-1 text-[11px] text-ink-3">Goal {goalHours} h</span>
          </div>
          <div className="absolute inset-0 grid items-end gap-1.5" style={{ gridTemplateColumns: `repeat(${rows.length}, minmax(0,1fr))` }}>
            {rows.map((r) => (
              <div key={r.b.start} className="flex h-full items-end justify-center">
                {r.b.windows.observed === 0 ? (
                  <span className="mb-0.5 h-1 w-full max-w-7 rounded-sm border border-dashed border-line-strong" title="Not worn" />
                ) : (
                  <span className={cx("w-full max-w-7 rounded-t-[3px]", r.hours >= goalHours ? "bg-teal" : "bg-teal/35")} style={{ height: `${Math.max(2, (r.hours / maxH) * 100)}%` }} />
                )}
              </div>
            ))}
          </div>
        </div>
        <div className="pt-3 text-right text-[11px] leading-4 text-ink-3">Pattern share</div>
        <div className="grid h-14 items-end gap-1.5 pt-3" style={{ gridTemplateColumns: `repeat(${rows.length}, minmax(0,1fr))` }}>
          {rows.map((r) => (
            <div key={r.b.start} className="flex h-full items-end justify-center">
              {r.b.positive_fraction_of_valid === null ? (
                <span className="text-[11px] text-ink-3" title="No valid windows">{DASH}</span>
              ) : (
                <span className="w-full max-w-7 rounded-t-[3px] bg-amber" style={{ height: `${Math.max(3, (r.b.positive_fraction_of_valid / maxShare) * 100)}%` }} />
              )}
            </div>
          ))}
        </div>
        <div />
        <div className="mt-2 grid gap-1.5 text-center text-[11px] text-ink-3" style={{ gridTemplateColumns: `repeat(${rows.length}, minmax(0,1fr))` }}>
          {rows.map((r, i) => (
            <span key={r.b.start} className="overflow-visible whitespace-nowrap tabular sm:truncate">
              <span className="sm:hidden">{i % 2 === 0 ? r.day : ""}</span>
              <span className="hidden sm:inline">{r.label}</span>
            </span>
          ))}
        </div>
      </div>
      <p className="mt-4 text-[13px] leading-5 text-ink-2">
        Wear-time goal met on {met} of {rows.length} days. Days without any valid window show a dash for pattern share, not zero. Pattern share is the fraction of valid windows that were part of a smoothed model pattern; it is not a stress level.
      </p>
      <div className="sr-only">
      <table>
        <caption>Daily valid wear time and pattern share</caption>
        <thead>
          <tr>
            <th>Day</th>
            <th>Valid wear time</th>
            <th>Pattern share of valid windows</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.b.start}>
              <td>{r.label}</td>
              <td>{r.b.windows.observed ? `${r.hours.toFixed(1)} hours` : "not worn"}</td>
              <td>{share(r.b.positive_fraction_of_valid, 1)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
      <div className="mt-3">
        <ButtonLink to="/app/settings#goal" size="sm" variant="ghost">
          Change wear-time goal
        </ButtonLink>
      </div>
    </div>
  );
}
