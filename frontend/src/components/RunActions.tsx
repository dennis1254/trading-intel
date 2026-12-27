"use client";
import { useState } from "react";
import { post, send } from "@/lib/api";
import { useToken } from "@/lib/useApi";
import { confirmDialog } from "./ConfirmDialog";

/** Cancel button for a running backtest, Delete button for one that has ended. */
export function RunActions({ id, status, onCancelled, onDeleted, compact = false }: {
  id: string | number; status: string; onCancelled: () => void; onDeleted: () => void; compact?: boolean;
}) {
  const token = useToken();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const running = status === "running";

  async function act() {
    const ok = await confirmDialog(running
      ? { title: `Cancel backtest #${id}?`, message: "It stops now. The trades found so far are kept, but there is no full report.",
          confirmLabel: "Cancel backtest", dismissLabel: "Keep running" }
      : { title: `Delete backtest #${id}?`, message: "This removes the run with its trades and charts. This cannot be undone.",
          confirmLabel: "Delete", danger: true });
    if (!ok) return;
    setBusy(true);
    setError(null);
    try {
      if (running) { await post(`/api/backtests/${id}/cancel`); onCancelled(); }
      else { await send("DELETE", `/api/backtests/${id}`); onDeleted(); }
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
    setBusy(false);
  }

  return (
    <span className="inline-flex items-center gap-2">
      <button type="button" className={`${running ? "secondary" : "danger"} ${compact ? "!px-3 !py-1 !text-xs" : ""}`}
        disabled={busy || !token} title={token ? undefined : "Set your API token on the Settings page first"} onClick={act}>
        {running ? (busy ? "Cancelling…" : "Cancel") : busy ? "Deleting…" : "Delete"}
      </button>
      {error && <span role="alert" className="text-xs text-rose-400">{error}</span>}
    </span>
  );
}
