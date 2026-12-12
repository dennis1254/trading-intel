import type { ReactNode } from "react";

export function Card({ title, children, className = "", right }: { title?: ReactNode; children: ReactNode; className?: string; right?: ReactNode }) {
  return (
    <section className={`rounded-2xl border border-zinc-800 bg-panel p-5 ${className}`}>
      {(title || right) && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-base font-semibold tracking-tight text-zinc-100">{title}</h2>}
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

const PILL_TONES = {
  zinc: "bg-zinc-800 text-zinc-300",
  green: "bg-emerald-500/15 text-emerald-300",
  red: "bg-rose-500/15 text-rose-300",
  amber: "bg-amber-400/15 text-amber-300",
  blue: "bg-sky-500/15 text-sky-300",
  brand: "bg-brand text-brand-ink",
};

export function Pill({ children, tone = "zinc" }: { children: ReactNode; tone?: keyof typeof PILL_TONES }) {
  return <span className={`mr-1 inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium leading-5 ${PILL_TONES[tone]}`}>{children}</span>;
}

export function Banner({ children, tone = "amber" }: { children: ReactNode; tone?: "amber" | "red" }) {
  return (
    <div className={`mb-4 flex items-start gap-3 rounded-xl border px-4 py-3 text-sm ${tone === "red" ? "border-rose-800/60 bg-rose-950/40 text-rose-200" : "border-amber-700/50 bg-amber-950/30 text-amber-200"}`}>
      <svg viewBox="0 0 20 20" fill="currentColor" className="mt-0.5 size-4 shrink-0 opacity-80" aria-hidden>
        <path fillRule="evenodd" d="M8.48 2.6a1.75 1.75 0 0 1 3.04 0l6.27 11.1A1.75 1.75 0 0 1 16.27 16H3.73a1.75 1.75 0 0 1-1.52-2.3L8.48 2.6ZM10 6.5a.75.75 0 0 1 .75.75v3.5a.75.75 0 0 1-1.5 0v-3.5A.75.75 0 0 1 10 6.5Zm0 7.75a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clipRule="evenodd" />
      </svg>
      <div>{children}</div>
    </div>
  );
}

export function State({ loading, error }: { loading: boolean; error: string | null }) {
  if (error) return <Banner tone="red">Could not load from the API: {error}</Banner>;
  if (loading) return (
    <div className="flex items-center gap-2 py-2 text-sm text-zinc-500">
      <span className="size-3 animate-spin rounded-full border-2 border-zinc-600 border-t-brand" /> Loading…
    </div>
  );
  return null;
}

export function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="-mx-1 overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-zinc-800 text-left text-xs uppercase tracking-wide text-zinc-500">
            {head.map((h, i) => <th key={i} className="whitespace-nowrap px-3 py-2.5 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody className="[&_td]:whitespace-nowrap [&_td]:border-b [&_td]:border-zinc-800/70 [&_td]:px-3 [&_td]:py-2.5 [&_tr:last-child_td]:border-b-0 [&_tr]:transition-colors [&_tr:hover]:bg-zinc-800/40">{children}</tbody>
      </table>
    </div>
  );
}

export function Stat({ label, value, tone }: { label: string; value: ReactNode; tone?: string }) {
  return (
    <div className="rounded-2xl border border-zinc-800 bg-panel p-5">
      <div className="text-xs font-medium uppercase tracking-wide text-zinc-500">{label}</div>
      <div className={`mt-2 text-xl font-semibold leading-snug tracking-tight break-words ${tone ?? "text-zinc-50"}`}>{value}</div>
    </div>
  );
}

/** Segmented toggle, like a Real / Demo switch. */
export function Segmented<T extends string>({ options, value, onChange }: { options: { value: T; label: ReactNode }[]; value: T; onChange: (v: T) => void }) {
  return (
    <div className="inline-flex rounded-lg border border-zinc-700 p-1">
      {options.map((o) => (
        <button key={o.value} type="button" onClick={() => onChange(o.value)}
          className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${o.value === value ? "bg-zinc-700 text-zinc-50" : "text-zinc-400 hover:text-zinc-100"}`}>
          {o.label}
        </button>
      ))}
    </div>
  );
}
