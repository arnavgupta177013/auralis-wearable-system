import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Droplets, HeartPulse, Waves } from "lucide-react";
import { Logo } from "../../app/Shell";
import { Ribbon, RibbonLegend } from "../../components/Ribbon";
import { ButtonLink, cx } from "../../components/ui";
import { WEARABLE_PARTS, WearableIllustration } from "../../components/Wearable";
import { Simulator, SIM_DEVICE_ID } from "../../data/mock/simulator";
import { StreamStore } from "../../state/stream";
import { liveView } from "../../domain/view";
import { bpm, microSiemens } from "../../lib/format";
import { useCohort, useLatest } from "../../data/cohort/hooks";
import { LIVE_PATIENT_ID } from "../../data/cohort/generate";
import { Avatar, StatusPill, openAlerts, SimTag } from "../clinic/common";
import { comparePlain } from "../patient/shared";

/** A small self-contained synthetic stream powering the hero. Same wire format and validation as the app. */
export function useHeroStream() {
  const store = useMemo(() => new StreamStore(SIM_DEVICE_ID), []);
  const [sim] = useState(() => new Simulator({ scenario: "typical_session", seed: 7, speed: 4, emit: (b) => store.ingestBatch(b, sim.now()) }));
  useEffect(() => {
    sim.start();
    return () => sim.stop();
  }, [sim]);
  const state = useSyncExternalStore(store.subscribe, store.getState);
  return { state, now: sim.now() };
}

export function Landing() {
  const { state, now } = useHeroStream();
  const v = liveView(state, now);
  const w = v.window?.window;

  return (
    <div className="min-h-dvh bg-paper text-ink">
      <div className="relative overflow-hidden bg-paper text-ink">
        <div aria-hidden className="pointer-events-none absolute inset-0 opacity-[0.35] [background-image:radial-gradient(var(--line-strong)_1px,transparent_1.2px)] [background-size:22px_22px] [mask-image:radial-gradient(ellipse_at_70%_40%,black,transparent_70%)]" />
        <div aria-hidden className="pointer-events-none absolute -top-40 right-[-10%] h-[560px] w-[760px] rounded-full bg-teal/20 blur-[120px]" />
      <header className="relative mx-auto flex h-16 max-w-[1200px] items-center justify-between px-5 sm:px-8">
        <Logo />
        <nav aria-label="Site" className="flex items-center gap-1 sm:gap-2">
          <button type="button" onClick={() => document.getElementById("views")?.scrollIntoView({ behavior: "smooth" })} className="hidden rounded-md px-3 py-2 text-[14px] text-ink-2 hover:text-ink sm:inline">Dashboards</button>
          <button type="button" onClick={() => document.getElementById("how")?.scrollIntoView({ behavior: "smooth" })} className="hidden rounded-md px-3 py-2 text-[14px] text-ink-2 hover:text-ink md:inline">How it works</button>
          <button type="button" onClick={() => document.getElementById("limits")?.scrollIntoView({ behavior: "smooth" })} className="hidden rounded-md px-3 py-2 text-[14px] text-ink-2 hover:text-ink sm:inline">Limits</button>
          <button type="button" onClick={() => document.getElementById("evidence")?.scrollIntoView({ behavior: "smooth" })} className="hidden rounded-md px-3 py-2 text-[14px] text-ink-2 hover:text-ink sm:inline">Evidence</button>
          <ButtonLink to="/sign-in" variant="primary" size="sm" className="ml-2">
            Open the app
          </ButtonLink>
        </nav>
      </header>

      <section className="relative mx-auto max-w-[1200px] px-5 pt-10 pb-16 sm:px-8 sm:pt-16 lg:pb-24">
        <div className="grid gap-12 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)] lg:items-end">
          <div>
            <h1 className="max-w-[17ch] text-[42px] leading-[1] font-semibold tracking-[-0.042em] sm:text-[58px] lg:text-[64px]">Every 5 seconds, a decision. Or the reason there isn't one.</h1>
            <p className="mt-6 max-w-[52ch] text-[17px] leading-7 text-ink-2">
              AURALIS is a research wrist wearable that reads heart rate and skin conductance, and classifies each 30-second window on the device against a laboratory stressor pattern. The companion app shows every decision with its source and age, and says plainly when the signal was not good enough to decide.
            </p>
            <div className="mt-8 flex flex-wrap gap-3">
              <ButtonLink to="/sign-in?role=patient" variant="primary">
                Open the patient app <ArrowRight className="size-4" aria-hidden />
              </ButtonLink>
              <ButtonLink to="/sign-in?role=clinician" variant="secondary">
                Open the clinician dashboard
              </ButtonLink>
            </div>
          </div>

          <figure className="m-0 overflow-hidden rounded-[var(--radius-lg)] border border-line-strong bg-surface shadow-[0_30px_80px_-30px_rgba(0,0,0,0.6)]" aria-label="Synthetic demonstration stream">
            <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3 text-[12.5px]">
              <span className="inline-flex items-center gap-2 font-medium text-amber">
                <span className="hatch inline-block size-3 rounded-[3px] bg-amber-soft ring-1 ring-amber/40" aria-hidden />
                Synthetic demo stream
              </span>
              <span className="text-ink-3 tabular">{v.window ? `Window ${v.window.seq}` : "Connecting"}</span>
            </div>
            <div className="px-5 pt-5">
              <p className={cx("text-[30px] leading-[1.05] font-semibold tracking-[-0.035em] sm:text-[36px]", v.kind === "pattern" ? "text-amber" : "text-ink")} aria-live="off">
                {v.headline}
              </p>
              <p className="mt-2 max-w-[52ch] text-[13.5px] leading-5 text-ink-3">{v.detail}</p>
              <dl className="mt-4 flex gap-8 text-[13px] tabular">
                <div>
                  <dt className="text-ink-3">Heart rate</dt>
                  <dd className="mt-0.5 text-[20px] font-semibold text-ink">
                    {w?.inference.state === "valid" ? bpm(w.features.hr_mean_bpm) : "—"} <span className="text-[13px] font-normal text-ink-3">bpm</span>
                  </dd>
                </div>
                <div>
                  <dt className="text-ink-3">Wrist EDA</dt>
                  <dd className="mt-0.5 text-[20px] font-semibold text-ink">
                    {w ? microSiemens(w.signal.eda_mean_us) : "—"} <span className="text-[13px] font-normal text-ink-3">µS</span>
                  </dd>
                </div>
              </dl>
            </div>
            <div className="px-5 pt-5 pb-5">
              <Ribbon windows={state.windows} slots={90} height={96} label="Demo windows" />
              <RibbonLegend className="mt-3" />
            </div>
          </figure>
        </div>
      </section>

      </div>

      <TwoViews />

      <section aria-labelledby="wrist" className="mx-auto max-w-[1200px] px-5 py-16 sm:px-8 lg:py-20">
        <div className="grid grid-cols-[minmax(0,1fr)] gap-8 lg:grid-cols-[minmax(0,0.75fr)_minmax(0,1.25fr)] lg:items-center">
          <div>
            <h2 id="wrist" className="max-w-[16ch] text-[30px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[38px]">What is on the wrist</h2>
            <p className="mt-4 max-w-[46ch] text-[16px] leading-7 text-ink-2">A hand-wired P4 perfboard prototype: two physiological sensors, a small controller that makes every decision locally, and a motor it may pulse when the model signals a pattern. Each part's limits are carried through to the screen.</p>
          </div>
          <div>
            <WearableIllustration className="h-auto w-full" />
            <ul className="mt-4 divide-y divide-line border-y border-line sm:hidden">
              {WEARABLE_PARTS.map(([t, d]) => (
                <li key={t} className="flex justify-between gap-4 py-2.5 text-[14px]">
                  <span className="font-medium">{t}</span>
                  <span className="text-right text-ink-3">{d}</span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </section>

      <section id="how" className="border-y border-line bg-surface">
        <div className="mx-auto max-w-[1200px] px-5 py-16 sm:px-8 lg:py-20">
          <h2 className="max-w-[24ch] text-[30px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[38px]">From wrist to screen in four hops</h2>
          <ol className="mt-10 grid gap-px overflow-hidden rounded-[var(--radius-md)] border border-line bg-line sm:grid-cols-2 lg:grid-cols-4">
            {[
              ["Measure", "An optical pulse sensor and two wrist electrodes sample continuously. Motion and skin temperature are logged for diagnostics only."],
              ["Decide on the wrist", "Firmware checks signal quality, then runs Model D, a 7-parameter logistic regression, on each 30 s window. Windows that fail a check are withheld with a reason."],
              ["Validate at the gateway", "A local gateway receives records over encrypted BLE, checks device identity and model version, and stores what passes."],
              ["Show, with provenance", "The patient app and the clinician dashboard display each record with its origin and freshness. Neither recomputes the model or fills a gap."],
            ].map(([t, d], i) => (
              <li key={t} className="bg-surface p-6">
                <div className="text-[13px] text-ink-3 tabular">{i + 1} of 4</div>
                <h3 className="mt-3 text-[18px] font-semibold tracking-[-0.015em]">{t}</h3>
                <p className="mt-2 text-[14.5px] leading-6 text-ink-2">{d}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section id="limits" className="mx-auto max-w-[1200px] px-5 py-16 sm:px-8 lg:py-20">
        <div className="grid gap-10 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
          <div>
            <h2 className="max-w-[18ch] text-[30px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[38px]">What AURALIS will not tell you</h2>
            <p className="mt-4 max-w-[46ch] text-[16px] leading-7 text-ink-2">The interface is built around these limits, not footnoted with them.</p>
          </div>
          <ul className="divide-y divide-line border-y border-line">
            {[
              ["A diagnosis", "It indicates a stress-like pattern resembling a laboratory stressor response. It does not diagnose any condition."],
              ["A stress percentage", "The model's score is an uncalibrated logit. The app shows the decision and the raw score, never a probability or level."],
              ["Calm, when it doesn't know", "A withheld or missing window is shown as withheld or missing, with the reason. It is never counted as calm."],
              ["Numbers the hardware can't measure", "P4 does not measure HRV, SpO₂ or battery percentage. The dashboards show a simulated HRV series, always marked as simulated, to demonstrate the planned view. Battery is uncalibrated millivolts."],
              ["Control over the wearable", "The app cannot trigger, dismiss or delay the wearable's vibration, or recalibrate it remotely."],
            ].map(([t, d]) => (
              <li key={t} className="grid gap-1 py-4 sm:grid-cols-[200px_minmax(0,1fr)] sm:gap-6">
                <span className="text-[15px] font-semibold">{t}</span>
                <span className="text-[14.5px] leading-6 text-ink-2">{d}</span>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section id="evidence" className="bg-surface-2 text-ink">
        <div className="mx-auto max-w-[1200px] px-5 py-16 sm:px-8 lg:py-20">
          <h2 className="max-w-[26ch] text-[30px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[38px]">Where it stands, December 2026</h2>
          <div className="mt-10 grid gap-x-10 gap-y-8 sm:grid-cols-2 lg:grid-cols-4">
            {[
              ["Model D on WESAD", "F1 0.762 ± 0.244 across 15 held-out subjects, shipped configuration. Optimistic: chosen after seeing held-out results."],
              ["On the device", "Firmware 0.6.0 for the P4 perfboard compiles cleanly. Nothing is physically validated yet."],
              ["Gateway", "Contracts for 44 operations and 21 realtime messages are designed. Health endpoints are served; the rest are in progress."],
              ["Bill of materials", "About ₹5,164 for the prototype build, from the ESP32 board to the strap."],
            ].map(([t, d]) => (
              <div key={t} className="border-t border-line-strong pt-4">
                <h3 className="text-[15px] font-semibold">{t}</h3>
                <p className="mt-2 text-[14px] leading-6 text-ink-2">{d}</p>
              </div>
            ))}
          </div>
          <div className="mt-12">
            <Link to="/sign-in" className="inline-flex h-11 items-center gap-2 rounded-[var(--radius-sm)] bg-brand-deep px-4 text-[14px] font-medium text-white hover:bg-brand-deep/90">
              Explore the companion app <ArrowRight className="size-4" aria-hidden />
            </Link>
          </div>
        </div>
      </section>

      <footer className="mx-auto max-w-[1200px] px-5 py-10 text-[13px] leading-6 text-ink-3 sm:px-8">
        <div className="flex flex-wrap items-start justify-between gap-6">
          <div className="max-w-[60ch]">
            <Logo />
            <p className="mt-3">
              A research project of the Department of Medical Electronics Engineering and the Centre for Medical Electronics and Computational Intelligence, Dayananda Sagar College of Engineering, Bengaluru. Not a medical device. Not for diagnosis.
            </p>
          </div>
          <p>Demo content on this page is synthetic.</p>
        </div>
      </footer>
    </div>
  );
}

/** The two experiences, previewed with the same synthetic cohort the dashboards read. */
function TwoViews() {
  const cohort = useCohort();
  const latest = useLatest(LIVE_PATIENT_ID);
  const pd = cohort.get(LIVE_PATIENT_ID);
  const b = pd.baseline;
  const queue = cohort.patients
    .map((p) => ({ p, open: openAlerts(cohort, p.id) }))
    .filter((x) => x.open.length > 0)
    .sort((a, b2) => b2.open.length - a.open.length)
    .slice(0, 4);
  const todayH = (pd.days[pd.days.length - 1]?.validMinutes ?? 0) / 60;
  const goal = 8;
  const hour = new Date(cohort.now).getHours();
  const greet = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  const tiles = [
    { k: "hr" as const, t: "Heart rate", v: latest.hr?.toFixed(0) ?? "—", u: "bpm", c: comparePlain(latest.hr, b.hr.mean, b.hr.sd), bg: "bg-hr-soft", ink: "text-hr", icon: HeartPulse },
    { k: "hrv" as const, t: "HRV", v: latest.hrv?.toFixed(0) ?? "—", u: "ms", c: comparePlain(latest.hrv, b.hrv.mean, b.hrv.sd), bg: "bg-hrv-soft", ink: "text-hrv", icon: Waves },
    { k: "eda" as const, t: "Skin conductance", v: latest.eda?.toFixed(2) ?? "—", u: "µS", c: comparePlain(latest.eda, b.eda.mean, b.eda.sd), bg: "bg-eda-soft", ink: "text-eda", icon: Droplets },
  ];
  return (
    <section id="views" aria-labelledby="views-title" className="mx-auto max-w-[1200px] px-5 py-16 sm:px-8 lg:py-20">
      <div className="max-w-[60ch]">
        <h2 id="views-title" className="text-[30px] leading-[1.1] font-semibold tracking-[-0.03em] sm:text-[38px]">One record, read two ways</h2>
        <p className="mt-4 text-[16px] leading-7 text-ink-2">The participant sees their readings in plain language against their own usual range. The care team sees the same readings with the trends, episodes, questionnaires and alerts needed to review them.</p>
      </div>
      <div className="mt-10 grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <article className="flex flex-col rounded-[28px] bg-[#f7ecee] p-6 text-ink sm:p-8 dark:bg-hr-soft">
          <p className="text-[13.5px] font-medium text-hr">Patient app</p>
          <p className="mt-4 font-serif text-[34px] leading-[1.05] tracking-[-0.02em] sm:text-[40px]">{greet}, Ananya</p>
          <p className="mt-2 text-[14px] text-ink-2">Here is how your monitoring looks today.</p>
          <ul className="mt-6 grid grid-cols-3 gap-2.5" aria-label="Preview of the patient's latest readings">
            {tiles.map(({ k, t, v, u, c, bg, ink, icon: Icon }) => (
              <li key={k} className={cx("rounded-[18px] p-3 sm:p-4", bg, "ring-1 ring-black/[0.04]")}>
                <div className="flex items-center justify-between gap-1">
                  <span className="flex items-center gap-1 text-[12px] font-medium text-ink sm:text-[12.5px]">{t}{k === "hrv" && <SimTag />}</span>
                  <Icon className={cx("hidden size-4 sm:block", ink)} aria-hidden />
                </div>
                <p className="mt-2 font-serif text-[26px] leading-none tabular sm:text-[30px]">
                  {v}
                  <span className="ml-1 font-sans text-[12px] text-ink-2">{u}</span>
                </p>
                <p className="mt-2 text-[11.5px] leading-4 text-ink-2">{c.text}</p>
              </li>
            ))}
          </ul>
          <div className="mt-3 flex items-center gap-4 rounded-[18px] bg-surface px-4 py-3.5 text-ink ring-1 ring-inset ring-line">
            <div className="min-w-0 flex-1">
              <p className="text-[12.5px] text-ink-3">Monitoring today</p>
              <p className="mt-0.5 font-serif text-[22px] leading-none tabular">
                {todayH.toFixed(1)} <span className="font-sans text-[12.5px] text-ink-3">h of {goal} h goal</span>
              </p>
            </div>
            <div className="h-1.5 w-28 overflow-hidden rounded-full bg-line sm:w-40" role="img" aria-label={`${Math.round(Math.min(1, todayH / goal) * 100)}% of the daily wear goal`}>
              <div className="h-full rounded-full bg-teal" style={{ width: `${Math.min(1, todayH / goal) * 100}%` }} />
            </div>
          </div>
          <ul className="mt-6 space-y-2 text-[14.5px] leading-6 text-ink-2">
            <li>Today, week and month trends with your usual range shaded in</li>
            <li>A day timeline of what the wearable noticed and what you logged</li>
            <li>Quick check-ins and the GAD-7 questionnaire, with your history</li>
          </ul>
          <div className="mt-auto pt-7">
            <ButtonLink to="/sign-in?role=patient" variant="primary">
              Open the patient app <ArrowRight className="size-4" aria-hidden />
            </ButtonLink>
          </div>
        </article>

        <article className="flex flex-col rounded-[var(--radius-lg)] border border-line bg-surface p-6 sm:p-8">
          <p className="text-[13.5px] font-medium text-teal">Clinician dashboard</p>
          <p className="mt-4 text-[26px] leading-[1.15] font-semibold tracking-[-0.025em] sm:text-[30px]">{cohort.patients.length} participants, {queue.length ? `${cohort.patients.filter((p) => openAlerts(cohort, p.id).length).length} waiting for review` : "nothing waiting"}</p>
          <p className="mt-2 text-[14px] text-ink-2">The attention queue, most open alerts first.</p>
          <ul className="mt-6 divide-y divide-line rounded-[var(--radius-md)] border border-line" aria-label="Preview of the clinician attention queue">
            {queue.map(({ p, open }) => (
              <li key={p.id} className="flex items-center gap-3 px-3.5 py-2.5">
                <Avatar patient={p} size="sm" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13.5px] font-medium text-ink">{p.name}</span>
                  <span className="block truncate text-[12px] text-amber">{open[0]!.title}{open.length > 1 ? `, and ${open.length - 1} more` : ""}</span>
                </span>
                <span className="hidden sm:inline-flex">
                  <StatusPill status={cohort.status(p.id)} />
                </span>
              </li>
            ))}
          </ul>
          <ul className="mt-6 space-y-2 text-[14.5px] leading-6 text-ink-2">
            <li>Searchable participant list with latest values against each baseline</li>
            <li>Per-participant monitoring: heart rate, HRV and EDA trends, episodes and an event timeline</li>
            <li>Alert inbox with review status, adjustable thresholds and weekly reports</li>
          </ul>
          <div className="mt-auto pt-7">
            <ButtonLink to="/sign-in?role=clinician" variant="secondary">
              Open the clinician dashboard <ArrowRight className="size-4" aria-hidden />
            </ButtonLink>
          </div>
        </article>
      </div>
      <p className="mt-5 max-w-[80ch] text-[13px] leading-5 text-ink-3">Both previews read the same synthetic cohort of 24 fictional participants. Patterns are model detections, not diagnoses.</p>
    </section>
  );
}
