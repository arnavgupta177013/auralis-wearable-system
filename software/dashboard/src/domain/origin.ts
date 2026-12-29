/**
 * How to label where the values on screen come from. The label follows the records' own provenance
 * (`provenance.origin`, set by the gateway) and the build's data mode; it is never assumed.
 */
import type { DataOrigin } from "./contracts";

export interface OriginLabel {
  /** Short chip text. */
  chip: string;
  /** One line for the strip at the top of the app. */
  line: string;
  /** "sand" for anything that is not a measurement from a wearable, "teal" for device data. */
  tone: "sand" | "teal" | "quiet";
}

export function originLabel(mode: "mock" | "http", origin: DataOrigin | null, bench: { diagnosticBuild: boolean; benchOnly: boolean } = { diagnosticBuild: false, benchOnly: false }): OriginLabel {
  if (mode === "mock") return { chip: "Simulated data", line: "The backend cannot reach the prototype yet, so every value is simulated.", tone: "sand" };
  if (origin === "device_live" && bench.benchOnly)
    return { chip: "Bench data", line: "Measured by the wearable's sensors on the bench (bench-only firmware, test fixtures; never a person). Not physiological data, not validated.", tone: "sand" };
  if (origin === "device_live" && bench.diagnosticBuild)
    return { chip: "Diagnostic build", line: "From the wearable's diagnostic firmware through the local gateway: bench use only, not validated, not a diagnosis.", tone: "sand" };
  switch (origin) {
    case "simulated":
      return { chip: "Simulated data", line: "Connected to the local gateway. These records come from the gateway's simulator, not from a wearable.", tone: "sand" };
    case "device_synthetic":
      return { chip: "Synthetic bench data", line: "A wearable is sending SYNTHETIC-flagged fixture data through the gateway: bench use only, not a measurement.", tone: "sand" };
    case "device_live":
      return { chip: "Device data", line: "Records from the registered wearable, through the local gateway. Research prototype: not validated, not a diagnosis.", tone: "teal" };
    default:
      return { chip: "No device data", line: "Connected to the local gateway. No device records have arrived yet, so no values are shown.", tone: "quiet" };
  }
}
