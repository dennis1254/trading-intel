import { pct } from "@/lib/api";
import { Table } from "./ui";

export type M = Record<string, any>;

export function MetricsTable({ groups }: { groups: Record<string, M> }) {
  const rows = Object.entries(groups ?? {});
  if (!rows.length) return <p className="text-sm text-zinc-500">No data yet.</p>;
  return (
    <Table head={["", "Signals", "Filled", "Win rate", "Expectancy", "Profit factor", "Total R", "Max DD (R)"]}>
      {rows.map(([k, m]) => (
        <tr key={k}>
          <td>{k}</td><td>{m.signals ?? m.n ?? "-"}</td><td>{m.triggered ?? "-"}</td><td>{pct(m.win_rate)}</td>
          <td className={m.expectancy_r > 0 ? "text-emerald-400" : m.expectancy_r < 0 ? "text-rose-400" : ""}>{m.expectancy_r ?? "-"}</td>
          <td>{m.profit_factor ?? "-"}</td><td>{m.total_r ?? m.r ?? "-"}</td><td>{m.max_drawdown_r ?? "-"}</td>
        </tr>
      ))}
    </Table>
  );
}

export function EquityCurve({ values, height = 160 }: { values: number[]; height?: number }) {
  if (values.length < 2) return <p className="text-sm text-zinc-500">Not enough trades for a curve.</p>;
  const eq = values.reduce<number[]>((acc, v) => [...acc, (acc.at(-1) ?? 0) + v], []);
  const min = Math.min(0, ...eq), max = Math.max(0, ...eq);
  const w = 600, h = height, span = max - min || 1;
  const pts = eq.map((v, i) => `${(i / (eq.length - 1)) * w},${h - ((v - min) / span) * h}`).join(" ");
  const zero = h - ((0 - min) / span) * h;
  return (
    <svg viewBox={`0 0 ${w} ${h}`} className="w-full" preserveAspectRatio="none" role="img" aria-label="Equity curve in R">
      <line x1="0" x2={w} y1={zero} y2={zero} stroke="#353e4b" strokeDasharray="4 4" />
      <polyline points={pts} fill="none" stroke={eq.at(-1)! >= 0 ? "#10b981" : "#f43f5e"} strokeWidth="2" />
    </svg>
  );
}
