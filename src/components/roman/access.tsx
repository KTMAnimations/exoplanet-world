"use client";

import Link from "next/link";
import { createContext, useContext, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ArrowLeft, LockKeyhole } from "lucide-react";
import styles from "./access.module.css";

const access = "/api/roman/access";

export function RomanPassword() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const field = useRef<HTMLInputElement>(null);

  async function open(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !field.current?.value) return;
    const body = JSON.stringify({ password: field.current.value });
    field.current.value = "";
    setBusy(true);
    setError("");
    try {
      const result = await fetch(access, {
        method: "POST", cache: "no-store", headers: { "Content-Type": "application/json" }, body,
      });
      if (result.ok) {
        window.location.reload();
        return;
      }
      if (result.status === 429) {
        const seconds = Number(result.headers.get("Retry-After")) || 60;
        setError(seconds < 60 ? "Please try again in a few seconds." : `Try again in ${Math.ceil(seconds / 60)} min.`);
      } else {
        setError(result.status === 403 ? "Incorrect password." : "Could not unlock the workspace. Try again.");
      }
    } catch {
      setError("Could not connect. Try again.");
    }
    setBusy(false);
    field.current?.focus();
  }

  return <div className={styles.container}>
    <form className={styles.card} method="post" onSubmit={open} aria-busy={busy}>
      <LockKeyhole aria-hidden="true" size={22} />
      <h1>Private workspace</h1>
      <label htmlFor="workspace-password">Password</label>
      <input type="password" id="workspace-password" ref={field} maxLength={256} required
        autoComplete="current-password" readOnly={busy}
        aria-invalid={!!error} aria-describedby={error ? "access-error" : undefined} />
      {error && <p role="alert" id="access-error">{error}</p>}
      <button type="submit" className="primary-button" disabled={busy}>{busy ? "Checking…" : "Unlock"}</button>
    </form>
  </div>;
}

export const LockAction = createContext<ReactNode>(null);

export function Back({ href = "/roman", children = "Roman" }: { href?: string; children?: ReactNode }) {
  const lock = useContext(LockAction);
  return <div className={styles.bar}>
    <Link href={href} prefetch={false}><ArrowLeft size={16} aria-hidden />{children}</Link>
    {lock}
  </div>;
}

export function RomanGrant({ expires, children }: { expires: number; children: ReactNode }) {
  const [locked, setLocked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    const hide = () => setLocked(true);
    const verify = () => {
      if (document.hidden) return;
      if (Date.now() >= expires) return hide();
      void fetch(access, { cache: "no-store" })
        .then(result => { if (result.status === 403) hide(); })
        .catch(() => { /* The API checks every request, including after reconnection. */ });
    };
    const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("private-workspace") : null;
    const timer = window.setTimeout(hide, Math.max(0, expires - Date.now()));
    channel?.addEventListener("message", hide);
    window.addEventListener("roman-locked", hide);
    window.addEventListener("pageshow", verify);
    document.addEventListener("visibilitychange", verify);
    verify();
    return () => {
      window.clearTimeout(timer);
      channel?.close();
      window.removeEventListener("roman-locked", hide);
      window.removeEventListener("pageshow", verify);
      document.removeEventListener("visibilitychange", verify);
    };
  }, [expires]);

  async function lock() {
    setBusy(true);
    try {
      const result = await fetch(access, { method: "DELETE", cache: "no-store" });
      if (!result.ok) throw new Error();
      setLocked(true);
      if (typeof BroadcastChannel !== "undefined") {
        const channel = new BroadcastChannel("private-workspace");
        channel.postMessage("lock");
        channel.close();
      }
      window.location.reload();
    } catch {
      setBusy(false);
      setError(true);
    }
  }
  if (locked) return <RomanPassword />;
  const action = <div className={styles.lock}>
    {error && <span role="alert">Could not lock. Try again.</span>}
    <button type="button" className="text-button" onClick={lock} disabled={busy} aria-label="Lock workspace" title="Lock workspace">
      <LockKeyhole aria-hidden="true" size={15} /><span>Lock workspace</span>
    </button>
  </div>;
  return <LockAction.Provider value={action}>{children}</LockAction.Provider>;
}
