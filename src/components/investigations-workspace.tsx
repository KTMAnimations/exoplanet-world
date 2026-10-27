"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { ArrowLeft, ArrowUpRight, Download, LoaderCircle, LockKeyhole, Trash2 } from "lucide-react";
import { DiscoveryRestartNotice, PrivateWorkspacePrompt, usePrivateWorkspaceAccess } from "./private-workspace-access";
import { DiscoveryFigureViewer } from "./discovery-figure";
import { discoveryApi, discoveryErrorText } from "@/lib/discovery-client";
import { capitalized, checkLabel, checkResult, groupHelp, nextStep, outcomeText, withoutInvestigation, investigationActivity, investigationConsensus, investigationSource, knownAs, queueText, stateResult, type Investigation, type InvestigationGroup, type InvestigationScope, type Investigations } from "@/lib/investigations";
import { plainFinding } from "@/lib/plain-findings";
import { binaryCatalogText } from "@/lib/review-curve";
import { supportUrl } from "@/lib/support";
import styles from "./discovery.module.css";
import { CandidateInvestigationStart } from "./candidate-investigation-start";
import { DeleteInvestigationConfirmation } from "./delete-investigation-confirmation";
import { InvestigationArchiveEvidence } from "./investigation-archive";
import { Terms, type Term } from "./terms";

const TERMS: Term[] = ["TIC", "TOI", "TCE", "TESS EB catalog", "SPOC", "Sector", "Centroid", "Gaia", "VSX · ASAS-SN · ZTF", "LCO", "ExoFOP", "ADS", "Ephemeris", "ppm"];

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
    <DiscoveryRestartNotice />
    {accountLoading ? <p className={styles.empty}><LoaderCircle className="spin" size={18} /> Loading…</p> : access.checking || !userId || !access.unlocked
      ? <PrivateWorkspacePrompt access={access} title="Investigations" onSignIn={onSignIn} />
      : <Library key={investigationId ?? "library"} id={investigationId} />}
  </div>;
}

const groups: [InvestigationGroup | "all", string][] = [["all", "All"], ["ready", "Ready"], ["followup", "Needs follow-up"], ["active", "Queue"], ["known", "Previously reported"]];
const scopes: [InvestigationScope, string, string][] = [
  ["mine", "Yours", "Investigations you started: a TOI search above, or Investigate on a Discover signal."],
  ["automatic", "Automatic", "Signals the server or other reviewers picked from the shared survey and Second look, checked one at a time."],
];
const SCOPE_KEY = "exoplanet-world:investigations-scope";

function Library({ id }: { id?: string }) {
  const router = useRouter();
  const [data, setData] = useState<Investigations | null>(null);
  const [selected, setSelected] = useState<Investigation | null>(null);
  const [page, setPage] = useState(1);
  const [group, setGroup] = useState<InvestigationGroup | "all">("all");
  const [scope, setScope] = useState<InvestigationScope>(() => { try { return localStorage.getItem(SCOPE_KEY) === "automatic" ? "automatic" : "mine"; } catch { return "mine"; } });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [removed, setRemoved] = useState<string | null>(null);
  const [deleting, setDeleting] = useState<Investigation | null>(null);
  const requestId = useRef(0);
  const mutating = useRef(false);
  const shown = useRef("");
  const invalidate = useCallback(() => { requestId.current++; }, []);
  // A detail view loads only its investigation; the list only its page. A response
  // identical to the one on screen is not re-rendered.
  const load = useCallback(async () => {
    if (mutating.current) return;
    const current = ++requestId.current;
    const query = new URLSearchParams({ page: String(page), scope, ...(group !== "all" ? { group } : {}) });
    try {
      const response = id ? await discoveryApi<Investigation>(`investigations/${id}`) : await discoveryApi<Investigations>(`investigations?${query}`);
      if (current !== requestId.current) return;
      const text = JSON.stringify(response);
      if (text !== shown.current) {
        shown.current = text;
        if (id) setSelected(response as Investigation); else setData(response as Investigations);
      }
      setError("");
    } catch (error) { if (current === requestId.current) setError(discoveryErrorText(error)); }
  }, [id, page, group, scope]);
  const active = id ? !!selected && ["queued", "running", "paused"].includes(selected.state) : true;
  const polling = useRef(active);
  useEffect(() => { polling.current = active; }, [active]);
  useEffect(() => {
    let pending = false;
    shown.current = "";
    const poll = async () => { if (pending) return; pending = true; await load(); pending = false; };
    const initial = window.setTimeout(() => void poll(), 0);
    // Finished investigations do not change; only work in progress is polled.
    const timer = window.setInterval(() => { if (!document.hidden && polling.current) void poll(); }, id ? 5000 : 10000);
    return () => { invalidate(); window.clearTimeout(initial); window.clearInterval(timer); };
  }, [load, invalidate, id]);
  const enabled = id ? selected?.enabled !== false : data?.enabled !== false;
  const action = async (path: string, body?: unknown) => {
    if (mutating.current) return;
    let succeeded = false;
    mutating.current = true; setBusy(true); invalidate();
    try { await discoveryApi(path, "POST", body ?? {}); succeeded = true; }
    catch (error) { setError(discoveryErrorText(error)); }
    finally { mutating.current = false; setBusy(false); if (succeeded) void load(); }
  };
  const remove = async (itemId: string, restore = false) => {
    if (mutating.current) return;
    let succeeded = false;
    mutating.current = true; setBusy(true); setError(""); invalidate();
    try {
      await discoveryApi(`investigations/${itemId}`, restore ? "PUT" : "DELETE");
      succeeded = true;
      invalidate();
      if (!restore) setData(current => withoutInvestigation(current, itemId));
      setRemoved(restore ? null : itemId);
      if (id && !restore) router.replace("/investigations");
      else if (!id && !restore && data?.items.length === 1 && page > 1) setPage(page - 1);
    } catch (error) { setError(discoveryErrorText(error)); }
    finally { mutating.current = false; setBusy(false); if (succeeded && (!id || restore)) void load(); }
  };
  const deleteInvestigation = async () => {
    if (!deleting) return;
    if (mutating.current) return;
    let succeeded = false;
    mutating.current = true; setBusy(true); setError(""); invalidate();
    try {
      await discoveryApi(`investigations/${deleting.id}/data`, "DELETE");
      succeeded = true;
      invalidate();
      setData(current => withoutInvestigation(current, deleting.id));
      setDeleting(null); setRemoved(null);
      if (id) router.replace("/investigations");
      else if (data?.items.length === 1 && page > 1) setPage(page - 1);
    } catch (reason) { setError(discoveryErrorText(reason)); }
    finally { mutating.current = false; setBusy(false); if (succeeded && !id) void load(); }
  };
  const count = (value: InvestigationGroup | "all") => value === "all" ? data?.total : data?.counts?.[value];
  return <>
    {!id && <p className={styles.caption}>Evidence on signals worth a closer look: what catalogs already call each one, which star dims, and what else could cause the dip. Known planets, false positives and catalogued binaries are already categorized, so none are started automatically.</p>}
    {!id && <CandidateInvestigationStart />}
    {(id ? selected : data) && !enabled && <p className={styles.note}>Processing is paused. <button className="text-button" disabled={busy} onClick={() => void action("survey", { action: "start" })}>Resume</button></p>}
    {error && <p className={styles.error} role="alert">{error} <button className="text-button" onClick={() => void load()}>Retry</button> <Link href="/contact">Contact support</Link></p>}
    {removed && !id && <p className={styles.caption} role="status">Removed. <button className="text-button" disabled={busy} onClick={() => void remove(removed, true)}>Undo</button></p>}
    {id ? selected ? <Detail item={selected} enabled={enabled} busy={busy} onRetry={() => void action(`investigations/${id}`)} onRemove={() => void remove(selected.id, selected.removed)} onDelete={() => { setError(""); setDeleting(selected); }} />
        : <p className={styles.empty}>{error ? "Investigation unavailable." : <><LoaderCircle size={18} className="spin" /> Loading…</>}</p>
      : !data ? <p className={styles.empty}>{error ? "Investigations unavailable." : <><LoaderCircle size={18} className="spin" /> Loading…</>}</p>
      : <>
        <div className="record-tabs" aria-label="Who started them">{scopes.map(([value, label]) => <button key={value} className={scope === value ? "active" : ""} aria-pressed={scope === value} disabled={busy} onClick={() => { setScope(value); setGroup("all"); setPage(1); try { localStorage.setItem(SCOPE_KEY, value); } catch { /* this visit only */ } }}>{label}<span className={styles.count}>{data.scopes?.[value] ?? "—"}</span></button>)}</div>
        <p className={styles.caption}>{scopes.find(([value]) => value === scope)?.[2]}</p>
        <div className={styles.tabs} aria-label="Investigation state">{groups.map(([value, label]) => <button key={value} disabled={busy} aria-pressed={group === value} onClick={() => { setGroup(value); setPage(1); }}>{label}<span className={styles.count}>{count(value) ?? "—"}</span></button>)}</div>
        {group !== "all" && <p className={styles.caption}>{groupHelp[group]}</p>}
        {data.items.length ? <div className={styles.tableScroll}><table className={`${styles.table} ${styles.stacked}`}><thead><tr><th>Signal</th><th>Already known as</th><th>Period</th><th>Status</th><th /></tr></thead><tbody>{data.items.map(item => <tr key={item.id}>
          <td><Link href={`/investigations/${item.id}`}><strong>{item.catalog_candidate?.name ?? `TIC ${item.tic}`}</strong></Link><small>{investigationSource(item) ?? `Signal ${item.rank}`}</small></td>
          <td data-label="Known as">{knownAs(item)}{item.binary_catalog && <small>{item.binary_catalog.catalog}: {binaryCatalogText(item.binary_catalog)}</small>}</td>
          <td data-label="Period">{item.period_days != null ? `${item.period_days.toFixed(4)} d` : "—"}</td>
          <td><span className={styles.outcome} data-result={stateResult(item.state)}>{queueText(item, data.enabled)}</span>{(item.state === "needs_followup" || item.wait_reason === "retry") && <small>{plainFinding(capitalized(item.message))}</small>}{item.wait_reason === "retry" && item.retry_at && <small><RetryTime at={item.retry_at} /></small>}{item.state === "running" && <progress aria-label={`TIC ${item.tic} progress`} max={100} value={item.progress} />}</td>
          <td><div className={styles.rowActions}><button className="icon-button" title={item.source_type === "catalog" && !item.shared ? "Delete" : "Remove"} aria-label={item.source_type === "catalog" && !item.shared ? `Delete ${item.catalog_candidate?.name ?? `TIC ${item.tic}`} investigation` : `Remove TIC ${item.tic}, signal ${item.rank}`} disabled={busy} onClick={() => { if (item.source_type === "catalog" && !item.shared) { setError(""); setDeleting(item); } else void remove(item.id); }}><Trash2 size={15} /></button></div></td>
        </tr>)}</tbody></table></div> : <p className={styles.empty}>{group === "all" && scope === "mine" ? "None yet." : "None."}</p>}
        {(page > 1 || data.has_more) && <div className={styles.pagination}><button className="secondary-button" disabled={busy || page === 1} onClick={() => setPage(p => p - 1)}>Previous</button><span>Page {page}</span><button className="secondary-button" disabled={busy || !data.has_more} onClick={() => setPage(p => p + 1)}>Next</button></div>}
        <Terms terms={TERMS} />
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
    { key: "source", label: "Which star", figure: report?.pixels.figure },
    { key: "neighbors", label: "Nearby stars", figure: report?.archive?.figure ?? undefined },
    { key: "checks", label: "Tests", figure: signal?.figures?.find(f => f.file.includes("vetting-")) },
  ].filter(plot => plot.figure);
  const current = plots.find(p => p.key === view) ?? plots[0];
  const active = ["queued", "running", "paused"].includes(item.state);
  const name = item.catalog_candidate?.name ?? `TIC ${item.tic}`;
  const facts = [investigationSource(item) ?? `Signal ${item.rank}`,
    item.period_days != null ? `P = ${item.period_days.toFixed(4)} d` : null].filter(Boolean).join(" · ");
  const provenance = item.catalog_candidate?.provenance;
  return <article className={styles.result}>
    <Link className={styles.back} href="/investigations"><ArrowLeft size={15} /> Investigations</Link>
    <header className={`${styles.resultHead} ${styles.investigationHead}`}><div><h2>{name}</h2><p className={styles.knownAs}><strong>Known as</strong> · {investigationConsensus(item)}{item.binary_catalog && <> · <a href={item.binary_catalog.url} target="_blank" rel="noreferrer">{item.binary_catalog.catalog} entry</a></>}</p><p>{facts}{item.automatic ? " · Selected automatically" : ""}</p></div><div className={styles.rowActions}>{report && evidenceId && <a className="secondary-button" href={`/api/discovery/jobs/${evidenceId}/export`}><Download size={14} /> Export</a>}<button className="text-button" disabled={busy} onClick={onRemove}>{item.removed ? "Restore" : "Remove"}</button>{item.source_type === "catalog" && !item.shared && <button className="text-button" disabled={busy} onClick={onDelete}>Delete</button>}</div></header>
    <section className={styles.verdict} aria-live="polite">
      <strong className={styles.outcome} data-result={stateResult(item.state)}>{active ? investigationActivity(item, enabled) : outcomeText({ state: item.state, science_state: item.science_state ?? report?.science_state })}</strong>
      {active ? <>
        {enabled && item.state === "running" && !item.wait_reason && <p>{item.message}</p>}
        {enabled && item.state === "running" && <div className={styles.progress}><progress aria-label="Investigation progress" max={100} value={item.progress} /><span>{item.progress}%</span></div>}
        {item.wait_reason === "retry" && item.retry_at && <p>{item.message} · <RetryTime at={item.retry_at} /></p>}
      </> : <><p>{plainFinding(capitalized(report?.issue ?? item.message))}</p>{nextStep({ state: item.state, science_state: item.science_state ?? report?.science_state }) && <p className={styles.caption}>{nextStep({ state: item.state, science_state: item.science_state ?? report?.science_state })}</p>}</>}
      <div className={styles.verdictActions}>
        {item.wait_reason === "retry" && enabled && <button className="secondary-button" disabled={busy} onClick={onRetry}>Retry now</button>}
        {report?.retryable && !active && <button className="secondary-button" disabled={busy} onClick={onRetry}>Retry checks</button>}
        {(!report && !active || item.wait_reason === "storage") && <a href={supportUrl(item.id, "investigation")}>Contact support</a>}
      </div>
    </section>
    {!!report?.checks.length && <section className={styles.checkList} aria-label="Checks">{report.checks.map(check => { const [word, tone] = checkResult(check.status, check.key); return <div key={check.key}><span className={styles.outcome} data-result={tone}>{word}</span><strong>{checkLabel(check)}</strong><span>{plainFinding(check.finding)}</span></div>; })}</section>}
    {current?.figure && evidenceId && <><div className={styles.tabs} aria-label="Figures">{plots.map(plot => <button key={plot.key} aria-pressed={current.key === plot.key} onClick={() => setView(plot.key)}>{plot.label}</button>)}</div><DiscoveryFigureViewer key={current.figure.file} figure={current.figure} id={evidenceId} /></>}
    {report?.archive && <InvestigationArchiveEvidence archive={report.archive} />}
    {report?.followup_plan && <details className={styles.methods}><summary>Next transit opportunities</summary>
      {report.followup_plan.windows.length ? <>
        <p>Predicted transit windows (BJD), widened by three times the timing uncertainty. Check the star is up at your site.</p>
        <ul>{report.followup_plan.windows.map(window => <li key={window.mid_bjd_tdb}>{window.start_bjd_tdb.toFixed(5)}–{window.end_bjd_tdb.toFixed(5)} · σ {window.timing_sigma_minutes.toFixed(1)} min{window.timing_resolved ? "" : " · timing unresolved"}</li>)}</ul>
        {report.followup_plan.required_precision_on_depth_ppm != null && <p>Combined depth precision needed for a nominal 5σ measurement: {Math.round(report.followup_plan.required_precision_on_depth_ppm)} ppm.</p>}
        <p>{report.followup_plan.limitations}</p>
      </> : <p>{plainFinding(report.followup_plan.reason) || "Transit times cannot be predicted yet."}</p>}
    </details>}
    <nav className={styles.links} aria-label="Sources">
      {item.source_job && <Link href={`/discover/${item.source_job}?signal=${item.rank}`}>Original search <ArrowUpRight size={13} /></Link>}
      {provenance && (item.catalog_candidate?.source === "TCE" || !provenance.query
        ? <a href={provenance.url} target="_blank" rel="noreferrer">TESS pipeline list <ArrowUpRight size={13} /></a>
        : <a href={`${provenance.url}?${new URLSearchParams({ query: provenance.query, format: "json" })}`} target="_blank" rel="noreferrer">TOI catalog entry <ArrowUpRight size={13} /></a>)}
      {item.observation_ids?.map(id => <Link key={id} href={`/observations/${id}`}>Observation <ArrowUpRight size={13} /></Link>)}
      <a href={`https://exofop.ipac.caltech.edu/tess/target.php?id=${item.tic}`} target="_blank" rel="noreferrer">Follow-up notes (ExoFOP) <ArrowUpRight size={13} /></a>
      <a href={`https://ui.adsabs.harvard.edu/search/q=${encodeURIComponent(`"TIC ${item.tic}"`)}`} target="_blank" rel="noreferrer">Papers (ADS) <ArrowUpRight size={13} /></a>
    </nav>
    {item.history.length > 1 && <details className={styles.methods}><summary>Earlier reports</summary>{item.history.map(attempt => <p key={attempt.job_id}><a href={`/api/discovery/jobs/${attempt.job_id}/export`}>{new Date(attempt.at * 1000).toLocaleString()} <Download size={12} /></a></p>)}</details>}
    <p className={styles.caption}>Automated checks do not confirm a planet.</p>
    <Terms terms={TERMS} />
  </article>;
}

function RetryTime({ at }: { at: number }) {
  return <time dateTime={new Date(at * 1000).toISOString()}>Retry at {new Date(at * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}</time>;
}
