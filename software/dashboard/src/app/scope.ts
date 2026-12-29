/**
 * Which screens this build exposes.
 *
 * "full" (the default for `npm run dev` and `npm run build`): the whole application, the patient portal and the doctor
 * portal in one build, with role-based routing.
 *
 * "review" (`npm run dev:review` / `npm run build:review`, i.e. Vite mode "review") is the Phase-I review subset of
 * 30 Dec 2026: sign-in, live dashboard, device, one recording and consent. Nothing is deleted between the two; the
 * review build only leaves the other routes out.
 */
export type Scope = "review" | "full";

export const SCOPE: Scope = import.meta.env.MODE === "review" || import.meta.env.VITE_SCOPE === "review" ? "review" : "full";
export const REVIEW = SCOPE === "review";

/** Simulator scenarios that contradict the as-built P4 (no battery divider, no working vibration) are hidden in review. */
export const REVIEW_HIDDEN_SCENARIOS = new Set(["battery_decline", "alert_inhibition"]);
