"use client";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Fragment, useState } from "react";
import { useApi } from "@/lib/useApi";
import { CATEGORY_LABEL, dirClass, pct, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Stat, Table } from "@/components/ui";
import { TradeWhy, signed } from "@/components/TradeWhy";

type S = { trades: number; win_rate: number; avg_r: number; total_r: number };
type Idea = { key: string; title: string; action: string; link: string | null; kind: string; evidence: string; backtestable: boolean; before: S; after: S; removed: S | null };
type Cause = { key: string; label: string; detail: string; trades: number; share: number; total_r: number };

const tone = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");

function Change({ before, after }: { before: S; after: S }) {
  const row = (label: string, a: string, b: string, up: number) => (
    <div>
      <dt className="text-xs text-zinc-500">{label}</dt>
      <dd className="tabular-nums"><span className="text-zinc-400">{a}</span> <span className="text-zinc-600">to</span> <span className={`font-semibold ${tone(up)}`}>{b}</span></dd>
    </div>
  );
  return (
    <dl className="flex flex-wrap gap-x-8 gap-y-2 text-sm">
      {row("Win rate", pct(before.win_rate), pct(after.win_rate), after.win_rate - before.win_rate)}
      {row("Average per trade", `${signed(before.avg_r)}R`, `${signed(after.avg_r)}R`, after.avg_r - before.avg_r)}
      {row("Total", `${signed(before.total_r, 1)}R`, `${signed(after.total_r, 1)}R`, after.total_r - before.total_r)}
      {row("Trades", String(before.trades), String(after.trades), 0)}
    </dl>
  );
}

function IdeaRow({ i, avoid }: { i: Idea; avoid?: boolean }) {
  return (
    <li className="space-y-2 border-b border-zinc-800/70 py-4 first:pt-0 last:border-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="font-semibold text-zinc-100">{i.title}</h3>
        {!avoid && <Pill tone={i.evidence === "strong" ? "green" : "amber"}>{i.evidence === "strong" ? "Strong evidence" : i.backtestable ? "Early sign, backtest first" : "Early sign"}</Pill>}
      </div>
      <Change before={i.before} after={i.after} />
      {!avoid && i.removed && <p className="text-sm text-zinc-400">The {i.removed.trades} trades this skips won {pct(i.removed.win_rate, 0)} and averaged {signed(i.removed.avg_r)}R.</p>}
      {!avoid && <p className="text-sm text-zinc-400">{i.action} {i.link && <Link className="link" href={i.link}>Open the page</Link>}</p>}
    </li>
  );
}

function Causes({ title, rows, empty }: { title: string; rows: Cause[]; empty: string }) {
  return (
    <Card title={title}>
      {!rows.length ? <p className="text-sm text-zinc-500">{empty}</p> : (
        <ul className="space-y-4">
          {rows.map((c) => (
            <li key={c.key} className="text-sm">
              <div className="flex flex-wrap justify-between gap-x-4">
                <span className="font-medium text-zinc-100">{c.label}</span>
                <span className="tabular-nums text-zinc-400">{c.trades} ({pct(c.share, 0)}) · <span className={tone(c.total_r)}>{signed(c.total_r, 1)}R</span></span>
              </div>
              <div className="my-1.5 h-1.5 rounded-full bg-zinc-800"><div className={`h-full rounded-full ${c.total_r < 0 ? "bg-rose-500" : "bg-emerald-500"}`} style={{ width: `${c.share * 100}%` }} /></div>
              <p className="text-zinc-400">{c.detail}</p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

const EMPTY = { strategy: "", category: "", symbol: "", days: "0", account: "" };

export function InsightsView() {
  const params = useSearchParams();
  const runs = useApi<any[]>("/api/backtests");
  const [source, setSource] = useState(params.get("run") ? `backtest:${params.get("run")}` : params.get("source") ?? "signals");
  const [f, setF] = useState(EMPTY);
  const [show, setShow] = useState("lost");
  const [rows, setRows] = useState(25);
  const [open, setOpen] = useState<string | null>(null);
  const [kind, run] = source.split(":");

  const p = new URLSearchParams({ source: kind });
  if (run) p.set("run_id", run);
  if (f.strategy) p.set("strategy", f.strategy);
  if (f.category) p.set("category", f.category);
  if (f.symbol) p.set("symbol", f.symbol);
  if (f.days !== "0") p.set("days", f.days);
  if (kind === "auto" && f.account) p.set("account", f.account);
  const { data: d, loading, error } = useApi<any>(`/api/insights?${p}`);
  const s = d?.stats;
  const o = d?.options;
  const wf = d?.walk_forward;
  const trades = (d?.trades ?? []).filter((t: any) => show === "all" || t.outcome === show);
  const filtered = Object.entries(f).some(([k, v]) => v !== EMPTY[k as keyof typeof EMPTY]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select aria-label="Which trades" value={source} onChange={(e) => { setSource(e.target.value); setF(EMPTY); setOpen(null); }}>
          <option value="signals">Published signals</option>
          <option value="auto">Auto-trades</option>
          <option value="executed">Executed-trade journal</option>
          {run && !(runs.data ?? []).some((r) => String(r.id) === run) && <option value={source}>Backtest #{run}</option>}
          {(runs.data ?? []).filter((r) => r.status === "ok").map((r) => (
            <option key={r.id} value={`backtest:${r.id}`}>Backtest #{r.id}: {(r.config.symbols ?? []).slice(0, 3).join(", ")}{r.config.symbols?.length > 3 ? ` +${r.config.symbols.length - 3}` : ""}</option>
          ))}
        </select>
        <select aria-label="Strategy" value={f.strategy} onChange={(e) => setF({ ...f, strategy: e.target.value })}>
          <option value="">All strategies</option>{(o?.strategies ?? []).map((x: string) => <option key={x}>{x}</option>)}
        </select>
        <select aria-label="Category" value={f.category} onChange={(e) => setF({ ...f, category: e.target.value, symbol: "" })}>
          <option value="">All categories</option>{(o?.categories ?? []).map((x: string) => <option key={x} value={x}>{CATEGORY_LABEL[x] ?? x}</option>)}
        </select>
        <select aria-label="Pair" value={f.symbol} onChange={(e) => setF({ ...f, symbol: e.target.value })}>
          <option value="">All pairs</option>
          {(o?.symbols ?? []).filter((x: string) => !f.category || o.symbol_category[x] === f.category).map((x: string) => <option key={x}>{x}</option>)}
        </select>
        {kind === "auto" && (
          <select aria-label="Account" value={f.account} onChange={(e) => setF({ ...f, account: e.target.value })}>
            <option value="">Demo and live</option><option value="demo">Demo only</option><option value="live">Live only</option>
          </select>
        )}
        {kind !== "backtest" && (
          <select aria-label="Period" value={f.days} onChange={(e) => setF({ ...f, days: e.target.value })}>
            {[["0", "All time"], ["7", "Last 7 days"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last year"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        )}
        {filtered && <button className="secondary" onClick={() => setF(EMPTY)}>Clear filters</button>}
      </div>
      <State loading={loading && !d} error={error} />
      {d && !error && (
        <>
          <p className="text-sm text-zinc-400">{d.note} 1R is the amount risked on a trade.</p>
          {!d.total ? <Card><p className="text-sm text-zinc-400">{filtered ? "No closed trades match these filters." : "No closed trades here yet. Choose a backtest above to see its trades explained."}</p></Card> : (
            <>
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
                <Stat label="Closed trades" value={d.total} />
                <Stat label="Win rate" value={pct(s.win_rate)} />
                <Stat label="Win rate to break even" value={pct(s.break_even_win_rate)} />
                <Stat label="Average per trade" value={`${signed(s.avg_r)}R`} tone={tone(s.avg_r)} />
                <Stat label="Average win / loss" value={`${signed(s.avg_win_r)}R / ${signed(s.avg_loss_r)}R`} />
              </div>

              <Card title="What would have improved the results">
                {d.needed > 0 ? (
                  <p className="text-sm text-zinc-400">Suggestions start at {d.min_trades} closed trades, and there are {d.total}. With fewer, luck decides which pairs or sessions look bad. A backtest gives enough trades sooner.</p>
                ) : !d.suggestions.length ? (
                  <p className="max-w-prose text-sm text-zinc-400">None of the {d.checked} changes checked (sessions, pairs, strategies, weekdays, minimum score, market conditions, exits) gave an improvement that held in both halves of the history and was larger than chance. Changing settings on this evidence would be a guess.</p>
                ) : (
                  <>
                    <ul>{d.suggestions.map((i: Idea) => <IdeaRow key={i.key} i={i} />)}</ul>
                    {d.combined && (
                      <div className="mt-4 space-y-2 border-t border-zinc-800 pt-4">
                        <h3 className="font-semibold text-zinc-100">Skipping all {d.combined.ideas} groups together</h3>
                        <Change before={d.combined.before} after={d.combined.after} />
                      </div>
                    )}
                    {wf && (
                      <div className="mt-4 space-y-2 border-t border-zinc-800 pt-4 text-sm">
                        <h3 className="font-semibold text-zinc-100">Would it have worked on trades it had not seen?</h3>
                        {wf.chosen.length ? (
                          <>
                            <p className="text-zinc-400">Choosing only from the first 60% of trades gives: {wf.chosen.join("; ")}. Applied to the later 40%:</p>
                            {wf.after.trades ? <Change before={wf.before} after={wf.after} /> : <p className="text-zinc-400">No later trades would be left.</p>}
                          </>
                        ) : <p className="text-zinc-400">Not shown yet: the first 60% of trades on their own did not point to any of these groups.</p>}
                      </div>
                    )}
                    <p className="mt-4 max-w-prose text-xs text-zinc-500">{d.checked} changes were checked on past trades. The before and after figures come from the same trades used to find them, so expect less in future. Nothing is changed for you: apply one, backtest it, then decide.</p>
                  </>
                )}
              </Card>

              {d.avoid.length > 0 && (
                <Card title="Raises the win rate but makes less money">
                  <ul>{d.avoid.map((i: Idea) => <IdeaRow key={i.key} i={i} avoid />)}</ul>
                </Card>
              )}

              <div className="grid gap-4 lg:grid-cols-2">
                <div className="space-y-4">
                  <Causes title={`Why trades lost (${s.losses})`} rows={d.losses} empty="No losing trades." />
                  {d.gave_back && <Banner>{d.gave_back.trades} losing trades were at least 1R in profit first. A break-even stop at +1R would have saved at most {d.gave_back.r}R. It would also have closed some winners early, which these records cannot show, so backtest it.</Banner>}
                </div>
                <Causes title={`Why trades won (${s.wins})`} rows={d.wins} empty="No winning trades." />
              </div>

              <Card title="Each trade explained" right={
                <select aria-label="Which results" value={show} onChange={(e) => setShow(e.target.value)}>
                  <option value="lost">Lost</option><option value="won">Won</option><option value="all">All</option>
                </select>}>
                {!trades.length ? <p className="text-sm text-zinc-500">None in this list.</p> : (
                  <Table head={["Opened", "Pair", "Side", "Strategy", "Result", "Why", ""]}>
                    {trades.slice(0, rows).map((t: any) => {
                      const k = String(t.id);
                      return (
                        <Fragment key={k}>
                          <tr className="cursor-pointer" onClick={() => setOpen(open === k ? null : k)}>
                            <td>{wat(t.opened)}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td><td>{t.strategy}</td>
                            <td className={tone(t.r)}>{signed(t.r)}R</td><td>{t.headline}</td>
                            <td><button type="button" aria-expanded={open === k} className="text-zinc-300 underline underline-offset-4 hover:text-brand">{open === k ? "Hide" : "Explain"}</button></td>
                          </tr>
                          {open === k && (
                            <tr><td colSpan={7} className="!whitespace-normal bg-zinc-900/60">
                              <TradeWhy why={t} />
                              {t.signal_id && <Link className="link mt-3 inline-block" href={`/signals/${t.signal_id}`}>Open signal #{t.signal_id}</Link>}
                            </td></tr>
                          )}
                        </Fragment>
                      );
                    })}
                  </Table>
                )}
                {trades.length > rows && <button className="secondary mt-3" onClick={() => setRows(rows + 50)}>Show more ({trades.length - rows} left)</button>}
                {d.total > d.trades.length && <p className="mt-2 text-xs text-zinc-500">From the latest {d.trades.length} of {d.total} trades. Everything above covers all {d.total}.</p>}
              </Card>
            </>
          )}
        </>
      )}
    </div>
  );
}
