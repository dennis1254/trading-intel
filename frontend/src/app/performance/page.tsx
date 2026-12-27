"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { CATEGORY_LABEL, dirClass, fmt, pct, post, wat } from "@/lib/api";
import { Banner, Card, State, Stat, Table } from "@/components/ui";

type Pick = (key: string) => void;
const tone = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");

function Groups({ title, g, onPick, empty = "No closed signals yet.", label }: { title: string; g: Record<string, any>; onPick?: Pick; empty?: string; label?: (k: string) => string }) {
  const rows = Object.entries(g ?? {});
  const pnl = rows.some(([, v]) => v.pnl !== undefined);
  return (
    <Card title={title}>
      {!rows.length ? <p className="text-sm text-zinc-500">{empty}</p> : (
        <Table head={["", "Closed", "Won", "Lost", "Win rate", "Total R", "Avg R", "Profit factor", ...(pnl ? ["P&L"] : [])]}>
          {rows.map(([k, v]) => (
            <tr key={k} className={onPick ? "cursor-pointer hover:bg-zinc-800/50" : ""} onClick={onPick ? () => onPick(k) : undefined}
              title={onPick ? "Show only these" : undefined}>
              <td className={onPick ? "link" : ""}>{label ? label(k) : k}</td><td>{v.n}</td><td>{v.wins}</td><td>{v.losses ?? v.n - v.wins}</td><td>{pct(v.wins / v.n)}</td>
              <td className={tone(v.r)}>{v.r}</td><td className={tone(v.avg_r)}>{v.avg_r ?? "-"}</td><td>{v.profit_factor ?? "-"}</td>
              {pnl && <td className={tone(v.pnl)}>{v.pnl ?? "-"}</td>}
            </tr>
          ))}
        </Table>
      )}
    </Card>
  );
}

type F = { strategy: string; category: string; symbol: string; days: string };
const catLabel = (k: string) => CATEGORY_LABEL[k] ?? k;

function Filters({ f, setF, options }: { f: F; setF: (f: F) => void; options: { strategies: string[]; symbols: string[]; categories: string[]; symbol_category: Record<string, string> } }) {
  const on = f.strategy || f.category || f.symbol || f.days !== "0";
  return (
    <div className="sticky top-0 z-10 -mx-1 flex flex-wrap items-center gap-2 rounded-lg border border-zinc-800 bg-zinc-950/90 p-2 text-sm backdrop-blur">
      <span className="text-zinc-400">Show</span>
      <select value={f.strategy} onChange={(e) => setF({ ...f, strategy: e.target.value })}>
        <option value="">All strategies</option>{options.strategies.map((x) => <option key={x}>{x}</option>)}
      </select>
      <select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value, symbol: "" })}>
        <option value="">All categories</option>{options.categories.map((x) => <option key={x} value={x}>{catLabel(x)}</option>)}
      </select>
      <select value={f.symbol} onChange={(e) => setF({ ...f, symbol: e.target.value })}>
        <option value="">{f.category ? `All ${catLabel(f.category)}` : "All pairs"}</option>
        {options.symbols.filter((x) => !f.category || options.symbol_category[x] === f.category).map((x) => <option key={x}>{x}</option>)}
      </select>
      <select value={f.days} onChange={(e) => setF({ ...f, days: e.target.value })}>
        {[["0", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last year"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
      {on && <button className="secondary" onClick={() => setF({ strategy: "", category: "", symbol: "", days: "0" })}>Clear filters</button>}
      <span className="text-xs text-zinc-500">Applies to both sections below. Click a row in any breakdown to filter to it.</span>
    </div>
  );
}

export default function Performance() {
  const [flt, setFlt] = useState<F>({ strategy: "", category: "", symbol: "", days: "0" });
  const qs = useMemo(() => {
    const p = new URLSearchParams();
    if (flt.strategy) p.set("strategy", flt.strategy);
    if (flt.category) p.set("category", flt.category);
    if (flt.symbol) p.set("symbol", flt.symbol);
    if (flt.days !== "0") p.set("days", flt.days);
    return p.toString();
  }, [flt]);
  const th = useApi<any>(`/api/journal/stats?${qs}`);
  const ex = useApi<any>(`/api/journal/executed?${qs}`);
  const options = useMemo(() => {
    const u = (k: string) => Array.from(new Set([...(th.data?.options?.[k] ?? []), ...(ex.data?.options?.[k] ?? [])])).sort();
    const order = ["major", "minor", "exotic", "metal", "commodity", "index", "crypto", "binance_futures", "gate_futures", "other"];
    const categories = u("categories").sort((a, b) => (order.indexOf(a) + 99 * +(order.indexOf(a) < 0)) - (order.indexOf(b) + 99 * +(order.indexOf(b) < 0)));
    return { strategies: u("strategies"), symbols: u("symbols"), categories,
             symbol_category: { ...(th.data?.options?.symbol_category ?? {}), ...(ex.data?.options?.symbol_category ?? {}) } };
  }, [th.data, ex.data]);
  const pickStrategy: Pick = (k) => setFlt({ ...flt, strategy: k });
  const pickSymbol: Pick = (k) => setFlt({ ...flt, symbol: k });
  const pickCategory: Pick = (k) => setFlt({ ...flt, category: k, symbol: "" });
  const pickBoth: Pick = (k) => { const i = k.lastIndexOf(" · "); setFlt({ ...flt, strategy: k.slice(0, i), symbol: k.slice(i + 3) }); };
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
      <Filters f={flt} setF={setFlt} options={options} />
      <h1 className="text-lg font-semibold">Theoretical signal performance</h1>
      <p className="text-sm text-zinc-400">{d?.label ?? "Hypothetical results of published signals, tracked against later candles. Not executed trades."}</p>
      <Link className="link text-sm" href="/insights">Why trades won or lost, and what to change</Link>
      <State loading={th.loading} error={th.error} />
      {d && (
        <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-8">
          <Stat label="Signals" value={d.total_signals} /><Stat label="Triggered" value={d.triggered} /><Stat label="Closed" value={d.closed} />
          <Stat label="Win rate" value={pct(d.win_rate)} /><Stat label="Profit factor" value={d.profit_factor ?? "-"} />
          <Stat label="Expectancy (R)" value={d.expectancy_r ?? "-"} tone={d.expectancy_r > 0 ? "text-emerald-400" : d.expectancy_r < 0 ? "text-rose-400" : ""} />
          <Stat label="Max drawdown (R)" value={d.max_drawdown_r} />
          <Stat label="Total R" value={d.total_r ?? "-"} tone={tone(d.total_r)} />
        </div>
      )}
      {d && (
        <div className="grid gap-4 md:grid-cols-2">
          <div className="md:col-span-2"><Groups title="By strategy" g={d.by_setup} onPick={pickStrategy} /></div><div className="md:col-span-2"><Groups title="By category" g={d.by_category} onPick={pickCategory} label={catLabel} /></div><div className="md:col-span-2"><Groups title="By pair" g={d.by_instrument} onPick={pickSymbol} /></div>
          <div className="md:col-span-2"><Groups title="By strategy and pair" g={d.by_strategy_symbol} onPick={pickBoth} /></div>
          <Groups title="By session" g={d.by_session} /><Groups title="By score band" g={d.by_score_band} />
        </div>
      )}

      <h1 className="pt-4 text-lg font-semibold">Executed trades</h1>
      <p className="text-sm text-zinc-400">Trades you actually placed with your broker, entered by hand. Kept separate from the theoretical results above.</p>
      <State loading={ex.loading} error={ex.error} />
      {ex.data && (
        <>
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
            <Stat label="Closed" value={ex.data.closed} /><Stat label="Win rate" value={pct(ex.data.win_rate)} />
            <Stat label="Profit factor" value={ex.data.profit_factor ?? "-"} />
            <Stat label="Total R" value={ex.data.total_r ?? "-"} tone={tone(ex.data.total_r)} />
            <Stat label="Max drawdown (R)" value={ex.data.max_drawdown_r} />
            <Stat label="Total P&L" value={ex.data.total_pnl} tone={tone(ex.data.total_pnl)} />
          </div>
          <div className="grid gap-4 md:grid-cols-2">
            <div className="md:col-span-2"><Groups title="Executed by strategy" g={ex.data.by_strategy} onPick={pickStrategy} empty="No closed trades yet." /></div>
            <div className="md:col-span-2"><Groups title="Executed by category" g={ex.data.by_category} onPick={pickCategory} label={catLabel} empty="No closed trades yet." /></div>
            <div className="md:col-span-2"><Groups title="Executed by pair" g={ex.data.by_instrument} onPick={pickSymbol} empty="No closed trades yet." /></div>
            <div className="md:col-span-2"><Groups title="Executed by strategy and pair" g={ex.data.by_strategy_symbol} onPick={pickBoth} empty="No closed trades yet." /></div>
          </div>
        </>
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
          <Table head={["Opened", "Strategy", "Instrument", "Dir", "Entry", "Stop", "Lots", "Exit", "R", "P&L", "Signal", "Notes"]}>
            {ex.data.trades.map((t: any) => (
              <tr key={t.id}><td>{wat(t.opened_at)}</td><td>{t.strategy}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td>
                <td className="font-mono">{fmt(t.entry)}</td><td className="font-mono">{fmt(t.stop)}</td><td>{t.lots}</td>
                <td className="font-mono">{fmt(t.exit_price)}</td><td>{t.r ?? "-"}</td><td>{t.pnl ?? "-"}</td><td>{t.signal_id ?? "-"}</td><td>{t.notes}</td></tr>
            ))}
          </Table>
        </Card>
      )}
    </div>
  );
}
