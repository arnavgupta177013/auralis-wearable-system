import { Link } from "react-router-dom";
import { useCohort } from "../../../data/cohort/hooks";
import { useApp, useNow, useStream } from "../../../state/context";
import { DailyBars } from "../../../components/charts/Charts";
import { Ribbon, RibbonLegend } from "../../../components/Ribbon";
import { KeyValues, Mono, Pill } from "../../../components/ui";
import { CONNECTION_STATES } from "../../../domain/codes";
import { STATUS_META, Section, StatusPill, ago, when } from "../common";

export function DeviceTab({ pid }: { pid: string }) {
  const cohort = useCohort();
  const { prefs } = useApp();
  const pd = cohort.get(pid);
  const p = pd.patient;
  const status = cohort.status(pid);
  const days = pd.days.slice(-14);
  const events = pd.syncs.filter((e) => cohort.now - e.at < 14 * 86400_000).slice().reverse();
  const missing = days.reduce((a, d) => a + d.missingMinutes, 0) / 60;
  return (
    <div className="space-y-5">
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Section id="dv" title="Wearable" aside={<StatusPill status={status} />}>
          <div className="px-5 pb-5">
            <KeyValues
              rows={[
                ["Status", STATUS_META[status].detail],
                ["Last data received", p.live ? "Streaming now" : `${ago(pd.lastSyncAt, cohort.now)} (${when(pd.lastSyncAt, prefs.timeFormat)})`],
                ["Device ID", <Mono key="d">{p.deviceId}</Mono>],
                ["Hardware", "Perfboard P4, XIAO ESP32-C3"],
                ["Firmware", "auralis_model_d 0.6.0, BLE protocol 1.2"],
                ["Model", "Model D, feature spec stepc-1, digest f52d357a"],
                ["Battery (uncalibrated)", `${pd.batteryMv} mV`],
                ["Physical verification", "Not verified"],
              ]}
            />
          </div>
        </Section>
        {p.live ? <LiveLink /> : (
          <Section id="lk" title="Link quality, 14 days">
            <div className="px-5 pb-5">
              <p className="text-[13.5px] leading-6 text-ink-2">
                {missing < 0.5 ? "The link was reliable: almost everything the wearable measured while worn reached the gateway." : `${missing.toFixed(1)} h of worn time never reached the gateway. The wearable does not buffer, so those periods are permanently missing.`}
              </p>
              <dl className="mt-4 grid grid-cols-3 gap-3 tabular">
                <div>
                  <dt className="text-[12.5px] text-ink-3">Worn</dt>
                  <dd className="text-[20px] font-semibold text-ink">{(days.reduce((a, d) => a + d.wornMinutes, 0) / 60).toFixed(0)} h</dd>
                </div>
                <div>
                  <dt className="text-[12.5px] text-ink-3">Valid</dt>
                  <dd className="text-[20px] font-semibold text-ink">{(days.reduce((a, d) => a + d.validMinutes, 0) / 60).toFixed(0)} h</dd>
                </div>
                <div>
                  <dt className="text-[12.5px] text-ink-3">Not received</dt>
                  <dd className="text-[20px] font-semibold text-ink">{missing.toFixed(1)} h</dd>
                </div>
              </dl>
            </div>
          </Section>
        )}
      </div>
      <Section id="cov" title="Data coverage, 14 days" sub="Valid hours per day against an 8-hour wear goal; pattern episodes below.">
        <div className="px-2 pb-2 sm:px-3">
          <DailyBars days={days} goalHours={8} />
        </div>
      </Section>
      <Section id="ev" title="Connection and calibration log, 14 days">
        {events.length === 0 ? (
          <p className="px-5 pb-5 text-[13.5px] text-ink-3">No events.</p>
        ) : (
          <ol tabIndex={0} aria-label="Device event log" className="scrollbar-thin max-h-[420px] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ink divide-y divide-line overflow-y-auto border-t border-line">
            {events.map((e, i) => (
              <li key={i} className="flex items-center gap-3 px-5 py-2.5 text-[13.5px]">
                <span className={e.kind === "disconnect" ? "size-2 rounded-full bg-red" : e.kind === "reconnect" ? "size-2 rounded-full bg-teal" : "size-2 rounded-full bg-quiet"} aria-hidden />
                <span className="min-w-0 flex-1 text-ink">{e.detail}</span>
                <time className="shrink-0 text-[12px] text-ink-3 tabular">{when(e.at, prefs.timeFormat)}</time>
              </li>
            ))}
          </ol>
        )}
      </Section>
    </div>
  );
}

function LiveLink() {
  const windows = useStream((s) => s.windows);
  const connection = useStream((s) => s.connection);
  const now = useNow();
  const last = useStream((s) => s.lastInferenceAt);
  const cs = connection ? CONNECTION_STATES[connection] : null;
  return (
    <Section id="live" title="Live stream" aside={cs && <Pill tone={cs.tone} live={connection === "streaming"}>{cs.label}</Pill>} sub={`Shared with the participant's own app. Last window ${last ? ago(Date.parse(last), now) : "not yet received"}.`}>
      <div className="px-5 pb-5">
        <Ribbon windows={windows} slots={90} height={70} label="Live windows" />
        <RibbonLegend className="mt-3" />
        <Link to="/app/live" className="mt-3 inline-block text-[13px] font-medium text-teal-ink hover:underline">
          Open the live view this participant sees
        </Link>
      </div>
    </Section>
  );
}
