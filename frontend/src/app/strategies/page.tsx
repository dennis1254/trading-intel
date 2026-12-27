"use client";
import Link from "next/link";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { post, send } from "@/lib/api";
import { Banner, Card, Pill, State, Table } from "@/components/ui";
import { BaseParamsForm, FollowExits, StrategyEditor } from "@/components/StrategyEditor";
import { confirmDialog } from "@/components/ConfirmDialog";
import { BestSessions } from "@/components/BestSessions";

function Rule({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><span className="text-zinc-500">{label}: </span>{children}</div>;
}

function BuiltinSettings({ b, nsrTable, mmxmPeers, onDone }: { b: any; nsrTable: any; mmxmPeers: any; onDone: () => void }) {
  const [params, setParams] = useState<any>(() => structuredClone(b.params));
  const [follow, setFollow] = useState<boolean>(!!b.follow_exits);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function run(f: () => Promise<any>) {
    setBusy(true); setErr(null);
    try { await f(); onDone(); } catch (e) { setErr(String(e)); } finally { setBusy(false); }
  }
  return (
    <div className="space-y-3 rounded border border-sky-900 p-3 text-sm">
      <p className="text-xs text-zinc-400">Changes apply to this built-in from the next hourly scan and to new backtests. Your strategies made with Duplicate are not changed.</p>
      <BaseParamsForm base={b.key} params={params} defaults={b.default_params} nsrTable={nsrTable} mmxmPeers={mmxmPeers} set={setParams} />
      <FollowExits on={follow} set={setFollow} />
      {err && <Banner tone="red">{err}</Banner>}
      <div className="flex flex-wrap gap-2">
        <button type="button" className="primary" disabled={busy} onClick={() => run(() => send("PUT", `/api/strategies/builtin/${b.key}/settings`, { params, follow_exits: follow }))}>Save settings</button>
        <button type="button" className="secondary" disabled={busy} onClick={() => { setParams(structuredClone(b.default_params)); setFollow(false); }}>Back to defaults (unsaved)</button>
        {b.edited && <button type="button" className="secondary" disabled={busy} onClick={async () => { if (await confirmDialog({ title: `Reset ${b.name}?`, message: "Its settings go back to the defaults. Your changes are lost.", confirmLabel: "Reset to defaults", danger: true })) run(() => send("DELETE", `/api/strategies/builtin/${b.key}/settings`)); }}>Reset to defaults</button>}
        <button type="button" className="secondary" onClick={onDone}>Cancel</button>
      </div>
    </div>
  );
}

function changes(b: any): string[] {
  const out: string[] = [];
  for (const [k, v] of Object.entries(b.params ?? {})) {
    if (JSON.stringify(v) === JSON.stringify(b.default_params?.[k])) continue;
    if (k === "pair_table") out.push(`per-pair table: ${Object.keys(v as any).join(", ")} edited`);
    else out.push(`${k.replaceAll("_", " ")} ${Array.isArray(v) ? v.join("/") : v === "" ? "(empty)" : String(v)}`);
  }
  if (b.follow_exits) out.push("auto-trading follows this strategy's exits");
  return out;
}

function describe(c: any): string {
  const rel = (x: string) => (x === "with" ? "with the trade" : x === "against" ? "against the trade" : x);
  const side = c.side ? ` (${c.side}s only)` : "";
  switch (c.type) {
    case "trend": return `${c.tf} structure ${rel(c.is)}${side}`;
    case "ema_stack": return `${c.tf} EMA stack ${rel(c.is)}${side}`;
    case "indicator": return `${c.tf} ${c.name.toUpperCase()} ${c.op} ${c.value}${side}`;
    case "price_vs_ema": return `${c.tf} close ${c.is === "with" ? "on the trade side of" : c.is === "against" ? "on the other side of" : c.is} EMA${c.ema}${side}`;
    case "event": return `${c.tf} ${c.kind} ${rel(c.is)} in the last ${c.within_bars} candles${side}`;
    case "in_zone": return `Price inside a ${c.tf} ${c.zone === "any" ? "order block or FVG" : c.zone.replace("_", " ")} ${rel(c.is)}${side}`;
    case "impulse": return `${c.tf} candle of ${c.min_atr}x ATR ${rel(c.is)} in the last ${c.within_bars} candles${side}`;
    case "session": return `Session: ${c.in.join(", ")}${side}`;
    default: return JSON.stringify(c);
  }
}

export default function Strategies() {
  const { data, loading, error, reload } = useApi<any>("/api/strategies", 60_000);
  const token = useToken();
  const [editing, setEditing] = useState<{ def: any; id?: number; enabled?: boolean } | null>(null);
  const [tuning, setTuning] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  async function act(f: () => Promise<any>) {
    setMsg(null);
    try { await f(); reload(); } catch (e) { setMsg(String(e)); }
  }

  return (
    <div className="space-y-4">
      <State loading={loading} error={error} />
      {!token && <Banner>Set your API token on the Settings page to add, edit or switch strategies on and off.</Banner>}
      {msg && <Banner tone="red">{msg}</Banner>}
      {data && (
        <>
          <Card title="Your strategies" right={!editing && <button className="primary" onClick={() => setEditing({ def: data.example })}>New strategy</button>}>
            {editing && (
              <div className="mb-4 rounded border border-sky-900 p-3">
                <StrategyEditor key={editing.id ?? "new"} initial={editing.def} id={editing.id} enabled={editing.enabled ?? true} builtins={data.builtin} nsrTable={data.nsr_table} mmxmPeers={data.mmxm_peers} onDone={() => { setEditing(null); reload(); }} />
              </div>
            )}
            {!data.custom.length && !editing && <p className="text-sm text-zinc-500">No strategies of your own yet. Click New strategy: it opens with an example you can change.</p>}
            <div className="space-y-3">
              {data.custom.map((c: any) => {
                const d = c.definition;
                return (
                  <div key={c.id} className="rounded border border-zinc-800 p-3 text-sm">
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                      <span className="font-medium">{c.name}</span>
                      {c.enabled ? <Pill tone="green">on</Pill> : <Pill>off</Pill>}
                      {!c.valid && <Pill tone="red">invalid</Pill>}
                      <span className="ml-auto flex gap-2">
                        <button className="secondary" onClick={() => act(() => send("PUT", `/api/strategies/custom/${c.id}/enabled`, { enabled: !c.enabled }))}>{c.enabled ? "Turn off" : "Turn on"}</button>
                        <button className="secondary" onClick={() => setEditing({ def: d, id: c.id, enabled: c.enabled })}>Edit</button>
                        <Link className="secondary rounded border border-zinc-700 px-3 py-1.5 hover:bg-zinc-800" href={`/backtests?custom=${c.id}`}>Backtest</Link>
                        <button className="danger" onClick={async () => { if (await confirmDialog({ title: `Delete ${c.name}?`, message: "This removes the strategy. This cannot be undone.", confirmLabel: "Delete", danger: true })) act(() => send("DELETE", `/api/strategies/custom/${c.id}`)); }}>Delete</button>
                      </span>
                    </div>
                    {d.description && <p className="mb-2 text-zinc-400">{d.description}</p>}
                    {d.base && <p className="mb-2 text-sky-300">Copy of the built-in {data.builtin.find((b: any) => b.key === d.base)?.name ?? d.base}: {Object.entries(d.base_params ?? {}).map(([k, v]) => `${k.replaceAll("_", " ")} ${Array.isArray(v) ? v.join("/") : v}`).join(", ")}</p>}
                    <div className="grid gap-1 md:grid-cols-2">
                      <Rule label="Instruments">{d.symbols?.length ? d.symbols.join(", ") : "all"}</Rule>
                      <Rule label="Direction">{({ with_bias: "with the higher-timeframe bias", both: "buys and sells", buy: "buys only", sell: "sells only" } as any)[d.direction]}</Rule>
                      {d.entry && <Rule label="Entry">{d.entry.type === "market" ? "at market" : d.entry.type === "zone" ? `limit at a ${d.entry.tf ?? d.entry_timeframe} ${d.entry.zone === "any" ? "order block / FVG" : d.entry.zone}` : `limit on a ${Math.round(d.entry.fraction * 100)}% retrace of a ${d.entry.min_atr}x ATR candle`} ({d.entry_timeframe})</Rule>}
                      {d.stop && <Rule label="Stop">{({ swing: "beyond the last swing", atr: `${d.stop.multiple}x ATR`, zone: "beyond the entry zone", impulse: "beyond the impulse candle" } as any)[d.stop.type]}</Rule>}
                      <Rule label="Targets">{d.targets?.type === "r_multiples" ? d.targets.values.map((v: number) => `${v}R`).join(" / ") + ` (minimum 1:${d.targets.values[0]})`
                        : d.targets?.type === "fixed_rr" ? `one take-profit at 1:${d.targets.rr} (also the minimum R:R)`
                        : d.targets?.type === "pips_or_level" ? `${d.targets.pips} pips or the first major level at 1:${d.targets.min_rr ?? 1.5}+, whichever first`
                        : d.base ? "as the built-in sets them" : "next real levels"}</Rule>
                      <Rule label="Expires">{d.expiry_hours} h</Rule>
                      <Rule label="Pip offsets">{d.offsets && (d.offsets.entry_pips || d.offsets.stop_pips || d.offsets.tp_pips)
                        ? `entry ${d.offsets.entry_pips}, stop ${d.offsets.stop_pips}, take-profit ${d.offsets.tp_pips}` : "none"}</Rule>
                      <Rule label="Sessions">{d.best_sessions_only ? "only each instrument's best sessions" : "any (unless a condition limits them)"}</Rule>
                    </div>
                    <ul className="mt-2 list-disc pl-5 text-zinc-300">{d.conditions.map((x: any, i: number) => <li key={i}>{describe(x)}</li>)}</ul>
                    {c.notes.map((n: string) => <p key={n} className="mt-1 text-xs text-amber-400">{n}</p>)}
                  </div>
                );
              })}
            </div>
          </Card>

          <Card title="Built-in strategies">
            <div className="grid gap-3 lg:grid-cols-3">
              {data.builtin.map((b: any) => (
                <div key={b.key} className={`space-y-2 rounded border border-zinc-800 p-3 text-sm ${tuning === b.key ? "lg:col-span-3" : ""}`}>
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{b.name}</span>{b.enabled ? <Pill tone="green">on</Pill> : <Pill>off</Pill>}
                    {b.edited && <Pill tone="amber">edited</Pill>}
                    <span className="ml-auto flex gap-2">
                      <button className="secondary !py-0.5" title="Change this built-in's settings in place"
                        onClick={() => setTuning(tuning === b.key ? null : b.key)}>Settings</button>
                      <button className="secondary !py-0.5" title="Save an editable copy under Your strategies (it starts switched off)"
                        onClick={() => act(async () => { const c = await post(`/api/strategies/duplicate/${b.key}`, {}); setEditing({ def: c.definition, id: c.id, enabled: c.enabled }); })}>Duplicate</button>
                      <button className="secondary !py-0.5" onClick={() => act(() => send("PUT", `/api/strategies/builtin/${b.key}`, { enabled: !b.enabled }))}>{b.enabled ? "Turn off" : "Turn on"}</button>
                    </span>
                  </div>
                  {tuning === b.key && <BuiltinSettings b={b} nsrTable={data.nsr_table} mmxmPeers={data.mmxm_peers} onDone={() => { setTuning(null); reload(); }} />}
                  {b.edited && tuning !== b.key && <p className="text-amber-300">Your settings: {changes(b).join(", ")}</p>}
                  <p className="text-zinc-400">{b.summary}</p>
                  <Rule label="Timeframe">{b.timeframe}</Rule>
                  <div><span className="text-zinc-500">Requires:</span><ul className="list-disc pl-5">{b.requires.map((r: string) => <li key={r}>{r}</li>)}</ul></div>
                  <Rule label="Entry">{b.entry}</Rule>
                  <Rule label="Stop">{b.stop}</Rule>
                  <Rule label="Targets">{b.targets}</Rule>
                  <Rule label="Confirmation">{b.confirmation}</Rule>
                  <Rule label="Invalidation">{b.invalidation}</Rule>
                  {b.evidence && <Rule label="Evidence">{b.evidence}</Rule>}
                  <Rule label="Expiry">{b.expiry}</Rule>
                </div>
              ))}
            </div>
          </Card>

          <BestSessions />

          <div className="grid gap-4 lg:grid-cols-2">
            <Card title="How every setup is scored (100 points)">
              <Table head={["Part", "Points", "How"]}>
                {data.engine.scoring.map((s: any) => <tr key={s.part}><td>{s.part}</td><td>{s.points}</td><td className="!whitespace-normal">{s.how}</td></tr>)}
              </Table>
              <p className="mt-2 text-sm text-zinc-400">{data.engine.classes}</p>
              <p className="mt-1 text-sm text-zinc-400">{data.engine.publishing}</p>
            </Card>
            <Card title="Rules that apply to every strategy">
              <p className="mb-2 text-sm text-zinc-300">{data.engine.bias}</p>
              <ul className="list-disc space-y-1 pl-5 text-sm text-zinc-300">{data.engine.gates.map((g: string) => <li key={g}>{g}</li>)}</ul>
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
