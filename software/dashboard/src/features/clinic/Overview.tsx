import { useCallback, useMemo } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { EChartsCoreOption } from "echarts/core";
import { ArrowUpRight, ClipboardList, MessageSquareText, RefreshCw } from "lucide-react";
import { useCohort } from "../../data/cohort/hooks";
import { useApp, IDENTITIES } from "../../state/context";
import { CohortCoverage, MiniBars } from "../../components/charts/Charts";
import { EChart, type ChartTokens } from "../../components/Chart";
import { Button, ButtonLink, Pill, cx } from "../../components/ui";
import { ALERT_KIND, Avatar, Section, StatusPill, ago, openAlerts, when } from "./common";
import { addDays, isoDate, localDay } from "../../data/cohort/generate";
import type { Alert } from "../../data/cohort/model";

const DAY = 86400_000;

function groupTitles(open: { title: string; severity: string }[]) {
  const m = new Map<string, { title: string; n: number; attention: boolean }>();
  for (const a of open) {
    const g = m.get(a.title) ?? { title: a.title, n: 0, attention: false };
    g.n++;
    g.attention ||= a.severity === "attention";
    m.set(a.title, g);
  }
  return [...m.values()];
}

export function ClinicOverview() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const nav = useNavigate();
  const now = cohort.now;
  const me = IDENTITIES.clinician;

  const stats = useMemo(() => {
    const ps = cohort.patients;
    const status = ps.map((p) => ({ p, s: cohort.status(p.id), last: cohort.lastSyncAt(p.id) }));
    const active = status.filter((x) => x.s === "live" || x.s === "monitoring").length;
    const recent24 = ps.filter((p) => { const l = cohort.latest(p.id); return l !== null && now - l.t < DAY; }).length;
    const enrolled30 = ps.filter((p) => Date.parse(p.enrolledAt + "T00:00:00") > now - 30 * DAY).length;
    const queue = ps
      .map((p) => ({ p, open: openAlerts(cohort, p.id), status: cohort.status(p.id), last: cohort.lastSyncAt(p.id) }))
      .filter((x) => x.open.length > 0)
      .sort((a, b) => (b.open.some((x) => x.severity === "attention") ? 1 : 0) - (a.open.some((x) => x.severity === "attention") ? 1 : 0) || b.open.length - a.open.length || b.open[0]!.at - a.open[0]!.at);
    // 14-day cohort series
    const days = Array.from({ length: 14 }, (_, i) => addDays(localDay(now), i - 13));
    const coverage = days.map((d) => {
      const row = { date: isoDate(d), full: 0, partial: 0, low: 0, none: 0 };
      for (const p of ps) {
        const s = cohort.get(p.id).days.find((x) => x.start === d);
        const h = s ? s.validMinutes / 60 : 0;
        if (Date.parse(p.enrolledAt + "T00:00:00") > d) continue;
        if (h >= 8) row.full++;
        else if (h >= 3) row.partial++;
        else if (h > 0) row.low++;
        else row.none++;
      }
      return row;
    });
    const episodes = days.map((d) => ps.reduce((a, p) => a + (cohort.get(p.id).days.find((x) => x.start === d)?.episodes ?? 0), 0));
    const activeByDay = coverage.map((c) => c.full + c.partial + c.low);
    const alertsByDay = days.map((d) => cohort.allAlerts().filter((a) => a.at >= d && a.at < d + DAY).length);
    const connectivity = {
      streaming: active,
      recent: status.filter((x) => x.s === "recent").length,
      offline: status.filter((x) => x.s === "offline").length,
      pending: status.filter((x) => x.s === "baseline_pending").length,
    };
    return { total: ps.length, active, recent24, enrolled30, queue, coverage, episodes, activeByDay, alertsByDay, connectivity, days, offlineList: status.filter((x) => x.s === "offline" || x.s === "recent").sort((a, b) => (a.s === "offline" ? 0 : 1) - (b.s === "offline" ? 0 : 1) || a.last - b.last) };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version]);

  const recentAlerts = cohort.allAlerts().slice(0, 7);
  const activity = useMemo(() => {
    const items: { at: number; pid: string; kind: "checkin" | "questionnaire" | "reconnect"; text: string }[] = [];
    for (const p of cohort.patients) {
      for (const s of cohort.symptoms(p.id).filter((x) => now - x.at < 4 * DAY)) items.push({ at: s.at, pid: p.id, kind: "checkin", text: s.symptoms.join(", ") + (s.intensity ? `, intensity ${s.intensity}/10` : "") });
      for (const q of cohort.questionnaires(p.id).filter((x) => now - x.at < 4 * DAY)) items.push({ at: q.at, pid: p.id, kind: "questionnaire", text: `${q.instrument} submitted, score ${q.score}` });
      for (const e of cohort.get(p.id).syncs.filter((x) => x.kind === "reconnect" && now - x.at < DAY && /\d+ h/.test(x.detail))) items.push({ at: e.at, pid: p.id, kind: "reconnect", text: e.detail });
    }
    return items.sort((a, b) => b.at - a.at).slice(0, 9);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version]);

  const hour = new Date().getHours();
  const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-[13.5px] text-ink-3">{new Date(now).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric" })}</p>
          <h1 className="mt-1 text-[30px] leading-tight font-semibold tracking-[-0.03em] text-ink">
            {greet}, Dr. {me.name.split(" ").pop()}
          </h1>
          <p className="mt-1 max-w-[70ch] text-[14.5px] leading-6 text-ink-2">
            {stats.queue.length ? `${stats.queue.length} participants have open alerts waiting for review.` : "No open alerts."} {stats.connectivity.offline ? `${stats.connectivity.offline} wearables are offline.` : ""}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <ButtonLink to="/clinic/patients">All patients</ButtonLink>
          <ButtonLink to="/clinic/alerts" variant="primary">
            Review alerts
          </ButtonLink>
        </div>
      </div>

      {/* KPI strip: one panel, four measures, each with its 14-day context */}
      <section aria-label="Cohort summary" className="grid grid-cols-2 divide-line overflow-hidden rounded-[var(--radius-md)] border border-line bg-surface lg:grid-cols-4 lg:divide-x [&>*]:border-line max-lg:[&>*:nth-child(-n+2)]:border-b max-lg:[&>*:nth-child(odd)]:border-r">
        <Kpi label="Registered participants" value={stats.total} note={`${stats.enrolled30} enrolled in the last 30 days`} bars={stats.activeByDay.map(() => null).map((_, i) => cohort.patients.filter((p) => Date.parse(p.enrolledAt + "T00:00:00") <= stats.days[i]!).length)} tone="ink" />
        <Kpi label="Actively monitoring" value={stats.active} note="Readings in the last 2 hours" bars={stats.activeByDay} />
        <Kpi label="Recent readings" value={stats.recent24} note="Readings in the last 24 hours" bars={stats.coverage.map((c) => c.full + c.partial)} />
        <Kpi label="Need review" value={stats.queue.length} note={`${stats.queue.reduce((a, q) => a + q.open.length, 0)} open alerts`} bars={stats.alertsByDay} tone="amber" emphasis={stats.queue.length > 0} />
      </section>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 xl:grid-cols-[minmax(0,1.55fr)_minmax(0,1fr)]">
        <Section id="queue" title="Attention queue" sub="Participants with open alerts, most urgent first. Rule-based, not clinical triage." aside={<Pill tone="amber" icon={false}>{stats.queue.length} waiting</Pill>}>
          {stats.queue.length === 0 ? (
            <p className="px-5 pb-6 text-[14px] text-ink-3">Nothing waiting. New alerts appear here as the rules fire.</p>
          ) : (
            <ul className="divide-y divide-line border-t border-line">
              {stats.queue.slice(0, 8).map(({ p, open, status, last }) => (
                <li key={p.id}>
                  <button type="button" onClick={() => nav(`/clinic/patients/${p.id}?tab=alerts`)} className="grid w-full grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-3 px-5 py-3 text-left hover:bg-surface-2/70">
                    <Avatar patient={p} />
                    <span className="min-w-0">
                      <span className="flex flex-wrap items-baseline gap-x-2">
                        <span className="text-[14.5px] font-medium text-ink">{p.name}</span>
                        <span className="text-[12px] text-ink-3 tabular">{p.id}</span>
                      </span>
                      <span className="mt-1 flex flex-wrap gap-1.5">
                        {groupTitles(open).slice(0, 3).map((g) => (
                          <span key={g.title} className={cx("inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[12px]", g.attention ? "bg-amber-soft text-amber" : "bg-quiet-soft text-ink-2")}>
                            {g.title}
                            {g.n > 1 && <span className="tabular">, {g.n} days</span>}
                          </span>
                        ))}
                        {groupTitles(open).length > 3 && <span className="text-[12px] text-ink-3">+{groupTitles(open).length - 3} more</span>}
                      </span>
                    </span>
                    <span className="hidden flex-col items-end gap-1 text-right sm:flex">
                      <StatusPill status={status} />
                      <span className="text-[11.5px] text-ink-3 tabular">Synced {ago(last, now)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section id="recent-alerts" title="Recent alerts" aside={<Link to="/clinic/alerts" className="text-[13px] font-medium text-teal-ink hover:underline">Inbox</Link>}>
          <ol className="divide-y divide-line border-t border-line">
            {recentAlerts.map((a) => (
              <AlertRow key={a.id} a={a} timeFormat={prefs.timeFormat} onReview={(ids) => cohort.review(ids, "acknowledged", me.name)} />
            ))}
          </ol>
        </Section>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
        <Section id="coverage" title="Monitoring coverage, 14 days" sub="Participants by hours of valid data each day. Withheld, unworn and unreceived time is not counted.">
          <div className="px-3 pb-3 sm:px-4">
            <CohortCoverage rows={stats.coverage} height={230} />
            <ul className="flex flex-wrap gap-x-4 gap-y-1 px-2 text-[12px] text-ink-3">
              <Legend swatch="bg-eda">8 h or more</Legend>
              <Legend swatch="bg-eda/50">3 to 8 h</Legend>
              <Legend swatch="bg-eda-soft">Under 3 h</Legend>
              <Legend swatch="border border-dashed border-line-strong bg-surface-2">No data</Legend>
            </ul>
          </div>
        </Section>
        <Section id="episodes" title="Pattern episodes across the cohort" sub="Smoothed Model D detections per day. A pattern resembles a laboratory stressor response; it is not a diagnosis.">
          <div className="px-3 pb-3 sm:px-4">
            <EpisodesChart days={stats.days} values={stats.episodes} />
          </div>
        </Section>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Section id="conn" title="Device connectivity" sub="Based on the last time each wearable's data reached the gateway.">
          <div className="px-5 pb-5">
            <div className="flex h-3 w-full overflow-hidden rounded-full" role="img" aria-label={`Streaming ${stats.connectivity.streaming}, synced earlier ${stats.connectivity.recent}, offline ${stats.connectivity.offline}, baseline pending ${stats.connectivity.pending}`}>
              {(
                [
                  ["bg-teal", stats.connectivity.streaming],
                  ["bg-quiet/50", stats.connectivity.recent],
                  ["bg-red", stats.connectivity.offline],
                  ["bg-amber", stats.connectivity.pending],
                ] as const
              ).map(([c, n], i) => (n ? <span key={i} className={cx("h-full", c)} style={{ width: `${(n / stats.total) * 100}%` }} /> : null))}
            </div>
            <dl className="mt-4 grid grid-cols-2 gap-3 sm:grid-cols-4">
              {(
                [
                  ["Streaming", stats.connectivity.streaming, "bg-teal"],
                  ["Not worn", stats.connectivity.recent, "bg-quiet/50"],
                  ["Offline", stats.connectivity.offline, "bg-red"],
                  ["Baseline pending", stats.connectivity.pending, "bg-amber"],
                ] as const
              ).map(([l, n, c]) => (
                <div key={l}>
                  <dt className="flex items-center gap-1.5 text-[12.5px] text-ink-3">
                    <span className={cx("size-2 rounded-full", c)} aria-hidden />
                    {l}
                  </dt>
                  <dd className="mt-0.5 text-[22px] font-semibold tracking-[-0.02em] text-ink tabular">{n}</dd>
                </div>
              ))}
            </dl>
            {stats.offlineList.length > 0 && (
              <ul className="mt-4 divide-y divide-line border-t border-line">
                {stats.offlineList.slice(0, 7).map(({ p, s: st, last }) => {
                  const reading = cohort.latest(p.id);
                  return (
                    <li key={p.id} className="flex items-center justify-between gap-3 py-2.5">
                      <Link to={`/clinic/patients/${p.id}?tab=device`} className="flex min-w-0 items-center gap-2.5 text-[13.5px] font-medium text-ink hover:underline">
                        <Avatar patient={p} size="sm" />
                        <span className="truncate">{p.name}</span>
                      </Link>
                      {st === "offline" ? (
                        <span className="shrink-0 text-[12.5px] text-red tabular">No contact for {ago(last, now).replace(" ago", "")}</span>
                      ) : (
                        <span className="shrink-0 text-[12.5px] text-ink-3 tabular">Connected; last reading {reading ? ago(reading.t, now) : "none"}</span>
                      )}
                    </li>
                  );
                })}
                {stats.offlineList.length > 7 && <li className="pt-2.5 text-[12.5px] text-ink-3">and {stats.offlineList.length - 7} more not streaming</li>}
              </ul>
            )}
          </div>
        </Section>
        <Section id="activity" title="Recent monitoring activity" sub="Check-ins, questionnaires and data gaps of an hour or more.">
          <ol className="divide-y divide-line border-t border-line">
            {activity.map((x, i) => {
              const p = cohort.patient(x.pid)!;
              const Icon = x.kind === "checkin" ? MessageSquareText : x.kind === "questionnaire" ? ClipboardList : RefreshCw;
              return (
                <li key={i} className="flex items-start gap-3 px-5 py-2.5">
                  <Icon className="mt-0.5 size-4 shrink-0 text-ink-3" aria-hidden />
                  <div className="min-w-0 flex-1 text-[13.5px] leading-5">
                    <Link to={`/clinic/patients/${p.id}`} className="font-medium text-ink hover:underline">
                      {p.name}
                    </Link>{" "}
                    <span className="text-ink-2">{x.kind === "checkin" ? `reported ${x.text.toLowerCase()}` : x.text}</span>
                  </div>
                  <time className="shrink-0 text-[12px] text-ink-3 tabular">{ago(x.at, Date.now())}</time>
                </li>
              );
            })}
          </ol>
        </Section>
      </div>
    </div>
  );
}

function Kpi({ label, value, note, bars, tone = "eda", emphasis }: { label: string; value: number; note: string; bars: (number | null)[]; tone?: "eda" | "amber" | "ink"; emphasis?: boolean }) {
  return (
    <div className="flex flex-col justify-between gap-3 p-5">
      <div>
        <div className="text-[13px] text-ink-3">{label}</div>
        <div className={cx("mt-1 text-[34px] leading-none font-semibold tracking-[-0.035em] tabular", emphasis ? "text-amber" : "text-ink")}>{value}</div>
        <div className="mt-1.5 text-[12.5px] text-ink-3">{note}</div>
      </div>
      <div>
        <MiniBars values={bars} tone={tone} />
        <div className="mt-1 text-[11px] text-ink-3">Last 14 days</div>
      </div>
    </div>
  );
}

function Legend({ swatch, children }: { swatch: string; children: React.ReactNode }) {
  return (
    <li className="flex items-center gap-1.5">
      <span className={cx("inline-block h-2.5 w-3 rounded-[2px]", swatch)} aria-hidden />
      {children}
    </li>
  );
}

export function AlertRow({ a, timeFormat, onReview, compact }: { a: Alert; timeFormat: "24h" | "12h"; onReview?: (ids: string[]) => void; compact?: boolean }) {
  const cohort = useCohort();
  const p = cohort.patient(a.patientId)!;
  const K = ALERT_KIND[a.kind];
  return (
    <li className="flex items-start gap-3 px-5 py-3">
      <span className={cx("mt-0.5 grid size-8 shrink-0 place-items-center rounded-full", a.severity === "attention" ? "bg-amber-soft text-amber" : "bg-quiet-soft text-ink-2")}>
        <K.icon className="size-4" aria-hidden />
      </span>
      <div className="min-w-0 flex-1">
        <div className="text-[13.5px] font-medium text-ink">{a.title}</div>
        <div className="text-[12.5px] text-ink-3">
          {!compact && (
            <>
              <Link to={`/clinic/patients/${p.id}?tab=alerts`} className="font-medium text-ink-2 hover:underline">
                {p.name}
              </Link>
              ,{" "}
            </>
          )}
          {when(a.at, timeFormat)}
        </div>
      </div>
      {a.status === "new" && onReview ? (
        <Button size="sm" variant="ghost" onClick={() => onReview([a.id])}>
          Acknowledge
        </Button>
      ) : (
        <Pill tone={a.status === "resolved" ? "teal" : a.status === "acknowledged" ? "quiet" : "amber"} icon={false}>
          {a.status === "new" ? "New" : a.status === "acknowledged" ? "Acknowledged" : "Resolved"}
        </Pill>
      )}
    </li>
  );
}

function EpisodesChart({ days, values }: { days: number[]; values: number[] }) {
  const build = useCallback(
    (t: ChartTokens): EChartsCoreOption => ({
      textStyle: { fontFamily: t.font },
      grid: { left: 34, right: 10, top: 14, bottom: 26 },
      xAxis: { type: "category", data: days.map((d) => isoDate(d)), axisTick: { show: false }, axisLine: { lineStyle: { color: t.line } }, axisLabel: { color: t.ink3, fontSize: 10.5, hideOverlap: true, formatter: (v: string) => new Date(v + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" }) } },
      yAxis: { type: "value", minInterval: 1, splitNumber: 3, axisLabel: { color: t.ink3, fontSize: 10.5 }, splitLine: { lineStyle: { color: t.grid } } },
      tooltip: { trigger: "axis", backgroundColor: t.surface, borderColor: t.line, textStyle: { color: t.ink, fontSize: 12 }, formatter: (p: { name: string; value: number }[]) => `<b>${new Date(p[0]!.name + "T00:00:00").toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" })}</b><br/>${p[0]!.value} pattern episodes across the cohort` },
      series: [
        { type: "line", data: values, smooth: 0.3, symbol: "circle", symbolSize: 6, lineStyle: { color: t.amber, width: 2 }, itemStyle: { color: t.amber }, areaStyle: { color: t.amberSoft, opacity: 0.6 } },
      ],
    }),
    [days, values],
  );
  return <EChart build={build} height={230} />;
}

export { ArrowUpRight };
