import { useNow, useStream } from "../state/context";
import { effectiveFreshness } from "../state/stream";
import { age } from "../lib/format";
import { Notice } from "./ui";

/** Shown wherever device status is displayed: if status is not current, say so and give its age. */
export function StaleStatusNotice() {
  const now = useNow();
  const s = useStream((x) => x);
  if (!s.status) return null;
  const f = effectiveFreshness(s, "status", now);
  if (f === "current") return null;
  return (
    <div className="mb-5">
      <Notice tone="amber" title="Device status is not current">
        These values were last reported {age(s.lastStatusAt, now)}. They show the wearable's state at that time, not now.
      </Notice>
    </div>
  );
}
