/**
 * Cohort store: generated data plus everything people change during a session
 * (alert reviews, symptom check-ins, questionnaires, notes, thresholds, episode reviews).
 * Patient and clinician screens read from this one store, so a change in one view appears
 * in the other immediately.
 */
import { computeAlerts } from "./alerts";
import { addDays, generatePatient, localDay, participants, percentile, type PatientData } from "./generate";
import { DEFAULT_THRESHOLDS, SLOTS_PER_DAY, SLOT_MIN, SlotState, type Alert, type ClinicianNote, type Metric, type Patient, type QuestionnaireResult, type SymptomReport, type Thresholds } from "./model";

const SLOT_MS = SLOT_MIN * 60_000;
const DAY = 86400_000;
const H = 3600_000;

export interface Point {
  t: number;
  mean: number | null;
  min: number | null;
  max: number | null;
  /** Dominant reason when there is no value. */
  gap: "withheld" | "not_worn" | "no_link" | null;
}

export type MonitoringStatus = "live" | "monitoring" | "recent" | "offline" | "baseline_pending";

export interface Review {
  status: Alert["status"];
  reviewedBy: string | null;
  reviewedAt: number | null;
  note: string;
}

type Listener = () => void;

export class CohortStore {
  readonly now: number;
  readonly patients: Patient[];
  private data = new Map<string, PatientData>();
  private reviews = new Map<string, Review>();
  private thresholds = new Map<string, Thresholds>();
  private addedSymptoms: SymptomReport[] = [];
  private addedQuestionnaires: QuestionnaireResult[] = [];
  private notesList: ClinicianNote[] = [];
  private episodeReviews = new Map<string, { by: string; at: number; note: string }>();
  private alertCache = new Map<string, Alert[]>();
  private listeners = new Set<Listener>();
  version = 0;

  constructor(now = Date.now()) {
    this.now = now;
    this.patients = participants(now);
  }

  subscribe = (l: Listener) => {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  };
  getVersion = () => this.version;
  private changed(pid?: string) {
    this.version++;
    if (pid) this.alertCache.delete(pid);
    else this.alertCache.clear();
    this.listeners.forEach((l) => l());
  }

  patient(id: string): Patient | undefined {
    return this.patients.find((p) => p.id === id);
  }

  get(id: string): PatientData {
    let d = this.data.get(id);
    if (!d) {
      const p = this.patient(id);
      if (!p) throw new Error(`Unknown participant ${id}`);
      d = generatePatient(p, this.now);
      this.data.set(id, d);
    }
    return d;
  }

  /* ----------------------------- derived reads ----------------------------- */

  thresholdsFor(id: string): Thresholds {
    return this.thresholds.get(id) ?? DEFAULT_THRESHOLDS;
  }

  symptoms(id: string): SymptomReport[] {
    return [...this.get(id).symptoms, ...this.addedSymptoms.filter((s) => s.patientId === id)].sort((a, b) => b.at - a.at);
  }

  questionnaires(id: string): QuestionnaireResult[] {
    return [...this.get(id).questionnaires, ...this.addedQuestionnaires.filter((q) => q.patientId === id)].sort((a, b) => a.at - b.at);
  }

  notes(id: string): ClinicianNote[] {
    return this.notesList.filter((n) => n.patientId === id).sort((a, b) => b.at - a.at);
  }

  episodeReview(epId: string) {
    return this.episodeReviews.get(epId) ?? null;
  }

  alerts(id: string): Alert[] {
    const hit = this.alertCache.get(id);
    if (hit) return hit;
    const pd = this.get(id);
    const merged = { ...pd, questionnaires: this.questionnaires(id) };
    const list = computeAlerts(merged, this.thresholdsFor(id), this.now).map((a) => ({ ...a, ...(this.reviews.get(a.id) ?? this.initialReview(a.id, a.at, a.kind)) }));
    this.alertCache.set(id, list);
    return list;
  }

  allAlerts(): Alert[] {
    return this.patients.flatMap((p) => this.alerts(p.id)).sort((a, b) => b.at - a.at);
  }

  /** Seeded review history: older alerts were reviewed by the care team, recent ones are open. */
  private initialReview(id: string, at: number, kind: Alert["kind"]): Review {
    const age = this.now - at;
    let h = 0;
    for (let i = 0; i < id.length; i++) h = (h * 31 + id.charCodeAt(i)) >>> 0;
    if (kind === "disconnection") return { status: "new", reviewedBy: null, reviewedAt: null, note: "" };
    if (kind === "physiological_change" && age > 1.5 * DAY) return { status: "acknowledged", reviewedBy: "Dr. Meera Iyer", reviewedAt: at + 5 * H, note: "Trend noted; reviewing at next check-in." };
    if (age > 4 * DAY) return { status: "resolved", reviewedBy: h % 2 ? "Dr. Meera Iyer" : "Dr. Sameer Hussain", reviewedAt: at + (2 + (h % 20)) * H, note: ["Reviewed with participant at check-in call.", "Data reviewed; no action needed.", "Discussed wear routine with participant.", "Reviewed; continue monitoring."][h % 4]! };
    if (age > 1.5 * DAY && h % 3 === 0) return { status: "acknowledged", reviewedBy: "Dr. Meera Iyer", reviewedAt: at + 3 * H, note: "" };
    return { status: "new", reviewedBy: null, reviewedAt: null, note: "" };
  }

  lastSyncAt(id: string): number {
    return this.get(id).lastSyncAt;
  }

  status(id: string): MonitoringStatus {
    const pd = this.get(id);
    if (pd.patient.live) return "live";
    if (!pd.baseline.established) return "baseline_pending";
    const contact = this.now - pd.lastSyncAt;
    if (contact > this.thresholdsFor(id).offlineHours * H) return "offline";
    const reading = this.latest(id);
    return reading && this.now - reading.t < 2 * H ? "monitoring" : "recent";
  }

  /** Most recent valid slot at or before `before`. */
  latest(id: string, before = this.now): { t: number; hr: number; hrv: number; eda: number } | null {
    const pd = this.get(id);
    const last = Math.min(pd.state.length - 1, Math.floor((before - pd.firstDay) / SLOT_MS));
    for (let i = last; i >= 0; i--) {
      if (pd.state[i] === SlotState.valid) return { t: pd.firstDay + i * SLOT_MS, hr: pd.hr[i]!, hrv: pd.hrv[i]!, eda: pd.eda[i]! };
    }
    return null;
  }

  /** Bucketed series for one metric. Buckets with no valid slot carry the dominant gap reason. */
  series(id: string, metric: Metric, from: number, to: number, bucketMin: number): Point[] {
    const pd = this.get(id);
    const arr = pd[metric];
    const per = Math.max(1, Math.round(bucketMin / SLOT_MIN));
    const i0 = Math.max(0, Math.floor((from - pd.firstDay) / SLOT_MS));
    const i1 = Math.min(pd.state.length, Math.ceil((Math.min(to, this.now) - pd.firstDay) / SLOT_MS));
    const out: Point[] = [];
    for (let b = i0; b < i1; b += per) {
      let sum = 0,
        n = 0,
        mn = Infinity,
        mx = -Infinity,
        wh = 0,
        nw = 0,
        nl = 0;
      for (let i = b; i < Math.min(i1, b + per); i++) {
        const s = pd.state[i];
        if (s === SlotState.valid) {
          const v = arr[i]!;
          sum += v;
          n++;
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        } else if (s === SlotState.withheld) wh++;
        else if (s === SlotState.noLink) nl++;
        else if (s === SlotState.notWorn) nw++;
      }
      const t = pd.firstDay + b * SLOT_MS + (per * SLOT_MS) / 2;
      // short buckets need a third of their slots valid; hour-plus buckets average whatever valid
      // readings they hold (at least two), so a long range shows the trend without bridging real gaps
      if (n > 0 && n >= (per >= 12 ? Math.min(2, per) : Math.max(1, per / 3))) out.push({ t, mean: sum / n, min: mn, max: mx, gap: null });
      else out.push({ t, mean: null, min: null, max: null, gap: nl >= wh && nl >= nw ? "no_link" : wh >= nw ? "withheld" : "not_worn" });
    }
    return out;
  }

  /** Coverage of a time range in minutes, by slot state. */
  coverage(id: string, from: number, to: number) {
    const pd = this.get(id);
    const i0 = Math.max(0, Math.floor((from - pd.firstDay) / SLOT_MS));
    const i1 = Math.min(pd.state.length, Math.ceil((Math.min(to, this.now) - pd.firstDay) / SLOT_MS));
    const c = { valid: 0, withheld: 0, notWorn: 0, noLink: 0 };
    for (let i = i0; i < i1; i++) {
      const s = pd.state[i];
      if (s === SlotState.valid) c.valid += SLOT_MIN;
      else if (s === SlotState.withheld) c.withheld += SLOT_MIN;
      else if (s === SlotState.noLink) c.noLink += SLOT_MIN;
      else if (s === SlotState.notWorn) c.notWorn += SLOT_MIN;
    }
    return c;
  }

  /** Mean of daily stats over a date range (days with data only). */
  periodStats(id: string, from: number, to: number) {
    const days = this.get(id).days.filter((d) => d.start >= localDay(from) && d.start < to);
    const withData = days.filter((d) => d.hr);
    const avg = (f: (d: (typeof days)[number]) => number) => (withData.length ? withData.reduce((a, d) => a + f(d), 0) / withData.length : null);
    return {
      days,
      daysWithData: withData.length,
      hr: avg((d) => d.hr!.mean),
      restingHr: avg((d) => d.hr!.resting),
      hrv: avg((d) => d.hrv!.mean),
      eda: avg((d) => d.eda!.mean),
      validHours: days.reduce((a, d) => a + d.validMinutes, 0) / 60,
      episodes: days.reduce((a, d) => a + d.episodes, 0),
    };
  }

  /* -------------------------------- actions -------------------------------- */

  review(ids: string[], status: Alert["status"], by: string, note = "") {
    for (const id of ids) this.reviews.set(id, { status, reviewedBy: status === "new" ? null : by, reviewedAt: status === "new" ? null : this.now + (Date.now() - this.now), note });
    this.changed();
  }

  addSymptom(r: Omit<SymptomReport, "id" | "at" | "source">) {
    this.addedSymptoms.push({ ...r, id: `sym-new-${this.addedSymptoms.length + 1}`, at: Date.now(), source: "patient" });
    this.changed(r.patientId);
  }

  addQuestionnaire(q: Omit<QuestionnaireResult, "id" | "at">) {
    this.addedQuestionnaires.push({ ...q, id: `q-new-${this.addedQuestionnaires.length + 1}`, at: Date.now() });
    this.changed(q.patientId);
  }

  addNote(patientId: string, author: string, text: string) {
    this.notesList.push({ id: `note-${this.notesList.length + 1}`, patientId, author, text, at: Date.now() });
    this.changed(patientId);
  }

  setThresholds(patientId: string, t: Thresholds) {
    this.thresholds.set(patientId, t);
    this.changed(patientId);
  }

  reviewEpisode(epId: string, patientId: string, by: string, note: string) {
    this.episodeReviews.set(epId, { by, at: Date.now(), note });
    this.changed(patientId);
  }
}

/* ------------------------------ range helpers ------------------------------ */

export type RangeKey = "24h" | "7d" | "30d" | "90d" | "custom";
export interface Range {
  key: RangeKey;
  from: number;
  to: number;
}
export function rangeFor(key: Exclude<RangeKey, "custom">, now: number): Range {
  const span = { "24h": DAY, "7d": 7 * DAY, "30d": 30 * DAY, "90d": 90 * DAY }[key];
  return { key, from: now - span, to: now };
}
export function dayRange(dayStart: number): Range {
  return { key: "custom", from: dayStart, to: addDays(dayStart, 1) };
}
/** Bucket size giving ~150–300 points for a range. */
export function bucketFor(r: Range): number {
  const h = (r.to - r.from) / H;
  if (h <= 36) return 5;
  if (h <= 3 * 24) return 30;
  if (h <= 8 * 24) return 60;
  if (h <= 32 * 24) return 120;
  return 360;
}

export { percentile, SLOTS_PER_DAY };
