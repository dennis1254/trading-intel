"use client";
import Link from "next/link";
import { useState, type ReactNode } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { pct, post, send, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Stat, Table } from "@/components/ui";
import { signed } from "@/components/TradeWhy";

type Action = "skip" | "half" | "lift";
type Group = { strategy: string; name: string; trait: string; value: string; trades: number; days: number; win_rate: number; avg_r: number; p_loss: number; p_gain: number; manual?: { trades: number; avg_r: number } | null };
type Rule = { id: number; active: Action | null; proposed: Action | null; dismissed: Action | null; decided_at: string | null; stats: Group; text: Record<string, string> };

const CONDITIONS = ["trending", "ranging", "high volatility"];
const CONDITION_LABEL: Record<string, string> = { trending: "Trending", ranging: "Ranging", "high volatility": "High volatility" };
const tone = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");
const day = (iso: string) => wat(iso).split(",")[0];

const EFFECT: Record<Action, string> = {
  skip: "Auto-trading will not place these trades. The signals still appear and are still tracked.",
  half: "Auto-trading will risk half your usual amount on these trades. If half is under your broker's smallest lot, the trade is refused.",
  lift: "Auto-trading will place these trades at your usual size again.",
};

function Record({ s }: { s: Group }) {
  return (
    <p className="text-sm text-zinc-400">
      {s.manual && <>Your own {s.manual.trades} trades there averaged <span className={tone(s.manual.avg_r)}>{signed(s.manual.avg_r)}R</span>. The platform&apos;s: </>}{s.trades} trades on {s.days} days: {pct(s.win_rate, 0)} won, <span className={tone(s.avg_r)}>{signed(s.avg_r)}R</span> on average after costs, recent trades counting more.
    </p>
  );
}

function RuleList({ rules, children }: { rules: Rule[]; children: (r: Rule) => ReactNode }) {
  return <ul>{rules.map((r) => <li key={r.id} className="space-y-2 border-b border-zinc-800/70 py-4 first:pt-0 last:border-0 last:pb-0">{children(r)}</li>)}</ul>;
}

function Cell({ g, min }: { g?: Group; min: number }) {
  if (!g) return <td className="text-zinc-600">No trades</td>;
  const enough = g.trades >= min;
  return (
    <td>
      <span className={enough ? tone(g.avg_r) : "text-zinc-400"}>{signed(g.avg_r)}R</span> <span className="text-xs text-zinc-500">{g.trades} trades</span>
      {enough && g.p_gain <= 0.05 && <span className="ml-2"><Pill tone="green">Works here</Pill></span>}
      {enough && g.p_loss <= 0.05 && <span className="ml-2"><Pill tone="red">Loses here</Pill></span>}
    </td>
  );
}

function Replay() {
  const { data: d, loading, error } = useApi<any>("/api/adaptive/replay");
  return (
    <Card title="Would adapting have helped?">
      <State loading={loading} error={error} />
      {d && (d.needed > 0 ? (
        <p className="text-sm text-zinc-400">This check starts at 60 closed trades, and there are {d.trades}. Learning from a backtest below gives enough sooner.</p>
      ) : (
        <div className="space-y-3 text-sm">
          <p className="max-w-prose text-zinc-400">The same {d.trades} trades from {day(d.from)} to {day(d.to)}, week by week, as if you had approved every suggestion. Each week uses only trades that had already closed.</p>
          <Table head={["", "Trades", "Won", "Average per trade", "Total", "Worst fall"]}>
            {[["Without adapting", d.before], ["With adapting", d.after]].map(([label, x]: any) => (
              <tr key={label}><td>{label}</td><td>{x.trades}</td><td>{pct(x.win_rate)}</td><td className={tone(x.avg_r)}>{signed(x.avg_r)}R</td><td className={tone(x.total_r)}>{signed(x.total_r, 1)}R</td><td>{x.worst_fall_r.toFixed(1)}R</td></tr>
            ))}
          </Table>
          <p className="max-w-prose text-zinc-300">{{
            none: "No suggestion would have come up in this period, so nothing would have changed.",
            helped: `It skipped ${d.skipped} trades and halved ${d.halved}. Those trades lost more than chance explains, so adapting helped on this history.`,
            hurt: `It skipped ${d.skipped} trades and halved ${d.halved}. Those trades went on to make money, so adapting would have cost you on this history.`,
            unclear: `It skipped ${d.skipped} trades and halved ${d.halved}. ${d.gain_r < 0 ? `The result was ${Math.abs(d.gain_r).toFixed(1)}R worse. That can be luck, but be careful with approving: on this history adapting did not help.` : `The result was ${d.gain_r.toFixed(1)}R better, which can be luck, so this does not yet show that adapting helps.`}`,
          }[d.verdict as string]}</p>
        </div>
      ))}
    </Card>
  );
}

export default function Learning() {
  const { data: d, loading, error, reload } = useApi<any>("/api/adaptive", 60_000);
  const token = useToken();
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [version, setVersion] = useState(0);      // bumped when what is learned from changes, to re-run the replay

  async function act(fn: () => Promise<any>, done: string, relearn = false) {
    setBusy(true);
    try { await fn(); setMsg({ ok: true, text: done }); if (relearn) setVersion((v) => v + 1); }
    catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
    finally { setBusy(false); reload(); }
  }
  const decide = (r: Rule, decision: string, action: Action | null, done: string) => act(() => post(`/api/adaptive/rules/${r.id}`, { decision, action }), done);
  const save = (body: object) => act(() => send("PUT", "/api/adaptive/settings", body), "Saved, and learned again from these trades.", true);

  if (!d) return <State loading={loading} error={error} />;
  const off = busy || !token;
  const total = d.sources.live + d.sources.backtest;
  const groups: Group[] = d.groups;
  const names = Array.from(new Map(groups.map((g) => [g.strategy, g.name])).entries());
  const find = (s: string, trait: string, value: string) => groups.find((g) => g.strategy === s && g.trait === trait && g.value === value);
  const sessions = Array.from(new Set(groups.filter((g) => g.trait === "session").map((g) => g.value))).sort();
  const markets = d.markets.conditions as Record<string, string[]>;

  return (
    <div className="space-y-4">
      <p className="max-w-prose text-sm text-zinc-400">The platform learns which strategies win and lose in each kind of market. It suggests changes to auto-trading here, and nothing changes until you approve. An approved change can only skip trades or halve their size, never raise your risk. 1R is the amount risked on a trade.</p>
      {!token && <Banner>Save your API token on the <Link className="link" href="/settings">Settings page</Link> to answer suggestions.</Banner>}
      {msg && <p role="status" className={`text-sm ${msg.ok ? "text-emerald-400" : "text-rose-400"}`}>{msg.text}</p>}
      <State loading={false} error={error} />

      <Card title={`Waiting for your approval (${d.suggested.length})`}>
        {!d.suggested.length ? (
          <p className="max-w-prose text-sm text-zinc-400">{total < d.min_trades
            ? `Nothing yet. A strategy needs at least ${d.min_trades} closed trades on ${d.min_days} different days in one kind of market, and there are ${total} closed trades in all. You can also learn from a backtest below.`
            : "Nothing to change. No strategy is losing clearly enough in any kind of market or session."}</p>
        ) : (
          <RuleList rules={d.suggested}>{(r) => (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="font-semibold text-zinc-100">{r.text.proposed}</h3>
                <div className="flex gap-2">
                  <button className="primary" disabled={off} onClick={() => decide(r, "approve", r.proposed, `Approved: ${r.text.proposed}. Auto-trading uses it from the next order.`)}>Approve</button>
                  <button className="secondary" disabled={off} onClick={() => decide(r, "dismiss", r.proposed, "Dismissed. It comes back only if there is much more evidence.")}>Dismiss</button>
                </div>
              </div>
              <Record s={r.stats} />
              <p className="text-sm text-zinc-400">{EFFECT[r.proposed!]}</p>
            </>
          )}</RuleList>
        )}
      </Card>

      <Replay key={version} />

      <Card title={`In force (${d.active.length})`}>
        {!d.active.length ? <p className="text-sm text-zinc-400">No learned changes are in force. Auto-trading follows your own settings.</p> : (
          <RuleList rules={d.active}>{(r) => (
            <>
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="font-semibold text-zinc-100">{r.text.active}</h3>
                <button className="secondary" disabled={off} onClick={() => decide(r, "remove", null, "Removed. Auto-trading trades these normally again.")}>Remove</button>
              </div>
              <Record s={r.stats} />
              {r.decided_at && <p className="text-xs text-zinc-500">Last answered {wat(r.decided_at)}</p>}
            </>
          )}</RuleList>
        )}
      </Card>

      <Card title="Markets right now">
        {!d.markets.as_of ? <p className="text-sm text-zinc-400">No scan yet.</p> : (
          <>
            <div className="grid gap-3 sm:grid-cols-3">
              {CONDITIONS.map((c) => <Stat key={c} label={CONDITION_LABEL[c]} value={markets[c].length} />)}
            </div>
            <dl className="mt-3 space-y-1 text-sm">
              {CONDITIONS.filter((c) => markets[c].length).map((c) => (
                <div key={c}><dt className="inline text-zinc-300">{CONDITION_LABEL[c]}: </dt><dd className="inline text-zinc-400">{markets[c].join(", ")}</dd></div>
              ))}
            </dl>
            <p className="mt-3 text-xs text-zinc-500">Open markets in the scan of {wat(d.markets.as_of)}. Trending means H1 ADX is 25 or more. High volatility means H1 ATR is over 1.8 times its usual level.</p>
          </>
        )}
      </Card>

      <Card title="What each strategy has earned in each kind of market">
        {!names.length ? <p className="text-sm text-zinc-400">No closed trades to learn from yet.</p> : (
          <div className="space-y-6">
            <Table head={["Strategy", "Every market", ...CONDITIONS.map((c) => CONDITION_LABEL[c])]}>
              {names.map(([s, name]) => <tr key={s}><td>{name}</td><Cell g={find(s, "all", "")} min={d.min_trades} />{CONDITIONS.map((c) => <Cell key={c} g={find(s, "condition", c)} min={d.min_trades} />)}</tr>)}
            </Table>
            <Table head={["Strategy", ...sessions]}>
              {names.map(([s, name]) => <tr key={s}><td>{name}</td>{sessions.map((v) => <Cell key={v} g={find(s, "session", v)} min={d.min_trades} />)}</tr>)}
            </Table>
            <p className="max-w-prose text-xs text-zinc-500">Average result per trade after costs, recent trades counting more. A label needs {d.min_trades} trades and a result that chance would rarely give. With this many boxes, one or two can still be luck.</p>
          </div>
        )}
      </Card>

      <Card title="What it learns from">
        <div className="space-y-4 text-sm">
          <p className="max-w-prose text-zinc-400">{d.sources.live} of your closed signals{d.sources.real > 0 && `, ${d.sources.real} of them with the real result of the auto-trade`}{d.sources.backtest > 0 && `, and ${d.sources.backtest} backtest trades`}. It learns again every hour while the worker is running.</p>
          {d.sources.note && <Banner>{d.sources.note}</Banner>}
          <label className="flex max-w-xl flex-col gap-1 text-zinc-300">Also learn from a backtest
            <select disabled={off} value={d.settings.backtest_run ?? ""} onChange={(e) => save({ backtest_run: e.target.value ? Number(e.target.value) : null })}>
              <option value="">Only my own signals</option>
              {d.settings.backtest_run && !d.backtests.some((b: any) => b.id === d.settings.backtest_run) && <option value={d.settings.backtest_run}>Backtest #{d.settings.backtest_run}</option>}
              {d.backtests.map((b: any) => <option key={b.id} value={b.id}>Backtest #{b.id}: {b.symbols.slice(0, 3).join(", ")}{b.symbols.length > 3 ? ` +${b.symbols.length - 3}` : ""}, {(b.start ?? "").slice(0, 10)} to {(b.end ?? "").slice(0, 10)}</option>)}
            </select>
            <span className="text-xs text-zinc-500">Choose one that used your current strategy settings and pairs. Older rules teach the wrong lesson.</span>
          </label>
          <label className="flex max-w-xl flex-col gap-1 text-zinc-300">How fast it adapts
            <select disabled={off} value={d.settings.half_life_days} onChange={(e) => save({ half_life_days: Number(e.target.value) })}>
              {![60, 180, 365].includes(d.settings.half_life_days) && <option value={d.settings.half_life_days}>A trade counts half after {d.settings.half_life_days} days</option>}
              <option value={60}>Fast: a trade counts half after 2 months</option>
              <option value={180}>Normal: half after 6 months</option>
              <option value={365}>Slow: half after a year</option>
            </select>
          </label>
        </div>
      </Card>

      {d.dismissed.length > 0 && (
        <Card title={`Turned down (${d.dismissed.length})`}>
          <RuleList rules={d.dismissed}>{(r) => (
            <div className="flex flex-wrap items-center justify-between gap-3">
              <span className="text-sm text-zinc-300">{r.text.dismissed}</span>
              <button className="secondary" disabled={off} onClick={() => decide(r, "reconsider", null, "It will be suggested again if the results still support it.")}>Reconsider</button>
            </div>
          )}</RuleList>
        </Card>
      )}
    </div>
  );
}
