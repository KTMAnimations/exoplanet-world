"use client";

import { useEffect, useId, useRef } from "react";
import { X } from "lucide-react";
import type { ArchiveRun } from "@/lib/microobservatory";
import type { AavsoObservation } from "@/lib/aavso-observations";

export function ArchiveImportConfirmation({run,matches,onClose,onContinue}: {
  run:ArchiveRun; matches:AavsoObservation[]; onClose:()=>void; onContinue:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null), cancel = useRef<HTMLButtonElement>(null);
  const id=useId();
  useEffect(()=>{
    const element=dialog.current;if(!element)return;
    const previous=document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.showModal();cancel.current?.focus();
    return ()=>{element.close();if(previous?.isConnected)previous.focus({preventScroll:true});};
  },[]);
  return <dialog ref={dialog} className="modal frame-review-confirmation" aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`} onCancel={event=>{event.preventDefault();onClose();}}>
    <button className="modal-close" aria-label="Close import confirmation" onClick={onClose}><X /></button>
    <h2 id={`${id}-title`}>{matches.length ? "Request this data again?" : "AAVSO check unavailable"}</h2>
    <p id={`${id}-description`}>{matches.length ? `You already submitted an observation of ${run.target} on this date. Are you sure you want to import this data again?` : "We couldn’t check your current AAVSO submissions. Import this observation anyway?"}</p>
    {matches.map(record=><p key={record.id}><a className="text-button" href={record.url} target="_blank" rel="noreferrer">{record.target} · {record.observedAt} · View AAVSO record</a></p>)}
    <div className="modal-actions"><button ref={cancel} className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" onClick={onContinue}>{matches.length ? "Import again" : "Import anyway"}</button></div>
  </dialog>;
}
