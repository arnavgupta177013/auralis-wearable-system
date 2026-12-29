import { useEffect, useState } from "react";
import { useLocation } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useApp } from "../../state/context";
import { Button, Dialog, Disclosure, ErrorNotice, KeyValues, Notice, PageHeader, Panel, PanelHeader, Segmented, Skeleton, Switch } from "../../components/ui";
import type { AppNotification, AuthClient, ConsentPurpose, DeletionRequest, Preferences } from "../../domain/contracts";
import { bytes, date, dateTime, humanize } from "../../lib/format";
import { ApiError } from "../../data/adapter";

const SECTIONS = [
  ["account", "Account"],
  ["display", "Display"],
  ["goal", "Wear-time goal"],
  ["notifications", "Notifications"],
  ["privacy", "Privacy and data"],
  ["fit", "Fit and contact"],
  ["troubleshooting", "Troubleshooting"],
  ["about", "About"],
] as const;

export function Settings() {
  const loc = useLocation();
  useEffect(() => {
    if (!loc.hash) return;
    const el = document.getElementById(loc.hash.slice(1));
    el?.scrollIntoView({ block: "start" });
  }, [loc.hash]);

  return (
    <div>
      <PageHeader title="Settings and help" lede="Display, notifications, privacy controls, and guidance for getting a good signal." />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-8 lg:grid-cols-[200px_minmax(0,1fr)]">
        <nav aria-label="Settings sections" className="hidden lg:block">
          <ul className="sticky top-28 space-y-0.5 text-[13.5px]">
            {SECTIONS.map(([id, label]) => (
              <li key={id}>
                <a href={`#${id}`} onClick={(e) => { e.preventDefault(); document.getElementById(id)?.scrollIntoView({ behavior: "smooth" }); }} className="block rounded-md px-3 py-1.5 text-ink-2 hover:bg-surface-2 hover:text-ink">
                  {label}
                </a>
              </li>
            ))}
          </ul>
        </nav>
        <div className="max-w-3xl space-y-5">
          <AccountSection />
          <DisplaySection />
          <GoalSection />
          <NotificationSection />
          <PrivacySection />
          <FitSection />
          <TroubleshootingSection />
          <AboutSection />
        </div>
      </div>
    </div>
  );
}

function Section({ id, title, sub, children }: { id: string; title: string; sub?: string; children: React.ReactNode }) {
  return (
    <Panel aria-labelledby={`${id}-h`} className="scroll-mt-28">
      <div id={id} className="scroll-mt-28" />
      <PanelHeader id={`${id}-h`} title={title} sub={sub} />
      <div className="px-5 pb-5">{children}</div>
    </Panel>
  );
}

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line py-3 first:border-t-0">
      <div>
        <div className="text-[14px] font-medium text-ink">{label}</div>
        {hint && <div className="text-[13px] text-ink-3">{hint}</div>}
      </div>
      {children}
    </div>
  );
}

/** Who this browser is to the gateway, and (with administration) every browser enrolled with it. */
function AccountSection() {
  const { source, session, signOut } = useApp();
  const qc = useQueryClient();
  const admin = Boolean(session?.scopes.includes("admin"));
  const clients = useQuery({ queryKey: ["auth-clients"], queryFn: () => source.rest.list_auth_clients(), enabled: source.kind === "http" && admin });
  const revoke = useMutation({ mutationFn: (id: string) => source.rest.revoke_auth_client(id), onSuccess: () => qc.invalidateQueries({ queryKey: ["auth-clients"] }) });
  const [pending, setPending] = useState<AuthClient | null>(null);
  if (source.kind === "mock")
    return (
      <Section id="account" title="Account" sub="Demonstration: a fictional participant, signed in without a gateway.">
        <Row label="Signed in as" hint="Fictional; no account exists.">
          <Button size="sm" onClick={() => signOut("user")}>Sign out</Button>
        </Row>
      </Section>
    );
  return (
    <Section id="account" title="Account" sub="The gateway on this computer has one identity, the participant. Each browser that signs in is an enrolled client of it.">
      <Row label={session?.clientLabel ?? "This browser"} hint={`Can ${(session?.scopes ?? []).join(", ")}. The session renews itself while the gateway's cookie is valid.`}>
        <Button size="sm" onClick={() => signOut("user")}>Sign out</Button>
      </Row>
      {!admin ? (
        <p className="border-t border-line pt-3 text-[13px] leading-5 text-ink-3">To remove devices, revoke other browsers or change retention, sign out and enrol again with “Also let this browser administer the gateway”. The gateway console shows that request beside the code.</p>
      ) : clients.isLoading ? (
        <Skeleton className="h-24" />
      ) : clients.error ? (
        <ErrorNotice error={clients.error} onRetry={() => clients.refetch()} />
      ) : (
        <>
          <h3 className="mt-3 mb-1 text-[13px] font-semibold text-ink">Browsers enrolled with this gateway</h3>
          {revoke.error && <ErrorNotice error={revoke.error} />}
          <ul className="divide-y divide-line border-t border-line">
            {(clients.data ?? []).map((c) => (
              <li key={c.client_id} className="flex flex-wrap items-center justify-between gap-3 py-3 text-[13.5px]">
                <span className="min-w-0">
                  <span className="font-medium text-ink">{c.label}</span>
                  <span className="block text-[12px] text-ink-3">
                    {c.state === "active" ? `Active, last renewed ${dateTime(c.refreshed_at)}` : c.state === "revoked" ? `Revoked (${humanize(c.revoke_reason ?? "revoked").toLowerCase()})` : "Expired"}. {c.scopes.join(", ")}. {c.origin}
                  </span>
                </span>
                {c.state === "active" && (
                  <Button size="sm" variant="danger" disabled={revoke.isPending} onClick={() => setPending(c)}>
                    Revoke
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      <Dialog
        open={pending !== null}
        onClose={() => setPending(null)}
        title={`Revoke “${pending?.label ?? ""}”?`}
        footer={
          <Button variant="danger" onClick={() => { if (pending) revoke.mutate(pending.client_id); setPending(null); }}>
            Revoke
          </Button>
        }
      >
        <p className="text-[14px] leading-6 text-ink-2">That browser is signed out and must enrol again with a new code from the gateway console. If it is this browser, you are signed out too.</p>
      </Dialog>
    </Section>
  );
}

function DisplaySection() {
  const { prefs, setPrefs } = useApp();
  return (
    <Section id="display" title="Display" sub="Stored on this device only.">
      <Row label="Theme">
        <Segmented label="Theme" value={prefs.theme} onChange={(theme) => setPrefs({ theme })} options={[{ value: "system", label: "System" }, { value: "light", label: "Light" }, { value: "dark", label: "Dark" }]} />
      </Row>
      <Row label="Motion" hint="Reduce animation in charts and transitions.">
        <Segmented label="Motion" value={prefs.motion} onChange={(motion) => setPrefs({ motion })} options={[{ value: "system", label: "Follow system" }, { value: "reduced", label: "Reduce" }]} />
      </Row>
      <Row label="Temperature unit" hint="Skin temperature is diagnostics only.">
        <Segmented label="Temperature unit" value={prefs.temperatureUnit} onChange={(temperatureUnit) => setPrefs({ temperatureUnit })} options={[{ value: "celsius", label: "°C" }, { value: "fahrenheit", label: "°F" }]} />
      </Row>
      <Row label="Time format">
        <Segmented label="Time format" value={prefs.timeFormat} onChange={(timeFormat) => setPrefs({ timeFormat })} options={[{ value: "24h", label: "24-hour" }, { value: "12h", label: "12-hour" }]} />
      </Row>
    </Section>
  );
}

function GoalSection() {
  const { prefs, setPrefs } = useApp();
  return (
    <Section id="goal" title="Wear-time goal" sub="A target for hours of valid windows per day. There are no stress-score targets.">
      <Row label="Daily valid wear time" hint={`${prefs.wearGoalHours} hours`}>
        <input type="range" min={0.5} max={8} step={0.5} value={prefs.wearGoalHours} onChange={(e) => setPrefs({ wearGoalHours: Number(e.target.value) })} aria-label="Daily valid wear-time goal in hours" className="w-56 accent-[var(--teal)]" />
      </Row>
    </Section>
  );
}

const KINDS: { kind: AppNotification["kind"]; label: string; hint: string }[] = [
  { kind: "connection", label: "Connection", hint: "Link lost and restored." },
  { kind: "calibration", label: "Calibration", hint: "Accepted or rejected." },
  { kind: "signal_quality", label: "Signal quality", hint: "Windows withheld for contact or quality." },
  { kind: "device_health", label: "Device health", hint: "Battery low, faults." },
  { kind: "model_alert", label: "Model pattern", hint: "The wearable signalled a pattern resembling a laboratory stressor response." },
];

function NotificationSection() {
  const { source } = useApp();
  const qc = useQueryClient();
  // Notification preferences are a planned gateway operation (not served yet): backend mode does not ask for them.
  const q = useQuery({ queryKey: ["preferences"], queryFn: () => source.rest.get_preferences(), enabled: source.kind === "mock" });
  const m = useMutation({
    mutationFn: (p: Preferences) => source.rest.replace_preferences(p, p.revision),
    onSuccess: (p) => qc.setQueryData(["preferences"], p),
    onError: (e) => {
      if (e instanceof ApiError && e.code === "precondition_failed") qc.invalidateQueries({ queryKey: ["preferences"] });
    },
  });
  const p = q.data;
  return (
    <Section id="notifications" title="Notifications" sub="Messages in this app. They never change the wearable's own vibration alert.">
      {source.kind === "http" ? (
        <p className="text-[13.5px] leading-5 text-ink-2">Notification preferences are not served by the gateway yet, so there is nothing to switch on or off here. The wearable's events are listed under Alerts and events.</p>
      ) : q.isLoading ? (
        <Skeleton className="h-48" />
      ) : q.error ? (
        <ErrorNotice error={q.error} onRetry={() => q.refetch()} />
      ) : p ? (
        <>
          {m.error && <div className="mb-2"><ErrorNotice error={m.error} /></div>}
          <div className="divide-y divide-line">
            {KINDS.map((k) => (
              <Switch key={k.kind} label={k.label} description={k.hint} checked={p.notifications.enabled[k.kind]} disabled={m.isPending} onChange={(v) => m.mutate({ ...p, notifications: { ...p.notifications, enabled: { ...p.notifications.enabled, [k.kind]: v } } })} />
            ))}
          </div>
          <p className="mt-2 text-[12.5px] text-ink-3 tabular">Saved to the gateway, revision {p.revision}.</p>
        </>
      ) : null}
    </Section>
  );
}

const CONSENT_TEXT: Record<ConsentPurpose, { label: string; hint: string }> = {
  local_storage: { label: "Store records on the gateway", hint: "Needed to keep sessions after they end." },
  analytics: { label: "Session analytics", hint: "Coverage, pattern shares and trends. Withdrawing hides them." },
  export: { label: "Export", hint: "Create downloadable copies of your records." },
};

function PrivacySection() {
  const { source, signOut, session } = useApp();
  const qc = useQueryClient();
  const admin = source.kind === "mock" || Boolean(session?.scopes.includes("admin"));
  const consents = useQuery({ queryKey: ["consents"], queryFn: () => source.rest.list_consents() });
  const summary = useQuery({ queryKey: ["privacy"], queryFn: () => source.rest.get_privacy_summary() });
  const toggle = useMutation({
    mutationFn: ({ purpose, on }: { purpose: ConsentPurpose; on: boolean }) => (on ? source.rest.grant_consent({ purpose, policy_version: consents.data?.find((c) => c.purpose === purpose)?.policy_version ?? "" }) : source.rest.withdraw_consent(purpose)),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["consents"] });
      qc.invalidateQueries({ queryKey: ["trends"] });
      qc.invalidateQueries({ queryKey: ["analytics"] });
    },
  });
  const retention = useMutation({ mutationFn: (d: number | null) => source.rest.replace_retention(d), onSuccess: (s) => qc.setQueryData(["privacy"], s) });
  const [deleting, setDeleting] = useState(false);
  const [confirm, setConfirm] = useState("");
  const [del, setDel] = useState<DeletionRequest | null>(null);
  const create = useMutation({ mutationFn: () => source.rest.create_deletion_request({ scope: "all_personal_data", target_id: null, confirm: true }), onSuccess: setDel });
  useEffect(() => {
    if (!del || del.status === "completed" || del.status === "failed") return;
    const t = setTimeout(() => source.rest.get_deletion_request(del.deletion_id).then(setDel), 600);
    return () => clearTimeout(t);
  }, [del, source]);
  useEffect(() => {
    if (del?.status === "completed") qc.invalidateQueries();
  }, [del, qc]);

  return (
    <Section id="privacy" title="Privacy and data" sub="The gateway is the authority for access and storage; these controls ask it to act.">
      {consents.data ? (
        <div className="divide-y divide-line">
          {consents.data.map((c) => (
            <Switch key={c.purpose} label={CONSENT_TEXT[c.purpose].label} description={`${CONSENT_TEXT[c.purpose].hint} ${c.changed_at ? `Changed ${date(c.changed_at)}.` : "Not asked yet."}`} checked={c.status === "granted"} disabled={toggle.isPending} onChange={(on) => toggle.mutate({ purpose: c.purpose, on })} />
          ))}
        </div>
      ) : (
        <Skeleton className="h-32" />
      )}
      <h3 className="mt-5 mb-1 text-[13px] font-semibold text-ink">What the gateway holds</h3>
      {summary.data ? (
        <KeyValues
          rows={[
            ["Devices", String(summary.data.devices)],
            ["Sessions", String(summary.data.sessions)],
            ["Records", summary.data.records.toLocaleString()],
            ["Oldest record", date(summary.data.oldest_record_at)],
            ["Storage used", bytes(summary.data.storage_bytes)],
            ["Encryption at rest", humanize(summary.data.encryption_at_rest)],
          ]}
        />
      ) : (
        <Skeleton className="h-40" />
      )}
      <Row label="Keep records for" hint={admin ? "Older records are deleted by the gateway." : "Changing it needs a browser enrolled with administration (see Account)."}>
        {retention.error && <ErrorNotice error={retention.error} />}
        <fieldset disabled={!admin || retention.isPending} className="disabled:opacity-60">
        <Segmented
          label="Retention"
          value={String(summary.data?.retention.records_days ?? "none")}
          onChange={(v) => retention.mutate(v === "none" ? null : Number(v))}
          options={[
            { value: "30", label: "30 days" },
            { value: "90", label: "90 days" },
            { value: "365", label: "1 year" },
            { value: "none", label: "Until deleted" },
          ]}
        />
        </fieldset>
      </Row>
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-[var(--radius-sm)] border border-red/30 bg-red-soft/40 p-4">
        <div>
          <div className="text-[14px] font-medium text-ink">Delete all personal data</div>
          <div className="text-[13px] text-ink-3">{source.kind === "http" ? "Deletion requests are not served by the gateway yet. Until then the gateway's own storage tools remove data (backend README, storage commands)." : "Removes devices, sessions, records and exports from the gateway, and clears this app's cache."}</div>
        </div>
        <Button variant="danger" onClick={() => setDeleting(true)} disabled={source.kind === "http"}>
          {source.kind === "http" ? "Not served yet" : "Delete all data"}
        </Button>
      </div>
      <Dialog
        open={deleting}
        onClose={() => { setDeleting(false); setConfirm(""); setDel(null); create.reset(); }}
        title="Delete all personal data?"
        footer={
          del?.status === "completed" ? (
            <Button variant="primary" onClick={() => signOut("user")}>Sign out</Button>
          ) : (
            <Button variant="danger" disabled={confirm !== "DELETE" || create.isPending || Boolean(del)} onClick={() => create.mutate()}>
              {del ? "Deleting…" : "Delete permanently"}
            </Button>
          )
        }
      >
        {del ? (
          <div aria-live="polite">
            <Notice tone={del.status === "completed" ? "teal" : "quiet"} title={del.status === "completed" ? "Deleted" : `Deletion ${humanize(del.status).toLowerCase()}`}>
              {del.status === "completed" ? "The gateway reports all personal data removed. Cached data in this app has been dropped." : "The gateway is removing records and exports."}
            </Notice>
          </div>
        ) : (
          <div className="space-y-3 text-[14px] leading-6 text-ink-2">
            <p>This cannot be undone. The wearable itself is not changed; its pairing stays in your operating system until you remove it there.</p>
            {create.error && <ErrorNotice error={create.error} />}
            <label className="block">
              <span className="text-[13px] font-medium text-ink">Type DELETE to confirm</span>
              <input value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" className="mt-1.5 h-11 w-full rounded-[var(--radius-sm)] border border-line-strong bg-surface px-3 text-[14px] text-ink" />
            </label>
          </div>
        )}
      </Dialog>
    </Section>
  );
}

function FitSection() {
  return (
    <Section id="fit" title="Fit and contact" sub="Most withheld windows come from contact. These steps fix the common causes.">
      <ol className="space-y-3 text-[14px] leading-6 text-ink-2">
        {[
          ["Seat the sensor window flat on the inside of the wrist.", "The optical pulse sensor needs steady skin contact and little ambient light."],
          ["Tighten the strap one notch beyond comfortable-loose.", "Too loose lets light in and the sensor slide; too tight can saturate the signal."],
          ["Make sure both EDA electrodes touch the skin.", "A flat or very low skin-conductance signal usually means an electrode has lifted. A gel pad helps on dry skin."],
          ["Keep the wrist still when you want a reading.", "Movement degrades pulse detection; the model was trained on seated conditions."],
          ["Recalibrate after re-placing the electrodes.", "The model compares windows with your calibrated baseline."],
        ].map(([t, d], i) => (
          <li key={t} className="flex gap-3">
            <span className="grid size-6 shrink-0 place-items-center rounded-full bg-surface-2 text-[12px] font-semibold text-ink tabular">{i + 1}</span>
            <span>
              <span className="font-medium text-ink">{t}</span> {d}
            </span>
          </li>
        ))}
      </ol>
    </Section>
  );
}

function TroubleshootingSection() {
  return (
    <Section id="troubleshooting" title="Troubleshooting">
      <Disclosure summary="The app says “Gateway unreachable”">The app cannot reach the local gateway process. Check that the gateway is running on this computer and that you opened the app from the address the gateway prints at start-up. The wearable may still be running; anything it measured while the gateway was down is not recorded.</Disclosure>
      <Disclosure summary="The wearable keeps reconnecting">Keep it within a few metres of the gateway computer and away from metal surfaces. The gateway retries up to 8 times; after that use “Pair a device” on the Device screen. Periods without a link cannot be recovered because the wearable does not buffer records.</Disclosure>
      <Disclosure summary="Every window says “withheld”">Read the reason on the Live screen. Contact reasons (pulse contact, flat EDA) are fixed by adjusting fit. “Not calibrated” means you need to calibrate on the wearable.</Disclosure>
      <Disclosure summary="The device is “not supported”">The gateway refused the device's identity, for example retired Rev C firmware or a different model. Flash firmware 0.6.0 for the P4 perfboard. Retrying without changing the firmware gives the same result.</Disclosure>
      <Disclosure summary="Why is there no battery percentage?">The battery reading is an uncalibrated voltage. Converting it to a percentage would invent precision the hardware does not have, so the app shows millivolts and a coarse state.</Disclosure>
      <Disclosure summary="Why can't I dismiss or trigger the vibration from the app?">The wearable decides its alert locally under a safety policy. Remote motor control and remote calibration are deliberately not offered.</Disclosure>
      <Disclosure summary="I was signed out">Access credentials are held in memory only and expire. Sign in again; nothing is lost on the gateway.</Disclosure>
    </Section>
  );
}

function AboutSection() {
  const { source } = useApp();
  return (
    <Section id="about" title="About AURALIS">
      <p className="text-[14px] leading-6 text-ink-2">
        AURALIS is a research prototype from the Department of Medical Electronics Engineering, Dayananda Sagar College of Engineering, Bengaluru. It indicates stress-like physiological patterns resembling a laboratory stressor response. It does not diagnose any condition, and it is not a medical device.
      </p>
      <KeyValues
        className="mt-4"
        rows={[
          ["App", `0.6.0, ${source.kind === "mock" ? "demonstration (simulated data)" : "backend mode (local gateway)"}`],
          ["Contract baseline", "main @ 8172814"],
          ["Hardware", "Perfboard P4, hardware code 4"],
          ["Firmware", "0.6.0"],
          ["BLE protocol", "1.3"],
          ["Reference client", "1.2.0"],
        ]}
      />
    </Section>
  );
}
