import { useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { AlertTriangle, CheckCircle2, CircleDashed, Info, OctagonAlert, X } from "lucide-react";
import type { Tone } from "../domain/codes";
import { ApiError } from "../data/adapter";
import { ERROR_CODES, describe } from "../domain/codes";

export function cx(...c: (string | false | null | undefined)[]): string {
  return c.filter(Boolean).join(" ");
}

/* ---------------------------------- layout ---------------------------------- */

export function Panel({ children, className, as: As = "section", ...rest }: { children: ReactNode; className?: string; as?: "section" | "div" | "article"; "aria-labelledby"?: string; "aria-label"?: string }) {
  return (
    <As className={cx("card rounded-[var(--radius-md)]", className)} {...rest}>
      {children}
    </As>
  );
}

export function PanelHeader({ title, id, aside, sub }: { title: ReactNode; id?: string; aside?: ReactNode; sub?: ReactNode }) {
  return (
    <header className="flex flex-wrap items-start justify-between gap-x-4 gap-y-2 px-5 pt-5 pb-3 sm:flex-nowrap sm:px-6">
      <div className="min-w-0 flex-1 basis-[14rem]">
        <h2 id={id} className="font-serif text-[20px] leading-tight font-normal tracking-[-0.01em] text-ink">
          {title}
        </h2>
        {sub && <p className="mt-1 text-[13px] leading-5 text-ink-3">{sub}</p>}
      </div>
      {aside && <div className="flex shrink-0 flex-wrap items-center gap-2">{aside}</div>}
    </header>
  );
}

export function PageHeader({ title, lede, actions }: { title: string; lede?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="mb-7 flex flex-wrap items-end justify-between gap-4">
      <div className="max-w-[68ch]">
        <h1 className="font-serif text-[34px] leading-[1.06] font-normal tracking-[-0.015em] text-ink sm:text-[44px]">{title}</h1>
        {lede && <p className="mt-3 text-[15px] leading-6 text-ink-2">{lede}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

/* ---------------------------------- tones ---------------------------------- */

export const toneText: Record<Tone, string> = { teal: "text-teal", amber: "text-amber", red: "text-red", quiet: "text-ink-3" };
export const toneBg: Record<Tone, string> = { teal: "bg-teal-soft text-teal-ink", amber: "bg-amber-soft text-amber", red: "bg-red-soft text-red", quiet: "bg-quiet-soft text-ink-2" };
const toneIcon: Record<Tone, typeof Info> = { teal: CheckCircle2, amber: AlertTriangle, red: OctagonAlert, quiet: CircleDashed };

export function Pill({ tone = "quiet", children, icon = true, live = false, className }: { tone?: Tone; children: ReactNode; icon?: boolean; live?: boolean; className?: string }) {
  const Icon = toneIcon[tone];
  return (
    <span className={cx("inline-flex h-6 items-center gap-1.5 rounded-full px-2.5 text-[12.5px] font-medium whitespace-nowrap", toneBg[tone], className)}>
      {live ? (
        <span className="relative inline-block size-2 rounded-full bg-current live-dot" aria-hidden />
      ) : (
        icon && <Icon className="size-3.5" aria-hidden strokeWidth={2.2} />
      )}
      {children}
    </span>
  );
}

/* --------------------------------- values --------------------------------- */

/** A reading with unit. Missing values show an em dash plus the reason, never zero. */
export function Reading({
  label,
  value,
  unit,
  missingReason,
  note,
  stale,
  size = "md",
}: {
  label: string;
  value: string;
  unit?: string;
  missingReason?: string;
  note?: ReactNode;
  stale?: boolean;
  size?: "md" | "lg";
}) {
  const missing = value === "—";
  return (
    <div className="min-w-0">
      <div className="text-[13px] text-ink-3">{label}</div>
      <div className="mt-1.5 flex items-baseline gap-1.5 tabular">
        <span className={cx("figure", stale ? "text-ink-3" : "text-ink", size === "lg" ? "text-[44px] leading-none" : "text-[30px] leading-none")}>{value}</span>
        {!missing && unit && <span className="text-[14px] text-ink-3">{unit}</span>}
      </div>
      {missing && missingReason ? <p className="mt-1.5 text-[12.5px] leading-5 text-ink-3">{missingReason}</p> : note ? <div className="mt-1.5 text-[12.5px] leading-5 text-ink-3">{note}</div> : null}
    </div>
  );
}

export function KeyValues({ rows, className }: { rows: [ReactNode, ReactNode][]; className?: string }) {
  return (
    <dl className={cx("text-[13.5px]", className)}>
      {rows.map(([k, v], i) => (
        <div key={i} className={cx("flex items-baseline justify-between gap-6 py-2", i > 0 && "border-t border-line")}>
          <dt className="shrink-0 text-ink-3">{k}</dt>
          <dd className="min-w-0 text-right text-ink tabular">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Mono({ children }: { children: ReactNode }) {
  return <span className="font-mono text-[12.5px] tracking-tight [overflow-wrap:anywhere]">{children}</span>;
}

export function Bar({ value, tone = "teal", label, className }: { value: number | null; tone?: Tone; label: string; className?: string }) {
  const pct = value === null ? 0 : Math.max(0, Math.min(100, value));
  return (
    <div className={cx("h-2 w-full overflow-hidden rounded-full bg-surface-2", value === null && "hatch", className)} role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={value === null ? undefined : Math.round(pct)} aria-valuetext={value === null ? "not available" : `${Math.round(pct)} percent`}>
      <div className={cx("h-full rounded-full transition-[width] duration-500", tone === "teal" ? "bg-teal" : tone === "amber" ? "bg-amber" : tone === "red" ? "bg-red" : "bg-quiet")} style={{ width: `${pct}%` }} />
    </div>
  );
}

/* --------------------------------- controls --------------------------------- */

type Variant = "primary" | "secondary" | "ghost" | "danger";
export function buttonClass(variant: Variant = "secondary", size: "sm" | "md" = "md", className?: string): string {
  return cx(
    "inline-flex items-center justify-center gap-2 rounded-full font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50",
    size === "md" ? "h-11 px-5 text-[14px]" : "h-9 px-3.5 text-[13px]",
    variant === "primary" && "bg-brand-deep text-white hover:bg-brand-deep/90",
    variant === "secondary" && "border border-line-strong bg-surface text-ink hover:bg-surface-2",
    variant === "ghost" && "text-ink-2 hover:bg-surface-2 hover:text-ink",
    variant === "danger" && "bg-red text-white hover:bg-red/90 dark:text-paper",
    className,
  );
}

type BtnProps = ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: "sm" | "md" };
export function Button({ variant = "secondary", size = "md", className, children, ...rest }: BtnProps) {
  return (
    <button type="button" {...rest} className={buttonClass(variant, size, className)}>
      {children}
    </button>
  );
}

export function ButtonLink({ to, variant = "secondary", size = "md", className, children }: { to: string; variant?: Variant; size?: "sm" | "md"; className?: string; children: ReactNode }) {
  return (
    <Link to={to} className={buttonClass(variant, size, className)}>
      {children}
    </Link>
  );
}

export function Segmented<T extends string>({ value, options, onChange, label }: { value: T; options: { value: T; label: string }[]; onChange: (v: T) => void; label: string }) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex flex-wrap gap-1.5">
      {options.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={value === o.value}
          onClick={() => onChange(o.value)}
          className={cx("h-9 rounded-full px-4 text-[13.5px] font-medium transition-colors", value === o.value ? "bg-brand-deep text-white" : "border border-line-strong bg-surface text-ink-2 hover:text-ink")}
        >
          {o.label}
        </button>
      ))}
    </div>
  );
}

export function Switch({ checked, onChange, label, description, disabled }: { checked: boolean; onChange: (v: boolean) => void; label: string; description?: ReactNode; disabled?: boolean }) {
  const id = useId();
  return (
    <div className="flex items-start justify-between gap-6 py-3">
      <div>
        <label htmlFor={id} className="text-[14px] font-medium text-ink">
          {label}
        </label>
        {description && <p className="mt-0.5 text-[13px] leading-5 text-ink-3">{description}</p>}
      </div>
      <button
        id={id}
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cx("relative mt-0.5 inline-flex h-7 w-12 shrink-0 items-center rounded-full border transition-colors disabled:opacity-50", checked ? "border-brand bg-brand" : "border-line-strong bg-surface-2")}
      >
        <span className={cx("inline-block size-5 rounded-full bg-white shadow transition-transform", checked ? "translate-x-[22px]" : "translate-x-[3px]")} />
      </button>
    </div>
  );
}

/* --------------------------------- feedback --------------------------------- */

export function Notice({ tone = "quiet", title, children, action }: { tone?: Tone; title: ReactNode; children?: ReactNode; action?: ReactNode }) {
  const Icon = tone === "quiet" ? Info : toneIcon[tone];
  return (
    <div role={tone === "red" ? "alert" : "status"} className={cx("flex gap-3 rounded-[16px] px-4 py-3.5", toneBg[tone])}>
      <Icon className="mt-0.5 size-4 shrink-0" aria-hidden />
      <div className="min-w-0 flex-1 text-[13.5px] leading-5">
        <div className="font-semibold">{title}</div>
        {children && <div className="mt-0.5">{children}</div>}
      </div>
      {action && <div className="shrink-0 self-center">{action}</div>}
    </div>
  );
}

export function ErrorNotice({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const code = error instanceof ApiError ? error.code : "internal_error";
  const t = describe(ERROR_CODES, code);
  return (
    <Notice tone={code === "consent_required" ? "amber" : "red"} title={t.title} action={onRetry && <Button size="sm" onClick={onRetry}>Try again</Button>}>
      {t.detail}
      {error instanceof ApiError && <span className="ml-1 opacity-70">Reference {error.correlationId}.</span>}
    </Notice>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cx("animate-pulse rounded-[var(--radius-sm)] bg-surface-2", className)} aria-hidden />;
}

export function Empty({ title, children, action }: { title: string; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="flex flex-col items-start gap-2 px-5 py-8">
      <div className="font-serif text-[19px] text-ink">{title}</div>
      {children && <p className="max-w-[60ch] text-[13.5px] leading-5 text-ink-3">{children}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}

/* ---------------------------------- dialog ---------------------------------- */

export function Dialog({ open, onClose, title, children, footer, wide }: { open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; wide?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={onClose}
      className={cx("m-auto w-[calc(100%-2rem)] rounded-[var(--radius-lg)] border border-line bg-surface p-0 text-ink shadow-[0_30px_80px_-30px_rgba(31,29,56,0.45)] backdrop:bg-[rgba(31,29,56,0.45)] backdrop:backdrop-blur-[3px]", wide ? "max-w-2xl" : "max-w-lg")}
    >
      <div className="flex items-start justify-between gap-4 border-b border-line px-6 py-4">
        <h2 id={titleId} className="font-serif text-[22px] leading-tight font-normal">
          {title}
        </h2>
        <button type="button" onClick={onClose} className="-m-1 grid size-9 place-items-center rounded-md text-ink-3 hover:bg-surface-2 hover:text-ink" aria-label="Close">
          <X className="size-4" />
        </button>
      </div>
      <div className="max-h-[70dvh] overflow-y-auto px-5 py-4">{children}</div>
      {footer && <div className="flex flex-wrap justify-end gap-2 border-t border-line px-5 py-3">{footer}</div>}
    </dialog>
  );
}

export function Disclosure({ summary, children, defaultOpen }: { summary: ReactNode; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(Boolean(defaultOpen));
  return (
    <details open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)} className="group border-t border-line first:border-t-0">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-4 py-3 text-[14px] font-medium text-ink [&::-webkit-details-marker]:hidden">
        {summary}
        <span className="text-ink-3 transition-transform group-open:rotate-45" aria-hidden>
          +
        </span>
      </summary>
      <div className="pb-4 text-[13.5px] leading-6 text-ink-2">{children}</div>
    </details>
  );
}

export function VisuallyHidden({ children }: { children: ReactNode }) {
  return <span className="sr-only">{children}</span>;
}
