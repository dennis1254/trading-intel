"use client";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { dirClass, fmt, pct, post, wat } from "@/lib/api";
import { Banner, Card, State, Stat, Table } from "@/components/ui";

function Groups({ title, g }: { title: string; g: Record<string, any> }) {
  const rows = Object.entries(g ?? {});
  return (
    <Card title={title}>
      {!rows.length ? <p className="text-sm text-zinc-500">No closed signals yet.</p> : (
        <Table head={["", "Closed", "Win rate", "Total R"]}>
          {rows.map(([k, v]) => <tr key={k}><td>{k}</td><td>{v.n}</td><td>{pct(v.wins / v.n)}</td><td className={v.r > 0 ? "text-emerald-400" : "text-rose-400"}>{v.r}</td></tr>)}
        </Table>
      )}
    </Card>
  );
}

export default function Performance() {
  const th = useApi<any>("/api/journal/stats");
  const ex = useApi<any>("/api/journal/executed");
  const [form, setForm] = useState<any>({ symbol: "", direction: "BUY", opened_at: "", entry: "", stop: "", lots: "", exit_price: "", closed_at: "", pnl: "", signal_id: "", notes: "" });
  const [msg, setMsg] = useState<string | null>(null);
  const token = useToken();
  const d = th.data;

  async function save(e: React.FormEvent) {
    e.preventDefault();
    const num = (v: string) => (v === "" ? null : Number(v));
    try {
      await post("/api/journal/executed", {
        symbol: form.symbol, direction: form.direction, opened_at: new Date(form.opened_at).toISOString(),
        entry: num(form.entry), stop: num(form.stop), lots: num(form.lots), exit_price: num(form.exit_price),
        closed_at: form.closed_at ? new Date(form.closed_at).toISOString() : null, pnl: num(form.pnl),
        signal_id: num(form.signal_id), notes: form.notes || null,
      });
      setMsg("Saved.");
      ex.reload();
    } catch (err) { setMsg(String(err)); }
  }
  const f = (k: string, props: any = {}) => <input {...props} value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />;

  return (
    <div className="space-y-4">
      <h1 className="text-lg font-semibold">Theoretical signal performance</h1>
      <p className="text-sm text-zinc-400">{d?.label ?? "Hypothetical results of published signals, tracked against later candles. Not executed trades."}</p>
      <State loading={th.loading} error={th.error} />
      {d && (
        <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-7">
          <Stat label="Signals" value={d.total_signals} /><Stat label="Triggered" value={d.triggered} /><Stat label="Closed" value={d.closed} />
          <Stat label="Win rate" value={pct(d.win_rate)} /><Stat label="Profit factor" value={d.profit_factor ?? "-"} />
          <Stat label="Expectancy (R)" value={d.expectancy_r ?? "-"} tone={d.expectancy_r > 0 ? "text-emerald-400" : d.expectancy_r < 0 ? "text-rose-400" : ""} />
          <Stat label="Max drawdown (R)" value={d.max_drawdown_r} />
        </div>
      )}
      {d && (
        <div className="grid gap-4 md:grid-cols-2">
          <Groups title="By instrument" g={d.by_instrument} /><Groups title="By session" g={d.by_session} />
          <Groups title="By setup type" g={d.by_setup} /><Groups title="By score band" g={d.by_score_band} />
        </div>
      )}

      <h1 className="pt-4 text-lg font-semibold">Executed trades</h1>
      <p className="text-sm text-zinc-400">Trades you actually placed with your broker, entered by hand. Kept separate from the theoretical results above.</p>
      <State loading={ex.loading} error={ex.error} />
      {ex.data && (
        <div className="grid gap-3 sm:grid-cols-4">
          <Stat label="Closed" value={ex.data.closed} /><Stat label="Win rate" value={pct(ex.data.win_rate)} />
          <Stat label="Total R" value={ex.data.total_r ?? "-"} /><Stat label="Total P&L" value={ex.data.total_pnl} />
        </div>
      )}
      <Card title="Log an executed trade">
        {!token && <Banner>Set your API token on the Settings page first; saving needs it.</Banner>}
        <form onSubmit={save} className="flex flex-wrap items-end gap-2 text-sm">
          {f("symbol", { placeholder: "Symbol", required: true, className: "w-24" })}
          <select value={form.direction} onChange={(e) => setForm({ ...form, direction: e.target.value })}><option>BUY</option><option>SELL</option></select>
          <label>Opened {f("opened_at", { type: "datetime-local", required: true })}</label>
          {f("entry", { placeholder: "Entry", type: "number", step: "any", required: true, className: "w-24" })}
          {f("stop", { placeholder: "Stop", type: "number", step: "any", required: true, className: "w-24" })}
          {f("lots", { placeholder: "Lots", type: "number", step: "any", required: true, className: "w-20" })}
          <label>Closed {f("closed_at", { type: "datetime-local" })}</label>
          {f("exit_price", { placeholder: "Exit", type: "number", step: "any", className: "w-24" })}
          {f("pnl", { placeholder: "P&L ($)", type: "number", step: "any", className: "w-24" })}
          {f("signal_id", { placeholder: "Signal #", type: "number", className: "w-20" })}
          {f("notes", { placeholder: "Notes", className: "w-48" })}
          <button className="primary" type="submit">Save</button>
          {msg && <span className="text-xs text-zinc-400">{msg}</span>}
        </form>
      </Card>
      {ex.data?.trades?.length > 0 && (
        <Card title="Executed trade log">
          <Table head={["Opened", "Instrument", "Dir", "Entry", "Stop", "Lots", "Exit", "R", "P&L", "Signal", "Notes"]}>
            {ex.data.trades.map((t: any) => (
              <tr key={t.id}><td>{wat(t.opened_at)}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td>
                <td className="font-mono">{fmt(t.entry)}</td><td className="font-mono">{fmt(t.stop)}</td><td>{t.lots}</td>
                <td className="font-mono">{fmt(t.exit_price)}</td><td>{t.r ?? "-"}</td><td>{t.pnl ?? "-"}</td><td>{t.signal_id ?? "-"}</td><td>{t.notes}</td></tr>
            ))}
          </Table>
        </Card>
      )}
    </div>
  );
}
