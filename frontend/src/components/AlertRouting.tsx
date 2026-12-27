"use client";
import { useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { send } from "@/lib/api";
import { Card } from "./ui";

type Rule = { name: string; symbols: string[]; categories?: string[]; strategies: string[]; sessions: string[]; min_score: number };
const CAT_LABEL: Record<string, string> = { major: "Majors", minor: "Minors (crosses)", exotic: "Exotics", metal: "Metals", commodity: "Commodities", index: "Indices", crypto: "Crypto (spot)", binance_futures: "Binance futures", gate_futures: "Gate.io futures" };
const BIG = 40;   // groups larger than this get a search box instead of one checkbox per coin
const EMPTY: Rule = { name: "", symbols: [], categories: [], strategies: [], sessions: [], min_score: 75 };

function flip(list: string[], v: string, on: boolean) {
  return on ? Array.from(new Set([...list, v])) : list.filter((x) => x !== v);
}

function Checks({ all, value, onChange, label = (v: string) => v }: { all: string[]; value: string[]; onChange: (v: string[]) => void; label?: (v: string) => string }) {
  return (
    <div className="flex flex-wrap gap-x-3 gap-y-1">
      {all.map((v) => (
        <label key={v} className="flex items-center gap-1"><input type="checkbox" checked={value.includes(v)} onChange={(e) => onChange(flip(value, v, e.target.checked))} />{label(v)}</label>
      ))}
    </div>
  );
}

function BigGroup({ syms, r, set }: { syms: string[]; r: Rule; set: (r: Rule) => void }) {
  const [q, setQ] = useState("");
  const chosen = syms.filter((s) => r.symbols.includes(s));
  const hits = q ? syms.filter((s) => s.includes(q.toUpperCase()) && !r.symbols.includes(s)).slice(0, 30) : [];
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <input placeholder={`Find a coin (${syms.length} scanned)`} value={q} onChange={(e) => setQ(e.target.value)} className="w-48 text-xs" />
      {chosen.map((s) => (
        <label key={s} className="flex items-center gap-1 text-xs"><input type="checkbox" checked onChange={() => set({ ...r, symbols: flip(r.symbols, s, false) })} />{s}</label>
      ))}
      {hits.map((s) => (
        <label key={s} className="flex items-center gap-1 text-xs text-zinc-400"><input type="checkbox" checked={false} onChange={() => { set({ ...r, symbols: flip(r.symbols, s, true) }); setQ(""); }} />{s}</label>
      ))}
    </div>
  );
}

function RuleEditor({ r, opts, set, remove }: { r: Rule; opts: any; set: (r: Rule) => void; remove: () => void }) {
  const cats: Record<string, string[]> = opts.instruments;
  const rc = r.categories ?? [];
  return (
    <div className="space-y-2 rounded border border-zinc-800 p-3 text-sm">
      <div className="flex items-center gap-2">
        <input placeholder="Rule name (optional), e.g. London majors" value={r.name} onChange={(e) => set({ ...r, name: e.target.value })} className="w-80" />
        <span className="text-zinc-400">min score</span>
        <input type="number" className="w-20" value={r.min_score} onChange={(e) => set({ ...r, min_score: Number(e.target.value) })} />
        <button type="button" className="secondary ml-auto" onClick={remove}>Remove</button>
      </div>
      <div>
        <div className="font-medium">Pairs <span className="font-normal text-zinc-500">({r.symbols.length || rc.length ? `${rc.length ? `${rc.length} whole group(s)` : ""}${rc.length && r.symbols.length ? " + " : ""}${r.symbols.length ? `${r.symbols.length} chosen` : ""}` : "none ticked = any pair"})</span></div>
        {Object.entries(cats).map(([cat, syms]) => {
          // Ticking a group covers the whole group, including coins the futures scanner adds later.
          const allOn = rc.includes(cat);
          return (
            <div key={cat} className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1">
              <label className="flex w-40 items-center gap-1 text-zinc-300"><input type="checkbox" checked={allOn}
                onChange={(e) => set({ ...r, categories: flip(rc, cat, e.target.checked), symbols: r.symbols.filter((s) => !syms.includes(s)) })} />{CAT_LABEL[cat] ?? cat}</label>
              {allOn ? <span className="text-xs text-zinc-500">all</span> : syms.length > BIG ? <BigGroup syms={syms} r={r} set={set} /> : syms.map((s) => (
                <label key={s} className="flex items-center gap-1 text-xs"><input type="checkbox" checked={r.symbols.includes(s)} onChange={(e) => set({ ...r, symbols: flip(r.symbols, s, e.target.checked) })} />{s}</label>
              ))}
            </div>
          );
        })}
      </div>
      <div>
        <div className="font-medium">Strategies <span className="font-normal text-zinc-500">(none ticked = any)</span></div>
        <Checks all={opts.strategies} value={r.strategies} onChange={(v) => set({ ...r, strategies: v })} />
      </div>
      <div>
        <div className="font-medium">Sessions <span className="font-normal text-zinc-500">(none ticked = any time)</span></div>
        <Checks all={[...opts.sessions, "best"]} value={r.sessions} onChange={(v) => set({ ...r, sessions: v })}
          label={(v) => (v === "best" ? "The pair's best sessions" : v)} />
      </div>
    </div>
  );
}

/** Choose which signals are pushed to Telegram: every one, or only those matching pair + strategy + session rules. */
export function AlertRouting() {
  const { data, reload } = useApi<any>("/api/alert-rules");
  const { data: opts } = useApi<any>("/api/alert-rules/options");
  const token = useToken();
  const [draft, setDraft] = useState<any>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const d = draft ?? data;
  if (!d || !opts) return null;
  const rules: Rule[] = d.rules;
  const setRules = (rs: Rule[]) => setDraft({ ...d, rules: rs });
  async function save() {
    try { await send("PUT", "/api/alert-rules", d); setDraft(null); reload(); setMsg({ ok: true, text: "Saved. Applies to the next alert." }); }
    catch (e) { setMsg({ ok: false, text: String(e) }); }
  }
  return (
    <Card title="Alert routing">
      <p className="mb-2 text-sm text-zinc-400">Choose which signals are sent to Telegram. Every signal still appears in the app, and auto-trading is not affected. Follow-up alerts (entry, TPs, stop) go only for signals whose first alert was sent.</p>
      <div className="mb-3 flex gap-4 text-sm">
        <label className="flex items-center gap-2"><input type="radio" checked={d.mode === "all"} onChange={() => setDraft({ ...d, mode: "all" })} />Send every signal</label>
        <label className="flex items-center gap-2"><input type="radio" checked={d.mode === "rules"} onChange={() => setDraft({ ...d, mode: "rules" })} />Send only signals that match a rule below</label>
      </div>
      {d.mode === "rules" && (
        <div className="space-y-3">
          {!rules.length && <p className="text-sm text-amber-300">No rules yet: nothing will be sent to Telegram until you add one.</p>}
          {rules.map((r, i) => (
            <RuleEditor key={i} r={r} opts={opts} set={(nr) => setRules(rules.map((x, j) => (j === i ? nr : x)))} remove={() => setRules(rules.filter((_, j) => j !== i))} />
          ))}
          <button type="button" className="secondary" onClick={() => setRules([...rules, { ...EMPTY }])}>Add rule</button>
          <p className="text-xs text-zinc-500">A signal is sent if any rule matches. Within a rule, the pair, the strategy, the session and the minimum score must all fit.</p>
        </div>
      )}
      <div className="mt-3 flex items-center gap-3">
        <button className="primary" disabled={!token} onClick={save}>Save alert routing</button>
        {!token && <span className="text-xs text-zinc-500">Save your API token above first.</span>}
        {msg && <span className={`text-xs ${msg.ok ? "text-emerald-400" : "text-rose-400"}`}>{msg.text}</span>}
      </div>
    </Card>
  );
}
