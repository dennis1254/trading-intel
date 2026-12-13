"use client";
import { useApi } from "@/lib/useApi";
import { fmt } from "@/lib/api";

type Candle = [string, number, number, number, number]; // time, open, high, low, close
type Chart = {
  tf: string;
  candles: Candle[];
  levels: { price: number; kind: string; scope: string; source: string }[];
  events: { kind: string; direction: string; time: string; level: number; tf: string; from_time: string | null }[];
  signal_time: string;
  filled: string | null;
  closed: string | null;
  note?: string;
};

const W = 1000, H = 400, PAD_L = 8, PAD_R = 120, PAD_T = 10, PAD_B = 22;

/** M15 snapshot of one backtest trade: candles, the key levels and BOS/CHOCH the engine saw at signal time, entry/SL/TP. */
export function TradeChart({ runId, trade }: { runId: string | number; trade: any }) {
  const q = new URLSearchParams({ symbol: trade.symbol, time: trade.time });
  const { data, error, loading } = useApi<Chart | null>(`/api/backtests/${runId}/chart?${q}`);
  if (loading) return <p className="py-2 text-xs text-zinc-500">Loading chart…</p>;
  if (error || !data) return <p className="py-2 text-xs text-zinc-500">{error ? `Chart unavailable: ${error}` : "No chart saved for this trade (runs before this feature have none: run the backtest again)."}</p>;
  const c = data.candles;
  if (!c.length) return null;

  const tpUnique = Array.from(new Set<number>(trade.targets ?? []));
  const priceLines = [trade.entry, trade.stop, ...tpUnique];
  let lo = Math.min(...c.map((k) => k[3]), ...priceLines);
  let hi = Math.max(...c.map((k) => k[2]), ...priceLines);
  const span = hi - lo || 1;
  lo -= span * 0.04; hi += span * 0.04;
  const minGap = (hi - lo) * 0.035;   // labels closer than this would overlap: keep the first (major, nearest)
  const levels: Chart["levels"] = [];
  for (const l of data.levels) {
    if (l.price < lo || l.price > hi) continue;
    if (levels.some((k) => Math.abs(k.price - l.price) < minGap)) continue;
    levels.push(l);
  }
  const n = c.length;
  const cw = (W - PAD_L - PAD_R) / n;
  const x = (i: number) => PAD_L + i * cw + cw / 2;
  const y = (p: number) => PAD_T + (hi - p) / (hi - lo) * (H - PAD_T - PAD_B);
  const times = c.map((k) => k[0]);
  const idxAt = (t: string | null) => {
    if (!t) return -1;
    const ms = Date.parse(t);
    let best = -1;
    for (let i = 0; i < n; i++) if (Date.parse(times[i]) <= ms) best = i;
    return best;
  };
  const sigI = idxAt(data.signal_time), fillI = idxAt(data.filled), closeI = idxAt(data.closed);
  const buy = trade.direction === "BUY";
  const tradeEnd = closeI >= 0 ? closeI : n - 1;
  const startI = fillI >= 0 ? fillI : sigI;
  const label = (p: number, text: string, color: string) => (
    <g key={`${text}-${p}`}>
      <line x1={PAD_L} x2={W - PAD_R} y1={y(p)} y2={y(p)} stroke={color} strokeDasharray="5 3" strokeWidth={1.2} />
      <text x={W - PAD_R + 4} y={y(p) + 4} fill={color} fontSize={10}>{text}</text>
    </g>
  );
  const ticks = [0, Math.floor(n / 4), Math.floor(n / 2), Math.floor(3 * n / 4), n - 1];

  return (
    <div className="space-y-1 py-2" style={{ width: "min(1100px, 80vw)" }}>
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full rounded bg-zinc-950" role="img" aria-label={`${trade.symbol} M15 chart for the trade at ${trade.time}`}>
        {/* trade window */}
        {startI >= 0 && <rect x={x(startI) - cw / 2} y={PAD_T} width={(tradeEnd - startI + 1) * cw} height={H - PAD_T - PAD_B} fill="#38bdf8" opacity={0.06} />}
        {/* key levels */}
        {levels.map((l, i) => (
          <g key={`lv${i}`}>
            <line x1={PAD_L} x2={W - PAD_R} y1={y(l.price)} y2={y(l.price)} stroke={l.scope === "major" ? "#a78bfa" : "#52525b"} strokeWidth={l.scope === "major" ? 1.2 : 0.8} />
            <text x={W - PAD_R - 4} textAnchor="end" y={y(l.price) - 3} fill={l.scope === "major" ? "#c4b5fd" : "#71717a"} fontSize={9}>{l.source} · {fmt(l.price)}</text>
          </g>
        ))}
        {/* candles */}
        {c.map((k, i) => {
          const up = k[4] >= k[1];
          const col = up ? "#34d399" : "#fb7185";
          return (
            <g key={i}>
              <line x1={x(i)} x2={x(i)} y1={y(k[2])} y2={y(k[3])} stroke={col} strokeWidth={1} />
              <rect x={x(i) - Math.max(cw * 0.35, 0.5)} width={Math.max(cw * 0.7, 1)} y={y(Math.max(k[1], k[4]))}
                height={Math.max(Math.abs(y(k[1]) - y(k[4])), 0.8)} fill={col} />
            </g>
          );
        })}
        {/* BOS / CHOCH */}
        {data.events.map((e, i) => {
          const ei = idxAt(e.time);
          if (ei < 0) return null;
          const col = e.kind === "CHOCH" ? "#fbbf24" : "#60a5fa";
          // From the swing that was broken to the candle that broke it.
          const fi = e.from_time ? Math.max(idxAt(e.from_time), 0) : Math.max(ei - 10, 0);
          const mid = (x(fi) + x(ei)) / 2;
          return (
            <g key={`ev${i}`}>
              <line x1={x(fi)} x2={x(ei)} y1={y(e.level)} y2={y(e.level)} stroke={col} strokeWidth={1.4} />
              <text x={mid} textAnchor="middle" y={y(e.level) + (e.direction === "bullish" ? -4 : 12)} fill={col} fontSize={10} fontWeight={600}>
                {e.tf === "M15" ? e.kind : `${e.tf} ${e.kind}`}{e.direction === "bullish" ? " ↑" : " ↓"}
              </text>
            </g>
          );
        })}
        {label(trade.stop, `SL ${fmt(trade.stop)}`, "#f43f5e")}
        {label(trade.entry, `Entry ${fmt(trade.entry)}`, "#e4e4e7")}
        {tpUnique.map((t, i) => label(t, `${tpUnique.length > 1 ? `TP${i + 1}` : "TP"} ${fmt(t)}`, "#10b981"))}
        {sigI >= 0 && <g>
          <line x1={x(sigI)} x2={x(sigI)} y1={PAD_T} y2={H - PAD_B} stroke="#e4e4e7" strokeDasharray="2 3" />
          <text x={x(sigI) + 3} y={PAD_T + 10} fill="#e4e4e7" fontSize={10}>signal</text>
        </g>}
        {fillI >= 0 && <text x={x(fillI)} y={y(trade.entry) + (buy ? 16 : -8)} fill="#e4e4e7" fontSize={12} textAnchor="middle">{buy ? "▲" : "▼"}</text>}
        {closeI >= 0 && <g>
          <line x1={x(closeI)} x2={x(closeI)} y1={PAD_T} y2={H - PAD_B} stroke="#a1a1aa" strokeDasharray="2 3" />
          <text x={x(closeI) + 3} y={PAD_T + 22} fill="#a1a1aa" fontSize={10}>exit</text>
        </g>}
        {ticks.map((i) => (
          <text key={`t${i}`} x={x(i)} y={H - 6} fill="#71717a" fontSize={10} textAnchor="middle">{times[i].slice(5, 16).replace("T", " ")}</text>
        ))}
      </svg>
      <p className="text-xs text-zinc-500">
        {data.tf} candles (UTC). Levels, BOS and CHOCH are those the engine saw at the signal time (no look-ahead); purple lines are major levels.
        Shaded: from fill to exit. {data.note}
      </p>
    </div>
  );
}
