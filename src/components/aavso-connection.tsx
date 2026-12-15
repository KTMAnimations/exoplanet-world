"use client";

import { AavsoVerification } from "@/components/aavso-verification";
import { Check, LoaderCircle, LockKeyhole } from "lucide-react";
import { apiErrorMessage, readApiPayload, readApiResponse } from "@/lib/api-response";
import { type FormEvent, useEffect, useRef, useState } from "react";

type Connection = { state: "disconnected" | "connecting" | "verification" | "connected" | "failed"; connected: boolean; account?: boolean; percent?: number; message?: string; observerCode?: string; errorCode?: string; error?: string };

export function AavsoConnection({ jobId, onConnected, signIn = false, autoAdvance = true }: { jobId?: string; onConnected: () => Promise<void>; signIn?: boolean; autoAdvance?: boolean }) {
  const endpoint = signIn ? "/api/auth/aavso" : "/api/aavso/connection";
  const [username, setUsername] = useState("");
  const [rememberLogin, setRememberLogin] = useState(true);
  const [creating, setCreating] = useState(false);
  const [password, setPassword] = useState("");
  const [checking, setChecking] = useState(true);
  const [sending, setSending] = useState(false);
  const [connection, setConnection] = useState<Connection | null>(null);
  const [error, setError] = useState("");
  const [stopping, setStopping] = useState(false);
  const completed = useRef(false);
  const onConnectedRef = useRef(onConnected);
  useEffect(() => { onConnectedRef.current = onConnected; }, [onConnected]);
  const generation = useRef(0);
  const busy = checking || sending || stopping || ["connecting", "verification"].includes(connection?.state ?? "");
  const percent = typeof connection?.percent === "number" && Number.isFinite(connection.percent)
    && connection.percent >= 0 && connection.percent <= 100 ? Math.round(connection.percent) : null;

  useEffect(() => {
    let active = true;
    void fetch(endpoint, { cache: "no-store", signal: AbortSignal.timeout(15_000) }).then(async (response) => {
      const payload = await readApiResponse<Connection>(response, "Could not connect to AAVSO");
      if (!active) return;
      if (response.ok) {
        setConnection(payload);
        if ((signIn || autoAdvance) && payload.state === "connected" && !completed.current) {
          completed.current = true;
          await onConnectedRef.current();
        }
        if (payload.state === "failed") setError(payload.message ?? "Sign in again.");
      }
    }).catch(cause => { if (active) { completed.current = false; setError(apiErrorMessage(cause, "Could not finish connecting to AAVSO")); } }).finally(() => { if (active) setChecking(false); });
    return () => { active = false; };
  }, [endpoint, signIn, autoAdvance]);

  useEffect(() => {
    if (connection?.state !== "connecting" && connection?.state !== "verification") return;
    let active = true;
    const currentGeneration = generation.current;
    let timer: ReturnType<typeof setTimeout>;
    const started = Date.now();
    const poll = async () => {
      try {
        const response = await fetch(endpoint, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        const payload = await readApiResponse<Connection>(response, "Could not connect to AAVSO");
        if (!active || generation.current !== currentGeneration) return;
        if (!response.ok) throw new Error(payload.error ?? "Could not check the AAVSO connection.");
        setConnection(payload);
        if (payload.state === "failed") {
          setError(payload.message ?? "Could not sign in to AAVSO.");
          return;
        }
        if (payload.state === "connected" && !completed.current) {
          completed.current = true;
          await onConnectedRef.current();
          return;
        }
        if (payload.state === "disconnected") throw new Error("The AAVSO session ended. Sign in again.");
      } catch (cause) {
        if (!active || generation.current !== currentGeneration) return;
        setError(apiErrorMessage(cause, "Could not connect to AAVSO"));
        if (Date.now() - started > 1_220_000) {
          setConnection(null);
          return;
        }
      }
      if (active) timer = setTimeout(() => void poll(), 1200);
    };
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [connection?.state, endpoint]);

  const connect = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    setSending(true);
    setError("");
    completed.current = false;
    try {
      const reuse = !signIn && connection?.state === "connected";
      if (reuse) {
        completed.current = true;
        await onConnectedRef.current();
        return;
      }
      const request = fetch(endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ username, password, jobId, rememberLogin, createAccount: creating }),
        signal: AbortSignal.timeout(20_000),
      });
      setPassword("");
      const response = await request;
      const payload = await readApiPayload<Connection>(response, "Could not connect to AAVSO");
      if (!response.ok) {
        if (response.status === 428) setConnection(null);
        throw new Error(payload.error ?? "Could not connect to AAVSO.");
      }
      setConnection(payload);
      if (payload.state === "connected" && !completed.current) {
        completed.current = true;
        await onConnectedRef.current();
      }
    } catch (cause) {
      setError(apiErrorMessage(cause, "Could not connect to AAVSO"));
    } finally {
      setSending(false);
    }
  };

  const disconnect = async () => {
    generation.current += 1;
    completed.current = true;
    setStopping(true);
    try {
      const response = await fetch(endpoint, { method: "DELETE", signal: AbortSignal.timeout(15_000) });
      if (!response.ok) throw new Error("Could not reset the AAVSO connection. Try again.");
      setConnection(null);
      setError("");
      setPassword("");
    } catch (cause) {
      setConnection(null);
      setError(apiErrorMessage(cause, "Could not reset the connection"));
    } finally { setStopping(false); }
  };

  return <form className="aavso-login" onSubmit={(event) => void connect(event)}>
    {checking ? <div className="aavso-login__checking"><LoaderCircle className="spin" />Checking connection</div> : connection?.state === "verification" ? <AavsoVerification endpoint={`${endpoint}/verification`} account={connection.account === true} /> : connection?.state === "connecting" ? <div className="aavso-login__progress" aria-live="polite">
      <div><LoaderCircle className="spin" /><span>{connection.message ?? "Connecting to AAVSO"}{percent !== null && ` · ${percent}%`}</span></div>
      <span className={`submission-progress__track${percent === null ? " run-meter--indeterminate" : ""}`} role="progressbar" aria-label={connection.message ?? "Connecting to AAVSO"} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent ?? undefined}><i style={percent === null ? undefined : { width: `${percent}%` }} /></span>
    </div> : connection?.state === "connected" ? <div className="aavso-login__connected"><Check />Connected as {connection.observerCode}</div> : <>
      <label htmlFor="aavso-username">{creating ? "Email" : "AAVSO email"}<input id="aavso-username" name="username" type="email" autoComplete="username" autoCapitalize="none" spellCheck={false} required maxLength={320} value={username} onChange={(event) => setUsername(event.target.value)} disabled={busy} /></label>
      <label htmlFor="aavso-password">Password<input id="aavso-password" name="password" type="password" autoComplete={creating ? "new-password" : "current-password"} required minLength={creating ? 8 : undefined} maxLength={1024} value={password} onChange={(event) => setPassword(event.target.value)} disabled={busy} /></label>
      <label className="aavso-login__remember"><input type="checkbox" checked={rememberLogin} disabled={busy} onChange={(event) => setRememberLogin(event.target.checked)} /> Remember my AAVSO login for submissions</label>
      {creating && <p className="field-note">Creates a free AAVSO account with this email and password.</p>}
      <button type="button" className="text-button" disabled={busy} onClick={() => { setCreating(value => !value); setError(""); }}>{creating ? "I have an AAVSO account" : "Create an AAVSO account"}</button>
      {signIn && <p className="settings-note">For account security, we keep your IP address for 30 days after each sign-in.</p>}
    </>}
    {error && <p className="field-note field-note--error" role="alert">{error}</p>}
    {connection?.errorCode === "setup_mismatch" ? <a className="aavso-login__help" href="https://apps.aavso.org/v2/accounts/settings/" target="_blank" rel="noreferrer">Open AAVSO account settings</a> : null}
    {connection?.state !== "verification" && <div className="modal-actions">
      {connection?.state === "connecting" ? <button type="button" className="secondary-button" disabled={stopping} onClick={() => void disconnect()}>{stopping ? "Cancelling…" : "Cancel"}</button> : <>
        {connection?.state === "connected" && <button type="button" className="secondary-button" disabled={busy} onClick={() => void disconnect()}>Use another account</button>}
        <button className="primary-button" type="submit" disabled={busy}>{busy ? <LoaderCircle className="spin" /> : <LockKeyhole />}{sending ? "Connecting…" : connection?.state === "connected" ? "Continue" : creating ? "Create account" : "Connect AAVSO"}</button>
      </>}
    </div>}
  </form>;
}
