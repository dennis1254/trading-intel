"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, useSyncExternalStore, type ReactNode } from "react";
import { useApi } from "@/lib/useApi";

/* ---------- persisted UI prefs (localStorage, hydration-safe) ---------- */
const listeners = new Set<() => void>();
function usePref(key: string, fallback: string): [string, (v: string) => void] {
  const value = useSyncExternalStore(
    (cb) => { listeners.add(cb); return () => listeners.delete(cb); },
    () => localStorage.getItem(key) ?? fallback,
    () => fallback,
  );
  return [value, (v) => { localStorage.setItem(key, v); listeners.forEach((l) => l()); }];
}

/* ---------- icons (inline, stroke style) ---------- */
const I = ({ d, className = "size-5" }: { d: string; className?: string }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.7} strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden>
    <path d={d} />
  </svg>
);
const ICONS = {
  overview: "M3 13h8V3H3v10Zm10 8h8V11h-8v10ZM3 21h8v-6H3v6Zm10-18v6h8V3h-8Z",
  scanner: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm10 17-4.35-4.35",
  signals: "M3 17l6-6 4 4 8-8M15 7h6v6",
  news: "M4 5h13v14H6a2 2 0 0 1-2-2V5Zm13 4h3v8a2 2 0 0 1-2 2M8 9h5M8 13h5",
  strategies: "M4 6h10M4 12h16M4 18h7M17 4v4M14 16v4",
  backtests: "M12 8v4l3 2M3.05 11a9 9 0 1 1 .5 4M3 5v6h6",
  performance: "M4 20V10m6 10V4m6 16v-7m4 7H2",
  insights: "M9 18h6M10 21h4M12 3a6 6 0 0 0-3.5 10.9c.6.5 1 1.2 1 2.1h5c0-.9.4-1.6 1-2.1A6 6 0 0 0 12 3Z",
  learning: "M4 12a8 8 0 0 1 14-5.3L20 9M20 4v5h-5M20 12a8 8 0 0 1-14 5.3L4 15M4 20v-5h5",
  settings: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm7.4-3a7.4 7.4 0 0 0-.1-1.2l2-1.6-2-3.4-2.4 1a7.4 7.4 0 0 0-2-1.2L14.5 3h-5l-.4 2.6a7.4 7.4 0 0 0-2 1.2l-2.4-1-2 3.4 2 1.6a7.4 7.4 0 0 0 0 2.4l-2 1.6 2 3.4 2.4-1a7.4 7.4 0 0 0 2 1.2l.4 2.6h5l.4-2.6a7.4 7.4 0 0 0 2-1.2l2.4 1 2-3.4-2-1.6c.1-.4.1-.8.1-1.2Z",
  markets: "M7 4v16M17 4v16M4 8h6M14 14h6M4 16h6M14 6h6",
  lab: "M9 3h6M10 3v6L4.5 18.5A1.7 1.7 0 0 0 6 21h12a1.7 1.7 0 0 0 1.5-2.5L14 9V3",
  system: "M4 6h16v10H4zM8 20h8M12 16v4",
  trading: "M3 3v18h18M7 14l4-4 3 3 5-6",
  robot: "M12 3v3M6 8h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2Zm3 5h.01M15 13h.01M9 17h6",
  person: "M12 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-8 9a8 8 0 0 1 16 0",
  chevron: "m6 9 6 6 6-6",
  collapse: "m11 17-5-5 5-5m7 10-5-5 5-5",
  menu: "M4 6h16M4 12h16M4 18h16",
  close: "M6 6l12 12M18 6 6 18",
  clock: "M12 7v5l3 2M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z",
} as const;
type IconKey = keyof typeof ICONS;

/* ---------- navigation model ---------- */
type Item = { href: string; label: string; icon: IconKey };
const GROUPS: { id: string; label: string; icon: IconKey; items: Item[] }[] = [
  { id: "markets", label: "Markets", icon: "markets", items: [
    { href: "/", label: "Overview", icon: "overview" },
    { href: "/scanner", label: "Scanner", icon: "scanner" },
    { href: "/signals", label: "Signals", icon: "signals" },
    { href: "/news", label: "News", icon: "news" },
  ] },
  { id: "trading", label: "Trading", icon: "trading", items: [
    { href: "/trading", label: "Auto-trading", icon: "robot" },
    { href: "/manual", label: "My trades", icon: "person" },
  ] },
  { id: "lab", label: "Strategy lab", icon: "lab", items: [
    { href: "/strategies", label: "Strategies", icon: "strategies" },
    { href: "/backtests", label: "Backtests", icon: "backtests" },
    { href: "/performance", label: "Performance", icon: "performance" },
    { href: "/insights", label: "Trade insights", icon: "insights" },
    { href: "/learning", label: "Learning", icon: "learning" },
  ] },
  { id: "system", label: "System", icon: "system", items: [
    { href: "/settings", label: "Settings", icon: "settings" },
  ] },
];

const isActive = (path: string, href: string) => path === href || (href !== "/" && path.startsWith(href + "/")) || (href !== "/" && path === href);

function pageTitle(path: string): { title: string; sub?: string } {
  const seg = path.split("/").filter(Boolean);
  if (seg[0] === "signals" && seg[1]) return { title: `Signal #${decodeURIComponent(seg[1])}`, sub: "Signals" };
  if (seg[0] === "backtests" && seg[1]) return { title: `Backtest #${decodeURIComponent(seg[1])}`, sub: "Backtests" };
  if (seg[0] === "instruments" && seg[1]) return { title: decodeURIComponent(seg[1]), sub: "Instrument" };
  for (const g of GROUPS) for (const it of g.items) if (isActive(path, it.href)) return { title: it.label, sub: g.label };
  return { title: "Trading Intelligence" };
}

/* ---------- logo (generic mark, not any broker's) ---------- */
function Logo({ compact }: { compact?: boolean }) {
  return (
    <Link href="/" className="flex items-center gap-2.5" aria-label="Trading Intelligence home">
      <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-brand text-brand-ink">
        <svg viewBox="0 0 24 24" className="size-5" fill="none" stroke="currentColor" strokeWidth={2.4} strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M4 16l5-5 4 4 7-8" />
        </svg>
      </span>
      {!compact && (
        <span className="leading-tight">
          <span className="block text-[15px] font-bold tracking-tight text-zinc-50">Trading Intel</span>
          <span className="block text-[11px] text-zinc-500">Signals &amp; analysis</span>
        </span>
      )}
    </Link>
  );
}

/* ---------- sidebar ---------- */
function Sidebar({ path, collapsed, onCollapse, onNavigate }: { path: string; collapsed: boolean; onCollapse?: () => void; onNavigate?: () => void }) {
  const [raw, setRaw] = usePref("navGroupsClosed", "{}");
  let closed: Record<string, boolean> = {};
  try { closed = JSON.parse(raw); } catch { /* ignore */ }
  const toggle = (id: string) => setRaw(JSON.stringify({ ...closed, [id]: !closed[id] }));

  return (
    <div className="flex h-full flex-col">
      <div className={`flex h-16 shrink-0 items-center border-b border-zinc-800 ${collapsed ? "justify-center px-2" : "px-5"}`}>
        <Logo compact={collapsed} />
      </div>
      <nav className="flex-1 space-y-1 overflow-y-auto px-3 py-4">
        {GROUPS.map((g) => {
          const open = collapsed || !closed[g.id];
          const groupActive = g.items.some((it) => isActive(path, it.href));
          return (
            <div key={g.id} className="pb-1">
              {collapsed ? (
                <div className="mx-auto my-2 h-px w-6 bg-zinc-800 first:hidden" />
              ) : (
                <button type="button" onClick={() => toggle(g.id)} aria-expanded={open}
                  className={`flex w-full items-center gap-3 rounded-lg px-2 py-2 text-sm font-medium transition-colors hover:text-zinc-50 ${groupActive ? "text-zinc-100" : "text-zinc-400"}`}>
                  <I d={ICONS[g.icon]} className="size-[18px]" />
                  <span className="flex-1 text-left">{g.label}</span>
                  <I d={ICONS.chevron} className={`size-4 text-zinc-500 transition-transform ${open ? "rotate-180" : ""}`} />
                </button>
              )}
              {open && (
                <ul className={`mt-0.5 space-y-0.5 ${collapsed ? "" : "pl-3"}`}>
                  {g.items.map((it) => {
                    const active = isActive(path, it.href);
                    return (
                      <li key={it.href}>
                        <Link href={it.href} onClick={onNavigate} title={collapsed ? it.label : undefined}
                          className={`relative flex items-center gap-3 rounded-lg py-2.5 text-sm transition-colors ${collapsed ? "justify-center px-0" : "px-3"} ${active ? "bg-zinc-800 font-medium text-zinc-50" : "text-zinc-300 hover:bg-zinc-800/50 hover:text-zinc-50"}`}>
                          {active && <span className="absolute inset-y-2 left-0 w-[3px] rounded-full bg-brand" />}
                          {collapsed ? <I d={ICONS[it.icon]} className="size-5" /> : <span>{it.label}</span>}
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          );
        })}
      </nav>
      {!collapsed && (
        <div className="mx-3 mb-3 rounded-xl border border-indigo-500/20 bg-indigo-950/40 p-4">
          <div className="text-sm font-semibold text-zinc-100">Scores, not probabilities</div>
          <p className="mt-1 text-xs leading-relaxed text-zinc-400">Scores rank setup quality, not profit probabilities. Trades are placed only if you switch on Auto-trading.</p>
        </div>
      )}
      {onCollapse && (
        <button type="button" onClick={onCollapse} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          className="flex h-12 shrink-0 items-center justify-center border-t border-zinc-800 text-zinc-500 transition-colors hover:text-zinc-100">
          <I d={ICONS.collapse} className={`size-5 transition-transform ${collapsed ? "rotate-180" : ""}`} />
        </button>
      )}
    </div>
  );
}

/* ---------- top bar session status ---------- */
function SessionStatus() {
  const { data } = useApi<any>("/api/sessions", 60_000);
  if (!data) return null;
  const active: string[] = data.active ?? [];
  const state = active.length ? "open" : data.fx_market_open ? "quiet" : "closed";
  return (
    <div className="flex items-center gap-2 text-sm">
      <span className="hidden items-center gap-1.5 text-zinc-300 sm:inline-flex">
        <I d={ICONS.clock} className="size-4 text-zinc-500" />
        <span className="font-medium tabular-nums">{data.now_wat}</span>
      </span>
      {active.length ? active.map((s) => (
        <span key={s} className="inline-flex items-center gap-1.5 rounded-full bg-emerald-500/15 px-2.5 py-1 text-xs font-medium text-emerald-300">
          <span className="size-1.5 rounded-full bg-emerald-400" />{s}
        </span>
      )) : (
        <span className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium ${state === "quiet" ? "bg-zinc-800 text-zinc-300" : "bg-rose-500/15 text-rose-300"}`}>
          <span className={`size-1.5 rounded-full ${state === "quiet" ? "bg-zinc-400" : "bg-rose-400"}`} />
          {state === "quiet" ? "Off-session" : "FX market closed"}
        </span>
      )}
    </div>
  );
}

/* ---------- shell ---------- */
export function Shell({ children }: { children: ReactNode }) {
  const path = usePathname();
  const [collapsedPref, setCollapsedPref] = usePref("navCollapsed", "0");
  const collapsed = collapsedPref === "1";
  const [drawer, setDrawer] = useState(false);
  const collapse = () => setCollapsedPref(collapsed ? "0" : "1");
  const { title, sub } = pageTitle(path);

  return (
    <div className="min-h-screen">
      {/* desktop sidebar */}
      <aside className={`fixed inset-y-0 left-0 z-30 hidden border-r border-zinc-800 bg-zinc-950 transition-[width] duration-200 lg:block ${collapsed ? "w-[72px]" : "w-64"}`}>
        <Sidebar path={path} collapsed={collapsed} onCollapse={collapse} />
      </aside>

      {/* mobile drawer */}
      {drawer && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/60" onClick={() => setDrawer(false)} />
          <aside className="absolute inset-y-0 left-0 w-72 border-r border-zinc-800 bg-zinc-950 shadow-2xl">
            <button type="button" onClick={() => setDrawer(false)} aria-label="Close menu" className="absolute right-3 top-4 rounded-lg p-1.5 text-zinc-400 hover:bg-zinc-800 hover:text-zinc-100">
              <I d={ICONS.close} />
            </button>
            <Sidebar path={path} collapsed={false} onNavigate={() => setDrawer(false)} />
          </aside>
        </div>
      )}

      <div className={`transition-[padding] duration-200 ${collapsed ? "lg:pl-[72px]" : "lg:pl-64"}`}>
        <header className="sticky top-0 z-20 flex h-16 items-center gap-3 border-b border-zinc-800 bg-zinc-950/85 px-4 backdrop-blur sm:px-6 lg:px-8">
          <button type="button" onClick={() => setDrawer(true)} aria-label="Open menu" className="-ml-1 rounded-lg p-1.5 text-zinc-300 hover:bg-zinc-800 lg:hidden">
            <I d={ICONS.menu} />
          </button>
          <div className="lg:hidden"><Logo compact /></div>
          <div className="ml-auto"><SessionStatus /></div>
        </header>

        <main className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6 lg:px-8 lg:py-8">
          <div className="mb-6">
            {sub && <div className="mb-1 text-xs font-medium uppercase tracking-wider text-zinc-500">{sub}</div>}
            <h1 className="text-3xl font-bold tracking-tight text-zinc-50 sm:text-4xl">{title}</h1>
          </div>
          {children}
        </main>
        <footer className="mx-auto max-w-[1400px] px-4 pb-8 text-xs text-zinc-500 sm:px-6 lg:px-8">
          Scores rank setup quality; they are not probabilities of profit. Trades are placed only if you switch on Auto-trading.
        </footer>
      </div>
    </div>
  );
}
