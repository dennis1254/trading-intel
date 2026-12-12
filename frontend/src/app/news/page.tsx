"use client";
import { useState } from "react";
import { useApi } from "@/lib/useApi";
import { dirClass, wat } from "@/lib/api";
import { Banner, Card, Pill, State } from "@/components/ui";

export default function News() {
  const [hours, setHours] = useState("24");
  const [impact, setImpact] = useState("");
  const [ccy, setCcy] = useState("");
  const [kind, setKind] = useState("");
  const q = new URLSearchParams({ hours, limit: "200", ...(impact && { min_impact: impact }), ...(ccy && { currency: ccy }) });
  const { data, loading, error } = useApi<any>(`/api/news?${q}`, 600_000);
  const items = (data?.items ?? []).filter((n: any) => !kind || (kind === "official" ? n.official : kind === "unconfirmed" ? !n.confirmed : !n.official));

  return (
    <Card title="News and fundamentals">
      <div className="mb-3 flex flex-wrap gap-2">
        <select value={hours} onChange={(e) => setHours(e.target.value)}>{["6", "24", "72", "168"].map((h) => <option key={h} value={h}>Last {h}h</option>)}</select>
        <select value={impact} onChange={(e) => setImpact(e.target.value)}><option value="">Any impact</option><option value="medium">Medium+</option><option value="high">High</option></select>
        <input placeholder="Currency e.g. USD" value={ccy} onChange={(e) => setCcy(e.target.value.toUpperCase())} className="w-36" />
        <select value={kind} onChange={(e) => setKind(e.target.value)}>
          <option value="">All sources</option><option value="official">Official (central banks)</option><option value="media">Media</option><option value="unconfirmed">Unconfirmed / rumour</option>
        </select>
      </div>
      <State loading={loading} error={error} />
      {data?.feed_errors && Object.keys(data.feed_errors).length > 0 && (
        <Banner>Some feeds are unavailable: {Object.entries(data.feed_errors).map(([k, v]) => `${k} (${v})`).join("; ")}</Banner>
      )}
      {data && !items.length && <p className="text-sm text-zinc-500">No items match.</p>}
      <ul className="divide-y divide-zinc-800">
        {items.map((n: any) => (
          <li key={n.id} className="py-3">
            <div className="flex flex-wrap items-center gap-1">
              <a className="link font-medium" href={n.url} target="_blank" rel="noreferrer">{n.title}</a>
            </div>
            <div className="mt-1 text-xs text-zinc-500">
              {n.source} · {wat(n.published_at)} ·{" "}
              {n.official ? <Pill tone="blue">official</Pill> : <Pill>media</Pill>}
              {n.confirmed ? <Pill tone="green">confirmed</Pill> : <Pill tone="amber">unconfirmed</Pill>}
              <Pill tone={n.impact === "high" ? "red" : n.impact === "medium" ? "amber" : "zinc"}>impact {n.impact}</Pill>
              {n.horizon && <Pill>{n.horizon}</Pill>}
              {n.topics?.map((t: string) => <Pill key={t}>{t}</Pill>)}
            </div>
            {n.summary && <p className="mt-1 text-sm text-zinc-300">{n.summary}</p>}
            {n.currency_bias && Object.keys(n.currency_bias).length > 0 && (
              <div className="mt-1 text-xs">
                {Object.entries(n.currency_bias).map(([c, b]: any) => <span key={c} className={`mr-2 ${dirClass(b)}`}>{c} {b}</span>)}
                {n.instrument_bias && Object.entries(n.instrument_bias).slice(0, 8).map(([s, b]: any) => <span key={s} className={`mr-2 ${dirClass(b)}`}>{s} {b}</span>)}
              </div>
            )}
            {n.explanation && <p className="mt-1 text-xs text-zinc-500">{n.explanation} <i>({n.analysed_by})</i></p>}
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-zinc-500">{data?.note} Headlines link to the original publisher.</p>
    </Card>
  );
}
