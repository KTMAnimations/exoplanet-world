"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowRight, LoaderCircle, Pause, Play } from "lucide-react";
import { BrowserContributor, type ContributionState } from "@/lib/discovery-contributor";
import styles from "./discovery.module.css";
import { KeepRunningAction } from "./keep-running";

const initial: ContributionState = { phase: "idle", submitted: 0, message: "", progress: null, checks: null };
const stopped = new Set(["idle", "error", "another-tab", "update-required"]);

export function DiscoveryContribute() {
  const controller = useRef<BrowserContributor | null>(null);
  const [state, setState] = useState(initial);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let mounted = true;
    const client = controller.current ?? new BrowserContributor(setState);
    controller.current = client;
    void client.status().finally(() => { if (mounted) setReady(true); });
    return () => { mounted = false; controller.current = null; client.dispose(); };
  }, []);
  const active = !stopped.has(state.phase);
  const start = () => {
    const client = controller.current ?? new BrowserContributor(setState);
    controller.current = client;
    void client.start(state.phase === "another-tab");
  };
  const usage = "Uses this device's CPU and data. Keep this page open.";
  return <div className={styles.contributionControl} role="group" aria-label="Discovery contribution">
    <span id="discovery-contribution-usage" className="sr-only">{usage}</span>
    <div className={styles.contributionActions}>
      {active ? <button className="secondary-button" onClick={() => controller.current?.pause()}><Pause size={16} />Pause contribution</button>
        : state.phase === "update-required" ? <button className="primary-button" onClick={() => window.location.reload()}>Reload to continue<ArrowRight size={16} /></button>
        : <button className="primary-button" disabled={!ready} aria-describedby="discovery-contribution-usage" title={usage} onClick={start}><Play size={16} />{state.phase === "another-tab" ? "Move contribution here" : state.phase === "error" ? "Retry contribution" : "Contribute"}</button>}
      {state.submitted > 0 && <span className={styles.contributionCount} title="Completed searches">{state.submitted.toLocaleString()} {state.submitted === 1 ? "search" : "searches"}</span>}
      <KeepRunningAction activity={active ? { title: "TESS Discovery", message: state.message || "Starting…", percent: state.progress } : null} />
    </div>
    {(state.message || !ready || active) && <p className={styles.contributionMessage} role={state.phase === "error" ? "alert" : "status"}>
      {active && <LoaderCircle size={14} aria-hidden="true" className={state.phase === "working" || state.phase === "loading" || state.phase === "preparing" ? "spin" : undefined} />}
      <span>{state.message || (!ready ? "Loading…" : active ? "Contributing…" : "")}</span>
    </p>}
    {active && state.checks && <div className={styles.contributionChecks}>
      <span className="run-meter" role="progressbar" aria-label="Period checks in this pass" aria-valuemin={0} aria-valuemax={state.checks[1]} aria-valuenow={state.checks[0]}><i style={{ width: `${state.checks[1] ? Math.min(100, 100 * state.checks[0] / state.checks[1]) : 0}%` }} /></span>
      <span>{state.checks[0].toLocaleString()} / {state.checks[1].toLocaleString()} periods</span>
    </div>}
  </div>;
}
