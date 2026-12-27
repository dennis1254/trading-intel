"use client";

export type Exits = {
  take_profit: string; partial_tp1: boolean; partial_tp1_pct: number; tp1_max_r: number;
  breakeven_at_r: number; exit_on_choch: boolean; exit_tf: string;
};
export const EXIT_KEYS: (keyof Exits)[] = ["take_profit", "partial_tp1", "partial_tp1_pct", "tp1_max_r", "breakeven_at_r", "exit_on_choch", "exit_tf"];

/** One line saying where a trade closes with these settings. */
export function describeExits(x: Exits): string {
  const tp = x.partial_tp1
    ? `${x.partial_tp1_pct}% at TP1${x.tp1_max_r ? ` (at most ${x.tp1_max_r}R)` : ""}, the rest at ${x.take_profit.toUpperCase()}`
    : `the whole position at ${x.take_profit.toUpperCase()}`;
  return `${tp}; ${x.breakeven_at_r ? `break-even at ${x.breakeven_at_r}R` : "no break-even"}; ${x.exit_on_choch ? `exit on a ${x.exit_tf} change of direction` : "no change-of-direction exit"}`;
}

/** Where a trade takes profit: all at one target, or part at TP1 and the rest at TP2 or TP3. */
export function TakeProfitFields({ d, set, name }: { d: Exits; set: (patch: Partial<Exits>) => void; name: string }) {
  const pct = Number(d.partial_tp1_pct) || 0;
  return (
    <div className="space-y-2">
      <div className="font-medium">Take-profit</div>
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-2"><input type="radio" name={name} checked={!d.partial_tp1} onChange={() => set({ partial_tp1: false })} />Close the whole position at one target</label>
        <label className="flex items-center gap-2"><input type="radio" name={name} checked={d.partial_tp1}
          onChange={() => set({ partial_tp1: true, ...(d.take_profit === "tp1" ? { take_profit: "tp2" } : {}) })} />Take part of the profit at TP1</label>
      </div>
      {d.partial_tp1 ? (
        <div className="space-y-2 rounded border border-zinc-800 p-3">
          <div className="flex flex-wrap items-end gap-x-6 gap-y-2">
            <label className="flex flex-col gap-1">Close at TP1 (%)
              <input type="number" min={1} max={99} step="1" className="w-24" value={d.partial_tp1_pct} onChange={(e) => set({ partial_tp1_pct: Number(e.target.value) })} /></label>
            <label className="flex flex-col gap-1">TP1 at most (R)
              <input type="number" min={0} max={20} step="0.1" className="w-24" value={d.tp1_max_r} onChange={(e) => set({ tp1_max_r: Number(e.target.value) })} /></label>
            <label className="flex flex-col gap-1">Close the other {Math.max(0, 100 - pct)}% at
              <select value={d.take_profit} onChange={(e) => set({ take_profit: e.target.value })}><option value="tp2">TP2</option><option value="tp3">TP3</option></select></label>
          </div>
          <p className="text-xs text-zinc-500">{d.tp1_max_r
            ? `A signal whose TP1 is nearer than ${d.tp1_max_r}R keeps its own TP1. One further away closes this part at ${d.tp1_max_r}R.`
            : "0 = no limit: this part always closes at the signal's own TP1."} If the lots are too few for the broker to split, the whole position goes to {d.take_profit.toUpperCase()}.</p>
        </div>
      ) : (
        <label className="flex w-fit items-center gap-2">Target
          <select value={d.take_profit} onChange={(e) => set({ take_profit: e.target.value })}><option value="tp1">TP1</option><option value="tp2">TP2</option><option value="tp3">TP3</option></select></label>
      )}
    </div>
  );
}
