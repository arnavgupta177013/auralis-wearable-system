import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { bpm, microSiemens, logit, share, millivolts, age, DASH, duration } from "../src/lib/format";
import { CALIBRATION_FLAGS, ERROR_CODES, FAULTS, INHIBITS, INTERLOCKS, WITHHELD_REASONS, describe as describeCode } from "../src/domain/codes";

describe("formatting: missing is never zero", () => {
  it("renders null, NaN and non-physical values as an em dash", () => {
    for (const v of [null, undefined, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(bpm(v)).toBe(DASH);
      expect(microSiemens(v)).toBe(DASH);
      expect(logit(v)).toBe(DASH);
      expect(share(v)).toBe(DASH);
      expect(millivolts(v)).toBe(DASH);
    }
    expect(bpm(0)).toBe(DASH);
    expect(microSiemens(-1)).toBe(DASH);
  });
  it("formats values with their contract units", () => {
    expect(bpm(111.962311)).toBe("112");
    expect(microSiemens(2.37013245)).toBe("2.37");
    expect(logit(1.36988091)).toBe("+1.37");
    expect(logit(-0.5)).toBe("−0.50");
    expect(millivolts(3874.6)).toBe("3875 mV");
    expect(duration(45000)).toBe("45 s");
    expect(duration(125000)).toBe("2 min 5 s");
  });
  it("formats ages relative to the data clock", () => {
    const now = Date.parse("2026-12-01T09:13:00Z");
    expect(age("2026-12-01T09:12:00Z", now)).toBe("1 min ago");
    expect(age(null, now)).toBe(DASH);
  });
});

describe("code text coverage", () => {
  // Bit-name tables copied from software/backend/src/auralis_backend/domain/{telemetry,device_status}.py.
  const REASONS = ["not_calibrated", "calibrating", "ppg_insufficient_data", "ppg_contact", "ppg_saturated", "ppg_discontinuity", "ppg_stale", "ppg_flat_railed", "ppg_low_quality", "hr_missing", "eda_insufficient_data", "eda_invalid_sample", "eda_flat", "eda_low", "nonfinite_feature", "ppg_rate_implausible", "ppg_clock_unlocked", "ppg_no_pulse_evidence"];
  const FAULT_NAMES = ["ppg_sensor", "eda_sensor", "ppg_needs_attention", "eda_needs_attention", "repeated_reset_latched", "signal_loss", "progress_stall", "power_interlock", "eda_excitation_fault"];
  const INHIBIT_NAMES = ["no_actuator", "diagnostic_build", "not_ready", "invalid_window", "signal_loss", "not_calibrated", "latched_fault", "no_active_alert", "pulse_gap", "power_interlock"];
  const INTERLOCK_NAMES = ["not_sensed", "usb_present", "usb_unknown", "usb_settling", "battery_unknown", "battery_low"];
  const CAL = ["sigma_invalid", "eda_flat", "eda_low", "ppg_poor", "motion", "sigma_out_of_range", "warn_sigma_outside_wesad", "warn_motion_unchecked"];
  it.each([
    ["withheld reasons (18)", REASONS, WITHHELD_REASONS],
    ["faults", FAULT_NAMES, FAULTS],
    ["inhibits", INHIBIT_NAMES, INHIBITS],
    ["interlocks", INTERLOCK_NAMES, INTERLOCKS],
    ["calibration flags", CAL, CALIBRATION_FLAGS],
  ] as const)("every %s code has text", (_n, codes, table) => {
    for (const c of codes) expect(table[c], c).toBeDefined();
  });
  it("covers every error code in the catalogue", () => {
    const cat = JSON.parse(readFileSync(resolve(__dirname, "fixtures", "error-codes.json"), "utf8")) as { codes: { code: string }[] };
    for (const { code } of cat.codes) expect(ERROR_CODES[code], code).toBeDefined();
  });
  it("shows unknown codes generically instead of hiding them", () => {
    expect(describeCode(FAULTS, "brand_new_fault").title).toContain("brand_new_fault");
  });
  it("never uses clinical or percentage wording in user-facing text", () => {
    const all = [WITHHELD_REASONS, FAULTS, INHIBITS, INTERLOCKS, CALIBRATION_FLAGS].flatMap((t) => Object.values(t)).map((t) => `${t.title} ${t.detail} ${t.action ?? ""}`.toLowerCase());
    for (const s of all) expect(s).not.toMatch(/panic attack detected|stress level|anxiety detected|\d+ ?% stress/);
  });
});
