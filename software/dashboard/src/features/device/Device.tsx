import { StaleStatusNotice } from "../../components/StaleStatus";
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Bluetooth, Cpu, Droplets, HeartPulse, Laptop, Move, Radio, Server, Watch } from "lucide-react";
import { ApiError } from "../../data/adapter";
import type { DeviceStatus, FeatureAvailability } from "../../domain/contracts";
import { useApp, useNow, useStream } from "../../state/context";
import { CAPABILITIES, CONNECTION_STATES, ERROR_CODES, FAULTS, FINDINGS, SENSOR_STATUS, describe } from "../../domain/codes";
import { DeviceManager } from "./DeviceManager";
import { Button, Dialog, ErrorNotice, KeyValues, Mono, Notice, PageHeader, Panel, PanelHeader, Pill, Skeleton, cx } from "../../components/ui";
import { age, clock, humanize } from "../../lib/format";
import { gatewayLink } from "../../state/stream";

export function Device() {
  const { source, deviceId, prefs, liveProblem, session } = useApp();
  const qc = useQueryClient();
  const now = useNow();
  const state = useStream((s) => s);
  const backend = source.kind === "http";
  // Re-read while the page is open: identity and firmware come from the device's DEVICE_INFO, recorded at connection.
  const device = useQuery({ queryKey: ["device", deviceId], queryFn: () => source.rest.get_device(deviceId!), enabled: deviceId !== null, refetchInterval: 10_000 });
  const caps = useQuery({ queryKey: ["capabilities", deviceId], queryFn: () => source.rest.get_device_capabilities(deviceId!), enabled: deviceId !== null });
  // Link diagnostics are planned in the gateway, not served: backend mode does not ask for them.
  const link = useQuery({ queryKey: ["link", deviceId], queryFn: () => source.rest.get_link_diagnostics(deviceId!), refetchInterval: 10000, enabled: deviceId !== null && !backend });
  const features = useQuery({ queryKey: ["features"], queryFn: () => source.rest.list_feature_availability(), refetchInterval: 30_000 });
  const discovery = useQuery({ queryKey: ["discovery"], queryFn: () => source.rest.get_discovery(), enabled: backend && deviceId === null, refetchInterval: 15000 });
  const transport = useQuery({ queryKey: ["transport"], queryFn: () => source.rest.get_transport(), enabled: backend, staleTime: 60_000 });
  const usbBench = transport.data?.link === "usb_serial_bench";
  const [pairing, setPairing] = useState(false);
  const info = device.data?.last_device_info;
  const st = state.status;
  const compat = state.compatibility;
  const gw = gatewayLink(state, now);
  const reconnect = useMutation({ mutationFn: () => source.rest.request_connection(deviceId!) });
  // Removing a device is an admin operation of the gateway: offered only to a browser enrolled with administration.
  const admin = backend && Boolean(session?.scopes.includes("admin"));
  const [removing, setRemoving] = useState(false);
  const remove = useMutation({
    mutationFn: () => source.rest.revoke_device(deviceId!, crypto.randomUUID()),
    onSuccess: () => {
      setRemoving(false);
      void qc.invalidateQueries({ queryKey: ["devices"] });
      void qc.invalidateQueries({ queryKey: ["device", deviceId] });
    },
  });
  // The latest window's own signal measurements: shown even when the window was withheld, never derived.
  const lastSignal = state.windows.at(-1)?.window.signal ?? null;
  const fx = (v: number | null | undefined, d: number, unit: string) => (v === null || v === undefined || !Number.isFinite(v) ? null : `${v.toFixed(d)} ${unit}`);
  const heldForConsent = state.connection === "disconnected" && state.connectionReason?.includes("consent");

  return (
    <div>
      <PageHeader
        title="Device"
        lede="The as-built P4 perfboard: a Seeed XIAO ESP32-C3 with a MAX30100 pulse sensor, an MPU6500 motion sensor and an ADS1115 converter for skin conductance and skin temperature. The gateway owns the BLE link; this page shows what it reports."
        actions={<Button onClick={() => setPairing(true)}>Pair a device</Button>}
      />

      {(usbBench || state.benchOnly) && (
        <div className="mb-5">
          <Notice tone="amber" title="Bench only: never connect a person">
            {usbBench ? "The gateway runs the USB bench link. " : ""}
            {state.benchOnly
              ? "This wearable runs its bench-only configuration: the electrodes are excited for resistor fixtures without the battery-only interlock. "
              : "Only the diagnostic bench firmware is accepted on this link. "}
            Connect test fixtures (a resistor on the electrode terminals, a reflective target over the pulse sensor). The values are bench
            measurements of those fixtures, not physiological data.
          </Notice>
        </div>
      )}
      {backend && deviceId === null && (
        <div className="mb-5">
          <Notice tone="quiet" title="No device registered with the gateway">
            Live values appear only from a registered device, and the gateway decides what counts as one.
            {discovery.data && (
              <>
                {" "}
                Device adapter: <strong className="font-medium">{humanize(discovery.data.adapter)}</strong>.{" "}
                {discovery.data.guidance.join(" ")}
              </>
            )}
            {discovery.error && <> {describe(ERROR_CODES, discovery.error instanceof ApiError ? discovery.error.code : "internal_error").detail}</>}
          </Notice>
        </div>
      )}
      {liveProblem && (
        <div className="mb-5">
          <ErrorNotice error={liveProblem} />
        </div>
      )}
      {backend && deviceId !== null && !heldForConsent && (state.connection === "disconnected" || state.connection === "faulted") && (
        <div className="mb-5">
          <Notice
            tone="amber"
            title={state.connection === "faulted" ? "Connection problem" : "Wearable disconnected"}
            action={
              <Button size="sm" variant="primary" disabled={reconnect.isPending} onClick={() => reconnect.mutate()}>
                {reconnect.isPending ? "Connecting…" : "Connect"}
              </Button>
            }
          >
            The gateway is not connected to this device. Asking it to connect needs the storage consent; the time while
            disconnected stays a gap.
            {reconnect.data && !reconnect.data.accepted && <> The gateway did not start a connection{reconnect.data.reason ? ` (${humanize(reconnect.data.reason)})` : ""}.</>}
            {reconnect.error != null && <> {describe(ERROR_CODES, reconnect.error instanceof ApiError ? reconnect.error.code : "internal_error").detail}</>}
          </Notice>
        </div>
      )}
      {heldForConsent && (
        <div className="mb-5">
          <Notice
            tone="amber"
            title="Disconnected: storage consent was withdrawn"
            action={
              <Button size="sm" variant="primary" disabled={reconnect.isPending} onClick={() => reconnect.mutate()}>
                {reconnect.isPending ? "Connecting…" : "Connect again"}
              </Button>
            }
          >
            Nothing resumes by itself. Connecting again needs the storage consent; the time while disconnected stays a gap.
            {reconnect.error instanceof ApiError && reconnect.error.code === "consent_required" && (
              <>
                {" "}
                <Link to="/app/consent" className="font-medium underline">
                  Grant it on the Consent screen first.
                </Link>
              </>
            )}
          </Notice>
        </div>
      )}

      <Dialog
        open={removing}
        onClose={() => { setRemoving(false); remove.reset(); }}
        title="Remove this device?"
        footer={
          <Button variant="danger" disabled={remove.isPending} onClick={() => remove.mutate()}>
            {remove.isPending ? "Removing…" : "Remove device"}
          </Button>
        }
      >
        <div className="space-y-3 text-[14px] leading-6 text-ink-2">
          <p>The gateway disconnects the wearable and refuses its connections from now on. Its stored records are kept until you delete them. To use it again, pair it as a new device.</p>
          {remove.error && <ErrorNotice error={remove.error} />}
        </div>
      </Dialog>

      <DeviceManager />

      <HardwareOverview info={info} st={st} connection={state.connection} />

      <StaleStatusNotice />
      <Panel className="mb-5" aria-labelledby="dev-path">
        <PanelHeader id="dev-path" title="Data path" sub="The browser never talks to the wearable directly; the local gateway owns BLE, decoding and compatibility." />
        <div className="grid items-stretch gap-3 px-5 pb-5 md:grid-cols-[1fr_auto_1fr_auto_1fr]">
          <Node icon={Watch} title="Wearable" sub={info ? `${humanize(info.hw_revision)}, firmware ${info.fw_version}` : "—"} />
          <Hop label={usbBench ? `USB bench link, protocol ${info ? `${info.protocol_major}.${info.protocol_minor}` : ""} (wired, not encrypted)` : `BLE ${info ? `${info.protocol_major}.${info.protocol_minor}` : ""}, LE Secure Connections`} tone={state.connection ? CONNECTION_STATES[state.connection].tone : "quiet"} state={state.connection ? CONNECTION_STATES[state.connection].label : "Unknown"} />
          <Node icon={Server} title="Local gateway" sub="Validates, stores, serves records" />
          <Hop label="Realtime connection" tone={gw === "connected" ? "teal" : gw === "unreachable" ? "amber" : "quiet"} state={gw === "connected" ? "Connected" : gw === "unreachable" ? "Unreachable" : humanize(gw)} />
          <Node icon={Laptop} title="This app" sub={`Last message ${state.lastMessageSentAt ? age(state.lastMessageSentAt, now) : "—"}`} />
        </div>
      </Panel>

      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-2">
        <Panel aria-labelledby="dev-id">
          <PanelHeader
            id="dev-id"
            title="Identity"
            sub={device.data?.display_name}
            aside={
              device.data && (
                <span className="flex items-center gap-2">
                  <Pill tone={device.data.revoked ? "red" : "quiet"}>{device.data.revoked ? "Removed" : "Registered"}</Pill>
                  {admin && !device.data.revoked && (
                    <Button size="sm" variant="danger" onClick={() => setRemoving(true)}>
                      Remove
                    </Button>
                  )}
                </span>
              )
            }
          />
          <div className="px-5 pb-5">
            {device.isLoading ? (
              <Skeleton className="h-64" />
            ) : device.error ? (
              <ErrorNotice error={device.error} onRetry={() => device.refetch()} />
            ) : info ? (
              <KeyValues
                rows={[
                  ["Board", <Mono key="b">{info.board}</Mono>],
                  ["Hardware revision", humanize(info.hw_revision)],
                  ["Pin profile", <span key="p" className="inline-flex flex-wrap justify-end gap-2"><Mono>{info.pin_profile}</Mono>{info.pin_profile.includes("provisional") && <Pill tone="amber">Wiring not confirmed</Pill>}</span>],
                  ["Firmware", <span key="f">{info.fw_name} {info.fw_version} ({info.build})</span>],
                  ["Source digest", <Mono key="s">{info.source_digest32}</Mono>],
                  ["Protocol", `${info.protocol_major}.${info.protocol_minor}`],
                  ["Model", <span key="m">Model {info.model_config}, feature spec {info.feature_spec}, digest <Mono>{info.model_digest}</Mono></span>],
                  ["Window", `${info.window_s} s, every ${info.step_s} s`],
                  ["Calibration length", `${info.calibration_duration_s / 60} min`],
                  ["BLE security", humanize(info.security_level)],
                  ["Device ID", <Mono key="d">{deviceId}</Mono>],
                  ["Last seen", age(device.data?.last_seen_at, now)],
                ]}
              />
            ) : (
              <p className="text-[13.5px] text-ink-3">{deviceId === null ? "No device registered." : "Never connected."}</p>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="dev-compat">
          <PanelHeader
            id="dev-compat"
            title="Compatibility"
            sub={compat ? `Assessed ${clock(compat.assessed_at, prefs.timeFormat)} for hardware line ${compat.hardware_line}` : undefined}
            aside={compat && <Pill tone={compat.verdict === "compatible" ? "teal" : "red"}>{humanize(compat.verdict)}</Pill>}
          />
          <div className="space-y-3 px-5 pb-5">
            {!compat ? (
              <p className="text-[13.5px] text-ink-3">{state.connection === "compatibility_checking" ? "Checking…" : "Not assessed yet."}</p>
            ) : (
              <>
                {compat.verdict === "incompatible" && <Notice tone="red" title="This device cannot be used">The gateway refused it and records nothing it sends. Retrying will give the same result until the firmware changes.</Notice>}
                {compat.findings.length === 0 && compat.verdict === "compatible" && (
                  <Notice tone="teal" title="No findings">
                    The board, pin profile, firmware and protocol match what the gateway expects for the as-built P4.
                  </Notice>
                )}
                <ul className="space-y-3">
                  {compat.findings.map((f) => {
                    const t = describe(FINDINGS, f.code);
                    return (
                      <li key={f.code} className="rounded-[var(--radius-sm)] border border-line p-3">
                        <div className="flex flex-wrap items-center gap-2">
                          <Pill tone={f.severity === "rejection" ? "red" : "amber"}>{f.severity === "rejection" ? "Rejection" : "Warning"}</Pill>
                          <span className="text-[14px] font-medium text-ink">{t.title}</span>
                        </div>
                        <p className="mt-1.5 text-[13px] leading-5 text-ink-2">{t.detail}</p>
                        {t.action && <p className="mt-1 text-[13px] leading-5 text-ink">{t.action}</p>}
                        <p className="mt-1.5 text-[12px] text-ink-3">
                          Code <Mono>{f.code}</Mono>
                        </p>
                      </li>
                    );
                  })}
                </ul>
                <p className="text-[12.5px] leading-5 text-ink-3">
                  Identity is read from the device's DEVICE_INFO, not negotiated. Physical verification: {humanize(compat.physical_verification).toLowerCase()}.
                </p>
              </>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="dev-sensors">
          <PanelHeader id="dev-sensors" title="Sensors and outputs" sub={st ? `Status received ${age(state.lastStatusAt, now)}` : undefined} />
          <div className="px-5 pb-5">
            {st ? (
              <ul className="divide-y divide-line">
                <SensorRow name="Pulse sensor" part="MAX30100, I²C" status={st.sensors.ppg.status} detail={[lastSignal && `Last window: quality ${fx(lastSignal.ppg_quality, 2, "") ?? "—"}, ${lastSignal.ppg_beats ?? "—"} beats${lastSignal.ppg_rate_hz != null ? `, sampled at ${lastSignal.ppg_rate_hz.toFixed(0)} Hz` : ""}`, `${st.sensors.ppg.comm_errors} comm errors, ${st.sensors.ppg.recoveries} recoveries`].filter(Boolean).join(". ")} />
                <SensorRow name="Skin conductance" part="ADS1115, wrist electrodes" status={st.sensors.eda.status} detail={[lastSignal && `Last window: mean ${fx(lastSignal.eda_mean_us, 2, "µS") ?? "—"}, range ${fx(lastSignal.eda_range_us, 3, "µS") ?? "—"}`, `${st.sensors.eda.comm_errors} comm errors`].filter(Boolean).join(". ")} />
                <SensorRow name="Motion sensor" part="MPU6500" status={st.sensors.imu.status} detail={`${lastSignal ? `Last window: ${fx(lastSignal.motion_sd_g, 3, "g") ?? "—"} spread of acceleration. ` : ""}Accelerometer only; diagnostics, not validated`} />
                <SensorRow name="Skin temperature" part="Thermistor on the ADS1115" status={st.diagnostic_measurements?.skin_temp_status === "uncalibrated_beta" ? "present_unvalidated" : "not_present"} detail={`${fx(st.diagnostic_measurements?.skin_temp_c, 1, "°C") ?? "No reading"}, uncalibrated; diagnostic_measurements.skin_temp_c`} />
                {st.diagnostic_measurements?.supply_v != null && <SensorRow name="Supply voltage" part="Measured by the firmware" status="present_unvalidated" detail={`${fx(st.diagnostic_measurements.supply_v, 2, "V")}; diagnostic_measurements.supply_v, not a battery level`} />}
                <SensorRow name="Vibration alert" part="No actuator configured" status="not_present" detail="Not available on this board; the wearable cannot vibrate" overrideLabel="Not available" />
                <SensorRow name="Battery" part="No battery-sensing circuit" status="not_present" detail="Battery reading unavailable" overrideLabel="Unavailable" />
              </ul>
            ) : (
              <p className="text-[13.5px] text-ink-3">No status received.</p>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="dev-faults">
          <PanelHeader id="dev-faults" title="Faults and recovery" sub="Recovery steps are done on the wearable. The app does not reset or recalibrate the device." />
          <div className="px-5 pb-5">
            {!st ? (
              <p className="text-[13.5px] text-ink-3">No status received.</p>
            ) : st.reliability.faults.length === 0 ? (
              <p className="text-[13.5px] text-ink-2">No faults reported.</p>
            ) : (
              <ul className="space-y-3">
                {st.reliability.faults.map((f) => {
                  const t = describe(FAULTS, f);
                  return (
                    <li key={f}>
                      <Notice tone="red" title={t.title}>
                        {t.detail} {t.action && <strong className="font-medium">{t.action}</strong>}
                      </Notice>
                    </li>
                  );
                })}
              </ul>
            )}
            {st && (
              <div className="mt-4">
                <KeyValues
                  rows={[
                    ["Last reset", `${humanize(st.reset.class)}${st.reset.reason !== "not_applicable" ? `, ${humanize(st.reset.reason)}` : ""}`],
                    ["Consecutive abnormal resets", String(st.reset.consecutive_abnormal)],
                    ["Fault latched", st.reset.latched ? "Yes" : "No"],
                  ]}
                />
              </div>
            )}
          </div>
        </Panel>

        <Panel aria-labelledby="dev-link">
          <PanelHeader id="dev-link" title={usbBench ? "USB bench link" : "BLE link"} aside={<Bluetooth className="size-4 text-ink-3" aria-hidden />} />
          <div className="px-5 pb-5">
            {link.data ? (
              <KeyValues
                rows={[
                  ["Link state", humanize(link.data.state)],
                  ["Encrypted / bonded", `${link.data.encrypted ? "Yes" : "No"} / ${link.data.bonded ? "Yes" : "No"}`],
                  ["MTU", link.data.mtu ? `${link.data.mtu} bytes` : "—"],
                  ["Notifications sent", link.data.notifications_sent.toLocaleString()],
                  ["Notify failures", String(link.data.notify_failures)],
                  ["Reconnects", String(link.data.reconnects)],
                ]}
              />
            ) : backend || deviceId === null ? (
              <p className="text-[13.5px] text-ink-3">{backend ? "Link diagnostics are not served by the gateway in this version." : "No device registered."}</p>
            ) : (
              <Skeleton className="h-48" />
            )}
            <h3 className="mt-5 mb-2 text-[13px] font-semibold text-ink">Connection log</h3>
            <ol className="scrollbar-thin max-h-56 space-y-1.5 overflow-y-auto text-[12.5px] tabular">
              {state.connectionLog.slice(0, 20).map((c, i) => (
                <li key={i} className="flex gap-3">
                  <time className="w-16 shrink-0 text-ink-3">{clock(c.at, prefs.timeFormat, true)}</time>
                  <span className="text-ink-2">
                    {CONNECTION_STATES[c.to].label}
                    {c.attempt ? `, attempt ${c.attempt}` : ""} {c.reason && <span className="text-ink-3">({c.reason})</span>}
                  </span>
                </li>
              ))}
            </ol>
          </div>
        </Panel>

        <Panel aria-labelledby="dev-caps">
          <PanelHeader id="dev-caps" title="Capabilities" sub="Declared by the device; supported or refused by the gateway." aside={<Radio className="size-4 text-ink-3" aria-hidden />} />
          <div className="px-5 pb-5">
            {caps.data ? (
              <ul className="divide-y divide-line text-[13px]">
                {caps.data.declared.map((c) => {
                  const refused = caps.data.refused.find((r) => r.capability === c) ?? (caps.data.supported_by_gateway[c] === "not_supported" ? { capability: c, reason: "Not supported by the gateway." } : undefined);
                  return (
                    <li key={c} className="flex items-start justify-between gap-4 py-2">
                      <div>
                        <div className="text-ink">{CAPABILITIES[c] ?? humanize(c)}</div>
                        {refused && <div className="text-[12.5px] text-ink-3">{refused.reason}</div>}
                      </div>
                      <Pill tone={refused ? "quiet" : "teal"} icon={false}>
                        {refused ? "Not offered" : "Used"}
                      </Pill>
                    </li>
                  );
                })}
              </ul>
            ) : deviceId === null ? (
              <p className="text-[13.5px] text-ink-3">No device registered.</p>
            ) : (
              <Skeleton className="h-48" />
            )}
          </div>
        </Panel>
      </div>

      <Panel className="mt-5" aria-labelledby="dev-features">
        <PanelHeader id="dev-features" title="What this board can and cannot report" sub="Unsupported measurements are listed so their absence is never mistaken for a reading." />
        <div className="grid gap-x-8 px-5 pb-5 md:grid-cols-2">
          {features.data?.map((f) => (
            <div key={f.feature} className="flex items-start justify-between gap-4 border-t border-line py-2.5 text-[13px]">
              <div>
                <div className="font-medium text-ink">{f.feature}</div>
                <div className="text-ink-3">{f.detail}</div>
              </div>
              <Pill tone={f.status === "available" ? "teal" : f.status === "roadmap" || f.status === "requires_firmware" ? "quiet" : "amber"} icon={false}>
                {FEATURE_STATUS_LABEL[f.status]}
              </Pill>
            </div>
          )) ?? <Skeleton className="h-40 md:col-span-2" />}
        </div>
      </Panel>

      <PairingDialog open={pairing} onClose={() => setPairing(false)} />
    </div>
  );
}

/** Feature-availability statuses as the device integration guide (section 3) says to show them. */
const FEATURE_STATUS_LABEL: Record<FeatureAvailability["status"], string> = {
  available: "Available",
  requires_backend: "Not available yet",
  requires_firmware: "Not provided by this device",
  requires_physical_verification: "Not verified on hardware",
  roadmap: "Not available on this hardware",
};

/** The four parts of the as-built P4, with what each reports now. */
function HardwareOverview({ info, st, connection }: { info: { fw_version: string; protocol_major: number; protocol_minor: number; board: string } | null | undefined; st: DeviceStatus | null; connection: string | null }) {
  const status = (s: string | undefined) => (s ? SENSOR_STATUS[s]?.label ?? humanize(s) : "No status yet");
  const parts = [
    { name: "MAX30100", role: "Pulse sensor", reports: "Heart rate, signal quality", bg: "bg-hr-soft", ink: "text-hr", Icon: HeartPulse, status: status(st?.sensors.ppg.status) },
    { name: "MPU6500", role: "Motion sensor", reports: "Motion (g), diagnostics only", bg: "bg-motion-soft", ink: "text-motion", Icon: Move, status: status(st?.sensors.imu.status) },
    { name: "ADS1115", role: "Analog converter", reports: "Skin conductance; skin temperature (uncalibrated)", bg: "bg-eda-soft", ink: "text-eda", Icon: Droplets, status: status(st?.sensors.eda.status) },
  ];
  return (
    <div className="mb-5 grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
      <section aria-labelledby="hw-ctrl" className="flex flex-col justify-between rounded-[28px] bg-surface text-ink ring-1 ring-inset ring-line shadow-[var(--shadow-card)] p-6">
        <div className="flex items-start justify-between gap-3">
          <div>
            <p className="text-[13px] text-ink-3">Controller</p>
            <h2 id="hw-ctrl" className="mt-1 font-serif text-[30px] leading-tight">XIAO ESP32-C3</h2>
          </div>
          <Cpu className="size-6 text-brand" aria-hidden />
        </div>
        <dl className="mt-6 grid grid-cols-2 gap-3 text-[13px]">
          <div>
            <dt className="text-ink-3">Firmware</dt>
            <dd className="mt-0.5 font-medium">{info?.fw_version ?? "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">Protocol</dt>
            <dd className="mt-0.5 font-medium">{info ? `${info.protocol_major}.${info.protocol_minor}` : "—"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">Link</dt>
            <dd className="mt-0.5 font-medium">{connection ? CONNECTION_STATES[connection as keyof typeof CONNECTION_STATES]?.label ?? humanize(connection) : "Unknown"}</dd>
          </div>
          <div>
            <dt className="text-ink-3">Battery</dt>
            <dd className="mt-0.5 font-medium">Reading unavailable</dd>
          </div>
        </dl>
        <p className="mt-5 border-t border-line pt-4 text-[12.5px] leading-5 text-ink-3">Perfboard P4, as built. Vibration output is not fitted, so no alert can vibrate.</p>
      </section>
      <ul className="grid grid-cols-[minmax(0,1fr)] gap-4 sm:grid-cols-3">
        {parts.map(({ name, role, reports, bg, ink, Icon, status: stx }) => (
          <li key={name} className={cx("flex flex-col justify-between rounded-[24px] p-5", bg)}>
            <div className="flex items-start justify-between gap-2">
              <div>
                <p className="text-[12.5px] text-ink-2">{role}</p>
                <p className="mt-1 font-serif text-[24px] leading-tight text-ink">{name}</p>
              </div>
              <Icon className={cx("size-5", ink)} aria-hidden />
            </div>
            <div className="mt-6">
              <p className="text-[13px] leading-5 text-ink-2">{reports}</p>
              <p className="mt-3 inline-flex rounded-full bg-surface/80 px-2.5 py-0.5 text-[12px] font-medium text-ink">{stx}</p>
            </div>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Node({ icon: Icon, title, sub }: { icon: typeof Watch; title: string; sub: string }) {
  return (
    <div className="flex items-center gap-3 rounded-[var(--radius-sm)] border border-line bg-surface-2/60 p-3">
      <span className="grid size-10 shrink-0 place-items-center rounded-[var(--radius-sm)] bg-surface text-ink">
        <Icon className="size-5" aria-hidden />
      </span>
      <div className="min-w-0">
        <div className="text-[14px] font-medium text-ink">{title}</div>
        <div className="truncate text-[12.5px] text-ink-3">{sub}</div>
      </div>
    </div>
  );
}

function Hop({ label, state, tone }: { label: string; state: string; tone: "teal" | "amber" | "red" | "quiet" }) {
  return (
    <div className="flex flex-row items-center justify-center gap-2 md:flex-col md:gap-1 md:px-1">
      <span className={cx("h-px w-8 md:w-14", tone === "teal" ? "bg-teal" : tone === "amber" ? "border-t border-dashed border-amber" : tone === "red" ? "bg-red" : "border-t border-dashed border-line-strong")} aria-hidden />
      <Pill tone={tone}>{state}</Pill>
      <span className="text-[11.5px] text-ink-3 md:text-center">{label}</span>
    </div>
  );
}

function SensorRow({ name, part, status, detail, overrideLabel }: { name: string; part: string; status: string; detail: string; overrideLabel?: string }) {
  const s = SENSOR_STATUS[status] ?? { label: humanize(status), tone: "quiet" as const };
  return (
    <li className="flex items-start justify-between gap-4 py-3">
      <div className="min-w-0">
        <div className="text-[14px] font-medium text-ink">{name}</div>
        <div className="text-[12.5px] text-ink-3">{part}</div>
        <div className="text-[12.5px] text-ink-3">{detail}</div>
      </div>
      <Pill tone={s.tone}>{overrideLabel ?? s.label}</Pill>
    </li>
  );
}

/** Guided pairing (discovery, compatibility, connection). Gateway operations are planned; this runs on fixtures. */
function PairingDialog(props: { open: boolean; onClose: () => void }) {
  const { source } = useApp();
  return source.kind === "http" ? <BackendPairingDialog {...props} /> : <DemoPairingDialog {...props} />;
}

/**
 * Backend mode: discovery, registration and connection are the gateway's own operations (device integration guide
 * sections 4 to 6). Each step shows what the gateway answered; nothing is simulated.
 */
function BackendPairingDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { source } = useApp();
  const queryClient = useQueryClient();
  const [error, setError] = useState<unknown>(null);
  const [scanning, setScanning] = useState(false);
  const discovery = useQuery({ queryKey: ["discovery"], queryFn: () => source.rest.get_discovery(), enabled: open, refetchInterval: scanning ? 1500 : false });
  useEffect(() => {
    if (scanning && discovery.data && !discovery.data.scanning) setScanning(false);
  }, [scanning, discovery.data]);
  useEffect(() => {
    if (!open) {
      setError(null);
      setScanning(false);
    }
  }, [open]);
  const scan = useMutation({
    mutationFn: () => source.rest.start_scan(10),
    onMutate: () => setError(null),
    onSuccess: (d) => {
      queryClient.setQueryData(["discovery"], d);
      setScanning(d.scanning);
    },
    onError: setError,
  });
  const register = useMutation({
    mutationFn: (candidateId: string) => source.rest.register_device({ candidate_id: candidateId }, crypto.randomUUID()),
    onMutate: () => setError(null),
    onSuccess: async (d) => {
      await queryClient.invalidateQueries({ queryKey: ["devices"] });
      await source.rest.request_connection(d.device_id).catch(setError);
    },
    onError: setError,
  });
  const d = discovery.data;

  return (
    <Dialog open={open} onClose={onClose} title="Pair a device" wide footer={<Button variant="primary" disabled={scan.isPending || scanning} onClick={() => scan.mutate()}>{scanning ? "Scanning…" : "Scan for devices"}</Button>}>
      <Notice title="Runs on the gateway">Discovery, registration and connection are done by the local gateway. This dialog shows what it reports, including when it cannot reach a device.</Notice>
      {error != null && (
        <div className="mt-4">
          <ErrorNotice error={error} />
        </div>
      )}
      {d && (
        <div className="mt-4 space-y-3 text-[13.5px] text-ink-2">
          <p>
            Device adapter: <strong className="font-medium text-ink">{humanize(d.adapter)}</strong>
            {d.scanning && d.scan_ends_at ? `, scanning until ${clock(d.scan_ends_at, "24h", true)}` : ""}.
          </p>
          {d.guidance.length > 0 && (
            <ul className="list-disc space-y-1 pl-5">
              {d.guidance.map((g) => (
                <li key={g}>{g}</li>
              ))}
            </ul>
          )}
          {d.candidates.length > 0 ? (
            <ul className="divide-y divide-line">
              {d.candidates.map((c) => (
                <li key={c.candidate_id} className="flex items-center justify-between gap-4 py-3">
                  <div>
                    <div className="text-[14px] font-medium text-ink">{c.advertised_name}</div>
                    <div className="text-[12.5px] text-ink-3 tabular">
                      {c.service_uuid_present ? "AURALIS service present" : "No AURALIS service"}
                      {c.rssi_dbm != null ? `, signal ${c.rssi_dbm} dBm` : ""}
                      {c.already_registered_device_id ? ", already registered" : ""}
                    </div>
                  </div>
                  {c.service_uuid_present && !c.already_registered_device_id ? (
                    <Button size="sm" variant="primary" disabled={register.isPending} onClick={() => register.mutate(c.candidate_id)}>
                      Register
                    </Button>
                  ) : (
                    <Pill tone="quiet">{c.service_uuid_present ? "Registered" : "Not supported"}</Pill>
                  )}
                </li>
              ))}
            </ul>
          ) : (
            !d.scanning && <p className="text-ink-3">No devices found.</p>
          )}
        </div>
      )}
    </Dialog>
  );
}

function DemoPairingDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [step, setStep] = useState<"intro" | "scanning" | "results" | "connecting" | "done">("intro");
  const [progress, setProgress] = useState(0);
  useEffect(() => {
    if (!open) {
      setStep("intro");
      setProgress(0);
    }
  }, [open]);
  useEffect(() => {
    if (step !== "scanning" && step !== "connecting") return;
    const t = setInterval(() => setProgress((p) => p + 1), 450);
    return () => clearInterval(t);
  }, [step]);
  useEffect(() => {
    if (step === "scanning" && progress >= 8) setStep("results");
    if (step === "connecting" && progress >= 5) setStep("done");
  }, [step, progress]);
  const connSteps = ["Opening BLE link", "Pairing (OS dialog, no PIN)", "Reading device information", "Checking compatibility", "Starting session"];

  return (
    <Dialog open={open} onClose={onClose} title="Pair a device" wide footer={step === "done" ? <Button variant="primary" onClick={onClose}>Done</Button> : step === "intro" ? <Button variant="primary" onClick={() => { setProgress(0); setStep("scanning"); }}>Scan for devices</Button> : undefined}>
      <Notice title="Runs on synthetic fixtures">Discovery and connection are gateway operations that are planned but not served yet. This walkthrough shows the designed flow.</Notice>
      {step === "intro" && (
        <ol className="mt-4 space-y-3 text-[14px] leading-6 text-ink-2">
          {["Switch the wearable on and keep it within a metre of this computer.", "Make sure Bluetooth is on for the computer running the gateway.", "When your operating system shows a pairing prompt, accept it. There is no PIN (Just Works pairing)."].map((t, i) => (
            <li key={i} className="flex gap-3">
              <span className="grid size-6 shrink-0 place-items-center rounded-full bg-surface-2 text-[12px] font-semibold text-ink tabular">{i + 1}</span>
              {t}
            </li>
          ))}
        </ol>
      )}
      {step === "scanning" && (
        <div className="mt-5" aria-live="polite">
          <div className="text-[14px] font-medium text-ink">Scanning for AURALIS devices…</div>
          <p className="mt-1 text-[13px] text-ink-3 tabular">Scan ends in {Math.max(0, Math.ceil((8 - progress) * 0.45))} s</p>
          <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-surface-2">
            <div className="h-full bg-teal transition-[width]" style={{ width: `${(progress / 8) * 100}%` }} />
          </div>
        </div>
      )}
      {step === "results" && (
        <ul className="mt-4 divide-y divide-line">
          <li className="flex items-center justify-between gap-4 py-3">
            <div>
              <div className="text-[14px] font-medium text-ink">AURALIS-P4</div>
              <div className="text-[12.5px] text-ink-3 tabular">AURALIS service present, signal −58 dBm, already registered</div>
            </div>
            <Button size="sm" variant="primary" onClick={() => { setProgress(0); setStep("connecting"); }}>
              Connect
            </Button>
          </li>
          <li className="flex items-center justify-between gap-4 py-3">
            <div>
              <div className="text-[14px] font-medium text-ink">Unnamed device</div>
              <div className="text-[12.5px] text-ink-3 tabular">No AURALIS service, signal −81 dBm</div>
            </div>
            <Pill tone="quiet">Not supported</Pill>
          </li>
        </ul>
      )}
      {(step === "connecting" || step === "done") && (
        <ol className="mt-4 space-y-2" aria-live="polite">
          {connSteps.map((s, i) => {
            const done = step === "done" || i < progress;
            const active = step === "connecting" && i === progress;
            return (
              <li key={s} className="flex items-center gap-3 text-[14px]">
                <span className={cx("grid size-5 place-items-center rounded-full text-[11px] font-semibold", done ? "bg-teal text-surface" : active ? "border-2 border-teal" : "border border-line-strong")}>{done ? "✓" : ""}</span>
                <span className={done || active ? "text-ink" : "text-ink-3"}>{s}</span>
              </li>
            );
          })}
          {step === "done" && <p className="pt-2 text-[13.5px] text-ink-2">Connected. Live data appears on the overview once the first 30 s window arrives.</p>}
        </ol>
      )}
    </Dialog>
  );
}
