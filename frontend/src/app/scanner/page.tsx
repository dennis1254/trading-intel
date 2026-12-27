"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useApi } from "@/lib/useApi";
import { dirClass, fmt } from "@/lib/api";
import { Card, Pill, State, Table } from "@/components/ui";

const CATS = ["", "major", "minor", "exotic", "metal", "commodity", "index", "crypto", "binance_futures", "gate_futures"];
const CAT_LABEL: Record<string, string> = { "": "All categories", crypto: "crypto (spot)", binance_futures: "Binance futures", gate_futures: "Gate.io futures" };

export default function Scanner() {
  const { data, loading, error } = useApi<any[]>("/api/scanner", 120_000);
  const [q, setQ] = useState("");
  const [cat, setCat] = useState("");
  const [dir, setDir] = useState("");
  const [sort, setSort] = useState("opportunity_score");
  const rows = useMemo(() => (data ?? [])
    .filter((r) => (!q || r.symbol.includes(q.toUpperCase())) && (!cat || r.category === cat) && (!dir || r.direction === dir))
    .sort((a, b) => (b[sort] ?? -1e9) - (a[sort] ?? -1e9)), [data, q, cat, dir, sort]);

  return (
    <Card title={`Market scanner · ${rows.length} instruments`}>
      <div className="mb-3 flex flex-wrap gap-2">
        <input placeholder="Search symbol" value={q} onChange={(e) => setQ(e.target.value)} />
        <select value={cat} onChange={(e) => setCat(e.target.value)}>{CATS.map((c) => <option key={c} value={c}>{CAT_LABEL[c] ?? c}</option>)}</select>
        <select value={dir} onChange={(e) => setDir(e.target.value)}>
          <option value="">Any direction</option><option value="bullish">Bullish</option><option value="bearish">Bearish</option><option value="mixed">Mixed</option>
        </select>
        <select value={sort} onChange={(e) => setSort(e.target.value)}>
          <option value="opportunity_score">Sort: opportunity</option><option value="trend_strength">Sort: trend strength</option>
          <option value="volatility_pct">Sort: volatility</option><option value="change_pct_24h">Sort: 24h change</option>
        </select>
      </div>
      <State loading={loading} error={error} />
      {data && data.length === 0 && <p className="text-sm text-zinc-500">No scan has run yet, or no instruments had data.</p>}
      {rows.length > 0 && (
        <Table head={["Instrument", "Cat.", "Price", "Bias", "Trend str.", "24h %", "Daily vol %", "Strength diff", "Spread (pips)", "Opportunity", "Best sessions", "Status", "Tags"]}>
          {rows.map((r) => (
            <tr key={r.symbol}>
              <td><Link className="link" href={`/instruments/${r.symbol}`}>{r.symbol}</Link>{r.simulated && <Pill tone="amber">SIM</Pill>}</td>
              <td>{CAT_LABEL[r.category] ?? r.category}</td><td className="font-mono">{fmt(r.price, 6)}</td>
              <td className={dirClass(r.direction)}>{r.direction}</td><td>{r.trend_strength ?? "-"}</td>
              <td className={r.change_pct_24h > 0 ? "text-emerald-400" : r.change_pct_24h < 0 ? "text-rose-400" : ""}>{r.change_pct_24h ?? "-"}</td>
              <td>{r.volatility_pct ?? "-"}</td><td>{r.strength_diff ?? "-"}</td><td>{r.spread_pips ?? "-"}</td>
              <td>{r.opportunity_score ?? "-"}</td><td>{r.best_sessions?.join(", ")}</td>
              <td>{r.data_status === "ok" ? "" : <Pill tone="amber">{r.data_status}</Pill>}</td>
              <td>{r.tags?.map((t: string) => <Pill key={t}>{t}</Pill>)}</td>
            </tr>
          ))}
        </Table>
      )}
      <p className="mt-3 text-xs text-zinc-500">Opportunity is a preliminary 0-100 ranking used to choose which instruments get full multi-timeframe analysis. It is not a trade score.</p>
    </Card>
  );
}
