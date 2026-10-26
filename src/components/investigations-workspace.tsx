"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, ArrowUpRight, Download, LoaderCircle, LockKeyhole, Pause, Play, Trash2 } from "lucide-react";
import { PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import { DiscoveryFigureViewer } from "./discovery-figure";
import { discoveryApi, discoveryErrorText } from "@/lib/discovery-client";
import { investigationActivity, investigationOrigin, investigationState, type Investigation, type Investigations } from "@/lib/investigations";
import { supportUrl } from "@/lib/support";
import styles from "./discovery.module.css";
import { CandidateInvestigationStart } from "./candidate-investigation-start";
import { DeleteInvestigationConfirmation } from "./delete-investigation-confirmation";
import { InvestigationArchiveEvidence } from "./investigation-archive";

export function InvestigateButton({ jobId, tic, rank, disabled }: { jobId: string; tic: string; rank: number; disabled?: boolean }) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <span className={styles.investigateAction}><button className="secondary-button" disabled={busy || disabled} onClick={async () => {
    setBusy(true); setError("");
    try {
      const item = await discoveryApi<Investigation>("investigations", "POST", { job_id: jobId, tic, rank });
      router.push(`/investigations/${item.id}`);
    } catch (error) { setError(discoveryErrorText(error)); } finally { setBusy(false); }
  }}>{busy ? <LoaderCircle size={14} className="spin" /> : <ArrowUpRight size={14} />} Investigate</button>{error && <small role="alert">{error}</small>}</span>;
}

export function InvestigationsWorkspace(props: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  return <Content key={props.userId ?? "signed-out"} {...props} />;
}
function Content({ userId, accountLoading, onSignIn }: { userId?: string; accountLoading: boolean; onSignIn: () => void }) {
  const access = usePrivateWorkspaceAccess();
  const { investigationId } = useParams<{ investigationId?: string }>();
  return <div className={`product-page ${styles.page}`}>
    <header className={styles.heading}><h1>Investigations</h1>{access.unlocked && userId && <button className="secondary-button" disabled={access.busy} onClick={() => void access.lock()}><LockKeyhole size={14} /> Lock</button>}</header>
    {accountLoading ? <p className={styles.empty}><LoaderCircle className="spin" size={18} /> Loading…</p> : access.checking || !userId || !access.unlocked
      ? <PrivateWorkspacePrompt access={access} title="Investigations" onSignIn={onSignIn} />
      : <Library key={investigationId ?? "library"} id={investigationId} />}
  </div>;
}

function Library({ id }: { id?: string }) {
  const router = useRouter();
  const [data, setData] = useState<Investigations | null>(null);
  const [selected, setSelected] = useState<Investigation | null>(null);
  const [page, setPage] = useState(1);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [removed, setRemoved] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Investigation | null>(null);
  const requestId = useRef(0);
  const invalidate = useCallback(() => { requestId.current++; }, []);
  const load = useCallback(async () => {
    const current = ++requestId.current;
    try {
      const [list, detail] = await Promise.all([discoveryApi<Investigations>(`investigations?page=${page}`), id ? discoveryApi<Investigation>(`investigations/${id}`) : Promise.resolve(null)]);
      if (current === requestId.current) { setData(list); setSelected(detail); setError(""); }
    } catch (error) { if (current === requestId.current) setError(discoveryErrorText(error)); }
  }, [id, page]);
  useEffect(() => {
    let pending = false;
    const poll = async () => { if (pending) return; pending = true; await load(); pending = false; };
    const initial = window.setTimeout(() => void poll(), 0);
    const timer = window.setInterval(() => { if (!document.hidden) void poll(); }, 5000);
    return () => { invalidate(); window.clearTimeout(initial); window.clearInterval(timer); };
  }, [load, invalidate]);
  const action = async (path: string, body?: unknown) => {
    setBusy(true);
    try { await discoveryApi(path, "POST", body ?? {}); await load(); }
    catch (error) { setError(discoveryErrorText(error)); }
    finally { setBusy(false); }
  };
  const remove = async (itemId: string, restore = false) => {
    setBusy(true); setError(""); invalidate();
    try {
      await discoveryApi(`investigations/${itemId}`, restore ? "PUT" : "DELETE");
      setRemoved(restore ? null : itemId);
      if (id && !restore) router.replace("/investigations");
      else if (!id && !restore && data?.items.length === 1 && page > 1) setPage(page - 1);
      else await load();
    } catch (error) { setError(discoveryErrorText(error)); }
    finally { setBusy(false); }
  };
  const deleteInvestigation = async () => {
    if (!deleting) return;
    setBusy(true); setError(""); invalidate();
    try {
      await discoveryApi(`investigations/${deleting.id}/data`, "DELETE");
      setDeleting(null); setRemoved(null);
      if (id) router.replace("/investigations");
      else if (data?.items.length === 1 && page > 1) setPage(page - 1);
      else await load();
    } catch (reason) { setError(discoveryErrorText(reason)); }
    finally { setBusy(false); }
  };
  return <>
    <div className={styles.toolbar}>
      <Link href={id ? "/investigations" : "/discover"}><ArrowLeft size={15} /> {id ? "All investigations" : "Discovery"}</Link>
      <button className={data?.enabled ? "secondary-button" : "primary-button"} disabled={busy || !data} onClick={() => void action("survey", { action: data?.enabled ? "pause" : "start" })}>{busy ? <LoaderCircle size={15} className="spin" /> : data?.enabled ? <Pause size={15} /> : <Play size={15} />}{data?.enabled ? "Pause" : "Play"}</button>
    </div>
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Link href="/contact">Contact support</Link></p>}
    {removed && !id && <p className={styles.caption} role="status">Removed. <button className="text-button" disabled={busy} onClick={() => void remove(removed, true)}>Undo</button></p>}
    {!data ? <p className={styles.empty}>{error ? "Investigations unavailable." : <><LoaderCircle size={18} className="spin" /> Loading…</>}</p>
      : id ? selected ? <Detail item={selected} enabled={data.enabled} busy={busy} onRetry={() => void action(`investigations/${id}`)} onRemove={() => void remove(selected.id, selected.removed)} onDelete={() => { setError(""); setDeleting(selected); }} /> : <p className={styles.empty}>Investigation unavailable.</p>
      : <>
        <CandidateInvestigationStart />
        {!data.enabled && <p className={styles.caption}>Paused</p>}
        {data.items.length ? <div className={styles.tableScroll}><table className={styles.table}><thead><tr><th>Signal</th><th>Period</th><th>Status</th><th /></tr></thead><tbody>{data.items.map(item => <tr key={item.id}>
          <td><strong>{item.catalog_candidate?.name ?? `TIC ${item.tic}`}</strong><small>{item.catalog_candidate ? `TIC ${item.tic}` : `${investigationOrigin(item.catalog_class)} · signal ${item.rank}`}</small></td>
          <td>{item.period_days != null ? `${item.period_days.toFixed(4)} days` : "Not published"}</td>
          <td><span className={styles.status} data-group={item.state === "needs_followup" ? "incomplete" : item.state === "reported" ? "reported" : "shortlist"}>{investigationActivity(item, data.enabled)}</span>{(item.state === "needs_followup" || item.wait_reason === "retry") && <small>{item.message}</small>}{item.wait_reason === "retry" && item.retry_at && <small><RetryTime at={item.retry_at} /></small>}{item.state === "running" && <progress aria-label={`TIC ${item.tic} progress`} max={100} value={item.progress} />}</td>
          <td><div className={styles.rowActions}><Link href={`/investigations/${item.id}`}>Open <ArrowUpRight size={14} /></Link><button className="icon-button" title={item.source_type === "catalog" ? "Delete investigation" : "Remove from your investigations"} aria-label={item.source_type === "catalog" ? `Delete ${item.catalog_candidate?.name ?? `TIC ${item.tic}`} investigation` : `Remove TIC ${item.tic}, signal ${item.rank}`} disabled={busy} onClick={() => { if (item.source_type === "catalog") { setError(""); setDeleting(item); } else void remove(item.id); }}><Trash2 size={15} /></button></div></td>
        </tr>)}</tbody></table></div> : <p className={styles.empty}>Investigate a TOI above, or choose a signal in Discovery.</p>}
        {(page > 1 || data.has_more) && <div className={styles.pagination}><button className="secondary-button" disabled={page === 1} onClick={() => setPage(p => p - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={!data.has_more} onClick={() => setPage(p => p + 1)}>Next</button></div>}
      </>}
    {deleting && <DeleteInvestigationConfirmation name={deleting.catalog_candidate?.name ?? `TIC ${deleting.tic}`} busy={busy} error={error} onCancel={() => { setDeleting(null); setError(""); }} onDelete={() => void deleteInvestigation()} />}
  </>;
}

function Detail({ item, enabled, busy, onRetry, onRemove, onDelete }: { item: Investigation; enabled: boolean; busy: boolean; onRetry: () => void; onRemove: () => void; onDelete: () => void }) {
  const [view, setView] = useState("transit");
  const evidenceId = item.evidence_job ?? item.job_id;
  const report = item.job?.investigation;
  const result = item.job?.results?.find(r => r.tic === item.tic);
  const signal = result?.candidates.find(c => c.rank === item.rank);
  const combined = result?.followup?.joint?.signals.find(c => c.rank === item.rank)?.figure;
  const plots = [
    { key: "transit", label: "Transit", figure: combined ?? signal?.figures?.find(f => f.file.includes("fold-")) },
    { key: "source", label: "Source", figure: report?.pixels.figure },
    { key: "neighbors", label: "Nearby stars", figure: report?.archive?.figure ?? undefined },
    { key: "checks", label: "Checks", figure: signal?.figures?.find(f => f.file.includes("vetting-")) },
  ].filter(plot => plot.figure);
  const current = plots.find(p => p.key === view) ?? plots[0];
  const active = ["queued", "running", "paused"].includes(item.state);
  return <article className={styles.result}>
    <header className={`${styles.resultHead} ${styles.investigationHead}`}><div><h2>{item.catalog_candidate?.name ?? `TIC ${item.tic}`}</h2><p>{investigationOrigin(report?.catalog_class ?? item.catalog_class)}{item.period_days != null && <> · {item.period_days.toFixed(4)} days</>}</p>{item.catalog_candidate && <p>TIC {item.tic} · {item.catalog_candidate.source === "TCE" ? "SPOC detection that never became a TOI" : "Published candidate ephemeris"}</p>}</div><div className={styles.rowActions}>{report && evidenceId && <a className="secondary-button" href={`/api/discovery/jobs/${evidenceId}/export`}><Download size={14} /> Export report</a>}<button className="text-button" disabled={busy} title={item.removed ? "Restore to your investigations" : "Remove from your investigations"} onClick={onRemove}>{item.removed ? "Restore" : "Remove"}</button>{item.source_type === "catalog" && <button className="text-button" disabled={busy} onClick={onDelete}>Delete</button>}</div></header>
    {active ? <section className={styles.activity} aria-live="polite"><div><strong>{enabled && item.state === "running" && !item.wait_reason ? item.message : investigationActivity(item, enabled)}</strong>{enabled && item.state === "running" && <div className={styles.progress}><progress aria-label="Investigation progress" max={100} value={item.progress} /><span>{item.progress}%</span></div>}{item.wait_reason === "retry" && item.retry_at ? <><p>{item.message} <RetryTime at={item.retry_at} /></p>{enabled && <button className="secondary-button" disabled={busy} onClick={onRetry}>Retry now</button>}</> : null}{item.pause_reason === "storage" && <a href={supportUrl(item.id, "investigation")}>Contact support</a>}</div></section>
      : <div className={styles.classification}><span className={styles.status} data-group={item.state === "ready" ? "shortlist" : item.state === "reported" ? "reported" : "incomplete"}>{investigationState(item.state)}</span><span>{report?.issue ?? item.message}</span>{!report && <a href={supportUrl(item.id, "investigation")}>Contact support</a>}</div>}
    {current?.figure && evidenceId && <><div className={styles.tabs} aria-label="Investigation figures">{plots.map(plot => <button key={plot.key} aria-pressed={current.key === plot.key} onClick={() => setView(plot.key)}>{plot.label}</button>)}</div><DiscoveryFigureViewer key={current.figure.file} figure={current.figure} id={evidenceId} /></>}
    {!!report?.checks.length && <section className={styles.checks} aria-label="Evidence checks">{report.checks.map(check => <div key={check.key}><strong>{check.label}</strong><span>{check.finding}</span></div>)}</section>}
    {report?.archive && <InvestigationArchiveEvidence archive={report.archive} />}
    {report?.retryable && !active && <p className={styles.caption}><button className="secondary-button" disabled={busy} onClick={onRetry}>Retry checks</button> <a href={supportUrl(item.id, "investigation")}>Contact support</a></p>}
    <details className={styles.methods}><summary>Evidence & history</summary><div className={styles.sources}>{item.source_job && <Link href={`/discover/${item.source_job}?signal=${item.rank}`}>Discovery evidence <ArrowUpRight size={13} /></Link>}{item.catalog_candidate && (item.catalog_candidate.source === "TCE" || !item.catalog_candidate.provenance.query
          ? <a href={item.catalog_candidate.provenance.url} target="_blank" rel="noreferrer">SPOC signal list <ArrowUpRight size={13} /></a>
          : <a href={`${item.catalog_candidate.provenance.url}?${new URLSearchParams({ query: item.catalog_candidate.provenance.query, format: "json" })}`} target="_blank" rel="noreferrer">Published TOI parameters <ArrowUpRight size={13} /></a>)}{item.observation_ids?.map(id => <Link key={id} href={`/observations/${id}`}>Source observation <ArrowUpRight size={13} /></Link>)}<a href={`https://exofop.ipac.caltech.edu/tess/target.php?id=${item.tic}`} target="_blank" rel="noreferrer">ExoFOP <ArrowUpRight size={13} /></a><a href={`https://ui.adsabs.harvard.edu/search/q=${encodeURIComponent(`"TIC ${item.tic}"`)}`} target="_blank" rel="noreferrer">Literature <ArrowUpRight size={13} /></a></div>
      <p>Catalog matching does not establish novelty. Automated checks do not confirm a planet.</p>
      {item.history.map(attempt => <p key={attempt.job_id}><a href={`/api/discovery/jobs/${attempt.job_id}/export`}>{new Date(attempt.at * 1000).toLocaleString()} · Report <Download size={12} /></a></p>)}
    </details>
  </article>;
}

function RetryTime({ at }: { at: number }) {
  return <time dateTime={new Date(at * 1000).toISOString()}>Retry at {new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</time>;
}
