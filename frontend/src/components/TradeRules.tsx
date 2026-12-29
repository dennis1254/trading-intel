"use client";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { send } from "@/lib/api";
import { Card } from "./ui";

const TFS = [["H4", "H4"], ["D1", "Daily"], ["W1", "Weekly"]] as const;
const CATS = [["major", "Majors"], ["minor", "Minors (crosses)"], ["exotic", "Exotics"], ["metal", "Metals"], ["commodity", "Commodities"], ["index", "Indices"], ["crypto", "Crypto"], ["binance_futures", "Binance futures"], ["gate_futures", "Gate.io futures"]] as const;

const TIPS: Record<string, string> = {
  major: "EURUSD, GBPUSD, USDJPY, USDCHF, USDCAD, AUDUSD, NZDUSD",
  minor: "All 21 crosses without USD: EURGBP, EURJPY, GBPJPY, AUDJPY, EURCHF, AUDNZD and the rest",
  exotic: "USD or EUR/GBP against an emerging-market currency: USDZAR, USDMXN, USDTRY, EURTRY and others",
  metal: "Gold and silver", commodity: "USOIL, UKOIL, natural gas, platinum, palladium, copper, aluminium, nickel, lead, zinc", index: "NAS100, US30, SPX500, GER40, UK100, JPN225", crypto: "BTC, ETH, SOL, XRP, BNB", binance_futures: "Binance USDT-M perpetuals from the futures scanner", gate_futures: "Gate.io USDT perpetuals from the futures scanner",
};

function toggle(list: string[], v: string, on: boolean) {
  return on ? Array.from(new Set([...list, v])) : list.filter((x) => x !== v);
}

/** Take-profit before H4/D1/W1 blocks, closing currency trades before the day ends, overbought/oversold levels, and confirmed setups only. */
export function TradeRules() {
  const { data, reload } = useApi<any>("/api/trade-rules");
  const token = useToken();
  const [draft, setD] = useState<any>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = draft ?? data;   // your unsaved edits, else what is saved
  if (!d) return null;
  const num = (k: string, step = "1", w = "w-20") => (
    <input type="number" step={step} className={w} value={d[k]} onChange={(e) => setD({ ...d, [k]: Number(e.target.value) })} />
  );
  async function save() {
    try { await send("PUT", "/api/trade-rules", d); setD(null); setMsg({ ok: true, text: "Saved. Used from the next scan, by auto-trading now, and by backtests you start from now on." }); reload(); }
    catch (e) { setMsg({ ok: false, text: String(e) }); }
  }
  return (
    <Card title="Trade rules">
      <div className="grid gap-4 text-sm md:grid-cols-2">
        <div className="space-y-2 rounded border border-zinc-800 p-3">
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={d.block_tp} onChange={(e) => setD({ ...d, block_tp: e.target.checked })} />
            Take-profit before higher-timeframe blocks
          </label>
          <p className="text-xs text-zinc-400">If an opposing order block on these timeframes sits between the entry and TP1, TP1 is moved just in front of it, because price often reverses there. The normal minimum R:R is ignored for that trade. Auto-trading then uses TP1 as its take-profit.</p>
          <div className="flex flex-wrap gap-3">{TFS.map(([v, l]) => (
            <label key={v} className="flex items-center gap-1"><input type="checkbox" checked={d.block_timeframes.includes(v)} onChange={(e) => setD({ ...d, block_timeframes: toggle(d.block_timeframes, v, e.target.checked) })} />{l}</label>
          ))}</div>
          <div>Lowest R:R still accepted: 1:{num("block_min_rr", "0.1", "w-20")} <span className="text-xs text-zinc-500">(0 = any)</span></div>
          <div>Place TP1 {num("block_buffer_r", "0.01", "w-20")} × risk in front of the block</div>
        </div>
        <div className="space-y-2 rounded border border-zinc-800 p-3">
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={d.eod_close} onChange={(e) => setD({ ...d, eod_close: e.target.checked })} />
            Close trades before the end of the trading day
          </label>
          <p className="text-xs text-zinc-400">The FX day ends at 17:00 New York time: 23:00 WAT in winter and 22:00 WAT while the US is on daylight saving (handled automatically). Open trades are closed before it, unfilled orders cancelled, and no new trade opens near it.</p>
          <div className="flex flex-wrap gap-3">{CATS.map(([v, l]) => (
            <label key={v} title={TIPS[v]} className="flex items-center gap-1"><input type="checkbox" checked={d.eod_categories.includes(v)} onChange={(e) => setD({ ...d, eod_categories: toggle(d.eod_categories, v, e.target.checked) })} />{l}</label>
          ))}</div>
          <div>Close {num("eod_minutes_before")} minutes before the close</div>
          <div>No new trades in the last {num("eod_no_new_minutes")} minutes</div>
        </div>
        <div className="space-y-2 rounded border border-zinc-800 p-3">
          <div className="font-medium">Overbought and oversold (H1 RSI)</div>
          <p className="text-xs text-zinc-400">Buying when overbought, or selling when oversold, takes points off the score and puts a warning on the signal. 70 and 30 are the standard levels; 80 and 20 flag only extremes. The skip setting on the Auto-trading page uses the same levels.</p>
          <div>Overbought at {num("rsi_overbought")} or more <span className="text-xs text-zinc-500">(55 to 95)</span></div>
          <div>Oversold at {num("rsi_oversold")} or less <span className="text-xs text-zinc-500">(5 to 45)</span></div>
          <div>Take {num("stretched_penalty")} points off the score <span className="text-xs text-zinc-500">(0 to 20)</span></div>
        </div>
        <div className="space-y-2 rounded border border-zinc-800 p-3">
          <label className="flex items-center gap-2 font-medium">
            <input type="checkbox" checked={!!d.confirmed_only} onChange={(e) => setD({ ...d, confirmed_only: e.target.checked })} />
            Only publish confirmed setups
          </label>
          <p className="text-xs text-zinc-400">Setups still waiting for their entry confirmation, or held back by high-impact news in the next 2 hours, are not published, alerted or counted in your signal results. If one is confirmed by a later hourly scan, it is published then. Auto-trading and backtests already skip unconfirmed setups, so their trades hardly change.</p>
        </div>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <button className="primary" disabled={!token} onClick={save}>Save trade rules</button>
        {!token && <span className="text-xs text-zinc-500">Save your API token above first.</span>}
        {msg && <span className={`text-xs ${msg.ok ? "text-emerald-400" : "text-rose-400"}`}>{msg.text}</span>}
      </div>
    </Card>
  );
}
