"use client";
import Link from "next/link";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { pct, post, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Table } from "@/components/ui";

export default function Backtests() {
  const list = useApi<any[]>("/api/backtests", 15_000);
  const [f, setF] = useState({ symbols: "BTCUSD", start: "2026-06-01", end: "2026-12-01", threshold: "75", folds: "4" });
  const [msg, setMsg] = useState<string | null>(null);
  const token = useToken();
  async function start(e: React.FormEvent) {
    e.preventDefault();
    try {
      const r = await post("/api/backtests", {
        symbols: f.symbols.split(/[ ,]+/).filter(Boolean), start: `${f.start}T00:00:00Z`, end: `${f.end}T00:00:00Z`,
        publish_min_score: Number(f.threshold), folds: Number(f.folds),
      });
      setMsg(`Started run #${r.id}. A 6-month run takes a few minutes per instrument.`);
      list.reload();
    } catch (err) { setMsg(String(err)); }
  }
  const inp = (k: keyof typeof f, p: any = {}) => <input {...p} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />;

  return (
    <div className="space-y-4">
      <Card title="New backtest">
        {!token && <Banner>Set your API token on the Settings page first; starting a run needs it.</Banner>}
        <form onSubmit={start} className="flex flex-wrap items-end gap-2 text-sm">
          <label>Instruments {inp("symbols", { className: "w-64", placeholder: "EURUSD, XAUUSD" })}</label>
          <label>From {inp("start", { type: "date" })}</label>
          <label>To {inp("end", { type: "date" })}</label>
          <label>Publish score ≥ {inp("threshold", { type: "number", className: "w-16" })}</label>
          <label>Walk-forward folds {inp("folds", { type: "number", className: "w-14" })}</label>
          <button className="primary" type="submit">Run</button>
        </form>
        {msg && <p className="mt-2 text-sm text-zinc-400">{msg}</p>}
        <p className="mt-2 text-xs text-zinc-500">Uses the same setup engine as the live scanner on completed candles only, with typical spreads, slippage and commission deducted. Historical data comes from your configured providers.</p>
      </Card>
      <Card title="Runs">
        <State loading={list.loading} error={list.error} />
        {list.data && !list.data.length && <p className="text-sm text-zinc-500">No backtests yet.</p>}
        {list.data && list.data.length > 0 && (
          <Table head={["#", "Started", "Instruments", "Period", "Status", "Published trades", "Win rate", "Expectancy (R)", "PF"]}>
            {list.data.map((r) => (
              <tr key={r.id}>
                <td><Link className="link" href={`/backtests/${r.id}`}>#{r.id}</Link></td><td>{wat(r.created_at)}</td>
                <td>{r.config?.symbols?.join(", ")}{r.simulated && <Pill tone="amber">SIM</Pill>}</td>
                <td>{r.config?.start?.slice(0, 10)} → {r.config?.end?.slice(0, 10)}</td>
                <td>{r.status === "failed" ? <span className="text-rose-400" title={r.error}>failed</span> : r.status}</td>
                <td>{r.published?.triggered ?? "-"}</td><td>{pct(r.published?.win_rate)}</td>
                <td className={r.published?.expectancy_r > 0 ? "text-emerald-400" : r.published?.expectancy_r < 0 ? "text-rose-400" : ""}>{r.published?.expectancy_r ?? "-"}</td>
                <td>{r.published?.profit_factor ?? "-"}</td>
              </tr>
            ))}
          </Table>
        )}
      </Card>
    </div>
  );
}
