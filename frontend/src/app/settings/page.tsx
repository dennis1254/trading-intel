"use client";
import { useState } from "react";
import { notifyTokenChange, useApi, useToken } from "@/lib/useApi";
import { API_URL, post, setToken } from "@/lib/api";
import { Card, Pill, State, Table } from "@/components/ui";
import { TradeRules } from "@/components/TradeRules";
import { AlertRouting } from "@/components/AlertRouting";
import { FuturesScanner } from "@/components/FuturesScanner";

export default function Settings() {
  const status = useApi<any>("/api/status");
  const [tok, setTok] = useState("");
  const [saved, setSaved] = useState(false);
  const [calc, setCalc] = useState({ symbol: "EURUSD", entry: "", stop: "", targets: "", balance: "5000", risk: "1" });
  const [plan, setPlan] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [testMsg, setTestMsg] = useState<string | null>(null);
  const saved_ = useToken();
  const st = status.data;

  async function size(e: React.FormEvent) {
    e.preventDefault();
    try {
      setErr(null);
      setPlan(await post("/api/risk/position-size", {
        symbol: calc.symbol, entry: Number(calc.entry), stop: Number(calc.stop),
        targets: calc.targets.split(/[ ,]+/).filter(Boolean).map(Number),
        account_balance: Number(calc.balance), risk_per_trade_pct: Number(calc.risk),
      }));
    } catch (x) { setErr(String(x)); setPlan(null); }
  }

  return (
    <div className="space-y-4">
      <Card title="API token">
        <p className="mb-2 text-sm text-zinc-400">Needed for actions that change state (start a scan or backtest, log a trade). Stored only in this browser.</p>
        <div className="flex gap-2">
          <input type="password" placeholder={saved_ ? "A token is saved in this browser" : "Paste API_TOKEN"} value={tok} onChange={(e) => { setTok(e.target.value); setSaved(false); }} className="w-80" />
          <button className="primary" onClick={() => { setToken(tok); setTok(""); setSaved(true); notifyTokenChange(); }}>Save</button>
          {saved && <span className="self-center text-xs text-emerald-400">Saved</span>}
        </div>
        <p className="mt-2 text-xs text-zinc-500">Backend: {API_URL}</p>
      </Card>
      <FuturesScanner />
      <TradeRules />
      <AlertRouting />

      <Card title="Integrations">
        <State loading={status.loading} error={status.error && `${status.error}. Is the backend API running on ${API_URL}?`} />
        {st && (
          <Table head={["Integration", "State"]}>
            <tr><td>Market data</td><td>{st.providers_configured.length ? st.providers_configured.join(", ") : <Pill tone="red">none configured</Pill>}{st.simulated_data_enabled && <Pill tone="amber">simulated data enabled</Pill>}</td></tr>
            {st.futures?.map((f: any) => (
              <tr key={f.name}><td>{f.name}</td><td>{!f.enabled ? <Pill>switched off</Pill> : f.error ? <Pill tone="red">{f.error}</Pill> : <Pill tone="green">{f.scanned} of {f.listed} contracts scanned</Pill>}</td></tr>
            ))}
            <tr><td>Telegram</td><td>{st.telegram_enabled ? <Pill tone="green">configured</Pill> : <Pill>not configured</Pill>}</td></tr>
            <tr><td>Claude summaries and news assessment</td><td>{st.ai_enabled ? <Pill tone="green">configured</Pill> : <Pill>not configured</Pill>}</td></tr>
            <tr><td>Economic calendar</td><td>{st.calendar_error ? <Pill tone="red">{st.calendar_error}</Pill> : <Pill tone="green">ok</Pill>}</td></tr>
            <tr><td>Live trade execution</td><td><Pill>not available in this release</Pill></td></tr>
          </Table>
        )}
        <div className="mt-3 flex items-center gap-2">
          <button className="primary" disabled={!st?.telegram_enabled} onClick={async () => {
            try { await post("/api/notify/test"); setTestMsg("Test message sent."); } catch (x) { setTestMsg(String(x)); }
          }}>Send Telegram test</button>
          {testMsg && <span className="text-xs text-zinc-400">{testMsg}</span>}
        </div>
        <p className="mt-2 text-xs text-zinc-500">Keys are set as environment variables on the server (see docs/DEPLOY.md), never in this page.</p>
      </Card>

      <Card title="Position size calculator">
        <form onSubmit={size} className="flex flex-wrap items-end gap-2 text-sm">
          {(["symbol", "entry", "stop", "targets", "balance", "risk"] as const).map((k) => (
            <label key={k} className="flex flex-col text-xs text-zinc-400">{k === "risk" ? "Risk %" : k === "targets" ? "Targets (comma)" : k}
              <input value={calc[k]} onChange={(e) => setCalc({ ...calc, [k]: e.target.value })} className="w-28" required={["symbol", "entry", "stop"].includes(k)} />
            </label>
          ))}
          <button className="primary" type="submit">Calculate</button>
        </form>
        {err && <p className="mt-2 text-sm text-rose-400">{err}</p>}
        {plan && (
          <div className="mt-3 text-sm">
            <p><b>{plan.lots} lots</b> ({plan.units.toLocaleString()} units) · risk ${plan.risk_amount} · stop {plan.stop_distance_pips} pips · pip value ${plan.pip_value_per_lot}/lot</p>
            {plan.potential_profit?.length > 0 && <p>Potential profit: ${plan.potential_profit.join(" / $")} at R:R {plan.rr.map((r: number) => `1:${r}`).join(" / ")}</p>}
            <ul className="mt-1 list-disc pl-5 text-xs text-zinc-400">{plan.notes.map((n: string) => <li key={n}>{n}</li>)}</ul>
          </div>
        )}
      </Card>
    </div>
  );
}
