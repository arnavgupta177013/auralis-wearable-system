import { describe, expect, it } from "vitest";
import { CohortStore, rangeFor } from "../src/data/cohort/store";
import { DEFAULT_THRESHOLDS, SlotState } from "../src/data/cohort/model";
import { LIVE_PATIENT_ID } from "../src/data/cohort/generate";
import { bandFor } from "../src/data/cohort/instruments";

const NOW = new Date(2026, 11, 28, 18, 30).getTime();

describe("synthetic cohort", () => {
  const store = new CohortStore(NOW);

  it("has 24 fictional participants with one live participant", () => {
    expect(store.patients).toHaveLength(24);
    expect(store.patients.filter((p) => p.live).map((p) => p.id)).toEqual([LIVE_PATIENT_ID]);
  });

  it("is deterministic for the same clock", () => {
    const a = new CohortStore(NOW).get("AUR-002");
    const b = new CohortStore(NOW).get("AUR-002");
    expect(Array.from(a.hr.slice(80_00, 80_50))).toEqual(Array.from(b.hr.slice(80_00, 80_50)));
    expect(a.episodes.map((e) => e.id)).toEqual(b.episodes.map((e) => e.id));
  });

  it("produces physiologically plausible values and never values for gaps", () => {
    const t0 = performance.now();
    let bad = 0;
    let checked = 0;
    for (const p of store.patients) {
      const d = store.get(p.id);
      for (let i = 0; i < d.state.length; i++) {
        const hr = d.hr[i]!;
        if (d.state[i] === SlotState.valid) {
          checked++;
          if (!(hr > 40 && hr < 180 && d.hrv[i]! > 5 && d.eda[i]! > 0)) bad++;
        } else if (!Number.isNaN(hr)) bad++;
      }
    }
    expect(bad).toBe(0);
    expect(checked).toBeGreaterThan(100_000);
    // generating the whole cohort must stay fast enough for a page load
    expect(performance.now() - t0).toBeLessThan(1500);
  });

  it("daily summaries agree with the 5-minute series", () => {
    const d = store.get("AUR-001");
    const day = d.days.slice(0, -1).reverse().find((x) => x.validMinutes > 120)!;
    expect(day).toBeDefined();
    const pts = store.series("AUR-001", "hr", day.start, day.start + 86400_000, 5).filter((x) => x.mean !== null);
    expect(pts.length * 5).toBe(day.validMinutes);
    const mean = pts.reduce((a, x) => a + x.mean!, 0) / pts.length;
    expect(Math.abs(mean - day.hr!.mean)).toBeLessThan(0.01);
  });

  it("fires every kind of alert somewhere in the cohort", () => {
    const kinds = new Set(store.allAlerts().map((a) => a.kind));
    for (const k of ["pattern", "physiological_change", "disconnection", "missing_data", "questionnaire"]) expect(kinds.has(k as never), k).toBe(true);
  });

  it("does not establish a baseline for a participant enrolled under a week ago", () => {
    expect(store.get("AUR-013").baseline.established).toBe(false);
    expect(store.status("AUR-013")).toBe("baseline_pending");
  });

  it("recomputes alerts when a participant's thresholds change", () => {
    const s = new CohortStore(NOW);
    const before = s.alerts("AUR-009").filter((a) => a.kind === "pattern").length;
    s.setThresholds("AUR-009", { ...DEFAULT_THRESHOLDS, episodesPerDay: 6 });
    const after = s.alerts("AUR-009").filter((a) => a.kind === "pattern").length;
    expect(after).toBeLessThan(before);
  });

  it("shares reviews and check-ins across views through one store", () => {
    const s = new CohortStore(NOW);
    const a = s.alerts("AUR-003").find((x) => x.status === "new")!;
    s.review([a.id], "acknowledged", "Dr. Meera Iyer", "Called participant");
    expect(s.allAlerts().find((x) => x.id === a.id)!.status).toBe("acknowledged");
    s.addSymptom({ patientId: LIVE_PATIENT_ID, feeling: 2, symptoms: ["Racing heart"], intensity: 6, note: "" });
    expect(s.symptoms(LIVE_PATIENT_ID)[0]!.symptoms).toEqual(["Racing heart"]);
  });

  it("raises a questionnaire alert when a new GAD-7 crosses 10", () => {
    const s = new CohortStore(NOW);
    s.addQuestionnaire({ patientId: "AUR-006", instrument: "GAD-7", score: 16, items: [3, 3, 2, 2, 2, 2, 2], administeredBy: "self" });
    expect(s.alerts("AUR-006").some((a) => a.kind === "questionnaire" && a.title.includes("16"))).toBe(true);
  });

  it("buckets long ranges without inventing data", () => {
    const r = rangeFor("90d", NOW);
    const pts = store.series("AUR-004", "eda", r.from, r.to, 360);
    expect(pts.some((p) => p.mean === null)).toBe(true);
    expect(pts.every((p) => p.mean === null || p.mean > 0)).toBe(true);
  });
});

describe("questionnaire bands", () => {
  it("uses the published GAD-7 cut points 5, 10, 15", () => {
    expect(bandFor("GAD-7", 4).label).toBe("Minimal");
    expect(bandFor("GAD-7", 5).label).toBe("Mild");
    expect(bandFor("GAD-7", 10).label).toBe("Moderate");
    expect(bandFor("GAD-7", 15).label).toBe("Severe");
  });
});
