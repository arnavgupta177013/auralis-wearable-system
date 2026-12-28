import type { CohortStore, Range } from "../../data/cohort/store";
import type { Marker } from "../../components/charts/TimeSeries";

/** Everything worth marking on a participant's time axis within a range. */
export function markersFor(store: CohortStore, pid: string, r: Range, opts: { alerts?: boolean } = {}): Marker[] {
  const pd = store.get(pid);
  const inR = (t: number) => t >= r.from && t <= r.to;
  const out: Marker[] = [];
  for (const e of pd.episodes) if (e.end >= r.from && e.start <= r.to) out.push({ t: e.start, end: e.end, kind: "episode", label: `Pattern episode, ${e.durationMin} min, peak ${e.peakHr} bpm` });
  for (const s of store.symptoms(pid)) if (inR(s.at)) out.push({ t: s.at, kind: "symptom", label: `Check-in: ${s.symptoms.join(", ")}${s.intensity ? ` (${s.intensity}/10)` : ""}` });
  for (const q of store.questionnaires(pid)) if (inR(q.at)) out.push({ t: q.at, kind: "questionnaire", label: `${q.instrument} score ${q.score}` });
  let open: number | null = null;
  for (const ev of pd.syncs) {
    if (ev.kind === "disconnect") open = ev.at;
    if (ev.kind === "reconnect" && open !== null) {
      if (ev.at >= r.from && open <= r.to) out.push({ t: open, end: ev.at, kind: "disconnect", label: "Link lost" });
      open = null;
    }
  }
  if (open !== null && open <= r.to) out.push({ t: open, end: Math.min(r.to, store.now), kind: "disconnect", label: "Link lost" });
  if (opts.alerts) for (const a of store.alerts(pid)) if (inR(a.at)) out.push({ t: a.at, kind: "alert", label: a.title });
  return out.sort((a, b) => a.t - b.t);
}
