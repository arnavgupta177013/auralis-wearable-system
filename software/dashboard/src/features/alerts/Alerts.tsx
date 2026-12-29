import { StaleStatusNotice } from "../../components/StaleStatus";
import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useApp, useNow, useStream } from "../../state/context";
import { Button, KeyValues, PageHeader, Panel, PanelHeader, Pill, Segmented, cx } from "../../components/ui";
import { GAP_KINDS, INHIBITS, describe } from "../../domain/codes";
import { age, clock, duration, humanize } from "../../lib/format";
import { eventText } from "./EventLine";
import { NOTIFICATION_TEXT } from "./notificationText";
import type { Tone } from "../../domain/codes";

type Filter = "all" | "alert" | "state" | "faults" | "gaps";

interface Line {
  key: string;
  at: string;
  title: string;
  detail: string;
  tone: Tone;
  group: Exclude<Filter, "all">;
}

export function Alerts() {
  const now = useNow();
  const { source, prefs } = useApp();
  const qc = useQueryClient();
  const events = useStream((s) => s.events);
  const gaps = useStream((s) => s.gaps);
  const st = useStream((s) => s.status);
  const [filter, setFilter] = useState<Filter>("all");
  // App notifications are a planned gateway operation (not served yet): backend mode does not ask for them.
  const notes = useQuery({ queryKey: ["notifications"], queryFn: () => source.rest.list_notifications(), refetchInterval: 4000, enabled: source.kind === "mock" });

  const lines = useMemo<Line[]>(() => {
    const ev: Line[] = events.map((e) => {
      const t = eventText(e);
      const group: Line["group"] = e.event.kind === "alert_state" ? "alert" : e.event.kind === "faults" || e.event.kind === "actuator_fault" || e.event.kind === "power_interlock" ? "faults" : "state";
      return { key: e.key, at: e.at, ...t, group };
    });
    const gp: Line[] = gaps.map((g) => {
      const t = describe(GAP_KINDS, g.gap.kind);
      const extent = g.gap.device_duration_ms != null ? ` Duration ${duration(g.gap.device_duration_ms)}.` : "";
      const recs = g.gap.records_missing != null ? ` ${g.gap.records_missing} record${g.gap.records_missing === 1 ? "" : "s"} missing.` : "";
      return { key: g.key, at: g.at, title: `Data gap: ${t.title.toLowerCase()}`, detail: `${t.detail}${extent}${recs}`, tone: "quiet", group: "gaps" };
    });
    return [...ev, ...gp].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  }, [events, gaps]);
  const shown = filter === "all" ? lines : lines.filter((l) => l.group === filter);

  return (
    <div>
      <PageHeader title="Alerts and events" lede="What the wearable decided and when. The wearable's vibration alert is decided on the device by its own policy; this app can show it but cannot trigger, dismiss or delay it." />

      <StaleStatusNotice />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.6fr)]">
        <div className="space-y-5">
          <Panel aria-labelledby="al-now">
            <PanelHeader id="al-now" title="Wearable alert right now" />
            <div className="px-5 pb-5">
              {st ? (
                <>
                  <div className="mb-3 flex flex-wrap items-center gap-2">
                    <Pill tone={st.alert.state === "active" ? "amber" : st.alert.state === "inhibited" ? "red" : "quiet"} icon={false}>
                      {humanize(st.alert.state)}
                    </Pill>
                    {st.alert.cooldown_remaining_ms != null && <span className="text-[13px] text-ink-3 tabular">{duration(st.alert.cooldown_remaining_ms)} cooldown left</span>}
                  </div>
                  <KeyValues
                    rows={[
                      ["Vibration permitted", st.alert.actuator_permitted ? "Yes" : "No"],
                      ["Motor commanded", st.alert.actuator_commanded ? "Yes" : "No"],
                      ["Vibration physically verified", "No"],
                      ["Activations this boot", String(st.alert.activations)],
                      ["Rate-limited", String(st.alert.rate_limited)],
                    ]}
                  />
                  <p className="mt-3 text-[12.5px] leading-5 text-ink-3">“Commanded” means the firmware switched the motor output on. Whether the motor actually vibrated has not been measured on hardware.</p>
                </>
              ) : (
                <p className="text-[13.5px] text-ink-3">No device status received.</p>
              )}
            </div>
          </Panel>
          <Panel aria-labelledby="al-inh">
            <PanelHeader id="al-inh" title="Conditions holding the alert back" />
            <ul className="space-y-3 px-5 pb-5">
              {st?.alert.inhibit.length ? (
                st.alert.inhibit.map((i) => {
                  const t = describe(INHIBITS, i);
                  return (
                    <li key={i} className="text-[13.5px] leading-5">
                      <div className="font-medium text-ink">{t.title}</div>
                      <div className="text-ink-3">{t.detail}</div>
                    </li>
                  );
                })
              ) : (
                <li className="text-[13.5px] text-ink-3">None reported.</li>
              )}
            </ul>
          </Panel>
          <Panel aria-labelledby="al-notes">
            <PanelHeader id="al-notes" title="App notifications" sub="Messages in this app, separate from the wearable's alert." />
            <ul className="divide-y divide-line px-5 pb-3">
              {notes.data?.items.slice(0, 8).map((n) => {
                const t = NOTIFICATION_TEXT[n.code] ?? { title: humanize(n.code), detail: "" };
                return (
                  <li key={n.notification_id} className="flex items-start gap-3 py-3">
                    <div className="min-w-0 flex-1">
                      <div className={cx("text-[14px]", n.acknowledged_at ? "text-ink-2" : "font-medium text-ink")}>{t.title}</div>
                      <div className="text-[12.5px] text-ink-3 tabular">{age(n.created_at, now)}</div>
                    </div>
                    {!n.acknowledged_at && (
                      <Button size="sm" variant="ghost" onClick={() => source.rest.acknowledge_notification(n.notification_id).then(() => qc.invalidateQueries({ queryKey: ["notifications"] }))}>
                        Mark read
                      </Button>
                    )}
                  </li>
                );
              }) ?? null}
              {notes.data && notes.data.items.length === 0 && <li className="py-4 text-[13.5px] text-ink-3">No notifications.</li>}
              {source.kind === "http" && <li className="py-4 text-[13.5px] leading-5 text-ink-3">App notifications are not served by the gateway yet. The wearable's own alert and every event it sent are listed here.</li>}
            </ul>
          </Panel>
        </div>

        <Panel aria-labelledby="al-tl">
          <PanelHeader
            id="al-tl"
            title="Timeline"
            sub={`${lines.length} items this session`}
            aside={
              <Segmented
                label="Filter events"
                value={filter}
                onChange={setFilter}
                options={[
                  { value: "all", label: "All" },
                  { value: "alert", label: "Alert" },
                  { value: "state", label: "State" },
                  { value: "faults", label: "Faults" },
                  { value: "gaps", label: "Gaps" },
                ]}
              />
            }
          />
          {shown.length === 0 ? (
            <p className="px-5 pb-6 text-[13.5px] text-ink-3">Nothing in this category yet.</p>
          ) : (
            <ol className="relative px-5 pb-4">
              {shown.slice(0, 80).map((l) => (
                <li key={l.key} className="grid grid-cols-[64px_14px_minmax(0,1fr)] gap-3 py-2.5">
                  <time className="pt-0.5 text-right text-[12.5px] text-ink-3 tabular" dateTime={l.at}>
                    {clock(l.at, prefs.timeFormat, true)}
                  </time>
                  <span className="relative flex justify-center">
                    <span className="absolute inset-y-[-12px] w-px bg-line" aria-hidden />
                    <span className={cx("relative mt-1.5 size-2.5 rounded-full ring-4 ring-surface", l.tone === "teal" ? "bg-teal" : l.tone === "amber" ? "bg-amber" : l.tone === "red" ? "bg-red" : l.group === "gaps" ? "border border-dashed border-ink-3 bg-surface" : "bg-quiet")} aria-hidden />
                  </span>
                  <div className="min-w-0">
                    <div className="text-[14px] font-medium text-ink">{l.title}</div>
                    {l.detail && <p className="mt-0.5 text-[13px] leading-5 text-ink-3">{l.detail}</p>}
                  </div>
                </li>
              ))}
            </ol>
          )}
        </Panel>
      </div>
    </div>
  );
}
