/**
 * Synthetic monitoring cohort: types shared by the patient and clinician interfaces.
 *
 * Everything here is generated (see generate.ts). Participants are fictional. HRV is not
 * measured by the P4 firmware; it is a simulated preview metric and is always labelled so.
 * "Patterns" are Model D smoothed detections resembling a laboratory stressor response,
 * never a diagnosis.
 */
export type Metric = "hr" | "hrv" | "eda";

export const SLOT_MIN = 5;
export const SLOTS_PER_DAY = (24 * 60) / SLOT_MIN; // 288
export const HISTORY_DAYS = 90;

/** Per-slot state. 0 valid, 1 withheld (quality), 2 not worn, 3 no link (worn, not received), 4 future. */
export const SlotState = { valid: 0, withheld: 1, notWorn: 2, noLink: 3, future: 4 } as const;
export type SlotStateValue = (typeof SlotState)[keyof typeof SlotState];

export interface Stat {
  mean: number;
  sd: number;
}

export interface Baseline {
  hr: Stat;
  hrv: Stat;
  eda: Stat;
  restingHr: number;
  /** Dates (inclusive) of the window the baseline was computed from. */
  from: string;
  to: string;
  /** False while the participant has fewer than 7 days of data. */
  established: boolean;
}

export interface Patient {
  id: string; // AUR-007
  name: string; // fictional
  initials: string;
  age: number;
  sex: "Female" | "Male";
  enrolledAt: string; // ISO date
  program: string;
  clinician: string;
  deviceId: string;
  /** True for the participant whose wearable is the app's live simulator stream. */
  live: boolean;
  profile: {
    hr: number;
    hrv: number;
    eda: number;
    episodeRate: number; // expected pattern episodes per worn day
    wearStart: number; // hour of day
    wearHours: number;
    adherence: number; // probability a given day is worn
    linkReliability: number; // probability a worn slot reaches the gateway
    trend: number; // -1..1, drift of episodes / GAD-7 over the 90 days
    offlineHours: number; // hours since last sync, for currently offline devices
    instruments: ("GAD-7" | "BAI" | "HAM-A")[];
  };
}

export interface DaySummary {
  date: string; // YYYY-MM-DD (local)
  start: number; // ms, local midnight
  wornMinutes: number;
  validMinutes: number;
  missingMinutes: number; // worn but not received
  hr: { mean: number; min: number; max: number; resting: number } | null;
  hrv: { mean: number; min: number; max: number } | null;
  eda: { mean: number; min: number; max: number } | null;
  episodes: number;
  patternMinutes: number;
  partial: boolean; // today
}

export interface Episode {
  id: string;
  patientId: string;
  start: number;
  end: number;
  durationMin: number;
  peakHr: number;
  meanHr: number;
  hrDelta: number; // mean HR during episode minus baseline mean
  edaRise: number; // µS above the 30 min before
  hrvChange: number; // ms vs 30 min before (simulated metric)
}

export type Feeling = 1 | 2 | 3 | 4 | 5;
export interface SymptomReport {
  id: string;
  patientId: string;
  at: number;
  feeling: Feeling; // 1 very low .. 5 very good
  symptoms: string[];
  intensity: number; // 0..10
  note: string;
  source: "patient";
}

export type Instrument = "GAD-7" | "BAI" | "HAM-A";
export interface QuestionnaireResult {
  id: string;
  patientId: string;
  instrument: Instrument;
  at: number;
  score: number;
  items: number[] | null; // item responses where the instrument allows reproduction (GAD-7)
  administeredBy: "self" | "clinician";
}

export interface SyncEvent {
  at: number;
  kind: "sync" | "disconnect" | "reconnect" | "calibration";
  detail: string;
}

export type AlertKind = "pattern" | "physiological_change" | "disconnection" | "missing_data" | "questionnaire";
export type AlertStatus = "new" | "acknowledged" | "resolved";
export interface Alert {
  id: string;
  patientId: string;
  kind: AlertKind;
  severity: "attention" | "info";
  at: number;
  title: string;
  detail: string;
  metric: Metric | null;
  /** Context window for the alert's chart. */
  window: { from: number; to: number };
  status: AlertStatus;
  reviewedBy: string | null;
  reviewedAt: number | null;
  note: string;
}

export interface Thresholds {
  restingHrRiseBpm: number; // 7-day resting HR above baseline resting HR
  hrvDropPct: number; // 7-day HRV below baseline mean (simulated metric)
  episodesPerDay: number;
  offlineHours: number;
  minWearHours: number;
  gad7Rise: number;
}

export const DEFAULT_THRESHOLDS: Thresholds = { restingHrRiseBpm: 6, hrvDropPct: 20, episodesPerDay: 3, offlineHours: 6, minWearHours: 3, gad7Rise: 5 };

export interface ClinicianNote {
  id: string;
  patientId: string;
  at: number;
  author: string;
  text: string;
}

export const METRICS: Record<Metric, { label: string; short: string; unit: string; digits: number; color: string; soft: string; simulated: boolean; plain: string }> = {
  hr: { label: "Heart rate", short: "HR", unit: "bpm", digits: 0, color: "var(--m-hr)", soft: "var(--m-hr-soft)", simulated: false, plain: "How fast your heart is beating, averaged over each 5 minutes." },
  hrv: { label: "Heart-rate variability", short: "HRV", unit: "ms", digits: 0, color: "var(--m-hrv)", soft: "var(--m-hrv-soft)", simulated: true, plain: "Beat-to-beat variation (RMSSD). Simulated: the P4 firmware does not measure HRV." },
  eda: { label: "Skin conductance", short: "EDA", unit: "µS", digits: 2, color: "var(--m-eda)", soft: "var(--m-eda-soft)", simulated: false, plain: "Wrist electrodermal activity, which rises with sweat-gland activity." },
};
