import { StaleStatusNotice } from "../../components/StaleStatus";
import { useNow, useStream } from "../../state/context";
import { Bar, KeyValues, Notice, PageHeader, Panel, PanelHeader, Pill, cx } from "../../components/ui";
import { CALIBRATION_FLAGS, RELIABILITY_STATES, describe } from "../../domain/codes";
import type { ReliabilityState } from "../../domain/contracts";
import { duration, humanize, permille } from "../../lib/format";
import { EventLine } from "../alerts/EventLine";

const PATH: ReliabilityState[] = ["startup", "warmup", "calibration_required", "calibrating", "monitoring_ready"];
const SIDE: { state: ReliabilityState; after: ReliabilityState }[] = [
  { state: "calibration_rejected", after: "calibrating" },
  { state: "degraded_signal", after: "monitoring_ready" },
  { state: "sensor_fault", after: "monitoring_ready" },
  { state: "recovery", after: "monitoring_ready" },
  { state: "latched_fault", after: "monitoring_ready" },
];

export function Calibration() {
  const now = useNow();
  const st = useStream((s) => s.status);
  const events = useStream((s) => s.events);
  const latest = useStream((s) => s.windows[s.windows.length - 1] ?? null);
  const calEvents = events.filter((e) => e.event.kind === "calibration" || e.event.kind === "calibration_invalidated" || (e.event.kind === "reliability_state" && ["calibrating", "calibration_rejected", "calibration_required", "warmup"].includes(e.event.to_state)));
  const state = st?.reliability.state ?? null;
  const prog = permille(st?.calibration.progress_permille);
  const warm = permille(st?.calibration.warmup_permille);
  const remainingMs = st?.calibration.progress_permille != null ? ((1000 - st.calibration.progress_permille) / 1000) * 300000 : null;
  const lastFlags = calEvents.find((e) => e.event.kind === "calibration")?.event;

  return (
    <div>
      <PageHeader
        title="Calibration and readiness"
        lede="Model D compares each window with your own resting baseline. The wearable records that baseline in a 5-minute calibration, started on the wearable itself. This app shows progress; it cannot start, stop or reset calibration."
      />

      <StaleStatusNotice />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <Panel aria-labelledby="cal-state" className="rounded-[var(--radius-lg)]">
          <PanelHeader id="cal-state" title="Where the wearable is" aside={state && <Pill tone={RELIABILITY_STATES[state].tone}>{RELIABILITY_STATES[state].label}</Pill>} />
          <div className="px-5 pb-6">
            <ol className="grid grid-cols-1 gap-2 sm:grid-cols-5" aria-label="Main readiness path">
              {PATH.map((p, i) => {
                const idx = state ? PATH.indexOf(state) : -1;
                const mainIdx = idx >= 0 ? idx : state && SIDE.find((s) => s.state === state) ? PATH.indexOf(SIDE.find((s) => s.state === state)!.after) : -1;
                const isCurrent = p === state;
                const isPast = mainIdx > i || (state === "monitoring_ready" && i < PATH.length - 1);
                return (
                  <li key={p} aria-current={isCurrent ? "step" : undefined} className={cx("relative rounded-[var(--radius-sm)] border px-3 py-3", isCurrent ? "border-brand bg-brand-soft text-ink" : isPast ? "border-teal/40 bg-teal-soft text-teal-ink" : "border-line text-ink-3")}>
                    <div className="text-[11.5px] tabular">Step {i + 1}</div>
                    <div className="text-[13.5px] font-medium">{RELIABILITY_STATES[p].label}</div>
                  </li>
                );
              })}
            </ol>
            <div className="mt-3 flex flex-wrap gap-2" aria-label="Other states">
              {SIDE.map((s) => (
                <span key={s.state} className={cx("rounded-full border px-2.5 py-1 text-[12px]", s.state === state ? "border-amber bg-amber-soft font-medium text-amber" : "border-line text-ink-3")}>
                  {RELIABILITY_STATES[s.state].label}
                </span>
              ))}
            </div>
            {state && <p className="mt-4 text-[14px] leading-6 text-ink-2">{RELIABILITY_STATES[state].detail}</p>}

            <div className="mt-6 grid gap-5 sm:grid-cols-2">
              <div>
                <div className="mb-1.5 flex items-baseline justify-between text-[13px]">
                  <span className="text-ink-3">Filter warm-up</span>
                  <span className="text-ink tabular">{warm === null ? "—" : `${Math.round(warm)}%`}</span>
                </div>
                <Bar label="Filter warm-up" value={warm} tone="quiet" />
              </div>
              <div>
                <div className="mb-1.5 flex items-baseline justify-between text-[13px]">
                  <span className="text-ink-3">Calibration</span>
                  <span className="text-ink tabular">{st?.calibration.valid ? "Accepted" : prog === null ? "Not running" : `${Math.round(prog)}%, about ${duration(remainingMs)} left`}</span>
                </div>
                <Bar label="Calibration progress" value={st?.calibration.valid ? 100 : prog} tone={st?.calibration.valid ? "teal" : "quiet"} />
              </div>
            </div>
            {latest?.window.phase === "calibrating" && latest.window.signal.ppg_quality != null && latest.window.signal.ppg_quality < 0.45 && (
              <div className="mt-5">
                <Notice tone="amber" title="Signal quality is low during calibration">Movement or poor contact now can lead to a rejected calibration. Keep your hand still and resting.</Notice>
              </div>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="cal-how">
          <PanelHeader id="cal-how" title="How to calibrate" sub="From the Model D calibration procedure" />
          <ol className="space-y-3 px-5 pb-5 text-[14px] leading-6 text-ink-2">
            {[
              "Put the wearable on and keep it on for the whole session.",
              "Let it run for at least a minute before calibrating so the filters settle.",
              "Start calibration on the wearable, then sit still and at rest for 5 minutes: seated, hand resting, no talking, walking, eating or drinking.",
              "Do not calibrate during or straight after exercise or a stressful event.",
              "Recalibrate whenever the electrodes are re-placed.",
            ].map((t, i) => (
              <li key={i} className="flex gap-3">
                <span className="grid size-6 shrink-0 place-items-center rounded-full bg-surface-2 text-[12px] font-semibold text-ink tabular">{i + 1}</span>
                <span>{t}</span>
              </li>
            ))}
          </ol>
          <p className="border-t border-line px-5 py-3 text-[12.5px] leading-5 text-ink-3">The 60-second warm-up recommendation and calibration validity rules are untested on the prototype.</p>
        </Panel>
      </div>

      <div className="mt-5 grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Panel aria-labelledby="cal-counts">
          <PanelHeader id="cal-counts" title="Calibration record, this boot" />
          <div className="px-5 pb-5">
            {st ? (
              <KeyValues
                rows={[
                  ["Calibration held", st.calibration.valid ? "Yes" : "No"],
                  ["Last outcome", humanize(st.calibration.last_outcome)],
                  ["Accepted", String(st.calibration.accepted)],
                  ["Rejected", String(st.calibration.rejected)],
                  ["Interrupted", String(st.calibration.interrupted)],
                  ["Last invalidation", humanize(st.calibration.last_invalidation)],
                  ["Eligible to classify", st.reliability.inference_eligible ? "Yes" : "No"],
                ]}
              />
            ) : (
              <p className="text-[13.5px] text-ink-3">No device status received.</p>
            )}
            {lastFlags && lastFlags.kind === "calibration" && lastFlags.flags.length > 0 && (
              <div className="mt-4 space-y-2">
                <h3 className="text-[13px] font-semibold text-ink">Why the last calibration was rejected</h3>
                {lastFlags.flags.map((f) => {
                  const t = describe(CALIBRATION_FLAGS, f);
                  return (
                    <Notice key={f} tone="amber" title={t.title}>
                      {t.detail} {t.action}
                    </Notice>
                  );
                })}
              </div>
            )}
          </div>
        </Panel>
        <Panel aria-labelledby="cal-events">
          <PanelHeader id="cal-events" title="Calibration events" />
          {calEvents.length ? (
            <ol className="px-5 pb-3">
              {calEvents.slice(0, 10).map((e) => (
                <EventLine key={e.key} row={e} now={now} />
              ))}
            </ol>
          ) : (
            <p className="px-5 pb-5 text-[13.5px] text-ink-3">No calibration events in this session. Choose the “Calibration from power-on” scenario in the simulator controls to watch one.</p>
          )}
        </Panel>
      </div>
    </div>
  );
}
