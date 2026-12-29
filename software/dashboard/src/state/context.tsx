import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import type { ApiError, DataSource } from "../data/adapter";
import type { DemoController } from "../data/mock/mockSource";
import { StreamStore, type StreamState } from "./stream";
import { SIM_DEVICE_ID } from "../data/mock/simulator";
import { CohortStore } from "../data/cohort/store";
import { CohortContext } from "../data/cohort/context";

/* ----------------------------- local preferences ----------------------------- */
// Non-sensitive display preferences only. No tokens or physiological data are stored locally.

export type ThemePref = "system" | "light" | "dark";
export interface LocalPrefs {
  theme: ThemePref;
  motion: "system" | "reduced";
  temperatureUnit: "celsius" | "fahrenheit";
  timeFormat: "24h" | "12h";
  density: "comfortable" | "compact";
  wearGoalHours: number;
}
const PREF_KEY = "auralis.display-preferences.v3"; // v3: white theme by default
const defaultPrefs: LocalPrefs = { theme: "light", motion: "system", temperatureUnit: "celsius", timeFormat: "24h", density: "comfortable", wearGoalHours: 8 };

function loadPrefs(): LocalPrefs {
  try {
    const raw = localStorage.getItem(PREF_KEY);
    if (!raw) return defaultPrefs;
    const p = JSON.parse(raw) as Partial<LocalPrefs>;
    return { ...defaultPrefs, ...p };
  } catch {
    return defaultPrefs;
  }
}

/* --------------------------------- app context --------------------------------- */

export type Role = "patient" | "clinician";
/** Fictional identities used in demo mode. */
export const IDENTITIES: Record<Role, { name: string; first: string; title: string; patientId: string | null }> = {
  patient: { name: "Ananya Rao", first: "Ananya", title: "Participant AUR-007", patientId: "AUR-007" },
  clinician: { name: "Dr. Meera Iyer", first: "Meera", title: "Clinician, Pilot cohort A", patientId: null },
};

export interface Session {
  role: Role;
  subject: string;
  token: string; // in memory only
  expiresAt: number;
  /** Name this browser was enrolled under with the gateway (review build). */
  clientLabel?: string;
  /** What the gateway lets this client do (ADR-B11 scopes); admin only when it was asked for at enrolment. */
  scopes: ("read" | "write" | "export" | "admin")[];
}

interface AppCtx {
  source: DataSource;
  demo: DemoController | null;
  store: StreamStore;
  /** The device the screens show: the simulated one in demo mode; in backend mode the first registered, not revoked device (null when none). */
  deviceId: string | null;
  /** Why the live feed cannot be read right now (backend mode), or null. */
  liveProblem: ApiError | null;
  /** True while a reload checks the gateway's refresh cookie for a session. */
  restoring: boolean;
  prefs: LocalPrefs;
  setPrefs: (p: Partial<LocalPrefs>) => void;
  session: Session | null;
  signIn: (role?: Role, clientLabel?: string) => Promise<void>;
  switchRole: (role: Role) => void;
  signOut: (reason?: "user" | "expired") => void;
  signedOutReason: "user" | "expired" | null;
  resolvedTheme: "light" | "dark";
}

const Ctx = createContext<AppCtx | null>(null);

export function AppProvider({ source, demo, children }: { source: DataSource; demo: DemoController | null; children: ReactNode }) {
  const [queryClient] = useState(() => new QueryClient({ defaultOptions: { queries: { staleTime: 10_000, retry: (n, e) => n < 2 && (e as { retryable?: boolean }).retryable === true, refetchOnWindowFocus: false } } }));
  const storeRef = useRef<StreamStore | null>(null);
  if (!storeRef.current) storeRef.current = new StreamStore(source.kind === "mock" ? SIM_DEVICE_ID : null);
  const store = storeRef.current;
  const [cohort] = useState(() => new CohortStore());
  const [prefs, setPrefsState] = useState<LocalPrefs>(loadPrefs);
  const [session, setSession] = useState<Session | null>(null);
  const [restoring, setRestoring] = useState(Boolean(source.auth));
  const [liveProblem, setLiveProblem] = useState<ApiError | null>(null);
  const [signedOutReason, setSignedOutReason] = useState<"user" | "expired" | null>(null);
  const [systemDark, setSystemDark] = useState(() => typeof matchMedia !== "undefined" && matchMedia("(prefers-color-scheme: dark)").matches);

  useEffect(() => {
    const mq = matchMedia("(prefers-color-scheme: dark)");
    const h = (e: MediaQueryListEvent) => setSystemDark(e.matches);
    mq.addEventListener("change", h);
    return () => mq.removeEventListener("change", h);
  }, []);

  const resolvedTheme = prefs.theme === "system" ? (systemDark ? "dark" : "light") : prefs.theme;
  useEffect(() => {
    document.documentElement.dataset.theme = resolvedTheme;
    document.documentElement.dataset.motion = prefs.motion;
  }, [resolvedTheme, prefs.motion]);

  const setPrefs = useCallback((p: Partial<LocalPrefs>) => {
    setPrefsState((prev) => {
      const next = { ...prev, ...p };
      try {
        localStorage.setItem(PREF_KEY, JSON.stringify(next));
      } catch {
        /* storage unavailable: keep in memory */
      }
      return next;
    });
  }, []);

  const signIn = useCallback(async (role: Role = "patient", clientLabel?: string) => {
    const id = await source.rest.get_local_identity();
    // Backend mode: the access credential stays inside the HTTP adapter (memory only, ADR-B11); the app never holds it.
    // Demo mode: a synthetic in-memory value stands in for it.
    const token = source.auth ? "" : Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    const expiresAt = id.token_expires_at ? Date.parse(id.token_expires_at) : Date.now() + 15 * 60_000;
    setSession({ role, subject: id.mode, token, expiresAt, scopes: id.scopes, ...(clientLabel ? { clientLabel } : {}) });
    setSignedOutReason(null);
  }, [source]);

  const signOut = useCallback(
    (reason: "user" | "expired" = "user") => {
      // Clear sensitive cached state on logout/expiry. Backend mode also ends the session at the gateway.
      if (reason === "user" && source.auth) void source.rest.end_session().catch(() => undefined);
      queryClient.clear();
      store.reset(source.kind === "mock" ? SIM_DEVICE_ID : null);
      setSession(null);
      setSignedOutReason(reason);
    },
    [queryClient, store, source],
  );

  // Backend mode: after a reload the refresh cookie may still hold a session; the gateway ending it signs out here.
  useEffect(() => {
    const auth = source.auth;
    if (!auth) return;
    let live = true;
    auth
      .restore()
      .then((ok) => (ok && live ? signIn("patient") : undefined))
      .catch(() => undefined)
      .finally(() => live && setRestoring(false));
    const off = auth.onEnded(() => signOut("expired"));
    return () => {
      live = false;
      off();
    };
  }, [source, signIn, signOut]);

  // Backend mode: the device comes from the gateway's registry, re-read so a newly registered one is picked up.
  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: () => source.rest.list_devices(),
    enabled: Boolean(session) && source.kind === "http",
    refetchInterval: 15_000,
  }, queryClient);
  const deviceId = source.kind === "mock" ? SIM_DEVICE_ID : (devices.data?.items.find((d) => !d.revoked)?.device_id ?? null);

  // The live feed lives as long as the session, for one device.
  useEffect(() => {
    store.reset(deviceId);
    setLiveProblem(null);
    if (!session || !deviceId) return;
    const close = source.realtime.connect(deviceId, (batch) => store.ingestBatch(batch, source.now()), setLiveProblem);
    return close;
  }, [session, source, store, deviceId]);

  // A new simulator scenario is a new record stream: drop the previous one from the live view.
  useEffect(() => {
    if (!demo) return;
    let last = demo.scenario;
    return demo.onChange(() => {
      if (demo.scenario !== last) {
        last = demo.scenario;
        store.reset(SIM_DEVICE_ID);
        queryClient.invalidateQueries();
      }
    });
  }, [demo, store, queryClient]);

  // Gateway closing with 4001 (unauthenticated) ends the session.
  const closed = useSyncExternalStore(store.subscribe, () => store.getState().closedReason);
  useEffect(() => {
    if (closed === "unauthenticated" && session) signOut("expired");
  }, [closed, session, signOut]);

  const switchRole = useCallback((role: Role) => setSession((s) => (s ? { ...s, role } : s)), []);
  const value = useMemo<AppCtx>(
    () => ({ source, demo, store, deviceId, liveProblem, restoring, prefs, setPrefs, session, signIn, switchRole, signOut, signedOutReason, resolvedTheme }),
    [source, demo, store, deviceId, liveProblem, restoring, prefs, setPrefs, session, signIn, switchRole, signOut, signedOutReason, resolvedTheme],
  );
  return (
    <QueryClientProvider client={queryClient}>
      <Ctx.Provider value={value}>
        <CohortContext.Provider value={cohort}>{children}</CohortContext.Provider>
      </Ctx.Provider>
    </QueryClientProvider>
  );
}

export function useApp(): AppCtx {
  const c = useContext(Ctx);
  if (!c) throw new Error("useApp outside AppProvider");
  return c;
}

export function useStream<T>(select: (s: StreamState) => T): T {
  const { store } = useApp();
  return useSyncExternalStore(store.subscribe, () => select(store.getState()));
}

/** Re-renders every second with the data source clock (simulator playback clock in demo mode). */
export function useNow(intervalMs = 1000): number {
  const { source } = useApp();
  const [now, setNow] = useState(() => source.now());
  useEffect(() => {
    const t = setInterval(() => setNow(source.now()), intervalMs);
    return () => clearInterval(t);
  }, [source, intervalMs]);
  return now;
}

export function useDemo(): DemoController | null {
  const { demo } = useApp();
  const [, force] = useState(0);
  useEffect(() => (demo ? demo.onChange(() => force((n) => n + 1)) : undefined), [demo]);
  return demo;
}
