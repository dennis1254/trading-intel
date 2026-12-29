"use client";
import { AutoSummary } from "./AutoBacktest";

const R = (x: number) => `${x > 0 ? "+" : ""}${x.toFixed(2)}R`;
const P = (x: number) => `${Math.round(x * 100)}%`;

/** What "Use Claude's strategy and settings" trades, how it tested, and what to expect from it. */
export function ClaudePresetInfo({ claude, settings, label }: { claude: any; settings?: any; label?: (k: string) => string }) {
  return (
    <div className="space-y-3 text-sm">
      <ul className="list-disc space-y-1 pl-5 text-zinc-300">
        <li><b>Index dip</b> (NAS100, US30, SPX500, GER40, UK100, JPN225): after three lower daily closes in an uptrend, buy. Sell on the first daily close above the previous day&apos;s high.</li>
        <li><b>Gold breakout</b> (XAUUSD): after a daily close above the 55-day high in an uptrend, buy. Aim for 5R, out after 20 trading days.</li>
      </ul>
      <div className="overflow-x-auto">
        <table className="text-xs">
          <thead><tr className="text-left text-zinc-500"><th className="pr-6">After costs</th><th className="pr-6">Chosen on 2000-2020</th><th>Unseen 2021-2026</th></tr></thead>
          <tbody>
            {claude.results.map((r: any) => (
              <tr key={r.strategy}><td className="pr-6">{r.strategy}</td>
                {[r.chosen_on, r.unseen].map((x: any, i: number) => <td key={i} className="pr-6">{x.trades} trades, {P(x.win_rate)} won, {R(x.avg_r)} each, profit factor {x.profit_factor.toFixed(2)}</td>)}</tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-amber-300">The edge is small and past results do not guarantee profit. Nothing tested on currency pairs or oil held up after costs, so this does not trade them.
        On 2021-2026, 1% risk per trade had a worst fall of about 11%; 5% risk, about 46%; 15% risk, about 90%.</p>
      <p className="text-xs text-zinc-500">Stops are wide. If the smallest lot would lose more than your risk per trade, the trade is refused: on a small account that rules out gold (about $180 at risk on 0.01 lots in December 2026) and some indices.</p>
      <details><summary className="link cursor-pointer text-xs">Show everything that is applied</summary>
        <div className="mt-2"><AutoSummary settings={settings ?? claude.settings} label={label} /></div></details>
    </div>
  );
}
