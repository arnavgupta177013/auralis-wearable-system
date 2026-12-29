import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Cable, CheckCircle2, Circle, RefreshCw, Watch } from "lucide-react";
import { useApp, useNow, useStream } from "../../state/context";
import { SENSOR_BEAT_NOTE, useSensorBeat } from "../../state/sensorBeat";
import { gatewayLink, type WindowRow } from "../../state/stream";
import { ApiError } from "../../data/adapter";
import { Button, ErrorNotice, Notice, Panel, PanelHeader, Pill, cx } from "../../components/ui";
import { WITHHELD_REASONS, describe, type Tone } from "../../domain/codes";
import type { UsbPort, UsbRawSample } from "../../domain/contracts";
import { age, clock, humanize } from "../../lib/format";

/** A window older than this is not shown as current (the wearable sends one every 5 s). */
const FRESH_MS = 20_000;

/**
 * The USB wearable connection, as the gateway runs it. Every value here comes from the gateway: its port list, its
 * discovery, its registration and connection, and the records it admitted. A plugged-in cable alone is never shown as
 * sensor communication; each stage below is reported separately.
 */
export function DeviceManager() {
  const { source, deviceId, prefs, liveProblem } = useApp();
  const qc = useQueryClient();
  const now = useNow();
  const state = useStream((s) => s);
  const backend = source.kind === "http";
  const ports = useQuery({ queryKey: ["usb-ports"], queryFn: () => source.rest.list_usb_ports(), refetchInterval: 5000, enabled: backend });
  const transport = useQuery({ queryKey: ["transport"], queryFn: () => source.rest.get_transport(), enabled: backend, staleTime: 60_000 });
  const consents = useQuery({ queryKey: ["consents"], queryFn: () => source.rest.list_consents() });
  const [scanning, setScanning] = useState(false);
  const discovery = useQuery({ queryKey: ["discovery"], queryFn: () => source.rest.get_discovery(), enabled: backend, refetchInterval: scanning ? 1500 : 10_000 });
  const [error, setError] = useState<unknown>(null);
  const [note, setNote] = useState<string | null>(null);
  useEffect(() => {
    if (!scanning) return;
    // Each discovery result of a running scan comes with new probe outcomes: read the port list with it, so a port
    // never reads "not scanned yet" beside "A compatible device answered".
    void qc.invalidateQueries({ queryKey: ["usb-ports"] });
    if (discovery.data && !discovery.data.scanning) setScanning(false);
  }, [scanning, discovery.data, qc]);

  const list = ports.data;
  const usb = backend && (list?.enabled ?? transport.data?.link === "usb_serial_bench");
  const storageConsent = consents.data?.find((c) => c.purpose === "local_storage")?.status === "granted";
  const candidates = (discovery.data?.candidates ?? []).filter((c) => !c.already_registered_device_id);
  const conn = state.connection;
  const lastWindow = state.windows.at(-1) ?? null;
  const lastAt = state.lastInferenceAt;
  const fresh = lastAt !== null && now - Date.parse(lastAt) < FRESH_MS;
  const gw = gatewayLink(state, now);
  const live = gw === "connected" && conn === "streaming" && fresh;
  const st = state.status;

  const run = async (label: string, fn: () => Promise<void>) => {
    setError(null);
    setNote(null);
    try {
      await fn();
    } catch (e) {
      setError(e);
    } finally {
      void qc.invalidateQueries({ queryKey: ["devices"] });
      void qc.invalidateQueries({ queryKey: ["usb-ports"] });
      void qc.invalidateQueries({ queryKey: ["device", deviceId] });
      void label;
    }
  };
  const scan = useMutation({
    mutationFn: () =>
      run("scan", async () => {
        const d = await source.rest.start_scan(10);
        qc.setQueryData(["discovery"], d);
        setScanning(d.scanning);
      }),
  });
  const select = useMutation({ mutationFn: (port: string | null) => run("select", async () => void qc.setQueryData(["usb-ports"], await source.rest.select_usb_port(port))) });
  const connect = useMutation({
    mutationFn: () =>
      run("connect", async () => {
        if (deviceId) {
          const a = await source.rest.request_connection(deviceId);
          if (!a.accepted) setNote(a.reason === "busy" ? "The gateway is already connecting to or connected with this device." : a.reason === "cooldown" ? "A connection was asked for a moment ago; wait 5 seconds." : a.reason === "reconnect_scheduled" ? "The gateway is already retrying; it reconnects by itself." : `The gateway did not start a connection (${humanize(a.reason ?? "unknown")}).`);
          return;
        }
        if (candidates.length === 0) {
          setNote("No compatible device has answered yet. Plug in the wearable, close any serial monitor, then Scan USB Ports.");
          return;
        }
        if (candidates.length > 1) {
          setNote("More than one Auralis device answered. Select its COM port above, scan again, then connect.");
          return;
        }
        const d = await source.rest.register_device({ candidate_id: candidates[0]!.candidate_id }, crypto.randomUUID());
        await qc.invalidateQueries({ queryKey: ["devices"] });
        await source.rest.request_connection(d.device_id).catch((e: unknown) => {
          // A new registration starts its own connection; "busy" means it is already on its way.
          if (!(e instanceof ApiError && e.status === 409)) throw e;
        });
      }),
  });
  const disconnect = useMutation({
    mutationFn: () =>
      run("disconnect", async () => {
        const a = await source.rest.disconnect_device(deviceId!);
        setNote(a.accepted ? "Disconnected. Nothing reconnects by itself; use Connect Device or Reconnect Device to resume." : "The connection is closing.");
      }),
  });
  const busy = scan.isPending || scanning || connect.isPending || disconnect.isPending || select.isPending;
  const connectedish = conn === "streaming" || conn === "compatible" || conn === "compatibility_checking" || conn === "connecting" || conn === "reconnecting";

  // ---------------------------------------------------------------- the six stages, each from its own evidence
  const portList = list?.ports ?? [];
  const espressif = portList.filter((p) => p.espressif);
  const held = portList.find((p) => p.in_use_by_gateway) ?? null;
  const answered = portList.find((p) => p.last_probe?.outcome === "auralis") ?? null;
  const sensors = st ? [st.sensors.ppg.status, st.sensors.eda.status, st.sensors.imu.status] : null;
  const stages: { label: string; done: boolean | null; detail: string }[] = [
    { label: "USB device detected", done: !usb ? null : espressif.length > 0, detail: !usb ? "USB bench link off" : espressif.length ? espressif.map((p) => p.device).join(", ") : "No Espressif USB port (vendor 0x303A)" },
    { label: "Serial communication established", done: !usb ? null : Boolean(held) || Boolean(answered), detail: held ? `${held.device} held by the gateway` : answered ? `${answered.device} answered as the bench firmware ${age(answered.last_probe!.at, now)}` : "No port has answered the bench link yet" },
    { label: "Device authorised", done: deviceId !== null && state.compatibility?.verdict === "compatible", detail: deviceId === null ? "Not registered" : state.compatibility ? `Registered; compatibility ${humanize(state.compatibility.verdict).toLowerCase()}` : "Registered; not assessed in this connection yet" },
    { label: "Sensors available", done: sensors ? sensors.slice(0, 2).every((s) => s === "ok" || s === "recovering") : false, detail: st ? `Pulse ${humanize(st.sensors.ppg.status).toLowerCase()}, ADC ${humanize(st.sensors.eda.status).toLowerCase()}, motion ${humanize(st.sensors.imu.status).toLowerCase()}` : "No device status received" },
    { label: "Valid telemetry received", done: lastAt !== null, detail: lastAt ? `Last window ${clock(lastAt, prefs.timeFormat, true)} (${age(lastAt, now)})` : "No window admitted by the gateway yet" },
    { label: "Live monitoring operational", done: live, detail: live ? "Windows arriving every 5 s" : conn ? `${humanize(conn)}${lastAt && !fresh ? ", last values are stale" : ""}` : "Not connected" },
  ];

  const statusPill: { text: string; tone: Tone } = live ? { text: "Live", tone: "teal" } : conn === "reconnecting" ? { text: "Reconnecting", tone: "amber" } : conn === "faulted" || conn === "incompatible" ? { text: humanize(conn), tone: "red" } : conn && conn !== "disconnected" ? { text: humanize(conn), tone: "quiet" } : { text: "Disconnected", tone: "quiet" };
  const mode = !backend ? "Demonstration (simulated)" : usb ? "USB bench" : transport.data?.link === "simulated" ? "Simulated transport" : "Normal research mode";

  return (
    <Panel className="mb-5" aria-labelledby="dm-title">
      <PanelHeader
        id="dm-title"
        title="Auralis Device Manager"
        sub="USB wearable connection"
        aside={<Watch className="size-5 text-ink-3" aria-hidden />}
      />
      <div className="space-y-5 px-5 pb-5">
        {/* connection method and port */}
        <div className="border-t border-line pt-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="flex items-center gap-2 text-[14px] font-medium text-ink">
              <Cable className="size-4" aria-hidden /> Connection method
            </span>
            <span className="text-[13.5px] text-ink-2">{usb ? "USB serial (bench link)" : backend ? (transport.data?.link === "ble" ? "Bluetooth LE" : transport.data?.link === "simulated" ? "Simulated by the gateway" : "None") : "Simulated in this browser"}</span>
          </div>
          {usb ? (
            <>
              <label htmlFor="dm-port" className="mt-3 block text-[13px] font-medium text-ink-2">
                Available USB ports
              </label>
              <select
                id="dm-port"
                value={list?.selected_port ?? ""}
                disabled={busy}
                onChange={(e) => select.mutate(e.target.value || null)}
                className="mt-1.5 h-11 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface px-3 text-[14.5px] text-ink outline-none focus-visible:border-brand"
              >
                <option value="">{espressif.length ? `Automatic: every Espressif USB port (${espressif.map((p) => p.device).join(", ")})` : "Select a detected COM port"}</option>
                {portList.map((p) => (
                  <option key={p.device} value={p.device}>
                    {portLabel(p)}
                  </option>
                ))}
              </select>
              <p className="mt-1.5 text-[12px] leading-5 text-ink-3">
                {portList.length === 0 ? "The operating system lists no serial port. Check the data cable (some cables only charge)." : list?.selected_port ? `Scans probe only ${list.selected_port}.` : "Scans probe every Espressif port; choose one when several boards are plugged in."}
              </p>
              <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-[1fr_1fr_auto]">
                <Button disabled={busy} onClick={() => scan.mutate()}>
                  <RefreshCw className={cx("size-4", scanning && "animate-spin")} aria-hidden /> {scanning ? "Scanning…" : "Scan USB Ports"}
                </Button>
                {deviceId && connectedish ? (
                  <Button variant="primary" disabled={busy} onClick={() => disconnect.mutate()}>
                    {disconnect.isPending ? "Disconnecting…" : "Disconnect Device"}
                  </Button>
                ) : (
                  <Button variant="primary" disabled={busy || !storageConsent} onClick={() => connect.mutate()}>
                    {connect.isPending ? "Connecting…" : deviceId && (conn === "disconnected" || conn === "faulted") ? "Reconnect Device" : "Connect Device"}
                  </Button>
                )}
                <Button disabled={busy} onClick={() => void ports.refetch()} className="col-span-2 sm:col-span-1">
                  Refresh Ports
                </Button>
              </div>
            </>
          ) : (
            <p className="mt-3 text-[13px] leading-5 text-ink-3">
              {backend
                ? "The gateway is not running the USB bench link, so it uses no serial port. To connect the wearable by cable, start it in bench mode (Start-Auralis.ps1 -Mode Bench), with test fixtures only."
                : "Demonstration: no USB port is used. The wearable and its readings are simulated in this browser."}
            </p>
          )}
          {usb && !storageConsent && consents.data && (
            <div className="mt-3">
              <Notice tone="amber" title="Storage consent needed to connect">
                Connecting records what the wearable sends.{" "}
                <Link to="/app/consent" className="font-medium underline">
                  Agree to “Store what the wearable sends” on the Consent screen
                </Link>
                , then connect.
              </Notice>
            </div>
          )}
          {usb && candidates.length > 0 && !deviceId && (
            <p className="mt-3 text-[13px] text-teal-ink" aria-live="polite">
              {candidates.length === 1 ? "A compatible device answered: Connect Device registers it with the gateway and connects." : `${candidates.length} compatible devices answered: select a port to choose one.`}
            </p>
          )}
          {note && (
            <p className="mt-3 text-[13px] text-ink-2" aria-live="polite">
              {note}
            </p>
          )}
          {error != null && (
            <div className="mt-3">
              <ErrorNotice error={error} />
            </div>
          )}
          {liveProblem && (
            <div className="mt-3">
              <ErrorNotice error={liveProblem} />
            </div>
          )}
        </div>

        {/* status */}
        <div className="border-t border-line pt-4">
          <dl className="space-y-2 text-[13.5px]">
            <div className="flex items-center justify-between gap-3">
              <dt className="text-ink-2">Device status</dt>
              <dd>
                <Pill tone={statusPill.tone}>{statusPill.text}</Pill>
              </dd>
            </div>
            <div className="flex items-center justify-between gap-3">
              <dt className="text-ink-2">Operating mode</dt>
              <dd className="text-ink">{mode}</dd>
            </div>
            <div className="flex items-center justify-between gap-3">
              <dt className="text-ink-2">Device</dt>
              <dd className="text-right text-ink">{deviceIdentity(state, deviceId, held?.device ?? null)}</dd>
            </div>
            <div className="flex items-center justify-between gap-3">
              <dt className="text-ink-2">Last received telemetry</dt>
              <dd className={cx("tabular", fresh ? "text-ink" : "text-ink-3")}>{lastAt ? `${clock(lastAt, prefs.timeFormat, true)}, ${age(lastAt, now)}` : "None yet"}</dd>
            </div>
          </dl>
          <ol className="mt-4 grid grid-cols-[minmax(0,1fr)] gap-x-6 gap-y-2 sm:grid-cols-2" aria-label="Connection stages">
            {stages.map((s) => (
              <li key={s.label} className="flex items-start gap-2.5">
                {s.done ? <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-teal" aria-hidden /> : <Circle className={cx("mt-0.5 size-4 shrink-0", s.done === null ? "text-line-strong" : "text-ink-3")} aria-hidden />}
                <span className="min-w-0 text-[13px] leading-5">
                  <span className={cx("font-medium", s.done ? "text-ink" : "text-ink-2")}>{s.label}</span>
                  <span className="sr-only">{s.done ? ": done" : s.done === null ? ": not applicable" : ": not yet"}</span>
                  <span className="block break-words text-[12px] text-ink-3">{s.detail}</span>
                </span>
              </li>
            ))}
          </ol>
        </div>

        {/* sensors */}
        <div className="border-t border-line pt-4">
          <h3 className="text-[14px] font-semibold text-ink">Sensor status</h3>
          <ul className="mt-2 divide-y divide-line">
            {[
              { part: "MAX30100", what: "Optical pulse sensor", s: st?.sensors.ppg.status },
              { part: "ADS1115", what: "Analog measurements (skin conductance, thermistor)", s: st?.sensors.eda.status },
              { part: "MPU6500", what: "Motion sensor (accelerometer)", s: st?.sensors.imu.status },
              { part: "NTC", what: "Temperature sensor, uncalibrated", s: st ? (st.diagnostic_measurements?.skin_temp_status === "uncalibrated_beta" ? "uncalibrated" : "unavailable") : undefined },
            ].map((r) => (
              <li key={r.part} className="flex items-center justify-between gap-3 py-2.5">
                <span className="min-w-0">
                  <span className="block text-[14px] font-semibold text-ink">{r.part}</span>
                  <span className="block text-[12.5px] text-ink-3">{r.what}</span>
                </span>
                <span className={cx("text-right text-[13px]", r.s === "ok" ? "text-teal-ink" : r.s === "fault" || r.s === "needs_attention" ? "text-red" : "text-ink-2")}>{r.s === undefined ? "Awaiting device" : humanize(r.s === "present_unvalidated" ? "present, not validated" : r.s)}</span>
              </li>
            ))}
          </ul>
        </div>

        {/* live readings */}
        <div className="border-t border-line pt-4">
          <h3 className="text-[14px] font-semibold text-ink">Live sensor readings</h3>
          <LiveReadings fresh={fresh} lastWindow={lastWindow} temperature={st?.diagnostic_measurements?.skin_temp_c ?? null} tempState={st?.diagnostic_measurements?.skin_temp_status ?? null} />
          <p className="mt-2 text-[12px] leading-5 text-ink-3">
            {usb || state.benchOnly ? "Bench measurements of test fixtures, not physiological data. " : ""}Values come from the windows and device status the gateway admitted; a window older than 20 s is shown as stale, never as current.
          </p>
        </div>

        <RawReadings now={now} />
      </div>
    </Panel>
  );
}

function portLabel(p: UsbPort): string {
  const what = [p.description, p.manufacturer].filter(Boolean).join(", ");
  const probe = p.in_use_by_gateway ? "in use by the gateway" : p.last_probe ? (p.last_probe.outcome === "auralis" ? "answered as the bench firmware" : p.last_probe.outcome === "busy" ? "busy at the last scan" : "did not answer as the bench firmware") : p.espressif || p.selected ? "not scanned yet" : "not an Espressif port";
  return `${p.device}${what ? ` (${what})` : ""}: ${probe}`;
}

function deviceIdentity(state: { status: unknown; compatibility: { hardware_line?: string } | null }, deviceId: string | null, port: string | null): string {
  if (!deviceId) return "Not registered";
  return [port, state.compatibility?.hardware_line ? humanize(state.compatibility.hardware_line) : null, deviceId.slice(0, 12) + "…"].filter(Boolean).join(", ");
}

function LiveReadings({ fresh, lastWindow, temperature, tempState }: { fresh: boolean; lastWindow: WindowRow | null; temperature: number | null; tempState: string | null }) {
  const w = lastWindow?.window ?? null;
  const reason = w && w.inference.state !== "valid" ? (w.inference.reasons[0] ? describe(WITHHELD_REASONS, w.inference.reasons[0]).title : humanize(w.inference.state)) : null;
  const awaiting = !w;
  const beat = useSensorBeat();
  const validHr = w && w.inference.state === "valid" ? w.features.hr_mean_bpm : null;
  const tiles = useMemo(
    () => [
      { t: "Heart rate", now: validHr == null && beat != null, v: validHr != null ? validHr.toFixed(0) : beat != null ? beat.toFixed(0) : null, u: "bpm", note: validHr == null && beat != null ? SENSOR_BEAT_NOTE : awaiting ? "Awaiting telemetry" : w!.inference.state === "valid" ? "Valid window" : `Withheld: ${reason}${w!.signal.ppg_beats != null ? `, ${w!.signal.ppg_beats} beats detected` : ""}` },
      { t: "Skin conductance", v: w?.signal.eda_mean_us != null ? w.signal.eda_mean_us.toFixed(2) : null, u: "µS", note: awaiting ? "Awaiting telemetry" : w!.signal.eda_mean_us == null ? "No ADC reading in this window" : "Window mean, ADS1115" },
      { t: "Temperature", v: temperature != null ? temperature.toFixed(1) : null, u: "°C", note: temperature == null ? (tempState === "unavailable" ? "Thermistor unavailable" : "Awaiting telemetry") : "Uncalibrated thermistor" },
      { t: "Motion", v: w?.signal.motion_sd_g != null ? w.signal.motion_sd_g.toFixed(3) : null, u: "g", note: awaiting ? "Awaiting telemetry" : "Spread of acceleration, not validated" },
    ],
    [w, awaiting, reason, temperature, tempState, beat, validHr],
  );
  return (
    <ul className="mt-2 grid grid-cols-[minmax(0,1fr)] gap-3 sm:grid-cols-2">
      {tiles.map((x) => (
        <li key={x.t} className="rounded-[var(--radius-sm)] border border-line p-4">
          <div className="text-[13.5px] text-ink-2">{x.t}</div>
          <div className={cx("mt-2 flex items-baseline gap-1.5 tabular", fresh || x.now ? "text-ink" : "text-ink-3")}>
            <span className="font-serif text-[30px] leading-none">{x.v ?? "—"}</span>
            <span className="text-[13px]">{x.u}</span>
          </div>
          <div className="mt-1.5 text-[12.5px] text-ink-3">{!awaiting && !fresh && !x.now && x.v !== null ? `Stale: ${x.note.toLowerCase()}` : x.note}</div>
        </li>
      ))}
    </ul>
  );
}

/** The bench firmware's raw sensor lines (one a second while the gateway is subscribed), as the gateway holds them. */
function RawReadings({ now }: { now: number }) {
  const { source, prefs } = useApp();
  const q = useQuery({ queryKey: ["usb-raw"], queryFn: () => source.rest.list_usb_raw_samples(), refetchInterval: 2000, enabled: source.kind === "http" });
  const d = q.data;
  if (!d?.enabled) return null;
  const last: UsbRawSample | null = d.samples.at(-1) ?? null;
  const fresh = last !== null && d.connected && now - Date.parse(last.received_at) < 5000;
  const f = (v: number | null, digits: number) => (v === null || !Number.isFinite(v) ? "—" : v.toFixed(digits));
  const resistance = last?.eda_us && last.eda_us > 0 ? 1 / last.eda_us : null; // MΩ, the inverse of the conductance
  const rows: [string, string, string][] = last
    ? [
        ["MAX30100 infrared", `${last.ir_samples ? last.ir_last : "—"} counts`, last.ir_samples ? `${last.ir_samples} samples in 1 s, range ${last.ir_min} to ${last.ir_max}. The red LED is not acquired by this firmware.` : "No sample in the last second"],
        ["Heart rate (sensor test)", `${f(last.beat_bpm, 0)} bpm`, last.beat_bpm != null ? `${last.beats_30s} beats in the last 30 s, regularity ${f(last.beat_quality, 2)} of 1. Not validated` : "Needs 30 s of steady contact with a regular beat"],
        ["ADS1115 EDA node", `${f(last.node_v, 4)} V`, `Reference (AIN3) ${f(last.ref_v, 4)} V; ${last.eda_frames} frames in 1 s`],
        ["Skin conductance", `${f(last.eda_us, 3)} µS`, last.eda_invalid ? `Frame invalid (bits 0x${last.eda_invalid.toString(16)}): open, shorted or out of range` : `Divider ${f(last.raw_us, 3)} µS before the zero step`],
        ["Equivalent resistance", resistance === null ? "—" : `${resistance.toFixed(resistance < 10 ? 3 : 1)} MΩ`, "1 / skin conductance: for checking a resistor fixture"],
        ["NTC temperature", `${f(last.temp_c, 2)} °C`, `Uncalibrated beta; supply ${f(last.supply_v, 3)} V`],
        ["MPU6500 acceleration", `${f(last.motion_g, 4)} g`, `Magnitude of ${last.motion_samples} samples in 1 s; no axis or gyroscope value is acquired`],
      ]
    : [];
  return (
    <div className="border-t border-line pt-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-[14px] font-semibold text-ink">Raw sensor readings</h3>
        <Pill tone={d.synthetic ? "amber" : fresh ? "teal" : "quiet"}>{d.synthetic ? "Synthetic test device" : fresh ? "Bench diagnostic, live" : last ? "Stale" : "Waiting"}</Pill>
      </div>
      {!last ? (
        <p className="mt-2 text-[13px] text-ink-3">{d.connected ? "Connected; the first raw line arrives within a second of the live run starting." : "Raw lines arrive while the gateway is connected to the bench firmware."}</p>
      ) : (
        <>
          <dl className="mt-2 divide-y divide-line">
            {rows.map(([k, v, note]) => (
              <div key={k} className="flex items-start justify-between gap-4 py-2.5">
                <dt className="min-w-0">
                  <span className="block text-[13.5px] font-medium text-ink">{k}</span>
                  <span className="block text-[12px] leading-5 text-ink-3">{note}</span>
                </dt>
                <dd className={cx("shrink-0 text-right text-[14px] tabular", fresh ? "text-ink" : "text-ink-3")}>{v}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-2 text-[12px] leading-5 text-ink-3">
            Line {clock(last.received_at, prefs.timeFormat, true)} ({age(last.received_at, now)}), {d.port}. Copies of what the acquisition already held: kept in the gateway's memory for this connection only, never stored, never a model input.
          </p>
        </>
      )}
    </div>
  );
}
