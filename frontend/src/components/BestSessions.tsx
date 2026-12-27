"use client";
import { useState } from "react";
import { useApi } from "@/lib/useApi";
import { send } from "@/lib/api";
import { Banner, Card, Pill, State, Table } from "./ui";

const SHORT: Record<string, string> = { "London/New York overlap": "LDN/NY overlap", Asian: "Tokyo (Asian)" };

export function BestSessions() {
  const { data, loading, error, reload } = useApi<any>("/api/sessions/best", 300_000);
  const [open, setOpen] = useState(false);
  const [cat, setCat] = useState("major");
  const [msg, setMsg] = useState<string | null>(null);

  async function save(symbol: string, sessions: string[] | null) {
    setMsg(null);
    try { await send("PUT", `/api/sessions/best/${symbol}`, { sessions }); reload(); } catch (e) { setMsg(String(e)); }
  }

  const rows = (data?.instruments ?? []).filter((r: any) => r.category === cat);
  return (
    <Card title="Best sessions per instrument" right={<button className="secondary" onClick={() => setOpen(!open)}>{open ? "Hide" : "Show and edit"}</button>}>
      <p className="text-sm text-zinc-400">Used by strategies with &quot;Only trade each instrument in its best sessions&quot; ticked, live and in backtests.
        Defaults come from where each currency is most liquid; untick or tick sessions to change them.</p>
      {open && (
        <div className="mt-3 space-y-2">
          <State loading={loading} error={error} />
          {msg && <Banner tone="red">{msg}</Banner>}
          {data && (
            <>
              <p className="text-xs text-zinc-500">Session hours today (WAT): {data.schedule.map((s: any) => `${s.session} ${s.start_wat}-${s.end_wat}`).join(" · ")}.
                The London/New York overlap is when both are open.</p>
              <div className="flex flex-wrap gap-1">
                {["major", "minor", "exotic", "metal", "commodity", "index", "crypto"].map((c) => (
                  <button key={c} className={c === cat ? "primary" : "secondary"} onClick={() => setCat(c)}>{c}</button>
                ))}
              </div>
              <Table head={["Instrument", ...data.choices.map((c: string) => SHORT[c] ?? c), ""]}>
                {rows.map((r: any) => (
                  <tr key={r.symbol}>
                    <td>{r.symbol} {r.edited && <Pill tone="blue">edited</Pill>}</td>
                    {data.choices.map((c: string) => (
                      <td key={c}><input type="checkbox" aria-label={`${r.symbol} ${c}`} checked={r.sessions.includes(c)}
                        onChange={(e) => {
                          const next = e.target.checked ? [...r.sessions, c] : r.sessions.filter((x: string) => x !== c);
                          save(r.symbol, next.length ? next : null);
                        }} /></td>
                    ))}
                    <td>{r.edited && <button className="secondary !py-0.5" onClick={() => save(r.symbol, null)}>Reset to default</button>}</td>
                  </tr>
                ))}
              </Table>
            </>
          )}
        </div>
      )}
    </Card>
  );
}
