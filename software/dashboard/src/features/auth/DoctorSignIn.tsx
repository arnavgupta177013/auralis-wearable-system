import { Link } from "react-router-dom";
import { ArrowRight, ShieldCheck, Stethoscope } from "lucide-react";
import { AppFooter, Logo } from "../../app/Shell";
import { Button } from "../../components/ui";
import { MODE_SWITCHABLE, enterDemo } from "../../app/dataMode";

/** What the backend must provide before a doctor can see a patient's records (see the access proposal). */
export const DOCTOR_PORTAL_NEEDS = [
  "a read-only clinical review scope, issued only through the gateway console's enrolment; today the gateway has one identity, the participant (ADR-B11)",
  "a consent purpose for clinical review, given and withdrawn by the participant and checked on every request",
  "access limited to the participant's own wearable data, with an audit record of every request",
  "for more than one patient or a doctor on another computer: an identity per patient and the security milestone (TLS, ADR-B05)",
];

/**
 * Backend mode: the doctor portal's door. The gateway cannot authenticate a doctor or decide which patients a doctor
 * may see, so nothing here signs anyone in or shows patient data. The demonstration on synthetic patients is one
 * explicit step away.
 */
export function DoctorSignIn() {
  return (
    <div className="min-h-dvh bg-paper">
      <div className="sticky top-0 z-30 flex h-9 items-center gap-3 border-b border-line bg-surface-2 px-4 text-[12.5px] sm:px-6">
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-surface px-2.5 py-0.5 font-semibold text-ink-2">
          <span className="size-1.5 rounded-full bg-current" aria-hidden />
          Local gateway
        </span>
        <p className="min-w-0 truncate text-ink-2">Doctor accounts are not part of this gateway yet, so no patient data is shown here.</p>
      </div>
      <div className="mx-auto max-w-[880px] px-4 py-8 sm:px-6 lg:py-14">
        <Link to="/" aria-label="Auralis home">
          <Logo />
        </Link>
        <h1 className="mt-10 font-serif text-[38px] leading-[1.05] tracking-[-0.015em] text-ink sm:text-[46px]">Doctor sign-in</h1>
        <p className="mt-3 max-w-[60ch] text-[15px] leading-6 text-ink-2">
          The Auralis gateway on this computer knows one person: the participant who wears the device. It cannot yet sign in a doctor or decide which patients a doctor may see, so it shows no patient records to anyone who asks for the doctor portal.
        </p>

        <div className="mt-7 grid grid-cols-[minmax(0,1fr)] gap-4 md:grid-cols-2">
          <section className="card rounded-[var(--radius-md)] p-5 sm:p-6" aria-labelledby="doc-needs">
            <h2 id="doc-needs" className="flex items-center gap-3 font-serif text-[20px] text-ink">
              <span className="grid size-8 shrink-0 place-items-center rounded-full bg-brand-soft text-brand">
                <ShieldCheck className="size-4" aria-hidden />
              </span>
              What the backend needs first
            </h2>
            <ul className="mt-4 list-disc space-y-1.5 pl-5 text-[13.5px] leading-5 text-ink-2">
              {DOCTOR_PORTAL_NEEDS.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
            <p className="mt-4 text-[12.5px] leading-5 text-ink-3">
              The smallest compatible design is written up in <span className="font-mono text-[12px]">documentation/system-architecture/doctor-portal-access-proposal.md</span>. It is a proposal awaiting approval; nothing in it is implemented.
            </p>
          </section>

          <section className="card rounded-[var(--radius-md)] p-5 sm:p-6" aria-labelledby="doc-demo">
            <h2 id="doc-demo" className="flex items-center gap-3 font-serif text-[20px] text-ink">
              <span className="grid size-8 shrink-0 place-items-center rounded-full bg-sand-soft text-sand">
                <Stethoscope className="size-4" aria-hidden />
              </span>
              See the doctor portal
            </h2>
            <p className="mt-4 text-[13.5px] leading-5 text-ink-2">
              The demonstration opens the complete doctor portal on a synthetic cohort of 24 fictional participants: overview, patient list, individual review, alerts and reports. Every screen is labelled “Simulated data”; no real patient appears.
            </p>
            {MODE_SWITCHABLE ? (
              <Button variant="primary" className="mt-4" onClick={() => enterDemo("/clinic")}>
                Open the doctor portal demonstration <ArrowRight className="size-4" aria-hidden />
              </Button>
            ) : (
              <p className="mt-4 text-[12.5px] text-ink-3">This build is fixed to the gateway, so the demonstration is not available in it.</p>
            )}
          </section>
        </div>

        <p className="mt-6 text-[13.5px] text-ink-2">
          Wearing the device yourself?{" "}
          <Link to="/sign-in" className="font-medium text-teal-ink hover:underline">
            Patient sign-in
          </Link>
        </p>
        <div className="mt-10">
          <AppFooter />
        </div>
      </div>
    </div>
  );
}
