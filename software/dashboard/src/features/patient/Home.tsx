import { age } from "../../lib/format";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { Activity, ArrowRight, CheckCircle2, ClipboardList, Droplets, HeartPulse, MessageSquareText, Sparkles, Unplug, Waves } from "lucide-react";
import { useCohort, useLatest } from "../../data/cohort/hooks";
import { IDENTITIES, useApp, useNow, useStream } from "../../state/context";
import { liveView } from "../../domain/view";
import { TimeSeries } from "../../components/charts/TimeSeries";
import { Sparkline } from "../../components/Sparkline";
import { ButtonLink, Segmented, cx } from "../../components/ui";
import { METRICS, type Metric } from "../../data/cohort/model";
import { addDays, localDay } from "../../data/cohort/generate";
import { rangeFor, type Range } from "../../data/cohort/store";
import { bandFor } from "../../data/cohort/instruments";
import { markersFor } from "../clinic/markers";
import { SimTag, when } from "../clinic/common";
import { FEELING_LABEL } from "../clinic/tabs/Symptoms";
import { Card, MetricTile, PATIENT_ID, Ring, comparePlain } from "./shared";

export function PatientHome() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const now = useNow();
  const stream = useStream((s) => s);
  const latest = useLatest(PATIENT_ID);
  const pd = cohort.get(PATIENT_ID);
  const b = pd.baseline;
  const me = IDENTITIES.patient;
  const today = localDay(cohort.now);
  const todayStats = pd.days[pd.days.length - 1]!;
  const lv = liveView(stream, now);
  const goal = prefs.wearGoalHours;
  const validToday = todayStats.validMinutes / 60;
  const hour = new Date().getHours();
  const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  const lastCheck = cohort.symptoms(PATIENT_ID)[0];
  const gad = cohort.questionnaires(PATIENT_ID).filter((q) => q.instrument === "GAD-7");
  const g = gad[gad.length - 1];
  const gadDue = g ? g.at + 14 * 86400_000 : cohort.now;

  const spark = (m: Metric) => cohort.series(PATIENT_ID, m, today, cohort.now, 60).map((p) => p.mean);
  const hr = comparePlain(latest.hr, b.hr.mean, b.hr.sd);
  const hrv = comparePlain(latest.hrv, b.hrv.mean, b.hrv.sd);
  const eda = comparePlain(latest.eda, b.eda.mean, b.eda.sd);
  const reviewed = cohort.alerts(PATIENT_ID).filter((a) => a.status !== "new").slice(0, 3);
  const waiting = cohort.alerts(PATIENT_ID).filter((a) => a.status === "new");

  return (
    <div className="mx-auto max-w-[1180px] space-y-5">
      <div className="flex items-start justify-between gap-4">
        <div>
          <p className="text-[13.5px] text-ink-3">{new Date().toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" })}</p>
          <h1 className="mt-1 font-serif text-[36px] leading-[1.05] tracking-[-0.015em] text-ink sm:text-[46px]">
            {greet}, {me.first}
          </h1>
          <p className="mt-2 text-[15px] text-ink-2">Here is how your monitoring looks today.</p>
        </div>
        <span className="mt-1 grid size-12 shrink-0 place-items-center rounded-full bg-hr-soft text-[15px] font-semibold text-hr" aria-hidden>
          AR
        </span>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
        {/* Monitoring card: honest analogue of a "wellness score": today's valid wear against a goal */}
        <section aria-label="Monitoring today" className="relative overflow-hidden rounded-[24px] bg-surface text-ink ring-1 ring-inset ring-line shadow-[var(--shadow-card)] p-5 sm:p-6">
          <div aria-hidden className="pointer-events-none absolute -top-24 -right-16 size-72 rounded-full bg-teal/25 blur-[70px]" />
          <div className="relative flex items-center justify-between gap-4">
            <div className="min-w-0">
              <div className="text-[14px] text-ink-2">Monitoring today</div>
              <div className="mt-2 flex items-baseline gap-1.5 tabular">
                <span className="font-serif text-[54px] leading-none tracking-[-0.02em] text-ink">{validToday.toFixed(1)}</span>
                <span className="text-[15px] text-ink-2">h of {goal} h goal</span>
              </div>
              <div className="mt-2 text-[14px] font-medium text-ink">{validToday >= goal ? "Goal reached" : validToday >= goal * 0.6 ? "On your way" : "Keep the wearable on"}</div>
              <p className="mt-3 max-w-[38ch] text-[12.5px] leading-5 text-ink-2">
                Hours with a good enough signal to read. {lv.kind === "no_pattern" || lv.kind === "pattern" || lv.kind === "withheld" ? "Your wearable is connected." : lv.headline + "."}
              </p>
            </div>
            <div className="relative grid place-items-center text-teal">
              <Ring value={validToday / goal} label={`${Math.round((validToday / goal) * 100)} percent of today's wear goal`} />
              <span className="absolute text-center">
                <span className="block font-serif text-[26px] leading-none text-ink tabular">{Math.min(100, Math.round((validToday / goal) * 100))}%</span>
                <span className="text-[11px] text-ink-3">of goal</span>
              </span>
            </div>
          </div>
          <div className="relative mt-5 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-line pt-4 text-[12.5px] text-ink-2">
            <span className="flex items-center gap-1.5">
              <span className={cx("size-2 rounded-full", latest.source === "live" ? "bg-teal" : "bg-quiet")} aria-hidden />
              {latest.t ? `Last reading ${age(new Date(latest.t).toISOString(), now)}` : "No readings yet today"}
            </span>
            <span>{todayStats.episodes ? `${todayStats.episodes} pattern${todayStats.episodes > 1 ? "s" : ""} noticed today` : "No patterns noticed today"}</span>
            <Link to="/app/now" className="ml-auto font-medium text-teal-ink hover:underline">
              Right now
            </Link>
          </div>
        </section>

        <section aria-label="Check in" className="relative overflow-hidden rounded-[24px] bg-hr-soft p-5 sm:p-6">
          <div aria-hidden className="absolute -right-8 -bottom-10 size-44 rounded-full bg-[radial-gradient(circle_at_35%_35%,#fff_0%,color-mix(in_srgb,var(--m-hr)_25%,transparent)_70%)] opacity-70 dark:opacity-30" />
          <h2 className="relative max-w-[12ch] font-serif text-[32px] leading-[1.08] tracking-[-0.015em] text-ink">How are you feeling today?</h2>
          <p className="relative mt-2 max-w-[34ch] text-[13.5px] leading-5 text-ink-2">A quick check-in helps your care team read your data in context.</p>
          <div className="relative mt-5 flex flex-wrap items-center gap-3">
            <ButtonLink to="/app/checkins?new=1" variant="primary" className="rounded-full">
              Check in
            </ButtonLink>
            {lastCheck && (
              <span className="text-[12.5px] text-ink-2">
                Last check-in: {FEELING_LABEL[lastCheck.feeling]}, {when(lastCheck.at, prefs.timeFormat)}
              </span>
            )}
          </div>
        </section>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
        <MetricTile kind="hr" title="Heart rate" value={latest.hr === null ? "—" : latest.hr.toFixed(0)} unit="bpm" note={latest.source === "live" ? `Live. ${hr.text}` : hr.text} tone={hr.tone} icon={<HeartPulse className="size-5" aria-hidden />} to="/app/trends?metric=hr">
          <Sparkline values={spark("hr")} tone="ink" className="h-7" />
        </MetricTile>
        <MetricTile kind="hrv" title="HRV" value={latest.hrv === null ? "—" : latest.hrv.toFixed(0)} unit="ms" note={`${hrv.text}. Simulated`} tone={hrv.tone} icon={<Waves className="size-5" aria-hidden />} to="/app/trends?metric=hrv">
          <Sparkline values={spark("hrv")} tone="ink" className="h-7" />
        </MetricTile>
        <MetricTile kind="eda" title="Skin conductance" value={latest.eda === null ? "—" : latest.eda.toFixed(2)} unit="µS" note={latest.source === "live" ? `Live. ${eda.text}` : eda.text} tone={eda.tone} icon={<Droplets className="size-5" aria-hidden />} to="/app/trends?metric=eda">
          <Sparkline values={spark("eda")} tone="ink" className="h-7" />
        </MetricTile>
        <MetricTile kind="pattern" title="Patterns today" value={String(todayStats.episodes)} note={todayStats.episodes ? `${todayStats.patternMinutes} min in total` : "None noticed so far"} icon={<Sparkles className="size-5" aria-hidden />} to="/app/trends">
          <div className="flex h-7 items-end gap-[3px]" aria-hidden>
            {pd.days.slice(-7).map((d) => (
              <span key={d.date} className="flex-1 rounded-t-[2px] bg-sand" style={{ height: `${d.wornMinutes ? Math.max(8, Math.min(100, d.episodes * 25)) : 4}%`, opacity: d.wornMinutes ? 0.85 : 0.25 }} />
            ))}
          </div>
        </MetricTile>
      </div>
      <p className="-mt-1 px-1 text-[12px] leading-5 text-ink-3">
        “Usual” means within your own typical range, learned from your first two weeks. A pattern is a stretch where your wearable's readings looked like a laboratory stress test. It is not a diagnosis and does not mean you were anxious.
      </p>

      <TodayChart />

      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        <DayTimeline />
        <div className="space-y-4">
          <Card title="From your care team" sub="When a monitoring alert about you is reviewed, you will see it here.">
            <ul className="divide-y divide-line border-t border-line">
              {waiting.slice(0, 2).map((a) => (
                <li key={a.id} className="flex items-start gap-3 px-5 py-3">
                  <span className="mt-1 size-2 shrink-0 rounded-full bg-amber" aria-hidden />
                  <span className="text-[13.5px] leading-5">
                    <span className="text-ink">{patientAlertText(a.kind, a.title)}</span>
                    <span className="block text-[12px] text-ink-3">Waiting for review</span>
                  </span>
                </li>
              ))}
              {reviewed.map((a) => (
                <li key={a.id} className="flex items-start gap-3 px-5 py-3">
                  <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-teal" aria-hidden />
                  <span className="text-[13.5px] leading-5">
                    <span className="text-ink">{patientAlertText(a.kind, a.title)}</span>
                    <span className="block text-[12px] text-ink-3">
                      Reviewed by {a.reviewedBy}
                      {a.reviewedAt ? `, ${when(a.reviewedAt, prefs.timeFormat)}` : ""}
                    </span>
                  </span>
                </li>
              ))}
              {!waiting.length && !reviewed.length && <li className="px-5 py-4 text-[13.5px] text-ink-3">Nothing to show yet.</li>}
            </ul>
          </Card>
          <Card title="Questionnaire" aside={<ClipboardList className="size-5 text-ink-3" aria-hidden />}>
            <div className="px-5 pb-5">
              {g ? (
                <div className="flex items-baseline gap-2 tabular">
                  <span className="font-serif text-[34px] leading-none text-ink">{g.score}</span>
                  <span className="text-[13px] text-ink-2">GAD-7, {bandFor("GAD-7", g.score).label.toLowerCase()} range, {when(g.at, prefs.timeFormat).split(",")[0]}</span>
                </div>
              ) : (
                <p className="text-[13.5px] text-ink-2">No questionnaire yet.</p>
              )}
              <p className="mt-2 text-[13px] text-ink-3">{gadDue <= cohort.now ? "Your next GAD-7 is due now." : `Next GAD-7 due ${new Date(gadDue).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" })}.`}</p>
              <ButtonLink to="/app/checkins#gad7" size="sm" className="mt-3 rounded-full">
                {gadDue <= cohort.now ? "Start GAD-7" : "See history"} <ArrowRight className="size-3.5" aria-hidden />
              </ButtonLink>
            </div>
          </Card>
        </div>
      </div>
    </div>
  );
}

export function patientAlertText(kind: string, title: string): string {
  switch (kind) {
    case "pattern":
      return `Several patterns on one day (${title.split(" ")[0]})`;
    case "physiological_change":
      return title.includes("HRV") ? "Your HRV was lower than usual for a week (simulated)" : "Your resting heart rate was higher than usual for a week";
    case "disconnection":
      return "Your wearable was not connected for a while";
    case "missing_data":
      return "Little data came through for two days";
    case "questionnaire":
      return "Your questionnaire score changed";
    default:
      return title;
  }
}

function TodayChart() {
  const cohort = useCohort();
  const [period, setPeriod] = useState<"day" | "week" | "month">("day");
  const [metric, setMetric] = useState<Metric>("hr");
  const range: Range = period === "day" ? { key: "custom", from: localDay(cohort.now), to: cohort.now } : rangeFor(period === "week" ? "7d" : "30d", cohort.now);
  const pd = cohort.get(PATIENT_ID);
  const stats = cohort.periodStats(PATIENT_ID, range.from, range.to);
  const vals = cohort.series(PATIENT_ID, metric, range.from, range.to, period === "day" ? 5 : 60).filter((p) => p.mean !== null).map((p) => p.mean!);
  const avg = vals.length ? vals.reduce((a, v) => a + v, 0) / vals.length : null;
  const meta = METRICS[metric];
  const base = pd.baseline[metric].mean;
  const markers = useMemo(() => markersFor(cohort, PATIENT_ID, range), [cohort, cohort.version, range.from, range.to]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <Card
      title={period === "day" ? `Your ${meta.label.toLowerCase()} today` : `Your ${meta.label.toLowerCase()}, last ${period === "week" ? "7" : "30"} days`}
      sub={avg === null ? "No readings in this period yet." : `Average ${avg.toFixed(meta.digits)} ${meta.unit}, ${Math.abs(avg - base) < pd.baseline[metric].sd * 0.5 ? "close to" : avg > base ? "above" : "below"} your usual ${base.toFixed(meta.digits)} ${meta.unit}.${meta.simulated ? " HRV is simulated." : ""}`}
      aside={<Segmented label="Period" value={period} onChange={setPeriod} options={[{ value: "day", label: "Today" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }]} />}
    >
      <div className="flex flex-wrap gap-2 px-5">
        {(["hr", "hrv", "eda"] as Metric[]).map((m) => (
          <button key={m} type="button" aria-pressed={metric === m} onClick={() => setMetric(m)} className={cx("inline-flex h-9 items-center gap-1.5 rounded-full px-3.5 text-[13px] font-medium transition-colors", metric === m ? "bg-brand-deep text-white" : "border border-line text-ink-2 hover:text-ink")}>
            {METRICS[m].label}
            {METRICS[m].simulated && <SimTag className={metric === m ? "border-white/50 text-white" : ""} />}
          </button>
        ))}
      </div>
      <div className="px-2 pt-1 pb-2 sm:px-3">
        <TimeSeries key={`${period}-${metric}`} patientId={PATIENT_ID} range={range} metrics={[metric]} markers={markers} panelHeight={200} zoom={false} />
      </div>
      <div className="flex flex-wrap gap-x-5 gap-y-1 border-t border-line px-5 py-3 text-[12.5px] text-ink-3">
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-4 rounded-[2px] bg-quiet-soft" aria-hidden /> Your usual range
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-4 rounded-[2px] bg-amber/30" aria-hidden /> Pattern noticed
        </span>
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-3 w-px border-l border-dotted border-hrv" aria-hidden /> Your check-in
        </span>
        <span className="ml-auto tabular">{period === "day" ? `${(stats.validHours).toFixed(1)} h of readings` : `${stats.episodes} patterns, ${stats.validHours.toFixed(0)} h of readings`}</span>
      </div>
    </Card>
  );
}

function DayTimeline() {
  const cohort = useCohort();
  const { prefs } = useApp();
  const from = localDay(cohort.now);
  const [day, setDay] = useState(from);
  const pd = cohort.get(PATIENT_ID);
  const items = useMemo(() => {
    const to = addDays(day, 1);
    const out: { at: number; icon: typeof Activity; tone: string; title: string; detail?: string }[] = [];
    for (const e of pd.syncs.filter((x) => x.at >= day && x.at < to)) {
      if (e.kind === "calibration") out.push({ at: e.at, icon: Activity, tone: "bg-teal-soft text-teal-ink", title: "Wearable on and calibrated", detail: "Monitoring started for the day." });
      if (e.kind === "disconnect") out.push({ at: e.at, icon: Unplug, tone: "bg-quiet-soft text-ink-2", title: "Wearable disconnected", detail: "Readings from this time could not be received." });
    }
    for (const e of pd.episodes.filter((x) => x.start >= day && x.start < to)) out.push({ at: e.start, icon: Sparkles, tone: "bg-sand-soft text-sand", title: `Pattern noticed for ${e.durationMin} minutes`, detail: `Heart rate reached ${e.peakHr} bpm, about ${e.hrDelta} above your usual, and skin conductance rose.` });
    for (const s of cohort.symptoms(PATIENT_ID).filter((x) => x.at >= day && x.at < to)) out.push({ at: s.at, icon: MessageSquareText, tone: "bg-hrv-soft text-hrv", title: `You checked in: ${FEELING_LABEL[s.feeling].toLowerCase()}`, detail: s.symptoms.join(", ") + (s.note ? `. “${s.note}”` : "") });
    return out.sort((a, b) => b.at - a.at);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cohort, cohort.version, day]);
  return (
    <Card
      title="Your day"
      sub="What your wearable noticed, and what you told us."
      aside={<Segmented label="Day" value={String(day)} onChange={(v) => setDay(Number(v))} options={[{ value: String(from), label: "Today" }, { value: String(addDays(from, -1)), label: "Yesterday" }]} />}
    >
      {items.length === 0 ? (
        <p className="px-5 pb-6 text-[13.5px] text-ink-3">Nothing recorded yet for this day.</p>
      ) : (
        <ol className="relative px-5 pb-4">
          {items.map((x, i) => (
            <li key={i} className="grid grid-cols-[52px_32px_minmax(0,1fr)] gap-2.5 py-2">
              <time className="pt-1.5 text-right text-[12.5px] text-ink-3 tabular">{new Date(x.at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", hour12: prefs.timeFormat === "12h" })}</time>
              <span className="relative flex justify-center">
                {i < items.length - 1 && <span className="absolute top-8 -bottom-4 w-px bg-line" aria-hidden />}
                <span className={cx("relative grid size-8 place-items-center rounded-full", x.tone)}>
                  <x.icon className="size-4" aria-hidden />
                </span>
              </span>
              <span className="min-w-0 pt-1">
                <span className="block text-[14px] font-medium text-ink">{x.title}</span>
                {x.detail && <span className="mt-0.5 block text-[13px] leading-5 text-ink-2">{x.detail}</span>}
              </span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  );
}
