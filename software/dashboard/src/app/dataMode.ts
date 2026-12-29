/**
 * Where the app's data comes from, decided once when the page loads and never switched behind the user's back.
 *
 * "backend" (the default): every value comes from the local Auralis gateway (software/backend) at VITE_AURALIS_API.
 *   When the gateway is unreachable the screens say so; nothing is simulated in its place.
 * "demo": the in-browser simulator and the synthetic cohort, with "Simulated data" on every screen. The user enters it
 *   explicitly ("Explore the demonstration" on the sign-in page). The choice lives in this tab's sessionStorage only,
 *   so a new tab or a restarted browser starts in backend mode again, and leaving the demonstration reloads the page
 *   in backend mode. A failing gateway never switches the app to demo mode.
 *
 * A build can fix the mode: VITE_AURALIS_DATA=backend|demo, or the Vite modes "demo" and "single" (the
 * self-contained preview file), which have no gateway and are always the demonstration.
 */
export type DataMode = "backend" | "demo";

const KEY = "auralis.data-mode";
const FORCED_DEMO_MODES = new Set(["demo", "full-demo", "single"]);

const forcedRaw = import.meta.env.VITE_AURALIS_DATA ?? (FORCED_DEMO_MODES.has(import.meta.env.MODE) ? "demo" : undefined);
if (forcedRaw !== undefined && forcedRaw !== "backend" && forcedRaw !== "demo") throw new Error(`VITE_AURALIS_DATA must be "backend" or "demo", not "${forcedRaw}".`);
const forced = forcedRaw as DataMode | undefined;

function chosen(): DataMode {
  try {
    return sessionStorage.getItem(KEY) === "demo" ? "demo" : "backend";
  } catch {
    return "backend";
  }
}

export const DATA_MODE: DataMode = forced ?? chosen();
export const DEMO = DATA_MODE === "demo";
/** True when this build lets the user enter and leave the demonstration (it is not fixed at build time). */
export const MODE_SWITCHABLE = forced === undefined;

function reloadAt(hash: string) {
  window.location.hash = hash;
  window.location.reload();
}

/** Enter the demonstration on synthetic data, then open `next` (for example "/app" or "/clinic"). */
export function enterDemo(next: string) {
  if (!MODE_SWITCHABLE) return;
  try {
    sessionStorage.setItem(KEY, "demo");
  } catch {
    return; // without sessionStorage the choice could not be kept, so the app stays in backend mode
  }
  reloadAt(`/sign-in?demo=1&next=${encodeURIComponent(next)}`);
}

/** Leave the demonstration: the page reloads in backend mode, on the gateway sign-in. */
export function leaveDemo() {
  if (!MODE_SWITCHABLE) return;
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* nothing kept */
  }
  reloadAt("/sign-in");
}

/** Gateway origin. The page must be opened on the same host name (127.0.0.1) for the refresh cookie to be sent. */
export const API_BASE: string = import.meta.env.VITE_AURALIS_API ?? "http://127.0.0.1:8765";
