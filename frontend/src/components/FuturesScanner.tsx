"use client";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { post, send } from "@/lib/api";
import { Card, Pill, Table } from "./ui";

const usd = (v: number) => (v >= 1e9 ? `$${(v / 1e9).toFixed(1)}B` : v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : `$${Math.round(v).toLocaleString()}`);

/** Binance USDT-M and Gate.io perpetual futures: which exchanges, which coins, how many get deep analysis. */
export function FuturesScanner() {
  const { data, reload } = useApi<any>("/api/futures", 300_000);
  const token = useToken();
  const [draft, setD] = useState<any>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  if (!data) return null;
  const d = draft ?? data.settings;
  const num = (k: string, w = "w-28") => (
    <input type="number" min={0} className={w} value={d[k]} onChange={(e) => setD({ ...d, [k]: Number(e.target.value) })} />
  );
  async function save() {
    try { await send("PUT", "/api/futures/settings", d); setD(null); reload(); setMsg({ ok: true, text: "Saved. Used from the next scan." }); }
    catch (e) { setMsg({ ok: false, text: String(e) }); }
  }
  async function refresh() {
    setBusy(true);
    try { await post("/api/futures/refresh"); reload(); setMsg({ ok: true, text: "Contract lists refreshed." }); }
    catch (e) { setMsg({ ok: false, text: String(e) }); }
    finally { setBusy(false); }
  }
  return (
    <Card title={`Crypto futures scanner · ${data.scanned_total} coins scanned`}>
      <p className="mb-3 text-sm text-zinc-400">Scans every USDT perpetual on the exchanges you switch on, using their public market data (no API keys). A coin listed on both is scanned once, on the exchange you prefer. Futures signals go to the app and Telegram; they are never auto-traded, because auto-trading runs through your MT5 broker.</p>
      <Table head={["Exchange", "Scan", "Listed", "Scanned", "List updated", ""]}>
        {data.exchanges.map((e: any) => {
          const key = e.key === "binance_futures" ? "binance_enabled" : "gate_enabled";
          return (
            <tr key={e.key}>
              <td>{e.name}</td>
              <td><input type="checkbox" checked={d[key]} onChange={(x) => setD({ ...d, [key]: x.target.checked })} /></td>
              <td>{e.listed}</td><td>{e.scanned}</td>
              <td className="text-xs text-zinc-400">{e.fetched_at ? new Date(e.fetched_at).toLocaleString() : "not yet"}</td>
              <td>{e.error && <span title={e.error} className="block max-w-sm truncate"><Pill tone="red">{e.error}</Pill></span>}</td>
            </tr>
          );
        })}
      </Table>
      <div className="mt-3 grid gap-2 text-sm md:grid-cols-2">
        <label className="flex items-center gap-2">Coin on both exchanges: scan it on
          <select value={d.prefer} onChange={(e) => setD({ ...d, prefer: e.target.value })}>
            <option value="binance_futures">Binance</option><option value="gate_futures">Gate.io</option>
          </select>
        </label>
        <label className="flex items-center gap-2">Skip coins with 24h volume under $ {num("min_volume_usd", "w-36")} <span className="text-xs text-zinc-500">(0 = scan all)</span></label>
        <label className="flex items-center gap-2">Scan only the {num("max_symbols", "w-20")} most traded coins <span className="text-xs text-zinc-500">(0 = no cap)</span></label>
        <label className="flex items-center gap-2">Full multi-timeframe analysis for the top {num("shortlist_size", "w-20")} futures each scan</label>
        <label className="flex items-center gap-2 md:col-span-2"><input type="checkbox" checked={d.skip_core_coins} onChange={(e) => setD({ ...d, skip_core_coins: e.target.checked })} />
          Skip BTC, ETH, SOL, XRP and BNB here (already scanned as spot crypto, so you do not get the same idea twice)</label>
      </div>
      {data.top?.length > 0 && (
        <p className="mt-3 text-xs text-zinc-500">Most traded now: {data.top.map((t: any) => `${t.symbol} (${usd(t.volume_usd)})`).join(", ")}</p>
      )}
      <div className="mt-3 flex items-center gap-3">
        <button className="primary" disabled={!token} onClick={save}>Save futures scanner</button>
        <button className="secondary" disabled={!token || busy} onClick={refresh}>{busy ? "Refreshing…" : "Refresh contract lists now"}</button>
        {!token && <span className="text-xs text-zinc-500">Save your API token above first.</span>}
        {msg && <span className={`text-xs ${msg.ok ? "text-emerald-400" : "text-rose-400"}`}>{msg.text}</span>}
      </div>
    </Card>
  );
}
