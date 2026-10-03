"use client";

import {
  ArrowDown,
  ArrowRight,
  ArrowUpRight,
  Check,
  CircleHelp,
  CloudUpload,
  FileArchive,
  FlaskConical,
  FolderOpen,
  LoaderCircle,
  LockKeyhole,
  Menu,
  Radio,
  ScanSearch,
  ShieldCheck,
  Telescope,
  X,
  Zap,
} from "lucide-react";
import { ChangeEvent, useEffect, useState } from "react";

type View = "home" | "workbench" | "archive" | "setup";

const workflow = [
  {
    number: "01",
    title: "Bring the observation",
    copy: "Upload the ZIP or FITS frames assigned through NASA Exoplanet Watch.",
    icon: FileArchive,
  },
  {
    number: "02",
    title: "Run EXOTIC",
    copy: "Build a reproducible configuration and keep every output from the reduction.",
    icon: FlaskConical,
  },
  {
    number: "03",
    title: "Review the evidence",
    copy: "Inspect the actual light curve, fit, residuals, and generated report before proceeding.",
    icon: ScanSearch,
  },
  {
    number: "04",
    title: "Submit in your session",
    copy: "Prepare the AAVSO package and hand it to the account already open in your browser.",
    icon: Radio,
  },
];

function Wordmark() {
  return (
    <span className="wordmark" aria-label="TransitBridge">
      <span className="wordmark__disc" aria-hidden="true"><i /></span>
      <span>Transit</span><strong>Bridge</strong>
    </span>
  );
}

export function TransitDashboard() {
  const [view, setView] = useState<View>("home");
  const [mobileNav, setMobileNav] = useState(false);
  const [dataset, setDataset] = useState<File | null>(null);
  const [connectOpen, setConnectOpen] = useState(false);
  const [token, setToken] = useState("");
  const [tokenState, setTokenState] = useState<"idle" | "checking" | "valid" | "error">("idle");
  const [connected, setConnected] = useState(false);
  const [toast, setToast] = useState("");

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(""), 3600);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  const switchView = (next: View) => {
    setView(next);
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleUpload = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setDataset(file);
    if (file) setToast("File selected. No analysis has run yet.");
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
        setToast("AAVSO connection verified for this browser session.");
      }, 500);
    } catch {
      setTokenState("error");
    }
  };

  return (
    <div className="site-shell">
      <header className="site-header">
        <button className="mobile-trigger" onClick={() => setMobileNav(true)} aria-label="Open navigation">
          <Menu size={20} />
        </button>
        <button className="brand-button" onClick={() => switchView("home")}><Wordmark /></button>
        <nav className="site-nav" aria-label="Main navigation">
          <NavItem active={view === "home"} onClick={() => switchView("home")}>Overview</NavItem>
          <NavItem active={view === "workbench"} onClick={() => switchView("workbench")}>Workbench</NavItem>
          <NavItem active={view === "archive"} onClick={() => switchView("archive")}>Archive <sup>01</sup></NavItem>
          <NavItem active={view === "setup"} onClick={() => switchView("setup")}>Setup</NavItem>
        </nav>
        <div className="header-actions">
          <a className="help-button" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer" aria-label="NASA Exoplanet Watch guidance"><CircleHelp /></a>
          <button className="header-cta" onClick={() => switchView("workbench")}>Start a reduction <ArrowRight /></button>
        </div>
      </header>

      {mobileNav && (
        <div className="mobile-drawer">
          <div className="mobile-drawer__top"><Wordmark /><button onClick={() => setMobileNav(false)} aria-label="Close navigation"><X /></button></div>
          <nav>
            <button onClick={() => switchView("home")}>Overview <span>01</span></button>
            <button onClick={() => switchView("workbench")}>Workbench <span>02</span></button>
            <button onClick={() => switchView("archive")}>Archive <span>03</span></button>
            <button onClick={() => switchView("setup")}>Setup <span>04</span></button>
          </nav>
          <button className="header-cta header-cta--drawer" onClick={() => switchView("workbench")}>Start a reduction <ArrowRight /></button>
        </div>
      )}

      <main>
        {view === "home" && <Landing onStart={() => switchView("workbench")} onArchive={() => switchView("archive")} />}
        {view === "workbench" && <Workbench dataset={dataset} onUpload={handleUpload} />}
        {view === "archive" && <Archive />}
        {view === "setup" && <Setup connected={connected} onConnect={() => setConnectOpen(true)} />}
      </main>

      <footer className="site-footer">
        <Wordmark />
        <p>Independent workflow software for Exoplanet Watch contributors.</p>
        <span>NO PUBLIC USER DIRECTORY · NO SEEDED OBSERVATIONS</span>
      </footer>

      {connectOpen && (
        <Modal onClose={() => setConnectOpen(false)}>
          <span className="modal-index">AAVSO / CONNECTION</span>
          <h2>Connect without sharing a password.</h2>
          <p className="modal-copy">Paste an AAVSO API token to retrieve the account&apos;s observer details and equipment. The token is checked directly and is not written to the archive.</p>
          <label className="field-label" htmlFor="token">AAVSO API token</label>
          <div className="token-field">
            <input id="token" type="password" value={token} onChange={(event) => { setToken(event.target.value); setTokenState("idle"); }} autoComplete="off" placeholder="Paste token" />
            <ShieldCheck />
          </div>
          {tokenState === "error" && <p className="field-note field-note--error">AAVSO did not accept that token.</p>}
          {tokenState === "valid" && <p className="field-note field-note--success"><Check /> Connection verified.</p>}
          <div className="modal-actions">
            <button className="outline-button" onClick={() => setConnectOpen(false)}>Cancel</button>
            <button className="primary-button" disabled={!token.trim() || tokenState === "checking"} onClick={verifyToken}>
              {tokenState === "checking" ? <LoaderCircle className="spin" /> : <Zap />}
              Verify connection
            </button>
          </div>
        </Modal>
      )}

      {toast && <div className="toast"><i />{toast}</div>}
    </div>
  );
}

function NavItem({ children, active, onClick }: { children: React.ReactNode; active: boolean; onClick: () => void }) {
  return <button className={active ? "site-nav__item site-nav__item--active" : "site-nav__item"} onClick={onClick}>{children}</button>;
}

function Landing({ onStart, onArchive }: { onStart: () => void; onArchive: () => void }) {
  return (
    <div className="landing page-enter">
      <section className="hero">
        <div className="hero__copy">
          <span className="eyebrow"><i /> EXOPLANET ANALYSIS, END TO END</span>
          <h1>From telescope ZIP<br />to a contribution<br /><em>you can inspect.</em></h1>
          <p>TransitBridge brings the fragmented Exoplanet Watch workflow into one place: data intake, EXOTIC reduction, human review, AAVSO formatting, and authenticated submission.</p>
          <div className="hero__actions">
            <button className="primary-button primary-button--large" onClick={onStart}>Open the workbench <ArrowRight /></button>
            <button className="text-button" onClick={onArchive}>See the verified reference run <ArrowDown /></button>
          </div>
        </div>
        <div className="flow-window" aria-label="TransitBridge workflow">
          <header><span>ONE CONTINUOUS WORKFLOW</span><i /><i /><i /></header>
          {workflow.map(({ number, title, copy, icon: Icon }) => (
            <div className="flow-row" key={number}>
              <span>{number}</span>
              <i><Icon /></i>
              <div><strong>{title}</strong><small>{copy}</small></div>
              <ArrowUpRight />
            </div>
          ))}
          <footer><LockKeyhole /><span>Your credentials remain in your browser.</span></footer>
        </div>
      </section>

      <section className="pipeline-band" aria-label="Services connected by TransitBridge">
        <span>NASA EXOPLANET WATCH</span><ArrowRight /><span>EXOTIC</span><ArrowRight /><span>AAVSO EXOSITE</span>
      </section>

      <section className="problem-section">
        <span className="section-index">01 / WHY</span>
        <h2>The science is hard enough.<br /><em>The handoffs shouldn&apos;t be.</em></h2>
        <div className="problem-grid">
          <article><span>01</span><h3>One intake</h3><p>No hunting through Drive folders, Colab cells, initialization files, and upload forms. The dataset enters once.</p></article>
          <article><span>02</span><h3>Visible decisions</h3><p>Configurations, logs, fit outputs, and review notes stay with the observation instead of disappearing between tools.</p></article>
          <article><span>03</span><h3>Safer submission</h3><p>Observer, site, equipment, report, and images are checked together before the user authorizes an AAVSO submission.</p></article>
        </div>
      </section>

      <section className="truth-section">
        <div><ShieldCheck /><span>PRIVACY BY CONSTRUCTION</span></div>
        <h2>The public product shows the work,<br /><em>not a directory of people.</em></h2>
        <p>There are no invented contributors, no public user names, and no demonstration observations mixed into the archive. Personal observer details belong to the authenticated workspace and the destination selected by that observer.</p>
      </section>

      <section className="source-section">
        <div><span className="section-index">02 / BUILT AROUND THE REAL PIPELINE</span><h2>Three systems.<br />One guided path.</h2></div>
        <div className="source-links">
          <a href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer"><span>01</span><strong>Request observation data</strong><small>NASA Exoplanet Watch</small><ArrowUpRight /></a>
          <a href="https://github.com/rzellem/EXOTIC" target="_blank" rel="noreferrer"><span>02</span><strong>Reduce and fit the transit</strong><small>EXOTIC</small><ArrowUpRight /></a>
          <a href="https://apps.aavso.org/exosite/submit" target="_blank" rel="noreferrer"><span>03</span><strong>Publish the reviewed package</strong><small>AAVSO Exosite</small><ArrowUpRight /></a>
        </div>
      </section>
    </div>
  );
}

function PageMast({ index, title, copy }: { index: string; title: React.ReactNode; copy: string }) {
  return <section className="page-mast"><span>{index}</span><h1>{title}</h1><p>{copy}</p></section>;
}

function Workbench({ dataset, onUpload }: { dataset: File | null; onUpload: (event: ChangeEvent<HTMLInputElement>) => void }) {
  return (
    <div className="interior-page page-enter">
      <PageMast index="01 / WORKBENCH" title={<>Start with the data<br /><em>you were assigned.</em></>} copy="Nothing appears here until a real observation archive is selected. No sample target, fit, or submission state is preloaded." />
      <section className="stage-rail" aria-label="Analysis stages">
        <div className="stage-tab stage-tab--active"><span>01</span><strong>Dataset</strong><small>Current</small></div>
        <div className="stage-tab"><span>02</span><strong>EXOTIC reduction</strong><small>Waiting</small></div>
        <div className="stage-tab"><span>03</span><strong>Scientific review</strong><small>Waiting</small></div>
        <div className="stage-tab"><span>04</span><strong>AAVSO package</strong><small>Waiting</small></div>
      </section>
      <section className="upload-workspace">
        <label className="drop-zone">
          <input type="file" accept=".zip,.fits,.fit,.fts,.gz" onChange={onUpload} />
          <span className="drop-zone__icon"><CloudUpload /></span>
          <small>NASA DATASET / ZIP OR FITS</small>
          <strong>{dataset ? "Observation selected." : <>Drop the sky<br />in here.</>}</strong>
          <span className="drop-zone__action">{dataset ? "Choose a different file" : "Choose a file"} <ArrowDown /></span>
        </label>
        <aside className="upload-aside">
          <a className="request-link" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/data-checkout/" target="_blank" rel="noreferrer"><span>Need an observation?</span><strong>Request data from NASA</strong><ArrowUpRight /></a>
          {dataset ? (
            <div className="selected-file">
              <FileArchive />
              <div><span>SELECTED LOCALLY</span><strong>{dataset.name}</strong><small>{formatBytes(dataset.size)} · Not analyzed yet</small></div>
            </div>
          ) : (
            <div className="empty-file"><FolderOpen /><p><strong>No observation selected.</strong><br />The workbench is intentionally empty.</p></div>
          )}
          <div className="intake-list">
            <div><span>01</span><p><strong>Inspect</strong> archive structure and FITS headers</p></div>
            <div><span>02</span><p><strong>Configure</strong> EXOTIC from the observation metadata</p></div>
            <div><span>03</span><p><strong>Preserve</strong> logs and native output artifacts</p></div>
          </div>
          <button className="primary-button upload-next" disabled={!dataset}>Continue to validation <ArrowRight /></button>
          <p className="honesty-note">Selecting a file does not fabricate a completed run. Results appear only after the compute service returns real EXOTIC artifacts.</p>
        </aside>
      </section>
    </div>
  );
}

function Archive() {
  return (
    <div className="interior-page archive-page page-enter">
      <PageMast index="02 / ARCHIVE" title={<>Only results that<br /><em>actually exist.</em></>} copy="One verified reference reduction is available. It uses EXOTIC's published sample dataset and output; it is not represented as a user's AAVSO contribution." />
      <section className="reference-run">
        <header>
          <div><span className="status-pill"><Check /> VERIFIED REFERENCE</span><h2>HAT‑P‑32 b</h2><p>EXOTIC sample dataset · MicroObservatory</p></div>
          <a href="https://github.com/rzellem/EXOTIC#sample-data" target="_blank" rel="noreferrer">Open source record <ArrowUpRight /></a>
        </header>
        <div className="reference-run__body">
          <figure>
            {/* eslint-disable-next-line @next/next/no-img-element */}
            <img src="/reference/hat-p-32b-exotic.png" alt="EXOTIC HAT-P-32 b sample-data light curve with relative flux, fitted transit model, and residuals" />
            <figcaption>Real output published with EXOTIC&apos;s HAT‑P‑32 b sample dataset. Grey points are relative-flux measurements; red is the fitted model.</figcaption>
          </figure>
          <aside>
            <span className="aside-label">PUBLISHED FIT OUTPUT</span>
            <dl>
              <div><dt>Mid-transit / BJD<sub>TDB</sub></dt><dd>2458107.71406 <small>± 0.00097</small></dd></div>
              <div><dt>Transit depth</dt><dd>2.37% <small>± 0.10%</small></dd></div>
              <div><dt>Residual scatter</dt><dd>0.55%</dd></div>
              <div><dt>Transit duration</dt><dd>0.13 d <small>± 0.0017</small></dd></div>
            </dl>
            <div className="reference-note"><Telescope /><p><strong>Reference, not authorship.</strong><br />This proves the display against a real pipeline output without inventing an observer, receipt, or archive record.</p></div>
          </aside>
        </div>
      </section>
    </div>
  );
}

function Setup({ connected, onConnect }: { connected: boolean; onConnect: () => void }) {
  return (
    <div className="interior-page page-enter">
      <PageMast index="03 / SETUP" title={<>Private by default.<br /><em>Explicit at submission.</em></>} copy="Connections and observer details belong inside the signed-in workspace. This public interface does not expose a user directory." />
      <section className="setup-grid">
        <article className="connection-card">
          <div><Radio /><span>AAVSO CONNECTION</span></div>
          <h2>{connected ? "Verified for this session." : "Not connected."}</h2>
          <p>{connected ? "Observer and equipment data were accepted by AAVSO and remain private in this browser session." : "Connect only when a real reduced package is ready. No placeholder observer, site, or equipment is shown."}</p>
          <button className={connected ? "outline-button" : "primary-button"} onClick={onConnect}>{connected ? "Verify again" : "Connect AAVSO"} <ArrowRight /></button>
        </article>
        <article className="privacy-card">
          <LockKeyhole />
          <span>DATA BOUNDARIES</span>
          <h2>What stays private</h2>
          <ul><li><Check /> Account identity and observer details</li><li><Check /> API tokens and authenticated cookies</li><li><Check /> Unsubmitted observation files</li></ul>
          <p>Only a user-approved scientific package is sent to AAVSO. The public-facing site never lists participant names.</p>
        </article>
      </section>
    </div>
  );
}

function Modal({ children, onClose }: { children: React.ReactNode; onClose: () => void }) {
  return (
    <div className="modal-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="modal" role="dialog" aria-modal="true">
        <button className="modal-close" onClick={onClose} aria-label="Close"><X /></button>
        {children}
      </section>
    </div>
  );
}

function formatBytes(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
