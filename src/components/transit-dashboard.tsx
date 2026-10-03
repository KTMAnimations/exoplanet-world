"use client";

import {
  ArrowLeft,
  ArrowRight,
  ArrowUpRight,
  Check,
  ChevronDown,
  CircleHelp,
  CloudUpload,
  FileArchive,
  FileImage,
  FileText,
  FlaskConical,
  FolderOpen,
  LoaderCircle,
  LockKeyhole,
  Menu,
  Radio,
  Search,
  ShieldCheck,
  Telescope,
  X,
  Zap,
} from "lucide-react";
import { ChangeEvent, useEffect, useState } from "react";

type View = "observations" | "workbench" | "archive" | "setup";
type ObservationFilter = "all" | "reference" | "mine";

function Wordmark() {
  return (
    <span className="wordmark" aria-label="TransitBridge">
      <span className="wordmark__disc" aria-hidden="true"><i /></span>
      <span>Transit</span><strong>Bridge</strong>
    </span>
  );
}

export function TransitDashboard() {
  const [view, setView] = useState<View>("observations");
  const [showDetail, setShowDetail] = useState(false);
  const [mobileNav, setMobileNav] = useState(false);
  const [dataset, setDataset] = useState<File | null>(null);
  const [connectOpen, setConnectOpen] = useState(false);
  const [token, setToken] = useState("");
  const [tokenState, setTokenState] = useState<"idle" | "checking" | "valid" | "error">("idle");
  const [connected, setConnected] = useState(false);
  const [toast, setToast] = useState("");

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(""), 3400);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  const switchView = (next: View) => {
    setView(next);
    setShowDetail(false);
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const openDetail = () => {
    setView("observations");
    setShowDetail(true);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleUpload = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setDataset(file);
    if (file) setToast("File selected. No reduction has run.");
  };

  const verifyToken = async () => {
    if (!token.trim()) return;
    setTokenState("checking");
    try {
      const response = await fetch("/api/aavso/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!response.ok) throw new Error("Token rejected");
      setTokenState("valid");
      setConnected(true);
      window.setTimeout(() => {
        setConnectOpen(false);
        setToken("");
        setToast("AAVSO connection verified for this session.");
      }, 450);
    } catch {
      setTokenState("error");
    }
  };

  return (
    <div className="app-shell">
      <header className="site-header">
        <button className="mobile-trigger" onClick={() => setMobileNav(true)} aria-label="Open navigation"><Menu /></button>
        <button className="brand-button" onClick={() => switchView("observations")}><Wordmark /></button>
        <nav className="site-nav" aria-label="Main navigation">
          <NavItem active={view === "observations"} onClick={() => switchView("observations")}>Observations</NavItem>
          <NavItem active={view === "workbench"} onClick={() => switchView("workbench")}>New reduction</NavItem>
          <NavItem active={view === "archive"} onClick={() => switchView("archive")}>Archive <sup>01</sup></NavItem>
          <NavItem active={view === "setup"} onClick={() => switchView("setup")}>Setup</NavItem>
        </nav>
        <div className="header-actions">
          <a className="icon-button" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer" aria-label="NASA Exoplanet Watch help"><CircleHelp /></a>
          <button className="primary-button primary-button--compact" onClick={() => switchView("workbench")}>New reduction</button>
        </div>
      </header>

      {mobileNav && (
        <div className="mobile-drawer">
          <div className="mobile-drawer__head"><Wordmark /><button onClick={() => setMobileNav(false)} aria-label="Close navigation"><X /></button></div>
          <nav>
            <button onClick={() => switchView("observations")}>Observations <span>01</span></button>
            <button onClick={() => switchView("workbench")}>New reduction <span>02</span></button>
            <button onClick={() => switchView("archive")}>Archive <span>03</span></button>
            <button onClick={() => switchView("setup")}>Setup <span>04</span></button>
          </nav>
        </div>
      )}

      <main className="app-main">
        {view === "observations" && !showDetail && <ObservationsIndex onOpen={openDetail} onNew={() => switchView("workbench")} />}
        {view === "observations" && showDetail && <ObservationDetail onBack={() => setShowDetail(false)} onNew={() => switchView("workbench")} />}
        {view === "workbench" && <Workbench dataset={dataset} onUpload={handleUpload} />}
        {view === "archive" && <Archive onOpen={openDetail} />}
        {view === "setup" && <Setup connected={connected} onConnect={() => setConnectOpen(true)} />}
      </main>

      {connectOpen && (
        <Modal onClose={() => setConnectOpen(false)}>
          <span className="micro-label">AAVSO / CONNECTION</span>
          <h2>Connect AAVSO</h2>
          <p>Use an API token. Passwords and cookies stay in the browser.</p>
          <label className="field-label" htmlFor="token">API token</label>
          <div className="token-field">
            <input id="token" type="password" value={token} onChange={(event) => { setToken(event.target.value); setTokenState("idle"); }} autoComplete="off" placeholder="Paste token" />
            <ShieldCheck />
          </div>
          {tokenState === "error" && <p className="field-note field-note--error">AAVSO rejected that token.</p>}
          {tokenState === "valid" && <p className="field-note field-note--success"><Check /> Verified.</p>}
          <div className="modal-actions">
            <button className="secondary-button" onClick={() => setConnectOpen(false)}>Cancel</button>
            <button className="primary-button" disabled={!token.trim() || tokenState === "checking"} onClick={verifyToken}>
              {tokenState === "checking" ? <LoaderCircle className="spin" /> : <Zap />}
              Verify
            </button>
          </div>
        </Modal>
      )}

      {toast && <div className="toast"><i />{toast}</div>}
    </div>
  );
}

function NavItem({ children, active, onClick }: { children: React.ReactNode; active: boolean; onClick: () => void }) {
  return <button className={active ? "nav-item nav-item--active" : "nav-item"} onClick={onClick}>{children}</button>;
}

function ObservationsIndex({ onOpen, onNew }: { onOpen: () => void; onNew: () => void }) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<ObservationFilter>("all");
  const normalized = query.trim().toLowerCase();
  const showReference = filter !== "mine" && (!normalized || "hat-p-32 b exotic reference microobservatory".includes(normalized));

  return (
    <div className="product-page page-enter">
      <header className="page-head">
        <div><h1>Observations</h1><p>Reduction records and their underlying artifacts.</p></div>
        <button className="primary-button" onClick={onNew}>New reduction <ArrowRight /></button>
      </header>

      <div className="index-tools">
        <label className="search-field"><Search /><input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search observations…" /></label>
        <div className="tool-group"><span>Show</span><div className="segmented" role="tablist">
          <button className={filter === "all" ? "active" : ""} onClick={() => setFilter("all")}>All</button>
          <button className={filter === "reference" ? "active" : ""} onClick={() => setFilter("reference")}>Reference</button>
          <button className={filter === "mine" ? "active" : ""} onClick={() => setFilter("mine")}>My reductions</button>
        </div></div>
      </div>

      <section className="observation-grid" aria-live="polite">
        {showReference ? (
          <button className="observation-card" onClick={onOpen}>
            <div className="observation-card__top"><span className="tag tag--green">EXOTIC reference</span><span className="verified"><Check /> Verified</span></div>
            <div className="observation-card__title"><div><h2>HAT‑P‑32 b</h2><p>Published sample reduction</p></div><Telescope /></div>
            <div className="metric-list">
              <div><span>Mid-transit / BJD<sub>TDB</sub></span><strong>2458107.71406</strong></div>
              <div><span>Transit depth</span><strong>2.37% <small>± 0.10%</small></strong></div>
              <div><span>Residual scatter</span><strong>0.55%</strong></div>
            </div>
            <div className="observation-card__foot"><code>HAT-P-32B-SAMPLE</code><span>MicroObservatory</span><ArrowUpRight /></div>
          </button>
        ) : (
          <EmptyState filter={filter} query={query} onNew={onNew} />
        )}
        {showReference && <button className="new-card" onClick={onNew}><span><CloudUpload /></span><strong>Start with a NASA dataset</strong><small>No target or result is preloaded.</small></button>}
      </section>
    </div>
  );
}

function EmptyState({ filter, query, onNew }: { filter: ObservationFilter; query: string; onNew: () => void }) {
  return (
    <div className="empty-state">
      <FolderOpen />
      <h2>{query ? "No matching observations" : filter === "mine" ? "No reductions yet" : "No observations"}</h2>
      <p>{query ? "Try another search." : "Upload a real observation to begin."}</p>
      {!query && <button className="secondary-button" onClick={onNew}>New reduction</button>}
    </div>
  );
}

function ObservationDetail({ onBack, onNew }: { onBack: () => void; onNew: () => void }) {
  return (
    <div className="product-page detail-page page-enter">
      <header className="detail-head">
        <div className="detail-meta"><button onClick={onBack}><ArrowLeft /> Observations</button><span className="tag tag--green">Reference</span><code>HAT-P-32B-SAMPLE</code></div>
        <div className="detail-title"><Telescope /><div><h1>HAT‑P‑32 b</h1><p>EXOTIC sample dataset · MicroObservatory</p></div><span className="source-mark">E</span></div>
      </header>

      <div className="detail-layout">
        <div className="detail-primary">
          <section className="result-panel">
            <header><div className="plot-legend"><span><i className="dot dot--grey" /> Measured flux</span><span><i className="line line--red" /> Fitted model</span></div><a href="https://github.com/rzellem/EXOTIC#sample-data" target="_blank" rel="noreferrer">Source <ArrowUpRight /></a></header>
            <figure>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img src="/reference/hat-p-32b-exotic.png" alt="EXOTIC HAT-P-32 b light curve with relative flux, fitted transit model, and residuals" />
            </figure>
            <div className="result-metrics">
              <div><span>Mid-transit</span><strong>2458107.71406</strong><small>± 0.00097 BJD<sub>TDB</sub></small></div>
              <div><span>Depth</span><strong>2.37%</strong><small>± 0.10%</small></div>
              <div><span>Residual</span><strong>0.55%</strong><small>scatter</small></div>
              <div><span>Duration</span><strong>0.13 d</strong><small>± 0.0017</small></div>
            </div>
          </section>

          <section className="artifact-panel">
            <header><strong>Artifacts</strong><span>3 source records</span></header>
            <div className="artifact-head"><span>Artifact</span><span>Type</span><span>Provenance</span><span /></div>
            <a href="/reference/hat-p-32b-exotic.png" target="_blank"><FileImage /><div><strong>HAT‑P‑32 b light curve</strong><code>HAT-P-32bExample.png</code></div><span>PNG</span><span>EXOTIC</span><ArrowUpRight /></a>
            <a href="https://github.com/rzellem/EXOTIC#sample-data" target="_blank" rel="noreferrer"><FileText /><div><strong>Published fit parameters</strong><code>README / sample output</code></div><span>TEXT</span><span>EXOTIC</span><ArrowUpRight /></a>
            <a href="https://github.com/rzellem/EXOTIC_sampledata/releases" target="_blank" rel="noreferrer"><FileArchive /><div><strong>Observation frames</strong><code>HAT‑P‑32 b sample data</code></div><span>FITS</span><span>MicroObservatory</span><ArrowUpRight /></a>
          </section>
        </div>

        <aside className="action-rail">
          <section className="action-card">
            <header><strong>Run this workflow</strong><span className="tag">Your data</span></header>
            <div className="action-card__body">
              <p>Use a NASA observation ZIP or your own FITS frames.</p>
              <dl><div><dt>Input</dt><dd>ZIP / FITS</dd></div><div><dt>Engine</dt><dd>EXOTIC 4.3.1</dd></div><div><dt>Output</dt><dd>Native artifacts</dd></div></dl>
              <button className="primary-button action-card__button" onClick={onNew}>New reduction <ArrowRight /></button>
            </div>
          </section>
          <section className="notice-card"><ShieldCheck /><div><strong>Reference, not authorship</strong><p>No observer, submission, or receipt is inferred from this sample output.</p></div></section>
        </aside>
      </div>
    </div>
  );
}

function Workbench({ dataset, onUpload }: { dataset: File | null; onUpload: (event: ChangeEvent<HTMLInputElement>) => void }) {
  return (
    <div className="product-page page-enter">
      <header className="page-head"><div><h1>New reduction</h1><p>Select the observation before configuring EXOTIC.</p></div></header>
      <div className="work-layout">
        <div className="work-primary">
          <section className="upload-panel">
            <header><strong>Observation data</strong><span className="tag">Step 1 of 4</span></header>
            <label className={dataset ? "upload-zone upload-zone--selected" : "upload-zone"}>
              <input type="file" accept=".zip,.fits,.fit,.fts,.gz" onChange={onUpload} />
              <span className="upload-icon"><CloudUpload /></span>
              <div><strong>{dataset ? dataset.name : "Choose a NASA ZIP or FITS files"}</strong><p>{dataset ? `${formatBytes(dataset.size)} · Selected locally · Not analyzed` : "Files stay local until the upload is confirmed."}</p></div>
              <span className="secondary-button">{dataset ? "Replace" : "Browse"}</span>
            </label>
            <a className="source-row" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/data-checkout/" target="_blank" rel="noreferrer"><span><Telescope /><span><strong>Need observation data?</strong><small>Request a dataset from NASA Exoplanet Watch.</small></span></span><ArrowUpRight /></a>
          </section>

          <section className="inspection-panel">
            <header><strong>Dataset inspection</strong><span>{dataset ? "Waiting" : "No file"}</span></header>
            {dataset ? (
              <div className="inspection-row"><FileArchive /><div><strong>{dataset.name}</strong><small>{formatBytes(dataset.size)} · Metadata has not been read</small></div><span className="tag">Pending</span></div>
            ) : (
              <div className="inspection-empty"><FolderOpen /><span>No headers, target, or frame count available.</span></div>
            )}
          </section>
        </div>

        <aside className="run-rail">
          <section className="run-card">
            <header><strong>Reduction setup</strong><span className="tag">EXOTIC</span></header>
            <div className="run-card__body">
              <label>Target<input value="Read from observation" disabled /></label>
              <label>Reduction mode<button disabled>Raw FITS <ChevronDown /></button></label>
              <div className="run-facts"><div><span>Engine</span><strong>EXOTIC 4.3.1</strong></div><div><span>Output</span><strong>Native files</strong></div></div>
              <button className="primary-button" disabled>{dataset ? "Worker connection required" : "Select data to continue"}</button>
              <small>No progress or result is simulated.</small>
            </div>
          </section>
          <section className="notice-card"><LockKeyhole /><div><strong>Private workspace</strong><p>Observer details are added only when a real package reaches submission.</p></div></section>
        </aside>
      </div>
    </div>
  );
}

function Archive({ onOpen }: { onOpen: () => void }) {
  return (
    <div className="product-page page-enter">
      <header className="page-head"><div><h1>Archive</h1><p>Existing reduction records only.</p></div></header>
      <section className="archive-table">
        <div className="archive-head"><span>Target</span><span>Record</span><span>Source</span><span>Status</span><span /></div>
        <button onClick={onOpen}><span><Telescope /><strong>HAT‑P‑32 b</strong></span><code>HAT-P-32B-SAMPLE</code><span>EXOTIC sample data</span><span className="tag tag--green"><Check /> Reference</span><ArrowUpRight /></button>
      </section>
      <p className="table-note">No user observations or identities are seeded.</p>
    </div>
  );
}

function Setup({ connected, onConnect }: { connected: boolean; onConnect: () => void }) {
  return (
    <div className="product-page page-enter">
      <header className="page-head"><div><h1>Setup</h1><p>Private account and pipeline connections.</p></div></header>
      <section className="settings-list">
        <div><span className="settings-icon"><Radio /></span><div><strong>AAVSO</strong><p>{connected ? "Verified for this browser session" : "Not connected"}</p></div><span className={connected ? "status-dot status-dot--on" : "status-dot"}>{connected ? "Connected" : "Offline"}</span><button className="secondary-button" onClick={onConnect}>{connected ? "Verify again" : "Connect"}</button></div>
        <div><span className="settings-icon"><FlaskConical /></span><div><strong>EXOTIC worker</strong><p>Local compute service</p></div><span className="status-dot">Not wired</span><button className="secondary-button" disabled>Configure</button></div>
        <div><span className="settings-icon"><LockKeyhole /></span><div><strong>Public profile</strong><p>User directory and names</p></div><span className="status-dot status-dot--on">Disabled</span><button className="secondary-button" disabled>Private</button></div>
      </section>
    </div>
  );
}

function Modal({ children, onClose }: { children: React.ReactNode; onClose: () => void }) {
  return (
    <div className="modal-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="modal" role="dialog" aria-modal="true"><button className="modal-close" onClick={onClose} aria-label="Close"><X /></button>{children}</section>
    </div>
  );
}

function formatBytes(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
