/**
 * Deterministic synthetic device + gateway.
 *
 * Produces realtime messages in the shape of software/backend/contracts/asyncapi/realtime-v1.json.
 * A run is fully defined by (scenario, seed): the same inputs give the same messages.
 * Physiological values are synthetic curves, not WESAD or participant data. The score and
 * decisions are scripted fixture values standing in for the device; the UI never computes them.
 *
 * Everything emitted carries origin "simulated".
 */
import { scenarioMeta, type ScenarioId } from "./scenarios";

export const SIM_DEVICE_ID = "dev_0000000000simp4wearable01";
export const LOGIT_THRESHOLD_OP1 = 0.0643876046; // models/stress_lr_D_w30.json, logit_threshold_op1
const STEP_MS = 5000;
const WINDOW_MS = 30000;
const STALE_LIMIT_MS = 15000;
const HEARTBEAT_EVERY = 3;

type Raw = Record<string, unknown>;
export type Emit = (batch: unknown[]) => void;

function mulberry32(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const iso = (ms: number) => new Date(ms).toISOString().replace(/\.(\d{3})Z$/, ".$1000Z");

interface Spec {
  phase: "wait_signal" | "warmup" | "calibrating" | "running";
  send: boolean;
  link: "up" | "down";
  inference: "valid" | "withheld" | "not_ready";
  reasons: string[];
  stress: number; // 0..1 scripted arousal level for synthetic curves
  quality: number; // 0..1 optical quality
  reliability: string;
  faults: string[];
  calibration: { valid: boolean; progress: number | null; warmup: number | null; state: "none" | "in_progress" | "valid" | "rejected" };
  usb: "absent" | "present";
  batteryMv: number;
  duplicate?: boolean;
  skip?: boolean;
  swap?: boolean;
  malformed?: boolean;
}

export interface SimulatorStats {
  windowsSent: number;
  expected: number;
  valid: number;
  withheld: number;
  notReady: number;
  positiveSmoothed: number;
  startedAt: number;
}

export class Simulator {
  readonly scenario: ScenarioId;
  readonly seed: number;
  private rnd: () => number;
  private emit: Emit;
  private timer: ReturnType<typeof setInterval> | null = null;
  private speed: number;
  private paused = false;
  private idleN = 0;
  private gatewayDown = false;
  private downFromW = -1;

  private clock: number; // simulated wall clock (ms)
  private deviceMs = 0; // device uptime
  private w = 0; // window index since boot
  private msgSeq = 0;
  private transportSeq = 0;
  private cursor = 1000;
  private eventN = 0;
  private bootId: string;
  private connectionId = "con_00000000000000000000sim01";
  private phases: number[];

  // device-side state for transitions
  private lastReliability = "startup";
  private lastAlert: "idle" | "active" | "inhibited" | "cooldown" = "idle";
  private lastFaults: string[] = [];
  private lastInterlock = false;
  private cooldownUntilW = -1;
  private alertHistory: boolean[] = [];
  private lastInferenceClock = 0;
  private lastStatusClock = 0;
  private freshness: { inference: "current" | "stale" | "unavailable"; status: "current" | "stale" | "unavailable" } = { inference: "unavailable", status: "unavailable" };
  private connection: string = "disconnected";
  private consentHold = false;
  private downSince = -1;
  private pendingSwap: Raw | null = null;
  private cal = { accepted: 0, rejected: 0, interrupted: 0, lastOutcome: "none" as "none" | "accepted" | "rejected" | "interrupted" };
  private health = { total: 0, valid: 0, withheld: 0, notReady: 0, alerts: 0 };
  readonly stats: SimulatorStats;
  private onNotify?: (kind: string, code: string, severity: "info" | "attention") => void;

  constructor(opts: {
    scenario: ScenarioId;
    seed: number;
    speed?: number;
    emit: Emit;
    now?: number;
    onNotify?: (kind: string, code: string, severity: "info" | "attention") => void;
  }) {
    this.scenario = opts.scenario;
    this.seed = opts.seed;
    this.rnd = mulberry32(opts.seed * 7919 + opts.scenario.length * 31);
    this.emit = opts.emit;
    this.onNotify = opts.onNotify;
    const meta = scenarioMeta(opts.scenario);
    this.speed = opts.speed ?? meta.defaultSpeed;
    const now = opts.now ?? Date.now();
    this.clock = now - meta.backfill * STEP_MS - 8000;
    this.bootId = ((opts.seed * 2654435761 + opts.scenario.length * 97 + opts.scenario.charCodeAt(0) * 7919) >>> 0).toString(16).padStart(8, "0").slice(-8);
    this.phases = [this.rnd() * 6.28, this.rnd() * 6.28, this.rnd() * 6.28, this.rnd() * 6.28];
    if (opts.scenario !== "calibration") this.cal = { accepted: 1, rejected: 0, interrupted: 0, lastOutcome: "accepted" };
    this.stats = { windowsSent: 0, expected: 0, valid: 0, withheld: 0, notReady: 0, positiveSmoothed: 0, startedAt: this.clock };
  }

  now(): number {
    return this.clock;
  }
  getSpeed(): number {
    return this.speed;
  }
  isPaused(): boolean {
    return this.paused;
  }
  isGatewayDown(): boolean {
    return this.gatewayDown;
  }

  start(): void {
    const meta = scenarioMeta(this.scenario);
    const batch: unknown[] = [];
    batch.push(this.msg({ type: "welcome", connection_id: "wsc_00000000000000000000sim01", heartbeat_s: 15, max_devices: 8, queue_limit: 256 }));
    this.connect(batch);
    for (let i = 0; i < meta.backfill && this.connection === "streaming"; i++) this.tick(batch, true);
    this.emit(batch);
    this.schedule();
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }

  setSpeed(speed: number): void {
    this.speed = Math.max(0.5, Math.min(60, speed));
    this.schedule();
  }

  setPaused(p: boolean): void {
    this.paused = p;
  }

  /** Simulates the gateway process becoming unreachable: nothing at all is delivered. */
  setGatewayDown(down: boolean): void {
    if (down && !this.gatewayDown) this.downFromW = this.w;
    if (!down && this.gatewayDown && this.downFromW >= 0 && this.w > this.downFromW) {
      const missing = this.w - this.downFromW;
      this.emit([
        this.msg({
          type: "data_gap",
          device_id: SIM_DEVICE_ID,
          change_cursor: this.nextCursor(),
          gap: {
            boot_generation: 0,
            boot_id: this.bootId,
            connection_id: this.connectionId,
            detail: "gateway was unavailable; records produced in this period were not admitted",
            detected_at: iso(this.clock),
            device_duration_ms: missing * STEP_MS,
            first_missing_seq: this.downFromW,
            interval: null,
            kind: "inference_sequence_gap",
            last_missing_seq: this.w - 1,
            record_type: "inference",
            records_missing: missing,
          },
        }),
      ]);
      this.downFromW = -1;
    }
    this.gatewayDown = down;
  }

  /** Local-storage consent withdrawn: the gateway closes the device connection and admits nothing more. */
  holdForConsent(): void {
    if (this.consentHold) return;
    const batch: unknown[] = [];
    this.setConnection(batch, "disconnected", "local storage consent withdrawn");
    this.consentHold = true;
    this.emit(batch);
  }

  /** request_connection after a new grant: the link comes back; the time in between stays a gap. */
  reconnectAfterConsent(): void {
    if (!this.consentHold) return;
    this.consentHold = false;
    const batch: unknown[] = [];
    this.connect(batch);
    this.emit(batch);
  }

  isHeldForConsent(): boolean {
    return this.consentHold;
  }

  /** Simulates the access credential expiring: the gateway closes the realtime connection (4001). */
  expireSession(): void {
    this.emit([this.msg({ type: "closing", close_code: 4001, reason: "unauthenticated" })]);
    this.stop();
  }

  private schedule(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = setInterval(() => {
      const batch: unknown[] = [];
      if (this.paused) this.idleTick(batch);
      else this.tick(batch, false);
      if (!this.gatewayDown && batch.length) this.emit(batch);
    }, STEP_MS / this.speed);
  }

  /* ------------------------------------------------------------------ */

  private msg(body: Raw): Raw {
    this.msgSeq += 1;
    return { v: 1, seq: this.msgSeq, sent_at: iso(this.clock), ...body };
  }

  private provenance(type: string, key: string, snapshot: boolean): Raw {
    this.transportSeq += 1;
    return {
      origin: "simulated",
      boot_id: this.bootId,
      boot_generation: 0,
      connection_id: this.connectionId,
      ble_session_id: 1,
      device_built_ms: this.deviceMs + 120,
      diagnostic_build: false,
      protocol_minor: 3,
      received_at: iso(this.clock),
      record_key: key,
      record_type: type,
      snapshot,
      transport_seq: this.transportSeq,
    };
  }

  private nextCursor(): string {
    this.cursor += 1;
    return `c${String(this.cursor).padStart(19, "0")}`;
  }

  private setConnection(batch: unknown[], to: string, reason: string, attempt?: number): void {
    if (to === this.connection) return;
    batch.push(this.msg({ type: "connection_state_changed", device_id: SIM_DEVICE_ID, from_state: this.connection, to_state: to, reason, ...(attempt ? { attempt } : {}) }));
    this.connection = to;
    if (to === "reconnecting" && attempt === 1) this.onNotify?.("connection", "link_lost", "attention");
    if (to === "streaming" && this.downSince >= 0) this.onNotify?.("connection", "link_restored", "info");
  }

  private connect(batch: unknown[]): void {
    this.setConnection(batch, "connecting", "gateway opened a BLE link");
    this.setConnection(batch, "compatibility_checking", "DEVICE_INFO received");
    const incompatible = this.scenario === "incompatible_device";
    batch.push(
      this.msg({
        type: "compatibility_assessed",
        device_id: SIM_DEVICE_ID,
        report: incompatible
          ? {
              assessed_at: iso(this.clock),
              boot_transition: null,
              data_origin: "simulated",
              findings: [
                { code: "retired_hardware_profile", detail: "the retired provisional Rev C profile assumed a superseded EDA topology; its EDA values are not interpretable", severity: "rejection" },
                { code: "build_identity_unknown", detail: "source digest 0x3e91a0c4 is not a known release build", severity: "warning" },
              ],
              hardware_line: "retired_rev_c_provisional",
              negotiated: false,
              physical_verification: "not_verified",
              verdict: "incompatible",
            }
          : {
              assessed_at: iso(this.clock),
              boot_transition: "first_connection",
              data_origin: "simulated",
              findings: [],
              hardware_line: "perfboard_p4_as_built",
              negotiated: false,
              physical_verification: "not_verified",
              verdict: "compatible",
            },
      }),
    );
    if (incompatible) {
      this.setConnection(batch, "incompatible", "retired_hardware_profile");
      return;
    }
    this.setConnection(batch, "compatible", "compatibility passed");
    this.setConnection(batch, "streaming", "session started");
    this.clock += 1500;
  }

  /* --------------------------- scenario script --------------------------- */

  private spec(w: number): Spec {
    const base: Spec = {
      phase: "running",
      send: true,
      link: "up",
      inference: "valid",
      reasons: [],
      stress: 0,
      quality: 0.72 + 0.12 * Math.sin(w / 9 + this.phases[0]!) + (this.rnd() - 0.5) * 0.08,
      reliability: "monitoring_ready",
      faults: [],
      calibration: { valid: true, progress: null, warmup: 1000, state: "valid" },
      usb: "absent",
      batteryMv: 3930 - w * 0.35,
    };
    const stressWave = (start: number, len: number, period: number) => {
      const p = ((w - start) % period + period) % period;
      if (p > len) return 0;
      const ramp = Math.min(1, p / 8, (len - p) / 10);
      return Math.max(0, ramp);
    };

    switch (this.scenario) {
      case "typical_session":
        base.stress = stressWave(112, 46, 220);
        break;
      case "alert_inhibition":
        base.stress = stressWave(70, 60, 180);
        base.usb = "present";
        break;
      case "calibration": {
        base.stress = 0;
        if (w < 4) return { ...base, phase: "wait_signal", inference: "not_ready", reasons: ["not_calibrated", "ppg_clock_unlocked"], reliability: "startup", calibration: { valid: false, progress: null, warmup: 0, state: "none" } };
        if (w < 16) return { ...base, phase: "warmup", inference: "not_ready", reasons: ["not_calibrated"], reliability: "warmup", calibration: { valid: false, progress: null, warmup: Math.round(((w - 4) / 12) * 1000), state: "none" } };
        if (w < 76) {
          const prog = Math.round(((w - 16) / 60) * 1000);
          return { ...base, phase: "calibrating", inference: "not_ready", reasons: ["calibrating"], reliability: "calibrating", quality: w > 50 && w < 58 ? 0.35 : base.quality, calibration: { valid: false, progress: prog, warmup: 1000, state: "in_progress" } };
        }
        if (w < 82) return { ...base, phase: "wait_signal", inference: "not_ready", reasons: ["not_calibrated"], reliability: "calibration_rejected", calibration: { valid: false, progress: null, warmup: 1000, state: "rejected" } };
        if (w < 142) {
          const prog = Math.round(((w - 82) / 60) * 1000);
          return { ...base, phase: "calibrating", inference: "not_ready", reasons: ["calibrating"], reliability: "calibrating", calibration: { valid: false, progress: prog, warmup: 1000, state: "in_progress" } };
        }
        base.stress = stressWave(190, 40, 240);
        return base;
      }
      case "signal_degradation": {
        const p = w % 70;
        if (p >= 40 && p < 62) {
          const depth = p < 46 ? 1 : p < 56 ? 2 : 1;
          const reasons = depth === 2 ? (p % 3 === 0 ? ["ppg_contact", "hr_missing"] : p % 3 === 1 ? ["eda_flat"] : ["ppg_low_quality", "hr_missing"]) : ["ppg_low_quality"];
          return { ...base, inference: "withheld", reasons, quality: depth === 2 ? 0.18 : 0.38, reliability: "degraded_signal" };
        }
        return base;
      }
      case "battery_decline": {
        const mv = 3720 - w * 2.4;
        base.batteryMv = Math.max(3380, mv);
        if (base.batteryMv < 3500) {
          base.faults = ["power_interlock"];
          base.reliability = "degraded_signal";
        }
        base.stress = stressWave(20, 30, 120);
        return base;
      }
      case "device_fault": {
        const f1 = w >= 52 && w < 58;
        const f2 = w >= 84 && w < 92;
        const latched = w >= 116;
        if (f1 || f2) return { ...base, inference: "withheld", reasons: ["ppg_stale", "hr_missing"], reliability: (f1 ? w < 55 : w < 88) ? "sensor_fault" : "recovery", faults: ["ppg_needs_attention"], quality: 0.1 };
        if (latched) return { ...base, inference: "withheld", reasons: ["ppg_stale", "hr_missing"], reliability: "latched_fault", faults: ["ppg_sensor", "repeated_reset_latched"], quality: 0 };
        return base;
      }
      case "connection_loss": {
        const p = (w - 72 + 400) % 100;
        if (w >= 72 && p < 24) return { ...base, link: "down", send: false };
        return base;
      }
      case "stale_data": {
        const p = (w - 50 + 300) % 30;
        if (w >= 50 && p < 6) return { ...base, send: false };
        return base;
      }
      case "delivery_faults": {
        if (w > 44 && w % 11 === 0) base.duplicate = true;
        if (w > 44 && w % 17 === 0) base.skip = true;
        if (w > 44 && w % 13 === 0) base.swap = true;
        base.stress = stressWave(60, 30, 150);
        return base;
      }
      case "malformed_messages":
        if (w > 40 && w % 4 === 0) base.malformed = true;
        base.stress = stressWave(60, 30, 150);
        return base;
      case "incompatible_device":
        return { ...base, send: false };
    }
    return base;
  }

  /* ------------------------------ one tick ------------------------------ */

  /** Paused stream: time passes and the gateway stays alive, but no device records arrive. */
  private idleTick(batch: unknown[]): void {
    this.clock += STEP_MS;
    this.idleN += 1;
    this.updateFreshness(batch, "inference", this.lastInferenceClock);
    this.updateFreshness(batch, "status", this.lastStatusClock);
    if (this.idleN % HEARTBEAT_EVERY === 0) batch.push(this.msg({ type: "heartbeat" }));
  }

  private tick(batch: unknown[], backfill: boolean): void {
    this.clock += STEP_MS;
    this.deviceMs += STEP_MS;
    const w = this.w;
    this.w += 1;
    if (this.scenario === "incompatible_device" || this.consentHold) {
      // refused device, or no storage consent: the gateway stays up (heartbeats) but admits nothing
      if (w % HEARTBEAT_EVERY === 0) batch.push(this.msg({ type: "heartbeat" }));
      return;
    }

    const s = this.spec(w);
    this.stats.expected += 1;

    // Link state for this tick.
    if (s.link === "down") {
      if (this.downSince < 0) this.downSince = this.clock;
      const elapsed = this.clock - this.downSince;
      const attempt = Math.min(3, 1 + Math.floor(elapsed / 40000));
      if (this.connection === "streaming") this.setConnection(batch, "reconnecting", "link supervision timeout", 1);
      else if (this.connection === "reconnecting" && elapsed % 40000 < STEP_MS && attempt > 1) {
        batch.push(this.msg({ type: "connection_state_changed", device_id: SIM_DEVICE_ID, from_state: "reconnecting", to_state: "reconnecting", reason: `retry scheduled`, attempt }));
      }
    } else if (this.connection === "reconnecting") {
      const downMs = this.clock - this.downSince;
      this.setConnection(batch, "connecting", "attempt 3 succeeded", 3);
      this.setConnection(batch, "compatibility_checking", "DEVICE_INFO received");
      this.setConnection(batch, "compatible", "same boot reconnect");
      this.setConnection(batch, "streaming", "session resumed");
      batch.push(
        this.msg({
          type: "data_gap",
          device_id: SIM_DEVICE_ID,
          change_cursor: this.nextCursor(),
          gap: {
            boot_generation: 0,
            boot_id: this.bootId,
            connection_id: this.connectionId,
            detail: "no link to the device; the device does not buffer records",
            detected_at: iso(this.clock),
            device_duration_ms: downMs,
            first_missing_seq: null,
            interval: null,
            kind: "disconnected_interval",
            last_missing_seq: null,
            record_type: null,
            records_missing: null,
          },
        }),
      );
      this.downSince = -1;
    }

    // Device-side window computation (scripted fixture values).
    const val = this.windowValues(w, s);
    if (s.link === "up" && s.send) {
      if (s.skip) {
        // the record for this window is lost in transit; the gateway reports an inference sequence gap
        batch.push(
          this.msg({
            type: "data_gap",
            device_id: SIM_DEVICE_ID,
            change_cursor: this.nextCursor(),
            gap: {
              boot_generation: 0,
              boot_id: this.bootId,
              connection_id: this.connectionId,
              detail: `inference sequence jumped over ${w}`,
              detected_at: iso(this.clock),
              device_duration_ms: STEP_MS,
              first_missing_seq: w,
              interval: null,
              kind: "inference_sequence_gap",
              last_missing_seq: w,
              record_type: "inference",
              records_missing: 1,
            },
          }),
        );
      } else {
        const m = this.inferenceMessage(w, s, val, backfill);
        if (s.swap && !this.pendingSwap) {
          this.pendingSwap = m;
        } else {
          batch.push(m);
          if (this.pendingSwap) {
            batch.push({ ...this.pendingSwap, seq: (this.msgSeq += 1) });
            this.pendingSwap = null;
          }
          if (s.duplicate) batch.push({ ...m, seq: (this.msgSeq += 1) });
        }
        this.lastInferenceClock = this.clock;
        this.stats.windowsSent += 1;
      }
      if (w % 2 === 0 || backfill === false) {
        batch.push(this.statusMessage(w, s, val, backfill));
        this.lastStatusClock = this.clock;
      }
      if (s.malformed) batch.push(...this.malformed(w));
    }

    this.transitions(batch, s, val);

    // Gateway-side freshness (backend-data-contracts.md section 6): stale 15 s after the last record.
    this.updateFreshness(batch, "inference", this.lastInferenceClock);
    this.updateFreshness(batch, "status", this.lastStatusClock);
    if (w % HEARTBEAT_EVERY === 0) batch.push(this.msg({ type: "heartbeat" }));
  }

  private updateFreshness(batch: unknown[], stream: "inference" | "status", last: number): void {
    const age = this.clock - last;
    const next = last === 0 ? "unavailable" : age > STALE_LIMIT_MS ? "stale" : "current";
    if (next !== this.freshness[stream]) {
      this.freshness[stream] = next;
      batch.push(this.msg({ type: "freshness_changed", device_id: SIM_DEVICE_ID, stream, freshness: next, last_received_at: last ? iso(last) : null }));
    }
  }

  private windowValues(w: number, s: Spec) {
    const n = () => (this.rnd() - 0.5) * 2;
    const drift = Math.sin(w / 37 + this.phases[1]!) * 4 + Math.sin(w / 11 + this.phases[2]!) * 2;
    const hr = 71 + drift + s.stress * 24 + n() * 1.6;
    const eda = 2.25 + Math.sin(w / 53 + this.phases[3]!) * 0.35 + s.stress * 1.9 + n() * 0.05;
    const scr = Math.max(0, Math.round(0.8 + s.stress * 4.2 + n() * 1.1));
    const slope = s.stress > 0 && s.stress < 1 ? 0.6 + s.stress * 1.8 + n() * 0.3 : n() * 0.25;
    const logit = -1.55 + s.stress * 3.4 + n() * 0.45;
    const valid = s.inference === "valid";
    const windowAlert = valid ? logit >= LOGIT_THRESHOLD_OP1 : false;
    this.alertHistory.push(windowAlert);
    if (this.alertHistory.length > 5) this.alertHistory.shift();
    const smoothed = valid ? this.alertHistory.filter(Boolean).length >= 4 : null;
    const hrOk = valid || !s.reasons.includes("hr_missing");
    const ppgOk = s.quality > 0.25;
    return {
      hr: hrOk && ppgOk && s.phase !== "wait_signal" ? hr : null,
      eda: s.reasons.includes("eda_flat") ? 0.01 : eda,
      edaRange: s.reasons.includes("eda_flat") ? 0.0 : 0.25 + s.stress * 0.6 + Math.abs(n()) * 0.1,
      scr: s.phase === "running" ? scr : null,
      slope: s.phase === "running" ? slope : null,
      logit: valid ? logit : null,
      windowAlert: valid ? windowAlert : null,
      smoothed,
      quality: Math.max(0, Math.min(1, s.quality)),
      beats: ppgOk && hrOk ? Math.round((hr * 30) / 60) : null,
      motion: 0.004 + Math.abs(n()) * 0.006,
      skinTemp: 32.6 + Math.sin(w / 70) * 0.4 - s.stress * 0.3,
    };
  }

  private inferenceMessage(w: number, s: Spec, v: ReturnType<Simulator["windowValues"]>, backfill: boolean): Raw {
    this.health.total += 1;
    if (s.inference === "valid") this.health.valid += 1;
    else if (s.inference === "withheld") this.health.withheld += 1;
    else this.health.notReady += 1;
    if (s.inference === "valid") this.stats.valid += 1;
    else if (s.inference === "withheld") this.stats.withheld += 1;
    else this.stats.notReady += 1;
    if (v.smoothed) this.stats.positiveSmoothed += 1;
    const windowEndLatest = this.clock;
    const flags = s.calibration.state === "rejected" ? ["motion"] : [];
    const record = {
      record: "inference_window",
      provenance: this.provenance("inference", `inf:${this.bootId}:${w}`, backfill),
      window: {
        alert: { actuator_requested: Boolean(v.smoothed) && this.scenario !== "alert_inhibition", state: v.smoothed ? "active" : s.inference === "withheld" && this.lastAlert === "active" ? "suspended_signal_loss" : "none" },
        calibration: { flags, flags_raw: flags.length ? 16 : 0, state: s.calibration.state },
        decision: { smoothed_alert: v.smoothed, window_alert: v.windowAlert },
        device_seq: w,
        features: { eda_slope_rel: v.slope, hr_mean_bpm: v.hr, scr_count_rel: v.scr },
        health: {
          alerts_raised: this.health.alerts,
          bvp_filter_resets: 0,
          cal_attempts: this.cal.accepted + this.cal.rejected,
          cal_interruptions: 0,
          cal_rejections: this.cal.rejected,
          eda_filter_resets: 0,
          eda_invalid_samples: 0,
          ppg_invalid_samples: s.inference === "withheld" ? 3 : 0,
          windows_not_ready: this.health.notReady,
          windows_total: this.health.total,
          windows_valid: this.health.valid,
          windows_withheld: this.health.withheld,
        },
        inference: { reasons: s.reasons, reasons_raw: s.reasons.reduce((a, r) => a | (1 << Math.max(0, REASON_BITS.indexOf(r))), 0), state: s.inference },
        phase: s.phase,
        score: { kind: "uncalibrated_logit", logit: v.logit, threshold: LOGIT_THRESHOLD_OP1 },
        signal: {
          eda_mean_us: v.eda,
          eda_range_us: v.edaRange,
          motion_sd_g: v.motion,
          ppg_beats: v.beats,
          ppg_quality: v.quality,
          ppg_rate_hz: v.quality > 0.05 ? 99.9987564 : null,
        },
        window_end_device_ms: this.deviceMs,
        window_index: w,
      },
      window_end: { earliest: iso(windowEndLatest - 15000), latest: iso(windowEndLatest), method: "receipt_bounded_provisional_delivery_limit" },
    };
    return this.msg({ type: "inference_window", device_id: SIM_DEVICE_ID, change_cursor: this.nextCursor(), record });
  }

  private alertState(s: Spec, v: ReturnType<Simulator["windowValues"]>, w: number) {
    // The as-built P4 has no configured actuator, so the policy can never drive a vibration.
    const inhibit: string[] = ["no_actuator"];
    if (s.usb === "present") inhibit.push("power_interlock");
    if (!s.calibration.valid) inhibit.push("not_calibrated");
    if (s.reliability === "latched_fault") inhibit.push("latched_fault");
    if (s.inference !== "valid") inhibit.push("invalid_window");
    if (s.faults.includes("power_interlock") && !inhibit.includes("power_interlock")) inhibit.push("power_interlock");
    if (!v.smoothed) inhibit.push("no_active_alert");
    const permitted = !inhibit.some((i) => i !== "no_active_alert");
    let state: "idle" | "active" | "inhibited" | "cooldown" = "idle";
    if (v.smoothed && permitted) state = "active";
    else if (v.smoothed && !permitted) state = "inhibited";
    else if (w < this.cooldownUntilW) state = "cooldown";
    return { inhibit, permitted, state };
  }

  private statusMessage(w: number, s: Spec, v: ReturnType<Simulator["windowValues"]>, backfill: boolean): Raw {
    const a = this.alertState(s, v, w);
    const interlock = s.usb === "present" ? ["usb_present"] : [];
    const status = {
      alert: {
        activations: this.health.alerts,
        actuator_commanded: a.state === "active",
        actuator_permitted: a.permitted,
        budget_exhausted: 0,
        cooldown_remaining_ms: a.state === "cooldown" ? (this.cooldownUntilW - w) * STEP_MS : null,
        dismissals: 0,
        ended: 0,
        fault_inhibitions: 0,
        fresh_valid_windows: s.inference === "valid" ? 1 : 0,
        inhibit: a.inhibit,
        inhibit_raw: a.inhibit.reduce((acc, r) => acc | (1 << Math.max(0, INHIBIT_BITS.indexOf(r))), 0),
        max_on_trips: 0,
        policy_output: Boolean(v.smoothed),
        rate_limited: 0,
        started: this.health.alerts,
        state: a.state,
      },
      build: "normal",
      calibration: {
        accepted: this.cal.accepted,
        interrupted: 0,
        invalidations: 0,
        last_invalidation: "none",
        last_outcome: this.cal.lastOutcome,
        last_rejection_flags_raw: this.cal.rejected ? 16 : 0,
        progress_permille: s.calibration.progress,
        recal_requests: 0,
        rejected: this.cal.rejected,
        valid: s.calibration.valid,
        warmup_permille: s.calibration.warmup,
      },
      diagnostic_measurements: { skin_temp_c: v.skinTemp, skin_temp_status: "uncalibrated_beta", supply_v: 3.29 },
      hardware: {
        // The as-built P4 has no working vibration output: no actuator is configured.
        actuator: { backend: "none", cap_trips: 0, configured: false, fault: "none", output_basis: "commanded_not_measured", stale_callbacks: 0 },
        board: "xiao_esp32c3_p4_as_built",
        eda: { discarded_conversions: 0, excitation: "wrist", excitation_fault: "none", finger: "not_present", selects: 0, topology: "fixed_divider", wrist_last_valid: true },
        event_button: { events: 0, stuck: false },
        hw_revision: "perfboard_p4_as_built",
        permissions: {},
        physical_verification: "not_verified",
        pin_profile: "perfboard_p4_as_built_wiring_confirmed",
        pins_confirmed: true,
        power: {
          // No battery divider on the as-built P4: never a reading (contract: battery_state "not_fitted").
          battery_mv: null,
          battery_state: "not_fitted",
          interlock,
          interlock_active: interlock.length > 0,
          interlock_epoch: 1,
          interlock_raw: interlock.reduce((acc, r) => acc | (1 << Math.max(0, INTERLOCK_BITS.indexOf(r))), 0),
          sensed: false,
          usb: s.usb,
        },
        status_led: s.reliability === "monitoring_ready" ? "ready" : s.reliability.includes("fault") ? "fault" : s.reliability === "calibrating" ? "calibration" : "degraded",
      },
      motion_quality: "unvalidated",
      reliability: {
        faults: s.faults,
        faults_raw: s.faults.reduce((acc, r) => acc | (1 << Math.max(0, FAULT_BITS.indexOf(r))), 0),
        illegal_transitions: 0,
        inference_eligible: s.reliability === "monitoring_ready" || s.reliability === "degraded_signal",
        state: s.reliability,
        state_ms: 0,
        transitions: 4,
      },
      reset: { class: "power_on", consecutive_abnormal: s.reliability === "latched_fault" ? 3 : 0, latched: s.reliability === "latched_fault", reason: "not_applicable" },
      sensors: {
        eda: { attempts: 0, comm_errors: 0, faults: 0, recoveries: 0, status: s.reasons.includes("eda_flat") ? "needs_attention" : "ok" },
        imu: { read_errors: 0, status: "present_unvalidated" },
        ppg: {
          attempts: 0,
          comm_errors: s.faults.length ? 4 : 0,
          faults: s.faults.includes("ppg_sensor") ? 3 : s.faults.length ? 1 : 0,
          recoveries: this.scenario === "device_fault" && w > 60 ? (w > 92 ? 2 : 1) : 0,
          status: s.faults.includes("ppg_sensor") ? "fault" : s.faults.includes("ppg_needs_attention") ? "recovering" : "ok",
        },
      },
      watchdog: { feeds: w * 50, max_gap_eda_ms: 260, max_gap_ppg_ms: 120, stale_limit_ms: 2500, stall_events: 0, subscribed: true, timeout_s: 8, withheld: 0 },
      window_index: w,
    };
    return this.msg({
      type: "device_status",
      device_id: SIM_DEVICE_ID,
      change_cursor: this.nextCursor(),
      record: { record: "device_status", built: { device_ms: this.deviceMs }, provenance: this.provenance("device_status", `sts:${this.bootId}:${w}`, backfill), status },
    });
  }

  private event(batch: unknown[], event: Raw): void {
    this.eventN += 1;
    batch.push(
      this.msg({
        type: "device_event",
        device_id: SIM_DEVICE_ID,
        change_cursor: this.nextCursor(),
        record: {
          record: "device_event",
          provenance: this.provenance("event", `evt:${this.bootId}:${this.eventN}`, false),
          event,
          occurred: { earliest: iso(this.clock - 5000), latest: iso(this.clock), method: "receipt_bounded_provisional_delivery_limit" },
        },
      }),
    );
  }

  private transitions(batch: unknown[], s: Spec, v: ReturnType<Simulator["windowValues"]>): void {
    if (s.link === "down") return;
    const w = this.w - 1;
    if (s.reliability !== this.lastReliability) {
      // calibration outcomes are derived from the scripted reliability path
      if (this.lastReliability === "calibrating" && s.reliability === "calibration_rejected") {
        this.cal.rejected += 1;
        this.cal.lastOutcome = "rejected";
        this.event(batch, { kind: "calibration", outcome: "rejected", flags: ["motion"] });
        this.onNotify?.("calibration", "calibration_rejected", "attention");
      }
      if (this.lastReliability === "calibrating" && s.reliability === "monitoring_ready") {
        this.cal.accepted += 1;
        this.cal.lastOutcome = "accepted";
        this.event(batch, { kind: "calibration", outcome: "accepted", flags: [] });
        this.onNotify?.("calibration", "calibration_accepted", "info");
      }
      if (s.reliability === "degraded_signal" && this.scenario === "signal_degradation") this.onNotify?.("signal_quality", "signal_degraded", "attention");
      if (s.reliability === "latched_fault") this.onNotify?.("device_health", "latched_fault", "attention");
      this.event(batch, { kind: "reliability_state", from_state: this.lastReliability, to_state: s.reliability });
      this.lastReliability = s.reliability;
    }
    const faultsKey = s.faults.join(",");
    if (faultsKey !== this.lastFaults.join(",")) {
      const raised = s.faults.filter((f) => !this.lastFaults.includes(f));
      const cleared = this.lastFaults.filter((f) => !s.faults.includes(f));
      this.event(batch, { kind: "faults", faults: s.faults, raised, cleared });
      this.lastFaults = s.faults;
    }
    const interlock = s.usb === "present" || s.batteryMv < 3500;
    if (interlock !== this.lastInterlock) {
      const reasons = [...(s.usb === "present" ? ["usb_present"] : []), ...(s.batteryMv < 3500 ? ["battery_low"] : [])];
      this.event(batch, { kind: "power_interlock", active: interlock, reasons });
      if (s.batteryMv < 3500) this.onNotify?.("device_health", "battery_low", "attention");
      this.lastInterlock = interlock;
    }
    const a = this.alertState(s, v, w);
    if (a.state !== this.lastAlert) {
      if (this.lastAlert === "active" && a.state !== "active") {
        this.cooldownUntilW = w + 12;
        const cooled = this.alertState(s, v, w);
        this.event(batch, { kind: "alert_state", from_state: "active", to_state: cooled.state === "cooldown" ? "cooldown" : cooled.state });
        this.lastAlert = cooled.state;
        return;
      }
      if (a.state === "active" || a.state === "inhibited") {
        this.health.alerts += a.state === "active" ? 1 : 0;
        this.onNotify?.("model_alert", a.state === "active" ? "wearable_signalled_pattern" : "pattern_alert_inhibited", "info");
      }
      this.event(batch, { kind: "alert_state", from_state: this.lastAlert, to_state: a.state });
      this.lastAlert = a.state;
    }
  }

  private malformed(w: number): unknown[] {
    const variants: unknown[] = [
      { v: 1, seq: (this.msgSeq += 1), sent_at: iso(this.clock), type: "inference_window", device_id: SIM_DEVICE_ID, change_cursor: null, record: { record: "inference_window", window: { score: { logit: "NaN" } } } },
      { v: 1, seq: (this.msgSeq += 1), sent_at: iso(this.clock), type: "firmware_override", device_id: SIM_DEVICE_ID, payload: "unknown message type" },
      { v: 2, seq: (this.msgSeq += 1), sent_at: iso(this.clock), type: "heartbeat" },
      { v: 1, seq: (this.msgSeq += 1), sent_at: "yesterday", type: "freshness_changed", device_id: SIM_DEVICE_ID, stream: "inference", freshness: "current", last_received_at: null },
      { v: 1, seq: (this.msgSeq += 1), sent_at: iso(this.clock), type: "connection_state_changed", device_id: SIM_DEVICE_ID, from_state: "streaming", to_state: "streaming", reason: `<img src=x onerror="alert(1)">${"x".repeat(240)}` },
      { v: 1, seq: (this.msgSeq += 1), sent_at: iso(this.clock), type: "inference_window", device_id: "dev_someoneelsesdevice000000001", change_cursor: null, record: null },
    ];
    return [variants[w % variants.length]];
  }
}

const REASON_BITS = ["not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated", "ppg_discontinuity", "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing", "eda_insufficient_data", "eda_invalid_sample", "eda_flat", "eda_low", "nonfinite_feature", "ppg_rate_implausible", "ppg_clock_unlocked", "ppg_no_pulse_evidence"];
const INHIBIT_BITS = ["no_actuator", "diagnostic_build", "not_ready", "invalid_window", "signal_loss", "not_calibrated", "latched_fault", "no_active_alert", "pulse_gap", "power_interlock"];
const INTERLOCK_BITS = ["not_sensed", "usb_present", "usb_unknown", "usb_settling", "battery_unknown", "battery_low"];
const FAULT_BITS = ["ppg_sensor", "eda_sensor", "ppg_needs_attention", "eda_needs_attention", "repeated_reset_latched", "signal_loss", "progress_stall", "power_interlock", "eda_excitation_fault"];

export { WINDOW_MS, STEP_MS };
