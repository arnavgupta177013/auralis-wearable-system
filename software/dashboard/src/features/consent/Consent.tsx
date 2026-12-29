import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BarChart3, Database, FileOutput, Lock, ShieldCheck } from "lucide-react";
import { useApp } from "../../state/context";
import { Button, Dialog, ErrorNotice, KeyValues, Notice, Panel, PanelHeader, Skeleton, cx } from "../../components/ui";
import { dateTime } from "../../lib/format";
import type { ConsentPurpose, ConsentRecord } from "../../domain/contracts";
import catalogue from "../../data/catalogue/consent-notices.json";

/** Notice texts bundled with the application, looked up by the version in force (contracts/catalogue). */
const NOTICES = new Map<string, string>(catalogue.notices.map((n) => [n.policy_version, n.text]));

const PURPOSE: Record<ConsentPurpose, { title: string; icon: typeof Database; needed: string }> = {
  local_storage: { title: "Store what the wearable sends", icon: Database, needed: "Needed to connect the wearable and keep recordings." },
  analytics: { title: "Summarise recordings", icon: BarChart3, needed: "Needed for episode summaries and trends." },
  export: { title: "Export to a file", icon: FileOutput, needed: "Exports are not available in this build; your choice is only recorded." },
};

/**
 * Consent, following frontend-privacy-consent-integration.md: three purposes, each decided on its own, with the
 * notice shown in full before asking. Agreeing is never preselected and refusing is as easy as agreeing. A failed
 * request is reconciled by reading list_consents again, never by repeating the decision.
 */
export function Consent() {
  const { source } = useApp();
  const qc = useQueryClient();
  const consents = useQuery({ queryKey: ["consents"], queryFn: () => source.rest.list_consents() });
  const summary = useQuery({ queryKey: ["privacy"], queryFn: () => source.rest.get_privacy_summary() });
  const [confirmWithdraw, setConfirmWithdraw] = useState<ConsentPurpose | null>(null);
  const [unconfirmed, setUnconfirmed] = useState<ConsentPurpose | null>(null);

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["consents"] });
    qc.invalidateQueries({ queryKey: ["privacy"] });
    qc.invalidateQueries({ queryKey: ["analytics"] });
    qc.invalidateQueries({ queryKey: ["features"] }); // what the gateway serves depends on these decisions
    qc.invalidateQueries({ queryKey: ["gateway-range"] });
  };
  const decide = useMutation({
    mutationFn: ({ c, agree }: { c: ConsentRecord; agree: boolean }) => (agree ? source.rest.grant_consent({ purpose: c.purpose, policy_version: c.policy_version }) : source.rest.withdraw_consent(c.purpose)),
    onSuccess: () => {
      setUnconfirmed(null);
      refresh();
    },
    onError: (_e, v) => {
      // Do not repeat the decision: read the list again and show what it says.
      setUnconfirmed(v.c.purpose);
      refresh();
    },
  });

  return (
    <div>
      <div className="mb-7 max-w-[66ch]">
        <h1 className="font-serif text-[34px] leading-[1.06] tracking-[-0.015em] text-ink sm:text-[44px]">Consent</h1>
        <p className="mt-3 text-[15px] leading-6 text-ink-2">Each purpose is decided on its own and applies to everything on this gateway. Signing in is not consent. You can change any decision at any time.</p>
      </div>

      <Notice tone="amber" title="Draft wording">
        These notices are technical drafts. They are not yet approved by the project owner, a legal adviser or an ethics committee, and agreeing here is not consent to take part in a research study.
      </Notice>

      <div className="mt-5 space-y-4">
        {consents.isLoading ? (
          <Skeleton className="h-64" />
        ) : consents.error ? (
          <ErrorNotice error={consents.error} onRetry={() => consents.refetch()} />
        ) : (
          (consents.data ?? []).map((c) => (
            <PurposeCard
              key={c.purpose}
              c={c}
              busy={decide.isPending && decide.variables?.c.purpose === c.purpose}
              unconfirmed={unconfirmed === c.purpose}
              onAgree={() => decide.mutate({ c, agree: true })}
              onRefuse={() => (c.status === "granted" ? setConfirmWithdraw(c.purpose) : decide.mutate({ c, agree: false }))}
            />
          ))
        )}
      </div>

      <Panel className="mt-6" aria-labelledby="held">
        <PanelHeader id="held" title="What the gateway holds" sub="Counted on this computer by the gateway. Nothing is sent anywhere else." />
        <div className="grid grid-cols-[minmax(0,1fr)] gap-6 px-5 pb-6 sm:px-6 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          {summary.data ? (
            <>
              <div className="grid grid-cols-3 content-start gap-3">
                {[
                  ["Devices", summary.data.devices],
                  ["Recordings", summary.data.sessions],
                  ["Records", summary.data.records],
                ].map(([k, v]) => (
                  <div key={k} className="rounded-[18px] bg-surface-2 p-4">
                    <div className="text-[12.5px] text-ink-3">{k}</div>
                    <div className="figure mt-1 text-[28px] leading-none text-ink">{Number(v).toLocaleString()}</div>
                  </div>
                ))}
              </div>
              <KeyValues
                rows={[
                  ["Oldest record", summary.data.oldest_record_at ? dateTime(summary.data.oldest_record_at) : "None"],
                  ["Database size", summary.data.storage_bytes >= 1048576 ? `${(summary.data.storage_bytes / 1048576).toFixed(1)} MB` : `${Math.round(summary.data.storage_bytes / 1024)} KB`],
                  [
                    "Encryption",
                    summary.data.encryption_at_rest === "application_encrypted" ? (
                      <span key="e" className="inline-flex items-center gap-1.5">
                        <Lock className="size-3.5" aria-hidden /> Encrypted by the gateway
                      </span>
                    ) : (
                      "Not encrypted"
                    ),
                  ],
                  ["Keep recordings", summary.data.retention.records_days === null ? "Until you delete them" : `${summary.data.retention.records_days} days`],
                ]}
              />
            </>
          ) : summary.error ? (
            <ErrorNotice error={summary.error} onRetry={() => summary.refetch()} />
          ) : (
            <Skeleton className="h-28 md:col-span-2" />
          )}
        </div>
        <p className="border-t border-line px-5 py-4 text-[12.5px] leading-5 text-ink-3 sm:px-6">
          Encrypted backups on this computer (at most 3) keep what they held when they were made, including recordings deleted since, until newer backups replace them. The counts above do not include them. Changing the retention period is a gateway setting and is not part of this build.
        </p>
      </Panel>

      <WithdrawDialog
        purpose={confirmWithdraw}
        onClose={() => setConfirmWithdraw(null)}
        onConfirm={() => {
          const c = consents.data?.find((x) => x.purpose === confirmWithdraw);
          if (c) decide.mutate({ c, agree: false });
          setConfirmWithdraw(null);
        }}
      />
    </div>
  );
}

function PurposeCard({ c, busy, unconfirmed, onAgree, onRefuse }: { c: ConsentRecord; busy: boolean; unconfirmed: boolean; onAgree: () => void; onRefuse: () => void }) {
  const meta = PURPOSE[c.purpose];
  const text = NOTICES.get(c.policy_version);
  const again = c.status === "not_asked" && c.changed_at !== null;
  const status =
    c.status === "granted"
      ? { label: `Allowed since ${dateTime(c.changed_at!)}`, cls: "bg-teal-soft text-teal-ink" }
      : c.status === "withdrawn"
        ? { label: `Not allowed since ${dateTime(c.changed_at!)}`, cls: "bg-quiet-soft text-ink-2" }
        : again
          ? { label: "Please decide again", cls: "bg-amber-soft text-amber" }
          : { label: "Not decided yet", cls: "bg-brand-soft text-brand" };
  return (
    <section aria-labelledby={`p-${c.purpose}`} className="card rounded-[var(--radius-md)] p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <span className="grid size-11 shrink-0 place-items-center rounded-full bg-brand-soft text-brand">
            <meta.icon className="size-5" aria-hidden />
          </span>
          <div>
            <h2 id={`p-${c.purpose}`} className="font-serif text-[21px] leading-tight text-ink">
              {meta.title}
            </h2>
            <p className="mt-1 text-[13px] text-ink-3">{meta.needed}</p>
          </div>
        </div>
        <span className={cx("rounded-full px-3 py-1 text-[12.5px] font-medium", status.cls)} aria-live="polite">
          {busy ? "Saving…" : status.label}
        </span>
      </div>

      {text ? (
        <>
          <p className="mt-4 max-w-[78ch] text-[14.5px] leading-6 text-ink">{text}</p>
          <p className="mt-2 text-[12px] text-ink-3">Notice {c.policy_version}</p>
          {again && <p className="mt-3 text-[13.5px] text-amber">An earlier decision ended because the notice changed or a backup was restored. Please read the notice and decide again.</p>}
          {unconfirmed && (
            <div className="mt-4">
              <Notice tone="amber" title="Not confirmed">
                The gateway did not confirm this decision. The status shown is what it reports now; decide again if it is not what you chose.
              </Notice>
            </div>
          )}
          <div className="mt-5 flex flex-wrap gap-2">
            {c.status === "granted" ? (
              <Button onClick={onRefuse} disabled={busy}>
                Withdraw consent
              </Button>
            ) : c.status === "withdrawn" ? (
              <Button onClick={onAgree} disabled={busy}>
                <ShieldCheck className="size-4" aria-hidden />I agree
              </Button>
            ) : (
              <>
                <Button onClick={onAgree} disabled={busy}>
                  I agree
                </Button>
                <Button onClick={onRefuse} disabled={busy}>
                  I don't agree
                </Button>
              </>
            )}
          </div>
        </>
      ) : (
        <div className="mt-4">
          <Notice tone="amber" title="This app needs an update">
            The gateway uses notice {c.policy_version}, whose text this version of the app does not have. Update the app before deciding.
          </Notice>
        </div>
      )}
    </section>
  );
}

function WithdrawDialog({ purpose, onClose, onConfirm }: { purpose: ConsentPurpose | null; onClose: () => void; onConfirm: () => void }) {
  const storage = purpose === "local_storage";
  return (
    <Dialog
      open={purpose !== null}
      onClose={onClose}
      title={storage ? "Stop storing what the wearable sends?" : purpose === "analytics" ? "Stop summarising recordings?" : "Withdraw export consent?"}
      footer={
        <>
          <Button onClick={onClose}>Keep consent</Button>
          <Button variant="primary" onClick={onConfirm}>
            Withdraw
          </Button>
        </>
      }
    >
      {storage ? (
        <ul className="list-disc space-y-2 pl-5 text-[14px] leading-6 text-ink-2">
          <li>Recording stops on every device straight away.</li>
          <li>What the wearable sends from then on is lost, because the wearable keeps no history.</li>
          <li>Recordings already stored stay, and you can still open them. Withdrawing deletes nothing.</li>
          <li>If you agree again later, the wearable stays disconnected until you connect it again, and the time in between remains a gap.</li>
        </ul>
      ) : purpose === "analytics" ? (
        <p className="text-[14px] leading-6 text-ink-2">Episode summaries and trends will be refused. The stored recordings stay and can still be opened.</p>
      ) : (
        <p className="text-[14px] leading-6 text-ink-2">Exports will be refused. Exports are not available in this build, so nothing changes today.</p>
      )}
    </Dialog>
  );
}
