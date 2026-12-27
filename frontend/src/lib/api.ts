// Thin client for the FastAPI backend. All data is fetched client-side from NEXT_PUBLIC_API_URL.
export const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export async function api<T = any>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, { cache: "no-store", ...init });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail ?? detail; } catch { /* not json */ }
    throw new Error(`${res.status}: ${typeof detail === "string" ? detail : JSON.stringify(detail)}`);
  }
  return res.json();
}

export function getToken(): string {
  return typeof window === "undefined" ? "" : localStorage.getItem("apiToken") ?? "";
}

export function setToken(t: string) {
  localStorage.setItem("apiToken", t);
}

export async function post<T = any>(path: string, body?: unknown): Promise<T> {
  return api<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-API-Token": getToken() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export const fmt = (x: number | null | undefined, d = 5) =>
  x === null || x === undefined || Number.isNaN(x) ? "-" : Number(x).toPrecision(d);

export const money = (x: number | null | undefined) =>
  x == null || Number.isNaN(x) ? "-" : `${x < 0 ? "-" : ""}$${Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
export const pct = (x: number | null | undefined, d = 1) =>
  x === null || x === undefined ? "-" : `${(x * 100).toFixed(d)}%`;

export const dirClass = (d?: string | null) =>
  !d ? "text-zinc-400" : /bull|BUY|supports/.test(d) ? "text-emerald-400" : /bear|SELL|opposes/.test(d) ? "text-rose-400" : "text-zinc-400";

export const wat = (iso?: string | null) =>
  iso ? new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : iso + "Z").toLocaleString("en-GB", { timeZone: "Africa/Lagos", dateStyle: "medium", timeStyle: "short" }) + " WAT" : "-";

export async function send<T = any>(method: "PUT" | "DELETE", path: string, body?: unknown): Promise<T> {
  return api<T>(path, {
    method,
    headers: { "Content-Type": "application/json", "X-API-Token": getToken() },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** Display names for instrument categories, in the order the pair pickers use. */
export const CATEGORY_LABEL: Record<string, string> = {
  major: "Majors", minor: "Minors (crosses)", exotic: "Exotics", metal: "Metals", commodity: "Commodities", index: "Indices", crypto: "Crypto",
  binance_futures: "Binance futures", gate_futures: "Gate futures", other: "Other",
};
