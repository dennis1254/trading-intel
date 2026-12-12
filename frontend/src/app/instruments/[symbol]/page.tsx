import { Suspense } from "react";
import { InstrumentView } from "./View";

async function Body({ params }: { params: Promise<{ symbol: string }> }) {
  const { symbol } = await params;
  return <InstrumentView symbol={decodeURIComponent(symbol)} />;
}

export default function Page(props: PageProps<"/instruments/[symbol]">) {
  return (
    <Suspense fallback={<p className="text-sm text-zinc-500">Loading…</p>}>
      <Body params={props.params} />
    </Suspense>
  );
}
