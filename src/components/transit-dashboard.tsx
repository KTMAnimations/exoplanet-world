"use client";

/* eslint-disable @next/next/no-img-element */

import { clearObservationDrafts, loadOpenObservation, saveOpenObservation } from "@/lib/observation-review-draft";
import { apiErrorMessage, readApiPayload, readApiResponse } from "@/lib/api-response";
import { AstrometryAccountSettings } from "@/components/astrometry-account-settings";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  CircleHelp,
  CloudUpload,
  Download,
  FileArchive,
  FlaskConical,
  LoaderCircle,
  LogIn,
  LogOut,
  Menu,
  Radio,
  RefreshCw,
  Send,
  ShieldCheck,
  Square,
  Telescope,
  Trash2,
  UserRound,
  X,
} from "lucide-react";
import { ChangeEvent, DragEvent, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { publicGraphs, type PublicContribution } from "@/lib/gallery";
import type { Artifact, JobRecord } from "@/lib/jobs";
import { BrandLogo } from "@/components/brand-logo";
import { AavsoVerification } from "@/components/aavso-verification";
import { AavsoConnection } from "@/components/aavso-connection";
import { ObservationSelection } from "@/components/observation-selection";
import { ReportRefit } from "@/components/report-refit";
import { TransitVisualizer } from "@/components/transit-visualizer";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";

type View = "observations" | "workbench" | "gallery" | "setup";
type User = {
  id: string;
  email: string;
  observerCode: string | null;
  aavsoProfile: unknown;
};
type Health = { database: boolean; worker: boolean; submission: boolean; email: boolean; emailProduction: boolean };
type EquipmentChoice = { id: string; label: string; siteId: string | null };
type SubmissionProgress = { percent: number; message: string; active: boolean; interaction_required?: boolean };

const NASA_CHECKOUT_URL = "https://epw.ipac.caltech.edu/checkout/";

function Wordmark() {
  return <BrandLogo />;
}

export function TransitDashboard() {
  const [view, setView] = useState<View>("observations");
  const [mobileNav, setMobileNav] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [contributions, setContributions] = useState<PublicContribution[]>([]);
  const [galleryError, setGalleryError] = useState("");
  const [galleryLoading, setGalleryLoading] = useState(true);
  const [activeJob, setActiveJob] = useState<JobRecord | null>(null);
  const [loading, setLoading] = useState(true);
  const [checkoutOpened, setCheckoutOpened] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [jobAction, setJobAction] = useState<"starting" | "removing" | "cancelling" | null>(null);
  const jobActionBusy = jobAction !== null;
  const mutatingJob = useRef<string | null>(null);
  const [deleteCandidate, setDeleteCandidate] = useState<JobRecord | null>(null);
  const [authOpen, setAuthOpen] = useState(false);

  const [connectOpen, setConnectOpen] = useState(false);
  const [submissionOpen, setSubmissionOpen] = useState(false);
  const [submissionConsent, setSubmissionConsent] = useState(false);
  const [submissionBusy, setSubmissionBusy] = useState(false);
  const [reloadCheckJobId, setReloadCheckJobId] = useState<string | null>(null);
  const [submissionChecking, setSubmissionChecking] = useState(false);
  const [submissionProgress, setSubmissionProgress] = useState<SubmissionProgress | null>(null);
  const [submissionError, setSubmissionError] = useState("");
  const [health, setHealth] = useState<Health>({ database: false, worker: false, submission: false, email: false, emailProduction: false });
  const [toast, setToast] = useState("");

  const restoredAccount = useRef<string | null>(null);
  const reloadRechecks = useRef(new Set<string>());
  const recheckStarting = useRef(false);

  useLayoutEffect(() => {
    if (!loading && user) saveOpenObservation(user.id, view === "workbench" ? activeJob?.id ?? null : null);
  }, [loading, user, view, activeJob?.id]);

  const loadAccount = useCallback(async () => {
    const response = await fetch("/api/auth/session", { cache: "no-store" });
    const payload = await readApiResponse<{ user: User | null }>(response, "Could not load your account");
    setUser(payload.user);
    if (payload.user) {
      const jobsResponse = await fetch("/api/jobs", { cache: "no-store" });
      if (jobsResponse.ok) {
        const jobsPayload = await readApiResponse<{ jobs: JobRecord[] }>(jobsResponse, "Could not load observations");
        setJobs(jobsPayload.jobs);
        if (restoredAccount.current !== payload.user.id) {
          restoredAccount.current = payload.user.id;
          // Snapshot once per account load; a negative check must not requeue itself.
          reloadRechecks.current = new Set(jobsPayload.jobs.filter(job => job.state === "succeeded" && job.submission?.state === "uncertain").map(job => job.id));
          const savedId = loadOpenObservation(payload.user.id, jobsPayload.jobs.map(job => job.id));
          const savedJob = jobsPayload.jobs.find(job => job.id === savedId);
          if (savedJob) { setActiveJob(savedJob); setView("workbench"); }
        }
      }
    } else {
      restoredAccount.current = null;
      reloadRechecks.current.clear();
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
      if (!response.ok) throw new Error("Gallery unavailable. Try again shortly.");
      const payload = (await response.json()) as { contributions?: PublicContribution[] };
      setContributions(payload.contributions ?? []);
      setGalleryError("");
    } catch {
      setGalleryError("Gallery unavailable. Try again shortly.");
    } finally {
      setGalleryLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    const initialize = async () => {
      await Promise.resolve();
      await Promise.allSettled([loadAccount().catch(error => setToast(apiErrorMessage(error, "Could not load your account"))), checkHealth(), loadGallery()]);
      if (!active) return;
      setLoading(false);
      if (window.location.hash === "#astrometry-settings") setView("setup");
    };
    void initialize();
    return () => { active = false; };
  }, [checkHealth, loadAccount, loadGallery]);

  useEffect(() => {
    const openKeySettings = () => { if (window.location.hash === "#astrometry-settings") setView("setup"); };
    window.addEventListener("hashchange", openKeySettings);
    return () => window.removeEventListener("hashchange", openKeySettings);
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(""), 4200);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  const activeJobId = activeJob?.id;
  const activeJobState = activeJob?.state;
  const pendingSubmissionId = reloadCheckJobId ?? (activeJob?.submission?.state === "submitting" ? activeJob.id : jobs.find(job => job.submission?.state === "submitting")?.id);

  useEffect(() => {
    if (!activeJobId || !activeJobState || !["queued", "running", "uploading"].includes(activeJobState)) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const response = await fetch(`/api/jobs/${activeJobId}`, { cache: "no-store" });
        if (!response.ok) return;
        const payload = (await response.json()) as { job: JobRecord };
        if (!payload.job) return;
        if (cancelled || mutatingJob.current === activeJobId) return;
        setActiveJob((current) => current?.id === payload.job.id && current.state !== "cancelled" ? payload.job : current);
        setJobs((current) => current.map((job) => job.id === payload.job.id && job.state !== "cancelled" ? payload.job : job));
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
  }, [activeJobId, activeJobState]);

  useEffect(() => {
    if (!pendingSubmissionId) return;
    let cancelled = false;
    let polling = false;
    const poll = async () => {
      if (polling) return;
      polling = true;
      try {
        const response = await fetch(`/api/jobs/${pendingSubmissionId}/submit`, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        if (!response.ok) return;
        const payload = (await response.json()) as { job?: JobRecord; progress?: SubmissionProgress; reconnect?: boolean };
        if (cancelled || !payload.job) return;
        const job = payload.job;
        if (payload.progress) setSubmissionProgress(payload.progress);
        setSubmissionChecking(Boolean(job.submission?.checking));
        setSubmissionBusy(job.submission?.state === "submitting");
        if (payload.progress?.interaction_required && job.submission?.state === "submitting") {
          setActiveJob(job);
          setView("workbench");
          setSubmissionOpen(true);
        }
        if (job.submission?.state !== "submitting") {
          setReloadCheckJobId(current => current === job.id ? null : current);
          setSubmissionOpen(false);
          setSubmissionConsent(false);
          setToast(job.submission?.state === "failed" ? "" : job.submission?.message ?? "AAVSO check finished.");
          if (job.submission?.state === "submitted") void loadGallery();
          if (payload.reconnect) setConnectOpen(true);
        }
        setActiveJob(current => current?.id === job.id ? job : current);
        setJobs(current => current.map(item => item.id === job.id ? job : item));
      } catch {
        // Keep monitoring the durable attempt if the connection is interrupted.
      } finally {
        polling = false;
      }
    };
    void poll();
    const interval = window.setInterval(poll, 1200);
    return () => { cancelled = true; window.clearInterval(interval); };
  }, [pendingSubmissionId, loadGallery]);

  useEffect(() => {
    if (loading || !user?.observerCode || submissionBusy || pendingSubmissionId || recheckStarting.current) return;
    const job = jobs.find(item => reloadRechecks.current.has(item.id) && item.state === "succeeded" && item.submission?.state === "uncertain");
    if (!job) return;
    const ownerId = user.id;
    let cancelled = false;
    const recheck = async () => {
      await Promise.resolve();
      if (cancelled || recheckStarting.current || !reloadRechecks.current.delete(job.id)) return;
      recheckStarting.current = true;
      let background = false;
      setSubmissionBusy(true);
      setSubmissionChecking(true);
      try {
        const response = await fetch(`/api/jobs/${job.id}/submit`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ check: true }),
        });
        const payload = await readApiPayload<{ job?: JobRecord; error?: string; reconnect?: boolean }>(response, "Could not recheck AAVSO");
        if (restoredAccount.current !== ownerId) return;
        if (payload.job) {
          const updated = payload.job;
          setActiveJob(current => current?.id === updated.id ? updated : current);
          setJobs(current => current.map(item => item.id === updated.id ? updated : item));
          background = updated.submission?.state === "submitting";
          if (background) setReloadCheckJobId(updated.id);
          if (updated.submission?.state === "submitted") void loadGallery();
        } else {
          reloadRechecks.current.clear();
          setToast(payload.reconnect ? "Reconnect AAVSO to check your saved submissions." : payload.error ?? "Could not recheck AAVSO. Use Check AAVSO to try again.");
        }
      } catch {
        if (restoredAccount.current === ownerId) {
          reloadRechecks.current.clear();
          setToast("Could not recheck AAVSO. Use Check AAVSO to try again.");
        }
      } finally {
        recheckStarting.current = false;
        if (!background) setSubmissionBusy(false);
      }
    };
    void recheck();
    return () => { cancelled = true; };
  }, [loading, user, jobs, submissionBusy, pendingSubmissionId, loadGallery]);

  const switchView = (next: View) => {
    setView(next);
    setMobileNav(false);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const openSignIn = () => {
    setAuthOpen(true);
  };

  const signedInAavso = useCallback(async () => {
    await loadAccount();
    setActiveJob(null);
    setAuthOpen(false);
    setToast("Signed in with AAVSO.");
  }, [loadAccount]);

  const signOut = async () => {
    try {
      const response = await fetch("/api/auth/session", { method: "DELETE" });
      await readApiResponse(response, "Could not sign out");
      restoredAccount.current = null;
      reloadRechecks.current.clear();
      setReloadCheckJobId(null);
      setSubmissionBusy(false);
      setUser(null);
      setJobs([]);
      setActiveJob(null);
      setToast("Signed out.");
      switchView("observations");
    } catch (error) { setToast(apiErrorMessage(error, "Could not sign out")); }
  };

  const uploadObservation = (file: File) => {
    if (!/\.(zip|txt)$/i.test(file.name)) {
      setToast("Choose a NASA ZIP or an EXOTIC AAVSO report (.txt).");
      return;
    }
    setUploadProgress(0);
    const request = new XMLHttpRequest();
    request.open("POST", "/api/jobs");
    request.setRequestHeader("Content-Type", file.name.toLowerCase().endsWith(".txt") ? "text/plain" : "application/zip");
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
      setToast("Upload connection interrupted. Try again.");
    };
    request.send(file);
  };

  const beginNew = () => {
    setActiveJob(null);
    setCheckoutOpened(false);
    setUploadProgress(null);
    switchView("workbench");
  };

  const useAnotherZip = () => {
    setActiveJob(null);
    setCheckoutOpened(true);
    setUploadProgress(null);
    switchView("workbench");
  };

  const stopObservation = async (job: JobRecord, remove: boolean) => {
    if (jobActionBusy) return;
    setJobAction(remove ? "removing" : "cancelling");
    mutatingJob.current = job.id;
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}${remove ? "" : "/cancel"}`, { method: remove ? "DELETE" : "POST" });
      const payload = await readApiResponse<{ job?: JobRecord; removed?: boolean }>(response, remove ? "Could not delete this observation" : "Could not cancel the reduction");
      if (remove && payload?.removed) {
        clearObservationDrafts(job.id);
        setActiveJob((current) => current?.id === job.id ? null : current);
        setJobs((current) => current.filter((item) => item.id !== job.id));
        setCheckoutOpened(true);
        setDeleteCandidate(null);
        if (job.progress >= 19) switchView("observations");
        setToast(job.progress >= 19 ? "Run deleted." : "Upload removed.");
      } else if (payload?.job) {
        const updated = payload.job;
        setActiveJob((current) => current?.id === job.id ? updated : current);
        setJobs((current) => current.map((item) => item.id === updated.id ? updated : item));
        setToast("Reduction stopped. You can edit and restart.");
      } else {
        throw new Error("The worker did not confirm this action.");
      }
    } catch (error) {
      setToast(apiErrorMessage(error, "Could not update this observation"));
    } finally {
      mutatingJob.current = null;
      setJobAction(null);
    }
  };

  const retryObservation = async (job: JobRecord) => {
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}/retry`, { method: "POST" });
      const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not retry this observation");
      if (!payload.job) throw new Error("Could not retry this observation.");
      setActiveJob(payload.job);
      setJobs((current) => current.map((item) => item.id === payload.job!.id ? payload.job! : item));
    } catch (error) {
      setToast(apiErrorMessage(error, "Could not retry this observation"));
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

  const startReadyJob = async (job: JobRecord, selection: ReductionSelection | RefitSelection) => {
    const refit = "revision" in selection;
    const response = await fetch(`/api/jobs/${job.id}/${refit ? "refit" : "run"}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(refit ? { settings: selection } : { selection }),
    });
    const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not start EXOTIC");
    if (!payload.job) throw new Error("Could not start EXOTIC.");
    setActiveJob(payload.job);
    setJobs((current) => [payload.job!, ...current.filter((item) => item.id !== payload.job!.id)]);
    return payload.job;
  };

  const beginReduction = async (job: JobRecord, selection: ReductionSelection | RefitSelection) => {
    if (jobActionBusy) return;
    setJobAction("starting");
    try {
      await startReadyJob(job, selection);
    } finally {
      setJobAction(null);
    }
  };

  const connectedAavso = useCallback(async () => {
    await loadAccount();
    setConnectOpen(false);
    if (activeJob?.state === "ready") {
      setToast("AAVSO connected. Review your stars and frames before starting EXOTIC.");
    } else if (activeJob?.state === "succeeded") {
      setSubmissionConsent(false);
      setSubmissionError("");
      setSubmissionOpen(true);
    } else {
      setToast("AAVSO connected.");
    }
  }, [loadAccount, activeJob?.state]);

  const equipment = useMemo(() => extractEquipment(user?.aavsoProfile), [user?.aavsoProfile]);

  const openSubmission = async (job: JobRecord) => {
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
    try {
      let connected = false;
      for (let attempt = 0; attempt < 70; attempt++) {
        const response = await fetch("/api/aavso/connection", { cache: "no-store" });
        const connection = await readApiPayload<{ connected?: boolean; state?: string; message?: string; error?: string }>(response, "Could not check the AAVSO connection");
        if (response.ok && connection.connected) { connected = true; break; }
        if (response.ok && connection.state === "connecting") {
          setToast(connection.message ?? "Reconnecting your saved AAVSO login…");
          await new Promise(resolve => setTimeout(resolve, 3000));
          continue;
        }
        if (response.status === 428 || connection.state === "failed" || connection.state === "verification") { setConnectOpen(true); return; }
        setToast(connection.error ?? "Could not check AAVSO connection. Try again."); return;
      }
      if (!connected) { setToast("AAVSO reconnection is still in progress. Try submitting again shortly."); return; }
    } catch { setToast("Could not check AAVSO connection. Try again."); return; }
    setSubmissionConsent(false);
    setSubmissionChecking(false);
    setSubmissionError("");
    setSubmissionProgress(null);
    setSubmissionOpen(true);
  };

  const closeSubmission = () => {
    if (submissionBusy) return;
    setSubmissionOpen(false);
    setSubmissionConsent(false);
    setSubmissionError("");
    setSubmissionProgress(null);
  };

  const submitJob = async (checking = false) => {
    if (!activeJob) return;
    const jobId = activeJob.id;
    const saveJob = (job: JobRecord) => {
      setActiveJob(current => current?.id === jobId ? job : current);
      setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
    };
    const refreshSubmission = async () => {
      try {
        const response = await fetch(`/api/jobs/${jobId}`, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        const payload = await readApiResponse<{ job: JobRecord }>(response, "Could not check submission status");
        saveJob(payload.job);
        return payload.job;
      } catch { return null; }
    };
    const showSavedOutcome = (job: JobRecord | null) => {
      const state = job?.submission?.state;
      if (state !== "submitted" && state !== "uncertain" && state !== "submitting") return false;
      setSubmissionOpen(false);
      setSubmissionConsent(false);
      setToast(state === "submitted" ? "AAVSO accepted the submission." : state === "submitting"
        ? "Submission is still in progress."
        : "Submission outcome unconfirmed. Check AAVSO before retrying.");
      return true;
    };
    let background = false;
    setSubmissionChecking(checking);
    setSubmissionBusy(true);
    setSubmissionOpen(true);
    setSubmissionError("");
    setSubmissionProgress({ percent: 1, message: checking ? "Checking AAVSO for this EXOTIC report" : "Starting submission", active: true });
    try {
      const response = await fetch(`/api/jobs/${jobId}/submit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          consent: submissionConsent,
          check: checking,
        }),
      });
      const payload = await readApiPayload<{ job?: JobRecord; error?: string; reconnect?: boolean }>(response, "Could not check submission status");
      if (payload.job) saveJob(payload.job);
      if (response.status === 202 && payload.job?.submission?.state === "submitting") { background = true; return; }
      const updated = payload.job ?? (!response.ok ? await refreshSubmission() : null);
      if (showSavedOutcome(updated)) {
        if (updated?.submission?.state === "submitted") await loadGallery();
        if (payload.reconnect) setConnectOpen(true);
        return;
      }
      if (!response.ok || !payload?.job) {
        if (payload?.reconnect) {
          setSubmissionOpen(false);
          setConnectOpen(true);
          return;
        }
        setSubmissionError(payload?.error ?? "Submission status unavailable. Check AAVSO before retrying.");
        return;
      }
      setSubmissionError("Submission status unavailable. Check AAVSO before retrying.");
    } catch {
      const updated = await refreshSubmission();
      if (!showSavedOutcome(updated)) setSubmissionError("Submission status unavailable. Check AAVSO before retrying.");
      else if (updated?.submission?.state === "submitted") await loadGallery();
    } finally {
      if (!background) setSubmissionBusy(false);
    }
  };

  const clearUncertainSubmission = async (job: JobRecord) => {
    try {
      const response = await fetch(`/api/jobs/${job.id}/submit`, { method: "DELETE" });
      const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not reset this attempt");
      if (!payload.job) throw new Error("Could not reset this attempt.");
      setActiveJob(payload.job);
      setJobs((current) => [payload.job!, ...current.filter((item) => item.id !== payload.job!.id)]);
      setToast("Ready to retry.");
    } catch (error) {
      setToast(apiErrorMessage(error, "Could not reset this attempt"));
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
        {view === "observations" && <ObservationsIndex loading={loading} user={user} jobs={jobs} onNew={beginNew} onSignIn={openSignIn} onOpen={(job) => void openObservation(job)} />}
        {view === "workbench" && <Workbench user={user} job={activeJob} uploadProgress={uploadProgress} checkoutOpened={checkoutOpened} jobAction={jobAction} onDelete={setDeleteCandidate} onStop={(job, remove) => { if (remove) setDeleteCandidate(job); else void stopObservation(job, false); }} onCheckout={openNasaCheckout} onHaveData={() => setCheckoutOpened(true)} onSignIn={openSignIn} onUpload={uploadObservation} onRetry={(job) => void retryObservation(job)} onReset={useAnotherZip} onConnect={() => setConnectOpen(true)} onStart={beginReduction} onSubmit={openSubmission} onClearSubmission={(job) => void clearUncertainSubmission(job)} onCheckSubmission={() => void submitJob(true)} checkingSubmission={submissionBusy} />}
        {view === "gallery" && <Gallery contributions={contributions} loading={galleryLoading} error={galleryError} onRetry={() => void loadGallery()} />}
        {view === "setup" && <Setup user={user} health={health} equipment={equipment} onConnect={() => setConnectOpen(true)} onSignIn={openSignIn} onSignOut={signOut} onRefresh={checkHealth} />}
      </main>

      {authOpen && (
        <Modal onClose={() => setAuthOpen(false)}>
          <h2>Sign in with AAVSO</h2>
          <p><a className="text-button" href="https://auth.aavso.org/u/signup" target="_blank" rel="noreferrer">Create an AAVSO account <ArrowUpRight /></a></p>
          <AavsoConnection signIn onConnected={signedInAavso} />
        </Modal>
      )}

      {connectOpen && (
        <Modal onClose={() => setConnectOpen(false)}>
          <h2>Connect AAVSO</h2>
          <AavsoConnection jobId={activeJob && ["ready", "succeeded"].includes(activeJob.state) ? activeJob.id : undefined} onConnected={connectedAavso} />
        </Modal>
      )}

      {submissionOpen && activeJob && (
        <Modal onClose={closeSubmission}>
          <h2>{submissionChecking ? "Check AAVSO for" : "Submit"} {activeJob.target ?? "observation"}</h2>
          <p>Observer {user?.observerCode} · {activeJob.telescope}</p>
          {!submissionChecking && <label className="submission-consent"><input type="checkbox" checked={submissionConsent} onChange={(event) => setSubmissionConsent(event.target.checked)} disabled={submissionBusy} /><span>I accept the <a href="https://aavso.org/gdpr" target="_blank" rel="noreferrer">AAVSO data-sharing terms</a>.</span></label>}
          {submissionBusy && submissionProgress && <div className="submission-progress" aria-live="polite"><div><span>{submissionProgress.message}</span><strong>{Math.round(submissionProgress.percent)}%</strong></div><span className="submission-progress__track" role="progressbar" aria-label={submissionProgress.message} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(submissionProgress.percent)}><i style={{ width: `${Math.max(1, Math.min(100, submissionProgress.percent))}%` }} /></span></div>}
          {submissionBusy && submissionProgress?.interaction_required && <AavsoVerification endpoint="/api/aavso/connection/verification" />}
          {submissionError && <p className="field-note field-note--error">{submissionError}{/site|equipment|observing setup|account settings/i.test(submissionError) && <> <a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Review AAVSO setup</a></>}</p>}
          <div className="modal-actions"><button className="secondary-button" disabled={submissionBusy} onClick={closeSubmission}>Cancel</button>{!submissionChecking && <button className="primary-button" disabled={submissionBusy || !submissionConsent} onClick={() => void submitJob()}>{submissionBusy ? <LoaderCircle className="spin" /> : <Send />}{submissionBusy ? "Submitting" : "Submit"}</button>}</div>
        </Modal>
      )}

      {deleteCandidate && <Modal onClose={() => { if (!jobActionBusy) setDeleteCandidate(null); }}>
        <h2>{deleteCandidate.progress < 19 ? "Remove this upload?" : "Delete this run?"}</h2>
        <p>{deleteCandidate.target ?? deleteCandidate.sourceName} · {new Date(deleteCandidate.createdAt).toLocaleString()}</p>
        {deleteCandidate.quality?.residualScatterPercent != null && <p>Residual scatter: {deleteCandidate.quality.residualScatterPercent.toFixed(2)}%</p>}
        <p>{deleteCandidate.progress < 19 ? "The uploaded data will be permanently deleted." : "The uploaded data and results will be permanently deleted."}</p>
        <div className="modal-actions"><button className="secondary-button" disabled={jobActionBusy} onClick={() => setDeleteCandidate(null)}>Cancel</button><button className="primary-button danger-button" disabled={jobActionBusy} onClick={() => void stopObservation(deleteCandidate, true)}>{jobActionBusy ? <LoaderCircle className="spin" /> : <Trash2 />}{jobActionBusy ? "Deleting…" : deleteCandidate.progress < 19 ? "Remove upload" : "Delete run"}</button></div>
      </Modal>}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}

function NavItem({ children, active, onClick }: { children: React.ReactNode; active: boolean; onClick: () => void }) {
  return <button className={active ? "nav-item nav-item--active" : "nav-item"} onClick={onClick}>{children}</button>;
}

function ObservationsIndex({ loading, user, jobs, onNew, onSignIn, onOpen }: { loading: boolean; user: User | null; jobs: JobRecord[]; onNew: () => void; onSignIn: () => void; onOpen: (job: JobRecord) => void }) {
  const [section, setSection] = useState<"archive" | "activity">("activity");
  const visible = jobs.filter((job) => section === "archive" ? job.submission?.state === "submitted" : job.submission?.state !== "submitted");
  return <div className="product-page page-enter">
    <header className="page-head"><h1>Observations</h1><button className="primary-button" onClick={onNew}>New reduction <ArrowRight /></button></header>
    {user && <div className="record-tabs" role="tablist" aria-label="Observation record type"><button className={section === "activity" ? "active" : ""} onClick={() => setSection("activity")}>Your reductions</button><button className={section === "archive" ? "active" : ""} onClick={() => setSection("archive")}>Submitted</button></div>}
    {loading ? <section className="records-empty"><LoaderCircle className="spin" /><strong>Loading observations</strong></section>
      : !user ? <section className="records-empty records-empty--message"><strong>Sign in with AAVSO to see your observations</strong><button className="secondary-button" onClick={onSignIn}>Sign in</button></section>
      : !visible.length ? <section className="records-empty records-empty--message"><strong>{section === "archive" ? "No submitted observations for your account yet" : "No reductions yet"}</strong><button className="secondary-button" onClick={onNew}>Start a reduction <ArrowRight /></button></section>
      : <section className="observation-list">{visible.map((job) => <button key={job.id} className="observation-row" onClick={() => onOpen(job)}><span className={`job-state job-state--${job.state}`}>{section === "archive" ? "submitted" : job.state}</span><div><strong>{job.target ?? job.sourceName}</strong><small>{job.telescope ?? "Waiting for FITS inspection"}</small></div><span>{job.frameCount ? `${job.frameCount} ${job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : `${job.progress}%`}</span><time>{new Date(job.createdAt).toLocaleDateString()}</time><ArrowRight /></button>)}</section>}

  </div>;
}

function Workbench({ user, job, uploadProgress, checkoutOpened, jobAction, onDelete, onStop, onCheckout, onHaveData, onSignIn, onUpload, onRetry, onReset, onConnect, onStart, onSubmit, onClearSubmission, onCheckSubmission, checkingSubmission }: { user: User | null; job: JobRecord | null; uploadProgress: number | null; checkoutOpened: boolean; jobAction: "starting" | "removing" | "cancelling" | null; onDelete: (job: JobRecord) => void; onStop: (job: JobRecord, remove: boolean) => void; onCheckout: () => void; onHaveData: () => void; onSignIn: () => void; onUpload: (file: File) => void; onRetry: (job: JobRecord) => void; onReset: () => void; onConnect: () => void; onStart: (job: JobRecord, selection: ReductionSelection | RefitSelection) => Promise<void>; onSubmit: (job: JobRecord) => void; onClearSubmission: (job: JobRecord) => void; onCheckSubmission: () => void; checkingSubmission: boolean }) {
  const jobActionBusy = jobAction !== null;
  const step = !user
    ? 1
    : !job
      ? (checkoutOpened ? 3 : 2)
      : ["succeeded", "failed", "cancelled"].includes(job.state)
        ? 6
        : job.state === "ready"
          ? 4
          : job.progress >= 19
            ? 5
            : 3;
  const reductionStep = step - 2;
  return (
    <div className="product-page task-page page-enter">
      <header className="task-head"><h1>{job?.state === "succeeded" ? "Submit to AAVSO" : "New reduction"}</h1>{reductionStep > 0 && <span>{job?.state === "cancelled" ? "Cancelled" : `Step ${reductionStep} of 4`}</span>}</header>
      {reductionStep > 0 && job?.state !== "cancelled" && <div className="task-progress" aria-label={`Step ${reductionStep} of 4`}><i style={{ width: `${(reductionStep / 4) * 100}%` }} /></div>}
      {step === 1 && <section className="single-task"><span className="single-task__icon"><UserRound /></span><h2>Sign in with your AAVSO account</h2><button className="primary-button single-task__action" onClick={onSignIn}><LogIn /> Sign in</button></section>}
      {step === 2 && <RequestStep onCheckout={onCheckout} onHaveData={onHaveData} />}
      {step === 3 && (job ? <InspectStep job={job} /> : <UploadStep progress={uploadProgress} onUpload={onUpload} onCheckout={onCheckout} />)}
      {step === 4 && job && (job.sourceName.toLowerCase().endsWith(".txt") ? <ReportRefit key={job.id} job={job} observerCode={user?.observerCode ?? null} disabled={jobActionBusy} onStart={(settings) => onStart(job, settings)} /> : <ObservationSelection key={job.id} job={job} connected={Boolean(user?.observerCode)} disabled={jobActionBusy} onConnect={onConnect} onStart={(selection) => onStart(job, selection)} />)}
      {step === 5 && job && <RunStep job={job} />}
      {step === 6 && job?.state === "failed" && <FailureStep job={job} onRetry={() => onRetry(job)} onReset={onReset} />}
      {step === 6 && job?.state === "cancelled" && <section className="single-task"><span className="single-task__icon"><Square /></span><h2>Reduction stopped</h2><p>{job.sourceName}</p><button className="primary-button single-task__action" disabled={jobActionBusy} onClick={() => onStop(job, false)}>{jobActionBusy ? "Stopping…" : "Edit observation"}</button></section>}
      {step === 6 && job?.state === "succeeded" && <ResultStep job={job} observerCode={user?.observerCode ?? null} connected={Boolean(user?.observerCode)} onConnect={onConnect} onSubmit={() => void onSubmit(job)} onClearSubmission={() => void onClearSubmission(job)} onCheckSubmission={onCheckSubmission} checkingSubmission={checkingSubmission} onReset={onReset} />}
      {user && job && ["succeeded", "failed", "cancelled"].includes(job.state) && (!job.submission || job.submission.state === "failed") && <div className="task-controls"><button className="text-button run-delete" disabled={jobActionBusy} onClick={() => onDelete(job)}><Trash2 />Delete run</button></div>}
      {user && job && !["succeeded", "failed", "cancelled"].includes(job.state) && (job.progress < 19 || ["queued", "running", "ready"].includes(job.state)) && <div className="task-controls"><button className="text-button" disabled={jobActionBusy} onClick={() => onStop(job, job.progress < 19)}>{jobAction === "removing" || jobAction === "cancelling" ? <LoaderCircle className="spin" /> : job.progress < 19 ? <Trash2 /> : <Square />}{jobAction === "removing" ? "Removing upload…" : jobAction === "cancelling" ? "Stopping…" : job.progress < 19 ? "Remove upload" : "Stop and edit"}</button></div>}
    </div>
  );
}


function RequestStep({ onCheckout, onHaveData }: { onCheckout: () => void; onHaveData: () => void }) {
  return <section className="single-task"><span className="single-task__icon"><Telescope /></span><h2>Request a dataset</h2><p>Use any email at NASA checkout, then upload the ZIP here under your AAVSO account.</p><button className="primary-button single-task__action" onClick={onCheckout}><Telescope /> Request from NASA <ArrowUpRight /></button><button className="text-button task-skip" onClick={onHaveData}>I have a ZIP or report</button></section>;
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
  return <section className="single-task single-task--upload"><h2>{progress === null ? "Upload a ZIP or refit a report" : "Uploading observation"}</h2>{progress === null ? <><p>Upload NASA’s ZIP, or an existing EXOTIC AAVSO report (.txt) to refit its saved light curve.</p><label className={dragging ? "task-drop task-drop--active" : "task-drop"} onDragEnter={holdDrop} onDragOver={holdDrop} onDragLeave={leaveDrop} onDrop={drop}><input type="file" accept=".zip,.txt,application/zip,text/plain" onChange={handle} /><span><CloudUpload /></span><strong>{dragging ? "Release to upload" : "Drop ZIP or report here"}</strong><small>or click to choose it</small></label><button className="text-button task-skip" onClick={onCheckout}>Reopen NASA checkout <ArrowUpRight /></button></> : <div className="upload-meter"><strong>{progress}%</strong><span><i style={{ width: `${progress}%` }} /></span><small>Keep this page open until the upload finishes.</small></div>}</section>;
}

function InspectStep({ job }: { job: JobRecord }) {
  return <section className="single-task single-task--run"><span className="single-task__icon"><LoaderCircle className="spin" /></span><h2>{job.message}</h2><p>{job.sourceName}</p><div className="run-meter"><i style={{ width: `${Math.max(job.progress, 3)}%` }} /></div></section>;
}

function RunStep({ job }: { job: JobRecord }) {
  const logRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job.logTail]);
  return <section className="single-task single-task--run"><span className="single-task__icon"><LoaderCircle className="spin" /></span><h2>{job.message}</h2><p>{job.target ? `${job.target} · ${job.telescope ?? "Unknown telescope"} · ${job.frameCount ?? "—"} ${job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : job.sourceName}</p><div className="run-meter"><i style={{ width: `${Math.max(job.progress, 3)}%` }} /></div><div className="run-log" aria-label="Live EXOTIC output"><div className="run-log__head"><span>EXOTIC 4.3.1</span><span>{job.progress}%</span></div><pre ref={logRef}>{job.logTail || "Waiting for EXOTIC output…"}</pre></div><small className="single-task__note">You can leave this page while the reduction runs.</small></section>;
}

function FailureStep({ job, onRetry, onReset }: { job: JobRecord; onRetry: () => void; onReset: () => void }) {
  return <section className="single-task single-task--failure"><span className="single-task__icon"><X /></span><span className="micro-label">REDUCTION STOPPED</span><h2>{job.message}</h2><p>{job.error ?? "EXOTIC could not finish this observation."}</p><button className="primary-button single-task__action" onClick={onRetry}><RefreshCw /> Retry this upload</button><button className="text-button" onClick={onReset}>Use another upload</button></section>;
}

function ResultStep({ job, observerCode, connected, onConnect, onSubmit, onClearSubmission, onCheckSubmission, checkingSubmission, onReset }: { job: JobRecord; observerCode: string | null; connected: boolean; onConnect: () => void; onSubmit: () => void; onClearSubmission: () => void; onCheckSubmission: () => void; checkingSubmission: boolean; onReset: () => void }) {
  const plot = job.artifacts.find((artifact) => artifact.kind === "plot");
  const corner = publicGraphs(job.artifacts.map((artifact) => ({ ...artifact, url: artifactUrl(job.id, artifact) }))).find((item) => item.key === "corner")?.url;
  const graphUrl = plot ? artifactUrl(job.id, plot) : null;
  const submission = job.artifacts.find((artifact) => artifact.kind === "package");
  const quality = job.quality;
  const aavso = job.submission;
  const submitted = aavso?.state === "submitted";
  const submissionFailed = aavso?.state === "failed";
  const needsReview = aavso?.state === "uncertain";
  const inProgress = aavso?.state === "submitting";
  const submitLabel = submitted ? "Submitted to AAVSO" : inProgress ? aavso?.checking ? "Checking AAVSO" : "Submitting" : connected ? "Submit with AAVSO" : "Connect AAVSO";
  const searchUrl = aavsoSearchUrl(job, observerCode);
  return <section className="result-workspace"><div className="result-plot"><div className="result-graph">{graphUrl ? <><img src={graphUrl} alt={`EXOTIC light curve for ${job.target ?? "observation"}`} /><a className="text-button" href={graphUrl} target="_blank" rel="noreferrer">Open full-size light curve <ArrowUpRight size={14} /></a></> : <div className="plot-missing"><FileArchive /> Plot unavailable</div>}</div>{corner && <div className="result-graph"><h3>Corner plot</h3><img src={corner} alt={`EXOTIC corner plot for ${job.target ?? "observation"}`} /><a className="text-button" href={corner} target="_blank" rel="noreferrer">Open full-size corner plot <ArrowUpRight size={14} /></a></div>}<TransitVisualizer jobId={job.id} planetName={job.target} /></div><div className="result-summary"><span className="micro-label">REDUCTION COMPLETE</span><h2>{job.target ?? job.sourceName}</h2><dl>{quality?.residualScatterPercent !== null && quality?.residualScatterPercent !== undefined && <div><dt>Residual scatter</dt><dd>{quality.residualScatterPercent.toFixed(2)}%</dd></div>}{quality?.transitDepthPercent !== null && quality?.transitDepthPercent !== undefined && <div><dt>Transit depth</dt><dd>{quality.transitDepthPercent.toFixed(2)} ± {quality.transitDepthUncertaintyPercent?.toFixed(2) ?? "—"}%</dd></div>}{quality?.radiusRatio !== null && quality?.radiusRatio !== undefined && <div><dt>Radius ratio</dt><dd>{quality.radiusRatio.toFixed(3)} ± {quality.radiusRatioUncertainty?.toFixed(3) ?? "—"}</dd></div>}{quality?.comparisonStar && <div><dt>Comparison star</dt><dd>{quality.comparisonStar}</dd></div>}<div><dt>Telescope</dt><dd>{job.telescope ?? "—"}</dd></div><div><dt>Observed</dt><dd>{job.observedAt ?? "—"}</dd></div><div><dt>{job.sourceName.toLowerCase().endsWith(".txt") ? "Measurements" : "Science frames"}</dt><dd>{job.frameCount ?? "—"}</dd></div></dl>{submission && <a className="secondary-button result-download" href={artifactUrl(job.id, submission)}><Download /> Download package</a>}{aavso && <p className={submissionFailed ? "submission-state submission-state--error" : needsReview ? "submission-state submission-state--warning" : "submission-state"} role={submissionFailed ? "alert" : undefined}>{aavso.message}</p>}{needsReview ? <><button className="primary-button result-submit" disabled={checkingSubmission} onClick={onCheckSubmission}>{checkingSubmission ? <LoaderCircle className="spin" /> : <RefreshCw />} Check AAVSO</button><a className="text-button submission-record" href={searchUrl} target="_blank" rel="noreferrer">Open AAVSO search <ArrowUpRight /></a><button className="text-button submission-record" onClick={onClearSubmission}>No record found — retry</button></> : <button className="primary-button result-submit" disabled={submitted || inProgress || checkingSubmission} onClick={connected ? onSubmit : onConnect}>{submitted ? <Check /> : inProgress ? <LoaderCircle className="spin" /> : connected ? <Send /> : <Radio />}{submitLabel}</button>}{submitted && aavso.receiptUrl && <a className="text-button submission-record" href={aavso.receiptUrl} target="_blank" rel="noreferrer">View AAVSO record <ArrowUpRight /></a>}<button className="text-button" onClick={onReset}>Start another reduction</button></div><ArtifactList job={job} /></section>;
}

function ArtifactList({ job }: { job: JobRecord }) {
  const visible = job.artifacts.filter((artifact) => ["plot", "report", "image", "package"].includes(artifact.kind));
  return <div className="artifact-strip">{visible.map((artifact) => <a key={artifact.path} href={artifactUrl(job.id, artifact)} target={artifact.kind === "package" ? undefined : "_blank"} rel="noreferrer"><FileArchive /><span><strong>{artifact.name}</strong><small>{formatBytes(artifact.size)}</small></span><Download /></a>)}</div>;
}

function Gallery({ contributions, loading, error, onRetry }: { contributions: PublicContribution[]; loading: boolean; error: string; onRetry: () => void }) {
  return <div className="product-page page-enter"><header className="page-head"><h1>Light curve gallery</h1></header>
    {error && <p className="field-note field-note--error" role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    {loading && contributions.length === 0 ? <section className="records-empty"><LoaderCircle className="spin" /><strong>Loading light curves</strong></section>
      : !error && !contributions.length ? <section className="records-empty records-empty--message"><strong>No submitted observations yet</strong></section>
      : <section className="gallery-grid">{contributions.map((contribution) => <ContributionCard key={contribution.id} contribution={contribution} />)}</section>}
  </div>;
}

function ContributionCard({ contribution }: { contribution: PublicContribution }) {
  const [selected, setSelected] = useState("lightcurve");
  const graph = contribution.graphs.find((item) => item.key === selected);
  return <article className="gallery-card">
    {graph?.url && graph.source === "exotic" ? <a className="gallery-card__plot" href={graph.url} target="_blank" rel="noreferrer"><img src={graph.url} alt={`EXOTIC ${graph.label.toLowerCase()} for ${contribution.target}`} /></a>
      : <a className="gallery-card__plot gallery-card__external" href={contribution.receiptUrl} target="_blank" rel="noreferrer">View light curve in AAVSO <ArrowUpRight /></a>}
    <div className="gallery-card__body">
      <div className="record-tabs" role="group" aria-label="Scientific output">{contribution.graphs.filter((item) => item.url).map((item) =>
        <button key={item.key} aria-pressed={selected === item.key} className={selected === item.key ? "active" : ""} onClick={() => setSelected(item.key)}>{item.label}</button>)}</div>
      <div className="gallery-card__top"><div><span className="micro-label">{contribution.recordLabel}</span><h2>{contribution.target}</h2><p>{contribution.telescope ?? "—"}</p></div></div>
      <dl className="gallery-facts"><div><dt>Observer</dt><dd>{contribution.observerCode}</dd></div><div><dt>{contribution.secondaryObserverCode ? "Secondary" : "Points"}</dt><dd>{contribution.secondaryObserverCode ?? contribution.pointCount ?? "—"}</dd></div><div><dt>Observed</dt><dd>{formatPublicDate(contribution.observedAt)}</dd></div><div><dt>Submitted</dt><dd>{formatPublicDate(contribution.submittedAt)}</dd></div></dl>
      <details className="gallery-card__data"><summary>Data</summary>
      <div className="gallery-card__links"><a href={contribution.receiptUrl} target="_blank" rel="noreferrer">View record <ArrowUpRight /></a>
        {contribution.outputs.map((output) => <a key={output.path} href={`${output.url}?download`}><Download /> {output.name}</a>)}
      </div>
      </details>
    </div>
  </article>;
}

function Setup({ user, health, equipment, onConnect, onSignIn, onSignOut, onRefresh }: { user: User | null; health: Health; equipment: EquipmentChoice[]; onConnect: () => void; onSignIn: () => void; onSignOut: () => void; onRefresh: () => void }) {
  const equipmentStatus = equipment.length === 1 ? equipment[0].label : equipment.length ? `${equipment.length} equipment packages` : "No equipment found";
  const aavsoReady = Boolean(user?.observerCode && health.submission);
  return <div className="product-page page-enter"><header className="page-head"><h1>Setup</h1><button className="icon-button" onClick={onRefresh} aria-label="Refresh service status"><RefreshCw /></button></header><section className="settings-list"><div><span className="settings-icon"><UserRound /></span><div><strong>Account</strong><small>{user?.observerCode ? `AAVSO ${user.observerCode}` : "Not signed in"}</small></div><span className={user ? "status-dot status-dot--on" : "status-dot"}>{user ? "Ready" : "Required"}</span><button className="secondary-button" onClick={user ? onSignOut : onSignIn}>{user ? <><LogOut /> Sign out</> : "Sign in"}</button></div><div><span className="settings-icon"><Radio /></span><div><strong>AAVSO</strong><small>{user?.observerCode ? `${user.observerCode} · ${equipmentStatus}` : "Observer code not connected"}</small></div><span className={aavsoReady ? "status-dot status-dot--on" : "status-dot"}>{aavsoReady ? "Account linked" : user?.observerCode ? "Service offline" : "Not linked"}</span><button className="secondary-button" disabled={!user} onClick={onConnect}>{user?.observerCode ? "Verify again" : "Connect"}</button></div><div><span className="settings-icon"><FlaskConical /></span><div><strong>EXOTIC</strong></div><span className={health.worker ? "status-dot status-dot--on" : "status-dot"}>{health.worker ? "Online" : "Offline"}</span></div><div><span className="settings-icon"><ShieldCheck /></span><div><strong>Database</strong></div><span className={health.database ? "status-dot status-dot--on" : "status-dot"}>{health.database ? "Online" : "Offline"}</span></div></section>{user && <AstrometryAccountSettings key={user.id} accountId={user.id} />}</div>;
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

function formatBytes(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
