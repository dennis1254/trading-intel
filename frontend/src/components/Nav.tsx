"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useApi } from "@/lib/useApi";

const LINKS = [
  ["/", "Overview"], ["/scanner", "Scanner"], ["/signals", "Signals"], ["/news", "News"],
  ["/strategies", "Strategies"], ["/performance", "Performance"], ["/backtests", "Backtests"], ["/settings", "Settings"],
];

export function Nav() {
  const path = usePathname();
  const { data } = useApi<any>("/api/sessions", 60_000);
  return (
    <header className="sticky top-0 z-10 border-b border-zinc-800 bg-zinc-950/90 backdrop-blur">
      <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-2 px-4 py-3">
        <span className="font-semibold">Trading Intelligence</span>
        <nav className="flex flex-wrap gap-1 text-sm">
          {LINKS.map(([href, label]) => (
            <Link key={href} href={href}
              className={`rounded px-2 py-1 ${path === href || (href !== "/" && path.startsWith(href)) ? "bg-zinc-800 text-white" : "text-zinc-400 hover:text-white"}`}>
              {label}
            </Link>
          ))}
        </nav>
        <div className="ml-auto text-xs text-zinc-400">
          {data ? <>{data.now_wat} · {data.active.length ? data.active.join(", ") : data.fx_market_open ? "Off-session" : "FX market closed"}</> : null}
        </div>
      </div>
    </header>
  );
}
