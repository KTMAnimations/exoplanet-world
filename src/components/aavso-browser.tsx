"use client";

/* eslint-disable @next/next/no-img-element */

import { Check, LoaderCircle, LockKeyhole, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

type BrowserFrame = { image: string; width: number; height: number; host: string; loggedIn: boolean; connected: boolean };
type BrowserAction = { type: string; x?: number; y?: number; text?: string; key?: string; delta_x?: number; delta_y?: number };

export function AavsoBrowser({ jobId, onConnected }: { jobId?: string; onConnected: () => Promise<void> }) {
  const [frame, setFrame] = useState<BrowserFrame | null>(null);
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const keyboard = useRef<HTMLTextAreaElement>(null);
  const screen = useRef<HTMLDivElement>(null);
  const queue = useRef(Promise.resolve());
  const pending = useRef(0);
  const lastText = useRef<BrowserAction | null>(null);

  const request = useCallback(async (body: Record<string, unknown>) => {
    const response = await fetch("/api/aavso/browser", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const payload = await response.json() as { error?: string };
    if (!response.ok) throw new Error(payload.error ?? "AAVSO did not respond.");
  }, []);

  const connect = useCallback(async (reset = false) => {
    setReady(false);
    setError("");
    try {
      await request({ type: "connect", reset, viewportWidth: Math.max(360, Math.min(1280, Math.round(screen.current?.clientWidth ?? 1280))) });
      setReady(true);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not open AAVSO.");
    }
  }, [request]);

  useEffect(() => {
    let active = true;
    void request({ type: "connect", viewportWidth: Math.max(360, Math.min(1280, Math.round(screen.current?.clientWidth ?? 1280))) }).then(() => { if (active) setReady(true); }).catch((cause: unknown) => {
      if (active) setError(cause instanceof Error ? cause.message : "Could not open AAVSO.");
    });
    return () => { active = false; };
  }, [request]);

  useEffect(() => {
    if (!ready || busy) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!pending.current) {
        try {
          const response = await fetch("/api/aavso/browser", { cache: "no-store" });
          const payload = await response.json() as BrowserFrame & { error?: string };
          if (!cancelled && (response.status === 401 || response.status === 428)) {
            setReady(false);
            setFrame(null);
            setError(payload.error ?? "Restart sign-in to reconnect AAVSO.");
            return;
          }
          if (!response.ok) throw new Error(payload.error ?? "AAVSO is loading.");
          if (!cancelled) setFrame(payload);
        } catch (cause) {
          if (!cancelled) setError(cause instanceof Error ? cause.message : "AAVSO is loading.");
        }
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 900);
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [ready, busy]);

  const action = useCallback((input: BrowserAction) => {
    if (input.type === "text" && lastText.current && (lastText.current.text?.length ?? 0) + (input.text?.length ?? 0) <= 4096) {
      lastText.current.text = (lastText.current.text ?? "") + (input.text ?? "");
      return;
    }
    lastText.current = input.type === "text" ? input : null;
    pending.current += 1;
    queue.current = queue.current.then(async () => {
      if (input.type === "text") await new Promise((resolve) => setTimeout(resolve, 70));
      if (lastText.current === input) lastText.current = null;
      try { await request(input); }
      catch (cause) { setError(cause instanceof Error ? cause.message : "Browser input did not arrive."); }
      finally { pending.current -= 1; }
    });
  }, [request]);

  useEffect(() => {
    const element = screen.current;
    if (!element || !frame || busy) return;
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      action({ type: "scroll", delta_x: Math.max(-2000, Math.min(2000, event.deltaX)), delta_y: Math.max(-2000, Math.min(2000, event.deltaY)) });
    };
    element.addEventListener("wheel", wheel, { passive: false });
    return () => element.removeEventListener("wheel", wheel);
  }, [frame, busy, action]);

  const finish = async () => {
    setBusy(true);
    setError("");
    try {
      await queue.current;
      const response = await fetch("/api/aavso/browser/finish", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ jobId }) });
      const payload = await response.json() as { error?: string };
      if (!response.ok) throw new Error(payload.error ?? "AAVSO setup did not finish.");
      await onConnected();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "AAVSO setup did not finish.");
    } finally {
      setBusy(false);
    }
  };

  return <div className="connected-browser">
    <div className="connected-browser__toolbar"><span><LockKeyhole />{frame?.host ?? "AAVSO"}</span><div><button className="text-button" disabled={busy} onClick={() => action({ type: "settings" })}>Account</button><button className="icon-button" aria-label="Refresh AAVSO browser" disabled={!ready || busy} onClick={() => action({ type: "reload" })}><RefreshCw /></button></div></div>
    <div className="connected-browser__screen" ref={screen} style={frame ? { aspectRatio: `${frame.width} / ${frame.height}` } : undefined} role="application" aria-label="Connected AAVSO browser" tabIndex={0} onFocus={() => keyboard.current?.focus()} onClick={(event) => {
      if (!frame || busy) return;
      const bounds = event.currentTarget.getBoundingClientRect();
      action({ type: "click", x: (event.clientX - bounds.left) * frame.width / bounds.width, y: (event.clientY - bounds.top) * frame.height / bounds.height });
      keyboard.current?.focus();
    }}>
      {frame ? <img src={`data:image/jpeg;base64,${frame.image}`} alt={`Live AAVSO browser on ${frame.host}`} draggable={false} /> : <span className="connected-browser__loading"><LoaderCircle className="spin" />Opening AAVSO</span>}
      {busy && <div className="connected-browser__working"><LoaderCircle className="spin" /><strong>{jobId ? "Preparing site and equipment from your ZIP" : "Connecting your observer code"}</strong></div>}
    </div>
    <textarea ref={keyboard} className="connected-browser__keyboard" aria-label="AAVSO browser keyboard input" autoComplete="off" autoCapitalize="off" spellCheck={false} value="" disabled={busy} onChange={(event) => {
      if (event.target.value) action({ type: "text", text: event.target.value });
    }} onPaste={(event) => { event.preventDefault(); action({ type: "text", text: event.clipboardData.getData("text").slice(0, 4096) }); }} onKeyDown={(event) => {
      if (event.ctrlKey || event.metaKey) {
        const key = event.key.toLowerCase();
        if (["a", "c", "x"].includes(key)) { event.preventDefault(); action({ type: "key", key: `Control+${key}` }); }
        return;
      }
      if (["Tab", "Enter", "Backspace", "Delete", "Escape", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End", "PageUp", "PageDown"].includes(event.key)) {
        event.preventDefault();
        action({ type: "key", key: event.key === "Tab" && event.shiftKey ? "Shift+Tab" : event.key });
      }
    }} />
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
    <div className="modal-actions"><button className="secondary-button" disabled={busy} onClick={() => { setFrame(null); void connect(true); }}>Restart sign-in</button><button className="primary-button" disabled={!frame?.loggedIn || busy} onClick={() => void finish()}>{busy ? <LoaderCircle className="spin" /> : <Check />}{busy ? "Preparing setup" : jobId ? "Connect and prepare setup" : "Connect account"}</button></div>
  </div>;
}
