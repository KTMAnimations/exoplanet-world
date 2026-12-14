"use client";
/* eslint-disable @next/next/no-img-element */

import { useEffect, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { LoaderCircle, ShieldCheck } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";

/** `account`: a new member's own steps (the emailed link, then AAVSO's form), not a security check. */
export function AavsoVerification({ endpoint, account = false }: { endpoint: string; account?: boolean }) {
  const [link, setLink] = useState("");
  const [frame, setFrame] = useState("");
  const [error, setError] = useState("");
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [zoomed, setZoomed] = useState(false);
  const pointer = useRef<{ x: number; y: number } | null>(null);
  const queue = useRef(Promise.resolve());
  const pending = useRef(0);
  const screen = useRef<HTMLDivElement>(null);
  const viewport = useRef<HTMLDivElement>(null);
  const refreshAfterInput = useRef<(() => void) | null>(null);

  useEffect(() => {
    let active = true;
    let objectUrl = "";
    let timer: ReturnType<typeof setTimeout>;
    let loading = false;
    let changed = false;
    const schedule = (delay: number) => {
      clearTimeout(timer);
      timer = setTimeout(() => void refresh(), delay);
    };
    const refresh = async () => {
      loading = true;
      changed = false;
      try {
        const response = await fetch(endpoint, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        if (response.ok) {
          const blob = await response.blob();
          if (!active) return;
          const next = URL.createObjectURL(blob);
          setFrame(next);
          if (objectUrl) URL.revokeObjectURL(objectUrl);
          objectUrl = next;
        } else if (response.status !== 428) {
          throw new Error("Could not load the AAVSO verification screen.");
        }
      } catch (cause) { if (active) setError(apiErrorMessage(cause, "Could not load verification")); }
      loading = false;
      if (active) schedule(changed ? 80 : 900);
    };
    // Coalesce a burst of edits and never race a newer frame with an older one.
    refreshAfterInput.current = () => {
      changed = true;
      if (!loading) schedule(80);
    };
    void refresh();
    return () => { active = false; refreshAfterInput.current = null; clearTimeout(timer); if (objectUrl) URL.revokeObjectURL(objectUrl); };
  }, [endpoint]);

  const act = async (command: Record<string, unknown>) => {
    pending.current += 1;
    setSending(true);
    const send = async () => {
    setError("");
    try {
      const response = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(command), signal: AbortSignal.timeout(15_000) });
      await readApiResponse(response, "Could not send verification input");
      if (pending.current === 1 && command.action !== "continue" && command.action !== "cancel") refreshAfterInput.current?.();
    } catch (cause) { setError(apiErrorMessage(cause, "Could not send verification input")); }
    finally { pending.current -= 1; setSending(pending.current > 0); }
    };
    queue.current = queue.current.then(send, send);
    await queue.current;
  };
  const point = (event: PointerEvent<HTMLDivElement>) => {
    const bounds = event.currentTarget.getBoundingClientRect();
    return { x: Math.max(0, Math.min(1279, (event.clientX - bounds.left) * 1280 / bounds.width)), y: Math.max(0, Math.min(799, (event.clientY - bounds.top) * 800 / bounds.height)) };
  };
  const release = (event: PointerEvent<HTMLDivElement>) => {
    const start = pointer.current;
    pointer.current = null;
    if (!start) return;
    const end = point(event);
    const drag = Math.hypot(end.x - start.x, end.y - start.y) > 6;
    void act(drag ? { action: "drag", ...start, end_x: end.x, end_y: end.y } : { action: "click", ...end });
  };
  const key = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === "Escape") { event.preventDefault(); event.currentTarget.blur(); return; }
    const allowed = ["Enter", "Tab", "Backspace", "Delete", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", " "];
    if (allowed.includes(event.key)) {
      event.preventDefault();
      void act({ action: "key", key: event.key === " " ? "Space" : event.key === "Tab" && event.shiftKey ? "Shift+Tab" : event.key });
    } else if (event.key.length === 1) {
      event.preventDefault();
      void act({ action: "text", text: event.key });
    }
  };

  return <section className="aavso-verification" aria-label="AAVSO human verification">
    <div className="aavso-verification__heading"><ShieldCheck /><strong>{account ? "Finish your AAVSO account" : "AAVSO needs your verification"}</strong><button type="button" className="secondary-button" onClick={() => { const next = !zoomed; setZoomed(next); if (next) requestAnimationFrame(() => { if (viewport.current) { viewport.current.scrollLeft = Math.max(0, (1280 - viewport.current.clientWidth) / 2); viewport.current.scrollTop = Math.max(0, (800 - viewport.current.clientHeight) / 2); } }); }}>{zoomed ? "Fit screen" : "Zoom in"}</button></div>
    {account ? <>
      <p>AAVSO emailed you a link. Paste it here, complete any details AAVSO asks for on its screen below, then choose Continue.</p>
      <div className="aavso-verification__text"><label>Link from AAVSO’s email<input value={link} onChange={event => setLink(event.target.value)} maxLength={2048} inputMode="url" autoComplete="off" placeholder="https://"
        onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); if (link.trim()) void act({ action: "open", url: link.trim() }).then(() => setLink("")); } }} /></label>
        <button className="secondary-button" type="button" disabled={sending || !link.trim()} onClick={() => void act({ action: "open", url: link.trim() }).then(() => setLink(""))}>Open link</button></div>
    </> : <p>Complete the check below, then choose Continue.</p>}
    <div ref={viewport} className="aavso-verification__scroll"><div ref={screen} className={`aavso-verification__screen${zoomed ? " aavso-verification__screen--zoomed" : ""}`} role="group" aria-label="Live AAVSO screen. Click or drag to interact. Use the text field below for codes. Escape leaves the screen controls." tabIndex={0} onKeyDown={key} onPointerDown={event => { if (event.button !== 0 || sending) return; pointer.current = point(event); event.currentTarget.setPointerCapture(event.pointerId); event.currentTarget.focus({ preventScroll: true }); }} onPointerUp={release} onPointerCancel={() => { pointer.current = null; }}>
      {frame ? <img src={frame} alt="Current AAVSO verification challenge" draggable={false} width={1280} height={800} /> : <div className="aavso-verification__loading"><LoaderCircle className="spin" />Loading AAVSO screen</div>}
    </div></div>
    {zoomed && <div className="aavso-verification__controls" aria-label="Move zoomed view"><button className="text-button" type="button" onClick={() => viewport.current?.scrollBy({ left: -220 })}>View left</button><button className="text-button" type="button" onClick={() => viewport.current?.scrollBy({ left: 220 })}>View right</button><button className="text-button" type="button" onClick={() => viewport.current?.scrollBy({ top: -180 })}>View up</button><button className="text-button" type="button" onClick={() => viewport.current?.scrollBy({ top: 180 })}>View down</button></div>}
    <div className="aavso-verification__text"><label>{account ? "Text to type into AAVSO’s form" : "Verification text or code"}<input value={text} onChange={event => setText(event.target.value)} maxLength={1024} autoComplete="off" onKeyDown={event => { if (event.key === "Enter") { event.preventDefault(); void act({ action: "text", text }); setText(""); } }} /></label><button className="secondary-button" type="button" disabled={sending || !text} onClick={() => { void act({ action: "text", text }); setText(""); }}>Type into selected field</button></div>
    <div className="aavso-verification__controls"><button className="text-button" type="button" disabled={sending} onClick={() => void act({ action: "key", key: "Tab" })}>Tab</button><button className="text-button" type="button" disabled={sending} onClick={() => void act({ action: "key", key: "Enter" })}>Enter</button><button className="text-button" type="button" disabled={sending} onClick={() => void act({ action: "scroll", x: 1100, y: 600, delta: 500 })}>Scroll down</button><button className="text-button" type="button" disabled={sending} onClick={() => void act({ action: "scroll", x: 1100, y: 200, delta: -500 })}>Scroll up</button></div>
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
    <div className="modal-actions"><button className="secondary-button" type="button" disabled={sending} onClick={() => void act({ action: "cancel" })}>Cancel verification</button><button className="primary-button" type="button" disabled={sending} onClick={() => void act({ action: "continue" })}>{sending && <LoaderCircle className="spin" />}Continue</button></div>
  </section>;
}
