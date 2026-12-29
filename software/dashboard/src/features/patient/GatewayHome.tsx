import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity, ArrowRight, ClipboardList, Droplets, HeartPulse, MessageSquareText, ShieldCheck, Sparkles, Unplug, Waves } from "lucide-react";
import { useApp, useNow, useStream } from "../../state/context";
import { SENSOR_BEAT_NOTE, useSensorBeat } from "../../state/sensorBeat";
import { liveView } from "../../domain/view";
import { GAP_KINDS, describe } from "../../domain/codes";
import { age, duration } from "../../lib/format";
import { ButtonLink, ErrorNotice, Notice, Segmented, Skeleton, cx } from "../../components/ui";
import { GatewaySeries, type GatewayMetric } from "../../components/charts/GatewaySeries";
import { CHECKIN_PREFIX, bucketMeans, checkinsIn, episodesIn, startOfLocalDay, useGatewayRange, validHours, type GatewayRange } from "../../data/gatewayHistory";
import { Card, MetricTile, Ring } from "./shared";

const DAY = 86_400_000;

/**
 * Backend mode: the patient's personal dashboard, with the demo home's layout, built only from what the gateway
 * stores (sessions, windows, gaps, analytics and annotations) and the live feed. Parts the gateway has no data for
 * (heart-rate variability, a usual range, questionnaires, a care team) say so instead of showing a value.
 */
export function GatewayHome() {
  const beat = useSensorBeat();
  const { prefs, deviceId, session } = useApp();
  const now = useNow();
  const stream = useStream((s) => s);
  const lv = liveView(stream, now);
  const [today] = useState(() => startOfLocalDay(Date.now()));
  const range = useGatewayRange(today, today + DAY, { refetchMs: 30_000 });
  const hour = new Date().getHours();
  const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  const goal = prefs.wearGoalHours;

  const header = (
    <div className="flex items-start justify-between gap-4">
      <div>
        <p className="text-[13.5px] text-ink-3">{new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}</p>
        <h1 className="mt-1 font-serif text-[36px] leading-[1.05] tracking-[-0.015em] text-ink sm:text-[46px]">{greet}</h1>
        <p className="mt-2 text-[15px] text-ink-2">Here is how your monitoring looks today, from the gateway on this computer.</p>
      </div>
      <span className="mt-1 grid size-12 shrink-0 place-items-center rounded-full bg-hr-soft text-hr" aria-label={session?.clientLabel ? `Signed in as ${session.clientLabel}` : "Signed in"}>
        <ShieldCheck className="size-5" aria-hidden />
      </span>
    </div>
  );

  if (!deviceId)
    return (
      <div className="mx-auto max-w-[1180px] space-y-5">
        {header}
        <Notice title="No wearable registered yet" action={<ButtonLink to="/app/device" variant="primary" size="sm">Pair a device</ButtonLink>}>
          Your day appears here once the wearable is registered with the gateway and has streamed with your storage consent.
        </Notice>
      </div>
    );
  if (range.isLoading) return <div className="mx-auto max-w-[1180px] space-y-5">{header}<Skeleton className="h-64" /></div>;
  if (range.error || !range.data)
    return (
      <div className="mx-auto max-w-[1180px] space-y-5">
        {header}
        <ErrorNotice error={range.error} onRetry={() => range.refetch()} />
      </div>
    );
  const r = range.data;
  const valid = validHours(r.points, r.step_ms);
  const episodes = episodesIn(r);
  const lastPoint = r.points.at(-1) ?? null;
  const lastValid = [...r.points].reverse().find((p) => p.state === "valid") ?? null;
  const liveW = lv.window?.window;
  const liveHr = liveW && liveW.inference.state === "valid" ? liveW.features.hr_mean_bpm : null;
  const liveEda = liveW ? liveW.signal.eda_mean_us : null;
  const streaming = lv.kind === "no_pattern" || lv.kind === "pattern" || lv.kind === "withheld";
  const beatHr = streaming && liveHr != null ? null : beat;
  const hr = streaming && liveHr != null ? liveHr : (beatHr ?? lastValid?.hr_bpm ?? null);
  const eda = streaming && liveEda != null ? liveEda : ([...r.points].reverse().find((p) => p.eda_us != null)?.eda_us ?? null);
  const checks = checkinsIn(r);
  const lastCheck = checks[0] ?? null;
  const spark = (key: "hr_bpm" | "eda_us") => bucketMeans(r.points, key, Math.max(today, now - 6 * 3_600_000), now, 10 * 60_000).map((p) => p[1]);

  return (
    <div className="mx-auto max-w-[1180px] space-y-5">
      {header}

      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        <section aria-label="Monitoring today" className="relative overflow-hidden rounded-[24px] bg-surface p-5 text-ink shadow-[var(--shadow-card)] ring-1 ring-line ring-inset sm:p-6">
          <div aria-hidden className="pointer-events-none absolute -top-24 -right-16 size-72 rounded-full bg-teal/25 blur-[70px]" />
          <div className="relative flex items-center justify-between gap-4">
            <div className="min-w-0">
              <div className="text-[14px] text-ink-2">Monitoring today</div>
              <div className="mt-2 flex items-baseline gap-1.5 tabular">
                <span className="font-serif text-[54px] leading-none tracking-[-0.02em] text-ink">{valid.toFixed(1)}</span>
                <span className="text-[15px] text-ink-2">h of {goal} h goal</span>
              </div>
              <div className="mt-2 text-[14px] font-medium text-ink">{valid >= goal ? "Goal reached" : valid >= goal * 0.6 ? "On your way" : "Keep the wearable on"}</div>
              <p className="mt-3 max-w-[38ch] text-[12.5px] leading-5 text-ink-2">
                Hours of stored windows that passed the wearable's checks. {streaming ? "Your wearable is streaming." : lv.headline + "."}
              </p>
            </div>
            <div className="relative grid place-items-center text-teal">
              <Ring value={valid / goal} label={`${Math.round((valid / goal) * 100)} percent of today's wear goal`} />
              <span className="absolute text-center">
                <span className="block font-serif text-[26px] leading-none text-ink tabular">{Math.min(100, Math.round((valid / goal) * 100))}%</span>
                <span className="text-[11px] text-ink-3">of goal</span>
              </span>
            </div>
          </div>
          <div className="relative mt-5 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-line pt-4 text-[12.5px] text-ink-2">
            <span className="flex items-center gap-1.5">
              <span className={cx("size-2 rounded-full", streaming ? "bg-teal" : "bg-quiet")} aria-hidden />
              {lastPoint ? `Last stored window ${age(lastPoint.t, now)}` : "No windows stored today"}
            </span>
            <span>{r.analyticsRefused ? "Patterns need the analytics consent" : episodes.length ? `${episodes.length} pattern${episodes.length > 1 ? "s" : ""} noticed today` : "No patterns noticed today"}</span>
            <Link to="/app/now" className="ml-auto font-medium text-teal-ink hover:underline">
              Right now
            </Link>
          </div>
        </section>

        <section aria-label="Check in" className="relative overflow-hidden rounded-[24px] bg-hr-soft p-5 sm:p-6">
          <div aria-hidden className="absolute -right-8 -bottom-10 size-44 rounded-full bg-[radial-gradient(circle_at_35%_35%,#fff_0%,color-mix(in_srgb,var(--m-hr)_25%,transparent)_70%)] opacity-70 dark:opacity-30" />
          <h2 className="relative max-w-[12ch] font-serif text-[32px] leading-[1.08] tracking-[-0.015em] text-ink">How are you feeling today?</h2>
          <p className="relative mt-2 max-w-[34ch] text-[13.5px] leading-5 text-ink-2">A check-in is saved as a note on your latest recording, so it can be read next to your data.</p>
          <div className="relative mt-5 flex flex-wrap items-center gap-3">
            <ButtonLink to="/app/checkins?new=1" variant="primary" className="rounded-full">
              Check in
            </ButtonLink>
            {lastCheck && <span className="text-[12.5px] text-ink-2">Last check-in {age(lastCheck.occurred_at ?? lastCheck.created_at, now)}</span>}
          </div>
        </section>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
        <MetricTile kind="hr" title="Heart rate" value={hr === null ? "—" : hr.toFixed(0)} unit="bpm" note={streaming && liveHr != null ? "Live, latest valid window" : beatHr != null ? SENSOR_BEAT_NOTE : lastValid ? `Last valid window ${age(lastValid.t, now)}` : "No valid window today"} tone="none" icon={<HeartPulse className="size-5" aria-hidden />} to="/app/trends?metric=hr" simTag={false}>
          <SparkLine values={spark("hr_bpm")} />
        </MetricTile>
        <MetricTile kind="hrv" title="HRV" value="—" unit="ms" note="Not measured by this wearable" tone="none" icon={<Waves className="size-5" aria-hidden />} simTag={false} />
        <MetricTile kind="eda" title="Skin conductance" value={eda === null ? "—" : eda.toFixed(2)} unit="µS" note={streaming && liveEda != null ? "Live, latest window" : eda !== null ? "Latest stored window" : "No reading today"} tone="none" icon={<Droplets className="size-5" aria-hidden />} to="/app/trends?metric=eda" simTag={false}>
          <SparkLine values={spark("eda_us")} />
        </MetricTile>
        <MetricTile kind="pattern" title="Patterns today" value={r.analyticsRefused ? "—" : String(episodes.length)} note={r.analyticsRefused ? "Needs the analytics consent" : episodes.length ? `${episodes.reduce((a, e) => a + e.windows, 0)} windows in total` : "None noticed so far"} icon={<Sparkles className="size-5" aria-hidden />} to={r.analyticsRefused ? "/app/consent" : "/app/trends"}>
          <WeekPatternBars />
        </MetricTile>
      </div>
      <p className="-mt-1 px-1 text-[12px] leading-5 text-ink-3">
        The gateway does not learn a usual range, so readings are shown without “usual” comparisons. A pattern is a stretch where your wearable's readings looked like a laboratory stress test. It is not a diagnosis and does not mean you were anxious.
      </p>

      <TodayChart today={today} todayRange={r} />

      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <DayTimeline today={today} todayRange={r} />
        <div className="space-y-4">
          <Card title="From your care team" sub="Reviews of your alerts by a doctor would appear here.">
            <p className="border-t border-line px-5 py-4 text-[13.5px] leading-5 text-ink-2">
              No doctor is connected: the gateway has no doctor accounts yet, so no one else can see your records.{" "}
              <Link to="/clinic" className="font-medium text-teal-ink hover:underline">
                What doctor access needs
              </Link>
            </p>
          </Card>
          <Card title="Questionnaire" aside={<ClipboardList className="size-5 text-ink-3" aria-hidden />}>
            <div className="px-5 pb-5">
              <p className="text-[13.5px] leading-5 text-ink-2">Questionnaires such as the GAD-7 are not stored by the gateway yet, so none can be taken or shown here.</p>
              <ButtonLink to="/app/checkins" size="sm" className="mt-3 rounded-full">
                See check-ins <ArrowRight className="size-3.5" aria-hidden />
              </ButtonLink>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}

function SparkLine({ values }: { values: (number | null)[] }) {
  const v = values.filter((x): x is number => x !== null);
  if (v.length < 2) return <div className="h-7" aria-hidden />;
  const lo = Math.min(...v);
  const hi = Math.max(...v);
  const span = hi - lo || 1;
  const pts = values.map((x, i) => (x === null ? null : `${(i / (values.length - 1)) * 100},${28 - ((x - lo) / span) * 24 - 2}`));
  const segs: string[][] = [[]];
  for (const p of pts) {
    if (p === null) segs.push([]);
    else segs.at(-1)!.push(p);
  }
  return (
    <svg viewBox="0 0 100 28" preserveAspectRatio="none" className="h-7 w-full text-ink" aria-hidden>
      {segs.filter((s) => s.length > 1).map((s, i) => (
        <polyline key={i} points={s.join(" ")} fill="none" stroke="currentColor" strokeWidth="1.5" vectorEffect="non-scaling-stroke" opacity="0.7" />
      ))}
    </svg>
  );
}

/** The last 7 days of the gateway's trend: windows in a stress-like pattern per day (none: a short stub). */
function WeekPatternBars() {
  const { source, deviceId } = useApp();
  const origin = useStream((s) => s.origin) ?? "device_live";
  const q = useQuery({ queryKey: ["trends", 7, deviceId, origin], queryFn: () => source.rest.get_trends({ days: 7, device_id: deviceId ?? undefined, origin }), enabled: Boolean(deviceId), retry: false });
  const days = q.data ?? [];
  const max = Math.max(1, ...days.map((d) => d.positive_smoothed_windows));
  return (
    <div className="flex h-7 items-end gap-[3px]" aria-hidden>
      {(days.length ? days : Array.from({ length: 7 }, () => null)).map((d, i) => (
        <span key={i} className="flex-1 rounded-t-[2px] bg-sand" style={{ height: `${d && d.windows.observed ? Math.max(8, (d.positive_smoothed_windows / max) * 100) : 4}%`, opacity: d && d.windows.observed ? 0.85 : 0.25 }} />
      ))}
    </div>
  );
}

function TodayChart({ today, todayRange }: { today: number; todayRange: GatewayRange }) {
  const { prefs } = useApp();
  const now = useNow(30_000);
  const [period, setPeriod] = useState<"day" | "week" | "month">("day");
  const [metric, setMetric] = useState<GatewayMetric>("hr");
  const from = period === "day" ? today : today + DAY - (period === "week" ? 7 : 30) * DAY;
  const to = period === "day" ? today + DAY : today + DAY;
  const longRange = useGatewayRange(from, to, { withDetails: false });
  const r = period === "day" ? todayRange : longRange.data;
  const bucket = period === "day" ? 5 * 60_000 : period === "week" ? 3_600_000 : 6 * 3_600_000;
  const key = metric === "hr" ? "hr_bpm" : metric === "eda" ? "eda_us" : "motion_sd_g";
  const data = useMemo(() => (r ? bucketMeans(r.points, key, from, to, bucket) : []), [r, key, from, to, bucket]);
  const vals = data.map((d) => d[1]).filter((v): v is number => v !== null);
  const avg = vals.length ? vals.reduce((a, v) => a + v, 0) / vals.length : null;
  const unit = metric === "hr" ? "bpm" : metric === "eda" ? "µS" : "g";
  const label = metric === "hr" ? "heart rate" : metric === "eda" ? "skin conductance" : "motion";
  const patterns = period === "day" ? episodesIn(todayRange) : [];
  const checks = period === "day" ? checkinsIn(todayRange).map((a) => Date.parse(a.occurred_at ?? a.created_at)) : [];
  const hours = r ? validHours(r.points, r.step_ms) : 0;
  return (
    <Card
      title={period === "day" ? `Your ${label} today` : `Your ${label}, last ${period === "week" ? "7" : "30"} days`}
      sub={!r ? "Reading the stored windows…" : avg === null ? "No readings in this period yet." : `Average ${avg.toFixed(metric === "hr" ? 0 : metric === "eda" ? 2 : 3)} ${unit} over the stored windows of this period.`}
      aside={<Segmented label="Period" value={period} onChange={setPeriod} options={[{ value: "day", label: "Today" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} />}
    >
      <div className="flex flex-wrap gap-2 px-5">
        {(["hr", "eda", "motion"] as GatewayMetric[]).map((m) => (
          <button key={m} type="button" aria-pressed={metric === m} onClick={() => setMetric(m)} className={cx("inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 text-[13px] font-medium transition-colors", metric === m ? "bg-brand-deep text-white" : "border border-line text-ink-2 hover:text-ink")}>
            {m === "hr" ? "Heart rate" : m === "eda" ? "Skin conductance" : "Motion"}
          </button>
        ))}
      </div>
      <div className="px-2 pt-1 pb-2 sm:px-3">
        {r ? <GatewaySeries key={`${period}-${metric}`} metric={metric} data={data} from={from} to={Math.min(to, now + bucket)} patterns={patterns} checkins={checks} height={200} timeFormat={prefs.timeFormat} dayAxis={period !== "day"} /> : longRange.error ? <ErrorNotice error={longRange.error} onRetry={() => longRange.refetch()} /> : <Skeleton className="h-[200px]" />}
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-line px-5 py-3 text-[12.5px] text-ink-3">
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-4 rounded-[2px] bg-amber/30" aria-hidden /> Pattern noticed
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-3 w-px border-l border-dotted border-hrv" aria-hidden /> Your check-in
        </span>
        <span className="ml-auto tabular">{`${hours.toFixed(1)} h of valid readings`}</span>
      </div>
    </Card>
  );
}

function DayTimeline({ today, todayRange }: { today: number; todayRange: GatewayRange }) {
  const { prefs } = useApp();
  const [day, setDay] = useState(today);
  const yesterday = useGatewayRange(today - DAY, today, {});
  const r = day === today ? todayRange : yesterday.data;
  const items = useMemo(() => {
    if (!r) return [];
    const out: { at: number; icon: typeof Activity; tone: string; title: string; detail?: string }[] = [];
    for (const s of r.sessions) {
      const start = Date.parse(s.session.first_received_at);
      const end = Date.parse(s.session.last_received_at);
      if (start >= r.from && start < r.to) out.push({ at: start, icon: Activity, tone: "bg-teal-soft text-teal-ink", title: "Wearable connected", detail: "A recording started on the gateway." });
      if (!s.session.open && end >= r.from && end < r.to) out.push({ at: end, icon: Unplug, tone: "bg-quiet-soft text-ink-2", title: "Recording ended", detail: `After ${duration(end - start)}. Readings after this were not received in this recording.` });
      for (const g of s.gaps) {
        const at = Date.parse(g.detected_at);
        if (at < r.from || at >= r.to) continue;
        const t = describe(GAP_KINDS, g.kind);
        out.push({ at, icon: Unplug, tone: "bg-quiet-soft text-ink-2", title: `Data gap: ${t.title.toLowerCase()}`, detail: t.detail });
      }
      for (const a of s.annotations) {
        const at = Date.parse(a.occurred_at ?? a.created_at);
        if (at < r.from || at >= r.to) continue;
        const check = a.text.startsWith(CHECKIN_PREFIX);
        out.push({ at, icon: MessageSquareText, tone: "bg-hrv-soft text-hrv", title: check ? "You checked in" : "You added a note", detail: check ? a.text.slice(CHECKIN_PREFIX.length) : a.text });
      }
    }
    for (const e of episodesIn(r)) out.push({ at: e.start, icon: Sparkles, tone: "bg-sand-soft text-sand", title: `Pattern noticed for ${duration(Math.max(e.end - e.start, 30_000))}`, detail: `${e.windows} windows in a row looked like a laboratory stress response. Not a diagnosis.` });
    return out.sort((a, b) => b.at - a.at);
  }, [r]);
  return (
    <Card
      title="Your day"
      sub="What the gateway recorded, and what you noted."
      aside={<Segmented label="Day" value={String(day)} onChange={(v) => setDay(Number(v))} options={[{ value: String(today), label: "Today" }, { value: String(today - DAY), label: "Yesterday" }]} />}
    >
      {!r ? (
        yesterday.error ? <div className="px-5 pb-5"><ErrorNotice error={yesterday.error} onRetry={() => yesterday.refetch()} /></div> : <div className="px-5 pb-5"><Skeleton className="h-24" /></div>
      ) : items.length === 0 ? (
        <p className="px-5 pb-6 text-[13.5px] text-ink-3">Nothing recorded yet for this day.</p>
      ) : (
        <ol className="relative px-5 pb-4">
          {items.slice(0, 40).map((x, i) => (
            <li key={i} className="grid grid-cols-[52px_32px_minmax(0,1fr)] gap-2.5 py-2">
              <time className="pt-1.5 text-right text-[12.5px] text-ink-3 tabular">{new Date(x.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" })}</time>
              <span className="relative flex justify-center">
                {i < Math.min(items.length, 40) - 1 && <span className="absolute top-8 -bottom-4 w-px bg-line" aria-hidden />}
                <span className={cx("relative grid size-8 place-items-center rounded-full", x.tone)}>
                  <x.icon className="size-4" aria-hidden />
                </span>
              </span>
              <span className="min-w-0 pt-1">
                <span className="block text-[14px] font-medium text-ink">{x.title}</span>
                {x.detail && <span className="mt-0.5 block text-[13px] leading-5 break-words text-ink-2">{x.detail}</span>}
              </span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
