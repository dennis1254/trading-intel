"use client";
import { Fragment, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useApi } from "@/lib/useApi";
import { dirClass, fmt, money, pct } from "@/lib/api";
import { Banner, Card, State, Stat, Table } from "@/components/ui";
import { EquityCurve, MetricsTable } from "@/components/Metrics";
import { RunProgress } from "@/components/RunProgress";
import { describeExits } from "@/components/TakeProfit";
import { AutoSummary } from "@/components/AutoBacktest";
import { RunActions } from "@/components/RunActions";
import { LiveTrades } from "@/components/LiveTrades";
import { TradeChart } from "@/components/TradeChart";
import { BacktestTradeWhy } from "@/components/TradeWhy";

export function BacktestDetailView({ id }: { id: string }) {
  const { data, loading, error, reload } = useApi<any>(`/api/backtests/${id}?include_trades=true`);
  // The summary is filled in only when a run finishes: running and failed runs have an empty one.
  const s = data?.status === "ok" && data?.summary?.config ? data.summary : null;
  const cfg = data?.config;
  const trades: any[] = (data?.trades ?? []).filter((t: any) => t.triggered);
  const pub = trades.filter((t) => t.published);
  const p = s?.published ?? {};
  const wf = s?.walk_forward;
  const acc = s?.account;
  const auto = s?.config?.auto;          // a run with the auto-trading settings: "published" are the trades taken
  const sized = pub.filter((t) => t.pnl != null).sort((a, b) => (a.closed ?? "9999").localeCompare(b.closed ?? "9999"));
  const router = useRouter();
  const { data: strategies } = useApi<any>(auto ? "/api/strategies" : null);
  const label = (k: string) => strategies?.builtin?.find((b: any) => b.key === k)?.name ?? k.replace(/^custom:/, "");
  const [open, setOpen] = useState<string | null>(null);

  return (
    <div className="space-y-4">
      <State loading={loading} error={error} />
      {data && (
        <div className="flex flex-wrap items-center justify-end gap-4">
          {data.status === "ok" && <Link className="link text-sm" href={`/insights?run=${id}`}>Why trades won or lost, and what to change</Link>}
          <RunActions id={id} status={data.status} onCancelled={reload} onDeleted={() => router.push("/backtests")} />
        </div>
      )}
      {data && !s && cfg && (
        <h1 className="text-lg font-semibold">Backtest #{data.id}: {cfg.symbols?.join(", ")} · {cfg.start?.slice(0, 10)} → {cfg.end?.slice(0, 10)}</h1>
      )}
      {data?.status === "running" && (
        <Card title="Running"><RunProgress id={id} onFinished={reload} /><p className="mt-2 text-xs text-zinc-500">{cfg?.auto != null ? "Signals show below as the backtest finds them" : "Trades show below as the backtest takes them"}; the full report appears when it finishes. The estimate improves as it runs.</p></Card>
      )}
      {(data?.status === "running" || data?.status === "failed" || data?.status === "cancelled") && <LiveTrades id={id} running={data.status === "running"} auto={cfg?.auto != null} />}
      {data?.status === "cancelled" && <Banner>Cancelled before it finished. The trades it found until then are shown; there is no full report.</Banner>}
      {data?.status === "failed" && <Banner tone="red">Failed: {data.error}</Banner>}
      {data?.simulated && <Banner>This run used SIMULATED development data. Its results say nothing about real markets.</Banner>}
      {s && (
        <>
          <h1 className="text-lg font-semibold">Backtest #{data.id}: {s.config.symbols.join(", ")} · {s.config.start.slice(0, 10)} → {s.config.end.slice(0, 10)}{!auto && ` · publish ≥ ${s.config.publish_min_score}`}</h1>
          {auto && <Card title="Traded with your auto-trading settings"><AutoSummary settings={auto} label={label} /></Card>}
          {s.config.strategies && <p className="text-sm text-zinc-400">Strategies: {s.config.strategies.join(", ")}</p>}
          {s.config.exits && <p className="text-sm text-zinc-400">Exits (auto-trading settings): {describeExits(s.config.exits)}</p>}
          {s.config.trade_rules?.rsi_overbought != null && <p className="text-sm text-zinc-400">Overbought / oversold (H1 RSI): {s.config.trade_rules.rsi_overbought} / {s.config.trade_rules.rsi_oversold}, {s.config.trade_rules.stretched_penalty} points off</p>}
          <div className="grid gap-3 sm:grid-cols-4 lg:grid-cols-8">
            <Stat label={auto ? "Orders placed" : "Published setups"} value={p.signals} /><Stat label="Filled" value={p.triggered} />
            <Stat label="Win rate" value={pct(p.win_rate)} /><Stat label="Profit factor" value={p.profit_factor ?? "-"} />
            <Stat label="Expectancy (R)" value={p.expectancy_r ?? "-"} tone={p.expectancy_r > 0 ? "text-emerald-400" : "text-rose-400"} />
            <Stat label="Total R" value={p.total_r ?? "-"} /><Stat label="Max DD (R)" value={p.max_drawdown_r ?? "-"} />
            <Stat label="Avg cost (R)" value={p.avg_cost_r ?? "-"} />
          </div>
          {acc && (
            <Card title={`Account: ${money(acc.starting_capital)} starting capital, ${acc.sizing}`}>
              {acc.blown && <Banner tone="red">The account was wiped out: the balance reached zero and no more trades were taken.</Banner>}
              <div className="grid gap-3 sm:grid-cols-4 lg:grid-cols-7">
                <Stat label="Final balance" value={money(acc.final_balance)} />
                <Stat label="Net profit" value={money(acc.net_profit)} tone={acc.net_profit > 0 ? "text-emerald-400" : acc.net_profit < 0 ? "text-rose-400" : ""} />
                <Stat label="Return" value={acc.return_pct != null ? `${acc.return_pct}%` : "-"} tone={acc.return_pct > 0 ? "text-emerald-400" : acc.return_pct < 0 ? "text-rose-400" : ""} />
                <Stat label="Max drawdown" value={`${money(acc.max_drawdown)} (${acc.max_drawdown_pct}%)`} />
                <Stat label="Largest win" value={money(acc.largest_win)} /><Stat label="Largest loss" value={money(acc.largest_loss)} />
                <Stat label="Avg lots" value={acc.avg_lots ?? "-"} />
              </div>
              {acc.skipped_too_small > 0 && <p className="mt-2 text-xs text-zinc-500">{acc.skipped_too_small} trade(s) skipped: the stop was too wide for the risk % at the minimum 0.01 lot.</p>}
              <div className="mt-3"><EquityCurve values={sized.map((t) => t.pnl)} /></div>
              <p className="mt-1 text-xs text-zinc-500">Profit and loss in USD after costs, in the order trades closed. {auto ? "Trades auto-trading would have taken." : "Published setups only."}</p>
            </Card>
          )}
          {s.not_traded && Object.keys(s.not_traded).length > 0 && (
            <Card title="Signals not traded, and why">
              <MetricsTable groups={s.not_traded} />
              <p className="mt-2 text-xs text-zinc-500">What these signals would have made on their own, after costs. A setting that mostly blocks losers earns its place; one that blocks winners may be too strict.</p>
            </Card>
          )}
          <Card title={`Equity curve (${auto ? "trades taken" : "published setups"}, R after costs)`}><EquityCurve values={pub.map((t) => t.net_r)} /></Card>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card title={auto ? "All signals vs traded" : "All candidates vs published"}><MetricsTable groups={{ [auto ? "All signals" : "All candidates"]: s.all_candidates, [auto ? "Traded" : "Published"]: s.published }} /></Card>
            {s.by_month && <Card title="By month"><MetricsTable groups={s.by_month} /></Card>}
            <Card title={`By score band (${auto ? "trades taken" : "all candidates"})`}><MetricsTable groups={s.by_score_band} /></Card>
            <Card title="By instrument"><MetricsTable groups={s.by_instrument} /></Card>
            <Card title="By session"><MetricsTable groups={s.by_session} /></Card>
            <Card title="By strategy"><MetricsTable groups={s.by_setup} /></Card>
            <Card title="By market condition"><MetricsTable groups={s.by_market_condition} /></Card>
          </div>
          {!auto && <Card title="Walk-forward (out-of-sample)">
            {!wf?.folds?.length ? <p className="text-sm text-zinc-500">{wf?.note ?? "Not available."}</p> : (
              <>
                <Table head={["Fold", "Chosen threshold (in-sample)", "In-sample exp. (R)", "OOS period", "OOS filled", "OOS win rate", "OOS exp. (R)", "OOS PF"]}>
                  {wf.folds.map((fo: any) => (
                    <tr key={fo.fold}><td>{fo.fold}</td><td>{fo.in_sample.chosen_threshold}</td><td>{fo.in_sample.expectancy_r ?? "-"}</td>
                      <td>{fo.out_of_sample.from?.slice(0, 10)} → {fo.out_of_sample.to?.slice(0, 10)}</td><td>{fo.out_of_sample.triggered}</td>
                      <td>{pct(fo.out_of_sample.win_rate)}</td><td>{fo.out_of_sample.expectancy_r ?? "-"}</td><td>{fo.out_of_sample.profit_factor ?? "-"}</td></tr>
                  ))}
                </Table>
                <div className="mt-3"><MetricsTable groups={{ "Combined out-of-sample": wf.combined_out_of_sample }} /></div>
              </>
            )}
          </Card>}
          <Card title={auto ? "What a backtest cannot reproduce" : "Limitations"}>
            <ul className="list-disc pl-5 text-sm text-zinc-400">{(s.limitations ?? []).map((l: string) => <li key={l}>{l}</li>)}</ul>
            <p className="mt-2 text-xs text-zinc-500">Data: {Object.entries(s.data ?? {}).map(([k, v]: any) => `${k} via ${(v.providers ?? []).join("/")}`).join("; ")}</p>
          </Card>
          <Card title={`Filled trades (${trades.length})`}>
            <Table head={["Time", "Instrument", "Dir", "Setup", "Score", auto ? "Traded" : "Published", "Entry", "SL", "Gross R", "Cost R", "Net R", "Lots", "P&L", "Exit"]}>
              {trades.slice(-300).reverse().map((t) => {
                const k = `${t.symbol}-${t.time}`;
                return (<Fragment key={k}>
                <tr className="cursor-pointer" title="Click for why it won or lost, and the M15 chart" onClick={() => setOpen(open === k ? null : k)}><td>{t.time?.slice(0, 16)}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td>
                  <td>{t.setup_type}</td><td>{t.score}</td><td>{t.published ? "yes" : t.skip ?? ""}</td>
                  <td className="font-mono">{fmt(t.entry)}</td><td className="font-mono">{fmt(t.stop)}</td>
                  <td>{t.gross_r}</td><td>{t.cost_r}</td><td className={t.net_r > 0 ? "text-emerald-400" : "text-rose-400"}>{t.net_r}</td>
                  <td>{t.lots ?? ""}</td><td className={t.pnl > 0 ? "text-emerald-400" : t.pnl < 0 ? "text-rose-400" : ""}>{t.pnl != null ? money(t.pnl) : ""}</td><td>{t.reason}</td></tr>
                {open === k && <tr><td colSpan={14} className="!whitespace-normal bg-zinc-900/60"><BacktestTradeWhy runId={id} trade={t} /><TradeChart runId={id} trade={t} /></td></tr>}
                </Fragment>);
              })}
            </Table>
            <p className="mt-2 text-xs text-zinc-500">Click a trade to see why it won or lost, and its M15 chart with key levels, BOS and CHOCH.</p>
            {trades.length > 300 && <p className="mt-2 text-xs text-zinc-500">Showing the latest 300.</p>}
          </Card>
        </>
      )}
    </div>
  );
}
