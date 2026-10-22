"use client";

import { useEffect, useId, useRef } from "react";
import { LoaderCircle, Trash2 } from "lucide-react";

export function DeleteInvestigationConfirmation({ name, busy, error, onCancel, onDelete }: {
  name: string; busy: boolean; error: string; onCancel: () => void; onDelete: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null), cancel = useRef<HTMLButtonElement>(null);
  const id = useId();
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.showModal(); cancel.current?.focus();
    return () => { element.close(); if (previous?.isConnected) previous.focus({ preventScroll: true }); };
  }, []);
  return <dialog ref={dialog} className="modal frame-review-confirmation" aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`}
    onCancel={event => { event.preventDefault(); if (!busy) onCancel(); }}>
    <h2 id={`${id}-title`}>Delete {name} investigation?</h2>
    <p id={`${id}-description`}>This permanently deletes this investigation’s reports and saved source links, and stops any work in progress. Your original observations stay in your workspace.</p>
    {error && <p className="star-error" role="alert">{error}</p>}
    <div className="modal-actions"><button ref={cancel} className="secondary-button" disabled={busy} onClick={onCancel}>Cancel</button><button className="primary-button danger-button" disabled={busy} onClick={onDelete}>{busy ? <LoaderCircle size={15} className="spin" /> : <Trash2 size={15} />}{busy ? "Deleting…" : "Delete investigation"}</button></div>
  </dialog>;
}
