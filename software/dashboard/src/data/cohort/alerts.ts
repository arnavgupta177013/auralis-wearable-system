/**
 * Rule-based monitoring alerts over the synthetic cohort. These are the configurable
 * notification rules a monitoring team would set; they are not clinical triage and not a
 * diagnosis. Each rule reads the same data the charts show, so an alert can always be traced.
 */
import { addDays, isoDate } from "./generate";
import type { PatientData } from "./generate";
import type { Alert, Thresholds } from "./model";

const DAY = 86400_000;
const H = 3600_000;

export function computeAlerts(pd: PatientData, t: Thresholds, now: number): Omit<Alert, "status" | "reviewedBy" | "reviewedAt" | "note">[] {
  const out: Omit<Alert, "status" | "reviewedBy" | "reviewedAt" | "note">[] = [];
  const p = pd.patient;
  const from = now - 30 * DAY;
  const days = pd.days.filter((d) => d.start >= from - DAY);
  const dayName = (ms: number) => new Date(ms).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" });

  // 1. Unusual pattern: many smoothed pattern episodes in one day
  for (const d of days) {
    if (d.episodes < t.episodesPerDay) continue;
    const eps = pd.episodes.filter((e) => e.start >= d.start && e.start < d.start + DAY);
    const trigger = eps[t.episodesPerDay - 1] ?? eps[eps.length - 1]!;
    const longest = Math.max(...eps.map((e) => e.durationMin));
    const peak = Math.max(...eps.map((e) => e.peakHr));
    out.push({
      id: `${p.id}-pattern-${d.date}`,
      patientId: p.id,
      kind: "pattern",
      severity: "attention",
      at: trigger.end,
      title: `${d.episodes} pattern episodes in one day`,
      detail: `${dayName(d.start)}: ${d.episodes} stretches where the wearable's model output resembled a laboratory stressor response (rule: ${t.episodesPerDay} or more). Longest ${longest} min, peak heart rate ${peak} bpm. Not a diagnosis.`,
      metric: "hr",
      window: { from: d.start + 6 * H, to: Math.min(now, d.start + DAY) },
    });
  }

  if (pd.baseline.established) {
    // 2. Resting heart rate rise: 7-day mean of daily resting HR vs baseline resting HR
    let above = false;
    for (let i = 0; i < pd.days.length; i++) {
      const d = pd.days[i]!;
      if (d.start < from || d.partial) continue;
      const win = pd.days.slice(Math.max(0, i - 6), i + 1).filter((x) => x.hr);
      if (win.length < 4) continue;
      const m = win.reduce((a, x) => a + x.hr!.resting, 0) / win.length;
      const rise = m - pd.baseline.restingHr;
      if (rise >= t.restingHrRiseBpm && !above) {
        above = true;
        out.push({
          id: `${p.id}-resthr-${d.date}`,
          patientId: p.id,
          kind: "physiological_change",
          severity: "attention",
          at: d.start + 23 * H,
          title: `Resting heart rate up ${rise.toFixed(0)} bpm`,
          detail: `The 7-day average of daily resting heart rate reached ${m.toFixed(0)} bpm on ${dayName(d.start)}, against a personal baseline of ${pd.baseline.restingHr.toFixed(0)} bpm (rule: ${t.restingHrRiseBpm} bpm or more above baseline).`,
          metric: "hr",
          window: { from: d.start - 13 * DAY, to: Math.min(now, d.start + DAY) },
        });
      } else if (rise < t.restingHrRiseBpm - 1) above = false;
    }
    // 3. HRV drop (simulated metric)
    let below = false;
    for (let i = 0; i < pd.days.length; i++) {
      const d = pd.days[i]!;
      if (d.start < from || d.partial) continue;
      const win = pd.days.slice(Math.max(0, i - 6), i + 1).filter((x) => x.hrv);
      if (win.length < 4) continue;
      const m = win.reduce((a, x) => a + x.hrv!.mean, 0) / win.length;
      const drop = (1 - m / pd.baseline.hrv.mean) * 100;
      if (drop >= t.hrvDropPct && !below) {
        below = true;
        out.push({
          id: `${p.id}-hrv-${d.date}`,
          patientId: p.id,
          kind: "physiological_change",
          severity: "info",
          at: d.start + 23 * H,
          title: `HRV ${drop.toFixed(0)}% below baseline (simulated)`,
          detail: `The 7-day average HRV fell to ${m.toFixed(0)} ms against a baseline of ${pd.baseline.hrv.mean.toFixed(0)} ms (rule: ${t.hrvDropPct}% or more). HRV is a simulated preview metric; the P4 firmware does not measure it.`,
          metric: "hrv",
          window: { from: d.start - 13 * DAY, to: Math.min(now, d.start + DAY) },
        });
      } else if (drop < t.hrvDropPct - 3) below = false;
    }
  }

  // 4. Missing data: two consecutive complete days below the wear minimum
  const enrolled = Date.parse(p.enrolledAt + "T00:00:00");
  for (let i = 1; i < pd.days.length; i++) {
    const a = pd.days[i - 1]!;
    const b = pd.days[i]!;
    if (b.partial || a.start < enrolled || b.start < from) continue;
    const prev = pd.days[i - 2];
    const low = (d: typeof a) => d.validMinutes < t.minWearHours * 60;
    if (low(a) && low(b) && !(prev && low(prev) && prev.start >= enrolled)) {
      out.push({
        id: `${p.id}-missing-${b.date}`,
        patientId: p.id,
        kind: "missing_data",
        severity: "info",
        at: addDays(b.start, 1) + 8 * H,
        title: "Little or no data for 2 days",
        detail: `Valid data on ${a.date} and ${b.date} was ${(a.validMinutes / 60).toFixed(1)} h and ${(b.validMinutes / 60).toFixed(1)} h (rule: under ${t.minWearHours} h on two days running). The wearable may not have been worn or charged.`,
        metric: null,
        window: { from: a.start - 5 * DAY, to: Math.min(now, addDays(b.start, 1)) },
      });
    }
  }

  // 5. Device offline now
  const offlineH = (now - pd.lastSyncAt) / H;
  if (offlineH >= t.offlineHours) {
    out.push({
      id: `${p.id}-offline-${isoDate(pd.lastSyncAt)}`,
      patientId: p.id,
      kind: "disconnection",
      severity: "attention",
      at: pd.lastSyncAt + t.offlineHours * H,
      title: `Wearable offline for ${Math.floor(offlineH)} h`,
      detail: `No data has reached the gateway since ${new Date(pd.lastSyncAt).toLocaleString(undefined, { weekday: "short", hour: "2-digit", minute: "2-digit" })} (rule: ${t.offlineHours} h). The wearable does not buffer, so this period cannot be recovered.`,
      metric: null,
      window: { from: pd.lastSyncAt - 12 * H, to: now },
    });
  }

  // 6. Questionnaire score rise
  const gad = pd.questionnaires.filter((q) => q.instrument === "GAD-7");
  for (let i = 1; i < gad.length; i++) {
    const a = gad[i - 1]!;
    const b = gad[i]!;
    if (b.at < from) continue;
    const rise = b.score - a.score;
    if (rise >= t.gad7Rise || (a.score < 10 && b.score >= 10)) {
      out.push({
        id: `${p.id}-gad-${b.id}`,
        patientId: p.id,
        kind: "questionnaire",
        severity: b.score >= 10 ? "attention" : "info",
        at: b.at,
        title: `GAD-7 rose from ${a.score} to ${b.score}`,
        detail: `Self-reported GAD-7 score changed by ${rise > 0 ? "+" : ""}${rise} since the previous questionnaire. A score of 10 or more is the usual cut point for further evaluation. Questionnaire scores are self-report, separate from wearable data.`,
        metric: null,
        window: { from: b.at - 28 * DAY, to: Math.min(now, b.at + DAY) },
      });
    }
  }
  return out.sort((x, y) => y.at - x.at);
}
