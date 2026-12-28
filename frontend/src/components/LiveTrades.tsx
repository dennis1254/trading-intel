"use client";
import { Fragment, useState } from "react";
import { useApi } from "@/lib/useApi";
import { dirClass, fmt } from "@/lib/api";
import { Banner, Card, Pill, Stat, Table } from "./ui";
import { TradeChart } from "./TradeChart";

function outcome(t: any) {
  if (!t.triggered) return <Pill>not filled</Pill>;
  if (t.net_r > 0) return <Pill tone="green">win</Pill>;
  if (t.net_r < 0) return <Pill tone="red">loss</Pill>;
  return <Pill>flat</Pill>;
}

/** Trades a backtest has taken so far, refreshed every few seconds while it runs.
 *  auto: a run with the auto-trading settings. Which signals are traded is decided across all pairs at the end, so until
 *  then these are the signals that pass the settings, before the account's limits. */
export function LiveTrades({ id, running, auto = false }: { id: string | number; running: boolean; auto?: boolean }) {
  const { data } = useApi<any>(`/api/backtests/${id}/live`, running ? 4000 : 0);
  const [open, setOpen] = useState<number | null>(null);
  const [filledOnly, setFilledOnly] = useState(false);
  if (!data) return null;
  const s = data.stats;
  const all: any[] = data.trades;
  const rows = (filledOnly ? all.filter((t) => t.triggered) : all).slice().reverse();
  return (
    <>
      {auto && <Banner>{running
        ? "Before your limits: these signals pass your strategy, score and trading-hours settings. Trades per day, open trades, one trade per pair, the daily loss limit and the checks on the order itself are applied across all pairs when the run finishes, so the win rate and R below include trades auto-trading would skip."
        : "Before your limits: the run stopped before your limits across pairs were applied, so the win rate and R below include trades auto-trading would have skipped."}</Banner>}
      <div className="grid gap-3 sm:grid-cols-4 lg:grid-cols-8">
        <Stat label={auto ? "Signals so far" : "Setups so far"} value={s.candidates} /><Stat label={auto ? "Traded" : "Would publish"} value={auto ? (running ? "at the end" : "-") : s.published} />
        <Stat label="Filled" value={s.triggered} /><Stat label="Win rate" value={s.win_rate == null ? "-" : `${s.win_rate}%`} />
        <Stat label="Net R" value={s.net_r} tone={s.net_r > 0 ? "text-emerald-400" : s.net_r < 0 ? "text-rose-400" : undefined} />
        <Stat label="Avg R" value={s.avg_r ?? "-"} /><Stat label="Profit factor" value={s.profit_factor ?? "-"} />
        <Stat label="Max DD (R)" value={s.max_drawdown_r} />
      </div>
      <Card title={`${auto ? "Signals" : "Trades"} so far (${all.length})`}
        right={<label className="flex items-center gap-2 text-sm text-zinc-400"><input type="checkbox" checked={filledOnly} onChange={(e) => setFilledOnly(e.target.checked)} />Filled only</label>}>
        {!all.length ? <p className="text-sm text-zinc-500">{running ? "No trades yet. They appear here as the backtest takes them; every trade is simulated to its outcome before it is listed." : "No trades."}</p> : (
          <>
            <Table head={["Time (UTC)", "Instrument", "Dir", "Strategy", "Score", ...(auto ? [] : ["Published"]), "Entry", "SL", "TP1", "Result", "Net R", "Exit"]}>
              {rows.map((t, i) => (
                <Fragment key={`${t.symbol}-${t.time}`}>
                  <tr className="cursor-pointer" onClick={() => setOpen(open === i ? null : i)} title="Click for details">
                    <td>{t.time?.slice(0, 16).replace("T", " ")}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td>
                    <td>{t.setup_type}</td><td>{t.score}</td>{!auto && <td>{t.published ? "yes" : ""}</td>}
                    <td className="font-mono">{fmt(t.entry)}</td><td className="font-mono">{fmt(t.stop)}</td><td className="font-mono">{fmt(t.targets?.[0])}</td>
                    <td>{outcome(t)}</td>
                    <td className={t.net_r > 0 ? "text-emerald-400" : t.net_r < 0 ? "text-rose-400" : ""}>{t.triggered ? t.net_r : ""}</td>
                    <td className="!whitespace-normal">{t.reason}</td>
                  </tr>
                  {open === i && (
                    <tr><td colSpan={auto ? 11 : 12} className="!whitespace-normal bg-zinc-900/60">
                      <div className="grid gap-x-6 gap-y-1 py-1 text-xs text-zinc-300 md:grid-cols-3">
                        <div><span className="text-zinc-500">Entry timeframe:</span> {t.entry_tf} · <span className="text-zinc-500">Session:</span> {t.session}</div>
                        <div><span className="text-zinc-500">Market:</span> {t.market_condition} · <span className="text-zinc-500">Class:</span> {t.classification}</div>
                        <div><span className="text-zinc-500">Status:</span> {t.status}{t.closed ? ` · closed ${t.closed.slice(0, 16).replace("T", " ")}` : ""}</div>
                        <div><span className="text-zinc-500">Targets:</span> {(t.targets ?? []).map((x: number) => fmt(x)).join(" / ")} · <span className="text-zinc-500">R:R</span> {(t.rr ?? []).join(" / ")}</div>
                        <div><span className="text-zinc-500">Gross R:</span> {t.gross_r} · <span className="text-zinc-500">Cost R:</span> {t.cost_r} · <span className="text-zinc-500">MFE/MAE:</span> {t.mfe} / {t.mae}</div>
                        <div><span className="text-zinc-500">Score:</span> {Object.entries(t.breakdown ?? {}).map(([k, v]) => `${k.replaceAll("_", " ")} ${v}`).join(", ")}</div>
                      </div>
                      <TradeChart runId={id} trade={t} />
                    </td></tr>
                  )}
                </Fragment>
              ))}
            </Table>
            <p className="mt-2 text-xs text-zinc-500">Newest first. Click a row for details and its M15 chart. {running && "Final statistics, walk-forward and breakdowns appear when the run finishes."}</p>
          </>
        )}
      </Card>
    </>
  );
}
