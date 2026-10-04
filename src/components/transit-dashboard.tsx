"use client";

/* eslint-disable @next/next/no-img-element */

import {
  ArrowRight,
  ArrowUpRight,
  Check,
  CircleHelp,
  CloudUpload,
  Copy,
  Download,
  FileArchive,
  FlaskConical,
  FolderOpen,
  LoaderCircle,
  LockKeyhole,
  LogIn,
  LogOut,
  Mail,
  Menu,
  Radio,
  RefreshCw,
  Send,
  ShieldCheck,
  Telescope,
  UserRound,
  X,
  Zap,
} from "lucide-react";
import Image from "next/image";
import { ChangeEvent, DragEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { PublicContribution } from "@/lib/gallery";
import type { Artifact, JobRecord } from "@/lib/jobs";

type View = "observations" | "workbench" | "gallery" | "setup";
type User = {
  id: string;
  email: string;
  observerCode: string | null;
  aavsoProfile: unknown;
};
type Health = { database: boolean; worker: boolean; submission: boolean; email: boolean; emailProduction: boolean };
type EquipmentChoice = { id: string; label: string; siteId: string | null };
type SubmissionProgress = { percent: number; message: string; active: boolean };
type SetupField = { label: string; value: string };
type ObservatoryPreset = { label: string; shortLabel: string; site: SetupField[]; equipment: SetupField[] };

const NASA_CHECKOUT_URL = "https://epw.ipac.caltech.edu/checkout/";

const IMPORTED_CONTRIBUTION: PublicContribution = {
  id: "aavso-18518",
  target: "HATS-43 b",
  telescope: "MicroObservatory · Cecilia",
  observedAt: "2018-10-21",
  frameCount: 65,
  observerCode: "RVBA",
  secondaryObserverCode: "MOBS",
  submittedAt: null,
  receiptUrl: "https://app.aavso.org/exosite/g/18518/",
  sourceUrl: "https://app.aavso.org/exosite/d/18518/",
  plotUrl: "/contributions/exotic-hats-43b-2018-10-20-submitted.png",
  recordLabel: "AAVSO RECORD 18518",
  directRecord: true,
  source: "imported",
};

const OBSERVATORY_PRESETS: Record<"micro" | "table", ObservatoryPreset> = {
  micro: {
    label: "MicroObservatory",
    shortLabel: "MicroObservatory",
    site: [
      { label: "Site Name", value: "MicroObservatory" },
      { label: "Latitude", value: "31.68" },
      { label: "Longitude", value: "-110.88" },
      { label: "Altitude (meters)", value: "1268" },
    ],
    equipment: [
      { label: "Equipment name", value: "MicroObservatory" },
      { label: "Observing type", value: "Exoplanet" },
      { label: "Telescope Details · Model", value: "MicroObservatory 6-inch Maksutov" },
      { label: "Aperture (mm)", value: "152" },
      { label: "Focal Length (mm)", value: "560" },
      { label: "Camera type", value: "CCD" },
      { label: "Detector Details · Model", value: "KAF-1402ME" },
      { label: "Gain", value: "53.6" },
      { label: "Readout noise", value: "15" },
      { label: "Dark current", value: "15" },
      { label: "Linearity", value: "4095" },
      { label: "Comments", value: "NASA Exoplanet Watch / MicroObservatory; detector 650 x 500 pixels; 13.8 x 13.8 microns; CV filter." },
    ],
  },
  table: {
    label: "Table Mountain Facility / Luke",
    shortLabel: "Table Mountain / Luke",
    site: [
      { label: "Site Name", value: "Table Mountain Facility" },
      { label: "Latitude", value: "34.38" },
      { label: "Longitude", value: "-117.68" },
      { label: "Altitude (meters)", value: "2292" },
    ],
    equipment: [
      { label: "Equipment name", value: "Luke" },
      { label: "Observing type", value: "Exoplanet" },
      { label: "Telescope Details · Model", value: "0.4 m Luke telescope" },
      { label: "Aperture (mm)", value: "400" },
      { label: "Focal Length (mm)", value: "1219" },
      { label: "Camera type", value: "CCD" },
      { label: "Detector Details · Model", value: "FLI Camera" },
      { label: "Comments", value: "NASA Exoplanet Watch / JPL Table Mountain Facility; detector 1365 x 1365 pixels; 27 x 27 microns; filters R, V, I, C, B, U." },
    ],
  },
};

function Wordmark() {
  return (
    <span className="wordmark" aria-label="Exoplanet World">
      <span className="wordmark__disc" aria-hidden="true"><i /></span>
      <span>Exoplanet</span><strong>World</strong>
    </span>
  );
}

export function TransitDashboard() {
  const [view, setView] = useState<View>("observations");
  const [mobileNav, setMobileNav] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [contributions, setContributions] = useState<PublicContribution[]>([IMPORTED_CONTRIBUTION]);
  const [galleryLoading, setGalleryLoading] = useState(true);
  const [activeJob, setActiveJob] = useState<JobRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [checkoutOpened, setCheckoutOpened] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [authOpen, setAuthOpen] = useState(false);
  const [authStage, setAuthStage] = useState<"email" | "code">("email");
  const [authEmail, setAuthEmail] = useState("");
  const [authCode, setAuthCode] = useState("");
  const [authBusy, setAuthBusy] = useState(false);
  const [authError, setAuthError] = useState("");
  const [connectOpen, setConnectOpen] = useState(false);
  const [setupValuesOpen, setSetupValuesOpen] = useState(false);
  const [token, setToken] = useState("");
  const [tokenState, setTokenState] = useState<"idle" | "checking" | "valid" | "error">("idle");
  const [tokenError, setTokenError] = useState("");
  const [submissionOpen, setSubmissionOpen] = useState(false);
  const [submissionEmail, setSubmissionEmail] = useState("");
  const [submissionPassword, setSubmissionPassword] = useState("");
  const [submissionConsent, setSubmissionConsent] = useState(false);
  const [submissionBusy, setSubmissionBusy] = useState(false);
  const [submissionProgress, setSubmissionProgress] = useState<SubmissionProgress | null>(null);
  const [submissionError, setSubmissionError] = useState("");
  const [health, setHealth] = useState<Health>({ database: false, worker: false, submission: false, email: false, emailProduction: false });
  const [toast, setToast] = useState("");

  const loadAccount = useCallback(async () => {
    const response = await fetch("/api/auth/session", { cache: "no-store" });
    const payload = (await response.json()) as { user: User | null };
    setUser(payload.user);
    if (payload.user) {
      const jobsResponse = await fetch("/api/jobs", { cache: "no-store" });
      if (jobsResponse.ok) {
        const jobsPayload = (await jobsResponse.json()) as { jobs: JobRecord[] };
        setJobs(jobsPayload.jobs);
      }
    } else {
      setJobs([]);
    }
  }, []);

  const checkHealth = useCallback(async () => {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      const payload = (await response.json()) as { checks?: Health };
      if (payload.checks) setHealth(payload.checks);
    } catch {
      setHealth({ database: false, worker: false, submission: false, email: false, emailProduction: false });
    }
  }, []);

  const loadGallery = useCallback(async () => {
    try {
      const response = await fetch("/api/gallery", { cache: "no-store" });
      if (!response.ok) return;
      const payload = (await response.json()) as { contributions?: PublicContribution[] };
      const live = payload.contributions ?? [];
      setContributions([
        ...live.filter((item) => item.receiptUrl !== IMPORTED_CONTRIBUTION.receiptUrl),
        IMPORTED_CONTRIBUTION,
      ]);
    } finally {
      setGalleryLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const initialize = async () => {
      await Promise.resolve();
      await Promise.allSettled([loadAccount(), checkHealth(), loadGallery()]);
      if (!active) return;
      setLoading(false);
    };
    void initialize();
    return () => { active = false; };
  }, [checkHealth, loadAccount, loadGallery]);

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(""), 4200);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  const activeJobId = activeJob?.id;
  const activeJobState = activeJob?.state;
  const activeSubmissionState = activeJob?.submission?.state;

  useEffect(() => {
    if (!activeJobId || (!activeJobState || !["queued", "running", "uploading"].includes(activeJobState)) && activeSubmissionState !== "submitting") return;
    let cancelled = false;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${activeJobId}`, { cache: "no-store" });
        if (!response.ok) return;
        const payload = (await response.json()) as { job: JobRecord };
        if (cancelled) return;
        setActiveJob(payload.job);
        setJobs((current) => [payload.job, ...current.filter((job) => job.id !== payload.job.id)]);
      } catch {
        // Keep the last durable status and poll again.
      }
    };
    void poll();
    const interval = window.setInterval(poll, 3500);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [activeJobId, activeJobState, activeSubmissionState]);

  useEffect(() => {
    if (!submissionBusy || !submissionOpen || !activeJobId) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${activeJobId}/submit`, { cache: "no-store" });
        if (!response.ok) return;
        const payload = (await response.json()) as { progress: SubmissionProgress | null };
        if (!cancelled && payload.progress) setSubmissionProgress(payload.progress);
      } catch {
        // Keep the most recent stage while the submitter responds.
      }
    };
    void poll();
    const interval = window.setInterval(poll, 750);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [activeJobId, submissionBusy, submissionOpen]);

  const switchView = (next: View) => {
    setView(next);
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const openSignIn = () => {
    setAuthStage("email");
    setAuthEmail(user?.email ?? "");
    setAuthCode("");
    setAuthError("");
    setAuthOpen(true);
  };

  const requestCode = async () => {
    setAuthBusy(true);
    setAuthError("");
    try {
      const response = await fetch("/api/auth/request", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: authEmail }),
      });
      const payload = (await response.json()) as { error?: string };
      if (!response.ok) throw new Error(payload.error ?? "Could not send a code.");
      setAuthCode("");
      setAuthStage("code");
    } catch (error) {
      setAuthError(error instanceof Error ? error.message : "Could not send a code.");
    } finally {
      setAuthBusy(false);
    }
  };

  const verifyCode = async () => {
    setAuthBusy(true);
    setAuthError("");
    try {
      const response = await fetch("/api/auth/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: authEmail, code: authCode }),
      });
      const payload = (await response.json()) as { error?: string; user?: User };
      if (!response.ok || !payload.user) throw new Error(payload.error ?? "Could not sign in.");
      setUser(payload.user);
      setAuthOpen(false);
      setToast("Signed in.");
      await loadAccount();
    } catch (error) {
      setAuthError(error instanceof Error ? error.message : "Could not sign in.");
    } finally {
      setAuthBusy(false);
    }
  };

  const signOut = async () => {
    await fetch("/api/auth/session", { method: "DELETE" });
    setUser(null);
    setJobs([]);
    setActiveJob(null);
    setToast("Signed out.");
    switchView("observations");
  };

  const uploadObservation = (file: File) => {
    if (!file.name.toLowerCase().endsWith(".zip")) {
      setToast("Choose the ZIP file from NASA’s email.");
      return;
    }
    setUploadProgress(0);
    const request = new XMLHttpRequest();
    request.open("POST", "/api/jobs");
    request.setRequestHeader("Content-Type", "application/zip");
    request.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) setUploadProgress(Math.round((event.loaded / event.total) * 100));
    };
    request.onload = () => {
      setUploadProgress(null);
      let payload: { job?: JobRecord; error?: string } = {};
      try { payload = JSON.parse(request.responseText) as typeof payload; } catch { /* handled below */ }
      if (request.status < 200 || request.status >= 300 || !payload.job) {
        setToast(payload.error ?? "Upload failed.");
        return;
      }
      setActiveJob(payload.job);
      setJobs((current) => [payload.job!, ...current.filter((job) => job.id !== payload.job!.id)]);
    };
    request.onerror = () => {
      setUploadProgress(null);
      setToast("Upload failed. Check the local services and try again.");
    };
    request.send(file);
  };

  const beginNew = () => {
    setActiveJob(null);
    setCheckoutOpened(false);
    setUploadProgress(null);
    switchView("workbench");
  };

  const retryObservation = async (job: JobRecord) => {
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}/retry`, { method: "POST" });
      const payload = (await response.json()) as { job?: JobRecord; error?: string };
      if (!response.ok || !payload.job) throw new Error(payload.error ?? "Could not retry this observation.");
      setActiveJob(payload.job);
      setJobs((current) => current.map((item) => item.id === payload.job!.id ? payload.job! : item));
    } catch (error) {
      setToast(error instanceof Error ? error.message : "Could not retry this observation.");
    }
  };

  const openObservation = async (job: JobRecord) => {
    setActiveJob(job);
    switchView("workbench");
    try {
      const response = await fetch(`/api/jobs/${job.id}`, { cache: "no-store" });
      if (!response.ok) return;
      const payload = (await response.json()) as { job: JobRecord };
      setActiveJob(payload.job);
      setJobs((current) => [payload.job, ...current.filter((item) => item.id !== payload.job.id)]);
    } catch {
      // The durable record is still usable if the worker is temporarily unavailable.
    }
  };

  const openNasaCheckout = () => {
    const width = Math.min(560, window.screen.availWidth);
    const height = Math.min(780, window.screen.availHeight);
    const left = Math.max(0, window.screenX + (window.outerWidth - width) / 2);
    const top = Math.max(0, window.screenY + (window.outerHeight - height) / 2);
    const checkout = window.open(
      NASA_CHECKOUT_URL,
      "exoplanet-world-nasa-checkout",
      `popup=yes,width=${Math.round(width)},height=${Math.round(height)},left=${Math.round(left)},top=${Math.round(top)},resizable=yes,scrollbars=yes`,
    );
    if (!checkout) {
      setToast("Allow pop-ups for Exoplanet World, then try again.");
      return;
    }
    checkout.focus();
    setCheckoutOpened(true);
  };

  const startReadyJob = async (job: JobRecord) => {
    const response = await fetch(`/api/jobs/${job.id}/run`, { method: "POST" });
    const payload = (await response.json().catch(() => null)) as { job?: JobRecord; error?: string } | null;
    if (!response.ok || !payload?.job) {
      throw new Error(payload?.error ?? "Could not start EXOTIC.");
    }
    setActiveJob(payload.job);
    setJobs((current) => [payload.job!, ...current.filter((item) => item.id !== payload.job!.id)]);
    return payload.job;
  };

  const beginReduction = async (job: JobRecord) => {
    try {
      await startReadyJob(job);
    } catch (error) {
      setToast(error instanceof Error ? error.message : "Could not start EXOTIC.");
    }
  };

  const verifyAavso = async () => {
    if (!token.trim()) return;
    setTokenState("checking");
    setTokenError("");
    try {
      const response = await fetch("/api/aavso/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      const payload = (await response.json()) as { error?: string; observerCode?: string };
      if (!response.ok) throw new Error(payload.error ?? "AAVSO rejected that token.");
      setTokenState("valid");
      setToken("");
      await loadAccount();
      if (activeJob?.state === "ready") {
        try {
          await startReadyJob(activeJob);
        } catch {
          setToast("AAVSO connected. Start EXOTIC from this observation.");
        }
      }
      window.setTimeout(() => setConnectOpen(false), 500);
      if (activeJob?.state !== "ready") setToast(`AAVSO ${payload.observerCode ?? "account"} connected.`);
    } catch (error) {
      setTokenState("error");
      setTokenError(error instanceof Error ? error.message : "AAVSO could not be reached.");
    }
  };

  const equipment = useMemo(() => extractEquipment(user?.aavsoProfile), [user?.aavsoProfile]);

  const openSubmission = (job: JobRecord) => {
    const report = job.artifacts.find((artifact) => artifact.kind === "report");
    const images = job.artifacts.filter((artifact) => artifact.kind === "plot" || artifact.kind === "image").slice(0, 3);
    if (!report || !images.length) {
      setToast("EXOTIC did not produce a complete AAVSO package.");
      return;
    }
    if (!user?.observerCode) {
      setConnectOpen(true);
      setToast("Connect AAVSO before submitting.");
      return;
    }
    setSubmissionEmail(user.email);
    setSubmissionPassword("");
    setSubmissionConsent(false);
    setSubmissionError("");
    setSubmissionProgress(null);
    setSubmissionOpen(true);
  };

  const closeSubmission = () => {
    if (submissionBusy) return;
    setSubmissionOpen(false);
    setSubmissionPassword("");
    setSubmissionConsent(false);
    setSubmissionError("");
    setSubmissionProgress(null);
  };

  const submitJob = async () => {
    if (!activeJob) return;
    setSubmissionBusy(true);
    setSubmissionError("");
    setSubmissionProgress({ percent: 1, message: "Starting submission", active: true });
    try {
      const response = await fetch(`/api/jobs/${activeJob.id}/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          username: submissionEmail,
          password: submissionPassword,
          consent: submissionConsent,
        }),
      });
      const payload = (await response.json().catch(() => null)) as { job?: JobRecord; error?: string } | null;
      if (payload?.job) {
        setActiveJob(payload.job);
        setJobs((current) => [payload.job!, ...current.filter((item) => item.id !== payload.job!.id)]);
      }
      setSubmissionPassword("");
      if (!response.ok || !payload?.job) {
        const message = payload?.error ?? "AAVSO did not accept the submission.";
        if (payload?.job?.submission?.state === "uncertain") {
          setSubmissionOpen(false);
          setToast(message);
        } else {
          setSubmissionError(message);
        }
        return;
      }
      setSubmissionOpen(false);
      setSubmissionConsent(false);
      setToast(payload.job.submission?.message ?? "AAVSO accepted the submission.");
      await loadGallery();
    } catch (error) {
      setSubmissionPassword("");
      setSubmissionError(error instanceof Error ? error.message : "Could not reach AAVSO.");
    } finally {
      setSubmissionBusy(false);
    }
  };

  const clearUncertainSubmission = async (job: JobRecord) => {
    try {
      const response = await fetch(`/api/jobs/${job.id}/submit`, { method: "DELETE" });
      const payload = (await response.json().catch(() => null)) as { job?: JobRecord; error?: string } | null;
      if (!response.ok || !payload?.job) throw new Error(payload?.error ?? "Could not reset this attempt.");
      setActiveJob(payload.job);
      setJobs((current) => [payload.job!, ...current.filter((item) => item.id !== payload.job!.id)]);
      setToast("Ready to retry.");
    } catch (error) {
      setToast(error instanceof Error ? error.message : "Could not reset this attempt.");
    }
  };

  return (
    <div className="app-shell">
      <header className="site-header">
        <button className="mobile-trigger" onClick={() => setMobileNav(true)} aria-label="Open navigation"><Menu /></button>
        <button className="brand-button" onClick={() => switchView("observations")}><Wordmark /></button>
        <nav className="site-nav" aria-label="Main navigation">
          <NavItem active={view === "observations"} onClick={() => switchView("observations")}>Observations</NavItem>
          <NavItem active={view === "workbench"} onClick={beginNew}>New reduction</NavItem>
          <NavItem active={view === "gallery"} onClick={() => switchView("gallery")}>Gallery <sup>{contributions.length}</sup></NavItem>
          <NavItem active={view === "setup"} onClick={() => switchView("setup")}>Setup</NavItem>
        </nav>
        <div className="header-actions">
          <a className="icon-button" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer" aria-label="NASA Exoplanet Watch help"><CircleHelp /></a>
          <button className={user ? "account-button account-button--active" : "account-button"} onClick={user ? () => switchView("setup") : openSignIn}>
            {user ? <UserRound /> : <LogIn />}{user ? user.observerCode ?? "Account" : "Sign in"}
          </button>
          <button className="primary-button primary-button--compact header-new" onClick={beginNew}><span>New reduction</span><ArrowRight /></button>
        </div>
      </header>

      {mobileNav && (
        <div className="mobile-drawer">
          <div className="mobile-drawer__head"><Wordmark /><button onClick={() => setMobileNav(false)} aria-label="Close navigation"><X /></button></div>
          <nav>
            <button onClick={() => switchView("observations")}>Observations <span>01</span></button>
            <button onClick={beginNew}>New reduction <span>02</span></button>
            <button onClick={() => switchView("gallery")}>Gallery <span>03</span></button>
            <button onClick={() => switchView("setup")}>Setup <span>04</span></button>
          </nav>
          <button className="mobile-account" onClick={() => { setMobileNav(false); if (user) switchView("setup"); else openSignIn(); }}><LogIn />{user ? "Account" : "Sign in"}</button>
        </div>
      )}

      <main className="app-main">
        {view === "observations" && <ObservationsIndex loading={loading || galleryLoading} user={user} jobs={jobs} contributions={contributions} onNew={beginNew} onOpen={(job) => void openObservation(job)} />}
        {view === "workbench" && <Workbench user={user} job={activeJob} uploadProgress={uploadProgress} checkoutOpened={checkoutOpened} onCheckout={openNasaCheckout} onHaveData={() => setCheckoutOpened(true)} onSignIn={openSignIn} onUpload={uploadObservation} onRetry={(job) => void retryObservation(job)} onReset={beginNew} onConnect={() => { setSetupValuesOpen(Boolean(activeJob?.telescope)); setConnectOpen(true); }} onStart={(job) => void beginReduction(job)} onSubmit={openSubmission} onClearSubmission={(job) => void clearUncertainSubmission(job)} />}
        {view === "gallery" && <Gallery contributions={contributions} loading={galleryLoading} />}
        {view === "setup" && <Setup user={user} health={health} equipment={equipment} onConnect={() => { setSetupValuesOpen(false); setConnectOpen(true); }} onSignIn={openSignIn} onSignOut={signOut} onRefresh={checkHealth} />}
      </main>

      {authOpen && (
        <Modal onClose={() => setAuthOpen(false)}>
          <span className="micro-label">EXOPLANET WORLD / ACCOUNT</span>
          <h2>{authStage === "email" ? "Sign in" : "Check your email"}</h2>
          {authStage === "email" ? (
            <>
              <p>Use the email address you enter in NASA Exoplanet Watch.</p>
              <label className="field-label" htmlFor="account-email">Email address</label>
              <div className="token-field"><input id="account-email" type="email" value={authEmail} onChange={(event) => setAuthEmail(event.target.value)} autoComplete="email" placeholder="you@example.com" onKeyDown={(event) => { if (event.key === "Enter") void requestCode(); }} /><Mail /></div>
            </>
          ) : (
            <>
              <p>We sent a six-digit code to <strong>{authEmail}</strong>. Check spam if it does not arrive.</p>
              <label className="field-label" htmlFor="account-code">Sign-in code</label>
              <div className="token-field"><input id="account-code" inputMode="numeric" value={authCode} onChange={(event) => setAuthCode(event.target.value.replace(/\D/g, "").slice(0, 6))} autoComplete="one-time-code" placeholder="000000" onKeyDown={(event) => { if (event.key === "Enter") void verifyCode(); }} /><ShieldCheck /></div>
              <button className="inline-action" disabled={authBusy} onClick={() => void requestCode()}>Send a new code</button>
            </>
          )}
          {authError && <p className="field-note field-note--error">{authError}</p>}
          <div className="modal-actions">
            <button className="secondary-button" onClick={() => authStage === "code" ? setAuthStage("email") : setAuthOpen(false)}>{authStage === "code" ? "Back" : "Cancel"}</button>
            <button className="primary-button" disabled={authBusy || (authStage === "email" ? !authEmail.trim() : authCode.length !== 6)} onClick={() => void (authStage === "email" ? requestCode() : verifyCode())}>{authBusy ? <LoaderCircle className="spin" /> : <ArrowRight />}{authStage === "email" ? "Send code" : "Continue"}</button>
          </div>
        </Modal>
      )}

      {connectOpen && (
        <Modal wide onClose={() => setConnectOpen(false)}>
          <span className="micro-label">AAVSO / CONNECTION</span>
          <h2>Connect AAVSO</h2>
          <ol className="aavso-steps">
            <li><span>1</span><div><strong>Get an observer code</strong><small>In AAVSO Settings, find Observer Settings → Observer Code.</small><a href="https://apps.aavso.org/v2/accounts/settings/" target="_blank" rel="noreferrer">Open AAVSO settings <ArrowUpRight /></a></div></li>
            <li><span>2</span><div><strong>Add the observing setup</strong><small>Create the Site and Equipment entries with the values below.</small><div className="aavso-step-links"><a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Sites <ArrowUpRight /></a><a href="https://apps.aavso.org/v2/accounts/settings/equipment/" target="_blank" rel="noreferrer">Equipment <ArrowUpRight /></a></div><button className="aavso-step-action" onClick={() => setSetupValuesOpen((current) => !current)}>{setupValuesOpen ? "Hide setup values" : "Show setup values"}</button></div></li>
            <li><span>3</span><div><strong>Copy the API token</strong><small>Open the authenticated token page and copy the value next to “token”.</small><a href="https://apps.aavso.org/v2/api/token/" target="_blank" rel="noreferrer">Open AAVSO token page <ArrowUpRight /></a></div></li>
          </ol>
          {setupValuesOpen && <AavsoSetupValues suggested={observatoryPresetFor(activeJob?.telescope)} locked={view === "workbench" && Boolean(activeJob?.telescope)} telescope={activeJob?.telescope} />}
          <label className="field-label" htmlFor="token">API token</label>
          <div className="token-field"><input id="token" type="password" value={token} onChange={(event) => { setToken(event.target.value); setTokenState("idle"); }} autoComplete="off" placeholder="Paste API token" /><ShieldCheck /></div>
          {tokenError && <p className="field-note field-note--error">{tokenError}</p>}
          {tokenState === "valid" && <p className="field-note field-note--success"><Check /> Verified.</p>}
          <div className="modal-actions"><button className="secondary-button" onClick={() => setConnectOpen(false)}>Cancel</button><button className="primary-button" disabled={!token.trim() || tokenState === "checking"} onClick={() => void verifyAavso()}>{tokenState === "checking" ? <LoaderCircle className="spin" /> : <Zap />} Verify</button></div>
        </Modal>
      )}

      {submissionOpen && activeJob && (
        <Modal onClose={closeSubmission}>
          <span className="micro-label">AAVSO / SUBMISSION</span>
          <h2>Submit {activeJob.target ?? "observation"}</h2>
          <label className="field-label" htmlFor="aavso-email">AAVSO email</label>
          <div className="token-field"><input id="aavso-email" type="email" value={submissionEmail} onChange={(event) => setSubmissionEmail(event.target.value)} autoComplete="username" disabled={submissionBusy} /><Mail /></div>
          <label className="field-label" htmlFor="aavso-password">AAVSO password</label>
          <div className="token-field"><input id="aavso-password" type="password" value={submissionPassword} onChange={(event) => setSubmissionPassword(event.target.value)} autoComplete="current-password" disabled={submissionBusy} /><LockKeyhole /></div>
          <label className="submission-consent"><input type="checkbox" checked={submissionConsent} onChange={(event) => setSubmissionConsent(event.target.checked)} disabled={submissionBusy} /><span>I accept the <a href="https://aavso.org/gdpr" target="_blank" rel="noreferrer">AAVSO data-sharing terms</a>.</span></label>
          {submissionBusy && submissionProgress && <div className="submission-progress" aria-live="polite"><div><span>{submissionProgress.message}</span><strong>{Math.round(submissionProgress.percent)}%</strong></div><span className="submission-progress__track" role="progressbar" aria-label={submissionProgress.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(submissionProgress.percent)}><i style={{ width: `${Math.max(1, Math.min(100, submissionProgress.percent))}%` }} /></span></div>}
          {submissionError && <p className="field-note field-note--error">{submissionError}</p>}
          <div className="modal-actions"><button className="secondary-button" disabled={submissionBusy} onClick={closeSubmission}>Cancel</button><button className="primary-button" disabled={submissionBusy || !submissionEmail.trim() || !submissionPassword || !submissionConsent} onClick={() => void submitJob()}>{submissionBusy ? <LoaderCircle className="spin" /> : <Send />}{submissionBusy ? "Submitting" : "Submit"}</button></div>
        </Modal>
      )}

      {toast && <div className="toast"><i />{toast}</div>}
    </div>
  );
}

function NavItem({ children, active, onClick }: { children: React.ReactNode; active: boolean; onClick: () => void }) {
  return <button className={active ? "nav-item nav-item--active" : "nav-item"} onClick={onClick}>{children}</button>;
}

function ObservationsIndex({ loading, user, jobs, contributions, onNew, onOpen }: { loading: boolean; user: User | null; jobs: JobRecord[]; contributions: PublicContribution[]; onNew: () => void; onOpen: (job: JobRecord) => void }) {
  const [section, setSection] = useState<"archive" | "activity">("archive");
  return (
    <div className="product-page page-enter">
      <header className="page-head"><h1>Observations</h1><button className="primary-button" onClick={onNew}>New reduction <ArrowRight /></button></header>
      {user && <div className="record-tabs" role="tablist" aria-label="Observation record type"><button className={section === "archive" ? "active" : ""} onClick={() => setSection("archive")}>Submitted</button><button className={section === "activity" ? "active" : ""} onClick={() => setSection("activity")}>Your reductions</button></div>}
      {loading ? <section className="records-empty"><span><LoaderCircle className="spin" /></span><strong>Loading observations</strong></section> : section === "activity" && user ? (
        !jobs.length ? <section className="records-empty"><span><FolderOpen /></span><div><strong>No reductions yet</strong></div><button className="secondary-button" onClick={onNew}>Start a reduction <ArrowRight /></button></section> :
          <section className="observation-list">
            {jobs.map((job) => <button key={job.id} className="observation-row" onClick={() => onOpen(job)}><span className={`job-state job-state--${job.state}`}>{job.state}</span><div><strong>{job.target ?? job.sourceName}</strong><small>{job.telescope ?? "Waiting for FITS inspection"}</small></div><span>{job.frameCount ? `${job.frameCount} frames` : `${job.progress}%`}</span><time>{new Date(job.createdAt).toLocaleDateString()}</time><ArrowRight /></button>)}
          </section>
      ) : !contributions.length ? (
        <section className="records-empty"><span><Telescope /></span><div><strong>No submitted observations yet</strong></div></section>
      ) : (
        <section className="observation-list">
          {contributions.map((contribution) => <a key={contribution.id} className="observation-row observation-row--public" href={contribution.receiptUrl} target="_blank" rel="noreferrer"><span className="job-state job-state--succeeded">submitted</span><div><strong>{contribution.target}</strong><small>{contribution.telescope ?? "Telescope not listed"} · {contribution.observerCode}</small></div><span>{contribution.frameCount ? `${contribution.frameCount} frames` : "AAVSO"}</span><time>{formatPublicDate(contribution.observedAt)}</time><ArrowUpRight /></a>)}
        </section>
      )}
    </div>
  );
}

function Workbench({ user, job, uploadProgress, checkoutOpened, onCheckout, onHaveData, onSignIn, onUpload, onRetry, onReset, onConnect, onStart, onSubmit, onClearSubmission }: { user: User | null; job: JobRecord | null; uploadProgress: number | null; checkoutOpened: boolean; onCheckout: () => void; onHaveData: () => void; onSignIn: () => void; onUpload: (file: File) => void; onRetry: (job: JobRecord) => void; onReset: () => void; onConnect: () => void; onStart: (job: JobRecord) => void; onSubmit: (job: JobRecord) => void; onClearSubmission: (job: JobRecord) => void }) {
  const step = !user
    ? 1
    : !job
      ? (checkoutOpened ? 3 : 2)
      : job.state === "succeeded" || job.state === "failed"
        ? 6
        : job.state === "ready"
          ? 4
          : user.observerCode
            ? 5
            : 3;
  return (
    <div className="product-page task-page page-enter">
      <header className="task-head"><h1>New reduction</h1><span>Step {step} of 6</span></header>
      <div className="task-progress" aria-label={`Step ${step} of 6`}><i style={{ width: `${(step / 6) * 100}%` }} /></div>
      {step === 1 && <section className="single-task"><span className="single-task__icon"><UserRound /></span><span className="micro-label">ACCOUNT</span><h2>Sign in with your NASA request email</h2><button className="primary-button single-task__action" onClick={onSignIn}><LogIn /> Sign in</button></section>}
      {step === 2 && <RequestStep email={user?.email ?? ""} onCheckout={onCheckout} onHaveData={onHaveData} />}
      {step === 3 && (job ? <InspectStep job={job} /> : <UploadStep progress={uploadProgress} onUpload={onUpload} onCheckout={onCheckout} />)}
      {step === 4 && job && <DataReadyStep job={job} connected={Boolean(user?.observerCode)} onConnect={onConnect} onStart={() => onStart(job)} />}
      {step === 5 && job && <RunStep job={job} />}
      {step === 6 && job?.state === "failed" && <FailureStep job={job} onRetry={() => onRetry(job)} onReset={onReset} />}
      {step === 6 && job?.state === "succeeded" && <ResultStep job={job} observerCode={user?.observerCode ?? null} connected={Boolean(user?.observerCode)} onConnect={onConnect} onSubmit={() => void onSubmit(job)} onClearSubmission={() => void onClearSubmission(job)} onReset={onReset} />}
    </div>
  );
}

function AavsoSetupValues({ suggested, locked, telescope }: { suggested: keyof typeof OBSERVATORY_PRESETS; locked: boolean; telescope?: string | null }) {
  const [selected, setSelected] = useState<keyof typeof OBSERVATORY_PRESETS>(suggested);
  const [copied, setCopied] = useState("");
  const preset = OBSERVATORY_PRESETS[selected];
  const microTelescope = selected === "micro" && telescope && !/unknown|microobservatory/i.test(telescope) ? telescope.trim() : "";
  const equipment = microTelescope ? preset.equipment.map((field) => {
    if (field.label === "Equipment name") return { ...field, value: `MicroObservatory (${microTelescope})` };
    if (field.label === "Comments") return { ...field, value: `NASA Exoplanet Watch / MicroObservatory ${microTelescope}; detector 650 x 500 pixels; 13.8 x 13.8 microns; CV filter.` };
    return field;
  }) : preset.equipment;

  useEffect(() => {
    if (!copied) return;
    const timeout = window.setTimeout(() => setCopied(""), 1600);
    return () => window.clearTimeout(timeout);
  }, [copied]);

  const copyValue = async (group: string, field: SetupField) => {
    try {
      await window.navigator.clipboard.writeText(field.value);
    } catch {
      const fallback = document.createElement("textarea");
      fallback.value = field.value;
      fallback.style.position = "fixed";
      fallback.style.opacity = "0";
      document.body.appendChild(fallback);
      fallback.select();
      document.execCommand("copy");
      fallback.remove();
    }
    setCopied(`${group}:${field.label}`);
  };

  const fields = (group: "site" | "equipment", rows: SetupField[]) => (
    <section className="aavso-value-group" aria-labelledby={`aavso-${group}-heading`}>
      <h3 id={`aavso-${group}-heading`}>{group}</h3>
      <div>
        {rows.map((field) => {
          const key = `${group}:${field.label}`;
          const isCopied = copied === key;
          return (
            <button key={field.label} className="aavso-value-row" onClick={() => void copyValue(group, field)} aria-label={`Copy ${field.label}: ${field.value}`}>
              <span><small>{field.label}</small><strong>{field.value}</strong></span>
              <span className={isCopied ? "aavso-copy aavso-copy--done" : "aavso-copy"}>{isCopied ? <Check /> : <Copy />}{isCopied ? "Copied" : "Copy"}</span>
            </button>
          );
        })}
      </div>
    </section>
  );

  return (
    <div className="aavso-values">
      {!locked && <div className="aavso-source" role="group" aria-label="Observatory that produced the data">
        {(Object.keys(OBSERVATORY_PRESETS) as Array<keyof typeof OBSERVATORY_PRESETS>).map((key) => (
          <button key={key} className={selected === key ? "active" : ""} aria-pressed={selected === key} onClick={() => { setSelected(key); setCopied(""); }}>{OBSERVATORY_PRESETS[key].shortLabel}</button>
        ))}
      </div>}
      <p className={locked ? "aavso-source-name aavso-source-name--locked" : "aavso-source-name"}>{preset.label}</p>
      <div className="aavso-value-columns">
        {fields("site", preset.site)}
        {fields("equipment", equipment)}
      </div>
    </div>
  );
}

function RequestStep({ email, onCheckout, onHaveData }: { email: string; onCheckout: () => void; onHaveData: () => void }) {
  return <section className="single-task"><span className="single-task__icon"><Telescope /></span><span className="micro-label">NASA EXOPLANET WATCH</span><h2>Request your NASA dataset</h2><div className="task-email"><Mail /><div><small>Use this email at checkout</small><strong>{email}</strong></div></div><button className="primary-button single-task__action" onClick={onCheckout}><Telescope /> Request data from NASA <ArrowUpRight /></button><small className="single-task__note">NASA verification opens in a small window. Exoplanet World stays open.</small><button className="text-button task-skip" onClick={onHaveData}>I already have the ZIP</button></section>;
}

function UploadStep({ progress, onUpload, onCheckout }: { progress: number | null; onUpload: (file: File) => void; onCheckout: () => void }) {
  const [dragging, setDragging] = useState(false);
  const handle = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (file) onUpload(file);
  };
  const holdDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    event.stopPropagation();
    if (event.dataTransfer.types.includes("Files")) setDragging(true);
  };
  const leaveDrop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    event.stopPropagation();
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
  };
  const drop = (event: DragEvent<HTMLLabelElement>) => {
    event.preventDefault();
    event.stopPropagation();
    setDragging(false);
    const file = event.dataTransfer.files?.[0];
    if (file) onUpload(file);
  };
  return <section className="single-task single-task--upload"><span className="micro-label">NASA EMAIL</span><h2>{progress === null ? "Add the ZIP from NASA’s email" : "Uploading observation"}</h2>{progress === null ? <><p>NASA sends the assigned dataset after checkout, usually within a few minutes. Check spam if it is missing.</p><label className={dragging ? "task-drop task-drop--active" : "task-drop"} onDragEnter={holdDrop} onDragOver={holdDrop} onDragLeave={leaveDrop} onDrop={drop}><input type="file" accept=".zip,application/zip" onChange={handle} /><span><CloudUpload /></span><strong>{dragging ? "Release to upload" : "Drop NASA’s ZIP here"}</strong><small>or click to choose it</small></label><button className="text-button task-skip" onClick={onCheckout}>Reopen NASA checkout <ArrowUpRight /></button></> : <div className="upload-meter"><strong>{progress}%</strong><span><i style={{ width: `${progress}%` }} /></span><small>Keep this page open until the upload finishes.</small></div>}</section>;
}

function InspectStep({ job }: { job: JobRecord }) {
  return <section className="single-task single-task--run"><span className="single-task__icon"><LoaderCircle className="spin" /></span><span className="micro-label">NASA ZIP</span><h2>{job.message}</h2><p>{job.sourceName}</p><div className="run-meter"><i style={{ width: `${Math.max(job.progress, 3)}%` }} /></div><small className="single-task__note">Reading the FITS headers to identify the assigned observation.</small></section>;
}

function DataReadyStep({ job, connected, onConnect, onStart }: { job: JobRecord; connected: boolean; onConnect: () => void; onStart: () => void }) {
  const preset = OBSERVATORY_PRESETS[observatoryPresetFor(job.telescope)];
  return <section className="single-task"><span className="single-task__icon"><Check /></span><span className="micro-label">DATA IDENTIFIED</span><h2>{job.target ?? job.sourceName}</h2><dl className="task-facts"><div><dt>Telescope</dt><dd>{job.telescope ?? "Unknown"}</dd></div><div><dt>Observed</dt><dd>{job.observedAt ?? "—"}</dd></div><div><dt>Science frames</dt><dd>{job.frameCount ?? "—"}</dd></div><div><dt>AAVSO setup</dt><dd>{preset.shortLabel}</dd></div></dl><button className="primary-button single-task__action" onClick={connected ? onStart : onConnect}>{connected ? <FlaskConical /> : <Radio />}{connected ? "Start EXOTIC" : "Set up AAVSO for this telescope"}<ArrowRight /></button></section>;
}

function RunStep({ job }: { job: JobRecord }) {
  const logRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job.logTail]);
  return <section className="single-task single-task--run"><span className="single-task__icon"><LoaderCircle className="spin" /></span><span className="micro-label">EXOTIC 4.3.1</span><h2>{job.message}</h2><p>{job.target ? `${job.target} · ${job.telescope ?? "Unknown telescope"} · ${job.frameCount ?? "—"} frames` : job.sourceName}</p><div className="run-meter"><i style={{ width: `${Math.max(job.progress, 3)}%` }} /></div><div className="run-log" aria-label="Live EXOTIC output"><div className="run-log__head"><span>EXOTIC OUTPUT</span><span><i /> {job.progress}% · LIVE</span></div><pre ref={logRef}>{job.logTail || "Waiting for EXOTIC output…"}</pre></div><small className="single-task__note">The reduction continues on the worker if you leave this page.</small></section>;
}

function FailureStep({ job, onRetry, onReset }: { job: JobRecord; onRetry: () => void; onReset: () => void }) {
  return <section className="single-task single-task--failure"><span className="single-task__icon"><X /></span><span className="micro-label">REDUCTION STOPPED</span><h2>{job.message}</h2><p>{job.error ?? "EXOTIC could not finish this observation."}</p><button className="primary-button single-task__action" onClick={onRetry}><RefreshCw /> Retry this ZIP</button><button className="text-button" onClick={onReset}>Use another ZIP</button></section>;
}

function ResultStep({ job, observerCode, connected, onConnect, onSubmit, onClearSubmission, onReset }: { job: JobRecord; observerCode: string | null; connected: boolean; onConnect: () => void; onSubmit: () => void; onClearSubmission: () => void; onReset: () => void }) {
  const plot = job.artifacts.find((artifact) => artifact.kind === "plot");
  const submission = job.artifacts.find((artifact) => artifact.kind === "package");
  const quality = job.quality;
  const aavso = job.submission;
  const submitted = aavso?.state === "submitted";
  const needsReview = aavso?.state === "uncertain";
  const inProgress = aavso?.state === "submitting";
  const submitLabel = submitted ? "Submitted to AAVSO" : inProgress ? "Submitting" : connected ? "Submit with AAVSO" : "Connect AAVSO";
  const searchUrl = aavsoSearchUrl(job, observerCode);
  return <section className="result-workspace"><div className="result-plot">{plot ? <img src={artifactUrl(job.id, plot)} alt={`EXOTIC light curve for ${job.target ?? "observation"}`} /> : <div className="plot-missing"><FileArchive /> Plot unavailable</div>}</div><div className="result-summary"><span className="micro-label">REDUCTION COMPLETE</span><h2>{job.target ?? job.sourceName}</h2><div className="quality-verdict"><ShieldCheck /><span><strong>Automated checks passed</strong>{quality?.residualScatterPercent !== null && quality?.residualScatterPercent !== undefined ? <small>{quality.residualScatterPercent.toFixed(2)}% residual scatter · limit {quality.residualScatterLimitPercent.toFixed(0)}%</small> : <small>EXOTIC produced a complete submission package</small>}</span></div><dl>{quality?.transitDepthPercent !== null && quality?.transitDepthPercent !== undefined && <div><dt>Transit depth</dt><dd>{quality.transitDepthPercent.toFixed(2)} ± {quality.transitDepthUncertaintyPercent?.toFixed(2) ?? "—"}%</dd></div>}{quality?.radiusRatio !== null && quality?.radiusRatio !== undefined && <div><dt>Radius ratio</dt><dd>{quality.radiusRatio.toFixed(3)} ± {quality.radiusRatioUncertainty?.toFixed(3) ?? "—"}</dd></div>}{quality?.comparisonStar && <div><dt>Comparison star</dt><dd>{quality.comparisonStar}</dd></div>}<div><dt>Telescope</dt><dd>{job.telescope ?? "—"}</dd></div><div><dt>Observed</dt><dd>{job.observedAt ?? "—"}</dd></div><div><dt>Science frames</dt><dd>{job.frameCount ?? "—"}</dd></div></dl>{submission && <a className="secondary-button result-download" href={artifactUrl(job.id, submission)}><Download /> Download package</a>}{aavso && aavso.state !== "failed" && (aavso.state !== "submitting" || inProgress) && <p className={needsReview ? "submission-state submission-state--warning" : "submission-state"}>{aavso.message}</p>}{needsReview ? <><a className="primary-button result-submit" href={searchUrl} target="_blank" rel="noreferrer"><ArrowUpRight /> Check AAVSO</a><button className="text-button submission-record" onClick={onClearSubmission}>No record found — retry</button></> : <button className="primary-button result-submit" disabled={submitted || inProgress} onClick={connected ? onSubmit : onConnect}>{submitted ? <Check /> : inProgress ? <LoaderCircle className="spin" /> : connected ? <Send /> : <Radio />}{submitLabel}</button>}{submitted && aavso.receiptUrl && <a className="text-button submission-record" href={aavso.receiptUrl} target="_blank" rel="noreferrer">View AAVSO record <ArrowUpRight /></a>}<button className="text-button" onClick={onReset}>Start another reduction</button></div><ArtifactList job={job} /></section>;
}

function ArtifactList({ job }: { job: JobRecord }) {
  const visible = job.artifacts.filter((artifact) => ["plot", "report", "image", "package"].includes(artifact.kind));
  return <div className="artifact-strip">{visible.map((artifact) => <a key={artifact.path} href={artifactUrl(job.id, artifact)} target={artifact.kind === "package" ? undefined : "_blank"} rel="noreferrer"><FileArchive /><span><strong>{artifact.name}</strong><small>{formatBytes(artifact.size)}</small></span><Download /></a>)}</div>;
}

function Gallery({ contributions, loading }: { contributions: PublicContribution[]; loading: boolean }) {
  return <div className="product-page page-enter"><header className="page-head"><h1>Light curve gallery</h1></header>{loading && contributions.length === 0 ? <section className="records-empty"><span><LoaderCircle className="spin" /></span><strong>Loading light curves</strong></section> : <section className="gallery-grid">{contributions.map((contribution) => <ContributionCard key={contribution.id} contribution={contribution} />)}</section>}</div>;
}

function ContributionCard({ contribution }: { contribution: PublicContribution }) {
  const isImported = contribution.source === "imported";
  return <article className="gallery-card"><a className="gallery-card__plot" href={contribution.receiptUrl} target="_blank" rel="noreferrer" aria-label={`Open ${contribution.recordLabel} for ${contribution.target}`}>{isImported ? <Image src={contribution.plotUrl} alt={`EXOTIC fitted light curve for ${contribution.target}`} width={609} height={429} /> : <img src={contribution.plotUrl} alt={`EXOTIC fitted light curve for ${contribution.target}`} />}</a><div className="gallery-card__body"><div className="gallery-card__top"><div><span className="micro-label">{contribution.recordLabel}</span><h2>{contribution.target}</h2><p>{contribution.telescope ?? "Telescope not listed"}</p></div></div><dl className="gallery-facts"><div><dt>Observer</dt><dd>{contribution.observerCode}</dd></div><div><dt>{contribution.secondaryObserverCode ? "Secondary" : "Frames"}</dt><dd>{contribution.secondaryObserverCode ?? contribution.frameCount ?? "—"}</dd></div><div><dt>Observed</dt><dd>{formatPublicDate(contribution.observedAt)}</dd></div><div><dt>{isImported ? "Series" : "Submitted"}</dt><dd>{isImported ? `${contribution.frameCount ?? "—"} · 4.42 hr` : formatPublicDate(contribution.submittedAt)}</dd></div></dl><div className="gallery-card__status"><span>{isImported ? "Imported from AAVSO" : "Submitted via Exoplanet World"}</span></div><div className="gallery-card__links"><a href={contribution.receiptUrl} target="_blank" rel="noreferrer">{contribution.directRecord ? "View record" : "Find in AAVSO"} <ArrowUpRight /></a>{contribution.sourceUrl && <a href={contribution.sourceUrl} target="_blank" rel="noreferrer">Download source <ArrowUpRight /></a>}</div></div></article>;
}

function Setup({ user, health, equipment, onConnect, onSignIn, onSignOut, onRefresh }: { user: User | null; health: Health; equipment: EquipmentChoice[]; onConnect: () => void; onSignIn: () => void; onSignOut: () => void; onRefresh: () => void }) {
  const equipmentStatus = equipment.length === 1 ? equipment[0].label : equipment.length ? `${equipment.length} equipment packages` : "No equipment found";
  const aavsoReady = Boolean(user?.observerCode && health.submission);
  return <div className="product-page page-enter"><header className="page-head"><h1>Setup</h1><button className="icon-button" onClick={onRefresh} aria-label="Refresh service status"><RefreshCw /></button></header><section className="settings-list"><div><span className="settings-icon"><UserRound /></span><div><strong>Exoplanet World account</strong><small>{user?.email ?? "Not signed in"}</small></div><span className={user ? "status-dot status-dot--on" : "status-dot"}>{user ? "Ready" : "Required"}</span><button className="secondary-button" onClick={user ? onSignOut : onSignIn}>{user ? <><LogOut /> Sign out</> : "Sign in"}</button></div><div><span className="settings-icon"><Mail /></span><div><strong>Email sign-in</strong><small>{health.emailProduction ? "Verification codes can be sent to any user" : health.email ? "Resend test sender only delivers to its account owner" : "Email provider is not configured"}</small></div><span className={health.emailProduction ? "status-dot status-dot--on" : "status-dot"}>{health.emailProduction ? "Ready" : health.email ? "Testing" : "Required"}</span></div><div><span className="settings-icon"><Radio /></span><div><strong>AAVSO</strong><small>{user?.observerCode ? `${user.observerCode} · ${equipmentStatus}` : "Observer code not connected"}</small></div><span className={aavsoReady ? "status-dot status-dot--on" : "status-dot"}>{aavsoReady ? "Ready" : user?.observerCode ? "Offline" : "Not connected"}</span><button className="secondary-button" disabled={!user} onClick={onConnect}>{user?.observerCode ? "Verify again" : "Connect"}</button></div><div><span className="settings-icon"><FlaskConical /></span><div><strong>EXOTIC worker</strong><small>{health.worker ? "Ready for reductions" : "Start Docker services"}</small></div><span className={health.worker ? "status-dot status-dot--on" : "status-dot"}>{health.worker ? "Online" : "Offline"}</span></div><div><span className="settings-icon"><ShieldCheck /></span><div><strong>Database</strong><small>Accounts and observations</small></div><span className={health.database ? "status-dot status-dot--on" : "status-dot"}>{health.database ? "Online" : "Offline"}</span></div></section></div>;
}

function Modal({ children, onClose, wide = false }: { children: React.ReactNode; onClose: () => void; wide?: boolean }) {
  return <div className="modal-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}><section className={wide ? "modal modal--wide" : "modal"} role="dialog" aria-modal="true"><button className="modal-close" onClick={onClose} aria-label="Close"><X /></button>{children}</section></div>;
}

function artifactUrl(jobId: string, artifact: Artifact) {
  return `/api/jobs/${encodeURIComponent(jobId)}/artifacts/${artifact.path.split("/").map(encodeURIComponent).join("/")}`;
}

function formatPublicDate(value: string | null) {
  if (!value) return "—";
  const date = new Date(value.length === 10 ? `${value}T00:00:00Z` : value);
  return Number.isNaN(date.getTime())
    ? value.slice(0, 10)
    : date.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" });
}

function aavsoSearchUrl(job: JobRecord, observerCode: string | null) {
  const params = new URLSearchParams({ search: "true" });
  if (observerCode) params.set("obscode", observerCode);
  if (job.target) params.set("exoplanet_name", job.target);
  const observed = job.observedAt?.slice(0, 10);
  if (observed && /^\d{4}-\d{2}-\d{2}$/.test(observed)) {
    params.set("start_date", observed);
    const end = new Date(`${observed}T00:00:00Z`);
    end.setUTCDate(end.getUTCDate() + 1);
    params.set("end_date", end.toISOString().slice(0, 10));
  }
  return `https://apps.aavso.org/exosite/?${params.toString()}`;
}

function extractEquipment(profile: unknown): EquipmentChoice[] {
  if (!profile || typeof profile !== "object") return [];
  const root = (profile as { equipment?: unknown }).equipment;
  const choices = new Map<string, EquipmentChoice>();
  const visit = (value: unknown, depth = 0) => {
    if (!value || depth > 5) return;
    if (Array.isArray(value)) { value.forEach((item) => visit(item, depth + 1)); return; }
    if (typeof value !== "object") return;
    const item = value as Record<string, unknown>;
    const rawId = item.id ?? item.pk ?? item.equipment_id ?? item.equipmentId;
    const id = typeof rawId === "number" || typeof rawId === "string" ? String(rawId) : "";
    const rawLabel = item.name ?? item.equipment_name ?? item.label ?? item.title ?? item.description;
    const label = typeof rawLabel === "string" ? rawLabel : id ? `Equipment ${id}` : "";
    const siteObject = item.site && typeof item.site === "object" ? item.site as Record<string, unknown> : null;
    const rawSite = item.site_id ?? item.siteId ?? siteObject?.id ?? siteObject?.pk;
    const foundSite = typeof rawSite === "number" || typeof rawSite === "string" ? String(rawSite) : null;
    if (id && label && ("equipment" in item || "equipment_id" in item || "equipment_name" in item || "telescope" in item || "camera" in item || /equipment/i.test(label) || foundSite)) {
      choices.set(id, { id, label, siteId: foundSite });
    }
    Object.values(item).forEach((nested) => visit(nested, depth + 1));
  };
  visit(root);
  return [...choices.values()];
}

function observatoryPresetFor(telescope: string | null | undefined): keyof typeof OBSERVATORY_PRESETS {
  return /table mountain|luke/i.test(telescope ?? "") ? "table" : "micro";
}

function formatBytes(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
