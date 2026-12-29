import { describe, expect, it } from "vitest";
import type { UsbRawSample, UsbRawSamples } from "../src/domain/contracts";
import { currentBeat } from "../src/state/sensorBeat";

const T = Date.parse("2026-12-29T16:00:00Z");
const sample = (beat_bpm: number | null) => ({ received_at: "2026-12-29T16:00:00Z", beat_bpm }) as UsbRawSample;
const raw = (over: Partial<UsbRawSamples> = {}): UsbRawSamples => ({ enabled: true, connected: true, synthetic: false, port: "COM4", samples: [sample(72)], ...over });

describe("the live beat rate that stands in for a withheld heart rate", () => {
  it("shows only a current rate the firmware accepted", () => {
    expect(currentBeat(raw(), T + 1000)).toBe(72);
    expect(currentBeat(raw({ samples: [sample(72), sample(null)] }), T + 1000)).toBeNull();
    expect(currentBeat(raw(), T + 5000)).toBeNull();
    expect(currentBeat(raw({ connected: false }), T + 1000)).toBeNull();
    expect(currentBeat(raw({ enabled: false }), T + 1000)).toBeNull();
    expect(currentBeat(raw({ samples: [] }), T)).toBeNull();
    expect(currentBeat(undefined, T)).toBeNull();
  });
});
