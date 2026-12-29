import { useEffect, useId, useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";
import { Droplets, HeartPulse, KeyRound, Move, Terminal } from "lucide-react";
import { useApp, useDemo, useNow } from "../../state/context";
import { useHeroStream } from "../landing/Landing";
import { liveView } from "../../domain/view";
import { Ribbon } from "../../components/Ribbon";
import { AppFooter, Logo } from "../../app/Shell";
import { Button, Notice, cx } from "../../components/ui";
import { ApiError } from "../../data/adapter";
import type { EnrolmentCodeReceipt } from "../../domain/contracts";
import { ERROR_CODES, describe } from "../../domain/codes";
import type { ConsoleLine } from "../../data/mock/mockSource";
import { bpm, clock, microSiemens } from "../../lib/format";
import { Link } from "react-router-dom";
import { MODE_SWITCHABLE, enterDemo } from "../../app/dataMode";
import { REVIEW } from "../../app/scope";

const LABEL_RULE = /^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/;

/**
 * Sign-in as the gateway serves it (ADR-B11): this browser asks for a one-time enrolment code, the gateway prints the
 * code on its console, and the user types it here. In this build the console is simulated and shown on the page.
 */
export function EnrolSignIn() {
  const { session, signIn, signedOutReason, source, prefs } = useApp();
  const demo = useDemo();
  const [params] = useSearchParams();
  const now = useNow(1000);
  const labelId = useId();
  const codeId = useId();
  const [label, setLabel] = useState("Review laptop");
  const [admin, setAdmin] = useState(false);
  const [receipt, setReceipt] = useState<EnrolmentCodeReceipt | null>(null);
  const [code, setCode] = useState("");
  const [consoleLine, setConsoleLine] = useState<ConsoleLine | null>(null);
  const [busy, setBusy] = useState<"request" | "enrol" | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => demo?.onConsole(setConsoleLine), [demo]);

  if (session) {
    const next = params.get("next");
    return <Navigate to={next && next.startsWith("/app") ? next : REVIEW ? "/app/live" : "/app"} replace />;
  }

  const labelOk = LABEL_RULE.test(label);
  const expiresIn = receipt ? Math.max(0, Date.parse(receipt.expires_at) - now) : 0;
  const expired = receipt !== null && expiresIn === 0;

  const request = async () => {
    setBusy("request");
    setError(null);
    setCode("");
    try {
      setReceipt(await source.rest.request_enrolment_code(admin ? { label, scopes: ["read", "write", "export", "admin"] } : { label }));
    } catch (e) {
      setError(e instanceof ApiError && e.status > 0 ? `${describe(ERROR_CODES, e.code).title}: ${describe(ERROR_CODES, e.code).detail}` : "The gateway did not issue a code. Check that it is running, then try again.");
    } finally {
      setBusy(null);
    }
  };
  const enrol = async () => {
    setBusy("enrol");
    setError(null);
    try {
      await source.rest.enrol_client({ code });
      await signIn("patient", label);
    } catch (e) {
      setError(
        e instanceof ApiError && e.status === 401
          ? "That code was not accepted. It may be mistyped, used already or expired. Request a new code."
          : e instanceof ApiError && e.status > 0
            ? `${describe(ERROR_CODES, e.code).title}: ${describe(ERROR_CODES, e.code).detail}`
            : "The gateway did not respond. Try again.",
      );
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="min-h-dvh bg-paper">
      <div className="sticky top-0 z-30 flex h-9 items-center gap-3 border-b border-sand/20 bg-sand-soft px-4 text-[12.5px] sm:px-6">
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-surface px-2.5 py-0.5 font-semibold text-sand">
          <span className="size-1.5 rounded-full bg-current" aria-hidden />
          {source.kind === "mock" ? "Simulated data" : "Local gateway"}
        </span>
        <p className="min-w-0 truncate text-ink-2">{source.kind === "mock" ? "The backend cannot reach the prototype yet, so the gateway and every value in this build are simulated." : "Enrolment runs on the local gateway: its console prints the one-time code."}</p>
      </div>
      <div className="mx-auto grid max-w-[1240px] gap-8 px-4 py-8 sm:px-6 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.05fr)] lg:gap-12 lg:py-14">
        <main className="order-2 lg:order-1">
          <Logo />
          <h1 className="mt-10 font-serif text-[38px] leading-[1.05] tracking-[-0.015em] text-ink sm:text-[46px]">Sign in to your gateway</h1>
          <p className="mt-3 max-w-[48ch] text-[15px] leading-6 text-ink-2">This browser enrols with the Auralis gateway on this computer. The gateway prints a one-time code on its console; type it here to continue.</p>

          <div className="mt-7 space-y-4">
            {signedOutReason === "expired" && <Notice tone="amber" title="Your session ended">The access credential expired, so the live connection was closed. Sign in again to continue.</Notice>}
            {signedOutReason === "user" && <Notice title="Signed out">Cached data was cleared from this browser.</Notice>}
            {error && <Notice tone="red" title="Could not sign in">{error}</Notice>}

            <section className="card rounded-[var(--radius-md)] p-5 sm:p-6" aria-labelledby="enrol-step-1">
              <h2 id="enrol-step-1" className="flex items-center gap-3 font-serif text-[20px] text-ink">
                <Step n={1} done={receipt !== null && !expired} />
                Name this browser
              </h2>
              <label htmlFor={labelId} className="mt-4 block text-[13px] font-medium text-ink-2">
                Shown to the gateway operator in the list of enrolled clients
              </label>
              <input
                id={labelId}
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                maxLength={64}
                aria-invalid={!labelOk}
                aria-describedby={`${labelId}-hint`}
                className="mt-1.5 h-11 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface px-3.5 text-[15px] text-ink outline-none focus-visible:border-brand"
              />
              <p id={`${labelId}-hint`} className={cx("mt-1.5 text-[12.5px]", labelOk ? "text-ink-3" : "text-red")}>
                Letters, digits, spaces and . _ - only, starting with a letter or digit.
              </p>
              {source.kind === "http" && (
                <label className="mt-4 flex items-start gap-2.5 text-[13px] leading-5 text-ink-2">
                  <input type="checkbox" checked={admin} onChange={(e) => setAdmin(e.target.checked)} className="mt-0.5 size-4 shrink-0 accent-[var(--color-brand-deep,#2d2a52)]" />
                  <span>
                    Also let this browser administer the gateway: remove devices, revoke other browsers and change how long records are kept.
                    <span className="block text-[12px] text-ink-3">The console shows this request beside the code, so check it there before you type the code.</span>
                  </span>
                </label>
              )}
              <Button variant={receipt ? "secondary" : "primary"} className="mt-4" disabled={!labelOk || busy !== null} onClick={request}>
                {busy === "request" ? "Requesting…" : receipt ? "Request a new code" : "Request a code"}
              </Button>
            </section>

            {receipt && (
              <section className="card rounded-[var(--radius-md)] p-5 sm:p-6" aria-labelledby="enrol-step-2">
                <h2 id="enrol-step-2" className="flex items-center gap-3 font-serif text-[20px] text-ink">
                  <Step n={2} done={false} />
                  Enter the code from the gateway console
                </h2>
                <p className="mt-3 text-[14px] leading-6 text-ink-2" aria-live="polite">
                  Look for reference <strong className="font-semibold text-ink">{receipt.code_ref}</strong> on the console.{" "}
                  {expired ? <span className="text-red">This code has expired; request a new one.</span> : <>It works once and expires in {Math.floor(expiresIn / 60000)}:{String(Math.floor((expiresIn % 60000) / 1000)).padStart(2, "0")}.</>}
                </p>
                <label htmlFor={codeId} className="mt-4 block text-[13px] font-medium text-ink-2">
                  Enrolment code
                </label>
                <input
                  id={codeId}
                  value={code}
                  onChange={(e) => setCode(e.target.value)}
                  autoComplete="one-time-code"
                  spellCheck={false}
                  placeholder="aur_ec_…"
                  className="mt-1.5 h-11 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface px-3.5 font-mono text-[14px] text-ink outline-none focus-visible:border-brand"
                />
                <Button variant="primary" className="mt-4" disabled={!code.trim() || expired || busy !== null} onClick={enrol}>
                  <KeyRound className="size-4" aria-hidden />
                  {busy === "enrol" ? "Signing in…" : "Sign in"}
                </Button>
              </section>
            )}

            {consoleLine && receipt && consoleLine.code_ref === receipt.code_ref && (
              <section aria-labelledby="sim-console" className="rounded-[var(--radius-md)] bg-surface-2 p-5 text-ink ring-1 ring-inset ring-line">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 id="sim-console" className="flex items-center gap-2 text-[13.5px] font-medium">
                    <Terminal className="size-4" aria-hidden /> Gateway console
                  </h2>
                  <span className="rounded-full bg-sand-soft px-2.5 py-0.5 text-[11.5px] font-medium text-sand">Simulated</span>
                </div>
                <p className="mt-3 font-mono text-[12.5px] leading-6 break-all text-ink-2">
                  {clock(new Date(now).toISOString(), prefs.timeFormat, true)} enrolment code for “{consoleLine.label}”, reference {consoleLine.code_ref}:<br />
                  <span className="text-[15px] text-ink">{consoleLine.code}</span>
                </p>
                <p className="mt-3 text-[12.5px] leading-5 text-ink-3">On a real gateway this line appears only in the terminal where the backend runs, never in the browser.</p>
                <button type="button" onClick={() => setCode(consoleLine.code)} className="mt-3 inline-flex h-9 items-center rounded-full bg-brand-deep px-4 text-[13px] font-medium text-white hover:bg-brand-deep/90">
                  Copy the code into the form
                </button>
              </section>
            )}
            <p className="text-[12.5px] leading-5 text-ink-3">
              {source.kind === "mock"
                ? "Credentials stay in memory only, so reloading the page signs you out."
                : "The access credential stays in memory only; after a reload the gateway restores the session from its HttpOnly cookie, or asks you to enrol again."}{" "}
              Signing in is not consent; recording needs your consent on the Consent screen.
            </p>
            {!REVIEW && source.kind === "http" && (
              <section className="rounded-[var(--radius-md)] border border-line p-5" aria-labelledby="enrol-other">
                <h2 id="enrol-other" className="text-[14px] font-semibold text-ink">
                  Not the participant?
                </h2>
                <ul className="mt-2 space-y-1.5 text-[13.5px] leading-5 text-ink-2">
                  <li>
                    <Link to="/clinic" className="font-medium text-teal-ink hover:underline">
                      Doctor sign-in
                    </Link>{" "}
                    explains what the gateway needs before a doctor can see a patient's records.
                  </li>
                  {MODE_SWITCHABLE && (
                    <li>
                      <button type="button" onClick={() => enterDemo("/app")} className="font-medium text-teal-ink hover:underline">
                        Explore the demonstration
                      </button>{" "}
                      opens the patient and doctor portals on synthetic data, labelled on every screen. Nothing there comes from a gateway or a person.
                    </li>
                  )}
                </ul>
              </section>
            )}
          </div>
        </main>
        <SignInVisual />
      </div>
      <div className="mx-auto max-w-[1240px] px-4 pb-8 sm:px-6">
        <AppFooter />
      </div>
    </div>
  );
}

function Step({ n, done }: { n: number; done: boolean }) {
  return <span className={cx("grid size-8 shrink-0 place-items-center rounded-full font-sans text-[13px] font-semibold", done ? "bg-teal-soft text-teal-ink" : "bg-brand-soft text-brand")}>{n}</span>;
}

/** A preview of the live dashboard, on the same simulated stream format. */
function SignInVisual() {
  const { state, now } = useHeroStream();
  const v = liveView(state, now);
  const w = v.window?.window;
  const tiles = [
    { t: "Heart rate", v: w?.inference.state === "valid" ? bpm(w.features.hr_mean_bpm) : "—", u: "bpm", bg: "bg-hr-soft", ink: "text-hr", Icon: HeartPulse },
    { t: "Skin conductance", v: w ? microSiemens(w.signal.eda_mean_us) : "—", u: "µS", bg: "bg-eda-soft", ink: "text-eda", Icon: Droplets },
    { t: "Motion", v: w?.signal.motion_sd_g != null ? w.signal.motion_sd_g.toFixed(2) : "—", u: "g", bg: "bg-motion-soft", ink: "text-motion", Icon: Move },
  ];
  return (
    <aside aria-label="Preview of the live dashboard" className="card order-1 hidden rounded-[32px] p-6 sm:p-8 lg:sticky lg:top-16 lg:order-2 lg:block lg:self-start">
      <p className="max-w-[18ch] font-serif text-[34px] leading-[1.08] tracking-[-0.01em] text-ink">Your wearable's record, with every gap shown.</p>
      <div className="mt-7 rounded-[24px] bg-surface-2 p-6 text-ink ring-1 ring-inset ring-line">
        <div className="flex items-center justify-between gap-3 text-[12.5px]">
          <span className="rounded-full bg-sand-soft px-2.5 py-0.5 font-medium text-sand">Simulated stream</span>
          <span className="text-ink-3 tabular">{v.window ? `Window ${v.window.seq}` : "Connecting"}</span>
        </div>
        <p className="mt-4 font-serif text-[28px] leading-tight">{v.headline}</p>
        <div className="mt-5 rounded-[16px] bg-surface p-3">
          <Ribbon windows={state.windows} slots={72} height={64} label="Simulated windows" />
        </div>
      </div>
      <ul className="mt-4 grid grid-cols-3 gap-3">
        {tiles.map(({ t, v: val, u, bg, ink, Icon }) => (
          <li key={t} className={cx("rounded-[20px] p-4", bg)}>
            <div className="flex items-start justify-between gap-1">
              <span className="text-[12.5px] font-medium text-ink">{t}</span>
              <Icon className={cx("size-4 shrink-0", ink)} aria-hidden />
            </div>
            <p className="figure mt-3 text-[30px] leading-none text-ink">
              {val}
              <span className="ml-1 font-sans text-[12px] text-ink-2">{u}</span>
            </p>
          </li>
        ))}
      </ul>
    </aside>
  );
}
