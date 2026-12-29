import { useMemo } from "react";
import { Link } from "react-router-dom";
import { Sparkline } from "../../components/Sparkline";
import { ArrowUpRight, Plug } from "lucide-react";
import { useApp, useNow, useStream } from "../../state/context";
import { SENSOR_BEAT_NOTE, useSensorBeat } from "../../state/sensorBeat";
import { liveView } from "../../domain/view";
import { Ribbon, RibbonLegend } from "../../components/Ribbon";
import { Bar, ButtonLink, KeyValues, Panel, PanelHeader, Pill, Reading, cx, toneText } from "../../components/ui";
import { age, bpm, clock, duration, fixed, humanize, microSiemens, millivolts, permille } from "../../lib/format";
import { FAULTS, INHIBITS, INTERLOCKS, RELIABILITY_STATES, describe } from "../../domain/codes";
import { EventLine } from "../alerts/EventLine";
import { effectiveFreshness } from "../../state/stream";

export function Overview() {
  const beat = useSensorBeat();
  const now = useNow();
  const state = useStream((s) => s);
  const { prefs } = useApp();
  const v = liveView(state, now);
  const w = v.window?.window ?? null;
  const status = state.status;
  const statusFresh = effectiveFreshness(state, "status", now);
  const statusStale = status !== null && statusFresh !== "current";
  const asOf = statusStale ? <Pill tone="quiet" icon={false}>As of {age(state.lastStatusAt, now)}</Pill> : null;
  const dim = statusStale ? "opacity-50 grayscale" : undefined;
  const stale = !v.showLiveValues;
  const recent = useMemo(() => {
    const last = state.windows[state.windows.length - 1];
    if (!last) return [];
    // one slot per sequence number so missing windows stay gaps in the sparkline
    const bySeq = new Map(state.windows.map((x) => [x.seq, x]));
    const out: typeof state.windows = [];
    for (let q = last.seq - 59; q <= last.seq; q++) {
      const r = bySeq.get(q);
      if (r) out.push(r);
      else out.push({ ...last, key: `gap${q}`, window: { ...last.window, inference: { ...last.window.inference, state: "withheld" }, signal: { ...last.window.signal, eda_mean_us: null } } });
    }
    return out;
  }, [state.windows]);

  const action = (() => {
    switch (v.kind) {
      case "pattern":
      case "no_pattern":
        return { to: "/app/live", label: "Open live monitoring" };
      case "withheld":
        return { to: "/app/settings#fit", label: "Check fit and contact" };
      case "warming_up":
      case "calibrating":
        return { to: "/app/calibration", label: "Calibration progress" };
      case "incompatible":
        return { to: "/app/device", label: "See why it was refused" };
      case "gateway_unreachable":
        return { to: "/app/settings#troubleshooting", label: "Troubleshoot the gateway" };
      default:
        return { to: "/app/device", label: "Device and connection" };
    }
  })();

  const hrMissing = w ? (w.inference.state === "valid" ? "Not computed for this window." : "Shown only for valid windows.") : "No window received yet.";

  return (
    <div className="space-y-5">
      <h1 className="sr-only">Overview</h1>
      <Panel className="relative overflow-hidden rounded-[var(--radius-lg)]" aria-label="Current state">
        <div aria-hidden className={cx("pointer-events-none absolute -top-32 -left-24 h-80 w-[520px] rounded-full blur-[90px] transition-colors duration-700", v.tone === "amber" ? "bg-amber/15" : v.tone === "teal" ? "bg-teal/12" : v.tone === "red" ? "bg-red/12" : "bg-quiet/10")} />
        <div className="relative grid gap-6 px-5 pt-6 pb-5 sm:px-7 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)] lg:gap-10">
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2 text-[13px] text-ink-3">
              <span className={cx("inline-block size-2.5 rounded-full", v.tone === "teal" ? "bg-teal" : v.tone === "amber" ? "bg-amber" : v.tone === "red" ? "bg-red" : "bg-quiet")} aria-hidden />
              {v.window ? (
                <span className="tabular">
                  Window {v.window.seq}, ended {clock(v.window.endAt, prefs.timeFormat, true)}, received {age(v.window.receivedAt, now)}
                </span>
              ) : (
                <span>No window yet</span>
              )}
            </div>
            <p className="mt-3 max-w-[18ch] text-[40px] leading-[1.02] font-semibold tracking-[-0.035em] text-ink sm:text-[52px]" aria-live="polite">
              {v.headline}
            </p>
            <p className="mt-3 max-w-[56ch] text-[15px] leading-6 text-ink-2">{v.detail}</p>
            <div className="mt-5 flex flex-wrap items-center gap-3">
              <ButtonLink to={action.to} variant="primary">
                {action.label}
                <ArrowUpRight className="size-4" aria-hidden />
              </ButtonLink>
              {w && w.inference.state === "valid" && (
                <span className="text-[13px] text-ink-3 tabular">
                  Model score {fixed(w.score.logit, 2)} against threshold {fixed(w.score.threshold, 3)} (uncalibrated logit, not a probability)
                </span>
              )}
            </div>
          </div>
          <div className="grid grid-cols-2 content-start gap-x-6 gap-y-6 border-t border-line pt-5 lg:border-t-0 lg:border-l lg:pt-0 lg:pl-10">
            <div>
              <Reading size="lg" label="Heart rate, 30 s mean" value={w && w.inference.state === "valid" ? bpm(w.features.hr_mean_bpm) : beat != null ? bpm(beat) : "—"} unit="bpm" stale={stale && (w?.inference.state === "valid" || beat == null)} missingReason={hrMissing} note={w?.inference.state !== "valid" && beat != null ? SENSOR_BEAT_NOTE : undefined} />
              <Sparkline className="mt-3" tone="ink" stale={stale} values={recent.map((r) => (r.window.inference.state === "valid" ? r.window.features.hr_mean_bpm : null))} />
              <div className="mt-1 text-[11.5px] text-ink-3">Last 5 min, valid windows only</div>
            </div>
            <div>
              <Reading size="lg" label="Wrist skin conductance" value={w ? microSiemens(w.signal.eda_mean_us) : "—"} unit="µS" stale={stale} missingReason="No EDA value in the latest window." />
              <Sparkline className="mt-3" stale={stale} values={recent.map((r) => r.window.signal.eda_mean_us)} />
              <div className="mt-1 text-[11.5px] text-ink-3 tabular">Last 5 min. Range in latest window {w ? microSiemens(w.signal.eda_range_us) : "—"} µS</div>
            </div>
            <div className="col-span-2">
              <div className="mb-1.5 flex items-baseline justify-between text-[13px]">
                <span className="text-ink-3">Pulse signal quality</span>
                <span className="text-ink tabular">{w?.signal.ppg_quality != null ? `${fixed(w.signal.ppg_quality, 2)} of 1` : "—"}</span>
              </div>
              <Bar label="Pulse signal quality" value={w?.signal.ppg_quality != null ? w.signal.ppg_quality * 100 : null} tone={(w?.signal.ppg_quality ?? 0) < 0.4 ? "amber" : "teal"} />
              <p className="mt-1.5 text-[12.5px] leading-5 text-ink-3">Device-reported quality score. What counts as good contact still needs physical data.</p>
            </div>
          </div>
        </div>
        <div className="relative border-t border-line bg-surface-2/50 px-5 pt-4 pb-4 sm:px-7">
          <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-[13.5px] font-semibold text-ink">Last 10 minutes, one mark per 5 s</h2>
            <Link to="/app/live" className="text-[13px] font-medium text-teal-ink hover:underline">
              Full timeline
            </Link>
          </div>
          <Ribbon windows={state.windows} slots={120} height={64} stale={stale && v.kind !== "withheld"} />
          <RibbonLegend className="mt-3" />
        </div>
      </Panel>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-3">
        <Panel aria-labelledby="ov-ready">
          <PanelHeader id="ov-ready" title="Readiness" aside={asOf ?? (status && <Pill tone={RELIABILITY_STATES[status.reliability.state].tone}>{RELIABILITY_STATES[status.reliability.state].label}</Pill>)} />
          <div className={cx("space-y-4 px-5 pb-5", dim)}>
            {status ? (
              <>
                <p className="text-[13.5px] leading-5 text-ink-2">{RELIABILITY_STATES[status.reliability.state].detail}</p>
                <ProgressRow label="Warm-up" v={permille(status.calibration.warmup_permille)} />
                <ProgressRow label="Calibration" v={status.calibration.valid ? 100 : permille(status.calibration.progress_permille)} done={status.calibration.valid} />
                <KeyValues
                  rows={[
                    ["Eligible to classify", status.reliability.inference_eligible ? "Yes" : "No"],
                    ["Calibrations accepted / rejected", `${status.calibration.accepted} / ${status.calibration.rejected}`],
                    ["Active faults", status.reliability.faults.length ? status.reliability.faults.map((f) => describe(FAULTS, f).title).join(", ") : "None reported"],
                  ]}
                />
              </>
            ) : (
              <p className="text-[13.5px] text-ink-3">No device status received.</p>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="ov-alert">
          <PanelHeader id="ov-alert" title="Wearable vibration alert" sub="Decided on the wearable. Read-only here." aside={asOf} />
          <div className={cx("space-y-3 px-5 pb-5", dim)}>
            {status ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <Pill tone={status.alert.state === "active" ? "amber" : status.alert.state === "inhibited" ? "red" : "quiet"} icon={false}>
                    {humanize(status.alert.state)}
                  </Pill>
                  {status.alert.cooldown_remaining_ms != null && <span className="text-[13px] text-ink-3 tabular">Cooldown {duration(status.alert.cooldown_remaining_ms)}</span>}
                </div>
                <KeyValues
                  rows={[
                    ["Vibration permitted", status.alert.actuator_permitted ? "Yes" : "No"],
                    ["Motor commanded now", status.alert.actuator_commanded ? "Yes, by firmware" : "No"],
                    ["Physical vibration", "Not verified"],
                  ]}
                />
                {status.alert.inhibit.filter((i) => i !== "no_active_alert").length > 0 && (
                  <ul className="space-y-1 text-[13px] leading-5 text-ink-2">
                    {status.alert.inhibit
                      .filter((i) => i !== "no_active_alert")
                      .map((i) => (
                        <li key={i}>
                          <span className="font-medium text-ink">{describe(INHIBITS, i).title}.</span> {describe(INHIBITS, i).detail}
                        </li>
                      ))}
                  </ul>
                )}
              </>
            ) : (
              <p className="text-[13.5px] text-ink-3">No device status received.</p>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="ov-power">
          <PanelHeader id="ov-power" title="Power" sub="Battery voltage is uncalibrated; no percentage is shown." aside={asOf} />
          <div className={cx("space-y-3 px-5 pb-5", dim)}>
            {status?.hardware ? (
              <>
                <Reading label="Battery voltage (uncalibrated)" value={millivolts(status.hardware.power.battery_mv).replace(" mV", "")} unit="mV" stale={statusFresh !== "current"} missingReason="Battery not measured." />
                <KeyValues
                  rows={[
                    ["Battery state", <Pill key="b" tone={status.hardware.power.battery_state === "low" ? "amber" : status.hardware.power.battery_state === "ok" ? "teal" : "quiet"}>{humanize(status.hardware.power.battery_state)}</Pill>],
                    [
                      <span key="u" className="inline-flex items-center gap-1.5">
                        <Plug className="size-3.5" aria-hidden />
                        USB power
                      </span>,
                      humanize(status.hardware.power.usb),
                    ],
                    ["Interlock", status.hardware.power.interlock.length ? status.hardware.power.interlock.map((i) => describe(INTERLOCKS, i).title).join(", ") : "None"],
                  ]}
                />
              </>
            ) : (
              <p className="text-[13.5px] text-ink-3">Battery not measured.</p>
            )}
          </div>
        </Panel>
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
        <Panel aria-labelledby="ov-events">
          <PanelHeader id="ov-events" title="Recent device events" aside={<Link to="/app/alerts" className="text-[13px] font-medium text-teal-ink hover:underline">All events</Link>} />
          {state.events.length ? (
            <ol className="px-5 pb-3">
              {state.events.slice(0, 6).map((e) => (
                <EventLine key={e.key} row={e} now={now} />
              ))}
            </ol>
          ) : (
            <p className="px-5 pb-5 text-[13.5px] text-ink-3">No events yet in this session.</p>
          )}
        </Panel>
        <Panel aria-labelledby="ov-device">
          <PanelHeader id="ov-device" title="Device" aside={<Link to="/app/device" className="text-[13px] font-medium text-teal-ink hover:underline">Details</Link>} />
          <div className="px-5 pb-5">
            <KeyValues
              rows={[
                ["Hardware", status?.hardware ? `${humanize(status.hardware.hw_revision)} (${status.hardware.board})` : state.compatibility?.hardware_line ?? "—"],
                ["Compatibility", state.compatibility ? <span className={toneText[state.compatibility.verdict === "compatible" ? "teal" : "red"]}>{humanize(state.compatibility.verdict)}</span> : "—"],
                ["Pulse sensor", status ? humanize(status.sensors.ppg.status) : "—"],
                ["EDA converter", status ? humanize(status.sensors.eda.status) : "—"],
                ["Status received", age(state.lastStatusAt, now)],
                ["Physical verification", "Not verified"],
              ]}
            />
          </div>
        </Panel>
      </div>
    </div>
  );
}

function ProgressRow({ label, v, done }: { label: string; v: number | null; done?: boolean }) {
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between text-[13px]">
        <span className="text-ink-3">{label}</span>
        <span className="text-ink tabular">{done ? "Complete" : v === null ? "—" : `${Math.round(v)}%`}</span>
      </div>
      <Bar label={label} value={done ? 100 : v} tone={done ? "teal" : "quiet"} />
    </div>
  );
}
