"use client";
import { useApi } from "@/lib/useApi";
import { pct } from "@/lib/api";

const rClass = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");
export const signed = (x: number | null | undefined, d = 2) => (x == null ? "-" : `${x > 0 ? "+" : ""}${x.toFixed(d)}`);

function List({ title, items, empty }: { title: string; items: string[]; empty: string }) {
  return (
    <div>
      <h4 className="mb-1 font-medium text-zinc-300">{title}</h4>
      {items.length ? <ul className="list-disc space-y-0.5 pl-4 text-zinc-400">{items.map((x) => <li key={x}>{x}</li>)}</ul>
        : <p className="text-zinc-500">{empty}</p>}
    </div>
  );
}

/** Why one trade won or lost: what price did, the conditions at entry, and how similar trades did. */
export function TradeWhy({ why }: { why: any }) {
  return (
    <div className="space-y-3 whitespace-normal text-sm">
      <div>
        <span className={`font-semibold ${rClass(why.r)}`}>{why.outcome === "won" ? "Won" : why.outcome === "lost" ? "Lost" : "Flat"} {signed(why.r)}R</span>
        <span className="font-semibold text-zinc-100"> · {why.headline}</span>
        <p className="mt-1 max-w-prose text-zinc-400">{why.takeaway}</p>
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        <List title="What happened" items={why.what_happened} empty="No detail was recorded." />
        <List title="Against it at entry" items={why.against} empty="Nothing stood out." />
        <List title="In its favour at entry" items={why.in_favour} empty="Nothing stood out." />
      </div>
      {why.similar.length > 0 && (
        <div>
          <h4 className="mb-1 font-medium text-zinc-300">How similar trades did</h4>
          <ul className="space-y-0.5 text-zinc-400">
            {why.similar.map((s: any) => (
              <li key={s.trait}>{s.trait}, {s.value}: {pct(s.win_rate, 0)} won, <span className={rClass(s.avg_r)}>{signed(s.avg_r)}R</span> on average over {s.trades} trades</li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The same explanation for a backtest trade, loaded when its row is opened. */
export function BacktestTradeWhy({ runId, trade }: { runId: string | number; trade: any }) {
  const { data } = useApi<any>(`/api/backtests/${runId}/explain?${new URLSearchParams({ symbol: trade.symbol, time: trade.time })}`);
  return data ? <div className="pb-4 pt-2"><TradeWhy why={data} /></div> : null;
}
