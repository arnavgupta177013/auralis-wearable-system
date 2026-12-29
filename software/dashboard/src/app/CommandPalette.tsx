import { useEffect, useMemo, useRef, useState } from "react";
import { REVIEW, REVIEW_HIDDEN_SCENARIOS } from "./scope";
import { useNavigate } from "react-router-dom";
import { CornerDownLeft, Search } from "lucide-react";
import { useApp, useDemo } from "../state/context";
import { useCohort } from "../data/cohort/hooks";
import { DEMO } from "./dataMode";
import { SCENARIOS } from "../data/mock/scenarios";
import { cx } from "../components/ui";

interface Cmd {
  id: string;
  group: string;
  label: string;
  hint?: string;
  run: () => void;
}

/** Keyboard command menu (Ctrl/⌘ K): go to any screen, switch theme or simulator scenario. */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
  const nav = useNavigate();
  const { setPrefs, signOut, resolvedTheme, session, switchRole } = useApp();
  const cohort = useCohort();
  const role = session?.role ?? "patient";
  const demo = useDemo();
  const [q, setQ] = useState("");
  const [i, setI] = useState(0);
  const ref = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);

  const cmds = useMemo<Cmd[]>(() => {
    const go = (to: string) => () => nav(to);
    const patientScreens: Cmd[] = [
      { id: "home", group: "Go to", label: "Home", run: go("/app") },
      { id: "trends", group: "Go to", label: "Trends", run: go("/app/trends") },
      { id: "checkins", group: "Go to", label: "Check-ins", run: go("/app/checkins") },
      { id: "ov", group: "Go to", label: "Right now", run: go("/app/now") },
      { id: "dash", group: "Go to", label: "Live dashboard", run: go("/app/dashboard") },
      { id: "live", group: "Go to", label: "Live monitoring", run: go("/app/live") },
      { id: "rec", group: "Go to", label: "Latest recording", run: go("/app/recording") },
      { id: "con", group: "Go to", label: "Consent and privacy", run: go("/app/consent") },
      { id: "dev", group: "Go to", label: "Device and connection", run: go("/app/device") },
      { id: "cal", group: "Go to", label: "Calibration and readiness", run: go("/app/calibration") },
      { id: "al", group: "Go to", label: "Alerts and events", run: go("/app/alerts") },
      { id: "ses", group: "Go to", label: "Sessions", run: go("/app/sessions") },
      { id: "res", group: "Go to", label: "Research and evidence", run: go("/app/research") },
      { id: "set", group: "Go to", label: "Settings and help", run: go("/app/settings") },
      { id: "fit", group: "Help", label: "Fit and contact guide", run: go("/app/settings#fit") },
      { id: "ts", group: "Help", label: "Troubleshooting", run: go("/app/settings#troubleshooting") },
    ];
    const clinicScreens: Cmd[] = [
      { id: "c-ov", group: "Go to", label: "Clinic overview", run: go("/clinic") },
      { id: "c-pt", group: "Go to", label: "Patients", run: go("/clinic/patients") },
      { id: "c-al", group: "Go to", label: "Alert inbox", run: go("/clinic/alerts") },
      { id: "c-rp", group: "Go to", label: "Reports", run: go("/clinic/reports") },
      ...(DEMO ? cohort.patients : []).map((p) => ({ id: `pt-${p.id}`, group: "Patients", label: `${p.name}`, hint: `${p.id}, ${p.age} ${p.sex === "Female" ? "F" : "M"}`, run: go(`/clinic/patients/${p.id}`) })),
    ];
    const reviewScreens: Cmd[] = [
      { id: "r-live", group: "Go to", label: "Live dashboard", run: go("/app/live") },
      { id: "r-rec", group: "Go to", label: "Recording", run: go("/app/recording") },
      { id: "r-dev", group: "Go to", label: "Device", run: go("/app/device") },
      { id: "r-con", group: "Go to", label: "Consent", run: go("/app/consent") },
    ];
    const list: Cmd[] = [
      ...(REVIEW ? reviewScreens : role === "clinician" ? clinicScreens : patientScreens),
      ...(REVIEW || !DEMO ? [] : [{ id: "role", group: "Actions", label: role === "clinician" ? "Switch to patient view" : "Switch to clinician view", run: () => { const r = role === "clinician" ? "patient" : "clinician"; switchRole(r); nav(r === "clinician" ? "/clinic" : "/app"); } }]),
      { id: "theme", group: "Actions", label: resolvedTheme === "dark" ? "Switch to light theme" : "Switch to dark theme", run: () => setPrefs({ theme: resolvedTheme === "dark" ? "light" : "dark" }) },
      { id: "out", group: "Actions", label: "Sign out", run: () => signOut("user") },
    ];
    if (demo) {
      list.push({ id: "pause", group: "Simulator", label: demo.paused() ? "Resume stream" : "Pause stream", run: () => demo.setPaused(!demo.paused()) });
      for (const s of SCENARIOS.filter((x) => !REVIEW || !REVIEW_HIDDEN_SCENARIOS.has(x.id))) list.push({ id: `sc-${s.id}`, group: "Simulator", label: `Scenario: ${s.title}`, hint: s.refs, run: () => demo.setScenario(s.id) });
    }
    return list;
  }, [nav, setPrefs, signOut, resolvedTheme, demo, role, cohort, switchRole]);

  const shown = useMemo(() => {
    const t = q.trim().toLowerCase();
    return t ? cmds.filter((c) => `${c.group} ${c.label} ${c.hint ?? ""}`.toLowerCase().includes(t)) : cmds;
  }, [cmds, q]);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      d.showModal();
      setQ("");
      setI(0);
      requestAnimationFrame(() => input.current?.focus());
    }
    if (!open && d.open) d.close();
  }, [open]);
  useEffect(() => setI(0), [q]);

  const run = (c: Cmd | undefined) => {
    if (!c) return;
    onClose();
    c.run();
  };

  let lastGroup = "";
  return (
    <dialog
      ref={ref}
      onClose={onClose}
      onCancel={onClose}
      aria-label="Command menu"
      className="m-auto mt-[12vh] w-[calc(100%-2rem)] max-w-xl overflow-hidden rounded-[var(--radius-lg)] border border-line bg-surface p-0 text-ink shadow-[0_40px_120px_-20px_rgba(0,0,0,0.45)] backdrop:bg-[rgba(8,16,22,0.5)] backdrop:backdrop-blur-[3px]"
      onClick={(e) => e.target === ref.current && onClose()}
    >
      <div className="flex items-center gap-3 border-b border-line px-4">
        <Search className="size-4 text-ink-3" aria-hidden />
        <input
          ref={input}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setI((x) => Math.min(shown.length - 1, x + 1)); }
            if (e.key === "ArrowUp") { e.preventDefault(); setI((x) => Math.max(0, x - 1)); }
            if (e.key === "Enter") { e.preventDefault(); run(shown[i]); }
          }}
          placeholder={role === "clinician" ? "Search patients by name or ID, or go to a screen…" : "Go to a screen, switch theme or scenario…"}
          aria-label="Search commands"
          aria-controls="cmd-list"
          aria-activedescendant={shown[i] ? `cmd-${shown[i].id}` : undefined}
          className="h-14 flex-1 bg-transparent text-[16px] text-ink outline-none focus-visible:outline-none placeholder:text-ink-3"
        />
        <kbd className="rounded border border-line px-1.5 py-0.5 text-[11px] text-ink-3">Esc</kbd>
      </div>
      <ul id="cmd-list" role="listbox" className="scrollbar-thin max-h-[52vh] overflow-y-auto p-2">
        {shown.length === 0 && <li className="px-3 py-6 text-center text-[14px] text-ink-3">No matching command.</li>}
        {shown.map((c, k) => {
          const header = c.group !== lastGroup ? c.group : null;
          lastGroup = c.group;
          return (
            <li key={c.id} role="presentation">
              {header && <div className="px-3 pt-3 pb-1 text-[12px] font-medium text-ink-3">{header}</div>}
              <div
                id={`cmd-${c.id}`}
                role="option"
                aria-selected={k === i}
                onMouseEnter={() => setI(k)}
                onClick={() => run(c)}
                className={cx("flex cursor-pointer items-center justify-between gap-3 rounded-[var(--radius-sm)] px-3 py-2.5 text-[14px]", k === i ? "bg-brand-soft text-ink" : "text-ink")}
              >
                <span>{c.label}</span>
                <span className={cx("flex items-center gap-2 text-[12px]", k === i ? "text-ink-2" : "text-ink-3")}>
                  {c.hint}
                  {k === i && <CornerDownLeft className="size-3.5" aria-hidden />}
                </span>
              </div>
            </li>
          );
        })}
      </ul>
    </dialog>
  );
}
