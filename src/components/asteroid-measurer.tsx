"use client";
import { useState } from "react";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";
import styles from "./asteroids.module.css";

export type AsteroidMeasurer = { name: string; consent_at: string; observer_code?: string };

// The name an account's measurements carry in MPC records. Saved once with consent; editable later.
export function MeasurerName({ measurer, reason, onSaved }: { measurer: AsteroidMeasurer | null; reason?: string; onSaved: (value: AsteroidMeasurer) => void }) {
  const [name, setName] = useState(""), [consent, setConsent] = useState(false), [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const save = async () => {
    setBusy(true); setError("");
    try {
      const response = await fetch("/api/asteroids/measurer", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name: name.trim(), consent }), cache: "no-store" });
      onSaved(await readApiResponse<AsteroidMeasurer>(response, "Your name was not saved")); setEditing(false);
    } catch (e) { setError(apiErrorMessage(e, "Your name was not saved")); } finally { setBusy(false); }
  };
  return <section className={styles.task} aria-label="Your name for MPC records">
    <h2>Your name on submissions</h2>
    {measurer && !editing ? <p>Listed as <strong>{measurer.name}</strong> · agreed {measurer.consent_at.slice(0, 10)}. <button className="text-button" onClick={() => { setName(measurer.name); setEditing(true); }}>Change</button></p> : <>
      {reason && <p>{reason}</p>}
      <p>Minor Planet Center records are public and permanent. Measurements are only submitted under a real name: first and middle initials, then surname, as in A. B. Smith.</p>
      <label className={styles.runSearch}>Name<input value={name} maxLength={80} placeholder="A. B. Smith" onChange={e => setName(e.target.value)} /></label>
      <label className={styles.consent}><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} /> I agree to this name appearing in MPC submissions of my measurements.</label>
      <div className="action-row"><button className="primary-button" disabled={busy || !consent || name.trim().length < 2} onClick={() => void save()}>Save</button>{editing && <button className="text-button" onClick={() => setEditing(false)}>Cancel</button>}</div>
      {error && <p className={styles.error} role="alert">{error}</p>}
    </>}
  </section>;
}
