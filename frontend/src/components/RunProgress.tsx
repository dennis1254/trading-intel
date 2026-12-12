"use client";
import { useEffect } from "react";
import { useApi } from "@/lib/useApi";

export function fmtDuration(s?: number | null) {
  if (s == null) return null;
  if (s < 60) return `${Math.max(1, Math.round(s))}s`;
  const m = Math.floor(s / 60), r = Math.round(s % 60);
  if (m < 60) return r ? `${m}m ${r}s` : `${m}m`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function ProgressBar({ p, compact = false }: { p: any; compact?: boolean }) {
  const pct = Math.max(0, Math.min(100, p?.pct ?? 0));
  const eta = fmtDuration(p?.eta_s);
  return (
    <div className={compact ? "min-w-40" : ""}>
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="font-medium text-sky-300">{pct.toFixed(0)}%</span>
        <span className="text-zinc-400">{eta ? `about ${eta} left` : "estimating…"}</span>
      </div>
      <div className="mt-1 h-1.5 w-full overflow-hidden rounded bg-zinc-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className="h-full rounded bg-sky-500 transition-all duration-700" style={{ width: `${pct}%` }} />
      </div>
      {!compact && p?.stage && <div className="mt-1 text-xs text-zinc-500">{p.stage} · running for {fmtDuration(p.elapsed_s)}</div>}
      {compact && p?.stage && <div className="mt-0.5 truncate text-[11px] text-zinc-500">{p.stage}</div>}
    </div>
  );
}

/** Polls a running backtest every 3 s and calls onFinished when it ends. */
export function RunProgress({ id, onFinished }: { id: string | number; onFinished: () => void }) {
  const { data } = useApi<any>(`/api/backtests/${id}`, 3000);
  const done = data && data.status !== "running";
  useEffect(() => { if (done) onFinished(); }, [done, onFinished]);
  if (!data || done) return null;
  return <ProgressBar p={data.progress} />;
}
