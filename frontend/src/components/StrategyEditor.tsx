"use client";
import { useState } from "react";
import { post, send } from "@/lib/api";
import { Banner } from "./ui";

type Def = Record<string, any>;
const TFS = ["W1", "D1", "H4", "H1", "M30", "M15", "M5"];
const SESSIONS = ["Sydney", "Asian", "London", "New York", "London/New York", "Off-session"];

const NEW_COND: Record<string, Def> = {
  trend: { type: "trend", tf: "D1", is: "with" },
  ema_stack: { type: "ema_stack", tf: "H4", is: "with" },
  indicator: { type: "indicator", tf: "H1", name: "rsi", op: "<", value: 50 },
  price_vs_ema: { type: "price_vs_ema", tf: "H1", ema: 50, is: "with" },
  event: { type: "event", tf: "M15", kind: "CHOCH", within_bars: 8, is: "with" },
  in_zone: { type: "in_zone", tf: "H1", zone: "any", is: "with" },
  impulse: { type: "impulse", tf: "M15", min_atr: 2, within_bars: 6, is: "with" },
  session: { type: "session", in: ["London", "New York", "London/New York"] },
};

const COND_LABEL: Record<string, string> = {
  trend: "Market structure trend", ema_stack: "EMA stack (20/50/100/200)", indicator: "Indicator value",
  price_vs_ema: "Price vs an EMA", event: "Recent BOS / CHOCH / sweep", in_zone: "Price inside an order block / FVG",
  impulse: "Recent impulse (big) candle", session: "Trading session",
};

function Sel({ v, opts, on, labels }: { v: any; opts: (string | number)[]; on: (x: any) => void; labels?: Record<string, string> }) {
  return (
    <select value={v} onChange={(e) => on(typeof opts[0] === "number" ? Number(e.target.value) : e.target.value)}>
      {opts.map((o) => <option key={o} value={o}>{labels?.[o] ?? o}</option>)}
    </select>
  );
}

function Num({ v, on, step = "any", w = "w-20" }: { v: number; on: (x: number) => void; step?: string; w?: string }) {
  return <input type="number" step={step} className={w} value={v} onChange={(e) => on(Number(e.target.value))} />;
}

const REL = { with: "with the trade", against: "against the trade" };

function CondRow({ c, set, del }: { c: Def; set: (c: Def) => void; del: () => void }) {
  const u = (k: string) => (x: any) => set({ ...c, [k]: x });
  return (
    <div className="flex flex-wrap items-center gap-2 rounded border border-zinc-800 p-2 text-sm">
      <Sel v={c.type} opts={Object.keys(NEW_COND)} labels={COND_LABEL} on={(t) => set({ ...NEW_COND[t], side: c.side })} />
      {c.type !== "session" && <>on <Sel v={c.tf} opts={TFS} on={u("tf")} /></>}
      {(c.type === "trend") && <>is <Sel v={c.is} opts={["with", "against", "bullish", "bearish", "ranging"]} labels={REL} on={u("is")} /></>}
      {(c.type === "ema_stack") && <>is <Sel v={c.is} opts={["with", "against", "bullish", "bearish", "mixed"]} labels={REL} on={u("is")} /></>}
      {c.type === "indicator" && <><Sel v={c.name} opts={["rsi", "adx", "atr_ratio", "macd_hist", "rel_volume"]} on={u("name")} />
        <Sel v={c.op} opts={["<", "<=", ">", ">="]} on={u("op")} /><Num v={c.value} on={u("value")} /></>}
      {c.type === "price_vs_ema" && <>close is <Sel v={c.is} opts={["with", "against", "above", "below"]}
        labels={{ with: "on the trade side of", against: "on the other side of" }} on={u("is")} /> EMA <Sel v={c.ema} opts={[20, 50, 100, 200]} on={u("ema")} /></>}
      {c.type === "event" && <><Sel v={c.kind} opts={["BOS", "CHOCH", "SWEEP"]} on={u("kind")} /> <Sel v={c.is} opts={["with", "against"]} labels={REL} on={u("is")} />
        within the last <Num v={c.within_bars} on={u("within_bars")} step="1" w="w-16" /> candles</>}
      {c.type === "in_zone" && <><Sel v={c.zone} opts={["any", "order_block", "fvg"]} on={u("zone")} /> <Sel v={c.is} opts={["with", "against"]} labels={REL} on={u("is")} /></>}
      {c.type === "impulse" && <>range ≥ <Num v={c.min_atr} on={u("min_atr")} w="w-16" /> × ATR, <Sel v={c.is} opts={["with", "against"]} labels={REL} on={u("is")} />,
        within <Num v={c.within_bars} on={u("within_bars")} step="1" w="w-16" /> candles</>}
      {c.type === "session" && <>is one of {SESSIONS.map((s) => (
        <label key={s} className="whitespace-nowrap"><input type="checkbox" checked={c.in.includes(s)}
          onChange={(e) => set({ ...c, in: e.target.checked ? [...c.in, s] : c.in.filter((x: string) => x !== s) })} />{s}</label>
      ))}</>}
      <span className="ml-auto flex items-center gap-2">
        applies to <Sel v={c.side ?? ""} opts={["", "buy", "sell"]} labels={{ "": "buys and sells", buy: "buys only", sell: "sells only" }}
          on={(x) => { const n = { ...c }; if (x) n.side = x; else delete n.side; set(n); }} />
        <button type="button" className="danger !px-2 !py-0.5" onClick={del}>Remove</button>
      </span>
    </div>
  );
}

const APA_LABEL: Record<string, string> = { poi_tf: "Point of interest on", zone: "Zone type", discount_only: "Buys in discount, sells in premium only",
    max_atr_distance: "Price within (× POI-timeframe ATR of the zone)", tap_within_bars: "POI tapped within the last (entry candles)",
    choch_within_bars: "CHOCH within the last (entry candles)", require_sweep: "Also require a liquidity sweep before the CHOCH",
    stop_at: "Stop beyond" };

const PARAM_LABEL: Record<string, Record<string, string>> = {
  sweep_mss: { choch_within_bars: "M15 CHOCH within (candles)", sweep_window_bars: "Sweep within (candles before the CHOCH)" },
  zone_pullback: { zone_tfs: "Zones on (highest ranks first)", max_atr_distance: "Price within (× ATR of the zone's timeframe)",
    confirm_within_bars: "Candle pattern closed within the last (15m candles)", zone: "Zone type" },
  breakout_retest: { bos_within_bars: "H1 BOS within (candles)", retest_max_atr: "Retest within (× H1 ATR beyond the level)", confirm_within_bars: "M15 CHOCH within (candles)" },
  h4_trend_choch: { choch_within_bars: "M15 CHOCH on the last (closed candles)", clearance_atr: "No tested level within (× H4 ATR ahead)",
    min_touches: "Touches for a level to count as tested", level_tfs: "Levels checked on" },
  h4_choch_quick_tp: { choch_within_bars: "M15 CHOCH on the last (closed candles)", clearance_atr: "No tested level within (× H4 ATR ahead)",
    min_touches: "Touches for a level to count as tested", level_tfs: "Levels checked on", tp_pips: "Take-profit (pips, or next major level if nearer)",
    min_rr: "Minimum R:R (nearer levels skipped)" },
  session_sweep_wm: { sweep_within_bars: "Sweep on the last (M15 candles)", zone_atr: "Support/resistance range (× M15 ATR)",
    pattern_within_bars: "Neckline break on the last (candles)", equal_tol_atr: "Second bottom/top within (× ATR)",
    swing_k: "Candles each side of a swing", entry: "Enter", tp_fraction: "Take-profit (share of the way to the next H1+ level)", min_rr: "Minimum R:R",
    skip_near_levels: "If the next H1+ level is too close, aim for the one after", trend_tf: "Only with the trend on" },
  news_shock_retest: { settings_mode: "Settings mode",
    use_alt: "Use the alternative preset (pairs that have one, e.g. CHFJPY)", table_tp_r: "Per-pair table: TP (R, full exit)",
    breakeven: "Breakeven: stop to entry part-way to TP2", be_at: "Breakeven trigger (fraction of the way to TP2)",
    allow_long: "Allow longs", allow_short: "Allow shorts",
    shock_mult: "Manual: shock candle range (× ATR)", retr: "Manual: pullback depth (0.5 = half of the shock candle)",
    tp1_r: "Manual: TP1 (R, closes 50%, stop to break-even)", tp2_r: "Manual: TP2 (R, closes the rest)", hold_bars: "Time stop (candles)",
    atr_len: "ATR length", body_min: "Shock candle: min body / range", ignore_gaps: "Ignore gap candles as shocks",
    gap_max: "Gap size that counts as a gap (× ATR)", arm_bars: "Candles the setup stays armed",
    sl_buf: "Stop buffer beyond the shock candle (× ATR)", min_risk: "Skip if stop closer than (× ATR)",
    max_risk: "Skip if stop farther than (× ATR)", bias_filter: "Fundamental filter (news + currency strength)",
    strength_min: "Currency-strength gap that counts", use_reaction: "Use the market reaction (DXY / US10Y / VIX from MT5)",
    react_w: "Market reaction weight (manual / asset-class modes)", z_len: "Reaction lookback (candles)",
    align_min: "Reaction score that counts as agreeing", backtest_from: "Backtest from (YYYY-MM-DD, empty = all data)",
    use_days: "Per-pair table: only enter on each pair's best days", day_tz: "Timezone used for weekdays",
    f_shock_min: "Optional: min shock size (× the threshold, 0 = off)", f_score_min: "Optional: min reaction score in the trade direction (0 = off)",
    f_trend: "Optional: only with the H1 200-EMA trend", f_hour_on: "Optional: skip entries between these UTC hours",
    f_hour_from: "Skip from hour (UTC)", f_hour_to: "Skip until hour (UTC)", skip_mon: "Skip Monday entries",
    skip_tue: "Skip Tuesday entries", skip_wed: "Skip Wednesday entries", skip_thu: "Skip Thursday entries",
    skip_fri: "Skip Friday entries" },
  apa: APA_LABEL, apa_ltf: APA_LABEL, apa_mtf: APA_LABEL,
  trend_momentum: { momentum_days: "Daily momentum: close vs (days ago)", trend_ema: "Beyond the daily EMA (period)",
    pullback_bars: "H1 pullback within the last (candles)", rsi_pullback: "H1 RSI dips to (buys; 100 minus for sells)",
    min_stop_atr: "Stop at least (× H1 ATR)" },
  macd_trend: { fast: "MACD fast EMA (H1 candles)", slow: "MACD slow EMA (H1 candles)", signal: "MACD signal line (H1 candles)",
    zero_line: "Zero line: buys only above it, sells only below it", cross_within_bars: "Crossover on the last (closed H1 candles)",
    adx_min: "Trending market only: H1 ADX at least", skip_high_volatility: "Also skip highly volatile markets (H1 ATR above 1.8× usual)",
    trend_tf: "Only with the trend on", min_stop_atr: "Stop at least (× H1 ATR)", max_stop_atr: "Skip if the stop is farther than (× H1 ATR)" },
  mtf_alignment: { preset: "Timeframes", htf_ema: "Higher timeframe: close beyond the EMA (period)",
    require_ema: "Also require the higher-timeframe EMA", require_pullback: "Require a middle-timeframe pullback to value (off = HTF bias + LTF trigger)",
    pullback_within_bars: "Pullback within the last (middle-timeframe candles)", min_pullback_atr: "Pullback at least (× middle-timeframe ATR)",
    value_ema: "Middle-timeframe EMA that counts as value (period)", value_atr: "Pullback within (× middle-timeframe ATR of value)",
    trigger: "Lower-timeframe entry trigger", trigger_within_bars: "Trigger on the last (lower-timeframe candles, empty = past hour)",
    max_extension_atr: "Do not chase: entry within (× middle-timeframe ATR of the pullback extreme)",
    targets: "Take-profits at", news_blackout: "Stand aside when high-impact news is due within 2 hours" },
  mtf_pullback_breakdown: { setups: "Entry setups", require_d1: "Stand aside while D1 structure is ranging",
    counter_trend: "After an H4 flip against D1: counter-trend at half size (off = stand aside)",
    zone_atr: "Zone half-width (× H1 ATR)", round_step_pips: "Round numbers every (pips; 50 = xx.00 and xx.50, 0 = off)",
    trigger_within_bars: "Rejection candle on the last (15m candles)", break_within_bars: "1H breakout close within the last (H1 candles)",
    max_stop_atr: "Skip if the stop is farther than (× H1 ATR)", tp1_min_rr: "TP1: next level at least (R)",
    tp2_min_rr: "TP2: next level at least (R)", tp1_close: "Share closed at TP1 (stop then to break-even)",
    require_fib: "Require the 61.8% retracement in the pullback zone", skip_london_open: "Stand aside in the first 30 min of the London open",
    asian_hours: "Thin Asian hours", news_minutes: "Stand aside before high-impact news (minutes, 0 = off)",
    cb_flat: "Be flat 1 hour before a central-bank decision", friday_cutoff: "Friday: no entries after 17:00 Lagos, flat by 20:00",
    holiday: "Christmas / New Year weeks", loss_streak: "After losses in a row today (auto-trading)", loss_streak_n: "Losses in a row" },
};

const MMXM_LABEL: Record<string, string> = { preset: "Timeframes (setup → entry)", reversal_within_bars: "Reversal within the last (setup candles)",
  require_sweep: "Reversal must sweep an older swing (off = an older gap also counts)",
  reversal_cic: "Related-market signals needed at the reversal (0 = off)", continuation_cic: "Related-market signals needed at the gap (0 = off)",
  allow_psp_alone: "Accept a PSP as the only signal at the gap (weakest kind)", min_expansion_atr: "Move away from the reversal at least (× setup ATR)",
  max_pullback: "Deepest pullback (share of the move, 0.5 = half)", v_max_bars: "V-shape: turn within (entry candles of reaching the gap)",
  displacement_atr: "V-shape: turn at least (× entry ATR off the low)", require_entry_gap: "V-shape: the turn must also leave a gap",
  stop_at: "Stop beyond", stop_buffer_atr: "Stop buffer (× entry ATR)", targets: "Take-profits at", tp1_close: "Share closed at the first target",
  min_rr: "Minimum R:R", min_range_atr: "Range at least this tall (× setup ATR)" };

const DAY_KEYS = ["day_trading", "day_stop_atr", "day_target_r"];

/** Day-trading stop and take-profit limits: on every built-in, on copies, and on strategies built from conditions. */
export function DayTrading({ v, set }: { v: Def; set: (v: Def) => void }) {
  const main = Number(v.day_target_r);
  return (
    <div className="w-full space-y-2 rounded border border-zinc-800 p-2">
      <label className="flex items-start gap-2">
        <input type="checkbox" checked={!!v.day_trading} onChange={(e) => set({ ...v, day_trading: e.target.checked })} />
        <span className="font-medium">Day-trading stop-loss and take-profit
          <span className="block text-xs font-normal text-zinc-500">On: sized for trades that open and close the same day. Off: the strategy&apos;s own, often wider, stop and targets.</span></span>
      </label>
      {v.day_trading && (
        <div className="flex flex-wrap gap-4">
          <label className="flex flex-col gap-1">Widest stop-loss (× H1 ATR, 0 = no limit)
            <Num v={v.day_stop_atr} step="0.1" on={(x) => set({ ...v, day_stop_atr: x })} />
            <span className="text-xs text-zinc-500">A wider stop is moved in to this distance.</span></label>
          <label className="flex flex-col gap-1">Furthest take-profit (R, 0 = no limit)
            <Num v={v.day_target_r} step="0.5" on={(x) => set({ ...v, day_target_r: x })} />
            <span className="text-xs text-zinc-500">{main > 0 ? `For TP2, or a single take-profit. TP3 can be 1R further (${main + 1}R). Your minimum R:R still applies.` : "Take-profits stay at the next real levels, however far."}</span></label>
        </div>
      )}
    </div>
  );
}

/** The settings form of a built-in strategy (used for a built-in itself and for copies of it). */
export function BaseParamsForm({ base, params, defaults, set, nsrTable, mmxmPeers }:
  { base: string; params: Def; defaults?: Def; set: (p: Def) => void; nsrTable?: Record<string, Def>; mmxmPeers?: Record<string, string> }) {
  return (
    <div className="flex flex-wrap gap-4">
      {"day_trading" in params && <DayTrading v={params} set={set} />}
                  {Object.keys(params).filter((k) => ![...DAY_KEYS, "pair_table", "peers", "entry_tf", "pattern_tfs"].includes(k)).map((k) => (
                    <label key={k} className="flex flex-col gap-1">{(base === "mmxm_continuation" ? MMXM_LABEL[k] : PARAM_LABEL[base]?.[k]) ?? k}
                      {Array.isArray(params[k]) ? (
                        <span className="flex gap-2">{(k === "zone_tfs" ? ["H4", "H1", "M30", "M15"] : ["H4", "D1", "W1", "MN1"]).map((tf) => (
                          <label key={tf} className="whitespace-nowrap"><input type="checkbox" checked={params[k].includes(tf)}
                            onChange={(e) => set({ ...params, [k]: e.target.checked ? [...params[k], tf] : params[k].filter((x: string) => x !== tf) })} />{tf}</label>
                        ))}</span>
                      ) : k === "zone" ? <Sel v={params[k]} opts={["any", "order_block", "fvg"]} labels={{ any: "order block or FVG", order_block: "order block", fvg: "FVG" }}
                        on={(x) => set({ ...params, [k]: x })} />
                        : typeof params[k] === "boolean" ? <input type="checkbox" className="self-start" checked={params[k]}
                          onChange={(e) => set({ ...params, [k]: e.target.checked })} />
                        : k === "settings_mode" ? <Sel v={params[k]} opts={["per_pair", "manual", "asset_class"]}
                          labels={{ per_pair: "per-pair table (v5.2)", manual: "manual (the numbers below)", asset_class: "asset class preset (v4.1)" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "day_tz" ? <Sel v={params[k]} opts={["UTC", "Africa/Lagos", "Europe/London", "America/New_York"]}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "backtest_from" ? <input type="date" className="w-36" value={params[k] ?? ""}
                          onChange={(e) => set({ ...params, [k]: e.target.value })} />
                        : k === "bias_filter" ? <Sel v={params[k]} opts={["not_against", "must_agree", "reaction", "off"]}
                          labels={{ not_against: "skip if it disagrees", must_agree: "must agree", reaction: "market reaction must agree (v5 rule)", off: "off" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "poi_tf" ? <Sel v={params[k]} opts={["M15", "H1", "H4", "D1"]}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "stop_at" && base === "mmxm_continuation" ? <Sel v={params[k]} opts={["pullback", "reversal"]}
                          labels={{ pullback: "the pullback low / high", reversal: "the reversal low / high (wider)" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "preset" && base === "mmxm_continuation" ? <Sel v={params[k]} opts={["scalp", "intraday", "swing"]}
                          labels={{ scalp: "H1 → M15", intraday: "H4 → H1 (rare)", swing: "D1 → H4 (very rare)" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "targets" && base === "mmxm_continuation" ? <Sel v={params[k]} opts={["both", "internal", "range"]}
                          labels={{ both: "the recent high / low, then the range", internal: "the recent high / low only", range: "the opposite side of the range only" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "stop_at" ? <Sel v={params[k]} opts={["tap", "poi"]}
                          labels={{ tap: "the tap extreme", poi: "the far side of the zone" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "trend_tf" ? <Sel v={params[k]} opts={["H1", "H4", "D1", "off"]}
                          labels={{ H1: "H1", H4: "H4", D1: "D1", off: "off (any direction)" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "preset" ? <Sel v={params[k]} opts={["intraday", "swing"]}
                          labels={{ intraday: "intraday: H4 → H1 → M15", swing: "swing: W1 → D1 → H4" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "trigger" ? <Sel v={params[k]} opts={["either", "choch", "engulfing"]}
                          labels={{ either: "CHOCH or engulfing candle", choch: "CHOCH only", engulfing: "engulfing candle only" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "targets" && base === "mtf_alignment" ? <Sel v={params[k]} opts={["htf_levels", "all_levels"]}
                          labels={{ htf_levels: "the next higher-timeframe levels", all_levels: "all levels (standard)" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "setups" ? <Sel v={params[k]} opts={["both", "pullback", "breakdown"]}
                          labels={{ both: "pullback and breakdown", pullback: "pullback (15m rejection) only", breakdown: "breakdown retest only" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "asian_hours" ? <Sel v={params[k]} opts={["half_size", "skip", "allow"]}
                          labels={{ half_size: "fade range edges at half size", skip: "stand aside", allow: "trade normally" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "holiday" ? <Sel v={params[k]} opts={["half_size", "skip", "off"]}
                          labels={{ half_size: "half size", skip: "stand aside", off: "no change" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "loss_streak" ? <Sel v={params[k]} opts={["half_size", "stop", "off"]}
                          labels={{ half_size: "half size", stop: "stop for the day", off: "no change" }}
                          on={(x) => set({ ...params, [k]: x })} />
                        : k === "trigger_within_bars" && base === "mtf_alignment" ? <input type="number" step="1" min="1" className="w-20" value={params[k] ?? ""} placeholder="past hour"
                          onChange={(e) => set({ ...params, [k]: e.target.value === "" ? null : Number(e.target.value) })} />
                        : k === "entry" ? <Sel v={params[k]} opts={["close", "retrace"]} labels={{ close: "on the breakout candle close", retrace: "on a retracement to the neckline" }}
                        on={(x) => set({ ...params, [k]: x })} />
                        : <Num v={params[k]} step={Number.isInteger(defaults?.[k]) ? "1" : "0.1"} on={(x) => set({ ...params, [k]: x })} />}
                    </label>
                  ))}
      {base === "news_shock_retest" && <PairTable rows={params.pair_table ?? {}} table={nsrTable ?? {}} set={(t) => set({ ...params, pair_table: t })} />}
      {base === "mmxm_continuation" && <PeerTable rows={params.peers ?? {}} table={mmxmPeers ?? {}} set={(t) => set({ ...params, peers: t })} />}
    </div>
  );
}

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];

/** News Shock Retest's per-pair table: the script's rows, with your edits on top. */
function PairTable({ rows, table, set }: { rows: Record<string, Def>; table: Record<string, Def>; set: (t: Record<string, Def>) => void }) {
  const [add, setAdd] = useState("");
  const keys = Array.from(new Set([...Object.keys(table), ...Object.keys(rows)]));
  const row = (k: string): Def => ({ tp1: null, alt_shock: null, alt_retr: null, w: null, days: null, ...(table[k] ?? {}), ...(rows[k] ?? {}) });
  const putV = (k: string, f: string, v: number | null) => {
    const r = row(k);
    set({ ...rows, [k]: { shock: r.shock, retr: r.retr, tp1: r.tp1, alt_shock: r.alt_shock, alt_retr: r.alt_retr, w: r.w, days: r.days, [f]: v } });
  };
  const put = (k: string, f: string, raw: string) => putV(k, f, raw === "" ? null : Number(raw));
  const days = (k: string) => {
    const m: number = row(k).days ?? 31;
    return (
      <td className="whitespace-nowrap">{DAYS.map((d, i) => (
        <label key={d} className="mr-1" title={d}><input type="checkbox" checked={!!(m >> i & 1)}
          onChange={(e) => { const n = e.target.checked ? m | (1 << i) : m & ~(1 << i); putV(k, "days", n === 31 || n === 0 ? null : n); }} />{d[0]}</label>
      ))}</td>
    );
  };
  const reset = (k: string) => { const n = { ...rows }; delete n[k]; set(n); };
  const cell = (k: string, f: string, ph = "") => (
    <td><input type="number" step="0.05" className="w-20" placeholder={ph} value={row(k)[f] ?? ""} onChange={(e) => put(k, f, e.target.value)} /></td>
  );
  return (
    <div className="w-full space-y-1">
      <div className="font-medium">Per-pair table (used in &quot;per-pair table&quot; mode)</div>
      <p className="text-xs text-zinc-500">Shock: candle range in ATRs. Pullback: depth into the shock candle (0.5 = half). TP1: R where 50% closes (empty = the whole position at the table TP). Alternative preset: used when &quot;use the alternative preset&quot; is ticked. Reaction weight: scales the DXY / US10Y / VIX reaction (empty = 2). Best days: the weekdays the pair may enter on (all ticked = every day). Edited rows are marked; Reset puts back the script&apos;s row.</p>
      <div className="max-h-96 overflow-auto">
        <table className="text-sm">
          <thead className="sticky top-0 bg-zinc-950"><tr className="text-left text-zinc-500"><th>Pair</th><th>Shock (× ATR)</th><th>Pullback</th><th>TP1 (R)</th><th>Alt shock</th><th>Alt pullback</th><th>Reaction weight</th><th>Best days</th><th></th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k}>
                <td className="pr-2">{k}{rows[k] && <span className="ml-1 text-amber-400">edited</span>}</td>
                {cell(k, "shock")}{cell(k, "retr")}{cell(k, "tp1", "none")}{cell(k, "alt_shock", "none")}{cell(k, "alt_retr", "none")}{cell(k, "w", "2")}{days(k)}
                <td>{rows[k] && <button type="button" className="secondary !px-2 !py-0.5" onClick={() => reset(k)}>{table[k] ? "Reset" : "Remove"}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center gap-2">
        <input placeholder="Add a pair, e.g. EURGBP" className="w-48" value={add} onChange={(e) => setAdd(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""))} />
        <button type="button" className="secondary" disabled={add.length < 2 || keys.includes(add)}
          onClick={() => { set({ ...rows, [add]: { shock: 1.5, retr: 0.5, tp1: null, alt_shock: null, alt_retr: null, w: null, days: null } }); setAdd(""); }}>Add pair</button>
      </div>
    </div>
  );
}

/** MMXM continuation: which markets each instrument is compared with, with your edits on top. */
function PeerTable({ rows, table, set }: { rows: Record<string, string>; table: Record<string, string>; set: (t: Record<string, string>) => void }) {
  const [add, setAdd] = useState("");
  const keys = Array.from(new Set([...Object.keys(table), ...Object.keys(rows)]));
  const reset = (k: string) => { const n = { ...rows }; delete n[k]; set(n); };
  return (
    <div className="w-full space-y-1">
      <div className="font-medium">Related markets</div>
      <p className="text-xs text-zinc-500">Each instrument is compared with these markets (up to 3, separated by commas). Put a minus in front of one that moves the opposite way, e.g. -USDCHF for EURUSD. An instrument with none is not traded while the related-market signals are on.</p>
      <div className="max-h-72 overflow-auto">
        <table className="text-sm">
          <thead className="sticky top-0 bg-zinc-950"><tr className="text-left text-zinc-500"><th>Instrument</th><th>Compared with</th><th></th></tr></thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k}>
                <td className="pr-2">{k}{rows[k] !== undefined && <span className="ml-1 text-amber-400">edited</span>}</td>
                <td><input className="w-56" aria-label={`Markets related to ${k}`} value={rows[k] ?? table[k] ?? ""}
                  onChange={(e) => set({ ...rows, [k]: e.target.value.toUpperCase() })} /></td>
                <td>{rows[k] !== undefined && <button type="button" className="secondary !px-2 !py-0.5" onClick={() => reset(k)}>{table[k] ? "Reset" : "Remove"}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="flex items-center gap-2">
        <input placeholder="Add an instrument, e.g. USDZAR" className="w-56" value={add} onChange={(e) => setAdd(e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ""))} />
        <button type="button" className="secondary" disabled={add.length < 2 || keys.includes(add)}
          onClick={() => { set({ ...rows, [add]: "" }); setAdd(""); }}>Add</button>
      </div>
    </div>
  );
}

/** Shared by built-ins and your own strategies. */
export function FollowExits({ on, set }: { on: boolean; set: (x: boolean) => void }) {
  return (
    <label className="flex items-start gap-2" title="MT5 gets one take-profit: the target where this strategy closes the last of the position. The stop moves to break-even at the strategy's own trigger (or at TP1 if part closes there), and the strategy's time stop closes the trade.">
      <input type="checkbox" checked={on} onChange={(e) => set(e.target.checked)} />
      <span>Auto-trading follows this strategy&apos;s exits
        <span className="block text-xs text-zinc-500">On: its own take-profit, break-even trigger and time stop. Off: the take-profit and break-even from the auto-trading settings.</span></span>
    </label>
  );
}

function Offsets({ o, set }: { o: Def; set: (o: Def) => void }) {
  const v: Def = { entry_pips: 0, stop_pips: 0, tp_pips: 0, ...(o ?? {}) };
  const f = (k: string, label: string, help: string) => (
    <label className="flex flex-col gap-1" title={help}>{label}
      <span><Num v={v[k]} step="0.1" on={(x) => set({ ...v, [k]: x })} /> pips</span>
      <span className="text-xs text-zinc-500">{help}</span></label>
  );
  return (
    <div className="space-y-1 rounded border border-zinc-800 p-2">
      <div className="font-medium">Pip offsets (to allow for the spread)</div>
      <div className="grid gap-3 md:grid-cols-3">
        {f("entry_pips", "Entry", "Positive: BUY entry higher, SELL entry lower, so the order fills despite the spread.")}
        {f("stop_pips", "Stop-loss", "Positive: stop moved further away (wider), so the spread alone does not stop you out.")}
        {f("tp_pips", "Take-profits", "Positive: every target moved closer, so it fills before the level.")}
      </div>
      <p className="text-xs text-zinc-500">One pip is 0.0001 on most pairs, 0.01 on JPY pairs, 0.1 on gold, 1 point on indices and BTC. Risk, R:R and lot size are worked out after the offsets; negative values move the other way.</p>
    </div>
  );
}

export function StrategyEditor({ initial, id, enabled = true, builtins = [], nsrTable, mmxmPeers, onDone }:
  { initial: Def; id?: number; enabled?: boolean; builtins?: Def[]; nsrTable?: Record<string, Def>; mmxmPeers?: Record<string, string>; onDone: () => void }) {
  const [d, setD] = useState<Def>(() => structuredClone(initial));
  const [mode, setMode] = useState<"form" | "json">("form");
  const [json, setJson] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const u = (k: string) => (x: any) => setD({ ...d, [k]: x });
  const ue = (k: string) => (x: any) => setD({ ...d, entry: { ...d.entry, [k]: x } });
  const us = (k: string) => (x: any) => setD({ ...d, stop: { ...d.stop, [k]: x } });
  const targets = d.targets ?? { type: "levels", values: [2, 3, 4] };

  function current(): Def | null {
    if (mode === "form") return d;
    try { return JSON.parse(json); } catch (e) { setErr(`JSON: ${e}`); return null; }
  }
  function switchMode(m: "form" | "json") {
    if (m === "json") setJson(JSON.stringify(d, null, 2));
    else { try { setD(JSON.parse(json)); } catch (e) { setErr(`JSON: ${e}`); return; } }
    setErr(null); setMode(m);
  }
  async function check() {
    const def = current(); if (!def) return;
    setErr(null);
    try { const r = await post("/api/strategies/validate", { definition: def }); setNotes(["Valid.", ...r.notes]); }
    catch (e) { setNotes([]); setErr(String(e)); }
  }
  async function save() {
    const def = current(); if (!def) return;
    setBusy(true); setErr(null);
    try {
      if (id) await send("PUT", `/api/strategies/custom/${id}`, { definition: def, enabled });
      else await post("/api/strategies", { definition: def, enabled: true });
      onDone();
    } catch (e) { setErr(String(e)); } finally { setBusy(false); }
  }

  return (
    <div className="space-y-3 text-sm">
      <div className="flex gap-2">
        <button type="button" className={mode === "form" ? "primary" : "secondary"} onClick={() => switchMode("form")}>Form</button>
        <button type="button" className={mode === "json" ? "primary" : "secondary"} onClick={() => switchMode("json")}>JSON</button>
      </div>
      {mode === "json" ? (
        <textarea className="h-96 w-full" value={json} onChange={(e) => setJson(e.target.value)} spellCheck={false} />
      ) : (
        <>
          <div className="grid gap-2 md:grid-cols-2">
            <label className="flex flex-col gap-1">Name<input value={d.name} onChange={(e) => u("name")(e.target.value)} /></label>
            <label className="flex flex-col gap-1">Instruments (empty = all)
              <input placeholder="EURUSD, XAUUSD" value={(d.symbols ?? []).join(", ")}
                onChange={(e) => u("symbols")(e.target.value.split(/[ ,]+/).filter(Boolean))} /></label>
            <label className="flex flex-col gap-1 md:col-span-2">Description
              <input value={d.description ?? ""} onChange={(e) => u("description")(e.target.value)} /></label>
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <label>Direction <Sel v={d.direction ?? "with_bias"} opts={["with_bias", "both", "buy", "sell"]}
              labels={{ with_bias: "with the higher-timeframe bias", both: "buys and sells", buy: "buys only", sell: "sells only" }} on={u("direction")} /></label>
            <label>Entry timeframe <Sel v={d.entry_timeframe ?? "H1"} opts={TFS} on={u("entry_timeframe")} /></label>
            <label>Idea expires after <Num v={d.expiry_hours ?? 12} on={u("expiry_hours")} step="1" w="w-16" /> h</label>
            <label title="Each instrument has its own best sessions (EURUSD: London and the London/New York overlap, AUDJPY: Sydney and Tokyo, ...). Edit them under Best sessions per instrument.">
              <input type="checkbox" checked={!!d.best_sessions_only} onChange={(e) => u("best_sessions_only")(e.target.checked)} />
              Only trade each instrument in its best sessions</label>
          </div>

          {d.base && (() => {
            const b = builtins.find((x) => x.key === d.base);
            const params = { ...(b?.default_params ?? b?.params ?? {}), ...(d.base_params ?? {}) };
            return (
              <div className="space-y-2 rounded border border-sky-900 p-2">
                <div className="font-medium">Based on the built-in: {b?.name ?? d.base}</div>
                <p className="text-xs text-zinc-400">Entry, stop-loss and confirmation follow the built-in&apos;s rules with the settings below. Change them, add extra conditions, or use the pip offsets.</p>

                <BaseParamsForm base={d.base} params={params} defaults={b?.default_params ?? b?.params} nsrTable={nsrTable} mmxmPeers={mmxmPeers}
                  set={u("base_params")} />
                <div className="flex flex-wrap gap-4">
                  {b?.params && <button type="button" className="secondary self-end" onClick={() => u("base_params")(b.default_params ?? b.params)}>Reset to built-in</button>}
                </div>
              </div>
            );
          })()}

          <div>
            <div className="mb-1 font-medium">{d.base ? "Extra conditions (optional, all must be true)" : "Conditions (all must be true on closed candles)"}</div>
            <div className="space-y-2">
              {(d.conditions ?? []).map((c: Def, i: number) => (
                <CondRow key={i} c={c} set={(n) => u("conditions")(d.conditions.map((x: Def, j: number) => (j === i ? n : x)))}
                  del={() => u("conditions")(d.conditions.filter((_: Def, j: number) => j !== i))} />
              ))}
            </div>
            <button type="button" className="secondary mt-2" onClick={() => u("conditions")([...(d.conditions ?? []), NEW_COND.trend])}>Add condition</button>
          </div>

          <div className="grid gap-3 md:grid-cols-3">
            {!d.base && <>
            <div className="space-y-1 rounded border border-zinc-800 p-2">
              <div className="font-medium">Entry</div>
              <Sel v={d.entry?.type ?? "market"} opts={["market", "zone", "impulse_retrace"]}
                labels={{ market: "At market when conditions pass", zone: "Limit at an order block / FVG", impulse_retrace: "Limit on a retrace of an impulse candle" }}
                on={(t) => setD({ ...d, entry: { type: t }, stop: t === "zone" ? { type: "zone" } : t === "impulse_retrace" ? { type: "impulse" } : { type: "swing" } })} />
              {d.entry?.type === "zone" && <div>Zone <Sel v={d.entry.zone ?? "any"} opts={["any", "order_block", "fvg"]} on={ue("zone")} />
                within <Num v={d.entry.max_atr_distance ?? 1} on={ue("max_atr_distance")} w="w-16" /> × ATR</div>}
              {d.entry?.type === "impulse_retrace" && <div className="space-y-1">
                <div>Candle ≥ <Num v={d.entry.min_atr ?? 1.5} on={ue("min_atr")} w="w-16" /> × ATR in the last <Num v={d.entry.within_bars ?? 6} on={ue("within_bars")} step="1" w="w-14" /> candles</div>
                <div>Retrace <Num v={d.entry.fraction ?? 0.5} on={ue("fraction")} w="w-16" /> of its range (0.5 = 50%)</div></div>}
            </div>
            <div className="space-y-1 rounded border border-zinc-800 p-2">
              <div className="font-medium">Stop-loss (always required)</div>
              <Sel v={d.stop?.type ?? "swing"} opts={["swing", "atr", ...(d.entry?.type === "zone" ? ["zone"] : []), ...(d.entry?.type === "impulse_retrace" ? ["impulse"] : [])]}
                labels={{ swing: "Beyond the last swing", atr: "ATR multiple", zone: "Beyond the entry zone", impulse: "Beyond the impulse candle" }} on={(t) => u("stop")({ type: t })} />
              {d.stop?.type === "atr" && <div><Num v={d.stop.multiple ?? 1.5} on={us("multiple")} w="w-16" /> × ATR</div>}
            </div>
            </>}
            <div className="space-y-1 rounded border border-zinc-800 p-2">
              <div className="font-medium">Take-profits</div>
              <Sel v={targets.type} opts={["levels", "fixed_rr", "r_multiples", "pips_or_level"]}
                labels={{ levels: d.base ? "As the built-in sets them" : "Next real levels (recommended)", fixed_rr: "My own R:R (one take-profit)", r_multiples: "Fixed R multiples (three take-profits)", pips_or_level: "Fixed pips or next major level, whichever first" }}
                on={(t) => u("targets")({ type: t, values: targets.values ?? [2, 3, 4], rr: targets.rr ?? 2, pips: targets.pips ?? 30, min_rr: targets.min_rr ?? 1.5 })} />
              {targets.type === "fixed_rr" && <div>Take-profit at 1:<Num v={targets.rr ?? 2} step="0.1" w="w-16" on={(x) => u("targets")({ ...targets, rr: x })} />
                {" "}(1 or more). This is also the strategy&apos;s minimum R:R, in place of your account&apos;s 1:2.</div>}
              {targets.type === "pips_or_level" && <div className="space-y-1">
                <div><Num v={targets.pips ?? 30} step="1" on={(x) => u("targets")({ ...targets, pips: x })} /> pips, or the first H1+ level at least</div>
                <div>1:<Num v={targets.min_rr ?? 1.5} step="0.1" w="w-16" on={(x) => u("targets")({ ...targets, min_rr: x })} /> away, whichever is nearer. One take-profit; this is also the strategy&apos;s minimum R:R.</div></div>}
              {targets.type === "r_multiples" && <div className="flex gap-1">{[0, 1, 2].map((i) => (
                <Num key={i} v={targets.values?.[i] ?? 2 + i} w="w-14" on={(x) => u("targets")({ ...targets, values: [0, 1, 2].map((j) => (j === i ? x : targets.values?.[j] ?? 2 + j)) })} />
              ))}</div>}
              {targets.type === "r_multiples" && <div className="text-zinc-400">TP1 (at least 1) is also the strategy&apos;s minimum R:R.</div>}
            </div>
          </div>
          {!d.base && <DayTrading v={{ day_trading: false, day_stop_atr: 1.5, day_target_r: 3, ...(d.day_sizes ?? {}) }} set={u("day_sizes")} />}
          <Offsets o={d.offsets} set={u("offsets")} />
          <FollowExits on={!!d.follow_exits} set={u("follow_exits")} />
        </>
      )}
      {err && <Banner tone="red">{err}</Banner>}
      {notes.length > 0 && <div className="text-xs text-zinc-400">{notes.map((n) => <p key={n}>{n}</p>)}</div>}
      <p className="text-xs text-zinc-500">Every idea from your strategy still passes the platform&apos;s gates (stop-loss, minimum R:R, spread, news, fresh live data) and the 100-point score; it is published only if it reaches the threshold.</p>
      <div className="flex gap-2">
        <button type="button" className="secondary" onClick={check}>Check</button>
        <button type="button" className="primary" disabled={busy} onClick={save}>{id ? "Save changes" : "Save strategy"}</button>
        <button type="button" className="secondary" onClick={onDone}>Cancel</button>
      </div>
    </div>
  );
}
