import { useQuery } from "@tanstack/react-query";
import type { UsbRawSamples } from "../domain/contracts";
import { useApp, useNow } from "./context";

/** Said wherever this rate stands in for the heart rate of a valid window. */
export const SENSOR_BEAT_NOTE = "Live from the pulse sensor. Not calibrated or validated";

/** The bench link's current beat rate, or null when it is not connected, older than 5 s, or refused by the firmware. */
export function currentBeat(d: UsbRawSamples | undefined, now: number): number | null {
  const last = d?.samples.at(-1);
  if (!d?.enabled || !d.connected || !last || now - Date.parse(last.received_at) >= 5000) return null;
  return last.beat_bpm;
}

/** The live beat rate for display while the wearable withholds its windows. Never a window value: it is not charted,
 *  stored or used for the stress-like pattern. */
export function useSensorBeat(): number | null {
  const { source } = useApp();
  const now = useNow();
  const q = useQuery({ queryKey: ["usb-raw"], queryFn: () => source.rest.list_usb_raw_samples(), refetchInterval: 2000, enabled: source.kind === "http" });
  return currentBeat(q.data, now);
}
