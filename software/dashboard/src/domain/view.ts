/**
 * The frontend state-mapping guide (integration matrix section 3) as one pure function.
 * Every screen asks this for "what may we say right now" so no screen can show a live value
 * that the contract does not support.
 */
import type { Tone } from "./codes";
import { WITHHELD_REASONS, describe } from "./codes";
import { effectiveFreshness, gatewayLink, latestWindow, type StreamState, type WindowRow } from "../state/stream";

export type LiveKind =
  | "gateway_unreachable"
  | "signed_out"
  | "no_device"
  | "connecting"
  | "incompatible"
  | "faulted"
  | "reconnecting"
  | "disconnected"
  | "no_data"
  | "stale"
  | "warming_up"
  | "calibrating"
  | "withheld"
  | "pattern"
  | "no_pattern";

export interface LiveView {
  kind: LiveKind;
  tone: Tone;
  headline: string;
  detail: string;
  /** Whether current physiological values may be shown as current. */
  showLiveValues: boolean;
  /** The window the headline refers to (may be stale). */
  window: WindowRow | null;
}

export function liveView(s: StreamState, nowMs: number): LiveView {
  const w = latestWindow(s);
  const link = gatewayLink(s, nowMs);
  const base = { window: w, showLiveValues: false };

  if (link === "closed") return { ...base, kind: "signed_out", tone: "quiet", headline: "Live connection closed", detail: "Sign in again to resume the live view." };
  if (link === "unreachable")
    return { ...base, kind: "gateway_unreachable", tone: "amber", headline: "Gateway unreachable", detail: "The app cannot reach the local gateway. The wearable may still be running; the last values are shown greyed with their age." };
  if (s.deviceId === null) return { ...base, kind: "no_device", tone: "quiet", headline: "No device registered", detail: "Register the wearable on the Device page. Live values appear only from a device the gateway has registered." };
  if (link === "idle" || s.connection === null) return { ...base, kind: "no_device", tone: "quiet", headline: "Waiting for the gateway", detail: "Opening the live connection." };

  switch (s.connection) {
    case "discovered":
    case "connecting":
    case "compatibility_checking":
    case "compatible":
      return { ...base, kind: "connecting", tone: "quiet", headline: "Connecting to the wearable", detail: "Live values appear once the session starts." };
    case "incompatible":
      return { ...base, kind: "incompatible", tone: "red", headline: "This device is not supported", detail: "The gateway refused the device. Nothing it sends is recorded." };
    case "faulted":
      return { ...base, kind: "faulted", tone: "red", headline: "Connection problem", detail: s.connectionReason || "The link was closed after protocol errors." };
    case "reconnecting":
      return { ...base, kind: "reconnecting", tone: "amber", headline: `Reconnecting${s.reconnectAttempt ? ` (attempt ${s.reconnectAttempt} of 8)` : ""}`, detail: "The BLE link dropped. Data from this period cannot be recovered because the wearable does not buffer." };
    case "disconnected":
      return { ...base, kind: "disconnected", tone: "quiet", headline: "Wearable disconnected", detail: "Bring the wearable within range and switch it on." };
    case "streaming":
      break;
  }

  // The device's own electrical-safety interlock (device integration guide section 21): on the as-built P4 there is
  // no battery sensing, so battery-only power can never be confirmed and the firmware never starts monitoring. The
  // reason stays listed in the bench-only configuration too, where the interlock is bypassed (interlock_active false)
  // and monitoring runs on resistor fixtures: only an active interlock holds monitoring.
  const power = s.status?.hardware?.power;
  if (power?.interlock_active && power.interlock.includes("battery_not_fitted"))
    return { ...base, showLiveValues: true, kind: "withheld", tone: "quiet", headline: "Monitoring unavailable on this device", detail: "The wearable's safety interlock holds monitoring: this board has no battery-sensing circuit, so it cannot confirm battery-only power. Values the device does report are shown as they arrive." };

  const fresh = effectiveFreshness(s, "inference", nowMs);
  if (fresh === "unavailable" || !w) return { ...base, kind: "no_data", tone: "quiet", headline: "No data yet", detail: "Connected. The first 30 s window has not arrived." };
  if (fresh === "stale") return { ...base, kind: "stale", tone: "amber", headline: "Data is stale", detail: "No new window for more than 15 s. The last reading is shown greyed with its age, not as current." };

  const win = w.window;
  if (win.inference.state === "not_ready") {
    if (win.phase === "calibrating") return { ...base, showLiveValues: true, kind: "calibrating", tone: "quiet", headline: "Calibrating", detail: "Recording a 5-minute resting baseline. Stay seated and still." };
    return { ...base, showLiveValues: true, kind: "warming_up", tone: "quiet", headline: win.calibration.state === "valid" ? "Warming up" : "Calibration needed", detail: win.calibration.state === "valid" ? "Filters are settling before the first classification." : "Start calibration on the wearable while seated and still." };
  }
  if (win.inference.state === "withheld") {
    const first = win.inference.reasons[0];
    const t = first ? describe(WITHHELD_REASONS, first) : null;
    return { ...base, showLiveValues: true, kind: "withheld", tone: "quiet", headline: t ? `No reading: ${t.title.toLowerCase()}` : "No reading for this window", detail: t?.action ?? t?.detail ?? "This window was withheld by the wearable's quality checks." };
  }
  if (win.decision.smoothed_alert === true)
    return { ...base, showLiveValues: true, kind: "pattern", tone: "amber", headline: "Stress-like pattern", detail: "The model's smoothed output resembles the laboratory stressor response it was trained on. It is not a diagnosis." };
  return { ...base, showLiveValues: true, kind: "no_pattern", tone: "teal", headline: "No stress-like pattern", detail: "The latest valid window did not meet the 4-of-5 smoothing rule. This does not mean calm or relaxed." };
}

/** Classification of one window for the ribbon and charts. */
export type WindowClass = "pattern" | "window_positive" | "no_pattern" | "withheld" | "not_ready";
export function classify(w: WindowRow): WindowClass {
  const x = w.window;
  if (x.inference.state === "not_ready") return "not_ready";
  if (x.inference.state === "withheld") return "withheld";
  if (x.decision.smoothed_alert) return "pattern";
  if (x.decision.window_alert) return "window_positive";
  return "no_pattern";
}
