"use client";
import { useState } from "react";

export function Heatmap({ strength }: { strength: any }) {
  const [win, setWin] = useState("24H");
  const scores: Record<string, number> = strength?.heatmap?.[win] ?? {};
  const rows = Object.entries(scores).sort((a, b) => b[1] - a[1]);
  return (
    <div>
      <div className="mb-3 inline-flex rounded-lg border border-zinc-700 p-1">
        {["1H", "4H", "24H", "1W"].map((w) => (
          <button key={w} onClick={() => setWin(w)}
            className={`rounded-md px-3 py-1 text-xs font-medium transition-colors ${w === win ? "bg-zinc-700 text-zinc-50" : "text-zinc-400 hover:text-zinc-100"}`}>
            {w === "24H" ? "Daily" : w === "1W" ? "Weekly" : w}
          </button>
        ))}
      </div>
      {rows.length === 0 ? (
        <p className="text-sm text-zinc-500">No currency strength yet. It appears after the first scan that has forex data.</p>
      ) : (
        <div className="grid grid-cols-[repeat(auto-fill,minmax(64px,1fr))] gap-2">
          {rows.map(([c, v]) => {
            const t = (v - 50) / 50;
            const bg = t >= 0 ? `rgba(16,185,129,${0.15 + 0.6 * t})` : `rgba(244,63,94,${0.15 + 0.6 * -t})`;
            return (
              <div key={c} className="rounded-xl p-2.5 text-center text-sm font-semibold" style={{ background: bg }}>
                {c}<div className="text-xs font-normal">{v.toFixed(0)}</div>
              </div>
            );
          })}
        </div>
      )}
      {strength?.note && <p className="mt-2 text-xs text-amber-400">{strength.note}{strength.as_of && ` Last candle: ${new Date(strength.as_of).toLocaleString("en-GB", { timeZone: "Africa/Lagos", dateStyle: "medium", timeStyle: "short" })} WAT.`}</p>}
      {strength?.disclaimer && <p className="mt-2 text-xs text-zinc-500">{strength.disclaimer}</p>}
    </div>
  );
}
