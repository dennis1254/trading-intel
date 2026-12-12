import { Suspense } from "react";
import { SignalDetailView } from "./View";

async function Body({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <SignalDetailView id={decodeURIComponent(id)} />;
}

export default function Page(props: PageProps<"/signals/[id]">) {
  return (
    <Suspense fallback={<p className="text-sm text-zinc-500">Loading…</p>}>
      <Body params={props.params} />
    </Suspense>
  );
}
