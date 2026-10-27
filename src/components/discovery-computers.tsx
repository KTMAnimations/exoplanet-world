"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { discoveryApi, discoveryErrorText } from "@/lib/discovery-client";
import styles from "./discovery.module.css";

type ComputerJob = { id: string; targets: string[]; progress: number; message: string };
type Computer = { id: string; name: string; enabled: boolean; online: boolean; state: string; error?: string;
  last_seen_at?: number; worker_count?: number; jobs?: ComputerJob[]; job: ComputerJob | null };
const states: Record<string, string> = { not_connected: "Waiting for an updated helper", offline: "Offline", idle: "Waiting for a search",
  running: "Searching", pausing: "Finishing, then pausing", paused: "Paused", update_required: "Helper update required",
  waiting_for_observations: "Waiting for local observations" };

export function DiscoveryComputers() {
  const [computers, setComputers] = useState<Computer[]>([]);
  const [enabled, setEnabled] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const generation = useRef(0);
  const load = useCallback(async () => {
    const current = ++generation.current;
    try {
      const payload = await discoveryApi<{ enabled: boolean; computers: Computer[] }>("computers");
      if (current !== generation.current) return;
      setComputers(payload.computers); setEnabled(payload.enabled); setError("");
    } catch (reason) { if (current === generation.current) setError(discoveryErrorText(reason)); }
  }, []);
  useEffect(() => {
    const requestGeneration = generation;
    let pending = false;
    const poll = async () => { if (pending) return; pending = true; await load(); pending = false; };
    const initial = setTimeout(() => void poll(), 0);
    const timer = setInterval(() => { if (!document.hidden) void poll(); }, 10_000);
    return () => { requestGeneration.current++; clearTimeout(initial); clearInterval(timer); };
  }, [load]);
  async function toggle(computer: Computer) {
    setBusy(computer.id);
    try {
      await discoveryApi(`computers/${computer.id}`, "POST", { enabled: !computer.enabled });
      await load();
    } catch (reason) { setError(discoveryErrorText(reason)); }
    finally { setBusy(null); }
  }
  return <section className={styles.computers} aria-labelledby="discovery-computers-heading">
    <div className={styles.computerHeading}><h2 id="discovery-computers-heading">Your computers</h2><Link href="/settings#local-computers">Connect a computer</Link></div>
    <p>Use the local helper on macOS or Linux to search alongside the server. Each computer runs parallel searches within its CPU and memory capacity. Results join this shared survey. Keep the helper running and the computer awake.</p>
    {enabled === false ? <p>Local helpers are unavailable on this server.</p> : enabled === null && !error ? <p>Loading computers…</p> : !computers.length && !error ? <p>Connect a computer in Settings, then enable discovery here.</p> : null}
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button></p>}
    {computers.map(computer => {
      const jobs = computer.jobs ?? (computer.job ? [computer.job] : []);
      const workers = computer.worker_count ?? 1;
      return <div className={styles.computer} key={computer.id}>
      <div><strong>{computer.name}</strong><p role="status">{states[computer.state] ?? "Status unavailable"}{computer.state === "offline" && computer.last_seen_at ? ` · Last seen ${new Date(computer.last_seen_at * 1000).toLocaleString()}` : ""}</p>
        {(computer.worker_count !== undefined || computer.last_seen_at || jobs.length > 0) && <p>{jobs.length} {jobs.length === 1 ? "search" : "searches"} assigned · {workers} {workers === 1 ? "worker" : "workers"} {computer.online ? "available" : "configured"}</p>}
        {jobs.map(job => <p key={job.id}><Link href={`/discover/${job.id}`}>TIC {job.targets.join(", ")}</Link> · {job.progress}% · {job.message}</p>)}
        {computer.error && <p className={styles.error}>{discoveryErrorText(new Error(computer.error))}</p>}
        {computer.state === "update_required" && <a href="/api/local/download" download>Download updated helper</a>}
      </div>
      <button className="secondary-button" disabled={busy !== null || enabled !== true} onClick={() => void toggle(computer)}>
        {busy === computer.id ? "Saving…" : computer.enabled ? jobs.length > 1 ? "Pause after these searches" : jobs.length === 1 ? "Pause after this search" : "Pause" : "Enable discovery"}
      </button>
    </div>; })}
    {!!computers.length && <p>Pausing a computer lets all its current searches finish and sync. The survey’s Pause button stops computation on every connected computer; controls reach helpers on their next check-in.</p>}
  </section>;
}
