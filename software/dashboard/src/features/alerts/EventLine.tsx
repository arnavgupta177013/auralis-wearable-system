import type { EventRow } from "../../state/stream";
import { CALIBRATION_FLAGS, FAULTS, INTERLOCKS, RELIABILITY_STATES, describe } from "../../domain/codes";
import { age, humanize } from "../../lib/format";
import type { Tone } from "../../domain/codes";
import { cx } from "../../components/ui";

export function eventText(row: EventRow): { title: string; detail: string; tone: Tone } {
  const e = row.event;
  switch (e.kind) {
    case "alert_state":
      return {
        title: `Wearable alert: ${humanize(e.from_state).toLowerCase()} to ${humanize(e.to_state).toLowerCase()}`,
        detail:
          e.to_state === "active"
            ? "The wearable's alert policy activated on a pattern resembling a laboratory stressor response. Motor output is commanded, not verified."
            : e.to_state === "inhibited"
              ? "The model signalled a pattern but the wearable was not permitted to vibrate."
              : e.to_state === "cooldown"
                ? "Alert ended; the wearable waits before it may alert again."
                : "No active alert.",
        tone: e.to_state === "active" ? "amber" : e.to_state === "inhibited" ? "red" : "quiet",
      };
    case "reliability_state":
      return { title: `Device state: ${RELIABILITY_STATES[e.to_state].label.toLowerCase()}`, detail: `From ${RELIABILITY_STATES[e.from_state].label.toLowerCase()}. ${RELIABILITY_STATES[e.to_state].detail}`, tone: RELIABILITY_STATES[e.to_state].tone };
    case "calibration":
      return {
        title: `Calibration ${e.outcome}`,
        detail: e.flags.length ? e.flags.map((f) => describe(CALIBRATION_FLAGS, f).title).join("; ") : e.outcome === "accepted" ? "Baseline stored on the wearable." : "No flags reported.",
        tone: e.outcome === "accepted" ? "teal" : "amber",
      };
    case "calibration_invalidated":
      return { title: "Calibration invalidated", detail: humanize(e.reason), tone: "amber" };
    case "faults":
      return {
        title: e.raised.length ? `Fault raised: ${e.raised.map((f) => describe(FAULTS, f).title).join(", ")}` : `Fault cleared: ${e.cleared.map((f) => describe(FAULTS, f).title).join(", ") || "none"}`,
        detail: e.raised.length ? describe(FAULTS, e.raised[0]!).action ?? "" : "The device reports the fault is no longer active.",
        tone: e.raised.length ? "red" : "teal",
      };
    case "power_interlock":
      return { title: e.active ? "Power interlock engaged" : "Power interlock released", detail: e.reasons.map((r) => describe(INTERLOCKS, r).title).join(", ") || "No reasons reported.", tone: e.active ? "amber" : "teal" };
    case "button":
      return { title: "Event button pressed", detail: `Marker ${e.button_seq} (${e.semantics}).`, tone: "quiet" };
    case "actuator_fault":
      return { title: "Motor output fault", detail: humanize(e.fault), tone: "red" };
  }
}

export function EventLine({ row, now }: { row: EventRow; now: number }) {
  const t = eventText(row);
  return (
    <li className="grid grid-cols-[12px_minmax(0,1fr)_auto] gap-3 border-t border-line py-3 first:border-t-0">
      <span className={cx("mt-1.5 size-2 rounded-full", t.tone === "teal" ? "bg-teal" : t.tone === "amber" ? "bg-amber" : t.tone === "red" ? "bg-red" : "bg-quiet")} aria-hidden />
      <div className="min-w-0">
        <div className="text-[14px] font-medium text-ink">{t.title}</div>
        {t.detail && <p className="mt-0.5 text-[13px] leading-5 text-ink-3">{t.detail}</p>}
      </div>
      <time className="text-[12.5px] whitespace-nowrap text-ink-3 tabular" dateTime={row.at}>
        {age(row.at, now)}
      </time>
    </li>
  );
}
