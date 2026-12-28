/**
 * Questionnaire instruments. GAD-7 items are reproduced: Pfizer released the GAD-7 without
 * copyright restriction (no permission required to reproduce or display). BAI and HAM-A item
 * wording is not reproduced; only totals are shown. Bands are the commonly used published cut
 * points and describe a score, not a diagnosis.
 */
import type { Instrument } from "./model";

export interface Band {
  from: number;
  to: number;
  label: string;
}

export const INSTRUMENTS: Record<Instrument, { name: string; full: string; max: number; by: "self" | "clinician"; bands: Band[]; note: string }> = {
  "GAD-7": {
    name: "GAD-7",
    full: "Generalized Anxiety Disorder 7-item scale",
    max: 21,
    by: "self",
    bands: [
      { from: 0, to: 4, label: "Minimal" },
      { from: 5, to: 9, label: "Mild" },
      { from: 10, to: 14, label: "Moderate" },
      { from: 15, to: 21, label: "Severe" },
    ],
    note: "Self-report over the last two weeks. A score of 10 or more is the usual cut point for further evaluation.",
  },
  BAI: {
    name: "BAI",
    full: "Beck Anxiety Inventory",
    max: 63,
    by: "self",
    bands: [
      { from: 0, to: 7, label: "Minimal" },
      { from: 8, to: 15, label: "Mild" },
      { from: 16, to: 25, label: "Moderate" },
      { from: 26, to: 63, label: "Severe" },
    ],
    note: "Self-report, 21 items. Item wording is copyrighted and not shown; totals only.",
  },
  "HAM-A": {
    name: "HAM-A",
    full: "Hamilton Anxiety Rating Scale",
    max: 56,
    by: "clinician",
    bands: [
      { from: 0, to: 17, label: "Mild" },
      { from: 18, to: 24, label: "Mild to moderate" },
      { from: 25, to: 30, label: "Moderate to severe" },
      { from: 31, to: 56, label: "Severe" },
    ],
    note: "Clinician-rated, 14 items. Entered by the care team.",
  },
};

export function bandFor(instrument: Instrument, score: number): Band {
  const bands = INSTRUMENTS[instrument].bands;
  return bands.find((b) => score >= b.from && score <= b.to) ?? bands[bands.length - 1]!;
}

export const GAD7_STEM = "Over the last 2 weeks, how often have you been bothered by the following problems?";
export const GAD7_ITEMS = [
  "Feeling nervous, anxious, or on edge",
  "Not being able to stop or control worrying",
  "Worrying too much about different things",
  "Trouble relaxing",
  "Being so restless that it is hard to sit still",
  "Becoming easily annoyed or irritable",
  "Feeling afraid, as if something awful might happen",
];
export const GAD7_OPTIONS = ["Not at all", "Several days", "More than half the days", "Nearly every day"];
