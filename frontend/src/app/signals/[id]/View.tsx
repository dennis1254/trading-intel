"use client";
import { useApi } from "@/lib/useApi";
import { fmt, wat } from "@/lib/api";
import { Card, State, Stat, Table } from "@/components/ui";
import { SetupCard } from "@/components/SetupCard";
import { TradeWhy } from "@/components/TradeWhy";

export function SignalDetailView({ id }: { id: string }) {
  const { data, loading, error } = useApi<any>(`/api/signals/${id}`, 60_000);
  return (
    <div className="space-y-4">
      <State loading={loading} error={error} />
      {data && (
        <>
          <div className="grid gap-3 sm:grid-cols-5">
            <Stat label="Status" value={data.status} />
            <Stat label="Result (R, theoretical)" value={data.outcome_r ?? "-"} tone={data.outcome_r > 0 ? "text-emerald-400" : data.outcome_r < 0 ? "text-rose-400" : ""} />
            <Stat label="Result ($, theoretical)" value={data.outcome_pnl ?? "-"} />
            <Stat label="Best move (MFE, R)" value={data.mfe ?? "-"} />
            <Stat label="Worst move (MAE, R)" value={data.mae ?? "-"} />
          </div>
          {data.why && <Card title={data.why.outcome === "won" ? "Why it won" : data.why.outcome === "lost" ? "Why it lost" : "What happened"}><TradeWhy why={data.why} /></Card>}
          <Card title={`Signal #${data.id}`}><SetupCard s={data.payload} /></Card>
          <Card title="Lifecycle">
            <Table head={["Time", "Event", "Price", "Note"]}>
              {data.events.map((e: any, i: number) => (
                <tr key={i}><td>{wat(e.at)}</td><td>{e.kind}</td><td className="font-mono">{fmt(e.price)}</td><td>{e.note}</td></tr>
              ))}
            </Table>
            {data.outcome_reason && <p className="mt-2 text-sm text-zinc-400">Closed: {data.outcome_reason}</p>}
          </Card>
        </>
      )}
    </div>
  );
}
