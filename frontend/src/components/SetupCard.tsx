import { dirClass, fmt, wat } from "@/lib/api";
import { Pill } from "./ui";

export type Setup = Record<string, any>;

export function SetupCard({ s }: { s: Setup }) {
  const pos = s.position;
  return (
    <div className={`mb-4 border-l-2 pl-3 ${s.direction === "BUY" ? "border-emerald-500" : "border-rose-500"}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className={`font-semibold ${dirClass(s.direction)}`}>{s.direction} {s.symbol}</span>
        <Pill tone={s.score >= 80 ? "green" : s.score >= 75 ? "blue" : "zinc"}>{s.score}/100 · {s.classification}</Pill>
        <Pill tone={s.status === "actionable" ? "green" : "amber"}>{s.status === "actionable" ? "Actionable" : "Needs confirmation"}</Pill>
        {s.simulated && <Pill tone="amber">SIMULATED</Pill>}
      </div>
      <div className="mt-1 font-mono text-sm">
        Entry {fmt(s.entry)} · SL {fmt(s.stop)} · TP {s.targets?.map((t: number) => fmt(t)).join(" / ")} · R:R {s.rr?.map((r: number) => `1:${r}`).join(" / ")}
      </div>
      <div className="text-xs text-zinc-400">
        {s.setup_type} · {s.order_type} · {s.entry_timeframe} · {s.session} · HTF {s.htf_bias} · expires {wat(s.expiry)}
      </div>
      {pos && <div className="text-xs text-zinc-400">Size {pos.lots} lots · risk ${pos.risk_amount} · potential ${pos.potential_profit?.join(" / $")}</div>}
      <ul className="mt-2 list-disc pl-5 text-sm text-zinc-300">
        {(s.technical ?? []).map((t: string, i: number) => <li key={i}>{t}</li>)}
        {(s.fundamental ?? []).map((t: string, i: number) => <li key={`f${i}`} className="text-zinc-400">{t}</li>)}
      </ul>
      {s.ai_summary && <p className="mt-2 text-sm italic text-zinc-300">{s.ai_summary}</p>}
      <div className="mt-2 text-xs text-zinc-400">
        <div>Confirm: {s.confirmation}</div>
        <div>Invalidate: {s.invalidation}</div>
        {s.spread_note && <div>{s.spread_note}</div>}
        {s.target_sources && <div>Targets: {s.target_sources.join(" · ")}</div>}
      </div>
      {(s.warnings ?? []).map((w: string, i: number) => <div key={i} className="text-xs text-amber-400">⚠ {w}</div>)}
      {s.rejected_reason && <div className="text-xs text-rose-400">Rejected: {s.rejected_reason}</div>}
      {s.score_breakdown && (
        <div className="mt-1 text-xs text-zinc-500">
          {Object.entries(s.score_breakdown).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(" · ")}
        </div>
      )}
    </div>
  );
}
