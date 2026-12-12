import { Suspense } from "react";
import { BacktestsView } from "./View";

export default function Backtests() {
  return <Suspense fallback={<p className="text-sm text-zinc-500">Loading…</p>}><BacktestsView /></Suspense>;
}
