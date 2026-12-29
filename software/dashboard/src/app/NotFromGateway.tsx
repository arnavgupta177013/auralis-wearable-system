/**
 * Backend mode only: screens whose data the gateway does not provide yet. The page keeps its place in the layout and
 * says what is missing; it never shows the synthetic cohort or simulated values instead.
 */
import { Notice, PageHeader } from "../components/ui";

const SCREENS = {
  patient_home: {
    title: "Today",
    needs: ["daily summaries derived from stored sessions (the gateway serves sessions and per-session analytics, not a daily summary)", "check-ins and questionnaires (no API)", "heart-rate variability (not measured by the as-built P4)"],
    use: "Use the live dashboard, the recording and the device page: they read the gateway.",
  },
  trends: {
    title: "Trends",
    needs: ["trend buckets per metric (the gateway's get_trends counts stress-like pattern windows per day only)", "a usual-range baseline per participant (no API)"],
    use: "Use the recording page for the stored windows of a session.",
  },
  checkins: {
    title: "Check-ins",
    needs: ["check-in and questionnaire records (no API in the gateway)"],
    use: "Nothing is stored or shown here until the gateway serves them.",
  },
  clinic: {
    title: "Doctor portal",
    needs: [
      "roles verified by the backend: today the gateway has one local identity (ADR-B11), and presentation modes grant nothing",
      "clinician accounts and clinician–patient associations",
      "a consent purpose for clinical access, given by each patient and checked on every request",
      "per-patient authorisation on device, session, analytics and export operations, with an audit record",
    ],
    use: "The doctor portal's screens are designed and shown with a synthetic cohort in the demo build. In backend mode it shows no patient data, so no clinician sees anyone's records without the backend's authorisation.",
  },
} as const;

export function NotFromGateway({ screen }: { screen: keyof typeof SCREENS }) {
  const s = SCREENS[screen];
  return (
    <div>
      <PageHeader title={s.title} lede="Not available from the gateway in this version." />
      <Notice tone="quiet" title="Waiting for backend support">
        This screen needs:
        <ul className="mt-2 list-disc space-y-1 pl-5">
          {s.needs.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
        <p className="mt-2">{s.use}</p>
      </Notice>
    </div>
  );
}
