"use client";

import {
  ArrowRight,
  ArrowUpRight,
  Check,
  CircleHelp,
  CloudUpload,
  FileArchive,
  FlaskConical,
  FolderOpen,
  Globe2,
  LoaderCircle,
  LockKeyhole,
  LogIn,
  Mail,
  Menu,
  Radio,
  ShieldCheck,
  Telescope,
  UserRound,
  X,
  Zap,
} from "lucide-react";
import Image from "next/image";
import { ChangeEvent, useEffect, useState } from "react";

type View = "observations" | "workbench" | "gallery" | "setup";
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
  const [mobileNav, setMobileNav] = useState(false);
  const [dataset, setDataset] = useState<File | null>(null);
  const [signedInEmail, setSignedInEmail] = useState("");
  const [signInOpen, setSignInOpen] = useState(false);
  const [signInDraft, setSignInDraft] = useState("");
  const [signInError, setSignInError] = useState("");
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
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const handleUpload = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0] ?? null;
    setDataset(file);
    if (file) setToast("File selected. No reduction has run.");
  };

  const continueWithEmail = () => {
    const email = signInDraft.trim();
    if (!/^\S+@\S+\.\S+$/.test(email)) {
      setSignInError("Enter a valid email address.");
      return;
    }
    setSignedInEmail(email);
    setSignInDraft("");
    setSignInError("");
    setSignInOpen(false);
    setToast("Browser session started.");
  };

  const openSignIn = () => {
    setSignInDraft(signedInEmail);
    setSignInError("");
    setSignInOpen(true);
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
          <NavItem active={view === "gallery"} onClick={() => switchView("gallery")}>Gallery <sup>01</sup></NavItem>
          <NavItem active={view === "setup"} onClick={() => switchView("setup")}>Setup</NavItem>
        </nav>
        <div className="header-actions">
          <a className="icon-button" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer" aria-label="NASA Exoplanet Watch help"><CircleHelp /></a>
          <button className={signedInEmail ? "account-button account-button--active" : "account-button"} onClick={openSignIn}>
            {signedInEmail ? <UserRound /> : <LogIn />}
            {signedInEmail ? "Account" : "Sign in"}
          </button>
          <button className="primary-button primary-button--compact" onClick={() => switchView("workbench")}>New reduction</button>
        </div>
      </header>

      {mobileNav && (
        <div className="mobile-drawer">
          <div className="mobile-drawer__head"><Wordmark /><button onClick={() => setMobileNav(false)} aria-label="Close navigation"><X /></button></div>
          <nav>
            <button onClick={() => switchView("observations")}>Observations <span>01</span></button>
            <button onClick={() => switchView("workbench")}>New reduction <span>02</span></button>
            <button onClick={() => switchView("gallery")}>Gallery <span>03</span></button>
            <button onClick={() => switchView("setup")}>Setup <span>04</span></button>
          </nav>
          <button className="mobile-account" onClick={() => { setMobileNav(false); openSignIn(); }}><LogIn />{signedInEmail ? "Account" : "Sign in"}</button>
        </div>
      )}

      <main className="app-main">
        {view === "observations" && <ObservationsIndex signedInEmail={signedInEmail} onSignIn={openSignIn} onNew={() => switchView("workbench")} />}
        {view === "workbench" && <Workbench dataset={dataset} onUpload={handleUpload} signedInEmail={signedInEmail} onSignIn={openSignIn} />}
        {view === "gallery" && <Gallery />}
        {view === "setup" && <Setup connected={connected} onConnect={() => setConnectOpen(true)} />}
      </main>

      {signInOpen && (
        <Modal onClose={() => setSignInOpen(false)}>
          <span className="micro-label">TRANSITBRIDGE / ACCOUNT</span>
          <h2>{signedInEmail ? "Account" : "Sign in"}</h2>
          <p>Use the same email address you will enter in NASA Exoplanet Watch.</p>
          <label className="field-label" htmlFor="account-email">Email address</label>
          <div className="token-field">
            <input id="account-email" type="email" value={signInDraft} onChange={(event) => { setSignInDraft(event.target.value); setSignInError(""); }} autoComplete="email" placeholder="you@example.com" onKeyDown={(event) => { if (event.key === "Enter") continueWithEmail(); }} />
            <Mail />
          </div>
          {signInError && <p className="field-note field-note--error">{signInError}</p>}
          <p className="session-note"><LockKeyhole /> This prototype keeps the email only in this open page. Verified magic-link authentication is not connected yet.</p>
          <div className="modal-actions">
            <button className="secondary-button" onClick={() => setSignInOpen(false)}>Cancel</button>
            <button className="primary-button" disabled={!signInDraft.trim()} onClick={continueWithEmail}><ArrowRight /> Continue</button>
          </div>
        </Modal>
      )}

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

function ObservationsIndex({ signedInEmail, onSignIn, onNew }: { signedInEmail: string; onSignIn: () => void; onNew: () => void }) {
  const [section, setSection] = useState<"activity" | "contributions">("activity");

  return (
    <div className="product-page page-enter">
      <header className="page-head">
        <div><h1>My observations</h1><p>Private reduction history and contribution records.</p></div>
        {signedInEmail && <button className="primary-button" onClick={onNew}>New reduction <ArrowRight /></button>}
      </header>
      {!signedInEmail ? (
        <section className="records-empty records-empty--private">
          <span><LockKeyhole /></span>
          <div><strong>Sign in to view your observations</strong><p>Reduction files, submission status, and contribution history stay private.</p></div>
          <button className="secondary-button" onClick={onSignIn}>Sign in</button>
        </section>
      ) : (
        <>
          <div className="record-tabs" role="tablist" aria-label="Observation record type">
            <button className={section === "activity" ? "active" : ""} onClick={() => setSection("activity")}>All activity</button>
            <button className={section === "contributions" ? "active" : ""} onClick={() => setSection("contributions")}>My contributions</button>
          </div>
          <section className="records-empty">
            <span>{section === "activity" ? <FolderOpen /> : <Telescope />}</span>
            <div><strong>{section === "activity" ? "No observation records" : "No contributions yet"}</strong><p>{section === "activity" ? "A record appears after you add real telescope data." : "Submitted curves will be matched to your AAVSO observer code here."}</p></div>
            {section === "activity" && <button className="secondary-button" onClick={onNew}>Start a reduction <ArrowRight /></button>}
          </section>
        </>
      )}
    </div>
  );
}

function Workbench({
  dataset,
  onUpload,
  signedInEmail,
  onSignIn,
}: {
  dataset: File | null;
  onUpload: (event: ChangeEvent<HTMLInputElement>) => void;
  signedInEmail: string;
  onSignIn: () => void;
}) {
  const [checkoutOpened, setCheckoutOpened] = useState(false);
  const step = !signedInEmail ? 1 : !checkoutOpened ? 2 : !dataset ? 3 : 4;

  return (
    <div className="product-page task-page page-enter">
      <header className="task-head"><div><h1>New reduction</h1><p>One required action at a time.</p></div><span>Step {step} of 4</span></header>
      <div className="task-progress" aria-label={`Step ${step} of 4`}><i style={{ width: `${step * 25}%` }} /></div>

      {step === 1 && (
        <section className="single-task">
          <span className="single-task__icon"><UserRound /></span>
          <span className="micro-label">ACCOUNT</span>
          <h2>Sign in with your request email</h2>
          <p>Use the address where NASA should send the observation download.</p>
          <button className="primary-button single-task__action" onClick={onSignIn}><LogIn /> Sign in</button>
        </section>
      )}

      {step === 2 && (
        <section className="single-task">
          <span className="single-task__icon"><Telescope /></span>
          <span className="micro-label">NASA EXOPLANET WATCH</span>
          <h2>Request an observation</h2>
          <p>NASA will email this address with Google Drive and ZIP download buttons.</p>
          <div className="task-email"><Mail /><div><small>Request email</small><strong>{signedInEmail}</strong></div><button onClick={onSignIn}>Change</button></div>
          <a className="primary-button single-task__action" href="https://epw.ipac.caltech.edu/checkout/" target="_blank" rel="noreferrer" onClick={() => setCheckoutOpened(true)}><Telescope /> Open NASA checkout <ArrowUpRight /></a>
          <small className="single-task__note">reCAPTCHA required · one request every 48 hours</small>
        </section>
      )}

      {step === 3 && (
        <section className="single-task single-task--upload">
          <span className="micro-label">NASA EMAIL</span>
          <h2>Add the downloaded ZIP</h2>
          <p>Finish NASA’s form. When their email arrives, press <strong>Download ZIP</strong> and drop that file below.</p>
          <label className="task-drop">
            <input type="file" accept=".zip,.fits,.fit,.fts,.gz" onChange={onUpload} />
            <span><CloudUpload /></span>
            <strong>Drop NASA’s ZIP here</strong>
            <small>or click to choose the file</small>
          </label>
          <div className="task-links"><a href="https://epw.ipac.caltech.edu/checkout/" target="_blank" rel="noreferrer">Open NASA checkout again <ArrowUpRight /></a><button onClick={onSignIn}>Change email</button></div>
        </section>
      )}

      {step === 4 && dataset && (
        <section className="single-task single-task--ready">
          <span className="single-task__icon"><FileArchive /></span>
          <span className="micro-label">OBSERVATION ADDED</span>
          <h2>{dataset.name}</h2>
          <p>{formatBytes(dataset.size)} · selected locally · not analyzed</p>
          <div className="ready-facts"><div><span>Engine</span><strong>EXOTIC 4.3.1</strong></div><div><span>Input</span><strong>NASA ZIP</strong></div></div>
          <button className="primary-button single-task__action" disabled>Worker connection required</button>
          <label className="replace-file"><input type="file" accept=".zip,.fits,.fit,.fts,.gz" onChange={onUpload} />Replace file</label>
          <small className="single-task__note">No target, progress, or result is inferred.</small>
        </section>
      )}
    </div>
  );
}

function Gallery() {
  return (
    <div className="product-page page-enter">
      <header className="page-head"><div><h1>Light curve gallery</h1><p>Verified public contribution records.</p></div></header>
      <section className="gallery-scope"><Globe2 /><div><strong>Public attribution by observer code</strong><p>Published curve, target, telescope, observation date, contribution ID, and AAVSO observer code. Names and account details stay private.</p></div></section>
      <section className="gallery-grid">
        <article className="gallery-card">
          <a className="gallery-card__plot" href="https://app.aavso.org/exosite/g/18518/" target="_blank" rel="noreferrer">
            <Image src="/contributions/aavso-18518-hats-43.png" alt="Official AAVSO differential magnitude light curve for HATS-43 b, observed by RVBA on October 21, 2018" width={1400} height={600} />
            <span>Official AAVSO plot <ArrowUpRight /></span>
          </a>
          <div className="gallery-card__body">
            <div className="gallery-card__top">
              <div><span className="micro-label">AAVSO RECORD 18518</span><h2>HATS-43 b</h2><p>MicroObservatory · Cecilia</p></div>
              <span className="tag tag--green"><Check /> Public</span>
            </div>
            <dl className="gallery-facts">
              <div><dt>Observer</dt><dd>RVBA</dd></div>
              <div><dt>Secondary</dt><dd>MOBS</dd></div>
              <div><dt>Observed</dt><dd>2018-10-21</dd></div>
              <div><dt>Series</dt><dd>65 · 4.42 hr</dd></div>
            </dl>
            <div className="gallery-card__status"><span>Imported from AAVSO</span><span>NASA index pending</span></div>
            <div className="gallery-card__links">
              <a href="https://app.aavso.org/exosite/g/18518/" target="_blank" rel="noreferrer">View record <ArrowUpRight /></a>
              <a href="https://app.aavso.org/exosite/d/18518/" target="_blank" rel="noreferrer">Download source <ArrowUpRight /></a>
            </div>
          </div>
        </article>
      </section>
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
