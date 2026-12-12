import { Suspense } from "react";
import { BacktestDetailView } from "./View";

async function Body({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <BacktestDetailView id={decodeURIComponent(id)} />;
}

export default function Page(props: PageProps<"/backtests/[id]">) {
  return (
    <Suspense fallback={<p className="text-sm text-zinc-500">Loading…</p>}>
      <Body params={props.params} />
    </Suspense>
  );
}
