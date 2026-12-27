"use client";
import { useEffect, useRef, useState } from "react";

export type ConfirmOptions = {
  title: string;
  message: string;
  confirmLabel: string;
  dismissLabel?: string;
  danger?: boolean;
};
type Request = ConfirmOptions & { resolve: (ok: boolean) => void };

let show: ((r: Request) => void) | null = null;

/** Ask the user to confirm in a modal. Resolves true only when they press the confirm button. */
export function confirmDialog(options: ConfirmOptions): Promise<boolean> {
  return new Promise((resolve) => {
    if (show) show({ ...options, resolve });
    else resolve(false);
  });
}

/** Renders the modal opened by confirmDialog. Mounted once, in the root layout. */
export function ConfirmHost() {
  const ref = useRef<HTMLDialogElement>(null);
  const current = useRef<Request | null>(null);
  const [req, setReq] = useState<Request | null>(null);

  useEffect(() => {
    show = (r) => { current.current?.resolve(false); current.current = r; setReq(r); };
    return () => { show = null; current.current?.resolve(false); current.current = null; };
  }, []);

  // showModal() makes the page behind inert, keeps focus inside, and closes on Escape.
  useEffect(() => { if (req && !ref.current?.open) ref.current?.showModal(); }, [req]);

  function finish(ok: boolean) {
    current.current?.resolve(ok);
    current.current = null;
    setReq(null);
  }

  if (!req) return null;
  return (
    <dialog ref={ref} role="alertdialog" aria-labelledby="confirm-title" aria-describedby="confirm-message"
      onClose={() => finish(false)} onClick={(e) => { if (e.target === e.currentTarget) finish(false); }}
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl border border-zinc-700 bg-panel p-0 text-zinc-100 shadow-2xl backdrop:bg-black/60 backdrop:backdrop-blur-sm">
      <div className="p-6">
        <div className="flex items-start gap-4">
          <span className={`flex size-10 shrink-0 items-center justify-center rounded-full ${req.danger ? "bg-rose-500/15 text-rose-300" : "bg-amber-400/15 text-amber-300"}`}>
            <svg viewBox="0 0 20 20" fill="currentColor" className="size-5" aria-hidden>
              <path fillRule="evenodd" d="M8.48 2.6a1.75 1.75 0 0 1 3.04 0l6.27 11.1A1.75 1.75 0 0 1 16.27 16H3.73a1.75 1.75 0 0 1-1.52-2.3L8.48 2.6ZM10 6.5a.75.75 0 0 1 .75.75v3.5a.75.75 0 0 1-1.5 0v-3.5A.75.75 0 0 1 10 6.5Zm0 7.75a1 1 0 1 0 0-2 1 1 0 0 0 0 2Z" clipRule="evenodd" />
            </svg>
          </span>
          <div className="min-w-0">
            <h2 id="confirm-title" className="text-base font-semibold tracking-tight break-words">{req.title}</h2>
            <p id="confirm-message" className="mt-1.5 text-sm text-zinc-400">{req.message}</p>
          </div>
        </div>
        <div className="mt-6 flex flex-wrap justify-end gap-3">
          <button type="button" className="secondary" autoFocus onClick={() => finish(false)}>{req.dismissLabel ?? "Cancel"}</button>
          <button type="button" className={req.danger ? "danger !border-rose-600 !bg-rose-600 !text-white hover:!bg-rose-500" : "primary"}
            onClick={() => finish(true)}>{req.confirmLabel}</button>
        </div>
      </div>
    </dialog>
  );
}
