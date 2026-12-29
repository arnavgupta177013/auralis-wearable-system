import { useEffect, useMemo, useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Search, Activity, Bell, BookOpenCheck, ClipboardList, Cpu, FileText, FlaskConical, Gauge, History, Home, LayoutDashboard, LineChart, LogOut, Menu, MoreHorizontal, Plus, Repeat2, Settings2, ShieldCheck, SlidersHorizontal, Stethoscope, Timer, Users, X } from "lucide-react";
import { IDENTITIES, useApp, useDemo, useNow, useStream, type Role } from "../state/context";
import { useCohort } from "../data/cohort/hooks";
import { CONNECTION_STATES } from "../domain/codes";
import { gatewayLink } from "../state/stream";
import { Button, Dialog, Pill, Segmented, cx } from "../components/ui";
import { SCENARIOS, scenarioMeta, type ScenarioId } from "../data/mock/scenarios";
import { age } from "../lib/format";
import { NOTIFICATION_TEXT } from "../features/alerts/notificationText";
import { CommandPalette } from "./CommandPalette";
import { REVIEW, REVIEW_HIDDEN_SCENARIOS } from "./scope";
import { originLabel } from "../domain/origin";
import { DEMO, MODE_SWITCHABLE, leaveDemo } from "./dataMode";

type NavItem = { to: string; label: string; short?: string; icon: typeof Gauge; end?: boolean; badge?: "alerts" };
type NavGroup = { label: string; items: NavItem[] };

const PATIENT_NAV: NavGroup[] = [
  {
    label: "My health",
    items: [
      { to: "/app", label: "Home", icon: Home, end: true },
      { to: "/app/trends", label: "Trends", icon: LineChart },
      { to: "/app/checkins", label: "Check-ins", icon: ClipboardList },
    ],
  },
  {
    label: "Monitoring",
    items: [
      { to: "/app/now", label: "Right now", icon: Gauge },
      { to: "/app/dashboard", label: "Live dashboard", short: "Dashboard", icon: LayoutDashboard },
      { to: "/app/live", label: "Live monitoring", short: "Live", icon: Activity },
      { to: "/app/alerts", label: "Alerts and events", short: "Alerts", icon: Bell },
      { to: "/app/sessions", label: "Sessions", icon: History },
      { to: "/app/recording", label: "Latest recording", short: "Recording", icon: FileText },
    ],
  },
  {
    label: "Wearable",
    items: [
      { to: "/app/device", label: "Device", icon: Cpu },
      { to: "/app/calibration", label: "Calibration", icon: Timer },
    ],
  },
  {
    label: "About",
    items: [
      { to: "/app/consent", label: "Consent and privacy", short: "Consent", icon: ShieldCheck },
      { to: "/app/research", label: "Research and evidence", short: "Research", icon: FlaskConical },
      { to: "/app/settings", label: "Settings and help", short: "Settings", icon: Settings2 },
    ],
  },
];

/** Phase-I review build: only the screens the backend serves today. */
const REVIEW_NAV: NavGroup[] = [
  {
    label: "Monitoring",
    items: [
      { to: "/app/live", label: "Live dashboard", short: "Live", icon: Activity },
      { to: "/app/recording", label: "Recording", icon: History },
    ],
  },
  { label: "Wearable", items: [{ to: "/app/device", label: "Device", icon: Cpu }] },
  { label: "Privacy", items: [{ to: "/app/consent", label: "Consent", icon: ShieldCheck }] },
];

const CLINIC_NAV: NavGroup[] = [
  {
    label: "Monitoring",
    items: [
      { to: "/clinic", label: "Clinic overview", short: "Overview", icon: LayoutDashboard, end: true },
      { to: "/clinic/patients", label: "Patients", icon: Users },
      { to: "/clinic/alerts", label: "Alert inbox", short: "Alerts", icon: Bell, badge: "alerts" },
      { to: "/clinic/reports", label: "Reports", icon: FileText },
    ],
  },
  {
    label: "Reference",
    items: [
      { to: "/clinic/research", label: "Research and evidence", short: "Research", icon: FlaskConical },
      { to: "/clinic/settings", label: "Settings", icon: Settings2 },
    ],
  },
];

export function Logo({ className, withWord = true }: { className?: string; withWord?: boolean }) {
  return (
    <span className={cx("inline-flex items-center gap-2.5", className)}>
      <svg viewBox="0 0 32 32" className="size-7 shrink-0" aria-hidden>
        <rect width="32" height="32" rx="10" fill="#2d2a52" />
        <path d="M6 18h4l2-6 3 12 3-14 2 8h6" fill="none" stroke="#f4c9d4" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {withWord && <span className="font-serif text-[22px] leading-none tracking-[-0.01em] text-ink">Auralis</span>}
    </span>
  );
}

export function Shell({ variant = "patient" }: { variant?: Role }) {
  const [navOpen, setNavOpen] = useState(false);
  const [demoOpen, setDemoOpen] = useState(false);
  const [cmdOpen, setCmdOpen] = useState(false);
  const loc = useLocation();
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((o) => !o);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => setNavOpen(false), [loc.pathname]);
  useEffect(() => {
    const main = document.getElementById("main");
    main?.focus({ preventScroll: true });
    window.scrollTo({ top: 0 });
  }, [loc.pathname]);

  return (
    <div className="min-h-dvh bg-paper">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-ink focus:px-3 focus:py-2 focus:text-paper">
        Skip to content
      </a>
      <SourceStrip variant={variant} onOpenControls={() => setDemoOpen(true)} />
      <div className="lg:grid lg:grid-cols-[248px_minmax(0,1fr)]">
        <Sidebar variant={variant} open={navOpen} onClose={() => setNavOpen(false)} />
        <div className="min-w-0">
          <TopBar variant={variant} onMenu={() => setNavOpen(true)} onCommand={() => setCmdOpen(true)} />
          <main id="main" tabIndex={-1} className="mx-auto w-full max-w-[1320px] px-4 pt-6 pb-28 outline-none sm:px-6 lg:px-8 lg:pb-10">
            <Outlet />
            <AppFooter />
          </main>
        </div>
      </div>
      <MobileTabs variant={variant} onMore={() => setNavOpen(true)} />
      <DemoControls open={demoOpen} onClose={() => setDemoOpen(false)} />
      <CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
    </div>
  );
}

/** Shown at the foot of every screen. */
export function AppFooter() {
  const { source } = useApp();
  return (
    <footer className="mt-14 flex flex-wrap items-start justify-between gap-x-6 gap-y-2 border-t border-line pt-5 text-[12.5px] leading-5 text-ink-3">
      <p className="max-w-[72ch]">
        <strong className="font-semibold text-ink-2">Research prototype, not a medical device.</strong> Auralis indicates stress-like patterns resembling a laboratory stressor response. It does not diagnose any condition. {source.kind === "mock" ? "Every value in this build is simulated." : "Values come from the local gateway; the strip at the top says whether they are simulated or from the wearable."}
      </p>
      <p>Dept. of Medical Electronics Engineering, DSCE Bengaluru</p>
    </footer>
  );
}

/** Backend mode: the same strip, saying where the records on screen come from (their provenance origin). */
function BackendStrip({ label }: { label: ReturnType<typeof originLabel> }) {
  const tone = label.tone === "teal" ? "bg-teal-soft text-teal border-teal/20" : label.tone === "quiet" ? "bg-surface-2 text-ink-2 border-line" : "bg-sand-soft text-sand border-sand/20";
  return (
    <div className={cx("sticky top-0 z-30", tone.split(" ").slice(0, 2).join(" "))}>
      <div className={cx("flex h-9 items-center gap-3 overflow-hidden border-b px-4 text-[12.5px] sm:px-6", tone.split(" ")[2])}>
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-surface px-2.5 py-0.5 font-semibold">
          <span className="size-1.5 rounded-full bg-current" aria-hidden />
          {label.chip}
        </span>
        <p className="min-w-0 flex-1 truncate text-ink-2">{label.line}</p>
      </div>
    </div>
  );
}

function SourceStrip({ onOpenControls, variant }: { onOpenControls: () => void; variant: Role }) {
  const demo = useDemo();
  const origin = useStream((s) => s.origin);
  const diagnosticBuild = useStream((s) => s.diagnosticBuild);
  const benchOnly = useStream((s) => s.benchOnly);
  const { source } = useApp();
  if (!demo) return <BackendStrip label={originLabel(source.kind, origin, { diagnosticBuild, benchOnly })} />;
  const meta = scenarioMeta(demo.scenario);
  return (
    <div className="sticky top-0 z-30 bg-sand-soft text-sand">
      <div className="flex h-9 items-center gap-3 overflow-hidden border-b border-sand/20 px-4 text-[12.5px] sm:px-6">
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-surface px-2.5 py-0.5 font-semibold text-sand">
          <span className="size-1.5 rounded-full bg-current" aria-hidden />
          Simulated data
        </span>
        {REVIEW ? (
          <p className="min-w-0 flex-1 truncate text-ink-2">
            <span className="hidden sm:inline">The backend cannot reach the prototype yet, so every value is simulated. </span>
            <span className="hidden md:inline">Scenario </span>
            <strong className="font-semibold text-ink">{meta.title}</strong>
            <span className="hidden lg:inline">, seed {demo.seed}, {demo.speed()}× playback{demo.paused() ? ", paused" : ""}.</span>
          </p>
        ) : variant === "clinician" ? (
          <p className="min-w-0 flex-1 truncate text-ink-2">
            <strong className="font-semibold text-ink">Synthetic cohort</strong>
            <span className="hidden md:inline"> of 24 fictional participants, generated from seed {demo.seed}. Not patient data; patterns are model detections, not diagnoses. HRV is simulated.</span>
          </p>
        ) : (
        <p className="min-w-0 flex-1 truncate text-ink-2">
          <span className="hidden sm:inline">Simulator scenario </span>
          <strong className="font-semibold text-ink">{meta.title}</strong>
          <span className="hidden md:inline">
            {" "}
            ({meta.refs}), seed {demo.seed}, {demo.speed()}× playback{demo.paused() ? ", paused" : ""}. Record origin “{origin ?? "simulated"}”. Not measurements from a device or a person.
          </span>
        </p>
        )}
        <button type="button" onClick={onOpenControls} className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full bg-surface px-3 font-medium text-ink hover:bg-surface/80">
          <SlidersHorizontal className="size-3.5" aria-hidden />
          <span className="hidden sm:inline">Simulator</span> controls
        </button>
        {MODE_SWITCHABLE && (
          <button type="button" onClick={leaveDemo} className="inline-flex h-7 shrink-0 items-center rounded-full bg-surface px-3 font-medium text-ink hover:bg-surface/80">
            Leave<span className="hidden sm:inline">&nbsp;demonstration</span>
          </button>
        )}
      </div>
    </div>
  );
}

function Sidebar({ open, onClose, variant }: { open: boolean; onClose: () => void; variant: Role }) {
  const { signOut, switchRole } = useApp();
  const nav = useNavigate();
  const groups = REVIEW ? REVIEW_NAV : variant === "clinician" ? CLINIC_NAV : PATIENT_NAV;
  const { session, source } = useApp();
  const me = IDENTITIES[variant];
  // Backend mode has one local identity (ADR-B11), so the fictional demo names are not shown.
  const local = REVIEW || source.kind === "http";
  const other: Role = variant === "clinician" ? "patient" : "clinician";
  return (
    <>
      <div className={cx("fixed inset-0 z-40 bg-[rgba(8,16,22,0.5)] lg:hidden", open ? "block" : "hidden")} onClick={onClose} aria-hidden />
      <aside
        className={cx(
          "fixed inset-y-0 left-0 z-50 flex w-[272px] flex-col bg-surface transition-transform lg:sticky lg:top-9 lg:z-10 lg:h-[calc(100dvh-36px)] lg:w-auto lg:translate-x-0 lg:bg-paper",
          open ? "translate-x-0" : "-translate-x-full",
        )}
        aria-label="Primary"
      >
        <div className="flex h-16 items-center justify-between px-5">
          <NavLink to={REVIEW ? "/app/live" : "/"} aria-label="Auralis home" className="flex items-center gap-2">
            <Logo />
            {variant === "clinician" && <span className="rounded-full border border-line px-2 py-0.5 text-[11px] font-medium text-ink-3">Clinic</span>}
          </NavLink>
          <button type="button" className="grid size-9 place-items-center rounded-md text-ink-3 hover:bg-surface-2 lg:hidden" onClick={onClose} aria-label="Close navigation">
            <X className="size-4" />
          </button>
        </div>
        <nav className="scrollbar-thin flex-1 overflow-y-auto px-3 pb-2">
          {groups.map((g) => (
            <div key={g.label} className="mb-3">
              <div className="px-3 pt-2 pb-1 text-[12px] font-medium text-ink-3">{g.label}</div>
              <ul className="space-y-0.5">
                {g.items.map((n) => (
                  <li key={n.to}>
                    <NavLink
                      to={n.to}
                      end={n.end}
                      className={({ isActive }) => cx("flex h-11 items-center gap-3 rounded-full px-4 text-[14px] transition-colors", isActive ? "bg-brand-deep text-white" : "text-ink-2 hover:bg-surface-2 hover:text-ink")}
                    >
                      <n.icon className="size-[18px] shrink-0" aria-hidden strokeWidth={1.9} />
                      <span className="flex-1">{n.label}</span>
                      {n.badge === "alerts" && <AlertBadge />}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>
        <div className="border-t border-line p-4">
          {!REVIEW && source.kind === "mock" && (
          <button
            type="button"
            onClick={() => {
              switchRole(other);
              nav(other === "clinician" ? "/clinic" : "/app");
              onClose();
            }}
            className="mb-3 flex w-full items-center gap-2.5 rounded-[var(--radius-sm)] border border-line px-3 py-2 text-left text-[13px] text-ink-2 hover:bg-surface-2 hover:text-ink"
          >
            <Repeat2 className="size-4 shrink-0" aria-hidden />
            <span>
              Switch to {other === "clinician" ? "clinician" : "patient"} view
              <span className="block text-[11.5px] text-ink-3">Same synthetic data, other perspective</span>
            </span>
          </button>
          )}
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2.5">
              <span className={cx("grid size-9 shrink-0 place-items-center rounded-full text-[12.5px] font-semibold", variant === "clinician" ? "bg-brand-deep text-white" : "bg-hr-soft text-hr")}>
                {variant === "clinician" ? <Stethoscope className="size-4" aria-hidden /> : local ? <ShieldCheck className="size-4" aria-hidden /> : me.name.split(" ").map((x) => x[0]).join("")}
              </span>
              <div className="min-w-0">
                <div className="truncate text-[13px] font-medium text-ink">{local ? (session?.clientLabel ?? "This browser") : me.name}</div>
                <div className="truncate text-[11.5px] text-ink-3">{local ? "Enrolled with the local gateway" : `${me.title}, fictional`}</div>
              </div>
            </div>
            <button type="button" onClick={() => signOut("user")} className="grid size-9 place-items-center rounded-md text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Sign out">
              <LogOut className="size-4" />
            </button>
          </div>
        </div>
      </aside>
    </>
  );
}

function AlertBadge() {
  const cohort = useCohort();
  const n = DEMO ? cohort.allAlerts().filter((a) => a.status === "new").length : 0;
  if (!n) return null;
  return <span className="grid min-w-5 place-items-center rounded-full bg-amber px-1.5 text-[11px] leading-5 font-semibold text-surface tabular">{n}</span>;
}

function ConnectionPills() {
  const now = useNow();
  const socket = useStream((s) => s.socket);
  const lastMsg = useStream((s) => s.lastMessageAtMs);
  const connection = useStream((s) => s.connection);
  const attempt = useStream((s) => s.reconnectAttempt);
  const link = gatewayLink({ socket, lastMessageAtMs: lastMsg } as never, now);
  const gw = link === "connected" ? { tone: "teal" as const, text: "Gateway connected" } : link === "unreachable" ? { tone: "amber" as const, text: "Gateway unreachable" } : link === "closed" ? { tone: "quiet" as const, text: "Gateway closed" } : { tone: "quiet" as const, text: "Gateway connecting" };
  const cs = connection ? CONNECTION_STATES[connection] : null;
  const dev = link !== "connected" ? { tone: "quiet" as const, text: "Wearable: unknown" } : cs ? { tone: cs.tone, text: `Wearable: ${cs.label.toLowerCase()}${connection === "reconnecting" && attempt ? ` ${attempt}/8` : ""}` } : { tone: "quiet" as const, text: "Wearable: waiting" };
  return (
    <div className="flex flex-wrap items-center gap-2" aria-live="polite">
      <Pill tone={gw.tone}>{gw.text}</Pill>
      <Pill tone={dev.tone} live={connection === "streaming" && link === "connected"}>
        {dev.text}
      </Pill>
    </div>
  );
}

function TopBar({ onMenu, onCommand, variant }: { onMenu: () => void; onCommand: () => void; variant: Role }) {
  return (
    <div className="sticky top-9 z-20 bg-paper/85 backdrop-blur">
      <div className="mx-auto flex h-14 max-w-[1320px] items-center gap-3 px-4 sm:px-6 lg:px-8">
        <button type="button" onClick={onMenu} className="-ml-1 grid size-10 place-items-center rounded-md text-ink-2 hover:bg-surface-2 lg:hidden" aria-label="Open navigation">
          <Menu className="size-5" />
        </button>
        <span className="lg:hidden">
          <Logo withWord={false} />
        </span>
        <div className="hidden min-w-0 flex-1 sm:block">{variant === "clinician" ? <ClinicStatus /> : <ConnectionPills />}</div>
        <div className="flex-1 sm:hidden" />
        <button type="button" onClick={onCommand} className="hidden h-10 items-center gap-2 rounded-full border border-line bg-surface px-4 text-[13px] text-ink-3 hover:text-ink md:inline-flex" aria-label="Open command menu">
          <Search className="size-3.5" aria-hidden />
          {variant === "clinician" ? "Find a patient or screen" : "Jump to…"}
          <kbd className="ml-2 rounded border border-line px-1.5 text-[11px]">Ctrl K</kbd>
        </button>
        {REVIEW || !DEMO ? null : variant === "clinician" ? <ClinicBell /> : <Notifications />}
      </div>
      <div className="border-t border-line px-4 py-2 sm:hidden">{variant === "clinician" ? <ClinicStatus /> : <ConnectionPills />}</div>
    </div>
  );
}

function ClinicStatus() {
  const cohort = useCohort();
  const now = useNow(15000);
  if (!DEMO)
    return (
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone="quiet">No patients: awaiting backend roles and consent</Pill>
      </div>
    );
  const online = cohort.patients.filter((p) => ["live", "monitoring"].includes(cohort.status(p.id))).length;
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Pill tone="teal" live>
        {online} of {cohort.patients.length} streaming
      </Pill>
      <span className="text-[12.5px] text-ink-3 tabular">Cohort refreshed {age(new Date(cohort.now).toISOString(), now)}</span>
    </div>
  );
}

function ClinicBell() {
  const cohort = useCohort();
  const nav = useNavigate();
  const n = cohort.allAlerts().filter((a) => a.status === "new").length;
  return (
    <button type="button" onClick={() => nav("/clinic/alerts")} className="relative grid size-10 place-items-center rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink" aria-label={`Alert inbox, ${n} new`}>
      <Bell className="size-5" />
      {n > 0 && <span className="absolute top-1.5 right-1 grid min-w-4 place-items-center rounded-full bg-amber px-1 text-[10.5px] leading-4 font-semibold text-surface tabular">{n}</span>}
    </button>
  );
}

function Notifications() {
  const { source } = useApp();
  const qc = useQueryClient();
  const now = useNow(5000);
  const [open, setOpen] = useState(false);
  const q = useQuery({ queryKey: ["notifications"], queryFn: () => source.rest.list_notifications(), refetchInterval: 4000 });
  const unread = q.data?.items.filter((n) => !n.acknowledged_at) ?? [];
  const ack = async (id: string) => {
    await source.rest.acknowledge_notification(id);
    qc.invalidateQueries({ queryKey: ["notifications"] });
  };
  return (
    <>
      <button type="button" onClick={() => setOpen(true)} className="relative grid size-10 place-items-center rounded-md text-ink-2 hover:bg-surface-2 hover:text-ink" aria-label={`Notifications, ${unread.length} unread`}>
        <Bell className="size-5" />
        {unread.length > 0 && <span className="absolute top-1.5 right-1.5 grid min-w-4 place-items-center rounded-full bg-amber px-1 text-[10.5px] leading-4 font-semibold text-surface tabular">{unread.length > 9 ? "9+" : unread.length}</span>}
      </button>
      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="Notifications"
        footer={
          <Button size="sm" variant="ghost" disabled={!unread.length} onClick={() => Promise.all(unread.map((n) => source.rest.acknowledge_notification(n.notification_id))).then(() => qc.invalidateQueries({ queryKey: ["notifications"] }))}>
            Mark all as read
          </Button>
        }
      >
        <p className="mb-3 text-[13px] leading-5 text-ink-3">These are app messages. They are separate from the wearable's own vibration alert, which the app cannot trigger, dismiss or delay.</p>
        {!q.data?.items.length ? (
          <p className="py-6 text-[14px] text-ink-3">No notifications.</p>
        ) : (
          <ul className="divide-y divide-line">
            {q.data.items.slice(0, 30).map((n) => {
              const t = NOTIFICATION_TEXT[n.code] ?? { title: n.code, detail: "" };
              return (
                <li key={n.notification_id} className="flex items-start gap-3 py-3">
                  <span className={cx("mt-1.5 size-2 shrink-0 rounded-full", n.acknowledged_at ? "bg-line-strong" : n.severity === "attention" ? "bg-amber" : "bg-teal")} aria-hidden />
                  <div className="min-w-0 flex-1">
                    <div className="text-[14px] font-medium text-ink">{t.title}</div>
                    <p className="text-[13px] leading-5 text-ink-3">{t.detail}</p>
                    <div className="mt-1 text-[12px] text-ink-3 tabular">{age(n.created_at, now)}</div>
                  </div>
                  {!n.acknowledged_at && (
                    <Button size="sm" variant="ghost" onClick={() => ack(n.notification_id)}>
                      Mark read
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Dialog>
    </>
  );
}

function MobileTabs({ variant, onMore }: { variant: Role; onMore: () => void }) {
  const tab = (to: string, label: string, Icon: typeof Gauge, end?: boolean) => (
    <li key={to}>
      <NavLink to={to} end={end} className={({ isActive }) => cx("flex h-16 flex-col items-center justify-center gap-1 text-[11px]", isActive ? "font-semibold text-brand-deep dark:text-brand" : "text-ink-3")}>
        <Icon className="size-5" aria-hidden strokeWidth={1.9} />
        {label}
      </NavLink>
    </li>
  );
  const more = (
    <li>
      <button type="button" onClick={onMore} className="flex h-14 w-full flex-col items-center justify-center gap-0.5 text-[11px] text-ink-3">
        <MoreHorizontal className="size-5" aria-hidden />
        More
      </button>
    </li>
  );
  return (
    <nav aria-label="Primary, mobile" className="fixed inset-x-0 bottom-0 z-30 rounded-t-[24px] border-t border-line bg-surface/95 pb-[env(safe-area-inset-bottom)] shadow-[0_-12px_30px_-20px_rgba(31,29,56,0.3)] backdrop-blur lg:hidden">
      <ul className={cx("grid items-center", REVIEW ? "grid-cols-4" : "grid-cols-5")}>
        {REVIEW ? (
          <>
            {tab("/app/live", "Live", Activity)}
            {tab("/app/recording", "Recording", History)}
            {tab("/app/device", "Device", Cpu)}
            {tab("/app/consent", "Consent", ShieldCheck)}
          </>
        ) : variant === "clinician" ? (
          <>
            {tab("/clinic", "Overview", LayoutDashboard, true)}
            {tab("/clinic/patients", "Patients", Users)}
            {tab("/clinic/alerts", "Alerts", Bell)}
            {tab("/clinic/reports", "Reports", FileText)}
            {more}
          </>
        ) : (
          <>
            {tab("/app", "Home", Home, true)}
            {tab("/app/trends", "Trends", LineChart)}
            <li className="flex justify-center">
              <NavLink to="/app/checkins?new=1" aria-label="New check-in" className="-mt-6 grid size-14 place-items-center rounded-full bg-brand-deep text-white shadow-[0_10px_24px_-8px_rgba(31,29,56,0.55)] ring-4 ring-paper">
                <Plus className="size-6" aria-hidden />
              </NavLink>
            </li>
            {tab("/app/live", "Live", Activity)}
            {more}
          </>
        )}
      </ul>
    </nav>
  );
}

function DemoControls({ open, onClose }: { open: boolean; onClose: () => void }) {
  const demo = useDemo();
  const groups = useMemo(() => (REVIEW ? SCENARIOS.filter((x) => !REVIEW_HIDDEN_SCENARIOS.has(x.id)) : SCENARIOS), []);
  if (!demo) return null;
  return (
    <Dialog open={open} onClose={onClose} title="Simulator controls" wide>
      <p className="text-[13.5px] leading-6 text-ink-2">
        The app is running on deterministic synthetic fixtures that follow the repository contracts. Each scenario reproduces one of the designed backend simulator scenarios. Switching restarts the stream with seed {demo.seed}.
      </p>
      <fieldset className="mt-4">
        <legend className="mb-2 text-[13px] font-semibold text-ink">Scenario</legend>
        <div className="grid gap-2 sm:grid-cols-2">
          {groups.map((s) => (
            <label key={s.id} className={cx("flex cursor-pointer gap-3 rounded-[var(--radius-sm)] border p-3 transition-colors", demo.scenario === s.id ? "border-ink bg-surface-2" : "border-line hover:bg-surface-2")}>
              <input type="radio" name="scenario" className="mt-1 accent-[var(--teal)]" checked={demo.scenario === s.id} onChange={() => demo.setScenario(s.id as ScenarioId)} />
              <span className="min-w-0">
                <span className="flex flex-wrap items-baseline gap-x-2 text-[14px] font-medium text-ink">
                  {s.title}
                  <span className="text-[12px] font-normal text-ink-3">{s.refs}</span>
                </span>
                <span className="mt-0.5 block text-[12.5px] leading-5 text-ink-3">{s.summary}</span>
              </span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="mt-5 grid gap-4 sm:grid-cols-2">
        <Field label="Playback speed" hint="One window every 5 s of device time.">
          <Segmented
            label="Playback speed"
            value={String(demo.speed())}
            onChange={(v) => demo.setSpeed(Number(v))}
            options={[
              { value: "1", label: "1×" },
              { value: "3", label: "3×" },
              { value: "10", label: "10×" },
              { value: "30", label: "30×" },
            ]}
          />
        </Field>
        <Field label="Stream" hint="Pausing stops new windows; freshness then turns stale.">
          <Button size="sm" onClick={() => demo.setPaused(!demo.paused())}>
            {demo.paused() ? "Resume stream" : "Pause stream"}
          </Button>
        </Field>
        <Field label="Gateway reachability" hint="Simulates the local gateway going offline: nothing arrives, not even heartbeats.">
          <Button size="sm" onClick={() => demo.setGatewayDown(!demo.gatewayDown())}>
            {demo.gatewayDown() ? "Restore gateway" : "Take gateway offline"}
          </Button>
        </Field>
        <Field label="Credential expiry" hint="The gateway closes the live connection with code 4001; you are asked to sign in again.">
          <Button size="sm" onClick={() => { demo.expireSession(); onClose(); }}>
            Expire session
          </Button>
        </Field>
      </div>
    </Dialog>
  );
}

function Field({ label, hint, children }: { label: string; hint: string; children: ReactNode }) {
  return (
    <div className="rounded-[var(--radius-sm)] border border-line p-3">
      <div className="text-[13px] font-semibold text-ink">{label}</div>
      <p className="mt-0.5 mb-2.5 text-[12.5px] leading-5 text-ink-3">{hint}</p>
      {children}
    </div>
  );
}

export { BookOpenCheck };
