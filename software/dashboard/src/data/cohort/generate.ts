/**
 * Deterministic synthetic cohort generator.
 *
 * Given (seed, today) it always produces the same 24 fictional participants with 90 days of
 * 5-minute HR, HRV and EDA, wear and link gaps, pattern episodes, symptom reports,
 * questionnaire results and sync events. Curves are synthetic, not derived from WESAD or any
 * person. Values are shaped to be physiologically plausible so the dashboards can be judged.
 */
import { HISTORY_DAYS, SLOTS_PER_DAY, SLOT_MIN, SlotState, type Baseline, type DaySummary, type Episode, type Instrument, type Patient, type QuestionnaireResult, type SymptomReport, type SyncEvent } from "./model";

const MIN = 60_000;
const SLOT_MS = SLOT_MIN * MIN;

export function rng(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

export function localDay(ms: number): number {
  const d = new Date(ms);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}
export function addDays(dayStart: number, n: number): number {
  const d = new Date(dayStart);
  d.setDate(d.getDate() + n);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}
export function isoDate(ms: number): string {
  const d = new Date(ms);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/* ------------------------------- participants ------------------------------- */

type Spec = [id: string, name: string, age: number, sex: "Female" | "Male", enrolledDaysAgo: number, clinician: 0 | 1, p: Partial<Patient["profile"]> & { physio?: "rest_hr_rise" | "hrv_drop" }];

const SPECS: Spec[] = [
  ["AUR-001", "Rohit Menon", 34, "Male", 120, 0, { episodeRate: 0.8 }],
  ["AUR-002", "Kavya Nair", 27, "Female", 110, 0, { episodeRate: 1.6, trend: 0.9, instruments: ["GAD-7", "BAI"] }],
  ["AUR-003", "Arjun Shetty", 45, "Male", 130, 1, { episodeRate: 0.9, offlineHours: 9 }],
  ["AUR-004", "Divya Krishnan", 31, "Female", 100, 0, { episodeRate: 1.0, adherence: 0.55, linkReliability: 0.9 }],
  ["AUR-005", "Farhan Qureshi", 52, "Male", 140, 1, { episodeRate: 0.7, physio: "rest_hr_rise", instruments: ["GAD-7", "HAM-A"] }],
  ["AUR-006", "Sneha Kulkarni", 24, "Female", 95, 0, { episodeRate: 0.4 }],
  ["AUR-007", "Ananya Rao", 23, "Female", 92, 0, { episodeRate: 1.2, trend: 0.2, adherence: 0.97, instruments: ["GAD-7", "BAI", "HAM-A"] }],
  ["AUR-008", "Vikram Joshi", 39, "Male", 125, 1, { episodeRate: 1.5, trend: -0.8 }],
  ["AUR-009", "Meghana Reddy", 29, "Female", 105, 0, { episodeRate: 2.6, trend: 0.3, instruments: ["GAD-7", "HAM-A"] }],
  ["AUR-010", "Rahul Deshpande", 41, "Male", 135, 1, { episodeRate: 0.6 }],
  ["AUR-011", "Ishita Banerjee", 36, "Female", 115, 0, { episodeRate: 1.1, offlineHours: 31 }],
  ["AUR-012", "Karthik Iyengar", 58, "Male", 140, 1, { episodeRate: 0.9, physio: "hrv_drop", instruments: ["GAD-7", "HAM-A"] }],
  ["AUR-013", "Nikhil Bhat", 26, "Male", 6, 0, { episodeRate: 1.0 }],
  ["AUR-014", "Lakshmi Pillai", 61, "Female", 150, 1, { episodeRate: 0.5 }],
  ["AUR-015", "Aditya Kamath", 33, "Male", 98, 0, { episodeRate: 1.3 }],
  ["AUR-016", "Riya Sengupta", 22, "Female", 90, 0, { episodeRate: 1.8, trend: 0.7, instruments: ["GAD-7", "BAI"] }],
  ["AUR-017", "Suresh Gowda", 49, "Male", 128, 1, { episodeRate: 0.6 }],
  ["AUR-018", "Tanvi Mehta", 30, "Female", 102, 0, { episodeRate: 1.0, linkReliability: 0.93 }],
  ["AUR-019", "Imran Siddiqui", 44, "Male", 118, 1, { episodeRate: 0.7 }],
  ["AUR-020", "Neha Agarwal", 28, "Female", 108, 0, { episodeRate: 1.4, instruments: ["GAD-7", "HAM-A"] }],
  ["AUR-021", "Prakash Murthy", 55, "Male", 132, 1, { episodeRate: 0.5 }],
  ["AUR-022", "Shruti Patil", 35, "Female", 112, 0, { episodeRate: 1.1, trend: -0.4 }],
  ["AUR-023", "Anil Varghese", 47, "Male", 127, 1, { episodeRate: 0.8 }],
  ["AUR-024", "Zoya Khan", 25, "Female", 19, 0, { episodeRate: 1.3 }],
];
const CLINICIANS = ["Dr. Meera Iyer", "Dr. Sameer Hussain"];
export const LIVE_PATIENT_ID = "AUR-007";

export interface PatientData {
  patient: Patient;
  physio: "rest_hr_rise" | "hrv_drop" | null;
  firstDay: number; // ms local midnight of index 0
  hr: Float32Array;
  hrv: Float32Array;
  eda: Float32Array;
  state: Uint8Array;
  days: DaySummary[];
  baseline: Baseline;
  episodes: Episode[];
  symptoms: SymptomReport[];
  questionnaires: QuestionnaireResult[];
  syncs: SyncEvent[];
  lastSyncAt: number;
  batteryMv: number;
  gadBase: number;
}

export function participants(now: number): Patient[] {
  return SPECS.map((s) => makePatient(s, now));
}

function makePatient([id, name, age, sex, enrolledDaysAgo, clin, p]: Spec, now: number): Patient {
  const r = rng(hash(id));
  const female = sex === "Female";
  const base = {
    hr: Math.round((female ? 71 : 67) + (r() - 0.5) * 10 + (age > 50 ? 2 : 0)),
    hrv: Math.round(clamp(62 - age * 0.55 + (r() - 0.5) * 14, 22, 70)),
    eda: Math.round((1.6 + r() * 2.2) * 100) / 100,
  };
  return {
    id,
    name,
    initials: name.split(" ").map((x) => x[0]).join(""),
    age,
    sex,
    enrolledAt: isoDate(addDays(localDay(now), -enrolledDaysAgo)),
    program: enrolledDaysAgo < 30 ? "Pilot cohort B" : "Pilot cohort A",
    clinician: CLINICIANS[clin]!,
    deviceId: `dev_${id.toLowerCase().replace("-", "")}p4unit${(hash(id) % 9000 + 1000).toString()}`,
    live: id === LIVE_PATIENT_ID,
    profile: {
      ...(id === LIVE_PATIENT_ID ? { hr: 73, hrv: 52, eda: 2.45 } : base),
      episodeRate: p.episodeRate ?? 1,
      wearStart: 7 + Math.floor(r() * 4) * 0.5,
      wearHours: 12.5 + r() * 3,
      adherence: p.adherence ?? 0.9 + r() * 0.08,
      linkReliability: p.linkReliability ?? 0.988 + r() * 0.008,
      trend: p.trend ?? (r() - 0.5) * 0.3,
      offlineHours: p.offlineHours ?? 0,
      instruments: p.instruments ?? ["GAD-7"],
    },
  };
}

/* --------------------------------- generator --------------------------------- */

const SYMPTOMS = ["Racing heart", "Palpitations", "Sweating", "Restlessness", "Muscle tension", "Short of breath", "Light-headed", "Trouble sleeping", "Headache", "Tired", "Felt fine"];
const NOTES = ["", "", "", "Presentation at work", "Long commute today", "Exam week", "After coffee", "Argument at home", "Couldn't sleep well", "Walked to the station", "Busy day", "Felt better after a walk"];

export function generatePatient(patient: Patient, now: number): PatientData {
  const spec = SPECS.find((s) => s[0] === patient.id)!;
  const physio = spec[6].physio ?? null;
  const r = rng(hash(patient.id) ^ 0x9e3779b9);
  const today = localDay(now);
  const firstDay = addDays(today, -(HISTORY_DAYS - 1));
  const enrolled = Date.parse(patient.enrolledAt + "T00:00:00");
  const n = HISTORY_DAYS * SLOTS_PER_DAY;
  const hr = new Float32Array(n).fill(NaN);
  const hrv = new Float32Array(n).fill(NaN);
  const eda = new Float32Array(n).fill(NaN);
  const state = new Uint8Array(n).fill(SlotState.notWorn);
  const P = patient.profile;
  const episodes: Episode[] = [];
  const syncs: SyncEvent[] = [];
  const offlineFrom = P.offlineHours > 0 ? now - P.offlineHours * 3600_000 : Infinity;

  let walk = 0;
  let edaWalk = 0;
  for (let d = 0; d < HISTORY_DAYS; d++) {
    const dayStart = addDays(firstDay, d);
    const isToday = d === HISTORY_DAYS - 1;
    const frac = d / (HISTORY_DAYS - 1);
    if (dayStart < enrolled) continue;
    const worn = isToday || r() < P.adherence;
    const startSlot = Math.round((P.wearStart + (r() - 0.5) * 1.5) * 12);
    const plannedEnd = Math.min(SLOTS_PER_DAY - 1, startSlot + Math.round((P.wearHours + (r() - 0.5) * 3) * 12));
    // the live participant is wearing the device right now, so today's wear runs up to the present
    const endSlot = patient.live && isToday ? SLOTS_PER_DAY - 1 : plannedEnd;
    const chargeDraw = r();
    const chargeAt = chargeDraw < 0.45 && !(patient.live && isToday) ? startSlot + Math.round((4 + r() * 5) * 12) : -1;
    const chargeLen = 10 + Math.floor(r() * 10);
    // episodes for the day
    const rate = Math.max(0, P.episodeRate * (1 + P.trend * (frac - 0.5) * 1.6));
    let nEp = 0;
    let L = Math.exp(-rate);
    let pAcc = r();
    while (pAcc > L && nEp < 6) {
      nEp++;
      pAcc *= r();
    }
    const epSlots: [number, number][] = [];
    if (worn) {
      for (let e = 0; e < nEp; e++) {
        const s0 = startSlot + 12 + Math.floor(r() * Math.max(1, endSlot - startSlot - 24));
        const len = 2 + Math.floor(r() * 8);
        if (epSlots.some(([a, b]) => s0 < b + 6 && s0 + len > a - 6)) continue;
        epSlots.push([s0, s0 + len]);
      }
    }
    // physiological drift used for the physio-change participants (last 3 weeks)
    const late = Math.max(0, (d - (HISTORY_DAYS - 22)) / 21);
    const hrDrift = physio === "rest_hr_rise" ? late * late * 11 : 0;
    const hrvDrift = physio === "hrv_drop" ? late * 0.34 : 0;

    let linkLoss = 0;
    let withheldRun = 0;
    let burst = 0;
    for (let k = 0; k < SLOTS_PER_DAY; k++) {
      const i = d * SLOTS_PER_DAY + k;
      const t = dayStart + k * SLOT_MS;
      if (t > now) {
        state[i] = SlotState.future;
        continue;
      }
      const inWear = worn && k >= startSlot && k <= endSlot && !(chargeAt > 0 && k >= chargeAt && k < chargeAt + chargeLen);
      if (!inWear) continue;
      const hour = k / 12;
      // physiology
      walk = walk * 0.92 + (r() - 0.5) * 2.2;
      edaWalk = edaWalk * 0.96 + (r() - 0.5) * 0.06;
      if (burst <= 0 && r() < 0.012) burst = 3 + Math.floor(r() * 5);
      const active = burst > 0 ? 1 : 0;
      if (burst > 0) burst--;
      let ep = 0;
      for (const [a, b] of epSlots) {
        if (k >= a - 2 && k <= b + 2) {
          const up = Math.min(1, (k - (a - 2)) / 3);
          const down = Math.min(1, (b + 2 - k) / 3);
          ep = Math.max(ep, Math.min(up, down));
        }
      }
      const circ = 5 * Math.sin(((hour - 8) / 24) * Math.PI * 2) + (hour > 12.5 && hour < 14 ? 3 : 0);
      const h = P.hr + hrDrift + circ + walk + active * (11 + r() * 7) + ep * (17 + r() * 7) + (r() - 0.5) * 2;
      const v = clamp(P.hrv * (1 - hrvDrift) * (1 - 0.011 * (h - P.hr)) - ep * 9 + (r() - 0.5) * 6, 9, 130);
      const ed = clamp(P.eda * (0.9 + 0.12 * Math.sin((hour / 24) * Math.PI * 2 - 1)) + edaWalk + ep * (1.1 + r() * 0.7) + active * 0.25, 0.15, 25);

      // delivery
      if (linkLoss <= 0 && r() > P.linkReliability) linkLoss = 2 + Math.floor(r() * 14);
      if (withheldRun <= 0 && r() < 0.018) withheldRun = 1 + Math.floor(r() * 4);
      if (t >= offlineFrom) {
        state[i] = SlotState.noLink;
      } else if (linkLoss > 0) {
        linkLoss--;
        state[i] = SlotState.noLink;
      } else if (withheldRun > 0 || active) {
        const inRun = withheldRun > 0;
        if (inRun) withheldRun--;
        // movement degrades the optical signal: most active slots are withheld
        state[i] = inRun || (active && r() < 0.6) ? SlotState.withheld : SlotState.valid;
      } else {
        state[i] = SlotState.valid;
      }
      if (state[i] === SlotState.valid) {
        hr[i] = Math.round(h * 10) / 10;
        hrv[i] = Math.round(v * 10) / 10;
        eda[i] = Math.round(ed * 1000) / 1000;
      }
    }
    // episodes are recorded only where they were observed
    for (const [a, b] of epSlots) {
      const s = d * SLOTS_PER_DAY + a;
      const e = d * SLOTS_PER_DAY + b;
      let seen = 0;
      for (let i = s; i <= e; i++) if (state[i] === SlotState.valid) seen++;
      if (seen < (b - a + 1) * 0.6) continue;
      episodes.push({ id: `${patient.id}-ep-${isoDate(dayStart)}-${a}`, patientId: patient.id, start: dayStart + a * SLOT_MS, end: dayStart + (b + 1) * SLOT_MS, durationMin: (b - a + 1) * SLOT_MIN, peakHr: 0, meanHr: 0, hrDelta: 0, edaRise: 0, hrvChange: 0 });
    }
    if (worn) syncs.push({ at: dayStart + (startSlot + 1) * SLOT_MS, kind: "calibration", detail: "Calibration accepted on the wearable" });
  }

  episodes.sort((a, b) => a.start - b.start);
  const days = summarize(firstDay, hr, hrv, eda, state, episodes, now);
  const baseline = computeBaseline(firstDay, hr, hrv, eda, state, enrolled, days);
  for (const ep of episodes) fillEpisode(ep, firstDay, hr, hrv, eda, baseline);

  // sync and link events (last 21 days, runs of missing data > 30 min)
  const from21 = Math.max(0, (HISTORY_DAYS - 21) * SLOTS_PER_DAY);
  let runStart = -1;
  for (let i = from21; i < n; i++) {
    if (state[i] === SlotState.noLink) {
      if (runStart < 0) runStart = i;
    } else if (runStart >= 0) {
      if (i - runStart >= 6) {
        syncs.push({ at: firstDay + runStart * SLOT_MS, kind: "disconnect", detail: "Wearable link lost" });
        if (state[i] !== SlotState.future) syncs.push({ at: firstDay + i * SLOT_MS, kind: "reconnect", detail: `Link restored after ${fmtDur((i - runStart) * SLOT_MIN)}; that period was not recovered` });
      }
      runStart = -1;
    }
  }
  if (runStart >= 0 && n - runStart >= 6) syncs.push({ at: firstDay + runStart * SLOT_MS, kind: "disconnect", detail: "Wearable link lost; not reconnected" });
  syncs.sort((a, b) => a.at - b.at);

  const lastSyncAt = P.offlineHours > 0 ? offlineFrom : patient.live ? now : now - Math.round((2 + r() * 20) * MIN);
  const gadBase = clamp(2.5 + P.episodeRate * 3 + (r() - 0.5) * 3, 1, 15);

  return {
    patient,
    physio,
    firstDay,
    hr,
    hrv,
    eda,
    state,
    days,
    baseline,
    episodes,
    symptoms: genSymptoms(patient, episodes, days, r, now),
    questionnaires: genQuestionnaires(patient, enrolled, gadBase, r, now),
    syncs,
    lastSyncAt,
    batteryMv: Math.round(3700 + r() * 380 - (P.offlineHours > 20 ? 260 : 0)),
    gadBase,
  };
}

function summarize(firstDay: number, hr: Float32Array, hrv: Float32Array, eda: Float32Array, state: Uint8Array, episodes: Episode[], now: number): DaySummary[] {
  const out: DaySummary[] = [];
  for (let d = 0; d < HISTORY_DAYS; d++) {
    const start = addDays(firstDay, d);
    let worn = 0,
      valid = 0,
      missing = 0;
    const hs: number[] = [];
    const vs: number[] = [];
    const es: number[] = [];
    for (let k = 0; k < SLOTS_PER_DAY; k++) {
      const i = d * SLOTS_PER_DAY + k;
      const s = state[i]!;
      if (s === SlotState.notWorn || s === SlotState.future) continue;
      worn++;
      if (s === SlotState.noLink) missing++;
      if (s === SlotState.valid) {
        valid++;
        hs.push(hr[i]!);
        vs.push(hrv[i]!);
        es.push(eda[i]!);
      }
    }
    const eps = episodes.filter((e) => e.start >= start && e.start < start + 86400_000);
    const stats = (a: number[]) => (a.length ? { mean: a.reduce((x, y) => x + y, 0) / a.length, min: Math.min(...a), max: Math.max(...a) } : null);
    const hrS = stats(hs);
    out.push({
      date: isoDate(start),
      start,
      wornMinutes: worn * SLOT_MIN,
      validMinutes: valid * SLOT_MIN,
      missingMinutes: missing * SLOT_MIN,
      hr: hrS ? { ...hrS, resting: percentile(hs, 0.1) } : null,
      hrv: stats(vs),
      eda: stats(es),
      episodes: eps.length,
      patternMinutes: eps.reduce((a, e) => a + e.durationMin, 0),
      partial: start + 86400_000 > now,
    });
  }
  return out;
}

function fmtDur(min: number): string {
  if (min < 60) return `${min} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `${h} h ${m} min` : `${h} h`;
}

export function percentile(a: number[], p: number): number {
  if (!a.length) return NaN;
  const s = [...a].sort((x, y) => x - y);
  return s[Math.min(s.length - 1, Math.floor(p * s.length))]!;
}

function computeBaseline(firstDay: number, hr: Float32Array, hrv: Float32Array, eda: Float32Array, state: Uint8Array, enrolled: number, days: DaySummary[]): Baseline {
  const startIdx = Math.max(0, days.findIndex((d) => d.start >= enrolled && d.validMinutes > 0));
  const used = days.slice(startIdx, startIdx + 14).filter((d) => d.validMinutes > 0 && !d.partial);
  const hs: number[] = [];
  const vs: number[] = [];
  const es: number[] = [];
  for (const d of used) {
    const di = Math.round((d.start - firstDay) / 86400_000);
    for (let k = 0; k < SLOTS_PER_DAY; k++) {
      const i = di * SLOTS_PER_DAY + k;
      if (state[i] === SlotState.valid) {
        hs.push(hr[i]!);
        vs.push(hrv[i]!);
        es.push(eda[i]!);
      }
    }
  }
  const st = (a: number[]) => {
    if (!a.length) return { mean: NaN, sd: NaN };
    const m = a.reduce((x, y) => x + y, 0) / a.length;
    return { mean: m, sd: Math.sqrt(a.reduce((x, y) => x + (y - m) ** 2, 0) / a.length) };
  };
  return {
    hr: st(hs),
    hrv: st(vs),
    eda: st(es),
    restingHr: percentile(hs, 0.1),
    from: used[0]?.date ?? "",
    to: used[used.length - 1]?.date ?? "",
    established: used.length >= 7,
  };
}

function fillEpisode(ep: Episode, firstDay: number, hr: Float32Array, hrv: Float32Array, eda: Float32Array, b: Baseline) {
  const i0 = Math.round((ep.start - firstDay) / SLOT_MS);
  const i1 = Math.round((ep.end - firstDay) / SLOT_MS);
  const val = (arr: Float32Array, a: number, z: number) => {
    const xs: number[] = [];
    for (let i = Math.max(0, a); i < z; i++) if (Number.isFinite(arr[i]!)) xs.push(arr[i]!);
    return xs;
  };
  const hIn = val(hr, i0, i1);
  const mean = (a: number[]) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : NaN);
  ep.peakHr = Math.round(Math.max(...hIn));
  ep.meanHr = Math.round(mean(hIn));
  ep.hrDelta = Math.round(mean(hIn) - b.hr.mean);
  const ePre = mean(val(eda, i0 - 6, i0));
  const eIn = Math.max(...val(eda, i0, i1));
  ep.edaRise = Number.isFinite(ePre) ? Math.round((eIn - ePre) * 100) / 100 : Math.round((eIn - b.eda.mean) * 100) / 100;
  const vPre = mean(val(hrv, i0 - 6, i0));
  const vIn = mean(val(hrv, i0, i1));
  ep.hrvChange = Math.round((Number.isFinite(vPre) ? vIn - vPre : vIn - b.hrv.mean) * 10) / 10;
}

function genSymptoms(p: Patient, episodes: Episode[], days: DaySummary[], r: () => number, now: number): SymptomReport[] {
  const out: SymptomReport[] = [];
  const pick = (arr: string[], k: number) => {
    const a = [...arr];
    const res: string[] = [];
    while (res.length < k && a.length) res.push(a.splice(Math.floor(r() * a.length), 1)[0]!);
    return res;
  };
  for (const ep of episodes) {
    if (r() < 0.32) {
      const at = ep.end + Math.round((5 + r() * 35) * MIN);
      if (at > now) continue;
      const intensity = 3 + Math.floor(r() * 6);
      out.push({ id: `${p.id}-sym-${ep.start}`, patientId: p.id, at, feeling: (intensity > 6 ? 2 : 3) as 2 | 3, symptoms: pick(SYMPTOMS.slice(0, 9), 1 + Math.floor(r() * 3)), intensity, note: NOTES[Math.floor(r() * NOTES.length)]!, source: "patient" });
    }
  }
  for (const d of days) {
    if (d.validMinutes > 0 && r() < 0.12) {
      const at = d.start + Math.round((19 + r() * 3) * 3600_000);
      if (at > now) continue;
      const good = r() < 0.6;
      out.push({ id: `${p.id}-sym-d-${d.date}`, patientId: p.id, at, feeling: (good ? 4 + Math.floor(r() * 2) : 3) as 3 | 4 | 5, symptoms: good ? ["Felt fine"] : pick(SYMPTOMS.slice(7, 10), 1), intensity: good ? 0 : 2 + Math.floor(r() * 3), note: good ? "" : NOTES[Math.floor(r() * NOTES.length)]!, source: "patient" });
    }
  }
  return out.sort((a, b) => a.at - b.at);
}

function genQuestionnaires(p: Patient, enrolled: number, gadBase: number, r: () => number, now: number): QuestionnaireResult[] {
  const out: QuestionnaireResult[] = [];
  const span = HISTORY_DAYS * 86400_000;
  const start = Math.max(enrolled, now - span);
  const add = (instrument: Instrument, everyDays: number, scale: number, max: number, by: "self" | "clinician", offset: number) => {
    for (let t = start + offset * 86400_000; t <= now; t += everyDays * 86400_000) {
      const frac = (t - (now - span)) / span;
      const raw = gadBase * scale + p.profile.trend * 6 * scale * (frac - 0.3) + (r() - 0.5) * 3 * scale;
      const score = Math.round(clamp(raw, 0, max));
      const at = localDay(t) + Math.round((10 + r() * 9) * 3600_000);
      if (at > now) continue;
      out.push({ id: `${p.id}-${instrument}-${isoDate(t)}`, patientId: p.id, instrument, at, score, items: instrument === "GAD-7" ? splitItems(score, 7, r) : null, administeredBy: by });
    }
  };
  if (p.profile.instruments.includes("GAD-7")) add("GAD-7", 14, 1, 21, "self", 1);
  if (p.profile.instruments.includes("BAI")) add("BAI", 28, 2.4, 63, "self", 3);
  if (p.profile.instruments.includes("HAM-A")) add("HAM-A", 28, 1.9, 56, "clinician", 8);
  return out.sort((a, b) => a.at - b.at);
}

function splitItems(score: number, nItems: number, r: () => number): number[] {
  const items = new Array(nItems).fill(0) as number[];
  let left = score;
  let guard = 0;
  while (left > 0 && guard++ < 200) {
    const i = Math.floor(r() * nItems);
    if (items[i]! < 3) {
      items[i]!++;
      left--;
    }
  }
  return items;
}
