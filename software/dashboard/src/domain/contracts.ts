/**
 * Runtime validators and TypeScript types for the AURALIS application contracts.
 *
 * Source of truth: software/backend/contracts/ (schemas/, asyncapi/realtime-v1.json,
 * openapi/planned-v1.json) at main @ 72ed46a. Field names, enums and nullability are copied
 * from those files; nothing here adds fields. Objects are `loose` where the contract carries
 * fields this UI does not read, so a newer backend minor does not break validation, but every
 * field the UI renders is checked.
 */
import { z } from "zod";

const isoUtc = z.string().regex(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$/, "UTC timestamp");
const deviceId = z.string().regex(/^dev_[0-9a-z]{20,40}$/);
const finiteOrNull = z.number().finite().nullable();

export const ConnectionState = z.enum([
  "discovered",
  "connecting",
  "compatibility_checking",
  "compatible",
  "streaming",
  "incompatible",
  "reconnecting",
  "disconnected",
  "faulted",
]);
export const Freshness = z.enum(["current", "stale", "unavailable"]);
export const DataOrigin = z.enum(["device_live", "device_synthetic", "simulated"]);
export const Phase = z.enum(["wait_signal", "warmup", "calibrating", "running"]);
export const InferenceState = z.enum(["not_ready", "withheld", "valid"]);
export const CalibrationState = z.enum(["none", "in_progress", "valid", "rejected"]);
export const WindowAlertState = z.enum(["none", "active", "suspended_signal_loss"]);
export const ReliabilityState = z.enum([
  "startup",
  "calibration_required",
  "calibrating",
  "calibration_rejected",
  "warmup",
  "monitoring_ready",
  "degraded_signal",
  "sensor_fault",
  "recovery",
  "latched_fault",
]);
export const AlertManagerState = z.enum(["idle", "active", "inhibited", "dismissed", "cooldown"]);
export const SensorStatus = z.enum(["ok", "fault", "recovering", "not_present", "needs_attention"]);
export const BatteryState = z.enum(["not_sensed", "unknown", "ok", "low", "recovering", "not_fitted"]);
export const UsbState = z.enum(["not_sensed", "unknown", "absent", "present"]);
export const GapKind = z.enum([
  "transport_sequence_gap",
  "device_reported_missed",
  "inference_sequence_gap",
  "event_sequence_gap",
  "disconnected_interval",
  "pre_admission_dropped",
  "rejected_records",
  "gateway_ingestion_loss",
  "gateway_interrupted",
]);

export const TimeEstimate = z.object({
  earliest: isoUtc.nullable(),
  latest: isoUtc,
  method: z.string(),
});

export const RecordProvenance = z.looseObject({
  origin: DataOrigin,
  boot_id: z.string().regex(/^[0-9a-f]{8}$/),
  boot_generation: z.number().int().min(0),
  connection_id: z.string(),
  record_key: z.string().min(1),
  record_type: z.string(),
  received_at: isoUtc,
  transport_seq: z.number().int().min(0),
  diagnostic_build: z.boolean(),
  protocol_minor: z.number().int(),
  snapshot: z.boolean(),
});

export const InferenceWindow = z.looseObject({
  window_index: z.number().int().min(0),
  device_seq: z.number().int().min(0),
  window_end_device_ms: z.number().int().min(0),
  phase: Phase,
  calibration: z.object({ state: CalibrationState, flags: z.array(z.string()), flags_raw: z.number().int() }),
  inference: z.object({ state: InferenceState, reasons: z.array(z.string()), reasons_raw: z.number().int() }),
  score: z.object({ kind: z.literal("uncalibrated_logit"), logit: finiteOrNull, threshold: z.number().finite() }),
  decision: z.object({ window_alert: z.boolean().nullable(), smoothed_alert: z.boolean().nullable() }),
  alert: z.object({ state: WindowAlertState, actuator_requested: z.boolean() }),
  features: z.object({ hr_mean_bpm: finiteOrNull, eda_slope_rel: finiteOrNull, scr_count_rel: finiteOrNull }),
  signal: z.object({
    ppg_quality: finiteOrNull,
    ppg_beats: z.number().int().nullable(),
    ppg_rate_hz: finiteOrNull,
    eda_mean_us: finiteOrNull,
    eda_range_us: finiteOrNull,
    motion_sd_g: finiteOrNull,
  }),
  health: z.looseObject({
    windows_total: z.number().int(),
    windows_valid: z.number().int(),
    windows_withheld: z.number().int(),
    windows_not_ready: z.number().int(),
  }),
});

const SensorBlock = z.looseObject({ status: SensorStatus, comm_errors: z.number().int(), faults: z.number().int(), recoveries: z.number().int() });

export const DeviceStatus = z.looseObject({
  build: z.enum(["normal", "diagnostic", "host"]),
  window_index: z.number().int(),
  motion_quality: z.enum(["unvalidated", "unavailable"]),
  reliability: z.looseObject({
    state: ReliabilityState,
    faults: z.array(z.string()),
    faults_raw: z.number().int(),
    inference_eligible: z.boolean(),
    transitions: z.number().int(),
  }),
  calibration: z.looseObject({
    valid: z.boolean(),
    progress_permille: z.number().int().min(0).max(1000).nullable(),
    warmup_permille: z.number().int().min(0).max(1000).nullable(),
    accepted: z.number().int(),
    rejected: z.number().int(),
    interrupted: z.number().int(),
    last_outcome: z.enum(["none", "accepted", "rejected", "interrupted"]),
    last_invalidation: z.string(),
  }),
  sensors: z.looseObject({
    ppg: SensorBlock,
    eda: SensorBlock,
    imu: z.looseObject({ status: z.enum(["present_unvalidated", "not_present"]), read_errors: z.number().int() }),
  }),
  alert: z.looseObject({
    state: AlertManagerState,
    inhibit: z.array(z.string()),
    actuator_permitted: z.boolean(),
    actuator_commanded: z.boolean(),
    cooldown_remaining_ms: z.number().int().nullable(),
    activations: z.number().int(),
    rate_limited: z.number().int(),
  }),
  reset: z.looseObject({ class: z.enum(["power_on", "abnormal", "other"]), reason: z.string(), latched: z.boolean(), consecutive_abnormal: z.number().int() }),
  hardware: z
    .looseObject({
      board: z.string(),
      hw_revision: z.string(),
      pin_profile: z.string(),
      pins_confirmed: z.boolean(),
      physical_verification: z.string(),
      /** bench_only: the resistor-fixture bench configuration (never a person). Optional: older records lack it. */
      permissions: z.looseObject({ bench_only: z.boolean().optional() }).optional(),
      power: z.looseObject({
        sensed: z.boolean(),
        battery_mv: z.number().int().nullable(),
        battery_state: BatteryState,
        usb: UsbState,
        interlock: z.array(z.string()),
        interlock_active: z.boolean(),
      }),
    })
    .nullable(),
  diagnostic_measurements: z
    .looseObject({ skin_temp_c: finiteOrNull, skin_temp_status: z.enum(["unavailable", "uncalibrated_beta"]), supply_v: finiteOrNull })
    .nullable(),
});

export const CompatibilityFinding = z.object({ code: z.string(), severity: z.enum(["rejection", "warning"]), detail: z.string() });
export const CompatibilityReport = z.looseObject({
  verdict: z.enum(["compatible", "incompatible"]),
  findings: z.array(CompatibilityFinding),
  hardware_line: z.string(),
  data_origin: DataOrigin,
  negotiated: z.literal(false),
  physical_verification: z.string(),
  assessed_at: isoUtc,
  boot_transition: z.string().nullable(),
});

export const DataGap = z.looseObject({
  kind: GapKind,
  boot_id: z.string(),
  detected_at: isoUtc,
  device_duration_ms: z.number().int().nullable(),
  records_missing: z.number().int().nullable(),
  first_missing_seq: z.number().int().nullable(),
  last_missing_seq: z.number().int().nullable(),
  detail: z.string(),
});

export const DeviceEvent = z.discriminatedUnion("kind", [
  z.object({ kind: z.literal("alert_state"), from_state: AlertManagerState, to_state: AlertManagerState }),
  z.object({ kind: z.literal("reliability_state"), from_state: ReliabilityState, to_state: ReliabilityState }),
  z.object({ kind: z.literal("calibration"), outcome: z.enum(["none", "accepted", "rejected", "interrupted"]), flags: z.array(z.string()) }),
  z.object({ kind: z.literal("calibration_invalidated"), reason: z.string() }),
  z.object({ kind: z.literal("faults"), faults: z.array(z.string()), raised: z.array(z.string()), cleared: z.array(z.string()) }),
  z.object({ kind: z.literal("power_interlock"), active: z.boolean(), reasons: z.array(z.string()) }),
  z.object({ kind: z.literal("button"), button_seq: z.number().int(), press: z.boolean(), semantics: z.string() }),
  z.object({ kind: z.literal("actuator_fault"), fault: z.string() }),
]);

const envelope = { v: z.literal(1), seq: z.number().int().min(1), sent_at: isoUtc };

export const RealtimeMessage = z.discriminatedUnion("type", [
  z.object({ ...envelope, type: z.literal("welcome"), connection_id: z.string(), heartbeat_s: z.number(), max_devices: z.number(), queue_limit: z.number() }),
  z.object({ ...envelope, type: z.literal("heartbeat") }),
  z.object({
    ...envelope,
    type: z.literal("connection_state_changed"),
    device_id: deviceId,
    from_state: ConnectionState,
    to_state: ConnectionState,
    reason: z.string().max(200),
    /** Planned field (integration matrix 2.1, "attempt counter"); optional until the contract adds it. */
    attempt: z.number().int().optional(),
  }),
  z.object({ ...envelope, type: z.literal("compatibility_assessed"), device_id: deviceId, report: CompatibilityReport }),
  z.object({
    ...envelope,
    type: z.literal("inference_window"),
    device_id: deviceId,
    change_cursor: z.string().nullable(),
    record: z.looseObject({ record: z.literal("inference_window"), provenance: RecordProvenance, window: InferenceWindow, window_end: TimeEstimate }),
  }),
  z.object({
    ...envelope,
    type: z.literal("device_status"),
    device_id: deviceId,
    change_cursor: z.string().nullable(),
    record: z.looseObject({ record: z.literal("device_status"), provenance: RecordProvenance, status: DeviceStatus }),
  }),
  z.object({
    ...envelope,
    type: z.literal("device_event"),
    device_id: deviceId,
    change_cursor: z.string().nullable(),
    record: z.looseObject({ record: z.literal("device_event"), provenance: RecordProvenance, event: DeviceEvent, occurred: TimeEstimate }),
  }),
  z.object({ ...envelope, type: z.literal("data_gap"), device_id: deviceId, change_cursor: z.string().nullable(), gap: DataGap }),
  z.object({ ...envelope, type: z.literal("freshness_changed"), device_id: deviceId, stream: z.enum(["inference", "status"]), freshness: Freshness, last_received_at: isoUtc.nullable() }),
  z.object({ ...envelope, type: z.literal("resync_required"), reason: z.enum(["cursor_expired", "cursor_invalid", "gateway_restarted_without_persistence"]) }),
  z.object({
    ...envelope,
    type: z.literal("closing"),
    close_code: z.number().int(),
    reason: z.enum(["server_shutdown", "slow_consumer", "unauthenticated", "forbidden", "idle", "protocol_error"]),
  }),
]);

export type ConnectionState = z.infer<typeof ConnectionState>;
export type Freshness = z.infer<typeof Freshness>;
export type DataOrigin = z.infer<typeof DataOrigin>;
export type InferenceWindow = z.infer<typeof InferenceWindow>;
export type DeviceStatus = z.infer<typeof DeviceStatus>;
export type CompatibilityReport = z.infer<typeof CompatibilityReport>;
export type CompatibilityFinding = z.infer<typeof CompatibilityFinding>;
export type DataGap = z.infer<typeof DataGap>;
export type DeviceEvent = z.infer<typeof DeviceEvent>;
export type RecordProvenance = z.infer<typeof RecordProvenance>;
export type RealtimeMessage = z.infer<typeof RealtimeMessage>;
export type ReliabilityState = z.infer<typeof ReliabilityState>;

/* ---------- REST resources (planned-v1.json); read through the typed adapter ---------- */

export interface WindowCounts {
  observed: number;
  valid: number;
  withheld: number;
  not_ready: number;
}
export interface Coverage {
  expected_windows: number | null;
  missing_windows_reported: number;
  unobserved_ms: number;
  valid_fraction_of_observed: number | null;
  windows: WindowCounts;
}
export interface RecordingSession {
  session_id: string;
  device_id: string;
  boot_id: string;
  boot_generation: number;
  connections: number;
  coverage: Coverage;
  firmware_version: string;
  first_received_at: string;
  last_received_at: string;
  hardware_line: string;
  model_identity: string;
  open: boolean;
  origin: DataOrigin;
  protocol_version: string;
  local_utc_offset_minutes: number | null;
}
export interface AlertEpisode {
  kind: "smoothed_model_alert";
  interpretation: "pattern_resembling_laboratory_stressor_response";
  interval: { earliest: string | null; latest: string; method: string };
  windows: number;
  first_device_seq: number;
  last_device_seq: number;
  interrupted_by: "none" | "withheld_window" | "data_gap" | "session_end";
  session_id: string;
}
export interface SessionAnalytics {
  session_id: string;
  coverage: Coverage;
  positive_smoothed_windows: number;
  positive_fraction_of_valid: number | null;
  alert_episodes: AlertEpisode[];
  withheld_reasons: { reason: string; windows: number }[];
  calibration_outcomes: Record<string, number>;
  gaps: number;
  limitations: string[];
}
export interface TrendBucket {
  start: string;
  end: string;
  windows: WindowCounts;
  positive_smoothed_windows: number;
  positive_fraction_of_valid: number | null;
}
export interface DeviceInfo {
  board: string;
  hw_revision: string;
  pin_profile: string;
  fw_name: string;
  fw_version: string;
  build: "normal" | "diagnostic";
  protocol_major: number;
  protocol_minor: number;
  model_config: string;
  model_digest: string;
  feature_spec: string;
  source_digest32: string;
  window_s: number;
  step_s: number;
  calibration_duration_s: number;
  status_period_s: number;
  capabilities: string[];
  security_level: string;
  synthetic_flag: boolean;
}
export interface RegisteredDevice {
  device_id: string;
  display_name: string | null;
  hardware_line: string | null;
  registered_at: string;
  last_seen_at: string | null;
  revoked: boolean;
  last_device_info: DeviceInfo | null;
  connection_state: ConnectionState;
  data_origin: DataOrigin;
  last_compatibility: CompatibilityReport | null;
  reauthorisation_required: boolean;
}
export interface CapabilityView {
  device_id: string;
  declared: string[];
  supported_by_gateway: Record<string, "mandatory" | "optional" | "state_command" | "not_supported" | "provenance">;
  refused: { capability: string; reason: string }[];
  record_types: string[];
  negotiated: boolean;
  assessed_at: string | null;
}
/** get_device_health (served). */
export interface DeviceHealth {
  device_id: string;
  connection_state: ConnectionState;
  freshness: Freshness;
  last_seen_at: string | null;
  status: DeviceStatus | null;
  status_received_at: string | null;
  battery_mv_uncalibrated: number | null;
  compatibility: CompatibilityReport | null;
}
/** get_live_snapshot (served): the latest window and status of the current session, with the backend's freshness. */
export const LiveSnapshot = z.looseObject({
  device_id: z.string(),
  session_id: z.string().nullable(),
  connection_state: ConnectionState,
  inference: InferenceWindow.nullable(),
  inference_received_at: isoUtc.nullable(),
  inference_freshness: Freshness,
  status: DeviceStatus.nullable(),
  status_freshness: Freshness,
  open_gap: DataGap.nullable(),
});
export type LiveSnapshot = z.infer<typeof LiveSnapshot>;
/** get_discovery / start_scan (served). */
export interface DiscoveredCandidate {
  candidate_id: string;
  advertised_name: string;
  service_uuid_present: boolean;
  rssi_dbm: number | null;
  already_registered_device_id: string | null;
  reauthorisation_required: boolean;
  first_seen_at: string;
}
export interface DiscoveryState {
  scanning: boolean;
  scan_ends_at: string | null;
  adapter: string;
  candidates: DiscoveredCandidate[];
  guidance: string[];
}
/** request_connection (served): what the gateway did with the request. */
export interface ConnectionAttempt {
  device_id: string;
  accepted: boolean;
  state: ConnectionState;
  /** Why the attempt was not started (or, for a disconnection, why it has not ended yet). Open: show unknown ones generically. */
  reason: "busy" | "reconnect_scheduled" | "cooldown" | "still_closing" | (string & {}) | null;
}
export interface FeatureAvailability {
  feature: string;
  status: "available" | "requires_backend" | "requires_firmware" | "requires_physical_verification" | "roadmap";
  detail: string;
}
export interface LinkDiagnostics {
  state: "off" | "init_failed" | "advertising" | "connected" | "secured" | "active" | "advertising_backoff";
  encrypted: boolean;
  bonded: boolean;
  mtu: number | null;
  notifications_sent: number;
  notify_failures: number;
  reconnects: number;
}
export interface SyncState {
  transport: "streaming" | "connecting" | "disconnected" | "incompatible" | "faulted" | "not_registered";
  gateway_persistence: "durable" | "degraded" | "unavailable";
  last_admitted_at: string | null;
  last_change_cursor: string | null;
  device_history_recoverable: false;
}
export interface AppNotification {
  notification_id: string;
  kind: "connection" | "calibration" | "signal_quality" | "device_health" | "model_alert";
  code: string;
  severity: "info" | "attention";
  created_at: string;
  acknowledged_at: string | null;
  device_id: string | null;
}
export type ConsentPurpose = "local_storage" | "analytics" | "export";
export interface ConsentRecord {
  purpose: ConsentPurpose;
  status: "granted" | "withdrawn" | "not_asked";
  policy_version: string;
  changed_at: string | null;
}
export interface ConsentChange {
  purpose: ConsentPurpose;
  policy_version: string;
}
export interface PrivacySummary {
  devices: number;
  sessions: number;
  records: number;
  oldest_record_at: string | null;
  storage_bytes: number;
  encryption_at_rest: "none" | "os_volume_encryption_reported" | "application_encrypted";
  retention: { records_days: number | null; logs_days: number };
  consents: ConsentRecord[];
}
export interface Preferences {
  revision: number;
  display: { temperature_unit: "celsius" | "fahrenheit"; time_format: "24h" | "12h"; timezone: string | null };
  notifications: { enabled: Record<AppNotification["kind"], boolean>; quiet_hours: { start: string; end: string } | null };
}
export interface ExportJob {
  export_id: string;
  format: "jsonl" | "csv";
  status: "queued" | "running" | "ready" | "failed" | "expired";
  records: number | null;
  sha256: string | null;
  include_synthetic: boolean;
  created_at: string;
  expires_at: string | null;
}
export interface DeletionRequest {
  deletion_id: string;
  scope: "device" | "session" | "all_personal_data";
  target_id: string | null;
  status: "accepted" | "running" | "completed" | "failed";
}
export interface LocalIdentity {
  mode: "local_single_user";
  authenticated: boolean;
  scopes: ("read" | "write" | "export" | "admin")[];
  token_expires_at: string | null;
}
export interface ErrorResponse {
  error: { code: string; message: string; correlation_id: string; retryable: boolean };
}

/* ------------------------------ authentication (ADR-B11, served since 20 Dec 2026) ------------------------------ */

export interface EnrolmentCodeReceipt {
  /** Short reference printed beside the code on the gateway console. */
  code_ref: string;
  delivery: "gateway_console";
  expires_at: string;
}
export interface AuthSession {
  access_token: string;
  client_id: string;
  expires_at: string;
  expires_in_s: number;
  refresh_expires_at: string;
  scopes: string[];
  token_type: "Bearer";
}

/* ------------------------- one recording's windows (list_session_inferences, served) ------------------------- */

/** One 30 s window of a stored recording, reduced to what the recording screen draws. */
export interface TimelinePoint {
  seq: number;
  /** Receipt-bounded estimate of the window end. */
  t: string;
  state: "valid" | "withheld" | "not_ready";
  reason: string | null;
  hr_bpm: number | null;
  eda_us: number | null;
  motion_sd_g: number | null;
  ppg_quality: number | null;
  smoothed_alert: boolean | null;
}
export interface SessionTimeline {
  session_id: string;
  step_ms: number;
  points: TimelinePoint[];
}

/* ------------------------------ annotations and clients (served; application-api-contract.md) ------------------------------ */
export type Scope = LocalIdentity["scopes"][number];
/** A user annotation of a session: context the user entered, never a label for the model and never a diagnosis. */
export interface UserAnnotation {
  annotation_id: string;
  session_id: string | null;
  created_at: string;
  occurred_at: string | null;
  category: "note" | "activity" | "context";
  text: string;
}
/** An application client enrolled with the gateway (administration; needs the admin scope). */
export interface AuthClient {
  client_id: string;
  label: string;
  scopes: Scope[];
  origin: string;
  created_at: string;
  refreshed_at: string;
  refresh_expires_at: string;
  state: "active" | "revoked" | "expired";
  revoke_reason: string | null;
}

/* ------------------------------ USB bench link (bench mode; served from 0.6.0 of the dashboard) ------------------------------ */
export interface UsbPort {
  device: string;
  description: string | null;
  manufacturer: string | null;
  serial_number: string | null;
  vid: number | null;
  pid: number | null;
  /** USB vendor 0x303A: the XIAO ESP32-C3's own USB, probed by a scan. */
  espressif: boolean;
  selected: boolean;
  in_use_by_gateway: boolean;
  last_probe: { outcome: "auralis" | "busy" | "not_auralis"; at: string } | null;
}
export interface UsbPortList {
  enabled: boolean;
  selected_port: string | null;
  ports: UsbPort[];
  guidance: string[];
}
/** One bench raw-sample line of the diagnostic firmware: copies of what its acquisition held, memory only, never a model input. */
export interface UsbRawSample {
  received_at: string;
  uptime_ms: number;
  ir_last: number;
  ir_min: number;
  ir_max: number;
  ir_samples: number;
  node_v: number | null;
  ref_v: number | null;
  raw_us: number | null;
  eda_us: number | null;
  eda_invalid: number;
  eda_frames: number;
  temp_c: number | null;
  supply_v: number | null;
  motion_g: number | null;
  motion_samples: number;
  beat_bpm: number | null;
  beat_quality: number | null;
  beats_30s: number;
}
export interface UsbRawSamples {
  enabled: boolean;
  connected: boolean;
  synthetic: boolean;
  port: string | null;
  samples: UsbRawSample[];
}
