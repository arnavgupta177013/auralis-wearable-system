/**
 * Simulator scenarios, mirroring the designed backend simulator (integration matrix section 4).
 * The full backend simulator is not implemented yet; these are deterministic frontend fixtures
 * that produce the same wire shapes, so screens can be built and tested before it exists.
 */
export type ScenarioId =
  | "typical_session"
  | "calibration"
  | "signal_degradation"
  | "battery_decline"
  | "device_fault"
  | "alert_inhibition"
  | "connection_loss"
  | "stale_data"
  | "delivery_faults"
  | "malformed_messages"
  | "incompatible_device";

export interface ScenarioMeta {
  id: ScenarioId;
  refs: string;
  title: string;
  summary: string;
  defaultSpeed: number;
  /** Windows of history replayed instantly when the scenario starts (0 = start from power-on). */
  backfill: number;
}

export const SCENARIOS: ScenarioMeta[] = [
  { id: "typical_session", refs: "S01, S05, S06", title: "Typical session", summary: "Calibrated wearable streaming valid windows, with a periodic stretch where the model signals a pattern.", defaultSpeed: 3, backfill: 150 },
  { id: "calibration", refs: "S04", title: "Calibration from power-on", summary: "Warm-up, a rejected calibration (movement), then an accepted 5-minute calibration.", defaultSpeed: 10, backfill: 0 },
  { id: "signal_degradation", refs: "S07, S08", title: "Signal degradation", summary: "Pulse and skin-conductance quality degrade, windows are withheld with reasons, then recover.", defaultSpeed: 3, backfill: 60 },
  { id: "battery_decline", refs: "S09", title: "Battery decline", summary: "Uncalibrated battery voltage falls until the low-battery interlock engages.", defaultSpeed: 10, backfill: 30 },
  { id: "device_fault", refs: "S10", title: "Sensor fault and latch", summary: "The pulse sensor faults and recovers twice, then the device latches a fault.", defaultSpeed: 3, backfill: 40 },
  { id: "alert_inhibition", refs: "S11", title: "Alert inhibited by USB", summary: "The model signals a pattern while USB power is connected, so the wearable may not vibrate.", defaultSpeed: 3, backfill: 100 },
  { id: "connection_loss", refs: "S15, S16", title: "Connection loss and reconnection", summary: "The BLE link drops for two minutes and returns on the third attempt, leaving a gap.", defaultSpeed: 3, backfill: 60 },
  { id: "stale_data", refs: "S20", title: "Stale data", summary: "The link stays up but windows stop arriving for 30 s, then resume.", defaultSpeed: 2, backfill: 40 },
  { id: "delivery_faults", refs: "S12, S13, S14", title: "Duplicates, gaps and reordering", summary: "Records are duplicated, skipped and delivered out of order; the client must not double-count or invent values.", defaultSpeed: 3, backfill: 40 },
  { id: "malformed_messages", refs: "S19", title: "Malformed messages", summary: "Invalid payloads (wrong types, unknown messages, markup in strings) are mixed into the stream and must be rejected.", defaultSpeed: 3, backfill: 40 },
  { id: "incompatible_device", refs: "S03", title: "Incompatible device", summary: "A device running the retired Rev C profile connects and is refused.", defaultSpeed: 3, backfill: 0 },
];

export function scenarioMeta(id: ScenarioId): ScenarioMeta {
  return SCENARIOS.find((s) => s.id === id) ?? SCENARIOS[0]!;
}
