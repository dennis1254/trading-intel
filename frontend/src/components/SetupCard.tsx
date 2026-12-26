import { fmt, wat } from "@/lib/api";
import { Pill } from "./ui";

export type Setup = Record<string, any>;

function Level({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="rounded-xl bg-zinc-950/60 px-3 py-2">
      <div className="text-[11px] font-medium uppercase tracking-wide text-zinc-500">{label}</div>
      <div className={`mt-0.5 font-mono text-sm font-semibold ${tone ?? "text-zinc-100"}`}>{value}</div>
    </div>
  );
}

export function SetupCard({ s }: { s: Setup }) {
  const pos = s.position;
  const buy = s.direction === "BUY";
  return (
    <div className="mb-4 rounded-2xl border border-zinc-800 bg-panel-raised p-5">
      <div className="flex flex-wrap items-center gap-y-2">
        <Pill tone={buy ? "green" : "red"}>{s.direction}</Pill>
        <Pill tone={s.score >= 80 ? "green" : s.score >= 75 ? "blue" : "zinc"}>{s.score}/100 · {s.classification}</Pill>
        <Pill tone={s.status === "actionable" ? "green" : "amber"}>{s.status === "actionable" ? "Actionable" : "Needs confirmation"}</Pill>
        {s.simulated && <Pill tone="amber">SIMULATED</Pill>}
        <span className="ml-1 text-sm font-semibold text-zinc-100">{s.symbol}</span>
        <span className="ml-2 text-sm text-zinc-400">{s.setup_type}</span>
      </div>

      <div className="mt-3 flex flex-wrap items-end justify-between gap-3">
        <div>
          <div className="text-xs text-zinc-500">Entry · {s.order_type === "stop" ? `${s.direction.toLowerCase()} stop order` : s.order_type}</div>
          <div className={`font-mono text-3xl font-bold tracking-tight ${buy ? "text-emerald-300" : "text-rose-300"}`}>{fmt(s.entry)}</div>
        </div>
        {s.rr?.length > 0 && (
          <div className="text-right">
            <div className="text-xs text-zinc-500">Reward : risk</div>
            <div className="text-lg font-semibold text-zinc-100">{s.rr.map((r: number) => `1:${r}`).join(" / ")}</div>
          </div>
        )}
      </div>

      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Level label="Stop loss" value={fmt(s.stop)} tone="text-rose-300" />
        {(s.targets ?? []).map((t: number, i: number) => <Level key={i} label={`Target ${i + 1}`} value={fmt(t)} tone="text-emerald-300" />)}
        {pos && <Level label="Size" value={`${pos.lots} lots`} />}
      </div>

      <div className="mt-3 text-xs text-zinc-400">
        {s.entry_timeframe} · {s.session} · HTF {s.htf_bias} · expires {wat(s.expiry)}
        {pos && <> · risk ${pos.risk_amount} · potential ${pos.potential_profit?.join(" / $")}</>}
      </div>

      {((s.technical ?? []).length > 0 || (s.fundamental ?? []).length > 0) && (
        <ul className="mt-3 list-disc space-y-0.5 pl-5 text-sm text-zinc-300 marker:text-zinc-600">
          {(s.technical ?? []).map((t: string, i: number) => <li key={i}>{t}</li>)}
          {(s.fundamental ?? []).map((t: string, i: number) => <li key={`f${i}`} className="text-zinc-400">{t}</li>)}
        </ul>
      )}
      {s.ai_summary && <p className="mt-3 rounded-xl border-l-2 border-brand bg-zinc-950/40 px-3 py-2 text-sm italic text-zinc-300">{s.ai_summary}</p>}
      <div className="mt-3 space-y-0.5 text-xs text-zinc-400">
        <div><span className="text-zinc-500">Confirm:</span> {s.confirmation}</div>
        <div><span className="text-zinc-500">Invalidate:</span> {s.invalidation}</div>
        {s.spread_note && <div>{s.spread_note}</div>}
        {s.target_sources && <div><span className="text-zinc-500">Targets:</span> {s.target_sources.join(" · ")}</div>}
      </div>
      {(s.warnings ?? []).map((w: string, i: number) => <div key={i} className="mt-1 text-xs text-amber-400">⚠ {w}</div>)}
      {s.rejected_reason && <div className="mt-1 text-xs text-rose-400">Rejected: {s.rejected_reason}</div>}
      {s.score_breakdown && (
        <div className="mt-2 text-xs text-zinc-500">
          {Object.entries(s.score_breakdown).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(" · ")}
        </div>
      )}
    </div>
  );
}
