"use client";
import Link from "next/link";
import { useState } from "react";
import { useSearchParams } from "next/navigation";
import { useApi, useToken } from "@/lib/useApi";
import { money, pct, post, send, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Table } from "@/components/ui";
import { ProgressBar } from "@/components/RunProgress";
import { confirmDialog } from "@/components/ConfirmDialog";
import { EXIT_KEYS, TakeProfitFields, type Exits } from "@/components/TakeProfit";
import { ClaudePresetInfo } from "@/components/ClaudePreset";
import { AutoBacktestFields, type AutoOverrides } from "@/components/AutoBacktest";
import { RunActions } from "@/components/RunActions";

export function BacktestsView() {
  const list = useApi<any[]>("/api/backtests", 4_000);
  const strategies = useApi<any>("/api/strategies", 60_000);
  const exec = useApi<any>("/api/exec");
  const [auto, setAuto] = useState(false);              // close trades with auto-trading's exits
  const [edited, setEdited] = useState<Partial<Exits>>({});   // changes for this run only, on top of the saved settings
  const saved = exec.data?.settings;
  const exits = saved ? ({ ...Object.fromEntries(EXIT_KEYS.map((k) => [k, saved[k]])), ...edited } as Exits) : null;
  const setExits = (p: Partial<Exits>) => setEdited({ ...edited, ...p });
  // Trade as auto-trading would: its pairs (null = all of them), strategies, limits and exits.
  const [full, setFull] = useState(false);
  const [pairs, setPairs] = useState<string[] | null>(null);
  const [overrides, setOverrides] = useState<AutoOverrides>({});
  const [claude, setClaude] = useState(false);          // Claude's strategies and settings instead of the saved ones
  const pickMode = (mode: "full" | "claude" | null) => { setFull(mode !== null); setClaude(mode === "claude"); setPairs(null); setOverrides({}); };
  // What the form fills in from: the settings in force, or Claude's when that box is ticked.
  const own = exec.data && (saved?.claude_preset ? { ...exec.data, ...exec.data.claude } : exec.data);
  const source = claude && exec.data ? { ...exec.data, ...exec.data.claude } : own;
  const stratName = (k: string) => exec.data?.strategy_options?.find((o: any) => o.key === k)?.name ?? k;
  const eligible: string[] = source?.eligible_pairs ?? [];
  const autoPairs = pairs ? pairs.filter((x) => eligible.includes(x)) : eligible;
  const balance = exec.data?.account?.balance;
  const preset = useSearchParams().get("custom");
  // null = not touched yet: use the strategies that are switched on (or the one passed in the link).
  const [picked, setPicked] = useState<{ builtins: string[]; custom: number[] } | null>(null);
  const sd = strategies.data;
  const chosen = picked ?? (sd ? (preset
    ? { builtins: [], custom: [Number(preset)] }
    : { builtins: sd.builtin.filter((b: any) => b.enabled).map((b: any) => b.key),
        custom: sd.custom.filter((c: any) => c.enabled && c.valid).map((c: any) => c.id) }) : null);
  const toggle = (kind: "builtins" | "custom", v: any) => {
    if (!chosen) return;
    const cur: any[] = chosen[kind];
    setPicked({ ...chosen, [kind]: cur.includes(v) ? cur.filter((x) => x !== v) : [...cur, v] });
  };
  const [f, setF] = useState({ symbols: "BTCUSD", start: "2026-06-01", end: "2026-12-01", threshold: "75", folds: "4", capital: "10000", lots: "", risk: "" });
  const [msg, setMsg] = useState<string | null>(null);
  const token = useToken();
  const [ticked, setTicked] = useState<number[]>([]);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const deletable: number[] = (list.data ?? []).filter((r) => r.status !== "running").map((r) => r.id);
  const selected = ticked.filter((id) => deletable.includes(id));
  async function deleteSelected() {
    const one = selected.length === 1;
    if (!await confirmDialog({ title: one ? `Delete backtest #${selected[0]}?` : `Delete ${selected.length} backtests?`,
      message: `This removes the ${one ? "run with its" : "runs with their"} trades and charts. This cannot be undone.`,
      confirmLabel: "Delete", danger: true })) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      for (const id of selected) await send("DELETE", `/api/backtests/${id}`);
      setTicked([]);
    } catch (err) { setDeleteError(err instanceof Error ? err.message : String(err)); }
    setDeleting(false);
    list.reload();
  }
  async function start(e: React.FormEvent) {
    e.preventDefault();
    try {
      const period = { start: `${f.start}T00:00:00Z`, end: `${f.end}T00:00:00Z`, ...(f.capital ? { capital: Number(f.capital) } : {}) };
      const r = await post("/api/backtests", full ? { ...period, symbols: pairs ? autoPairs : [], auto: claude ? { claude_preset: true, ...overrides } : overrides } : {
        symbols: f.symbols.split(/[ ,]+/).filter(Boolean), ...period,
        publish_min_score: Number(f.threshold), folds: Number(f.folds),
        ...(f.lots ? { lot_size: Number(f.lots) } : f.risk ? { risk_per_trade_pct: Number(f.risk) } : {}),
        ...(auto && exits ? { exits } : {}),
        ...(chosen ? { builtins: chosen.builtins, custom_ids: chosen.custom } : {}),
      });
      setMsg(`Started run #${r.id}. ${full && autoPairs.length > 1 ? `The ${autoPairs.length} pairs run one after another: ` : ""}6 months can take 2 to 10 minutes per instrument, depending on your PC and strategies.`);
      list.reload();
    } catch (err) { setMsg(String(err)); }
  }
  const inp = (k: keyof typeof f, p: any = {}) => <input {...p} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />;

  return (
    <div className="space-y-4">
      <Card title="New backtest">
        {!token && <Banner>Set your API token on the Settings page first; starting a run needs it.</Banner>}
        <label className="mb-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={full && !claude} disabled={!saved} onChange={(e) => pickMode(e.target.checked ? "full" : null)} />
          <span>Use my auto-trading settings <span className="text-zinc-500">(its pairs, strategies, scores, hours, limits, lot size and exits)</span></span></label>
        <label className="mb-3 flex items-center gap-2 text-sm"><input type="checkbox" checked={claude} disabled={!exec.data?.claude} onChange={(e) => pickMode(e.target.checked ? "claude" : null)} />
          <span>Use Claude&apos;s strategy and settings <span className="text-zinc-500">(index dip and gold breakout, on 6 indices and gold)</span></span></label>
        {claude && <div className="mb-3 rounded border border-zinc-800 p-3"><ClaudePresetInfo claude={exec.data.claude} settings={{ ...source.settings, ...overrides }} label={stratName} /></div>}
        <form onSubmit={start} className="flex flex-wrap items-end gap-2 text-sm">
          {full && saved && <div className="w-full"><AutoBacktestFields claude={claude} exec={source} picked={pairs} setPicked={setPairs} edits={overrides} setEdits={setOverrides} /></div>}
          {!full && <label>Instruments {inp("symbols", { className: "w-64", placeholder: "EURUSD, XAUUSD" })}</label>}
          <label>From {inp("start", { type: "date" })}</label>
          <label>To {inp("end", { type: "date" })}</label>
          {!full && <><label>Publish score ≥ {inp("threshold", { type: "number", className: "w-16" })}</label>
          <label>Walk-forward folds {inp("folds", { type: "number", className: "w-14" })}</label></>}
          <label title="Starting balance in USD. Leave empty to use the account balance from Settings.">Capital ($) {inp("capital", { type: "number", min: 1, step: "any", className: "w-28", placeholder: "from Settings" })}</label>
          {full && balance > 0 && String(balance) !== f.capital && <button type="button" className="secondary" onClick={() => setF({ ...f, capital: String(balance) })}>Use my MT5 balance ({money(balance)})</button>}
          {!full && <label title="Fixed lots on every trade. Leave empty to size each trade by risk % of the balance, like the live engine.">Lot size {inp("lots", { type: "number", min: 0.01, step: 0.01, className: "w-20", placeholder: "auto" })}</label>}
          {!full && !f.lots && <label title="Used when lot size is empty. Leave empty to use the risk % from Settings.">Risk % per trade {inp("risk", { type: "number", min: 0.01, max: 100, step: "any", className: "w-16", placeholder: "Settings" })}</label>}
          <button className="primary" type="submit" disabled={full && !autoPairs.length}>Run</button>
        </form>
        {!full && sd && chosen && (
          <div className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-sm">
            <span className="text-zinc-500">Strategies:</span>
            {sd.builtin.map((b: any) => (
              <label key={b.key}><input type="checkbox" checked={chosen.builtins.includes(b.key)} onChange={() => toggle("builtins", b.key)} />{b.name}</label>
            ))}
            {sd.custom.filter((c: any) => c.valid).map((c: any) => (
              <label key={c.id}><input type="checkbox" checked={chosen.custom.includes(c.id)} onChange={() => toggle("custom", c.id)} />{c.name} <Pill tone="blue">yours</Pill></label>
            ))}
          </div>
        )}
        {!full && <div className="mt-3 space-y-2 text-sm">
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            <span className="text-zinc-500">Exits:</span>
            <label className="flex items-center gap-1"><input type="radio" name="bt-exits" checked={!auto} onChange={() => setAuto(false)} />Each strategy&apos;s own (usually a third at TP1, TP2 and TP3)</label>
            <label className="flex items-center gap-1"><input type="radio" name="bt-exits" checked={auto} disabled={!exits} onChange={() => setAuto(true)} />My auto-trading settings</label>
          </div>
          {auto && exits && (
            <div className="space-y-3 rounded border border-zinc-800 p-3">
              <TakeProfitFields d={exits} set={setExits} name="bt-tp" />
              <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
                <label className="flex items-center gap-2">Break-even at (R) <input type="number" min={0} max={5} step="0.1" className="w-20" value={exits.breakeven_at_r} onChange={(e) => setExits({ breakeven_at_r: Number(e.target.value) })} /></label>
                <label className="flex items-center gap-2"><input type="checkbox" checked={exits.exit_on_choch} onChange={(e) => setExits({ exit_on_choch: e.target.checked })} />Exit on a change of direction</label>
                {exits.exit_on_choch && <label className="flex items-center gap-2">on <select value={exits.exit_tf} onChange={(e) => setExits({ exit_tf: e.target.value })}>{["M5", "M15", "M30", "H1", "H4"].map((o) => <option key={o}>{o}</option>)}</select></label>}
              </div>
              <p className="text-xs text-zinc-500">Filled in from your Auto-trading settings. Changes here apply to this backtest only.
                {Object.keys(edited).length > 0 && <> <button type="button" className="link" onClick={() => setEdited({})}>Back to my settings</button></>}</p>
            </div>
          )}
        </div>}
        {msg && <p className="mt-2 text-sm text-zinc-400">{msg}</p>}
        <p className="mt-2 text-xs text-zinc-500">Uses the same setup engine as the live scanner on completed candles only, with typical spreads, slippage and commission deducted. Historical data comes from your configured providers.</p>
      </Card>
      <Card title="Runs" right={selected.length > 0 && (
        <button type="button" className="danger" disabled={deleting || !token} title={token ? undefined : "Set your API token on the Settings page first"} onClick={deleteSelected}>
          {deleting ? "Deleting…" : `Delete selected (${selected.length})`}
        </button>
      )}>
        {deleteError && <Banner tone="red">Could not delete: {deleteError}</Banner>}
        <State loading={list.loading} error={list.error} />
        {list.data && !list.data.length && <p className="text-sm text-zinc-500">No backtests yet.</p>}
        {list.data && list.data.length > 0 && (
          <Table head={[
            <input key="all" type="checkbox" aria-label="Select all finished backtests" disabled={!deletable.length}
              checked={deletable.length > 0 && selected.length === deletable.length}
              onChange={(e) => setTicked(e.target.checked ? deletable : [])} />,
            "#", "Started", "Instruments", "Period", "Status", "", "Published trades", "Win rate", "Expectancy (R)", "PF", "Capital → final"]}>
            {list.data.map((r) => (
              <tr key={r.id}>
                <td>{r.status !== "running" && <input type="checkbox" aria-label={`Select backtest #${r.id}`} checked={ticked.includes(r.id)}
                  onChange={(e) => setTicked(e.target.checked ? [...ticked, r.id] : ticked.filter((x) => x !== r.id))} />}</td>
                <td><Link className="link" href={`/backtests/${r.id}`}>#{r.id}</Link></td><td>{wat(r.created_at)}</td>
                <td title={r.config?.symbols?.join(", ")}>{r.config?.symbols?.slice(0, 4).join(", ")}{r.config?.symbols?.length > 4 && ` +${r.config.symbols.length - 4} more`} {r.config?.auto && <Pill tone="blue">auto-trading</Pill>}{r.simulated && <Pill tone="amber">SIM</Pill>}</td>
                <td>{r.config?.start?.slice(0, 10)} → {r.config?.end?.slice(0, 10)}</td>
                <td>{r.status === "failed" ? <span className="text-rose-400" title={r.error}>failed</span>
                  : r.status === "running" ? <ProgressBar p={r.progress} compact />
                  : r.status === "cancelled" ? <span className="text-zinc-500">cancelled</span> : r.status}</td>
                <td><RunActions id={r.id} status={r.status} compact onCancelled={list.reload} onDeleted={list.reload} /></td>
                <td>{r.published?.triggered ?? "-"}</td><td>{pct(r.published?.win_rate)}</td>
                <td className={r.published?.expectancy_r > 0 ? "text-emerald-400" : r.published?.expectancy_r < 0 ? "text-rose-400" : ""}>{r.published?.expectancy_r ?? "-"}</td>
                <td>{r.published?.profit_factor ?? "-"}</td>
                <td>{r.account ? <span className={r.account.net_profit >= 0 ? "text-emerald-400" : "text-rose-400"}>{money(r.account.starting_capital)} → {money(r.account.final_balance)}</span> : "-"}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  );
}
