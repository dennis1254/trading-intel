"use client";
import Link from "next/link";
import { useApi } from "@/lib/useApi";
import { dirClass, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Stat, Table } from "@/components/ui";
import { SetupCard } from "@/components/SetupCard";
import { Heatmap } from "@/components/Heatmap";

export default function Overview() {
  const status = useApi<any>("/api/status", 60_000);
  const scan = useApi<any>("/api/scan/latest", 60_000);
  const strength = useApi<any>("/api/strength", 300_000);
  const sessions = useApi<any>("/api/sessions", 60_000);
  const cal = useApi<any>("/api/calendar?hours=48", 600_000);
  const news = useApi<any>("/api/news?hours=24&min_impact=high&limit=8", 600_000);
  const senti = useApi<any>("/api/sentiment", 1_800_000);
  const st = status.data;
  const sc = scan.data;
  const top: any[] = sc?.top_opportunities ?? [];
  const bull = top.filter((r) => r.direction === "bullish").length;
  const bear = top.filter((r) => r.direction === "bearish").length;
  const vol = top.length ? top.reduce((a, r) => a + (r.volatility_pct ?? 0), 0) / top.length : null;

  return (
    <div className="space-y-4">
      <State loading={status.loading} error={status.error} />
      {st && !st.providers_configured.length && (
        <Banner tone="red">No market-data provider is configured. The scanner cannot produce setups until one is added (see docs/PROVIDERS.md).</Banner>
      )}
      {st?.instruments_without_provider?.length > 0 && st.providers_configured.length > 0 && (
        <Banner>{st.instruments_without_provider.length} instruments have no data provider and are skipped: {st.instruments_without_provider.join(", ")}</Banner>
      )}
      {sc?.simulated && <Banner>The latest scan used SIMULATED development data. Nothing here is a real market signal.</Banner>}

      <div className="grid gap-4 md:grid-cols-2">
        <div className="relative overflow-hidden rounded-2xl border border-emerald-700/40 bg-gradient-to-br from-emerald-950 to-emerald-900/40 p-5">
          <div className="text-lg font-semibold text-zinc-50">Market pulse</div>
          <div className="mt-1 text-sm text-emerald-100/80">
            {top.length ? `${bull} bullish and ${bear} bearish among the top ${top.length} opportunities` : "Waiting for the first scan"}
          </div>
          <div className="mt-3 text-3xl font-bold tracking-tight text-zinc-50">{sc?.published?.length ?? 0}<span className="ml-2 text-base font-medium text-emerald-100/70">setups published</span></div>
          <svg viewBox="0 0 120 60" className="pointer-events-none absolute -right-2 bottom-0 h-24 w-48 text-emerald-400/25" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden><path d="M0 50 L25 35 L45 42 L70 18 L90 26 L120 4" /></svg>
        </div>
        <div className="relative overflow-hidden rounded-2xl border border-indigo-500/30 bg-gradient-to-br from-indigo-950 to-slate-900 p-5">
          {(() => {
            const next = cal.data?.events?.find((e: any) => e.impact === "High" && new Date(e.time.endsWith("Z") || e.time.includes("+") ? e.time : e.time + "Z") > new Date());
            return next ? (<>
              <div className="text-lg font-semibold text-zinc-50">Next high-impact event</div>
              <div className="mt-1 text-sm text-indigo-100/80">{wat(next.time)}</div>
              <div className="mt-3 text-2xl font-bold tracking-tight text-zinc-50"><span className="mr-2 rounded-md bg-brand px-2 py-0.5 text-base text-brand-ink">{next.currency}</span>{next.title}</div>
            </>) : (<>
              <div className="text-lg font-semibold text-zinc-50">Economic calendar</div>
              <div className="mt-1 text-sm text-indigo-100/80">No high-impact events coming up in the next 48 hours.</div>
            </>);
          })()}
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-5">
        <Stat label="Time" value={sessions.data?.now_wat ?? "-"} />
        <Stat label="Active sessions" value={sessions.data?.active?.join(", ") || (sessions.data?.fx_market_open ? "Off-session" : "FX closed")} />
        <Stat label="Last scan" value={st?.last_scan ? `${st.last_scan.cycle_key} · ${st.last_scan.status}` : "None yet"} />
        <Stat label="Top-10 bias" value={top.length ? `${bull} bullish / ${bear} bearish` : "-"} tone={bull > bear ? "text-emerald-400" : bear > bull ? "text-rose-400" : ""} />
        <Stat label="Avg daily volatility (top 10)" value={vol === null ? "-" : `${vol.toFixed(2)}%`} />
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Latest trade setups" className="lg:col-span-2" right={sc?.finished_at && <span className="text-xs text-zinc-500">{wat(sc.finished_at)}</span>}>
          <State loading={scan.loading} error={scan.error} />
          {sc && !sc.cycle_key && <p className="py-6 text-center text-sm text-zinc-400">No scan has run yet. The worker runs one shortly after it starts, then every hour at :01.</p>}
          {sc?.cycle_key && !sc.published?.length && (
            <p className="rounded-xl border border-dashed border-zinc-700 py-8 text-center font-semibold text-amber-300">{sc.message ?? "NO VALID TRADE SETUP. WAIT FOR BETTER MARKET CONDITIONS."}</p>
          )}
          {sc?.published?.map((s: any) => (
            <div key={s.id}>
              <SetupCard s={s} />
              <Link href={`/signals/${s.id}`} className="link -mt-2 mb-5 block text-xs">Open signal #{s.id} · {s.status} →</Link>
            </div>
          ))}
        </Card>
        <Card title="Sessions (WAT)">
          <ul className="space-y-1 text-sm">
            {(sessions.data?.schedule_wat ?? []).map((s: any) => (
              <li key={s.session} className="flex justify-between">
                <span>{s.session}{sessions.data?.active?.includes(s.session) && <Pill tone="green">open</Pill>}</span>
                <span className="text-zinc-400">{s.start_wat} – {s.end_wat}</span>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-zinc-500">Times follow daylight saving in London, New York and Tokyo automatically.</p>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="Top 10 opportunities" className="lg:col-span-2">
          {top.length === 0 ? <p className="text-sm text-zinc-500">No scan data yet.</p> : (
            <Table head={["#", "Instrument", "Bias", "Setup score", "Pre-score", "24h", "Tags"]}>
              {top.map((r, i) => (
                <tr key={r.symbol}>
                  <td>{i + 1}</td>
                  <td><Link className="link" href={`/instruments/${r.symbol}`}>{r.symbol}</Link></td>
                  <td className={dirClass(r.direction)}>{r.direction}</td>
                  <td>{r.setup_score ?? "-"}</td><td>{r.pre_score}</td>
                  <td className={r.change_pct_24h > 0 ? "text-emerald-400" : "text-rose-400"}>{r.change_pct_24h ?? "-"}%</td>
                  <td>{r.tags?.map((t: string) => <Pill key={t}>{t}</Pill>)}</td>
                </tr>
              ))}
            </Table>
          )}
        </Card>
        <Card title="Currency strength">
          <Heatmap strength={strength.data} />
          {strength.data?.strongest && (
            <p className="mt-2 text-sm">Strongest <b className="text-emerald-400">{[strength.data.strongest].flat()[0]}</b> · weakest <b className="text-rose-400">{[strength.data.weakest].flat()[0]}</b></p>
          )}
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card title="High-impact events (48h)">
          <State loading={cal.loading} error={cal.error} />
          {cal.data?.error && <Banner tone="red">{cal.data.error}</Banner>}
          {cal.data && !cal.data.events?.filter((e: any) => e.impact === "High").length && <p className="text-sm text-zinc-500">No high-impact events in the next 48 hours of this week&apos;s calendar.</p>}
          <ul className="space-y-1 text-sm">
            {cal.data?.events?.filter((e: any) => e.impact === "High").map((e: any, i: number) => (
              <li key={i}><span className="text-zinc-400">{wat(e.time)}</span> · <b>{e.currency}</b> {e.title}</li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-zinc-500">Source: {cal.data?.source}</p>
        </Card>
        <Card title="High-impact news (24h)">
          <State loading={news.loading} error={news.error} />
          {news.data && !news.data.items.length && <p className="text-sm text-zinc-500">{news.data.refreshing ? "Fetching the latest news… refresh in a minute." : "No high-impact items in the last 24 hours."}</p>}
          <ul className="space-y-2 text-sm">
            {news.data?.items.map((n: any) => (
              <li key={n.id}>
                <a className="link" href={n.url} target="_blank" rel="noreferrer">{n.title}</a>
                <div className="text-xs text-zinc-500">{n.source} · {wat(n.published_at)} {n.confirmed === false && <Pill tone="amber">unconfirmed</Pill>}</div>
              </li>
            ))}
          </ul>
          <Link href="/news" className="link mt-2 block text-xs">All news →</Link>
        </Card>
        <Card title="Sentiment">
          <State loading={senti.loading} error={senti.error} />
          {senti.data?.crypto_fear_greed?.value !== undefined && (
            <p className="text-sm">Crypto Fear &amp; Greed: <b>{senti.data.crypto_fear_greed.value}</b> ({senti.data.crypto_fear_greed.classification}){senti.data.crypto_fear_greed.week_ago != null && <span className="text-zinc-500"> · was {senti.data.crypto_fear_greed.week_ago} seven days ago</span>}
              {senti.data.crypto_fear_greed.as_of && <span className="block text-xs text-zinc-500">Daily index, updated {wat(senti.data.crypto_fear_greed.as_of)}</span>}</p>
          )}
          {senti.data?.cot?.markets && (
            <Table head={["COT", "Net spec", "1w Δ", "Range pos."]}>
              {Object.entries(senti.data.cot.markets).map(([c, m]: any) => (
                <tr key={c}><td>{c}</td><td>{m.net_speculative.toLocaleString()}</td><td>{m.change_1w?.toLocaleString() ?? "-"}</td><td>{m.range_position}</td></tr>
              ))}
            </Table>
          )}
          {senti.data?.funding?.error && <p className="mt-2 text-xs text-zinc-500">Funding: {senti.data.funding.error}</p>}
          {senti.data?.errors && Object.entries(senti.data.errors).map(([k, v]: any) => <p key={k} className="mt-1 text-xs text-amber-400">{v}</p>)}
          {senti.data?.cot?.stale && <p className="mt-1 text-xs text-amber-400">Showing the last COT report fetched successfully ({wat(senti.data.cot.cached_at)}). COT is weekly, so it is still the latest data unless a newer report has come out since.</p>}
          {senti.data?.cot && <p className="mt-2 text-xs text-zinc-500">COT report date {Object.values<any>(senti.data.cot.markets)[0]?.report_date}. Range position 0 = most short, 100 = most long over {senti.data.cot.weeks} weeks.</p>}
        </Card>
      </div>
      {st && (
        <p className="text-xs text-zinc-500">
          Providers: {st.providers_configured.join(", ") || "none"} · Telegram {st.telegram_enabled ? "on" : "off"} · AI summaries {st.ai_enabled ? "on" : "off"}
        </p>
      )}
    </div>
  );
}
