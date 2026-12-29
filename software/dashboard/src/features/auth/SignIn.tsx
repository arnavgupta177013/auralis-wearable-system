import { useState } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import { useHeroStream } from "../landing/Landing";
import { liveView } from "../../domain/view";
import { Ribbon } from "../../components/Ribbon";
import { Logo } from "../../app/Shell";
import { Notice, cx } from "../../components/ui";
import { useApp, type Role } from "../../state/context";
import { ArrowRight, HeartPulse, Stethoscope } from "lucide-react";
import { REVIEW } from "../../app/scope";
import { DEMO, MODE_SWITCHABLE, leaveDemo } from "../../app/dataMode";
import { EnrolSignIn } from "./Enrol";
import { DoctorSignIn } from "./DoctorSignIn";

export function SignIn() {
  const [params] = useSearchParams();
  // Backend mode always enrols with the gateway: it has one local identity, and a role picked here grants nothing.
  // A doctor is sent to the doctor sign-in, which explains why the gateway cannot sign a doctor in yet.
  if (!DEMO && !REVIEW && (params.get("role") === "clinician" || params.get("next")?.startsWith("/clinic"))) return <DoctorSignIn />;
  return REVIEW || !DEMO ? <EnrolSignIn /> : <RoleSignIn />;
}

function RoleSignIn() {
  const { session, signIn, signedOutReason } = useApp();
  const [params] = useSearchParams();
  const [busy, setBusy] = useState<Role | null>(null);
  const [error, setError] = useState<string | null>(null);
  const next = params.get("next");
  const wanted = (params.get("role") as Role | null) ?? (next?.startsWith("/clinic") ? "clinician" : null);
  if (session) {
    const home = session.role === "clinician" ? "/clinic" : "/app";
    const ok = next && next.startsWith(home);
    return <Navigate to={ok ? next : home} replace />;
  }
  const go = async (role: Role) => {
    setBusy(role);
    setError(null);
    try {
      await signIn(role);
    } catch {
      setError("The gateway did not respond.");
    } finally {
      setBusy(null);
    }
  };
  const choices: { role: Role; title: string; who: string; body: string; icon: typeof HeartPulse }[] = [
    { role: "patient", title: "Patient app", who: "Ananya Rao, participant AUR-007 (fictional)", body: "Your day, trends against your usual range, check-ins and questionnaires, and the live wearable.", icon: HeartPulse },
    { role: "clinician", title: "Clinician dashboard", who: "Dr. Meera Iyer, Pilot cohort A (fictional)", body: "Cohort overview, patient list, individual monitoring, episode review, questionnaires, alerts and reports.", icon: Stethoscope },
  ];

  return (
    <div className="grid min-h-dvh bg-paper lg:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)]">
      <SignInVisual />
      <div className="grid place-items-center px-4 py-10">
        <main className="w-full max-w-[440px]">
          <Link to="/" aria-label="AURALIS home" className="lg:hidden">
            <Logo />
          </Link>
          <h1 className="mt-8 text-[28px] leading-tight font-semibold tracking-[-0.025em] text-ink">Choose how to sign in</h1>
          <p className="mt-2 text-[14.5px] leading-6 text-ink-2">Both views read the same synthetic data, so a check-in or an alert review in one appears in the other.</p>
          <div className="mt-6 space-y-3">
            {signedOutReason === "expired" && <Notice tone="amber" title="Your session ended">The access credential expired, so the live connection was closed. Sign in again to continue.</Notice>}
            {signedOutReason === "user" && <Notice title="Signed out">Cached data was cleared from this browser.</Notice>}
            {error && <Notice tone="red" title="Could not sign in">{error}</Notice>}
            {choices.map((c) => (
              <button
                key={c.role}
                type="button"
                disabled={busy !== null}
                onClick={() => go(c.role)}
                className={cx("group flex w-full items-start gap-4 rounded-[var(--radius-lg)] border bg-surface p-4 text-left transition-colors hover:border-ink disabled:opacity-60", wanted === c.role ? "border-ink" : "border-line")}
              >
                <span className={cx("grid size-11 shrink-0 place-items-center rounded-full", c.role === "patient" ? "bg-hr-soft text-hr" : "bg-brand-soft text-brand")}>
                  <c.icon className="size-5" aria-hidden />
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-center justify-between gap-2">
                    <span className="text-[16px] font-semibold text-ink">{busy === c.role ? "Signing in…" : c.title}</span>
                    <ArrowRight className="size-4 text-ink-3 transition-transform group-hover:translate-x-0.5" aria-hidden />
                  </span>
                  <span className="mt-0.5 block text-[12.5px] text-ink-3">{c.who}</span>
                  <span className="mt-1.5 block text-[13.5px] leading-5 text-ink-2">{c.body}</span>
                </span>
              </button>
            ))}
            <p className="pt-1 text-[12.5px] leading-5 text-ink-3">
              Demonstration on synthetic data: the people, readings and alerts are fictional and are never sent to or read from a gateway. Credentials are kept in memory only, so reloading the page signs you out.
            </p>
            {MODE_SWITCHABLE && (
              <button type="button" onClick={leaveDemo} className="text-[13px] font-medium text-teal-ink hover:underline">
                Leave the demonstration and sign in to your gateway
              </button>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}

function SignInVisual() {
  const { state, now } = useHeroStream();
  const v = liveView(state, now);
  return (
    <aside className="relative hidden overflow-hidden bg-surface-2 text-ink lg:flex lg:flex-col lg:justify-between lg:p-12">
      <div aria-hidden className="pointer-events-none absolute -top-40 -right-40 h-[520px] w-[620px] rounded-full bg-teal/20 blur-[120px]" />
      <Link to="/" aria-label="AURALIS home" className="relative">
        <Logo />
      </Link>
      <div className="relative">
        <p className="max-w-[16ch] text-[44px] leading-[1.02] font-semibold tracking-[-0.04em]">Your wearable's record, with every gap shown.</p>
        <div className="mt-10 rounded-[var(--radius-lg)] border border-line-strong bg-surface p-5">
          <div className="flex items-baseline justify-between gap-3 text-[12.5px]">
            <span className="font-medium text-amber">Synthetic demo stream</span>
            <span className="text-ink-3 tabular">{v.window ? `Window ${v.window.seq}` : "Connecting"}</span>
          </div>
          <p className={cx("mt-3 text-[24px] font-semibold tracking-[-0.03em]", v.kind === "pattern" ? "text-amber" : "text-ink")}>{v.headline}</p>
          <Ribbon windows={state.windows} slots={72} height={70} className="mt-4" label="Demo windows" />
        </div>
      </div>
      <p className="relative max-w-[52ch] text-[13px] leading-5 text-ink-3">Research prototype from DSCE, Bengaluru. Not a medical device. It does not diagnose any condition.</p>
    </aside>
  );
}
