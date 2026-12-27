"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useApi } from "@/lib/useApi";
import { CATEGORY_LABEL, pct, wat } from "@/lib/api";
import { Card, Pill, Segmented, State, Stat, Table } from "@/components/ui";

type F = { strategy: string; category: string; symbol: string; account: string; days: string; unfilled: boolean };
type Group = "by_strategy" | "by_category" | "by_symbol" | "by_strategy_symbol";

const plClass = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");
const num = (x: number | null | undefined) => (x == null ? "—" : x);

/** Auto-trading history, filterable by strategy and pair, with statistics for whatever is selected. */
export default function TradeHistory({ refreshKey = 0 }: { refreshKey?: number }) {
  const [f, setF] = useState<F>({ strategy: "", category: "", symbol: "", account: "", days: "0", unfilled: false });
  const [group, setGroup] = useState<Group>("by_strategy");
  const qs = useMemo(() => {
    const p = new URLSearchParams();
    if (f.strategy) p.set("strategy", f.strategy);
    if (f.category) p.set("category", f.category);
    if (f.symbol) p.set("symbol", f.symbol);
    if (f.account) p.set("account", f.account);
    if (f.days !== "0") p.set("days", f.days);
    if (f.unfilled) p.set("include_unfilled", "true");
    p.set("r", String(refreshKey));
    return p.toString();
  }, [f, refreshKey]);
  const { data: d, loading, error } = useApi<any>(`/api/exec/history?${qs}`, 60_000);
  const s = d?.stats;
  const filtered = f.strategy || f.category || f.symbol || f.account || f.days !== "0";

  // Clicking a breakdown row narrows the history to it.
  function pick(key: string) {
    if (group === "by_strategy") setF({ ...f, strategy: key });
    else if (group === "by_symbol") setF({ ...f, symbol: key });
    else if (group === "by_category") setF({ ...f, category: key, symbol: "" });
    else {
      const i = key.lastIndexOf(" · ");
      setF({ ...f, strategy: key.slice(0, i), symbol: key.slice(i + 3) });
    }
  }

  return (
    <Card title={`Trade history${d ? ` · ${d.total}` : ""}`} right={<Link className="link text-sm" href="/insights?source=auto">Why trades won or lost</Link>}>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <select value={f.strategy} onChange={(e) => setF({ ...f, strategy: e.target.value })}>
          <option value="">All strategies</option>
          {(d?.options.strategies ?? []).map((x: string) => <option key={x}>{x}</option>)}
        </select>
        <select value={f.category} onChange={(e) => setF({ ...f, category: e.target.value, symbol: "" })}>
          <option value="">All categories</option>
          {(d?.options.categories ?? []).map((x: string) => <option key={x} value={x}>{CATEGORY_LABEL[x] ?? x}</option>)}
        </select>
        <select value={f.symbol} onChange={(e) => setF({ ...f, symbol: e.target.value })}>
          <option value="">{f.category ? `All ${CATEGORY_LABEL[f.category] ?? f.category}` : "All pairs"}</option>
          {(d?.options.symbols ?? []).filter((x: string) => !f.category || d.options.symbol_category[x] === f.category).map((x: string) => <option key={x}>{x}</option>)}
        </select>
        <select value={f.account} onChange={(e) => setF({ ...f, account: e.target.value })}>
          <option value="">Demo and live</option><option value="demo">Demo only</option><option value="live">Live only</option>
        </select>
        <select value={f.days} onChange={(e) => setF({ ...f, days: e.target.value })}>
          {[["0", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last year"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <label className="flex items-center gap-1"><input type="checkbox" checked={f.unfilled} onChange={(e) => setF({ ...f, unfilled: e.target.checked })} />
          include refused, cancelled and expired orders</label>
        {filtered && <button className="secondary" onClick={() => setF({ strategy: "", category: "", symbol: "", account: "", days: "0", unfilled: f.unfilled })}>Clear filters</button>}
      </div>
      <State loading={loading && !d} error={error} />

      {s && (
        <div className="grid gap-3 sm:grid-cols-4 lg:grid-cols-8">
          <Stat label="Closed trades" value={s.closed} />
          <Stat label="Win rate" value={pct(s.win_rate)} />
          <Stat label="Net P/L" value={s.net_profit} tone={plClass(s.net_profit)} />
          <Stat label="Avg P/L" value={num(s.avg_profit)} tone={plClass(s.avg_profit)} />
          <Stat label="Profit factor" value={num(s.profit_factor)} />
          <Stat label="Total R" value={num(s.total_r)} tone={plClass(s.total_r)} />
          <Stat label="Avg R" value={num(s.avg_r)} tone={plClass(s.avg_r)} />
          <Stat label="Max drawdown" value={s.max_drawdown} />
        </div>
      )}

      {d && d.total > 0 && (
        <div className="mt-4 space-y-2">
          <Segmented<Group> value={group} onChange={setGroup}
            options={[{ value: "by_strategy", label: "By strategy" }, { value: "by_category", label: "By category" }, { value: "by_symbol", label: "By pair" }, { value: "by_strategy_symbol", label: "Strategy × pair" }]} />
          <Table head={[group === "by_symbol" ? "Pair" : group === "by_category" ? "Category" : group === "by_strategy" ? "Strategy" : "Strategy · pair", "Closed", "Won", "Lost", "Win rate", "Net P/L", "Avg P/L", "Profit factor", "Total R", "Avg R", ...(f.unfilled ? ["Not filled"] : [])]}>
            {d[group].map((g: any) => (
              <tr key={g.key} className="cursor-pointer hover:bg-zinc-800/50" onClick={() => pick(g.key)} title="Show only these trades">
                <td className="link">{group === "by_category" ? CATEGORY_LABEL[g.key] ?? g.key : g.key}</td><td>{g.closed}</td><td>{g.wins}</td><td>{g.losses}</td><td>{pct(g.win_rate)}</td>
                <td className={plClass(g.net_profit)}>{g.net_profit}</td><td className={plClass(g.avg_profit)}>{num(g.avg_profit)}</td>
                <td>{num(g.profit_factor)}</td><td className={plClass(g.total_r)}>{num(g.total_r)}</td><td className={plClass(g.avg_r)}>{num(g.avg_r)}</td>
                {f.unfilled && <td>{g.not_filled}</td>}
              </tr>
            ))}
          </Table>
          <p className="text-xs text-zinc-500">Click a row to filter the trades below to it.</p>
        </div>
      )}

      {d && !d.total && <p className="mt-3 text-sm text-zinc-500">{filtered ? "No trades match these filters." : "None yet."}</p>}
      {d && d.total > 0 && (
        <div className="mt-4">
          <Table head={["Closed", "Strategy", "Symbol", "Side", "Status", "Entry", "Exit", "P/L", "R", "Reason"]}>
            {d.trades.map((t: any) => (
              <tr key={t.id}>
                <td>{t.closed_at ? wat(t.closed_at) : wat(t.created_at)}</td><td>{t.strategy}</td><td>{t.symbol}</td><td>{t.direction}</td>
                <td><Pill tone={t.status === "closed" ? "zinc" : "amber"}>{t.status}</Pill>{t.account === "live" && <Pill tone="red">live</Pill>}</td>
                <td>{t.entry}</td><td>{t.exit_price ?? "—"}</td>
                <td className={plClass(t.profit)}>{t.profit ?? "—"}</td><td className={plClass(t.r)}>{t.r ?? "—"}</td>
                <td className="!whitespace-normal">{t.close_reason ?? t.error ?? ""}</td>
              </tr>
            ))}
          </Table>
          {d.total > d.trades.length && <p className="mt-2 text-xs text-zinc-500">Showing the latest {d.trades.length} of {d.total}. The statistics above cover all {d.total}.</p>}
        </div>
      )}
      {d && <p className="mt-3 text-xs text-zinc-500">{d.note} Strategy is the setup type of the signal each order came from.</p>}
    </Card>
  );
}
