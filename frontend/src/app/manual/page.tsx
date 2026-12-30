"use client";
import Link from "next/link";
import { Fragment, useState } from "react";
import { useApi, useToken } from "@/lib/useApi";
import { dirClass, pct, post, send, wat } from "@/lib/api";
import { Banner, Card, Pill, State, Stat, Table } from "@/components/ui";
import { TradeWhy, signed } from "@/components/TradeWhy";

type S = { trades: number; win_rate: number | null; avg_r: number | null; total_r: number };
type Rule = { id: number; proposed: string | null; active: string | null; text: Record<string, string>; stats: S & { days: number; manual?: S | null } };

const tone = (x: number | null | undefined) => (x == null ? "" : x > 0 ? "text-emerald-400" : x < 0 ? "text-rose-400" : "");
const price = (x: number | null | undefined) => (x == null ? "-" : String(Number(x.toPrecision(7))));
const R = ({ x }: { x: number | null | undefined }) => <span className={tone(x)}>{x == null ? "-" : `${signed(x)}R`}</span>;
const TREND: Record<string, string> = { with: "With the trend", against: "Against the trend", unclear: "No clear trend" };
const GROUPS = [["session", "Session"], ["condition", "Market condition"], ["symbol", "Pair"]] as const;

function SideCells({ s }: { s: S }) {
  return s.trades ? <><td>{s.trades}</td><td>{pct(s.win_rate, 0)}</td><td><R x={s.avg_r} /></td></> : <><td className="text-zinc-600">0</td><td>-</td><td>-</td></>;
}

function OpenTrades({ rows }: { rows: any[] }) {
  if (!rows.length) return <p className="text-sm text-zinc-400">You have no open trades of your own.</p>;
  return (
    <ul>
      {rows.map((t) => (
        <li key={t.id} className="space-y-2 border-b border-zinc-800/70 py-4 text-sm first:pt-0 last:border-0 last:pb-0">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="font-semibold text-zinc-100">{t.symbol} <span className={dirClass(t.direction)}>{t.direction}</span></span>
            <span className={`font-semibold ${tone(t.r)}`}>{t.r == null ? "" : `${signed(t.r)}R`}{t.stop_source === "assumed" && t.r != null ? " (estimated)" : ""}</span>
            <Pill>{t.account}</Pill>
            {t.trend && <Pill tone={t.trend === "with" ? "green" : t.trend === "against" ? "red" : "zinc"}>{TREND[t.trend]}</Pill>}
            {t.stale && <Pill tone="amber">Not updating: MT5 is on another account</Pill>}
          </div>
          <p className="text-zinc-400">{t.volume} lots at {price(t.entry)}, {t.stop ? `stop ${price(t.stop)}` : "no stop"}, {t.tp ? `target ${price(t.tp)}` : "no target"}. Opened {wat(t.opened)}.{t.setups.length > 0 && ` ${t.setups[0].name} saw a setup here too.`}</p>
          {!t.analysed ? <p className="text-zinc-500">Not analysed yet.</p> : t.advice.length ? (
            <ul className="list-disc space-y-0.5 pl-4 text-zinc-300">{t.advice.map((a: string) => <li key={a}>{a}</li>)}</ul>
          ) : <p className="text-zinc-400">Nothing stands out against it.</p>}
        </li>
      ))}
    </ul>
  );
}

function Compare({ d }: { d: any }) {
  const [by, setBy] = useState<(typeof GROUPS)[number][0]>("session");
  const c = d.compare, m = c.manual, a = c.auto, x = d.exits;
  const verdict: Record<string, string> = {
    few: "Too few trades on both sides to say who does better. It takes 20 trades each, on 10 different days.",
    even: "The difference is within what luck can produce, so neither is ahead yet.",
    manual: "You are doing better than auto-trading, by more than luck usually explains.",
    auto: "Auto-trading is doing better than you, by more than luck usually explains.",
  };
  return (
    <Card title="You and auto-trading">
      <div className="space-y-4">
        <p className="max-w-prose text-sm text-zinc-300">{verdict[c.verdict]}</p>
        <Table head={["", "Trades", "Won", "Average per trade", "Total", "Profit factor", "Worst fall"]}>
          {[["You", m], ["Auto-trading", a]].map(([label, s]: any) => (
            <tr key={label}><td>{label}</td><SideCells s={s} /><td><R x={s.trades ? s.total_r : null} /></td><td>{s.profit_factor ?? "-"}</td><td>{s.worst_fall_r == null ? "-" : `${s.worst_fall_r}R`}</td></tr>
          ))}
        </Table>
        {c.from && <p className="text-xs text-zinc-500">Counted from {wat(c.from)}, when both were trading. Results are in R after costs, so lot size does not matter.</p>}
        {x && (
          <p className="max-w-prose text-sm text-zinc-400">
            <span className="text-zinc-200">Your exits: </span>
            on {x.you.trades} of your entries you made <R x={x.you.avg_r} /> per trade. With auto-trading&apos;s exit settings the same entries average <R x={x.auto.avg_r} />.{" "}
            {{ few: "That is too few trades to judge.", even: "The gap can be luck.", you: "Your own exits are better.", auto: "Its exits are better than closing by hand." }[x.verdict as string]}
          </p>
        )}
        {d.agreement.length > 0 && (
          <Table head={["Your trades by platform signal", "Trades", "Won", "Average"]}>
            {d.agreement.map((g: any) => <tr key={g.value}><td>{g.value}</td><SideCells s={g} /></tr>)}
          </Table>
        )}
        <div className="flex flex-wrap gap-2">
          {GROUPS.map(([k, l]) => <button key={k} className={by === k ? "primary" : "secondary"} aria-pressed={by === k} onClick={() => setBy(k)}>{l}</button>)}
        </div>
        <Table head={[GROUPS.find(([k]) => k === by)![1], "Your trades", "Won", "Average", "Auto-trades", "Won", "Average"]}>
          {c.groups[by].map((g: any) => <tr key={g.value}><td className="capitalize">{g.value}</td><SideCells s={g.manual} /><SideCells s={g.auto} /></tr>)}
        </Table>
      </div>
    </Card>
  );
}

const NO_STRATEGY: Record<string, string> = {
  no_edge: "Your trades do not show an edge yet: the average is not far enough above zero to rule out luck. No strategy is made until they do.",
  exits_only: "You make money, but your entries held to a fixed stop and target do not. The edge is in how you manage trades, and entry rules would not capture that.",
  no_pattern: "You have an edge, but your entries have no pattern the strategy engine can describe, so no strategy is made.",
};

function Strategy({ d, act, off }: { d: any; act: (fn: () => Promise<any>, done?: string) => void; off: boolean }) {
  const s = d.strategy, now = s.now, b = s.backtest;
  if (!s.id) return (
    <Card title="A strategy from your trades">
      <p className="max-w-prose text-sm text-zinc-400">{!now ? "Checked every hour, once your trades have been read." : now.status === "few"
        ? `When your trades show an edge, a strategy is made from them for the pairs you trade. That needs 30 analysed trades on 10 different days, five days after they opened. There are ${now.trades}${now.days ? ` on ${now.days} days` : ""}.`
        : NO_STRATEGY[now.status] ?? "The strategy made from your trades was deleted. It comes back only with many more trades."}</p>
    </Card>
  );
  const m = s.made;
  return (
    <Card title={`A strategy from your trades: ${s.name}`} right={s.enabled ? <Pill tone="green">On</Pill> : <Pill>Off</Pill>}>
      <div className="space-y-3 text-sm">
        <p className="max-w-prose text-zinc-400">Your {m.record.trades} trades averaged <R x={m.record.avg_r} />, more than luck usually gives. This strategy looks for the same entries on {m.symbols.join(", ")} only.{m.left_out.length > 0 && ` ${m.left_out.join(", ")} was left out because you lose there.`}</p>
        {s.edited ? <p className="text-zinc-400">You have edited it since. The current rules are on the Strategies page.</p> : (
          <ul className="list-disc space-y-0.5 pl-4 text-zinc-300">
            {m.words.map((w: string) => <li key={w}>{w}</li>)}
            <li>{{ both: "Buys and sells", buy: "Buys only", sell: "Sells only" }[m.direction as string]}, stop {m.stop_atr}x H1 ATR, target {m.target}R</li>
          </ul>
        )}
        {b?.status === "ok" ? (
          <p className="max-w-prose text-zinc-300">
            <Link className="link" href={`/backtests/${b.id}`}>Backtest #{b.id}</Link>, last six months after costs: {b.trades ? <>{b.trades} trades, {pct(b.win_rate, 0)} won, <R x={b.avg_r} /> on average.{" "}
              {b.avg_r > 0 ? "It made money, though part of that period is the one it was made from." : "It lost money. The rules do not capture what you do, so leave it off."}</> : "no trades. Its setups score under the publishing minimum, so it would not trade."}
          </p>
        ) : b?.status === "running" ? <p className="text-zinc-400"><Link className="link" href={`/backtests/${b.id}`}>Backtest #{b.id}</Link> is running.</p>
          : <p className="max-w-prose text-zinc-400">{b ? "Its last backtest did not finish. " : ""}Backtest it before you decide. Rules copy the pattern in your entries, not your judgment.</p>}
        <div className="flex flex-wrap gap-2">
          {!s.enabled && b?.status === "ok" && <button className={b.avg_r > 0 ? "primary" : "secondary"} disabled={off} onClick={() => act(() => post("/api/manual/strategy/approve"))}>Approve and switch on</button>}
          {b?.status !== "running" && <button className={b?.status === "ok" ? "secondary" : "primary"} disabled={off} onClick={() => act(() => post("/api/manual/strategy/backtest"), "Backtest started.")}>{b?.status === "ok" ? "Backtest again" : "Backtest it"}</button>}
          <Link className="link self-center" href="/strategies">See or edit it</Link>
        </div>
        {!s.enabled && <p className="text-xs text-zinc-500">Approving publishes its signals and lets auto-trading take them, within your risk limits.</p>}
      </div>
    </Card>
  );
}

function Improve({ d, act, off }: { d: any; act: (fn: () => Promise<any>, done?: string) => void; off: boolean }) {
  const decide = (r: Rule, decision: string, action: string | null, done: string) => act(() => post(`/api/adaptive/rules/${r.id}`, { decision, action }), done);
  const evidence = (r: Rule) => (
    <p className="text-sm text-zinc-400">
      {r.stats.manual && <>Your {r.stats.manual.trades} trades there averaged <R x={r.stats.manual.avg_r} />. </>}
      The platform&apos;s own {r.stats.trades} averaged <R x={r.stats.avg_r} /> after costs.
    </p>
  );
  return (
    <Card title={`Changes to auto-trading from your trades (${d.suggested.length} waiting)`}>
      <ul className="[&>li]:space-y-2 [&>li]:border-b [&>li]:border-zinc-800/70 [&>li]:py-4 [&>li:first-child]:pt-0 [&>li:last-child]:border-0 [&>li:last-child]:pb-0">
        {d.suggested.map((r: Rule) => (
          <li key={r.id}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="font-semibold text-zinc-100">{r.text.proposed}</h3>
              <div className="flex gap-2">
                <button className="primary" disabled={off} onClick={() => decide(r, "approve", r.proposed, `Approved: ${r.text.proposed}.`)}>Approve</button>
                <button className="secondary" disabled={off} onClick={() => decide(r, "dismiss", r.proposed, "Dismissed.")}>Dismiss</button>
              </div>
            </div>
            {evidence(r)}
          </li>
        ))}
        {d.allow.map((a: any) => (
          <li key={a.trait + a.value}>
            <h3 className="font-semibold text-zinc-100">{a.text}</h3>
            <p className="text-sm text-zinc-400">You average <R x={a.manual.avg_r} /> over {a.manual.trades} trades and the platform&apos;s signals average <R x={a.signals.avg_r} /> over {a.signals.trades}, but your settings keep auto-trading out. <Link className="link" href="/trading">Change it under Auto-trading</Link></p>
          </li>
        ))}
        {d.active.map((r: Rule) => (
          <li key={r.id}>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h3 className="font-semibold text-zinc-100">{r.text.active} <Pill tone="green">In force</Pill></h3>
              <button className="secondary" disabled={off} onClick={() => decide(r, "remove", null, "Removed.")}>Remove</button>
            </div>
            {evidence(r)}
          </li>
        ))}
      </ul>
      {!d.suggested.length && !d.active.length && !d.allow.length && <p className="max-w-prose text-sm text-zinc-400">Nothing yet. A change appears here when your trades and the platform&apos;s own signals both lose in the same conditions, or both win where auto-trading is shut out.</p>}
      <p className="mt-4 max-w-prose text-xs text-zinc-500">Nothing changes until you approve. An approved change only skips trades or halves them.</p>
    </Card>
  );
}

export default function Manual() {
  const [f, setF] = useState({ days: "0", account: "" });
  const [open, setOpen] = useState<number | null>(null);
  const [rows, setRows] = useState(25);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const token = useToken();
  const p = new URLSearchParams({ days: f.days, ...(f.account && { account: f.account }) });
  const { data: d, loading, error, reload } = useApi<any>(`/api/manual?${p}`, 60_000);

  async function act(fn: () => Promise<any>, done?: string) {
    setBusy(true);
    try { const r = await fn(); setMsg({ ok: true, text: done ?? r.done }); }
    catch (e) { setMsg({ ok: false, text: e instanceof Error ? e.message : String(e) }); }
    finally { setBusy(false); reload(); }
  }
  if (!d) return <State loading={loading} error={error} />;
  const off = busy || !token, r = d.report, s = r.stats;
  const setting = (body: object, done: string) => act(() => send("PUT", "/api/manual/settings", body), done);

  return (
    <div className="space-y-4">
      <p className="max-w-prose text-sm text-zinc-400">Trades you open yourself in MT5, and those in your journal. The platform reads and analyses them, and never changes or closes them. 1R is the amount risked on a trade.</p>
      <State loading={false} error={error} />
      {!token && <Banner>Save your API token on the <Link className="link" href="/settings">Settings page</Link> to approve suggestions.</Banner>}
      {!d.settings.enabled ? <Banner>Reading your trades is switched off below.</Banner> : !d.sync.at ? <Banner>Your trades have not been read yet. The worker does it every minute while it is running.</Banner> : d.sync.error && <Banner>{d.sync.error}</Banner>}
      {msg && <p role="status" className={`text-sm ${msg.ok ? "text-emerald-400" : "text-rose-400"}`}>{msg.text}</p>}
      {d.waiting > 0 && <p className="text-sm text-zinc-400">{d.waiting} trades are still being analysed, about 6 a minute.</p>}

      <Card title={`Open now (${d.open.length})`}><OpenTrades rows={d.open} /></Card>

      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select aria-label="Period" value={f.days} onChange={(e) => setF({ ...f, days: e.target.value })}>
          {[["0", "All time"], ["30", "Last 30 days"], ["90", "Last 90 days"], ["365", "Last year"]].map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <select aria-label="Account" value={f.account} onChange={(e) => setF({ ...f, account: e.target.value })}>
          <option value="">Every account</option>{d.accounts.map((a: string) => <option key={a} value={a}>{a[0].toUpperCase() + a.slice(1)}</option>)}
        </select>
      </div>
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Your closed trades" value={r.total} />
        <Stat label="Win rate" value={pct(s.win_rate)} />
        <Stat label="Average per trade" value={s.avg_r == null ? "-" : `${signed(s.avg_r)}R`} tone={tone(s.avg_r)} />
        <Stat label="Average win / loss" value={s.avg_win_r == null || s.avg_loss_r == null ? "-" : `${signed(s.avg_win_r)}R / ${signed(s.avg_loss_r)}R`} />
      </div>

      <Compare d={d} />
      <Strategy d={d} act={act} off={off} />
      <Improve d={d} act={act} off={off} />

      <Card title="What would improve your own trading">
        {r.needed > 0 ? <p className="text-sm text-zinc-400">Suggestions start at {d.min_trades} closed trades, and there are {r.total}.</p>
          : !r.suggestions.length ? <p className="max-w-prose text-sm text-zinc-400">None of the {r.checked} habits and conditions checked costs you money by more than luck explains.</p> : (
            <ul>{r.suggestions.map((i: any) => (
              <li key={i.key} className="space-y-1 border-b border-zinc-800/70 py-4 text-sm first:pt-0 last:border-0 last:pb-0">
                <h3 className="font-semibold text-zinc-100">{i.title} <Pill tone={i.evidence === "strong" ? "green" : "amber"}>{i.evidence === "strong" ? "Strong evidence" : "Early sign"}</Pill></h3>
                {i.removed && <p className="text-zinc-400">Those {i.removed.trades} trades won {pct(i.removed.win_rate, 0)} and averaged <R x={i.removed.avg_r} />.</p>}
                <p className="text-zinc-400">Average per trade <R x={i.before.avg_r} /> before, <R x={i.after.avg_r} /> after{i.kind === "exit" ? `. ${i.action}` : "."}</p>
              </li>
            ))}</ul>
          )}
      </Card>

      <Card title={`Your closed trades (${r.total})`}>
        {!r.total ? <p className="text-sm text-zinc-400">None yet.</p> : (
          <>
            <Table head={["Opened", "Pair", "Side", "Result", "With auto exits", "Why"]}>
              {r.trades.slice(0, rows).map((t: any) => (
                <Fragment key={t.id}>
                  <tr>
                    <td>{wat(t.opened)}</td><td>{t.symbol}</td><td className={dirClass(t.direction)}>{t.direction}</td>
                    <td><R x={t.r} />{t.stop_source === "assumed" && <span className="text-xs text-zinc-500"> estimated</span>}</td><td><R x={t.auto_r} /></td>                    <td><button className="link" aria-expanded={open === t.id} onClick={() => setOpen(open === t.id ? null : t.id)}>{t.headline}</button></td>
                  </tr>
                  {open === t.id && <tr><td colSpan={6}><TradeWhy why={t} /></td></tr>}
                </Fragment>
              ))}
            </Table>
            {r.trades.length > rows && <button className="secondary mt-3" onClick={() => setRows(rows + 50)}>Show more</button>}
          </>
        )}
      </Card>

      <Card title="Settings">
        <div className="space-y-2 text-sm text-zinc-300">
          <label className="flex items-center gap-2"><input type="checkbox" disabled={off} checked={d.settings.enabled} onChange={(e) => setting({ enabled: e.target.checked }, "Saved.")} />Read and analyse the trades I open by hand</label>
          <label className="flex items-center gap-2"><input type="checkbox" disabled={off} checked={d.settings.telegram} onChange={(e) => setting({ telegram: e.target.checked }, "Saved.")} />Send remarks on my new trades to Telegram</label>
        </div>
      </Card>
    </div>
  );
}
