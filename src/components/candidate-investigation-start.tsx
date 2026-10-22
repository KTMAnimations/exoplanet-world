"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { LoaderCircle } from "lucide-react";
import { discoveryApi, discoveryErrorText } from "@/lib/discovery-client";
import type { Investigation, InvestigationCandidate } from "@/lib/investigations";
import styles from "./discovery.module.css";

export function CandidateInvestigationStart() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [open, setOpen] = useState(false);
  const [choices, setChoices] = useState<InvestigationCandidate[]>([]);
  const [selected, setSelected] = useState("");
  const [observation, setObservation] = useState<string | null>(null);
  const [loading, setLoading] = useState(false), [starting, setStarting] = useState(false), [error, setError] = useState("");
  const generation = useRef(0);
  const invalidate = useCallback(() => { generation.current++; }, []);
  const load = useCallback(async (query: string) => {
    const attempt = ++generation.current;
    setLoading(true); setError(""); setChoices([]); setSelected("");
    try {
      const result = await discoveryApi<{ candidates: InvestigationCandidate[] }>(`candidate-targets?${new URLSearchParams({ name: query.trim() })}`);
      if (attempt !== generation.current) return;
      setChoices(result.candidates); setSelected(result.candidates.length === 1 ? result.candidates[0].name : "");
    } catch (reason) { if (attempt === generation.current) setError(discoveryErrorText(reason)); }
    finally { if (attempt === generation.current) setLoading(false); }
  }, []);
  useEffect(() => {
    const timer = setTimeout(() => {
      const query = new URLSearchParams(window.location.search);
      const initial = query.get("candidate")?.slice(0, 80);
      if (initial) { setName(initial); setObservation(query.get("observation")); setOpen(true); void load(initial); }
    }, 0);
    return () => { clearTimeout(timer); invalidate(); };
  }, [load, invalidate]);
  const candidate = choices.find(choice => choice.name === selected);
  return <details className={styles.candidateStart} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>Investigate a TOI</summary>
    <form className={styles.candidateForm} onSubmit={event => { event.preventDefault(); void load(name); }}>
      <label>TOI or TIC<input required maxLength={80} placeholder="TOI-7094.01" value={name} disabled={starting} onChange={event => {
        generation.current++; setLoading(false); setName(event.target.value); setChoices([]); setSelected(""); setError(""); setObservation(null);
      }} /></label>
      <button className="secondary-button" disabled={loading || starting || name.trim().length < 3}>{loading && <LoaderCircle size={14} className="spin" />}Find candidate</button>
    </form>
    {choices.length > 1 && <label>Candidate<select aria-label="Candidate to investigate" value={selected} disabled={starting} onChange={event => setSelected(event.target.value)}><option value="">Choose the exact candidate</option>{choices.map(choice => <option key={choice.name} value={choice.name}>{choice.name} · TIC {choice.tic}</option>)}</select></label>}
    {candidate && <div className={styles.candidateChoice}><p><strong>{candidate.name}</strong> · TIC {candidate.tic}{candidate.period_days != null && <> · {candidate.period_days.toFixed(5)} days</>}</p>
      {candidate.missing.length > 0 && <p className={styles.caption}>Published transit timing is incomplete. The report will show which checks need more information.</p>}
      <button className="primary-button" disabled={starting || loading} onClick={async () => {
        setStarting(true); setError("");
        try {
          const item = await discoveryApi<Investigation>("investigations/candidates", "POST", { name: candidate.name, ...(observation ? { observation_id: observation } : {}) });
          router.push(`/investigations/${item.id}`);
        } catch (reason) { setError(discoveryErrorText(reason)); }
        finally { setStarting(false); }
      }}>{starting && <LoaderCircle size={14} className="spin" />}{starting ? "Starting…" : "Start investigation"}</button>
    </div>}
    {error && <p className={styles.error} role="alert">{error}</p>}
  </details>;
}
