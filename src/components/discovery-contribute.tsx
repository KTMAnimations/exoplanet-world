"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowRight, LoaderCircle, Pause, Play } from "lucide-react";
import { BrowserContributor, type ContributionState } from "@/lib/discovery-contributor";
import styles from "./discovery.module.css";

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
  return <section className={styles.contribute} aria-labelledby="contribute-title">
    <div className={styles.contributeIntro}>
      <h2 id="contribute-title">Contribute</h2>
      <p>Process TESS light curves while this page is open. Missing investigation data takes priority over new searches.</p>
      <div className={styles.contributeActions}>
        {active ? <button className="secondary-button" onClick={() => controller.current?.pause()}><Pause size={16} />Pause contribution</button>
          : state.phase === "update-required" ? <button className="primary-button" onClick={() => window.location.reload()}>Reload to continue<ArrowRight size={16} /></button>
          : <button className="primary-button" disabled={!ready} onClick={start}><Play size={16} />{state.phase === "another-tab" ? "Move contribution here" : state.phase === "error" ? "Retry contribution" : "Contribute"}</button>}
      </div>
      <p className={styles.contributeDetails}>Uses this device&apos;s CPU, memory and data. Results are vetted before they appear.</p>
    </div>
    <div className={styles.contributeSession}>
      {active && <div className={styles.sessionLabel}><LoaderCircle size={16} className={state.phase === "working" || state.phase === "loading" || state.phase === "preparing" ? "spin" : undefined} /><span>Contributing</span></div>}
      <strong className={styles.sessionTotal}>{state.submitted.toLocaleString()}</strong>
      <span className={styles.sessionUnit}>{state.submitted === 1 ? "search" : "searches"}</span>
      <p className={styles.sessionMessage} role={state.phase === "error" ? "alert" : "status"}>{state.message || (!ready ? "Loading…" : "")}</p>
      {active && state.checks && <div className={styles.sessionChecks}>
        <span className="run-meter" role="progressbar" aria-label="Period checks in this pass" aria-valuemin={0} aria-valuemax={state.checks[1]} aria-valuenow={state.checks[0]}><i style={{ width: `${state.checks[1] ? Math.min(100, 100 * state.checks[0] / state.checks[1]) : 0}%` }} /></span>
        <span>{state.checks[0].toLocaleString()} / {state.checks[1].toLocaleString()} periods</span>
      </div>}
    </div>
  </section>;
}
