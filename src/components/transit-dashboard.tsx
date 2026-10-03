"use client";

import {
  Activity,
  ArrowLeft,
  ArrowRight,
  BadgeCheck,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  CircleHelp,
  CloudUpload,
  ExternalLink,
  FileArchive,
  FlaskConical,
  FolderClock,
  Gauge,
  GraduationCap,
  LayoutDashboard,
  LoaderCircle,
  LogOut,
  Menu,
  Orbit,
  Plus,
  Radio,
  RefreshCw,
  Satellite,
  Settings,
  ShieldCheck,
  Sparkles,
  Telescope,
  UserRound,
  Users,
  X,
  Zap,
} from "lucide-react";
import { ChangeEvent, useEffect, useRef, useState } from "react";
import { LightCurve } from "@/components/light-curve";
import {
  cohortMembers,
  contributions,
  pipelineStages,
  qualityChecks,
  type PipelineStage,
} from "@/data/demo";

type View = "workspace" | "contributions" | "cohort" | "settings";
type RunState = "idle" | "running" | "complete";

const stageOrder: Record<PipelineStage, number> = {
  intake: 0,
  reduce: 1,
  review: 2,
  submit: 3,
};

function BrandMark() {
  return (
    <div className="brand-mark" aria-hidden="true">
      <span className="brand-mark__orbit" />
      <span className="brand-mark__planet" />
    </div>
  );
}

function StatusDot({ tone = "green" }: { tone?: "green" | "blue" | "amber" }) {
  return <span className={`status-dot status-dot--${tone}`} aria-hidden="true" />;
}

export function TransitDashboard() {
  const [view, setView] = useState<View>("workspace");
  const [stage, setStage] = useState<PipelineStage>("review");
  const [runState, setRunState] = useState<RunState>("complete");
  const [progress, setProgress] = useState(100);
  const [datasetName, setDatasetName] = useState("HATS-43_2026-09-29.zip");
  const [datasetSize, setDatasetSize] = useState("412 MB · 184 FITS frames");
  const [mobileNav, setMobileNav] = useState(false);
  const [modal, setModal] = useState<"connect" | "submit" | null>(null);
  const [submitted, setSubmitted] = useState(false);
  const [toast, setToast] = useState("");
  const [token, setToken] = useState("");
  const [tokenState, setTokenState] = useState<"idle" | "checking" | "valid" | "error">("idle");
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timeout = setTimeout(() => setToast(""), 3600);
    return () => clearTimeout(timeout);
  }, [toast]);

  const switchView = (next: View) => {
    setView(next);
    setMobileNav(false);
  };

  const handleUpload = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    setDatasetName(file.name);
    setDatasetSize(`${(file.size / 1024 / 1024).toFixed(1)} MB · awaiting inspection`);
    setStage("reduce");
    setRunState("idle");
    setProgress(0);
    setToast("Dataset received. FITS inspection is ready.");
  };

  const startReduction = () => {
    if (timerRef.current) clearInterval(timerRef.current);
    setRunState("running");
    setStage("reduce");
    setProgress(8);
    let current = 8;
    timerRef.current = setInterval(() => {
      current += current < 62 ? 9 : 5;
      if (current >= 100) {
        if (timerRef.current) clearInterval(timerRef.current);
        setProgress(100);
        setRunState("complete");
        setStage("review");
        setToast("Reduction complete. Six quality checks finished.");
      } else {
        setProgress(current);
      }
    }, 420);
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
      setTimeout(() => {
        setModal(null);
        setToast("AAVSO account connected. Observer profile verified.");
      }, 650);
    } catch {
      setTokenState("error");
    }
  };

  const confirmSubmission = () => {
    setModal(null);
    setStage("submit");
    setToast("Connector is preparing the authenticated AAVSO upload…");
    setTimeout(() => {
      setSubmitted(true);
      setToast("Submission package sent. Confirmation TB-26-1048 recorded.");
    }, 1400);
  };

  return (
    <div className="app-shell">
      <aside className={`sidebar ${mobileNav ? "sidebar--open" : ""}`}>
        <div className="sidebar__brand">
          <BrandMark />
          <div>
            <span className="sidebar__brand-name">TRANSIT</span>
            <span className="sidebar__brand-name sidebar__brand-name--accent">BRIDGE</span>
          </div>
          <button className="icon-button sidebar__close" onClick={() => setMobileNav(false)} aria-label="Close navigation">
            <X size={18} />
          </button>
        </div>

        <nav className="sidebar__nav" aria-label="Main navigation">
          <p className="eyebrow sidebar__label">Mission control</p>
          <NavButton active={view === "workspace"} icon={<LayoutDashboard />} onClick={() => switchView("workspace")}>
            Workspace
          </NavButton>
          <NavButton active={view === "contributions"} icon={<Orbit />} onClick={() => switchView("contributions")} badge="3">
            Contributions
          </NavButton>
          <NavButton active={view === "cohort"} icon={<Users />} onClick={() => switchView("cohort")}>
            Exeter cohort
          </NavButton>

          <p className="eyebrow sidebar__label sidebar__label--second">Your tools</p>
          <NavButton icon={<Telescope />} onClick={() => { switchView("workspace"); setStage("intake"); }}>
            Request data
          </NavButton>
          <NavButton icon={<BookOpen />} onClick={() => setToast("Field guide opened in a new panel.")}>
            Field guide
          </NavButton>
          <NavButton active={view === "settings"} icon={<Settings />} onClick={() => switchView("settings")}>
            Settings
          </NavButton>
        </nav>

        <div className="sidebar__program">
          <div className="sidebar__program-icon"><GraduationCap size={18} /></div>
          <div>
            <span>Exeter Astronomy</span>
            <small>Founding cohort · 8 members</small>
          </div>
          <ChevronDown size={15} />
        </div>

        <div className="sidebar__profile">
          <div className="avatar">RV</div>
          <div>
            <span>Roy Vaid</span>
            <small><StatusDot /> Observer connected</small>
          </div>
          <LogOut size={16} />
        </div>
      </aside>

      {mobileNav && <button className="sidebar-scrim" onClick={() => setMobileNav(false)} aria-label="Close navigation" />}

      <main className="main-shell">
        <header className="topbar">
          <button className="icon-button mobile-menu" onClick={() => setMobileNav(true)} aria-label="Open navigation">
            <Menu size={20} />
          </button>
          <div className="topbar__path">
            <span>EXETER ASTRONOMY</span>
            <span>/</span>
            <strong>{view === "workspace" ? "HATS-43 b" : view}</strong>
          </div>
          <div className="topbar__actions">
            <div className="system-status"><StatusDot /> All systems nominal</div>
            <button className="icon-button" aria-label="Help"><CircleHelp size={18} /></button>
            <button className="button button--small" onClick={() => { setView("workspace"); setStage("intake"); }}>
              <Plus size={16} /> New analysis
            </button>
          </div>
        </header>

        {view === "workspace" && (
          <Workspace
            stage={stage}
            runState={runState}
            progress={progress}
            datasetName={datasetName}
            datasetSize={datasetSize}
            submitted={submitted}
            onStageChange={setStage}
            onUpload={handleUpload}
            onRun={startReduction}
            onConnect={() => setModal("connect")}
            onSubmit={() => setModal("submit")}
          />
        )}
        {view === "contributions" && <ContributionsView />}
        {view === "cohort" && <CohortView />}
        {view === "settings" && <SettingsView onConnect={() => setModal("connect")} />}
      </main>

      {modal === "connect" && (
        <Modal title="Connect your AAVSO account" onClose={() => setModal(null)}>
          <div className="modal__intro-icon"><Radio size={22} /></div>
          <p className="modal__lede">
            Generate an API token in your AAVSO settings, then paste it below. We use it to verify your observer code, sites, and equipment—never your password.
          </p>
          <label className="field-label" htmlFor="token">AAVSO API token</label>
          <div className="token-field">
            <input
              id="token"
              type="password"
              value={token}
              onChange={(event) => { setToken(event.target.value); setTokenState("idle"); }}
              placeholder="Paste token or use demo-aavso-token"
              autoComplete="off"
            />
            <ShieldCheck size={18} />
          </div>
          {tokenState === "error" && <p className="field-message field-message--error">We could not verify that token. Check it in AAVSO settings and try again.</p>}
          {tokenState === "valid" && <p className="field-message field-message--success"><Check size={15} /> Observer profile verified.</p>}
          <div className="modal__actions">
            <button className="button button--ghost" onClick={() => setModal(null)}>Cancel</button>
            <button className="button" disabled={!token.trim() || tokenState === "checking"} onClick={verifyToken}>
              {tokenState === "checking" ? <LoaderCircle className="spin" size={16} /> : <Zap size={16} />}
              Verify connection
            </button>
          </div>
          <p className="modal__fineprint">For this prototype, <code>demo-aavso-token</code> loads a safe demonstration profile.</p>
        </Modal>
      )}

      {modal === "submit" && (
        <Modal title="Confirm AAVSO submission" onClose={() => setModal(null)}>
          <div className="submission-summary">
            <LightCurve compact />
            <div>
              <span className="eyebrow">HATS-43 b</span>
              <strong>184 observations</strong>
              <small>Sep 29, 2026 · Exoplanet report + FOV image</small>
            </div>
          </div>
          <div className="consent-box">
            <ShieldCheck size={19} />
            <p>
              This submits through your authenticated AAVSO session as observer <strong>EXO1</strong>, using Cay Observatory and the saved equipment package.
            </p>
          </div>
          <label className="check-row">
            <input type="checkbox" defaultChecked />
            <span>I reviewed the analysis and consent to sharing the selected site and equipment details with this observation.</span>
          </label>
          <div className="modal__actions">
            <button className="button button--ghost" onClick={() => setModal(null)}>Go back</button>
            <button className="button" onClick={confirmSubmission}>
              Submit observation <ArrowRight size={16} />
            </button>
          </div>
        </Modal>
      )}

      {toast && <div className="toast"><CheckCircle2 size={17} /> {toast}</div>}
    </div>
  );
}

function NavButton({
  children,
  icon,
  active,
  onClick,
  badge,
}: {
  children: React.ReactNode;
  icon: React.ReactElement<{ size?: number }>;
  active?: boolean;
  onClick: () => void;
  badge?: string;
}) {
  return (
    <button className={`nav-button ${active ? "nav-button--active" : ""}`} onClick={onClick}>
      {icon}
      <span>{children}</span>
      {badge && <small>{badge}</small>}
    </button>
  );
}

function Workspace({
  stage,
  runState,
  progress,
  datasetName,
  datasetSize,
  submitted,
  onStageChange,
  onUpload,
  onRun,
  onConnect,
  onSubmit,
}: {
  stage: PipelineStage;
  runState: RunState;
  progress: number;
  datasetName: string;
  datasetSize: string;
  submitted: boolean;
  onStageChange: (stage: PipelineStage) => void;
  onUpload: (event: ChangeEvent<HTMLInputElement>) => void;
  onRun: () => void;
  onConnect: () => void;
  onSubmit: () => void;
}) {
  return (
    <div className="workspace page-enter">
      <section className="workspace__heading">
        <div>
          <div className="eyebrow"><Satellite size={14} /> ACTIVE ANALYSIS · EPW-261003-084</div>
          <h1>HATS-43 <i>b</i></h1>
          <p>One observation, from raw telescope frames to a research-ready light curve.</p>
        </div>
        <div className="target-meta">
          <div><span>Period</span><strong>4.38885 d</strong></div>
          <div><span>Depth</span><strong>1.21%</strong></div>
          <div><span>Host</span><strong>G-type</strong></div>
        </div>
      </section>

      <section className="mission-track" aria-label="Analysis stages">
        {pipelineStages.map((item, index) => {
          const active = stage === item.id;
          const complete = stageOrder[item.id] < stageOrder[stage] || (item.id === "review" && stage === "submit");
          return (
            <button
              key={item.id}
              className={`mission-step ${active ? "mission-step--active" : ""} ${complete ? "mission-step--complete" : ""}`}
              onClick={() => onStageChange(item.id)}
            >
              <span className="mission-step__node">{complete ? <Check size={14} /> : item.number}</span>
              <span><small>{item.shortLabel}</small><strong>{item.label}</strong></span>
              {index < pipelineStages.length - 1 && <span className="mission-step__line" />}
            </button>
          );
        })}
      </section>

      {stage === "intake" && <IntakeStage datasetName={datasetName} datasetSize={datasetSize} onUpload={onUpload} />}
      {stage === "reduce" && <ReductionStage runState={runState} progress={progress} onRun={onRun} />}
      {stage === "review" && <ReviewStage onNext={() => onStageChange("submit")} />}
      {stage === "submit" && (
        <SubmitStage submitted={submitted} onConnect={onConnect} onSubmit={onSubmit} onBack={() => onStageChange("review")} />
      )}
    </div>
  );
}

function IntakeStage({
  datasetName,
  datasetSize,
  onUpload,
}: {
  datasetName: string;
  datasetSize: string;
  onUpload: (event: ChangeEvent<HTMLInputElement>) => void;
}) {
  return (
    <section className="stage-grid page-enter">
      <article className="panel panel--wide intake-panel">
        <div className="panel__heading">
          <div><span className="eyebrow">01 · DATASET</span><h2>Bring in telescope data</h2></div>
          <a className="text-link" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/data-checkout/" target="_blank" rel="noreferrer">
            Request from NASA <ExternalLink size={14} />
          </a>
        </div>
        <label className="upload-zone">
          <input type="file" accept=".zip,.fits,.fit" onChange={onUpload} />
          <span className="upload-zone__icon"><CloudUpload size={28} /></span>
          <strong>Drop your NASA ZIP here</strong>
          <small>or choose a file · ZIP and FITS supported</small>
        </label>
        <div className="recent-dataset">
          <FileArchive size={21} />
          <div><strong>{datasetName}</strong><small>{datasetSize}</small></div>
          <span className="pill pill--green"><Check size={12} /> Parsed</span>
        </div>
      </article>
      <aside className="panel guidance-panel">
        <span className="eyebrow">WHAT WE CHECK</span>
        <h3>No file wrangling required.</h3>
        <ul className="check-list">
          <li><CheckCircle2 /> Identify science and calibration frames</li>
          <li><CheckCircle2 /> Read target, time, filter, and exposure headers</li>
          <li><CheckCircle2 /> Flag corrupt or duplicated images</li>
          <li><CheckCircle2 /> Build a valid EXOTIC configuration</li>
        </ul>
      </aside>
    </section>
  );
}

function ReductionStage({ runState, progress, onRun }: { runState: RunState; progress: number; onRun: () => void }) {
  const logs = [
    ["00:01", "184 FITS frames indexed"],
    ["00:08", "Astrometric solution locked"],
    ["00:19", "Comparison ensemble selected"],
    ["00:34", "Aperture photometry complete"],
    ["00:47", "Nested fit converged"],
  ];
  return (
    <section className="stage-grid page-enter">
      <article className="panel panel--wide reduction-panel">
        <div className="panel__heading">
          <div><span className="eyebrow">02 · REDUCTION</span><h2>EXOTIC is ready to run</h2></div>
          <span className={`pill ${runState === "running" ? "pill--blue" : "pill--green"}`}>
            {runState === "running" ? <LoaderCircle className="spin" size={12} /> : <Check size={12} />}
            {runState === "running" ? "Running" : runState === "complete" ? "Complete" : "Configured"}
          </span>
        </div>
        <div className="reduction-visual">
          <div className="reduction-ring" style={{ "--progress": `${progress * 3.6}deg` } as React.CSSProperties}>
            <div><strong>{progress}%</strong><small>PIPELINE</small></div>
          </div>
          <div className="reduction-copy">
            <h3>{runState === "running" ? "Reducing 184 observations" : "Configuration passed 12 checks"}</h3>
            <p>Target coordinates, timing, exposure, filter, comparison candidates, and planetary priors are prepared.</p>
            <button className="button" onClick={onRun} disabled={runState === "running"}>
              {runState === "running" ? <LoaderCircle className="spin" size={16} /> : <FlaskConical size={16} />}
              {runState === "running" ? "Reduction in progress" : "Run EXOTIC"}
            </button>
          </div>
        </div>
      </article>
      <aside className="panel terminal-panel">
        <div className="terminal-panel__top"><span /><span /><span /><small>EXOTIC 4.3.1</small></div>
        <div className="terminal-panel__body">
          {logs.map(([time, line], index) => (
            <p key={line} className={progress < (index + 1) * 18 ? "terminal-line--muted" : ""}>
              <span>{time}</span>{line}
            </p>
          ))}
          {runState === "running" && <p><span>•••</span><i>Working</i></p>}
        </div>
      </aside>
    </section>
  );
}

function ReviewStage({ onNext }: { onNext: () => void }) {
  return (
    <section className="review-layout page-enter">
      <article className="panel chart-panel">
        <div className="panel__heading">
          <div><span className="eyebrow">03 · SCIENTIFIC REVIEW</span><h2>A clear transit was recovered</h2></div>
          <div className="legend"><span className="legend__point" /> Observed <span className="legend__line" /> Model</div>
        </div>
        <LightCurve />
        <div className="metric-row">
          <div><span>Mid-transit</span><strong>2461313.7482</strong><small>BJD<sub>TDB</sub></small></div>
          <div><span>Depth</span><strong>1.21%</strong><small>± 0.09%</small></div>
          <div><span>Duration</span><strong>2h 41m</strong><small>± 7 min</small></div>
          <div><span>Residual RMS</span><strong>2.7</strong><small>mmag</small></div>
        </div>
      </article>

      <aside className="panel quality-panel">
        <div className="quality-panel__score">
          <div><Gauge size={19} /><span>Submission quality</span></div>
          <strong>A−</strong>
        </div>
        <div className="quality-list">
          {qualityChecks.map((check) => (
            <div key={check.label} className="quality-item">
              <span className={`quality-item__icon quality-item__icon--${check.status}`}>
                {check.status === "pass" ? <Check size={13} /> : "!"}
              </span>
              <div><strong>{check.label}</strong><small>{check.detail}</small></div>
            </div>
          ))}
        </div>
        <div className="review-note"><Sparkles size={17} /><p><strong>Why A−?</strong> The curve is scientifically useful. The shorter post-egress baseline slightly weakens detrending.</p></div>
        <button className="button button--full" onClick={onNext}>Prepare submission <ArrowRight size={16} /></button>
      </aside>
    </section>
  );
}

function SubmitStage({
  submitted,
  onConnect,
  onSubmit,
  onBack,
}: {
  submitted: boolean;
  onConnect: () => void;
  onSubmit: () => void;
  onBack: () => void;
}) {
  return (
    <section className="stage-grid page-enter">
      <article className="panel panel--wide submit-panel">
        <div className="panel__heading">
          <div><span className="eyebrow">04 · SUBMISSION</span><h2>{submitted ? "Observation submitted" : "One review, then publish"}</h2></div>
          {submitted && <span className="pill pill--green"><BadgeCheck size={13} /> Receipt saved</span>}
        </div>
        {submitted ? (
          <div className="success-state">
            <div className="success-state__mark"><Check size={32} /></div>
            <span className="eyebrow">AAVSO CONFIRMATION</span>
            <h3>TB-26-1048</h3>
            <p>Your submission was sent as observer EXO1. We’ll monitor its archive status and attach the permanent record to your profile.</p>
            <div className="success-state__actions">
              <button className="button button--ghost">View contribution</button>
              <button className="button">Start another analysis <ArrowRight size={16} /></button>
            </div>
          </div>
        ) : (
          <>
            <div className="package-list">
              <PackageRow icon={<FileArchive />} name="AAVSO report" detail="HATS-43b_20260929_AAVSO.txt" status="Validated" />
              <PackageRow icon={<Activity />} name="Field and light curve images" detail="2 PNG files · 1.8 MB" status="Attached" />
              <PackageRow icon={<UserRound />} name="Observer attribution" detail="EXO1 · Cay Observatory" status="Matched" />
            </div>
            <div className="submit-actions">
              <button className="button button--ghost" onClick={onBack}><ArrowLeft size={16} /> Back to review</button>
              <button className="button" onClick={onSubmit}>Review & submit <ArrowRight size={16} /></button>
            </div>
          </>
        )}
      </article>
      <aside className="panel connection-panel">
        <div className="connection-panel__header"><span className="connection-mark"><Radio size={18} /></span><span className="pill pill--green"><StatusDot /> Connected</span></div>
        <span className="eyebrow">AAVSO ACCOUNT</span>
        <h3>Demo Observer</h3>
        <dl>
          <div><dt>Observer code</dt><dd>EXO1</dd></div>
          <div><dt>Site</dt><dd>Cay Observatory</dd></div>
          <div><dt>Equipment</dt><dd>0.4 m · CMOS</dd></div>
        </dl>
        <button className="text-link" onClick={onConnect}>Reconnect or change account <RefreshCw size={13} /></button>
        <p className="connection-panel__fine"><ShieldCheck size={15} /> Submission uses your local AAVSO session. TransitBridge never receives your password.</p>
      </aside>
    </section>
  );
}

function PackageRow({ icon, name, detail, status }: { icon: React.ReactElement; name: string; detail: string; status: string }) {
  return (
    <div className="package-row">
      <span className="package-row__icon">{icon}</span>
      <div><strong>{name}</strong><small>{detail}</small></div>
      <span className="pill pill--green"><Check size={12} /> {status}</span>
    </div>
  );
}

function ContributionsView() {
  return (
    <div className="content-page page-enter">
      <div className="content-page__heading"><div><span className="eyebrow">RESEARCH RECORD</span><h1>Your contributions</h1><p>Every analysis, submission, and archive record in one place.</p></div><button className="button"><Plus size={16} /> New analysis</button></div>
      <section className="stat-strip">
        <div><span>Datasets reduced</span><strong>03</strong><small>584 total observations</small></div>
        <div><span>Archived</span><strong>02</strong><small>Linked to observer EXO1</small></div>
        <div><span>Targets studied</span><strong>03</strong><small>Across 2 constellations</small></div>
        <div><span>Research time</span><strong>7.4h</strong><small>Automated compute</small></div>
      </section>
      <section className="panel table-panel">
        <div className="table-panel__heading"><h2>Observation log</h2><button className="button button--ghost button--small">Export portfolio</button></div>
        <div className="data-table">
          <div className="data-table__row data-table__row--head"><span>Target</span><span>Observed</span><span>Data points</span><span>Quality</span><span>Status</span><span /></div>
          {contributions.map((item) => (
            <div className="data-table__row" key={item.target}>
              <strong>{item.target}</strong><span>{item.observed}</span><span>{item.points}</span><span>{item.quality}</span>
              <span className={`pill ${item.status === "Archived" ? "pill--green" : "pill--blue"}`}>{item.status}</span>
              <button className="icon-button" aria-label={`Open ${item.target}`}><ArrowRight size={15} /></button>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}

function CohortView() {
  return (
    <div className="content-page page-enter">
      <div className="content-page__heading"><div><span className="eyebrow">MENTOR WORKSPACE</span><h1>Exeter Astronomy</h1><p>See where each researcher is blocked and review work before it leaves the cohort.</p></div><button className="button"><Plus size={16} /> Invite student</button></div>
      <section className="cohort-layout">
        <article className="panel cohort-board">
          <div className="panel__heading"><div><span className="eyebrow">ACTIVE THIS WEEK</span><h2>Four analyses in motion</h2></div><span className="pill pill--green"><StatusDot /> 8 members</span></div>
          <div className="member-list">
            {cohortMembers.map((member) => (
              <div className="member-row" key={member.name}>
                <span className="avatar avatar--small">{member.initials}</span>
                <div><strong>{member.name}</strong><small>{member.target}</small></div>
                <span className="member-row__state">{member.state}</span>
                <button className="icon-button" aria-label={`Open ${member.name}`}><ArrowRight size={15} /></button>
              </div>
            ))}
          </div>
        </article>
        <aside className="panel cohort-callout">
          <span className="cohort-callout__icon"><Telescope size={25} /></span>
          <span className="eyebrow">NEXT REVIEW SESSION</span>
          <h3>Sunday, 7:00 PM</h3>
          <p>Two light curves are ready for mentor review. HATS-43 b has one flagged baseline warning.</p>
          <button className="button button--full">Open review queue <ArrowRight size={16} /></button>
        </aside>
      </section>
    </div>
  );
}

function SettingsView({ onConnect }: { onConnect: () => void }) {
  return (
    <div className="content-page page-enter">
      <div className="content-page__heading"><div><span className="eyebrow">CONFIGURATION</span><h1>Observer settings</h1><p>Set details once; reuse them across every reduction and submission.</p></div></div>
      <section className="settings-grid">
        <article className="panel settings-card">
          <div className="settings-card__icon"><Radio /></div><div><h2>AAVSO connection</h2><p>Observer EXO1 · API profile verified</p></div><span className="pill pill--green"><StatusDot /> Connected</span><button className="button button--ghost" onClick={onConnect}>Manage connection</button>
        </article>
        <article className="panel settings-card">
          <div className="settings-card__icon"><Telescope /></div><div><h2>Default equipment</h2><p>0.4 m reflector · CMOS · Cousins R</p></div><span className="pill">Package 2</span><button className="button button--ghost">Edit details</button>
        </article>
        <article className="panel settings-card">
          <div className="settings-card__icon"><FolderClock /></div><div><h2>Data retention</h2><p>Raw FITS removed 30 days after submission</p></div><span className="pill">30 days</span><button className="button button--ghost">Change policy</button>
        </article>
      </section>
    </div>
  );
}

function Modal({ title, children, onClose }: { title: string; children: React.ReactNode; onClose: () => void }) {
  return (
    <div className="modal-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <section className="modal" role="dialog" aria-modal="true" aria-labelledby="modal-title">
        <div className="modal__header"><div><span className="eyebrow">SECURE CONNECTION</span><h2 id="modal-title">{title}</h2></div><button className="icon-button" onClick={onClose} aria-label="Close"><X size={18} /></button></div>
        {children}
      </section>
    </div>
  );
}
