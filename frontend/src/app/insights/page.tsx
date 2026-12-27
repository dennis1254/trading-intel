import { Suspense } from "react";
import { InsightsView } from "./View";

export default function Page() {
  return <Suspense><InsightsView /></Suspense>;
}
