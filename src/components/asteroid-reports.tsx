"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { readApiResponse, apiErrorMessage } from "@/lib/api-response";
import { asteroidObjectHref, REPORT_STATUS, type AsteroidBatch, type AsteroidReport } from "@/lib/asteroids";
import { objectName } from "./asteroid-objects";
import styles from "./asteroids.module.css";

const yes = (value: boolean) => value ? "✓" : "—";
const fetchReport = async (signal?: AbortSignal) => readApiResponse<AsteroidReport>(await fetch("/api/asteroids/reports", { cache: "no-store", signal }), "Could not load reports");
const mpcText = (check: AsteroidReport["items"][number]["mpc"]) => check.state === "reported" ? `${check.matching_exposures} / ${check.our_exposures} exposures already reported`
  : check.state === "clear" ? `Not reported (${check.station_observations} W84 observations on record)` : check.state === "unavailable" ? "Lookup failed" : check.state === "not_applicable" ? "No designation" : "Not checked";

export function AsteroidReports() {
  const [report, setReport] = useState<AsteroidReport | null>(null), [error, setError] = useState(""), [busy, setBusy] = useState("");
  const [name, setName] = useState(""), [consent, setConsent] = useState(false), [editing, setEditing] = useState(false);
  const [submissionIds, setSubmissionIds] = useState<Record<string, string>>({}), [observerDrafts, setObserverDrafts] = useState<Record<string, string>>({});
  useEffect(() => {
    const controller = new AbortController();
    void fetchReport(controller.signal).then(data => { setReport(data); setError(""); }).catch(e => { if (!controller.signal.aborted) setError(apiErrorMessage(e, "Could not load reports")); });
    return () => controller.abort();
  }, []);
  const post = async (label: string, path: string, body: unknown) => {
    setBusy(label); setError("");
    try {
      await readApiResponse(await fetch(`/api/asteroids/${path}`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), cache: "no-store" }), "The change was not saved");
      setReport(await fetchReport());
    } catch (e) { setError(apiErrorMessage(e, "The change was not saved")); } finally { setBusy(""); }
  };
  if (error && !report) return <p className={styles.error} role="alert">{error}</p>;
  if (!report) return <p role="status">Loading reports…</p>;
  const ready = report.items.filter(i => i.status === "ready").length;
  const batchLabel = (batch: AsteroidBatch) => `Batch ${batch.id} · ${batch.objects.length} object${batch.objects.length === 1 ? "" : "s"} · ${batch.state}`;
  return <section className={styles.history} aria-label="Reports">
    {error && <p className={styles.error} role="alert">{error}</p>}
    <section className={styles.task} aria-label="Your name for MPC records">
      <h2>Your name on submissions</h2>
      {report.measurer && !editing ? <p>Listed as <strong>{report.measurer.name}</strong> · agreed {report.measurer.consent_at.slice(0, 10)}. <button className="text-button" onClick={() => { setName(report.measurer!.name); setEditing(true); }}>Change</button></p> : <>
        <p>Minor Planet Center records are public and permanent. Measurements are only submitted under a real name, given as initials and surname.</p>
        <label className={styles.runSearch}>Name<input value={name} maxLength={80} placeholder="A. Smith" onChange={e => setName(e.target.value)} /></label>
        <label className={styles.consent}><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} /> I agree to this name appearing in MPC submissions of my measurements.</label>
        <div className="action-row"><button className="primary-button" disabled={!!busy || !consent || name.trim().length < 2} onClick={() => void post("measurer", "measurer", { name: name.trim(), consent }).then(() => setEditing(false))}>Save</button>{editing && <button className="text-button" onClick={() => setEditing(false)}>Cancel</button>}</div>
      </>}
    </section>
    <div className={styles.runHeading}><h2>Readiness</h2>{report.admin && <button className="secondary-button" disabled={!!busy || !ready} onClick={() => void post("batch", "reports/batches", {})}>Create batch{ready ? ` · ${ready}` : ""}</button>}</div>
    <div className={styles.runTable}><table><thead><tr><th scope="col">Object</th><th scope="col">Yes reviews</th><th scope="col">Catalogs</th><th scope="col">Mag</th><th scope="col">At the MPC</th><th scope="col">Name</th><th scope="col">Approved</th><th scope="col">Status</th>{report.admin && <th scope="col"><span className={styles.srOnly}>Actions</span></th>}</tr></thead><tbody>
      {report.items.map(item => <tr key={item.key}><td><Link href={asteroidObjectHref(item.key)}>{objectName(item)}</Link></td><td>{item.reviews.yes} / {item.reviews.needed}</td><td>{yes(item.catalogs)}</td><td>{yes(item.magnitudes)}</td><td>{mpcText(item.mpc)}</td><td>{yes(item.names)}</td><td>{item.approval ? item.approval.approved_at.slice(0, 10) : "—"}</td><td>{REPORT_STATUS[item.status]}{item.batch ? ` · ${item.batch.id}` : ""}</td>
        {report.admin && <td className={styles.runTabs}>{item.mpc.state !== "not_applicable" && <button className="text-button" disabled={!!busy} onClick={() => void post(item.key, "reports/check", { key: item.key })}>{busy === item.key ? "Checking…" : item.mpc.state === "unchecked" ? "Check MPC" : "Recheck"}</button>}{!item.batch && item.status !== "already_reported" && <button className="text-button" disabled={!!busy} onClick={() => void post(item.key, "reports/approve", { key: item.key, approved: !item.approval })}>{item.approval ? "Withdraw approval" : "Approve"}</button>}</td>}
      </tr>)}
    </tbody></table></div>
    {!report.items.length && <p>No measured objects yet.</p>}
    {!!report.batches.length && <><h2>Batches</h2>{report.batches.map(batch => <article key={batch.id} className={styles.batch} aria-label={batchLabel(batch)}>
      <div className={styles.runHeading}><h3>{batchLabel(batch)}</h3><span>{batch.created_at.slice(0, 10)}{batch.submission_id ? ` · MPC ${batch.submission_id}` : ""}</span></div>
      <p>Submitter: {batch.submitter ?? "—"} · Original observers: {batch.observers.join(", ") || "—"}</p>
      {report.admin && batch.state === "draft" && <>
        <label className={styles.runSearch}>Original observers (comma-separated)<input value={observerDrafts[batch.id] ?? batch.observers.join(", ")} onChange={e => setObserverDrafts(d => ({ ...d, [batch.id]: e.target.value }))} onBlur={() => { const draft = observerDrafts[batch.id]; if (draft !== undefined && draft !== batch.observers.join(", ")) void post(batch.id, `reports/batches/${batch.id}`, { action: "update", observers: draft.split(",").map(s => s.trim()).filter(Boolean) }); }} /></label>
        <div className="action-row">
          <a className="secondary-button" href={`/api/asteroids/reports/batches/${batch.id}/ades`} download>Download ADES</a>
          <label className={styles.runSearch}>MPC Submission-ID<input value={submissionIds[batch.id] ?? ""} maxLength={60} onChange={e => setSubmissionIds(d => ({ ...d, [batch.id]: e.target.value }))} /></label>
          <button className="text-button" disabled={!!busy || !(submissionIds[batch.id] ?? "").trim()} onClick={() => void post(batch.id, `reports/batches/${batch.id}`, { action: "submitted", submission_id: submissionIds[batch.id].trim() })}>Mark submitted</button>
          <button className="text-button" disabled={!!busy} onClick={() => void post(batch.id, `reports/batches/${batch.id}`, { action: "reopen" })}>Discard batch</button>
        </div>
      </>}
      {report.admin && batch.state === "submitted" && <div className="action-row"><a className="text-button" href={`/api/asteroids/reports/batches/${batch.id}/ades`} download>Download ADES</a><button className="text-button" disabled={!!busy} onClick={() => void post(batch.id, `reports/batches/${batch.id}`, { action: "accepted" })}>Mark accepted</button><button className="text-button" disabled={!!busy} onClick={() => void post(batch.id, `reports/batches/${batch.id}`, { action: "rejected" })}>Mark rejected</button></div>}
      {report.admin && batch.state === "rejected" && <div className="action-row"><button className="text-button" disabled={!!busy} onClick={() => void post(batch.id, `reports/batches/${batch.id}`, { action: "reopen" })}>Release objects for a new batch</button></div>}
    </article>)}</>}
    <p className={styles.savedDecision}>Nothing is sent to the MPC from this site. An administrator downloads each batch and submits it; archival DECam measurements go through the MPC&apos;s archival-observation review first.</p>
  </section>;
}
