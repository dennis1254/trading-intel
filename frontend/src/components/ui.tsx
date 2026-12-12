import type { ReactNode } from "react";

export function Card({ title, children, className = "", right }: { title?: ReactNode; children: ReactNode; className?: string; right?: ReactNode }) {
  return (
    <section className={`rounded-lg border border-zinc-800 bg-zinc-900/60 p-4 ${className}`}>
      {(title || right) && (
        <div className="mb-3 flex items-center justify-between gap-2">
          {title && <h2 className="text-xs font-medium uppercase tracking-wider text-zinc-400">{title}</h2>}
          {right}
        </div>
      )}
      {children}
    </section>
  );
}

export function Pill({ children, tone = "zinc" }: { children: ReactNode; tone?: "zinc" | "green" | "red" | "amber" | "blue" }) {
  const tones = {
    zinc: "bg-zinc-800 text-zinc-300", green: "bg-emerald-900/50 text-emerald-300",
    red: "bg-rose-900/50 text-rose-300", amber: "bg-amber-900/50 text-amber-300", blue: "bg-sky-900/50 text-sky-300",
  };
  return <span className={`mr-1 inline-block rounded-full px-2 py-0.5 text-xs ${tones[tone]}`}>{children}</span>;
}

export function Banner({ children, tone = "amber" }: { children: ReactNode; tone?: "amber" | "red" }) {
  return (
    <div className={`mb-4 rounded-md border px-3 py-2 text-sm ${tone === "red" ? "border-rose-700 text-rose-300" : "border-amber-700 text-amber-300"}`}>
      {children}
    </div>
  );
}

export function State({ loading, error }: { loading: boolean; error: string | null }) {
  if (error) return <Banner tone="red">Could not load from the API: {error}</Banner>;
  if (loading) return <p className="text-sm text-zinc-500">Loading…</p>;
  return null;
}

export function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-zinc-800 text-left text-xs text-zinc-500">
            {head.map((h, i) => <th key={i} className="whitespace-nowrap px-2 py-2 font-medium">{h}</th>)}
          </tr>
        </thead>
        <tbody className="[&_td]:whitespace-nowrap [&_td]:border-b [&_td]:border-zinc-800/70 [&_td]:px-2 [&_td]:py-1.5">{children}</tbody>
      </table>
    </div>
  );
}

export function Stat({ label, value, tone }: { label: string; value: ReactNode; tone?: string }) {
  return (
    <div className="rounded-md bg-zinc-950/60 p-3">
      <div className="text-xs text-zinc-500">{label}</div>
      <div className={`mt-1 text-lg font-semibold ${tone ?? ""}`}>{value}</div>
    </div>
  );
}
