/**
 * Mock data source: deterministic synthetic fixtures for every planned REST operation plus the
 * simulator-backed realtime stream. All records carry origin "simulated" or "device_synthetic".
 * Latency is injected so loading states are exercised.
 */
import { ApiError, type DataSource, type Page, type RestClient } from "../adapter";
import type {
  AppNotification,
  UserAnnotation,
  ConsentPurpose,
  ConsentRecord,
  DeletionRequest,
  DeviceInfo,
  ExportJob,
  FeatureAvailability,
  Preferences,
  PrivacySummary,
  RecordingSession,
  RegisteredDevice,
  SessionAnalytics,
  SessionTimeline,
  TrendBucket,
} from "../../domain/contracts";
import { SIM_DEVICE_ID, Simulator } from "./simulator";
import { scenarioMeta, type ScenarioId } from "./scenarios";

const MODEL_IDENTITY = "D/stepc-1/f52d357a";
const iso = (ms: number) => new Date(ms).toISOString().replace(/\.\d{3}Z$/, "Z");

function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export const SIM_DEVICE_INFO: DeviceInfo = {
  board: "xiao_esp32c3_p4_as_built",
  hw_revision: "perfboard_p4_as_built",
  pin_profile: "perfboard_p4_as_built_wiring_confirmed",
  fw_name: "auralis_model_d",
  fw_version: "0.7.0",
  build: "normal",
  protocol_major: 1,
  protocol_minor: 3,
  model_config: "D",
  model_digest: "f52d357a",
  feature_spec: "stepc-1",
  source_digest32: "465d1011",
  window_s: 30,
  step_s: 5,
  calibration_duration_s: 300,
  status_period_s: 10,
  capabilities: ["inference", "device_status", "hardware_status", "events", "comm_diag", "cmd_query", "cmd_recalibrate", "skin_temperature_uncalibrated", "motion_diagnostic", "event_button", "le_secure_connections", "bonding_window", "synthetic_source"],
  security_level: "lesc_just_works_bonded",
  synthetic_flag: true,
};

const FEATURES: FeatureAvailability[] = [
  { feature: "Heart rate (30 s window mean)", status: "available", detail: "bpm, from the MAX30100 pulse sensor; shown only when the window is valid." },
  { feature: "Skin conductance (EDA)", status: "available", detail: "µS from the ADS1115, wrist electrodes." },
  { feature: "Signal quality", status: "available", detail: "Pulse quality index (0 to 1) and the wearable's own window checks." },
  { feature: "Stress-like pattern decision", status: "available", detail: "Model D decides each eligible window; smoothed over 4 of 5 windows. Not a diagnosis." },
  { feature: "Motion", status: "requires_physical_verification", detail: "MPU6500, spread of acceleration in g. Not validated; never gates a decision." },
  { feature: "Skin temperature", status: "requires_physical_verification", detail: "Thermistor on the ADS1115, uncalibrated. Diagnostics only." },
  { feature: "Battery", status: "roadmap", detail: "Battery reading unavailable: this board has no battery-sensing circuit." },
  { feature: "Vibration alert", status: "roadmap", detail: "No actuator is configured on the as-built P4, so the wearable cannot vibrate." },
  { feature: "Blood oxygen (SpO₂)", status: "requires_firmware", detail: "Not provided by this firmware." },
  { feature: "History recovery after disconnection", status: "requires_firmware", detail: "The wearable does not buffer records; periods out of range are lost." },
];

const LIMITATIONS = (invalid: number, observed: number, unobservedMs: number) => [
  "Model D indicates a stress-like pattern resembling the WESAD laboratory stressor response; it does not diagnose any condition.",
  `Shares are of valid windows only; ${invalid} of ${observed} observed windows were not valid and ${Math.round(unobservedMs / 1000)} s were not observed.`,
  "The score is an uncalibrated logit compared with a fixed threshold; it is not a probability.",
  "Physical hardware behaviour has not been verified for this record set (simulated).",
];

interface HistoricSession {
  session: RecordingSession;
  analytics: SessionAnalytics;
}

function buildHistory(seed: number, now: number): HistoricSession[] {
  const r = rng(seed * 101 + 7);
  const out: HistoricSession[] = [];
  const day = 86400000;
  for (let d = 13; d >= 1; d--) {
    if (r() < 0.22) continue; // not worn that day
    const sessionsToday = r() < 0.35 ? 2 : 1;
    for (let k = 0; k < sessionsToday; k++) {
      const dayStart = new Date(now - d * day);
      dayStart.setHours(0, 0, 0, 0);
      const startMs = dayStart.getTime() + (9 + k * 5 + Math.floor(r() * 3)) * 3600000 + Math.floor(r() * 50) * 60000;
      const minutes = 25 + Math.floor(r() * 140);
      const expected = Math.floor((minutes * 60) / 5);
      const missing = r() < 0.4 ? Math.floor(r() * 30) : 0;
      const observed = expected - missing;
      const notReady = 66 + Math.floor(r() * 10);
      const withheld = Math.floor(observed * (0.03 + r() * 0.16));
      const valid = Math.max(0, observed - notReady - withheld);
      const pos = Math.floor(valid * (r() < 0.5 ? r() * 0.03 : r() * 0.14));
      const unobservedMs = missing * 5000;
      const id = `ses_${(startMs / 1000).toString(36)}${k}hist`.padEnd(28, "0").slice(0, 32);
      const reasonsPool = ["ppg_contact", "ppg_low_quality", "hr_missing", "eda_flat", "ppg_stale"];
      const withheldReasons: { reason: string; windows: number }[] = [];
      let left = withheld;
      for (const reason of reasonsPool) {
        if (left <= 0) break;
        const n = reason === reasonsPool[reasonsPool.length - 1] ? left : Math.floor(left * (0.3 + r() * 0.4));
        if (n > 0) withheldReasons.push({ reason, windows: n });
        left -= n;
      }
      const episodes = [];
      let remaining = pos;
      let seq = notReady + 40;
      while (remaining > 4) {
        const len = Math.min(remaining, 5 + Math.floor(r() * 30));
        seq += 30 + Math.floor(r() * 200);
        const start = startMs + seq * 5000;
        episodes.push({
          kind: "smoothed_model_alert" as const,
          interpretation: "pattern_resembling_laboratory_stressor_response" as const,
          interval: { earliest: iso(start), latest: iso(start + len * 5000), method: "receipt_bounded_provisional_delivery_limit" },
          windows: len,
          first_device_seq: seq,
          last_device_seq: seq + len,
          interrupted_by: (r() < 0.25 ? "withheld_window" : "none") as "withheld_window" | "none",
          session_id: id,
        });
        remaining -= len;
        seq += len;
      }
      const coverage = { expected_windows: expected, missing_windows_reported: missing, unobserved_ms: unobservedMs, valid_fraction_of_observed: observed ? valid / observed : null, windows: { observed, valid, withheld, not_ready: notReady } };
      out.push({
        session: {
          session_id: id,
          device_id: SIM_DEVICE_ID,
          boot_id: Math.floor(r() * 0xffffffff).toString(16).padStart(8, "0"),
          boot_generation: 0,
          connections: 1 + (missing ? 1 : 0),
          coverage,
          firmware_version: "0.7.0",
          first_received_at: iso(startMs),
          last_received_at: iso(startMs + minutes * 60000),
          hardware_line: "perfboard_p4_as_built",
          model_identity: MODEL_IDENTITY,
          open: false,
          origin: "simulated",
          protocol_version: "1.3",
          local_utc_offset_minutes: 330,
        },
        analytics: {
          session_id: id,
          coverage,
          positive_smoothed_windows: pos,
          positive_fraction_of_valid: valid ? pos / valid : null,
          alert_episodes: episodes,
          withheld_reasons: withheldReasons,
          calibration_outcomes: r() < 0.2 ? { accepted: 1, rejected: 1 } : { accepted: 1 },
          gaps: missing ? 1 : 0,
          limitations: LIMITATIONS(observed - valid, observed, unobservedMs),
        },
      });
    }
  }
  return out; // oldest first
}

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

/**
 * Every window of one stored recording, generated deterministically from its summary so the chart, the coverage
 * counts and the episode list agree: the first windows are not ready, missing windows form one gap, withheld windows
 * come in short runs (with movement when the pulse sensor lost contact), and stress-like pattern windows match the
 * summary's episodes. Values are simulated.
 */
export function sessionTimeline(h: HistoricSession): SessionTimeline {
  const s = h.session;
  const a = h.analytics;
  const r = rng(parseInt(s.boot_id, 16) || 7);
  const start = Date.parse(s.first_received_at);
  const n = s.coverage.expected_windows ?? 0;
  const notReady = s.coverage.windows.not_ready ?? 0;
  const missing = s.coverage.missing_windows_reported ?? 0;
  const gapAt = missing ? notReady + 60 + Math.floor(r() * Math.max(1, n - notReady - missing - 120)) : -1;
  const state = new Array<"valid" | "withheld" | "not_ready" | "missing">(n).fill("valid");
  const reason = new Array<string | null>(n).fill(null);
  for (let i = 0; i < notReady && i < n; i++) state[i] = "not_ready";
  for (let i = gapAt; gapAt >= 0 && i < gapAt + missing && i < n; i++) state[i] = "missing";
  const pattern = new Array<boolean>(n).fill(false);
  for (const ep of a.alert_episodes) for (let i = ep.first_device_seq; i < ep.last_device_seq && i < n; i++) if (state[i] === "valid") pattern[i] = true;
  // withheld runs, by reason, avoiding pattern windows
  for (const wr of a.withheld_reasons) {
    let left = wr.windows;
    let guard = 0;
    while (left > 0 && guard++ < 400) {
      const len = Math.min(left, 3 + Math.floor(r() * 9));
      const at = notReady + Math.floor(r() * Math.max(1, n - notReady - len));
      let ok = true;
      for (let i = at; i < at + len; i++) if (state[i] !== "valid" || pattern[i]) ok = false;
      if (!ok) continue;
      for (let i = at; i < at + len; i++) {
        state[i] = "withheld";
        reason[i] = wr.reason;
      }
      left -= len;
    }
  }
  const points: SessionTimeline["points"] = [];
  let stress = 0;
  for (let i = 0; i < n; i++) {
    if (state[i] === "missing") continue;
    stress += ((pattern[i] ? 1 : 0) - stress) * 0.12;
    const drift = Math.sin(i / 90) * 3 + Math.sin(i / 23) * 1.5;
    const st = state[i] as "valid" | "withheld" | "not_ready";
    const moving = st === "withheld" && (reason[i] === "ppg_contact" || reason[i] === "ppg_low_quality");
    const hr = 71 + drift + stress * 24 + (r() - 0.5) * 3;
    const eda = reason[i] === "eda_flat" ? 0.01 : 2.2 + Math.sin(i / 140) * 0.3 + stress * 1.7 + (r() - 0.5) * 0.08;
    const motion = moving ? 0.16 + r() * 0.28 : 0.012 + Math.abs(Math.sin(i / 37)) * 0.03 + r() * 0.012 + stress * 0.01;
    const quality = st === "withheld" && reason[i]?.startsWith("ppg") ? 0.12 + r() * 0.18 : 0.74 + r() * 0.16;
    points.push({
      seq: i,
      t: iso(start + (i + 6) * 5000),
      state: st,
      reason: reason[i] ?? null,
      hr_bpm: st === "valid" ? Math.round(hr * 10) / 10 : null,
      eda_us: Math.round(eda * 1000) / 1000,
      motion_sd_g: Math.round(motion * 1000) / 1000,
      ppg_quality: Math.round(quality * 100) / 100,
      smoothed_alert: st === "valid" ? pattern[i] === true : null,
    });
  }
  return { session_id: s.session_id, step_ms: 5000, points };
}

export interface DemoController {
  scenario: ScenarioId;
  seed: number;
  setScenario(id: ScenarioId): void;
  setSpeed(x: number): void;
  speed(): number;
  setPaused(p: boolean): void;
  paused(): boolean;
  setGatewayDown(d: boolean): void;
  gatewayDown(): boolean;
  expireSession(): void;
  onChange(l: () => void): () => void;
  /** Simulated gateway console: receives each enrolment code the gateway would print for the operator. */
  onConsole(l: (line: ConsoleLine) => void): () => void;
}

export interface ConsoleLine {
  code: string;
  code_ref: string;
  label: string;
  expires_at: string;
}

export function createMockSource(seed = 1, initial: ScenarioId = "typical_session"): { source: DataSource; demo: DemoController } {
  let sim: Simulator | null = null;
  let scenario = initial;
  let speedOverride: number | null = null;
  const changeListeners = new Set<() => void>();
  const changed = () => changeListeners.forEach((l) => l());
  let streamListener: ((b: unknown[]) => void) | null = null;
  const bootNow = Date.now();
  const history = buildHistory(seed, bootNow);
  const notifications: AppNotification[] = [
    { notification_id: "ntf_hist_0001", kind: "calibration", code: "calibration_accepted", severity: "info", created_at: iso(bootNow - 26 * 3600000), acknowledged_at: iso(bootNow - 25 * 3600000), device_id: SIM_DEVICE_ID },
    { notification_id: "ntf_hist_0002", kind: "signal_quality", code: "signal_degraded", severity: "attention", created_at: iso(bootNow - 50 * 3600000), acknowledged_at: iso(bootNow - 49 * 3600000), device_id: SIM_DEVICE_ID },
  ];
  let notifSeq = 3;
  let prefs: Preferences = {
    revision: 1,
    display: { temperature_unit: "celsius", time_format: "24h", timezone: null },
    notifications: { enabled: { connection: true, calibration: true, signal_quality: true, device_health: true, model_alert: true }, quiet_hours: null },
  };
  const consents: Record<ConsentPurpose, ConsentRecord> = {
    local_storage: { purpose: "local_storage", status: "granted", policy_version: "local-storage-1", changed_at: iso(bootNow - 3 * 86400000) },
    analytics: { purpose: "analytics", status: "granted", policy_version: "analytics-1", changed_at: iso(bootNow - 3 * 86400000) },
    export: { purpose: "export", status: "not_asked", policy_version: "export-1", changed_at: null },
  };
  let retentionDays: number | null = 90;
  const exports = new Map<string, ExportJob & { _readyAt: number; _session?: string }>();
  const deletions = new Map<string, DeletionRequest & { _doneAt: number }>();
  let deleted = false;
  let enrolment: { code: string; ref: string; label: string; expires: number } | null = null;
  let consoleListener: ((l: ConsoleLine) => void) | null = null;

  const nowFn = () => sim?.now() ?? Date.now();
  const lat = () => delay(140 + Math.random() * 260);

  const pushNotification = (kind: string, code: string, severity: "info" | "attention") => {
    if (!prefs.notifications.enabled[kind as AppNotification["kind"]]) return;
    notifications.unshift({ notification_id: `ntf_${String(notifSeq++).padStart(6, "0")}`, kind: kind as AppNotification["kind"], code, severity, created_at: iso(nowFn()), acknowledged_at: null, device_id: SIM_DEVICE_ID });
    if (notifications.length > 80) notifications.pop();
  };

  const startSim = () => {
    sim?.stop();
    changed();
    sim = new Simulator({ scenario, seed, ...(speedOverride ? { speed: speedOverride } : {}), emit: (b) => streamListener?.(b), onNotify: pushNotification });
    sim.start();
    changed();
  };

  const requireConsent = (p: ConsentPurpose) => {
    if (consents[p].status !== "granted") throw new ApiError("consent_required", 403, `req_${Date.now().toString(36)}`, false);
  };

  const openSession = (): RecordingSession | null => {
    if (!sim || scenario === "incompatible_device" || deleted) return null;
    const st = sim.stats;
    const observed = st.valid + st.withheld + st.notReady;
    return {
      session_id: `ses_live${seed.toString(36)}${scenario.slice(0, 6)}000000000`.slice(0, 32),
      device_id: SIM_DEVICE_ID,
      boot_id: "live",
      boot_generation: 0,
      connections: 1,
      coverage: { expected_windows: st.expected, missing_windows_reported: Math.max(0, st.expected - observed), unobserved_ms: Math.max(0, st.expected - observed) * 5000, valid_fraction_of_observed: observed ? st.valid / observed : null, windows: { observed, valid: st.valid, withheld: st.withheld, not_ready: st.notReady } },
      firmware_version: "0.7.0",
      first_received_at: iso(st.startedAt),
      last_received_at: iso(sim.now()),
      hardware_line: "perfboard_p4_as_built",
      model_identity: MODEL_IDENTITY,
      open: true,
      origin: "simulated",
      protocol_version: "1.3",
      local_utc_offset_minutes: 330,
    };
  };

  const annotations: UserAnnotation[] = [];
  const rest: RestClient = {
    async get_local_identity() {
      await lat();
      return { mode: "local_single_user", authenticated: true, scopes: ["read", "write", "export"], token_expires_at: iso(nowFn() + 15 * 60000) };
    },
    async end_session() {
      await lat();
    },
    async list_devices() {
      await lat();
      const d = await rest.get_device(SIM_DEVICE_ID);
      return { items: [d], next_cursor: null };
    },
    async get_device(id) {
      await lat();
      if (id !== SIM_DEVICE_ID) throw new ApiError("device_not_found", 404, "req_dev", false);
      return {
        device_id: SIM_DEVICE_ID,
        display_name: "AURALIS P4 bench unit",
        hardware_line: scenario === "incompatible_device" ? "retired_rev_c_provisional" : "perfboard_p4",
        registered_at: iso(bootNow - 15 * 86400000),
        last_seen_at: iso(nowFn()),
        revoked: false,
        last_device_info: scenario === "incompatible_device" ? { ...SIM_DEVICE_INFO, board: "xiao_esp32c3_revc", hw_revision: "rev_c", pin_profile: "rev_c_provisional", fw_version: "0.4.2", protocol_minor: 1, source_digest32: "3e91a0c4" } : SIM_DEVICE_INFO,
        connection_state: scenario === "incompatible_device" ? "incompatible" : "streaming",
        data_origin: "simulated",
        last_compatibility: null,
        reauthorisation_required: false,
      } satisfies RegisteredDevice;
    },
    async update_device(id, body) {
      const d = await rest.get_device(id);
      return { ...d, display_name: body.display_name };
    },
    async get_device_compatibility(id) {
      await lat();
      if (id !== SIM_DEVICE_ID) throw new ApiError("device_not_found", 404, "req_dev", false);
      throw new ApiError("not_assessed", 409, "demo:compat", false); // demo mode reports compatibility on its stream
    },
    async get_device_health(id) {
      await lat();
      if (id !== SIM_DEVICE_ID) throw new ApiError("device_not_found", 404, "req_dev", false);
      return { device_id: id, connection_state: "streaming", freshness: "unavailable", last_seen_at: iso(nowFn()), status: null, status_received_at: null, battery_mv_uncalibrated: null, compatibility: null };
    },
    async get_live_snapshot() {
      await lat();
      throw new ApiError("not_served", 404, "demo:live", false); // demo mode feeds the live view from its own stream
    },
    async get_transport() {
      await lat();
      return { link: "simulated" as const };
    },
    async get_discovery() {
      await lat();
      return { scanning: false, scan_ends_at: null, adapter: "simulated", candidates: [], guidance: ["Demo mode: discovery is simulated."] };
    },
    async start_scan() {
      await lat();
      return { scanning: true, scan_ends_at: iso(nowFn() + 4000), adapter: "simulated", candidates: [], guidance: ["Demo mode: discovery is simulated."] };
    },
    async register_device() {
      await lat();
      throw new ApiError("candidate_not_found", 404, "demo:register", false);
    },
    async get_device_capabilities() {
      await lat();
      return {
        declared: SIM_DEVICE_INFO.capabilities,
        supported_by_gateway: Object.fromEntries(SIM_DEVICE_INFO.capabilities.map((c) => [c, c === "cmd_recalibrate" ? "not_supported" : c.startsWith("cmd_") ? "state_command" : "mandatory"])),
        refused: [{ capability: "cmd_recalibrate", reason: "Remote recalibration is not offered; calibration is started on the wearable." }],
        record_types: ["session_start", "device_info", "inference", "device_status", "event", "comm_diag"],
        negotiated: false,
        device_id: SIM_DEVICE_ID,
        assessed_at: iso(nowFn()),
      };
    },
    async get_link_diagnostics() {
      await lat();
      const up = sim && !sim.isGatewayDown();
      return { state: up ? "active" : "advertising", encrypted: true, bonded: true, mtu: 247, notifications_sent: (sim?.stats.windowsSent ?? 0) * 3, notify_failures: scenario === "connection_loss" ? 4 : 0, reconnects: scenario === "connection_loss" ? 1 : 0 };
    },
    async list_feature_availability() {
      await lat();
      return FEATURES;
    },
    async get_sync_status() {
      await lat();
      return { transport: scenario === "incompatible_device" ? "incompatible" : "streaming", gateway_persistence: "durable", last_admitted_at: iso(nowFn()), last_change_cursor: "c0000000000000001400", device_history_recoverable: false };
    },
    async list_sessions() {
      await lat();
      if (deleted) return { items: [], next_cursor: null };
      const open = openSession();
      const items = [...(open ? [open] : []), ...history.map((h) => h.session).reverse()];
      return { items, next_cursor: null };
    },
    async get_session(id) {
      await lat();
      const open = openSession();
      if (open && open.session_id === id) return open;
      const h = history.find((x) => x.session.session_id === id);
      if (!h || deleted) throw new ApiError("session_not_found", 404, "req_ses", false);
      return h.session;
    },
    async list_session_inferences(id) {
      await lat();
      const h = history.find((x) => x.session.session_id === id);
      if (!h || deleted) throw new ApiError("session_not_found", 404, "req_ses", false);
      return sessionTimeline(h);
    },
    async list_session_gaps(id) {
      await lat();
      if (deleted || (!history.some((x) => x.session.session_id === id) && openSession()?.session_id !== id)) throw new ApiError("session_not_found", 404, "req_ses", false);
      return [];
    },
    async list_session_annotations(id) {
      await lat();
      return annotations.filter((a) => a.session_id === id);
    },
    async create_session_annotation(id, body) {
      await lat();
      requireConsent("local_storage");
      const a = { annotation_id: `ann_${Math.random().toString(36).slice(2).padEnd(20, "0")}`, session_id: id, created_at: iso(nowFn()), occurred_at: body.occurred_at, category: body.category, text: body.text.slice(0, 500) };
      annotations.push(a);
      return a;
    },
    async list_auth_clients() {
      await lat();
      return [{ client_id: "cli_demo0000000000000001", label: "Review laptop", scopes: ["read", "write", "export"], origin: location.origin, created_at: iso(bootNow), refreshed_at: iso(nowFn()), refresh_expires_at: iso(nowFn() + 7 * 86400000), state: "active", revoke_reason: null }];
    },
    async revoke_auth_client() {
      await lat();
      throw new ApiError("forbidden", 403, "demo:clients", false);
    },
    async disconnect_device(id) {
      await lat();
      return { device_id: id, accepted: false, state: "streaming", reason: "busy" }; // the simulated wearable stays on
    },
    async list_usb_ports() {
      await lat();
      return { enabled: false, selected_port: null, ports: [], guidance: ["Demonstration: no USB port is used. The wearable and its readings are simulated in this browser."] };
    },
    async list_usb_raw_samples() {
      await lat();
      return { enabled: false, connected: false, synthetic: true, port: null, samples: [] };
    },
    async select_usb_port() {
      await lat();
      throw new ApiError("conflict", 409, "demo:usb", false);
    },
    async revoke_device() {
      await lat();
      throw new ApiError("forbidden", 403, "demo:revoke", false);
    },
    async request_enrolment_code({ label }) {
      await lat();
      if (!/^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/.test(label)) throw new ApiError("request_validation_failed", 422, "req_enr", false);
      const code = `aur_ec_${Array.from(crypto.getRandomValues(new Uint8Array(6)), (b) => "abcdefghjkmnpqrstuvwxyz23456789"[b % 31]).join("")}`;
      const ref = `${"BCDFGHJKLMNPQRSTVWXZ"[Math.floor(Math.random() * 20)]}${Math.floor(10 + Math.random() * 89)}`;
      const expires = nowFn() + 5 * 60000;
      enrolment = { code, ref, label, expires };
      consoleListener?.({ code, code_ref: ref, label, expires_at: iso(expires) });
      return { code_ref: ref, delivery: "gateway_console", expires_at: iso(expires) };
    },
    async enrol_client({ code }) {
      await lat();
      const e = enrolment;
      if (!e || e.code !== code.trim() || nowFn() > e.expires) throw new ApiError("unauthenticated", 401, "req_enr", false);
      enrolment = null;
      const now = nowFn();
      return { access_token: `aur_at_${Math.random().toString(36).slice(2)}`, client_id: `cli_${Math.random().toString(36).slice(2, 12)}`, expires_at: iso(now + 15 * 60000), expires_in_s: 900, refresh_expires_at: iso(now + 7 * 86400000), scopes: ["read", "write", "export"], token_type: "Bearer" };
    },
    async get_session_analytics(id) {
      await lat();
      requireConsent("analytics");
      const open = openSession();
      if (open && open.session_id === id && sim) {
        const c = open.coverage;
        return {
          session_id: id,
          coverage: c,
          positive_smoothed_windows: sim.stats.positiveSmoothed,
          positive_fraction_of_valid: c.windows.valid ? sim.stats.positiveSmoothed / c.windows.valid : null,
          alert_episodes: [],
          withheld_reasons: [],
          calibration_outcomes: {},
          gaps: 0,
          limitations: [...LIMITATIONS(c.windows.observed - c.windows.valid, c.windows.observed, c.unobserved_ms), "This session is still open; episodes are listed when the session closes."],
        };
      }
      const h = history.find((x) => x.session.session_id === id);
      if (!h || deleted) throw new ApiError("session_not_found", 404, "req_ses", false);
      return h.analytics;
    },
    async get_trends({ days }) {
      await lat();
      requireConsent("analytics");
      const buckets: TrendBucket[] = [];
      const dayMs = 86400000;
      const start = new Date(bootNow);
      start.setHours(0, 0, 0, 0);
      for (let d = days - 1; d >= 0; d--) {
        const s = start.getTime() - d * dayMs;
        const inDay = deleted ? [] : history.filter((h) => {
          const t = Date.parse(h.session.first_received_at);
          return t >= s && t < s + dayMs;
        });
        const w = inDay.reduce(
          (acc, h) => ({ observed: acc.observed + h.session.coverage.windows.observed, valid: acc.valid + h.session.coverage.windows.valid, withheld: acc.withheld + h.session.coverage.windows.withheld, not_ready: acc.not_ready + h.session.coverage.windows.not_ready }),
          { observed: 0, valid: 0, withheld: 0, not_ready: 0 },
        );
        const pos = inDay.reduce((a, h) => a + h.analytics.positive_smoothed_windows, 0);
        buckets.push({ start: iso(s), end: iso(s + dayMs), windows: w, positive_smoothed_windows: pos, positive_fraction_of_valid: w.valid ? pos / w.valid : null });
      }
      return buckets;
    },
    async list_notifications() {
      await delay(80);
      return { items: notifications.slice(), next_cursor: null } as Page<AppNotification>;
    },
    async acknowledge_notification(id) {
      await lat();
      const n = notifications.find((x) => x.notification_id === id);
      if (!n) throw new ApiError("not_found", 404, "req_ntf", false);
      n.acknowledged_at = iso(nowFn());
      return { ...n };
    },
    async get_preferences() {
      await lat();
      return structuredClone(prefs);
    },
    async replace_preferences(p, ifMatch) {
      await lat();
      if (ifMatch !== prefs.revision) throw new ApiError("precondition_failed", 412, "req_prf", false);
      prefs = { ...structuredClone(p), revision: prefs.revision + 1 };
      return structuredClone(prefs);
    },
    async list_consents() {
      await lat();
      return Object.values(consents).map((c) => ({ ...c }));
    },
    async grant_consent(change) {
      await lat();
      const p = change.purpose;
      // The backend refuses any version other than the notice in force (422 unsupported_policy_version).
      if (change.policy_version !== consents[p].policy_version) throw new ApiError("request_validation_failed", 422, `req_${Date.now().toString(36)}`, false);
      if (consents[p].status !== "granted") consents[p] = { ...consents[p], status: "granted", changed_at: iso(nowFn()) };
      return { ...consents[p] };
    },
    async withdraw_consent(p) {
      await lat();
      if (consents[p].status !== "withdrawn") consents[p] = { ...consents[p], status: "withdrawn", changed_at: iso(nowFn()) };
      // Without local_storage the gateway closes every device connection; nothing more is stored.
      if (p === "local_storage") sim?.holdForConsent();
      return { ...consents[p] };
    },
    async request_connection() {
      await lat();
      requireConsent("local_storage");
      sim?.reconnectAfterConsent();
      return { device_id: SIM_DEVICE_ID, accepted: true, state: "connecting", reason: null };
    },
    async get_privacy_summary() {
      await lat();
      const records = deleted ? 0 : history.reduce((a, h) => a + h.session.coverage.windows.observed * 2, 0) + (sim?.stats.windowsSent ?? 0) * 2;
      return { devices: deleted ? 0 : 1, sessions: deleted ? 0 : history.length + 1, records, oldest_record_at: deleted ? null : history[0]?.session.first_received_at ?? null, storage_bytes: 374736 + records * 412, encryption_at_rest: "application_encrypted", retention: { records_days: retentionDays, logs_days: 14 }, consents: Object.values(consents).map((c) => ({ ...c })) } satisfies PrivacySummary;
    },
    async replace_retention(days) {
      await lat();
      retentionDays = days;
      return rest.get_privacy_summary();
    },
    async create_export(body) {
      await lat();
      requireConsent("export");
      const id = `exp_${Date.now().toString(36)}`;
      const job = { export_id: id, format: body.format, status: "queued" as const, records: null, sha256: null, include_synthetic: body.include_synthetic, created_at: iso(nowFn()), expires_at: null, _readyAt: Date.now() + 2600, ...(body.session_id ? { _session: body.session_id } : {}) };
      exports.set(id, job);
      return strip(job);
    },
    async get_export(id) {
      await delay(120);
      const j = exports.get(id);
      if (!j) throw new ApiError("not_found", 404, "req_exp", false);
      const t = Date.now();
      if (t >= j._readyAt && j.status !== "ready") Object.assign(j, { status: "ready", records: 1840, sha256: "9c1e5b2f0a7d4e83b6f1c2d9a0e4b7f35d8c6a1e2f9b0c3d4a5e6f7081928374", expires_at: iso(nowFn() + 3600000) });
      else if (t >= j._readyAt - 1800 && j.status === "queued") j.status = "running" as never;
      return strip(j);
    },
    async download_export(id) {
      await lat();
      const j = exports.get(id);
      if (!j || j.status !== "ready") throw new ApiError("export_not_ready", 409, "req_exp", true);
      const sess = history.find((h) => h.session.session_id === j._session) ?? history[history.length - 1];
      const header = { manifest: { export_id: id, generated_at: iso(nowFn()), origin: "simulated", synthetic: true, note: "SYNTHETIC DATA: produced by the AURALIS frontend simulator. Not device measurements, not participant data.", model_identity: MODEL_IDENTITY } };
      const lines = [JSON.stringify(header)];
      if (sess) {
        lines.push(JSON.stringify({ record: "recording_session", ...sess.session }));
        lines.push(JSON.stringify({ record: "session_analytics", origin: "simulated", ...sess.analytics }));
      }
      if (j.format === "csv") {
        const rows = ["origin,session_id,observed,valid,withheld,not_ready,positive_smoothed_windows", ...(sess ? [`simulated,${sess.session.session_id},${sess.session.coverage.windows.observed},${sess.session.coverage.windows.valid},${sess.session.coverage.windows.withheld},${sess.session.coverage.windows.not_ready},${sess.analytics.positive_smoothed_windows}`] : [])];
        return new Blob(["# SYNTHETIC DATA - AURALIS simulator export, not device measurements\n" + rows.join("\n") + "\n"], { type: "text/csv" });
      }
      return new Blob([lines.join("\n") + "\n"], { type: "application/x-ndjson" });
    },
    async create_deletion_request(body) {
      await lat();
      if ([...deletions.values()].some((d) => d.status !== "completed")) throw new ApiError("deletion_in_progress", 409, "req_del", false);
      const id = `del_${Date.now().toString(36)}`;
      const d = { deletion_id: id, scope: body.scope, target_id: body.target_id, status: "accepted" as const, _doneAt: Date.now() + 2200 };
      deletions.set(id, d);
      return strip(d);
    },
    async get_deletion_request(id) {
      await delay(120);
      const d = deletions.get(id);
      if (!d) throw new ApiError("not_found", 404, "req_del", false);
      if (Date.now() >= d._doneAt && d.status !== "completed") {
        Object.assign(d, { status: "completed" });
        if (d.scope === "all_personal_data") {
          deleted = true;
          notifications.length = 0;
        }
      } else if (d.status === "accepted") d.status = "running" as never;
      return strip(d);
    },
  };

  const source: DataSource = {
    kind: "mock",
    rest,
    now: nowFn,
    realtime: {
      connect(_deviceId, onBatch) {
        streamListener = onBatch;
        startSim();
        return () => {
          streamListener = null;
          sim?.stop();
        };
      },
    },
  };

  const demo: DemoController = {
    onConsole(l) {
      consoleListener = l;
      return () => {
        if (consoleListener === l) consoleListener = null;
      };
    },
    get scenario() {
      return scenario;
    },
    seed,
    setScenario(id) {
      scenario = id;
      speedOverride = null;
      changed();
      if (streamListener) startSim();
      changed();
    },
    setSpeed(x) {
      speedOverride = x;
      sim?.setSpeed(x);
      changed();
    },
    speed: () => sim?.getSpeed() ?? speedOverride ?? scenarioMeta(scenario).defaultSpeed,
    setPaused(p) {
      sim?.setPaused(p);
      changed();
    },
    paused: () => sim?.isPaused() ?? false,
    setGatewayDown(d) {
      sim?.setGatewayDown(d);
      changed();
    },
    gatewayDown: () => sim?.isGatewayDown() ?? false,
    expireSession() {
      sim?.expireSession();
      changed();
    },
    onChange(l) {
      changeListeners.add(l);
      return () => changeListeners.delete(l);
    },
  };
  return { source, demo };
}

function strip<T extends object>(o: T): never {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(o)) if (!k.startsWith("_")) out[k] = v;
  return out as never;
}
