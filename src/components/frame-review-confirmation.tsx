"use client";

import { useEffect, useId, useRef } from "react";
import { X } from "lucide-react";

export function FrameReviewConfirmation({ count, onReview, onContinue, onClose }: {
  count: number; onReview: () => void; onContinue: () => void; onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const reviewButton = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    const returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.showModal();
    reviewButton.current?.focus();
    return () => {
      element.close();
      if (returnFocus?.isConnected) returnFocus.focus({ preventScroll: true });
    };
  }, []);

  return <dialog ref={dialog} className="modal frame-review-confirmation" aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`}
    onCancel={(event) => { event.preventDefault(); onClose(); }}>
    <button className="modal-close" aria-label="Close frame review confirmation" onClick={onClose}><X /></button>
    <h2 id={`${id}-title`}>Review flagged frames?</h2>
    <p id={`${id}-description`}>{count} flagged {count === 1 ? "frame hasn’t" : "frames haven’t"} been viewed. Check them before choosing stars to confirm which frames belong in your run.</p>
    <div className="modal-actions">
      <button ref={reviewButton} className="primary-button" onClick={onReview}>Review flagged frames</button>
      <button className="secondary-button" onClick={onContinue}>Continue anyway</button>
    </div>
  </dialog>;
}
