/**
 * Which screens this build exposes.
 *
 * "review" (the default) is the Phase-I review build of 30 Dec 2026: sign-in, live dashboard, device, one recording
 * and consent, i.e. the screens whose operations the backend serves today. Exports, notifications and settings are
 * left out because the backend does not serve them yet.
 *
 * "full" (`npm run dev:full` / `npm run build:full`, i.e. Vite mode "full") also routes the patient app, the clinician dashboard and the remaining wearable screens.
 * Nothing is deleted between the two; the review build only leaves those routes out.
 */
export type Scope = "review" | "full";

export const SCOPE: Scope = import.meta.env.MODE === "full" || import.meta.env.VITE_SCOPE === "full" ? "full" : "review";
export const REVIEW = SCOPE === "review";

/** Simulator scenarios that contradict the as-built P4 (no battery divider, no working vibration) are hidden in review. */
export const REVIEW_HIDDEN_SCENARIOS = new Set(["battery_decline", "alert_inhibition"]);
