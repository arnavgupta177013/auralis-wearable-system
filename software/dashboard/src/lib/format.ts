/**
 * Formatting rules from the handoff ("Scientific display rules"):
 * missing or withheld values render as an em dash with an explanation, never as 0;
 * units are the contract's units; no percentages for the model score or battery.
 */
export const DASH = "—";

export function isNum(v: unknown): v is number {
  return typeof v === "number" && Number.isFinite(v);
}

export function fixed(v: number | null | undefined, digits = 0): string {
  return isNum(v) ? v.toFixed(digits) : DASH;
}

export function bpm(v: number | null | undefined): string {
  return isNum(v) && v > 0 ? Math.round(v).toString() : DASH;
}

export function microSiemens(v: number | null | undefined): string {
  return isNum(v) && v >= 0 ? v.toFixed(2) : DASH;
}

export function logit(v: number | null | undefined): string {
  if (!isNum(v)) return DASH;
  const s = v.toFixed(2);
  return v > 0 ? `+${s}` : s.replace("-", "−");
}

/** Fraction of a whole, used only for coverage and shares of valid windows (never the model score). */
export function share(v: number | null | undefined, digits = 0): string {
  return isNum(v) ? `${(v * 100).toFixed(digits)}%` : DASH;
}

export function permille(v: number | null | undefined): number | null {
  return isNum(v) ? Math.max(0, Math.min(1000, v)) / 10 : null;
}

export function millivolts(v: number | null | undefined): string {
  return isNum(v) ? `${Math.round(v)} mV` : DASH;
}

export function temperature(c: number | null | undefined, unit: "celsius" | "fahrenheit"): string {
  if (!isNum(c)) return DASH;
  return unit === "celsius" ? `${c.toFixed(1)} °C` : `${((c * 9) / 5 + 32).toFixed(1)} °F`;
}

export function duration(ms: number | null | undefined): string {
  if (!isNum(ms) || ms < 0) return DASH;
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  const rs = s % 60;
  if (m < 60) return rs ? `${m} min ${rs} s` : `${m} min`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm ? `${h} h ${rm} min` : `${h} h`;
}

/** Relative age ("12 s ago"), used for freshness and last-seen. */
export function age(fromIso: string | null | undefined, nowMs: number): string {
  if (!fromIso) return DASH;
  const t = Date.parse(fromIso);
  if (!Number.isFinite(t)) return DASH;
  const s = Math.max(0, Math.round((nowMs - t) / 1000));
  if (s < 5) return "just now";
  if (s < 60) return `${s} s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.floor(h / 24)} days ago`;
}

export function clock(iso: string | null | undefined, format: "24h" | "12h" = "24h", seconds = false): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  return d.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
    ...(seconds ? { second: "2-digit" } : {}),
    hour12: format === "12h",
  });
}

export function date(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return DASH;
  return d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

export function dateTime(iso: string | null | undefined, format: "24h" | "12h" = "24h"): string {
  if (!iso) return DASH;
  return `${date(iso)}, ${clock(iso, format)}`;
}

export function bytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KiB`;
  return `${(n / 1024 ** 2).toFixed(1)} MiB`;
}

const SPECIAL: Record<string, string> = { perfboard_p4: "Perfboard P4", perfboard_p1: "Perfboard P1", rev_c: "Rev C", usb: "USB", lesc_just_works_bonded: "LE Secure Connections, Just Works, bonded", ok: "OK", os_volume_encryption_reported: "OS volume encryption reported" };
export function humanize(code: string): string {
  if (SPECIAL[code]) return SPECIAL[code];
  const s = code.replace(/_/g, " ");
  return s.charAt(0).toUpperCase() + s.slice(1);
}

/** Signed difference with a true minus sign; rounds to the shown precision so "−0" never appears. */
export function signed(d: number, digits = 0): string {
  const r = Number(d.toFixed(digits));
  if (r === 0) return (0).toFixed(digits);
  return `${r > 0 ? "+" : "−"}${Math.abs(r).toFixed(digits)}`;
}
