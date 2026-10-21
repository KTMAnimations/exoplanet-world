"use client";

import { useEffect, useId, useRef } from "react";
import Link from "next/link";
import { X } from "lucide-react";
import type { ArchiveRun } from "@/lib/microobservatory";
import type { AavsoObservation } from "@/lib/aavso-observations";

export function ArchiveImportConfirmation({run,matches,checkError,onClose,onContinue}: {
  run:ArchiveRun; matches:AavsoObservation[]; checkError?:string|null; onClose:()=>void; onContinue:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null), cancel = useRef<HTMLButtonElement>(null);
  const id=useId();
  const duplicate = matches.length > 0 || Boolean(run.history?.length);
  useEffect(()=>{
    const element=dialog.current;if(!element)return;
    const previous=document.activeElement instanceof HTMLElement ? document.activeElement : null;
    element.showModal();cancel.current?.focus();
    return ()=>{element.close();if(previous?.isConnected)previous.focus({preventScroll:true});};
  },[]);
  return <dialog ref={dialog} className="modal frame-review-confirmation" aria-labelledby={`${id}-title`} aria-describedby={`${id}-description`} onCancel={event=>{event.preventDefault();onClose();}}>
    <button className="modal-close" aria-label="Close import confirmation" onClick={onClose}><X /></button>
    <h2 id={`${id}-title`}>{duplicate ? "Import this data again?" : "Submission check incomplete"}</h2>
    <p id={`${id}-description`}>{duplicate
      ? `${matches.length ? `You already submitted an observation of ${run.target} on this date.${run.history?.length ? " This data is also in your workspace." : ""}` : "This data is already in your workspace."} Are you sure you want to import it again?`
      : `${checkError ?? "We couldn’t check for an earlier submission."} Import this observation anyway?`}</p>
    <p>{run.target} · {run.night} · {run.telescope}</p>
    {duplicate && checkError && <p>{checkError}</p>}
    {run.history?.map(item => <p key={item.id}><Link className="text-button" href={`/observations/${item.id}`}>Open existing observation</Link></p>)}
    {matches.map(record=><p key={record.id}><a className="text-button" href={record.url} target="_blank" rel="noreferrer">{record.target} · {record.observedAt} · View AAVSO record</a></p>)}
    <div className="modal-actions"><button ref={cancel} className="secondary-button" onClick={onClose}>Cancel</button><button className="primary-button" onClick={onContinue}>{duplicate ? "Import again" : "Import anyway"}</button></div>
  </dialog>;
}
