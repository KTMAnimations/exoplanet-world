"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import type { JobRecord } from "@/lib/jobs";
import { localDeviceOffline, localWorkspaceUrl } from "@/lib/local-execution";
import { apiErrorMessage, readApiResponse } from "@/lib/api-response";

type Device = { id: string; name: string; port: number; last_seen_at: string };
export function LocalComputers({ accountId }: { accountId: string }) {
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [devices, setDevices] = useState<Device[]>([]);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const load = useCallback(async () => {
    const payload = await readApiResponse<{ enabled: boolean; devices: Device[] }>(await fetch("/api/local/devices", { cache: "no-store" }), "Could not load local computers");
    setEnabled(payload.enabled); setDevices(payload.devices);
  }, []);
  useEffect(() => {
    void Promise.resolve().then(() => setCode(new URLSearchParams(window.location.search).get("localCode") ?? ""));
    void Promise.resolve().then(load).catch(error => setMessage(apiErrorMessage(error, "Could not load local computers")));
    const timer = window.setInterval(() => void load().catch(() => {}), 15_000);
    return () => window.clearInterval(timer);
  }, [accountId, load]);
  async function change(method: "POST" | "DELETE", body: object) {
    setBusy(true); setMessage("");
    try {
      await readApiResponse(await fetch("/api/local/devices", { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }), "Could not update this connection");
      setCode(""); setMessage(method === "POST" ? "Computer connected. Return to its local workspace to choose your data." : "Computer disconnected. Its local data is preserved.");
      const url = new URL(window.location.href); url.searchParams.delete("localCode"); window.history.replaceState(null, "", url);
      await load();
    } catch (error) { setMessage(apiErrorMessage(error, "Could not update this connection")); }
    finally { setBusy(false); }
  }
  return <section className="settings-section" id="local-computers" aria-labelledby="local-computers-heading">
    <header className="settings-section-heading"><h2 id="local-computers-heading">Local computers</h2></header>
    <p className="settings-note">Run frame review, star selection, calibration and EXOTIC on your own computer. Original FITS files stay there; finished results sync to this account.</p>
    <a className="primary-button" href="/browser/index.html" target="_blank" rel="noreferrer">Run in this browser · no installation</a>
    {enabled === false ? <p className="settings-note">Local execution has not been enabled on this server.</p> : <>
      <a className="secondary-button" href="/api/local/download" download>Download local helper</a>
      <p className="settings-note">Requires Python 3.11. Extract the ZIP and run its launcher. The included README explains setup; no local database or Node.js is needed.</p>
      <form onSubmit={event => { event.preventDefault(); void change("POST", { code }); }} className="local-pair-form">
        <label>Connection code from the local workspace<input value={code} maxLength={12} autoComplete="off" spellCheck={false} placeholder="ABCDE–12345" onChange={event => setCode(event.target.value)} /></label>
        <button className="primary-button" disabled={busy || enabled !== true || !/^[a-f0-9]{10}$/i.test(code.replace(/[-–\s]/g, ""))}>Approve this computer</button>
      </form>
      {devices.map(device => <div className="local-device" key={device.id}><div><strong>{device.name}</strong><p className="settings-note">Last connected {new Date(device.last_seen_at).toLocaleString()}</p></div>
        {Number.isInteger(device.port) && device.port >= 1024 && device.port <= 65535 && <a className="text-button" href={`http://127.0.0.1:${device.port}/`} target="_blank" rel="noreferrer">Open on this computer ↗</a>}
        <button className="text-button" disabled={busy} onClick={() => void change("DELETE", { id: device.id })}>Disconnect</button></div>)}
    </>}
    {message && <p className="settings-note" role="status">{message}</p>}
  </section>;
}

export function LocalRunPanel({ job }: { job: JobRecord }) {
  const execution = job.execution;
  if (!execution) return null;
  const url = localWorkspaceUrl(execution, job.id);
  const offline = localDeviceOffline(execution);
  return <section className="single-task"><span className="micro-label">{execution.runtime === "browser" ? "RUNNING IN YOUR BROWSER" : "RUNNING ON YOUR COMPUTER"}</span><h2>{job.target || job.sourceName}</h2>
    <p>{job.message} · {job.progress}% · {execution.deviceName}</p>
    {job.error && <p className="star-error" role="alert">{job.error}</p>}
    <p>{execution.runtime === "browser" ? "Keep the browser workspace tab open until computation finishes. Review frames, select stars and control the reduction there." : `Review frames, select stars and control this reduction in the local workspace on ${execution.deviceName}.`}</p>
    {offline && <p role="status">This computer has not connected recently. Local work may still be running; progress will update when it reconnects.</p>}
    {url && <a className="primary-button" href={url} target="_blank" rel="noreferrer">Open local workspace ↗</a>}
    <Link className="text-button" href="/settings#local-computers">Manage local computers</Link>
  </section>;
}
