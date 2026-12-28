import { useContext, useMemo, useSyncExternalStore } from "react";
import type { CohortStore } from "./store";
import { CohortContext } from "./context";
import { LIVE_PATIENT_ID } from "./generate";
import { useApp, useNow, useStream } from "../../state/context";
import { effectiveFreshness, latestWindow } from "../../state/stream";


/** Returns the store and re-renders whenever anything in it changes. */
export function useCohort(): CohortStore {
  const store = useContext(CohortContext);
  if (!store) throw new Error("useCohort outside CohortContext");
  useSyncExternalStore(store.subscribe, store.getVersion);
  return store;
}

export interface Latest {
  t: number | null;
  hr: number | null;
  hrv: number | null;
  eda: number | null;
  source: "live" | "history";
  fresh: boolean;
}

/**
 * Latest readings for a participant. For the live participant, HR and EDA come from the
 * wearable stream while it is fresh; HRV (not measured by P4) always comes from the simulated
 * history. Both the patient and clinician screens use this, so they always agree.
 */
export function useLatest(patientId: string): Latest {
  const cohort = useCohort();
  const now = useNow(5000);
  const { session } = useApp();
  const stream = useStream((s) => s);
  const hist = cohort.latest(patientId);
  return useMemo(() => {
    if (patientId === LIVE_PATIENT_ID && session) {
      const w = latestWindow(stream);
      const fresh = effectiveFreshness(stream, "inference", now) === "current";
      if (w && fresh) {
        const valid = w.window.inference.state === "valid";
        return { t: Date.parse(w.receivedAt), hr: valid ? w.window.features.hr_mean_bpm : null, hrv: hist?.hrv ?? null, eda: w.window.signal.eda_mean_us, source: "live", fresh: true };
      }
    }
    return { t: hist?.t ?? null, hr: hist?.hr ?? null, hrv: hist?.hrv ?? null, eda: hist?.eda ?? null, source: "history", fresh: hist ? cohort.now - hist.t < 2 * 3600_000 : false };
  }, [patientId, session, stream, now, hist, cohort.now]);
}

export { LIVE_PATIENT_ID };
