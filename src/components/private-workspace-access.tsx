"use client";

import { createContext, useContext, useCallback, useEffect, useId, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import Link from "next/link";
import { ArrowRight, LoaderCircle, LockKeyhole } from "lucide-react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import { discoveryRestarting } from "@/lib/discovery-client";
import styles from "./private-workspace-access.module.css";

async function accessRequest(method = "GET", password?: string, signal?: AbortSignal) {
  const response = await fetch("/api/discovery/access", {
    method, cache: "no-store",
    signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15_000)]) : AbortSignal.timeout(15_000),
    ...(password !== undefined ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password }) } : {}),
  });
  return readApiResponse<{ unlocked: boolean; signed_in?: boolean }>(response, "Could not check access");
}

export function usePrivateWorkspaceAccess() {
  const revision = useRef(0);
  const [unlocked, setUnlocked] = useState(false);
  const [signedIn, setSignedIn] = useState(true);
  const [checking, setChecking] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let disposed = false;
    const controller = new AbortController();
    const check = async () => {
      const current = ++revision.current;
      try {
        const result = await accessRequest("GET", undefined, controller.signal);
        if (!disposed && current === revision.current) { setUnlocked(result.unlocked); setSignedIn(result.signed_in !== false); setError(""); }
      } catch (error) {
        if (!disposed && current === revision.current) { setUnlocked(false); setError(apiErrorMessage(error, "Could not check access")); }
      } finally { if (!disposed && current === revision.current) setChecking(false); }
    };
    const locked = () => { revision.current++; setChecking(false); setUnlocked(false); };
    const timer = window.setTimeout(() => void check(), 0);
    window.addEventListener("focus", check, { signal: controller.signal });
    window.addEventListener("discovery-locked", locked, { signal: controller.signal });
    return () => { disposed = true; window.clearTimeout(timer); controller.abort(); };
  }, []);
  const unlock = useCallback(async (password: string) => {
    revision.current++;
    setBusy(true); setError("");
    try { const result = await accessRequest("POST", password); setUnlocked(result.unlocked); return result.unlocked; }
    catch (error) { setError(apiErrorMessage(error, "Could not unlock")); return false; }
    finally { setBusy(false); }
  }, []);
  const lock = useCallback(async () => {
    revision.current++;
    setBusy(true); setError("");
    try { await accessRequest("DELETE"); window.dispatchEvent(new Event("discovery-locked")); }
    catch (error) { setError(apiErrorMessage(error, "Could not lock")); }
    finally { setBusy(false); }
  }, []);
  return { unlocked, signedIn, checking, busy, error, unlock, lock };
}

const WorkspaceAccessContext = createContext<ReturnType<typeof usePrivateWorkspaceAccess> | null>(null);

export function PrivateWorkspaceLock() {
  const access = useContext(WorkspaceAccessContext);
  if (!access) return null;
  return <div className={styles.lockControl}><button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>{access.error && <p className={styles.error} role="alert">{access.error}</p>}</div>;
}

export function PrivateWorkspace({ title, userId, onSignIn, children }: {
  title: string;
  userId?: string;
  onSignIn: () => void;
  children: ReactNode;
}) {
  const access = usePrivateWorkspaceAccess();
  if (access.checking || !userId || !access.unlocked) return <div className="product-page page-enter">
    <header className="page-head"><h1>{title}</h1></header>
    <PrivateWorkspacePrompt access={access} title={title} onSignIn={onSignIn} />
  </div>;
  return <WorkspaceAccessContext.Provider value={access}>{children}</WorkspaceAccessContext.Provider>;
}

export function PrivateWorkspacePrompt({ access, title, onSignIn }: {
  access: ReturnType<typeof usePrivateWorkspaceAccess>;
  title: string;
  onSignIn?: () => void;
}) {
  const [password, setPassword] = useState("");
  const id = useId();
  if (access.checking) return <div className={styles.loading} role="status"><LoaderCircle className="spin" size={18} /> Loading…</div>;
  return <section className={styles.gate} aria-label={`${title}: coming soon`}>
    <LockKeyhole size={26} aria-hidden="true" /><h2>Coming soon</h2>
    {!access.signedIn ? onSignIn
      ? <button className="primary-button" onClick={onSignIn}>Sign in with AAVSO <ArrowRight size={15} /></button>
      : <Link className="primary-button" href="/settings">Sign in with AAVSO <ArrowRight size={15} /></Link>
      : <form onSubmit={async event => { event.preventDefault(); if (await access.unlock(password)) setPassword(""); }}>
        <label htmlFor={id}>Access code</label>
        <div className={styles.inline}><input id={id} type="password" autoComplete="current-password" value={password} maxLength={256} onChange={event => setPassword(event.target.value)} required /><button className="primary-button" disabled={access.busy}>{access.busy ? "Unlocking…" : "Unlock"}<ArrowRight size={15} /></button></div>
      </form>}
    {access.error && <p className={styles.error} role="alert">{access.error} <Link href="/contact">Contact support</Link></p>}
  </section>;
}

const onRestart = (update: () => void) => { window.addEventListener("discovery-restarting", update); return () => window.removeEventListener("discovery-restarting", update); };

/** Reads wait out a worker restart instead of failing; say why the page is waiting. */
export function DiscoveryRestartNotice() {
  const restarting = useSyncExternalStore(onRestart, discoveryRestarting, () => false);
  return restarting ? <p className={styles.restarting} role="status"><LoaderCircle className="spin" size={15} /> Discover is restarting after an update. This takes a few minutes; the page will load by itself.</p> : null;
}
