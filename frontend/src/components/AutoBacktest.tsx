"use client";
import { useState } from "react";
import { describeExits, type Exits } from "./TakeProfit";

export type AutoOverrides = Record<string, number | boolean>;

const FIELDS: { k: string; label: string; step: string; min: number; max?: number }[] = [
  { k: "risk_pct", label: "Risk per trade (%)", step: "0.1", min: 0.1, max: 20 },
  { k: "max_risk_amount", label: "Max risk (amount, 0 = none)", step: "any", min: 0 },
  { k: "min_score", label: "Minimum score", step: "1", min: 0, max: 100 },
  { k: "max_trades_per_day", label: "Trades per day", step: "1", min: 1, max: 10 },
  { k: "max_open_trades", label: "Open trades at once", step: "1", min: 1, max: 10 },
  { k: "daily_loss_pct", label: "Daily loss limit (%)", step: "0.1", min: 0.1, max: 100 },
];

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const windows = (w: any[]) => w.map((x) => `${x.start}-${x.end} (${x.days.length === 7 ? "every day" : x.days.map((d: number) => DAYS[d]).join(", ")})`).join("; ");
const names = (keys: string[], label: (k: string) => string) => keys.map(label).join(", ") || "none";

/** Auto-trading settings in words, one line per topic. */
export function describeAuto(s: any, label: (k: string) => string = (k) => k): [string, string][] {
  const pairs = Object.entries<string[]>(s.pair_strategies ?? {});
  const scores = Object.entries<number>(s.strategy_min_scores ?? {});
  const hours = s.session_filter
    ? [...(s.sessions ?? []), ...(s.trade_windows?.length ? [windows(s.trade_windows)] : [])].join("; ") || "no session or window chosen"
    : "any time the market is open";
  const off = [...(s.blackouts?.length ? [windows(s.blackouts)] : []),
    ...(s.blackout_periods ?? []).map((p: any) => `${p.start.replace("T", " ")} to ${p.end.replace("T", " ")}`)].join("; ");
  return [
    ["Strategies", (s.all_strategies ? "every strategy that is switched on" : names(s.strategies, label))
      + pairs.map(([sym, ks]) => `; ${sym}: ${names(ks, label)}`).join("")],
    ["Minimum score", `${s.min_score}${scores.map(([k, v]) => `; ${label(k)}: ${v}`).join("")}`],
    ["Trading hours (WAT)", hours + (off ? `. No trades: ${off}` : "")],
    ["Limits", `${s.risk_pct}% risk per trade${s.max_risk_amount ? ` (at most ${s.max_risk_amount})` : ""}, ${s.max_trades_per_day} trades a day, ${s.max_open_trades} open at once, stop for the day at a ${s.daily_loss_pct}% loss`],
    ["Exits", describeExits(s as Exits)],
    ["Overbought buys and oversold sells", s.skip_stretched ? "skipped" : "traded"],
  ];
}

/** The backtest form's part for a run with the auto-trading settings: which pairs, and changes for this run. */
export function AutoBacktestFields({ claude = false, exec, picked, setPicked, edits, setEdits }: {
  claude?: boolean; exec: any; picked: string[] | null; setPicked: (p: string[] | null) => void;
  edits: AutoOverrides; setEdits: (e: AutoOverrides) => void;
}) {
  const [more, setMore] = useState(false);
  const eligible: string[] = exec.eligible_pairs ?? [];
  const s = { ...exec.settings, ...edits };
  const label = (k: string) => exec.strategy_options?.find((o: any) => o.key === k)?.name ?? k;
  const cats = Object.values<string[]>(exec.symbol_options ?? {}).map((c) => c.filter((x) => eligible.includes(x))).filter((c) => c.length);
  return (
    <div className="space-y-3 rounded border border-zinc-800 p-3 text-sm">
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        <span className="text-zinc-500">Pairs:</span>
        <label className="flex items-center gap-1"><input type="radio" name="bt-auto-pairs" checked={!picked} onChange={() => setPicked(null)} />{claude ? "All of Claude's pairs" : "All my auto-trading pairs"} ({eligible.length})</label>
        <label className="flex items-center gap-1"><input type="radio" name="bt-auto-pairs" checked={!!picked} onChange={() => setPicked([])} />Only the pairs I pick</label>
      </div>
      {!eligible.length && <p className="text-xs text-amber-300">Your auto-trading settings leave no pair to trade: check the pairs and strategies on the Auto-trading page.</p>}
      {picked && (
        <div className="space-y-1">
          {cats.map((c) => (
            <div key={c[0]} className="flex flex-wrap gap-x-3 gap-y-1">
              {c.map((x) => <label key={x} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={picked.includes(x)}
                onChange={(e) => setPicked(e.target.checked ? [...picked, x] : picked.filter((y) => y !== x))} />{x}</label>)}
            </div>
          ))}
          <p className="text-xs text-zinc-500">{picked.length ? `${picked.length} picked. ` : "Tick at least one pair. "}
            <button type="button" className="link" onClick={() => setPicked(eligible)}>Tick all</button>{picked.length > 0 && <> · <button type="button" className="link" onClick={() => setPicked([])}>Clear</button></>}</p>
        </div>
      )}
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
        {FIELDS.map((f) => (
          <label key={f.k} className="flex flex-col gap-1">{f.label}
            <input type="number" required className="w-32" step={f.step} min={f.min} max={f.max} value={Number.isNaN(s[f.k]) ? "" : s[f.k]}
              onChange={(e) => setEdits({ ...edits, [f.k]: e.target.valueAsNumber })} /></label>
        ))}
      </div>
      <p className="text-xs text-zinc-500">Filled in from {claude ? "Claude's settings, with your own maximum risk amount" : "your Auto-trading settings"}. Changes here apply to this backtest only.
        {Object.keys(edits).length > 0 && <> <button type="button" className="link" onClick={() => setEdits({})}>{claude ? "Back to Claude's settings" : "Back to my settings"}</button></>}
        {!claude && <>{" "}<button type="button" className="link" onClick={() => setMore(!more)}>{more ? "Hide" : "Show"} everything that is applied</button></>}</p>
      {more && <AutoSummary settings={s} label={label} />}
    </div>
  );
}

export function AutoSummary({ settings, label }: { settings: any; label?: (k: string) => string }) {
  return (
    <dl className="space-y-1 text-xs">
      {describeAuto(settings, label).map(([k, v]) => <div key={k}><dt className="inline text-zinc-500">{k}: </dt><dd className="inline text-zinc-300">{v}</dd></div>)}
    </dl>
  );
}
