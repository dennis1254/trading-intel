"use client";
import Link from "next/link";
import { useMemo, useState } from "react";
import { useApi } from "@/lib/useApi";
import { dirClass, fmt, wat } from "@/lib/api";
import { Card, Pill, State, Table } from "@/components/ui";

export default function Signals() {
  const [f, setF] = useState({ symbol: "", category: "", direction: "", status: "", session: "", min_score: "0", min_rr: "0", days: "30", sim: false });
  const qs = useMemo(() => {
    const p = new URLSearchParams();
    for (const k of ["symbol", "category", "direction", "status", "min_score", "min_rr", "days"] as const) if (f[k]) p.set(k, f[k]);
    if (f.sim) p.set("include_simulated", "true");
    return p.toString();
  }, [f]);
  const { data, loading, error } = useApi<any[]>(`/api/signals?${qs}`, 120_000);
  const rows = (data ?? []).filter((s) => !f.session || (s.session ?? "").includes(f.session));
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });

  return (
    <Card title={`Signal history · ${rows.length}`}>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <input placeholder="Symbol" value={f.symbol} onChange={set("symbol")} className="w-28" />
        <select value={f.category} onChange={set("category")}>{["", "major", "minor", "exotic", "metal", "commodity", "index", "crypto"].map((c) => <option key={c} value={c}>{c || "All categories"}</option>)}</select>
        <select value={f.direction} onChange={set("direction")}><option value="">Both directions</option><option>BUY</option><option>SELL</option></select>
        <select value={f.status} onChange={set("status")}>{["", "pending", "triggered", "tp1", "tp2", "tp3", "stopped", "closed", "expired", "invalidated"].map((c) => <option key={c} value={c}>{c || "Any status"}</option>)}</select>
        <select value={f.session} onChange={set("session")}>{["", "Asian", "London", "New York", "Off"].map((c) => <option key={c} value={c}>{c || "Any session"}</option>)}</select>
        <label>Score ≥ <input type="number" value={f.min_score} onChange={set("min_score")} className="w-16" /></label>
        <label>R:R ≥ <input type="number" step="0.5" value={f.min_rr} onChange={set("min_rr")} className="w-16" /></label>
        <label>Last <input type="number" value={f.days} onChange={set("days")} className="w-16" /> days</label>
        <label className="flex items-center gap-1"><input type="checkbox" checked={f.sim} onChange={set("sim")} /> include simulated</label>
      </div>
      <State loading={loading} error={error} />
      {data && !rows.length && <p className="text-sm text-zinc-500">No signals match these filters.</p>}
      {rows.length > 0 && (
        <Table head={["Time", "Instrument", "Dir", "Setup", "Entry", "SL", "TP1 / TP2 / TP3", "R:R (TP1)", "Score", "Session", "Status", "Result (R)"]}>
          {rows.map((s) => (
            <tr key={s.id}>
              <td><Link className="link" href={`/signals/${s.id}`}>{wat(s.created_at)}</Link></td>
              <td>{s.symbol}{s.simulated && <Pill tone="amber">SIM</Pill>}</td>
              <td className={dirClass(s.direction)}>{s.direction}</td><td>{s.setup_type}</td>
              <td className="font-mono">{fmt(s.entry)}</td><td className="font-mono">{fmt(s.stop)}</td>
              <td className="font-mono">{s.tp.map((t: number) => fmt(t)).join(" / ")}</td>
              <td>{s.rr?.[0] ?? "-"}</td><td>{s.score}</td><td>{s.session}</td><td>{s.status}</td>
              <td className={s.outcome_r > 0 ? "text-emerald-400" : s.outcome_r < 0 ? "text-rose-400" : ""}>{s.outcome_r ?? "-"}</td>
            </tr>
          ))}
        </Table>
      )}
      <p className="mt-3 text-xs text-zinc-500">Results are theoretical: they follow each signal&apos;s own levels (thirds at TP1/2/3, stop to break-even after TP1). They are not executed trades.</p>
    </Card>
  );
}
