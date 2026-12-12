"use client";
import { useEffect, useRef } from "react";

// TradingView's free Advanced Chart embed widget (permitted embed, no private API).
export function TradingViewChart({ symbol, interval = "60" }: { symbol: string; interval?: string }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.innerHTML = "";
    const s = document.createElement("script");
    s.src = "https://s3.tradingview.com/external-embedding/embed-widget-advanced-chart.js";
    s.async = true;
    s.innerHTML = JSON.stringify({ symbol, interval, timezone: "Africa/Lagos", theme: "dark", autosize: true, allow_symbol_change: true });
    el.appendChild(s);
    return () => { el.innerHTML = ""; };
  }, [symbol, interval]);
  return <div ref={ref} className="h-[460px] w-full" />;
}
