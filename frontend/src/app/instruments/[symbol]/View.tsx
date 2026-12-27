"use client";
import Link from "next/link";
import { useApi } from "@/lib/useApi";
import { dirClass, fmt, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Table } from "@/components/ui";
import { SetupCard } from "@/components/SetupCard";
import { TradingViewChart } from "@/components/TradingViewChart";

const TF_ORDER = ["MN1", "W1", "D1", "H4", "H1", "M30", "M15", "M5"];

export function InstrumentView({ symbol }: { symbol: string }) {
  const { data, loading, error } = useApi<any>(`/api/instruments/${symbol}`, 120_000);
  const news = useApi<any>(`/api/news?symbol=${symbol}&hours=72&limit=15`, 600_000);
  const a = data?.snapshot?.analysis ?? {};
  const row = a.row ?? {};
  const tfs = a.mtf?.timeframes ?? {};

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-baseline gap-3">
        <h1 className="text-2xl font-semibold">{symbol}</h1>
        {data && <span className="text-zinc-400">{data.category} · providers: {data.providers.join(", ") || "none"}</span>}
        {data?.snapshot && <span className="font-mono">{fmt(data.snapshot.price, 6)}</span>}
        {a.mtf && <Pill tone={a.mtf.bias === "bullish" ? "green" : a.mtf.bias === "bearish" ? "red" : "zinc"}>HTF bias {a.mtf.bias} ({a.mtf.bias_score})</Pill>}
      </div>
      <State loading={loading} error={error} />
      {row.simulated && <Banner>Last analysis used SIMULATED development data.</Banner>}
      {data && !data.snapshot && <Banner>No scan has analysed this instrument yet.</Banner>}

      <Card title="Chart (TradingView)">{data && data.tradingview_symbol === null
        ? <p className="text-sm text-zinc-500">No matching TradingView chart is set up for {symbol}. The analysis below uses your broker&apos;s own candles.</p>
        : <TradingViewChart symbol={data?.tradingview_symbol ?? symbol} />}</Card>

      {a.mtf ? (
        <Card title="Multi-timeframe analysis">
          <Table head={["TF", "Structure", "Strength", "EMA stack", "RSI", "MACD hist", "ADX", "ATR", "ATR vs avg", "Last event"]}>
            {TF_ORDER.filter((t) => tfs[t]).map((t) => {
              const v = tfs[t];
              return (
                <tr key={t}>
                  <td>{t}</td><td className={dirClass(v.trend)}>{v.trend}</td><td>{v.strength}</td>
                  <td className={dirClass(v.ema_stack)}>{v.ema_stack}</td><td>{v.rsi?.toFixed(1) ?? "-"}</td>
                  <td>{fmt(v.macd_hist, 3)}</td><td>{v.adx?.toFixed(1) ?? "-"}</td><td>{fmt(v.atr, 4)}</td>
                  <td>{v.atr_ratio?.toFixed(2) ?? "-"}</td>
                  <td>{v.last_event ? `${v.last_event.kind} ${v.last_event.direction ?? ""} @ ${fmt(v.last_event.level)}` : "-"}</td>
                </tr>
              );
            })}
          </Table>
          {a.mtf.conflicts?.length > 0 && <div className="mt-2 text-sm text-amber-400">Conflicts: {a.mtf.conflicts.join("; ")}</div>}
          {a.event_risk?.length > 0 && <div className="mt-2 text-sm text-amber-400">Event risk: {a.event_risk.map((e: any) => `${e.currency} ${e.title}`).join("; ")}</div>}
          {a.news?.items?.length > 0 && (
            <div className="mt-2 text-sm text-zinc-300">News vs best setup direction: <span className={dirClass(a.news.verdict)}>{a.news.verdict}</span>
              <ul className="list-disc pl-5 text-xs text-zinc-400">{a.news.items.map((n: any, i: number) => <li key={i}>{n.title} ({n.bias}{n.priced_in ? ", likely priced in" : ""}{n.confirmed ? "" : ", unconfirmed"})</li>)}</ul>
            </div>
          )}
        </Card>
      ) : data?.snapshot && <Banner>This instrument was not shortlisted for full multi-timeframe analysis in the last scan.</Banner>}

      {a.setups?.length > 0 && (
        <Card title="Setups found in the last scan (published or not)">
          {a.setups.map((s: any, i: number) => <SetupCard key={i} s={s} />)}
        </Card>
      )}

      {a.levels?.length > 0 && (
        <Card title="Key levels">
          <Table head={["Price", "Type", "Scope", "Source", "Why it matters", "Confirmation", "Invalidation"]}>
            {a.levels.map((l: any, i: number) => (
              <tr key={i} className="align-top">
                <td className="font-mono">{fmt(l.price, 6)}{l.top != null && <div className="text-xs text-zinc-500">{fmt(l.bottom, 6)}–{fmt(l.top, 6)}</div>}</td>
                <td>{l.kind}</td><td>{l.scope}</td><td>{l.source}</td>
                <td className="!whitespace-normal min-w-56">{l.why}</td>
                <td className="!whitespace-normal min-w-56">{l.confirm}</td>
                <td className="!whitespace-normal min-w-56">{l.invalidate}</td>
              </tr>
            ))}
          </Table>
        </Card>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="Recent signals">
          {data?.signals?.length ? (
            <Table head={["Time", "Dir", "Type", "Score", "Status"]}>
              {data.signals.map((s: any) => (
                <tr key={s.id}><td><Link className="link" href={`/signals/${s.id}`}>{wat(s.created_at)}</Link></td>
                  <td className={dirClass(s.direction)}>{s.direction}</td><td>{s.setup_type}</td><td>{s.score}</td><td>{s.status}</td></tr>
              ))}
            </Table>
          ) : <p className="text-sm text-zinc-500">No signals for this instrument yet.</p>}
        </Card>
        <Card title="Related news (72h)">
          <State loading={news.loading} error={news.error} />
          {news.data && !news.data.items.length && <p className="text-sm text-zinc-500">No related items.</p>}
          <ul className="space-y-2 text-sm">
            {news.data?.items.map((n: any) => (
              <li key={n.id}>
                <a className="link" href={n.url} target="_blank" rel="noreferrer">{n.title}</a>
                <div className="text-xs text-zinc-500">{n.source} · {wat(n.published_at)} · impact {n.impact}
                  {n.instrument_bias?.[symbol] && <span className={`ml-1 ${dirClass(n.instrument_bias[symbol])}`}>{n.instrument_bias[symbol]}</span>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </div>
  );
}
