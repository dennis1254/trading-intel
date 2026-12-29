"use client";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { post, send, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Stat, Table } from "@/components/ui";
import { confirmDialog } from "@/components/ConfirmDialog";
import { TakeProfitFields, type Exits } from "@/components/TakeProfit";
import { ClaudePresetInfo } from "@/components/ClaudePreset";
import TradeHistory from "@/components/TradeHistory";

type S = Record<string, any>;

const FIELDS: { k: string; label: string; help: string; step?: string; opts?: string[] }[] = [
  { k: "min_score", label: "Minimum score", help: "Only signals scoring at least this are executed. Strategies with their own score below use that instead.", step: "1" },
  { k: "risk_pct", label: "Risk per trade (%)", help: "Lot size is worked out from this and the stop-loss (max 20).", step: "0.1" },
  { k: "max_risk_amount", label: "Maximum risk per trade (amount)", help: "In your account's currency. If the risk % comes to more than this, the lot size is worked out from this amount instead. A trade is refused if even the smallest lot would lose more. 0 = no limit.", step: "1" },
  { k: "max_trades_per_day", label: "Trades per day", help: "New orders stop after this many (day in WAT).", step: "1" },
  { k: "max_open_trades", label: "Open trades at once", help: "Including unfilled limit orders.", step: "1" },
  { k: "daily_loss_pct", label: "Daily loss limit (%)", help: "No new orders once today's realised + open loss reaches this (max 100).", step: "0.1" },
  { k: "breakeven_at_r", label: "Breakeven at (R)", help: "Stop moves to entry + spread once price is this many R in profit. 0 = off. Strategies that follow their own exits use their own trigger.", step: "0.1" },
  { k: "breakeven_buffer_pips", label: "Breakeven buffer (pips)", help: "Extra pips beyond entry + spread.", step: "0.1" },
  { k: "exit_tf", label: "Change of direction timeframe", help: "A CHOCH against the trade on a closed candle of this timeframe closes it.", opts: ["M5", "M15", "M30", "H1", "H4"] },
  { k: "max_signal_age_min", label: "Max signal age (min)", help: "Older signals are not executed.", step: "1" },
  { k: "max_entry_drift_r", label: "Max entry drift (R)", help: "Market orders are skipped if price has run this far past the entry.", step: "0.05" },
];

const CAT_LABEL: Record<string, string> = { major: "Majors", minor: "Minors (crosses)", exotic: "Exotics", metal: "Metals", commodity: "Commodities", index: "Indices", crypto: "Crypto" };

function flip(list: string[], vs: string[], on: boolean) {
  return on ? Array.from(new Set([...list, ...vs])) : list.filter((x) => !vs.includes(x));
}

// Which pairs auto-trading may place orders on. Same layout as the alert routing pair picker.
function PairPicker({ d, setD, cats }: { d: S; setD: (d: S) => void; cats: Record<string, string[]> }) {
  const chosen: string[] = d.symbols ?? [];
  return (
    <div className="space-y-2">
      <div className="font-medium">Pairs eligible for auto-trading</div>
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-2"><input type="radio" checked={!!d.all_symbols} onChange={() => setD({ ...d, all_symbols: true })} />Trade every pair</label>
        <label className="flex items-center gap-2"><input type="radio" checked={!d.all_symbols} onChange={() => setD({ ...d, all_symbols: false })} />Trade only the pairs ticked below</label>
      </div>
      {d.all_symbols && (
        <label className="flex items-center gap-2"><input type="checkbox" checked={!!d.commodities} onChange={(e) => setD({ ...d, commodities: e.target.checked })} />Include commodities (oil, gas, platinum, palladium, base metals)</label>
      )}
      {!d.all_symbols && (
        <div className="rounded border border-zinc-800 p-3">
          <div className="font-medium">Pairs <span className="font-normal text-zinc-500">({chosen.length ? `${chosen.length} chosen` : "none ticked = nothing is auto-traded"})</span></div>
          {Object.entries(cats).map(([cat, syms]) => {
            const allOn = syms.every((x) => chosen.includes(x));
            return (
              <div key={cat} className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
                <label className="flex w-40 items-center gap-1 text-zinc-300"><input type="checkbox" checked={allOn}
                  onChange={(e) => setD({ ...d, symbols: flip(chosen, syms, e.target.checked) })} />{CAT_LABEL[cat] ?? cat}</label>
                {syms.map((x) => (
                  <label key={x} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={chosen.includes(x)}
                    onChange={(e) => setD({ ...d, symbols: flip(chosen, [x], e.target.checked) })} />{x}</label>
                ))}
              </div>
            );
          })}
          {!chosen.length && <p className="mt-2 text-xs text-amber-300">No pair is ticked, so no signal will be auto-traded.</p>}
        </div>
      )}
      <p className="text-xs text-zinc-500">Signals on other pairs still appear in the app and still go to Telegram by your alert routing; they are just not traded.</p>
    </div>
  );
}

type StratOpt = { key: string; name: string; custom: boolean; enabled: boolean };

// Tick boxes for a list of strategies; switched-off strategies are greyed (they publish no signals).
function StrategyChecks({ opts, value, onChange }: { opts: StratOpt[]; value: string[]; onChange: (v: string[]) => void }) {
  return (
    <div className="flex flex-wrap gap-x-4 gap-y-1">
      {opts.map((o) => (
        <label key={o.key} className={`flex items-center gap-1 text-xs ${o.enabled ? "" : "text-zinc-500"}`}
          title={o.enabled ? "" : "Switched off on the Strategies page, so it publishes no signals to trade"}>
          <input type="checkbox" checked={value.includes(o.key)} onChange={(e) => onChange(flip(value, [o.key], e.target.checked))} />
          {o.name}{!o.enabled && " (off)"}</label>
      ))}
    </div>
  );
}

// Which strategies auto-trading may use: one choice for every pair, plus optional per-pair choices that replace it.
function StrategyPicker({ d, setD, opts, cats }: { d: S; setD: (d: S) => void; opts: StratOpt[]; cats: Record<string, string[]> }) {
  const chosen: string[] = d.strategies ?? [];
  const pairs: Record<string, string[]> = d.pair_strategies ?? {};
  const [add, setAdd] = useState("");
  const setPair = (sym: string, keys: string[] | null) => {
    const next = { ...pairs };
    if (keys === null) delete next[sym]; else next[sym] = keys;
    setD({ ...d, pair_strategies: next });
  };
  const known = new Set(opts.map((o) => o.key));
  const free = Object.values(cats).flat().filter((x) => !(x in pairs));
  return (
    <div className="space-y-2">
      <div className="font-medium">Strategies used for auto-trading</div>
      <div className="flex flex-wrap gap-4">
        <label className="flex items-center gap-2"><input type="radio" checked={d.all_strategies !== false} onChange={() => setD({ ...d, all_strategies: true })} />Every strategy that is switched on</label>
        <label className="flex items-center gap-2"><input type="radio" checked={d.all_strategies === false} onChange={() => setD({ ...d, all_strategies: false })} />Only the strategies ticked below</label>
      </div>
      {d.all_strategies === false && (
        <div className="rounded border border-zinc-800 p-3">
          <StrategyChecks opts={opts} value={chosen} onChange={(v) => setD({ ...d, strategies: v })} />
          {!chosen.length && <p className="mt-2 text-xs text-amber-300">No strategy is ticked, so only pairs with their own choice below are auto-traded.</p>}
        </div>
      )}
      <div className="rounded border border-zinc-800 p-3 space-y-3">
        <div className="text-zinc-300">Per-pair strategies <span className="text-xs text-zinc-500">(replace the choice above for that pair)</span></div>
        {!Object.keys(pairs).length && <p className="text-xs text-zinc-500">None. Every pair uses the choice above.</p>}
        {Object.entries(pairs).map(([sym, keys]) => (
          <div key={sym} className="space-y-1">
            <div className="flex items-center gap-3">
              <span className="font-medium">{sym}</span>
              <span className="text-xs text-zinc-500">{keys.length ? `${keys.length} strateg${keys.length === 1 ? "y" : "ies"}` : "none ticked = this pair is not auto-traded"}</span>
              <button className="secondary !px-2 !py-0.5 text-xs" onClick={() => setPair(sym, null)}>Remove</button>
            </div>
            <StrategyChecks opts={opts} value={keys} onChange={(v) => setPair(sym, v)} />
            {keys.filter((k) => !known.has(k)).map((k) => <p key={k} className="text-xs text-amber-300">{k} no longer exists.</p>)}
          </div>
        ))}
        <div className="flex items-center gap-2">
          <select value={add} onChange={(e) => setAdd(e.target.value)}>
            <option value="">Choose a pair…</option>
            {Object.entries(cats).map(([cat, syms]) => (
              <optgroup key={cat} label={CAT_LABEL[cat] ?? cat}>{syms.filter((x) => free.includes(x)).map((x) => <option key={x}>{x}</option>)}</optgroup>
            ))}
          </select>
          <button className="secondary text-xs" disabled={!add} onClick={() => { setPair(add, d.all_strategies === false ? [...chosen] : []); setAdd(""); }}>Add strategies for this pair</button>
        </div>
      </div>
      <p className="text-xs text-zinc-500">Only strategies switched on in Strategies publish signals. Signals from strategies not chosen here still appear in the app and on Telegram; they are just not traded.</p>
    </div>
  );
}

// Minimum score per strategy: blank = the general minimum score.
function StrategyScores({ d, setD, opts, publish }: { d: S; setD: (d: S) => void; opts: StratOpt[]; publish?: { default: number; crypto: number } }) {
  const scores: Record<string, number> = d.strategy_min_scores ?? {};
  const set = (key: string, v: string) => {
    const next = { ...scores };
    if (v === "") delete next[key]; else next[key] = Number(v);
    setD({ ...d, strategy_min_scores: next });
  };
  const known = new Set(opts.map((o) => o.key));
  const gone = Object.keys(scores).filter((k) => !known.has(k));
  return (
    <div className="space-y-2">
      <div className="font-medium">Minimum score per strategy <span className="font-normal text-zinc-500">(blank = the general minimum score, {d.min_score})</span></div>
      <div className="grid gap-x-6 gap-y-2 rounded border border-zinc-800 p-3 md:grid-cols-2 xl:grid-cols-3">
        {opts.map((o) => (
          <label key={o.key} className={`flex items-center justify-between gap-3 text-xs ${o.enabled ? "" : "text-zinc-500"}`}
            title={o.enabled ? "" : "Switched off on the Strategies page, so it publishes no signals to trade"}>
            <span>{o.name}{!o.enabled && " (off)"}</span>
            <input type="number" min={0} max={100} step="1" className="w-20 shrink-0" placeholder={String(d.min_score)}
              value={scores[o.key] ?? ""} onChange={(e) => set(o.key, e.target.value)} />
          </label>
        ))}
        {gone.map((k) => (
          <div key={k} className="flex items-center justify-between gap-3 text-xs text-amber-300">{k} no longer exists.
            <button className="secondary !px-2 !py-0.5 text-xs" onClick={() => set(k, "")}>Remove</button></div>
        ))}
      </div>
      {publish && <p className="text-xs text-zinc-500">A score set here is the one that counts: that strategy is traded from it, even below {publish.default}. Its extra signals also appear in the app and on Telegram. Strategies left blank still need at least {publish.default} ({publish.crypto} for crypto).</p>}
    </div>
  );
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
type Win = { start: string; end: string; days: number[]; label: string };
type Period = { start: string; end: string; label: string };

// A list of weekly time windows (WAT): from, to, which days, optional name.
function WindowList({ items, onChange, add, empty }: { items: Win[]; onChange: (w: Win[]) => void; add: string; empty: string }) {
  const set = (i: number, patch: Partial<Win>) => onChange(items.map((w, j) => (j === i ? { ...w, ...patch } : w)));
  return (
    <div className="space-y-2">
      {!items.length && <p className="text-xs text-zinc-500">{empty}</p>}
      {items.map((w, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2">
          <input className="w-36" placeholder="Name (optional)" value={w.label} onChange={(e) => set(i, { label: e.target.value })} />
          <input type="time" value={w.start} onChange={(e) => set(i, { start: e.target.value })} />
          <span className="text-zinc-500">to</span>
          <input type="time" value={w.end} onChange={(e) => set(i, { end: e.target.value })} />
          {DAYS.map((name, d) => (
            <label key={d} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={w.days.includes(d)}
              onChange={(e) => set(i, { days: e.target.checked ? [...w.days, d].sort() : w.days.filter((x) => x !== d) })} />{name}</label>
          ))}
          <button className="secondary !px-2 !py-0.5 text-xs" onClick={() => onChange(items.filter((_, j) => j !== i))}>Remove</button>
          {w.start > w.end && <span className="text-xs text-zinc-500">runs past midnight</span>}
          {w.start === w.end && <span className="text-xs text-zinc-500">whole day</span>}
        </div>
      ))}
      <button className="secondary text-xs" onClick={() => onChange([...items, { start: "08:00", end: "12:00", days: [0, 1, 2, 3, 4], label: "" }])}>{add}</button>
    </div>
  );
}

// When auto-trading may open new trades: chosen sessions / custom hours, and blackouts.
function TradingHours({ d, setD, hours }: { d: S; setD: (d: S) => void; hours: any }) {
  const chosen: string[] = d.sessions ?? [];
  const sched: Record<string, string> = Object.fromEntries((hours?.schedule ?? []).map((r: any) => [r.session, `${r.start}-${r.end}`]));
  const lon = hours?.schedule?.find((r: any) => r.session === "London"), ny = hours?.schedule?.find((r: any) => r.session === "New York");
  if (lon && ny) sched["London/New York overlap"] = `${ny.start}-${lon.end}`;
  const periods: Period[] = d.blackout_periods ?? [];
  const setP = (i: number, patch: Partial<Period>) => setD({ ...d, blackout_periods: periods.map((p, j) => (j === i ? { ...p, ...patch } : p)) });
  return (
    <div className="space-y-3">
      <div>
        <div className="font-medium">Trading hours <span className="font-normal text-zinc-500">(times in WAT; new orders only, open trades are always managed)</span></div>
        <div className="mt-1 flex flex-wrap gap-4">
          <label className="flex items-center gap-2"><input type="radio" checked={!d.session_filter} onChange={() => setD({ ...d, session_filter: false })} />Trade at any time the market is open</label>
          <label className="flex items-center gap-2"><input type="radio" checked={!!d.session_filter} onChange={() => setD({ ...d, session_filter: true })} />Trade only in the sessions or hours below</label>
        </div>
      </div>
      {d.session_filter && (
        <div className="space-y-3 rounded border border-zinc-800 p-3">
          <div>
            <div className="text-zinc-300">Sessions <span className="text-xs text-zinc-500">(follow daylight saving; today&apos;s times shown)</span></div>
            <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
              {(hours?.session_choices ?? []).map((x: string) => (
                <label key={x} className="flex items-center gap-1"><input type="checkbox" checked={chosen.includes(x)}
                  onChange={(e) => setD({ ...d, sessions: flip(chosen, [x], e.target.checked) })} />{x}
                  {sched[x] && <span className="text-xs text-zinc-500">{sched[x]}</span>}</label>
              ))}
            </div>
          </div>
          <div>
            <div className="text-zinc-300">Custom trading windows <span className="text-xs text-zinc-500">(also allowed, on top of the sessions ticked)</span></div>
            <WindowList items={d.trade_windows ?? []} onChange={(w) => setD({ ...d, trade_windows: w })} add="Add a trading window" empty="None." />
          </div>
          {!chosen.length && !(d.trade_windows ?? []).length && <p className="text-xs text-amber-300">No session or window is chosen, so nothing will be auto-traded.</p>}
        </div>
      )}
      <div className="space-y-3 rounded border border-zinc-800 p-3">
        <div>
          <div className="text-zinc-300">Do not trade (weekly) <span className="text-xs text-zinc-500">e.g. Monday open, Friday afternoon, the daily rollover</span></div>
          <WindowList items={d.blackouts ?? []} onChange={(w) => setD({ ...d, blackouts: w })} add="Add a no-trade time" empty="None." />
        </div>
        <div>
          <div className="text-zinc-300">Do not trade (dates) <span className="text-xs text-zinc-500">e.g. holidays, NFP or FOMC day</span></div>
          <div className="mt-1 space-y-2">
            {periods.map((p, i) => (
              <div key={i} className="flex flex-wrap items-center gap-2">
                <input className="w-36" placeholder="Name (optional)" value={p.label} onChange={(e) => setP(i, { label: e.target.value })} />
                <input type="datetime-local" value={p.start} onChange={(e) => setP(i, { start: e.target.value })} />
                <span className="text-zinc-500">to</span>
                <input type="datetime-local" value={p.end} onChange={(e) => setP(i, { end: e.target.value })} />
                <button className="secondary !px-2 !py-0.5 text-xs" onClick={() => setD({ ...d, blackout_periods: periods.filter((_, j) => j !== i) })}>Remove</button>
              </div>
            ))}
            <button className="secondary text-xs" onClick={() => {
              const t = new Date(Date.now() + 3600_000).toLocaleString("sv-SE", { timeZone: "Africa/Lagos" }).slice(0, 16).replace(" ", "T");
              setD({ ...d, blackout_periods: [...periods, { start: t.slice(0, 11) + "00:00", end: t.slice(0, 11) + "23:59", label: "" }] });
            }}>Add a no-trade date</button>
          </div>
        </div>
      </div>
    </div>
  );
}

function Settings({ s, cats, strategies, publish, hours, onSaved, disabled }: { s: S; cats: Record<string, string[]>; strategies: StratOpt[]; publish?: { default: number; crypto: number }; hours: any; onSaved: () => void; disabled: boolean }) {
  const [d, setD] = useState<S>(s);
  const [err, setErr] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const { data: rules } = useApi<any>("/api/trade-rules");
  async function save(next: S) {
    setErr(null); setOk(false);
    try { await send("PUT", "/api/exec/settings", next); setOk(true); onSaved(); } catch (e) { setErr(String(e)); }
  }
  return (
    <div className="space-y-3 text-sm">
      <div className="grid gap-3 md:grid-cols-3">
        {FIELDS.map((f) => (
          <label key={f.k} className="flex flex-col gap-1" title={f.help}>{f.label}
            {f.opts ? <select value={d[f.k]} onChange={(e) => setD({ ...d, [f.k]: e.target.value })}>{f.opts.map((o) => <option key={o}>{o}</option>)}</select>
              : <input type="number" step={f.step} value={d[f.k]} onChange={(e) => setD({ ...d, [f.k]: Number(e.target.value) })} />}
            <span className="text-xs text-zinc-500">{f.help}</span>
          </label>
        ))}
        <label className="flex items-center gap-2 self-start pt-6">
          <input type="checkbox" checked={!!d.exit_on_choch} onChange={(e) => setD({ ...d, exit_on_choch: e.target.checked })} />
          Exit on a confirmed change of direction</label>
        <label className="flex items-start gap-2 pt-6">
          <input type="checkbox" className="mt-1" checked={!!d.skip_stretched} onChange={(e) => setD({ ...d, skip_stretched: e.target.checked })} />
          <span>Skip overbought buys and oversold sells
            <span className="block text-xs text-zinc-500">{rules ? `No BUY when H1 RSI is ${rules.rsi_overbought} or more, no SELL when it is ${rules.rsi_oversold} or less` : "Uses the H1 RSI levels"} (change the levels under Settings, Trade rules). The signals still appear in the app and on Telegram.</span></span></label>
      </div>
      <div className="space-y-1">
        <TakeProfitFields d={d as Exits} set={(p) => setD({ ...d, ...p })} name="live-tp" />
        <p className="text-xs text-zinc-500">A strategy with &quot;Auto-trading follows this strategy&apos;s exits&quot; ticked (Strategies page) uses its own target instead, for the whole position. Test these settings first under Backtests, Exits.</p>
      </div>
      <PairPicker d={d} setD={setD} cats={cats} />
      <StrategyPicker d={d} setD={setD} opts={strategies} cats={cats} />
      <StrategyScores d={d} setD={setD} opts={strategies} publish={publish} />
      <TradingHours d={d} setD={setD} hours={hours} />
      {err && <Banner tone="red">{err}</Banner>}
      <div className="flex items-center gap-3">
        <button className="primary" disabled={disabled} onClick={() => save({ ...d, enabled: s.enabled })}>Save settings</button>
        {ok && <span className="text-emerald-400">Saved.</span>}
      </div>
    </div>
  );
}

// Claude's strategies and settings in place of your own, which are kept and come back when this is switched off.
function ClaudePreset({ s, claude, strategies, disabled, act }: { s: S; claude: any; strategies: StratOpt[]; disabled: boolean; act: (f: () => Promise<any>, done?: string) => void }) {
  const [risk, setRisk] = useState(String(s.claude_risk_pct));
  const on = !!s.claude_preset;
  const valid = Number(risk) >= 0.1 && Number(risk) <= 5;
  async function toggle() {
    if (!on && !await confirmDialog({ title: "Use Claude's strategy and settings?", confirmLabel: "Use them", dismissLabel: "Keep mine",
      message: `Auto-trading will buy index dips and gold breakouts only, risking ${risk}% per trade. Your own strategies, pairs, scores and limits stop applying until you untick this; they are kept.` })) return;
    act(() => send("PUT", "/api/exec/settings", { claude_preset: !on, ...(on ? {} : { claude_risk_pct: Number(risk) }) }), on ? "Back to your own settings." : "Auto-trading now uses Claude's strategy and settings.");
  }
  return (
    <div className="mb-4 space-y-3 rounded border border-zinc-700 p-3 text-sm">
      <label className="flex items-center gap-2 font-medium"><input type="checkbox" checked={on} disabled={disabled || (!on && !valid)} onChange={toggle} />Use Claude&apos;s strategy and settings</label>
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex flex-col gap-1">Risk per trade with these (%)
          <input type="number" min={0.1} max={5} step="0.1" className="w-24" value={risk} onChange={(e) => setRisk(e.target.value)} /></label>
        {on && Number(risk) !== s.claude_risk_pct && <button className="secondary" disabled={disabled || !valid}
          onClick={() => act(() => send("PUT", "/api/exec/settings", { claude_risk_pct: Number(risk) }), "Saved.")}>Save risk</button>}
        <span className="text-xs text-zinc-500">0.1 to 5. Tested at 1.{s.max_risk_amount > 0 && ` Your maximum of ${s.max_risk_amount} per trade still applies.`}</span>
      </div>
      <ClaudePresetInfo claude={claude} settings={{ ...claude.settings, risk_pct: s.claude_risk_pct }} label={(k) => strategies.find((o) => o.key === k)?.name ?? k} />
      <p className="text-xs text-zinc-500">Ticking this does not switch auto-execution on or arm live trading.</p>
    </div>
  );
}

// Where an open trade closes. A TP1 held at the R limit can be switched to the signal's own TP1 while it is open, and back.
function Targets({ t, disabled, act }: { t: any; disabled: boolean; act: (f: () => Promise<any>, done?: string) => void }) {
  const p = t.tp1_part;
  if (!p) return <>{t.tp ?? "—"}</>;
  const own = p.limit_tp != null && p.tp === p.signal_tp;
  const to = own ? p.limit_tp : p.signal_tp;
  return (
    <div className="space-y-1">
      <div>{+p.tp.toPrecision(7)} <span className="text-xs text-zinc-500">TP1, {p.volume} lots{p.closed_at ? `, closed (P/L ${p.profit ?? "—"})` : p.limit_tp != null ? (own ? ", the signal's own" : ", at your limit") : ""}</span></div>
      <div>{t.tp} <span className="text-xs text-zinc-500">the rest</span></div>
      {t.status === "open" && !p.closed_at && p.limit_tp != null && (
        <button className="secondary !px-2 !py-0.5 text-xs" disabled={disabled}
          onClick={() => act(() => post(`/api/exec/trades/${t.id}/tp1`, { use: own ? "limit" : "signal" }), `${t.symbol}: TP1 moved to ${+to.toPrecision(7)}.`)}>
          {own ? "Back to the limit" : "Use the signal's TP1"} ({+to.toPrecision(7)})</button>
      )}
    </div>
  );
}

export default function Trading() {
  const { data, loading, error, reload } = useApi<any>("/api/exec", 15_000);
  const token = useToken();
  const [msg, setMsg] = useState<string | null>(null);
  const [confirm, setConfirm] = useState("");

  async function act(f: () => Promise<any>, done?: string) {
    setMsg(null);
    try { await f(); if (done) setMsg(done); reload(); } catch (e) { setMsg(String(e)); }
  }

  const s = data?.settings, st = data?.state, acc = data?.account;
  const working = (data?.trades ?? []).filter((t: any) => ["sending", "pending", "open"].includes(t.status));
  const live = acc && !acc.demo;

  return (
    <div className="space-y-4">
      <State loading={loading} error={error} />
      {!token && <Banner>Set your API token on the Settings page to change anything here.</Banner>}
      {msg && <Banner tone={msg.startsWith("Error") || msg.includes("HTTP") ? "red" : "amber"}>{msg}</Banner>}
      {data && (
        <>
          {data.bridge_error && <Banner tone="red">MT5 bridge: {data.bridge_error}</Banner>}
          {st.killed && <Banner tone="red">Kill switch engaged {wat(st.killed_at)}. No new orders are sent until you resume.</Banner>}
          {s.enabled && data.trading_hours && !data.trading_hours.open && <Banner>Outside trading hours now: {data.trading_hours.reason}. Signals are not auto-traded until the window opens.</Banner>}
          {live && !st.live_armed && <Banner tone="red">This MT5 login is a real-money account. Orders are blocked until you arm live trading below.</Banner>}

          <div className="grid gap-4 md:grid-cols-4">
            <Stat label="Auto-execution" value={(st.killed ? "Stopped (kill switch)" : s.enabled ? "On" : "Off") + (s.claude_preset ? " · Claude's settings" : s.all_symbols ? "" : ` · ${s.symbols.length} pair${s.symbols.length === 1 ? "" : "s"}`)
              + (!s.claude_preset && s.all_strategies === false ? ` · ${s.strategies.length} strateg${s.strategies.length === 1 ? "y" : "ies"}` : "")}
              tone={st.killed ? "text-rose-400" : s.enabled ? "text-emerald-400" : "text-zinc-400"} />
            <Stat label="Account" value={acc ? `${acc.demo ? "Demo" : "LIVE"} · ${acc.server}` : "not connected"} tone={live ? "text-rose-400" : undefined} />
            <Stat label="Balance / equity" value={acc ? `${acc.balance.toFixed(2)} / ${acc.equity.toFixed(2)} ${acc.currency}` : "—"} />
            <Stat label="Bridge" value={acc ? `${acc.trading_enabled_on_bridge ? "trading on" : "trading off"}, Algo Trading ${acc.algo_trading_on ? "on" : "off"}` : "—"}
              tone={acc && acc.trading_enabled_on_bridge && acc.algo_trading_on ? "text-emerald-400" : "text-amber-300"} />
          </div>

          <Card title="Controls">
            <div className="flex flex-wrap items-center gap-3 text-sm">
              {s.enabled
                ? <button className="secondary" disabled={!token} onClick={() => act(() => send("PUT", "/api/exec/settings", { enabled: false }), "Auto-execution switched off. Open trades are still managed.")}>Switch auto-execution off</button>
                : <button className="primary" disabled={!token} onClick={() => act(() => send("PUT", "/api/exec/settings", { enabled: true }), "Auto-execution switched on.")}>Switch auto-execution on</button>}
              {st.killed
                ? <button className="secondary" disabled={!token} onClick={() => act(() => post("/api/exec/resume"), "Kill switch released.")}>Resume</button>
                : <button className="danger !border-rose-500 !bg-rose-600 !px-5 !py-2 font-semibold !text-white hover:!bg-rose-500" disabled={!token}
                    onClick={async () => { if (await confirmDialog({ title: "Engage the kill switch?", message: "This cancels every pending order, closes every open position the platform opened, and stops new orders.",
                      confirmLabel: "Close all and stop", dismissLabel: "Go back", danger: true })) act(() => post("/api/exec/kill"), "Kill switch engaged."); }}>
                    KILL SWITCH: close all and stop</button>}
            </div>
            <p className="mt-3 text-xs text-zinc-500">Only published signals from the hourly scan are executed (not manual scans), never from simulated data, always with a stop-loss. Trades you place yourself in MT5 are never touched.</p>
          </Card>

          <Card title="Live (real-money) trading">
            {st.live_armed ? (
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <Pill tone="red">ARMED {wat(st.live_armed_at)}</Pill>
                <button className="secondary" disabled={!token} onClick={() => act(() => post("/api/exec/live", { arm: false }), "Live trading disarmed.")}>Disarm live trading</button>
              </div>
            ) : (
              <div className="space-y-2 text-sm">
                <p className="text-zinc-300">Demo accounts trade automatically once execution is on. A real-money account also needs two things: <b>MT5_ALLOW_LIVE=yes</b> in <code>mt5bridge/.env</code> on your PC, and arming here.</p>
                <div className="flex flex-wrap items-center gap-2">
                  <input className="w-64" placeholder={`type ${data.live_confirmation}`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
                  <button className="danger" disabled={!token || confirm !== data.live_confirmation}
                    onClick={() => act(() => post("/api/exec/live", { arm: true, confirmation: confirm }), "Live trading armed.")}>Arm live trading</button>
                </div>
              </div>
            )}
          </Card>

          <Card title="Open trades and orders">
            {!working.length ? <p className="text-sm text-zinc-500">None.</p> : (
              <Table head={["Symbol", "Side", "Status", "Lots", "Entry", "Stop", "TP", "Risk", "Opened", "Breakeven"]}>
                {working.map((t: any) => (
                  <tr key={t.id}><td>{t.symbol}</td><td>{t.direction}</td><td><Pill tone={t.status === "open" ? "green" : "blue"}>{t.status}</Pill>{t.account === "live" && <Pill tone="red">live</Pill>}</td>
                    <td>{t.volume ?? "—"}</td><td>{t.entry}</td><td>{t.current_stop ?? t.stop}</td><td><Targets t={t} disabled={!token} act={act} /></td><td>{t.risk_money ?? "—"}</td>
                    <td>{t.opened_at ? wat(t.opened_at) : "—"}</td><td>{t.breakeven_at ? "moved" : "—"}</td></tr>
                ))}
              </Table>
            )}
          </Card>

          <Card title="Settings">{s && data.claude && <ClaudePreset key={`${s.claude_preset}-${s.claude_risk_pct}`} s={s} claude={data.claude} strategies={data.strategy_options ?? []} disabled={!token} act={act} />}
            {s?.claude_preset && <p className="mb-3 text-sm text-amber-300">The settings below are your own. While Claude&apos;s are on, only your maximum risk amount, signal age, entry drift and no-trade times are used; the rest is saved for later.</p>}
            {s && <Settings key={JSON.stringify(s)} s={s} cats={data.symbol_options ?? {}} strategies={data.strategy_options ?? []} publish={data.publish_min_score} hours={data.trading_hours} onSaved={reload} disabled={!token} />}</Card>

          <TradeHistory />

          <Card title="Audit log">
            <Table head={["Time (WAT)", "Action", "Symbol", "Details"]}>
              {data.log.map((l: any, i: number) => (
                <tr key={i}><td>{wat(l.at)}</td><td><Pill tone={l.ok ? "zinc" : "red"}>{l.action}</Pill></td><td>{l.symbol ?? ""}</td>
                  <td className="!whitespace-normal">{l.message}</td></tr>
              ))}
            </Table>
          </Card>
        </>
      )}
    </div>
  );
}
