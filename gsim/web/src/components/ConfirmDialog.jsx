/**
 * An in-app confirmation for a destructive action, in place of the browser's
 * own `window.confirm` box.
 *
 * Props:
 *   title         the question, naming the thing at stake ("Delete Tiful-Sim?")
 *   children      what will be lost, in a sentence or two
 *   confirmLabel  the verb on the destructive button ("Delete")
 *   onConfirm     async; the dialog shows it running, and shows its error in
 *                 place rather than closing, so a failure is never silent
 *   onClose       called on Cancel, Escape, a backdrop click, or after
 *                 `onConfirm` resolves
 *
 * Cancel takes the initial focus, so a stray Enter never confirms.
 */
import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2, Trash2 } from 'lucide-react';
import { Button, cx } from './ui';

export default function ConfirmDialog({ title, children, confirmLabel, onConfirm, onClose }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const pressStartedOnBackdrop = useRef(false);

  useEffect(() => {
    const onKey = (event) => event.key === 'Escape' && !busy && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [busy, onClose]);

  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      onClose();
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-6 backdrop-blur-sm"
      onMouseDown={(event) => {
        pressStartedOnBackdrop.current = event.target === event.currentTarget;
      }}
      onClick={(event) => {
        // Close only when the press both STARTED and ENDED on the backdrop.
        if (event.target === event.currentTarget && pressStartedOnBackdrop.current && !busy) onClose();
      }}
    >
      <div
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="confirm-title"
        className="w-full max-w-md overflow-hidden rounded-xl border border-slate-700 bg-slate-900 shadow-2xl shadow-slate-950/70"
      >
        <div className="flex gap-3 px-4 pt-4 pb-3">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-full bg-rose-950/60 text-rose-300">
            <Trash2 size={15} />
          </span>
          <div className="min-w-0">
            <h2 id="confirm-title" className="text-title font-semibold text-slate-100">{title}</h2>
            <p className="mt-1 text-body text-slate-400">{children}</p>
          </div>
        </div>

        {error && (
          <div className="mx-4 mb-3 flex items-start gap-2 rounded-lg border border-rose-900/60 bg-rose-950/30 p-2.5">
            <AlertCircle size={14} className="mt-px shrink-0 text-rose-400" />
            <span className="min-w-0 text-body text-rose-300">{error}</span>
          </div>
        )}

        <footer className="flex justify-end gap-2 border-t border-slate-800 px-4 py-3">
          <Button autoFocus disabled={busy} onClick={onClose}>
            Cancel
          </Button>
          <Button
            icon={busy ? Loader2 : Trash2}
            disabled={busy}
            onClick={confirm}
            className={cx(
              '!border-rose-500/60 !bg-rose-600 !text-white hover:!bg-rose-700',
              busy && '[&_svg]:animate-spin',
            )}
          >
            {confirmLabel}
          </Button>
        </footer>
      </div>
    </div>
  );
}
