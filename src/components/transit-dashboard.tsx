"use client";

import { followJob, stopFollowing, track } from "@/lib/activity-client";

import { JobActivity } from "@/components/site-activity";
import { ReductionRun } from "@/components/reduction-run";
import { QuickLookCurve } from "@/components/quick-look-curve";
import { LatestFrame, latestFrameIndex } from "@/components/latest-frame";
import { KeepRunningNote } from "@/components/keep-running";
import { ResultPlot } from "@/components/result-plot";
import { ExecutionContext, ObservationActivityContext, ObservationArtifactContext } from "@/lib/execution-context";
import { ExecutionChoice } from "@/components/execution-choice";
import { ObservationInputRecovery, useObservationInputs } from "@/components/observation-inputs";
import { inputExpiryLabel } from "@/lib/observation-inputs";
import { archiveImportNeedsServer, canPrefetchArchive, defaultAccountExecution, DEFAULT_REDUCTION_EXECUTION, requestedExecution, runningExecution, saveExecutionChoice, storedExecutionChoice, type ReductionExecution } from "@/lib/reduction-execution";
import { BrowserObservationWorkspace, useBrowserWorkspace } from "@/components/browser-observation-workspace";
import { stageBrowserUpload, sweepBrowserStorage } from "../../services/browser_runner/client";
import { localStorageSummary } from "@/lib/browser-disk-storage";
import { reportClientProblem } from "@/lib/client-log";
import { checkBrowserArchive } from "@/lib/browser-archive-limit";
import { isArchiveSource } from "@/lib/archive-providers";
import { SupportLink } from "@/components/support-link";
import dynamic from "next/dynamic";
import { allowListingPreload, galleryPreviewURL, ListingPreloads, whenIdle } from "@/lib/listing-preloads";
import { ListingPreloadsContext } from "./listing-preloads-context";

import { JOB_UPDATED, WithdrawSubmission } from "@/components/withdraw-submission";
import { setForegroundComputation } from "@/lib/local-compute-budget";

import { clearObservationDrafts } from "@/lib/observation-review-draft";
import Link from "next/link";
import { NavigationProgress } from "@/components/navigation-progress";
import { usePathname } from "next/navigation";
import { navigateInPlace, pushInPlace, replaceInPlace } from "@/lib/in-place-navigation";
import { apiErrorMessage, fitIssue, readApiPayload, readApiResponse } from "@/lib/api-response";
import { AccountNameForm } from "@/components/account-name";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  CircleHelp,
  CloudUpload,
  Download,
  FileArchive,
  LoaderCircle,
  LogIn,
  LogOut,
  Mail,
  Menu,
  Plus,
  Radio,
  RefreshCw,
  Send,
  Search,
  Square,
  Telescope,
  Trash2,
  UserRound,
  X,
} from "lucide-react";
import { ChangeEvent, DragEvent, cloneElement, createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { fitSnr } from "@/lib/fit-snr";
import { PlanetCard, PlanetCardLink, PlanetGrid, PlanetSectionHeading } from "@/components/planet-card";
import type { PlanetCatalogEntry } from "@/lib/planet-card";
import type { PlanetIndex } from "@/lib/planet-index";
import { galleryPlanets, matchesGallerySearch, observerAttribution, planetBySlug, planetKey, publicGraphs, type GalleryCard, type PlanetSearch } from "@/lib/gallery";
import { artifactUrl, awaitingAavsoReceipt, jobStatusLabel, type Artifact, type JobRecord } from "@/lib/jobs";
import type { SubmissionServiceProgress as SubmissionProgress } from "@/lib/submission";
import { reductionProgress } from "@/lib/reduction-progress";
import { reductionFailure } from "@/lib/reduction-failure";
import { BrandLogo } from "@/components/brand-logo";
import { AavsoVerification } from "@/components/aavso-verification";
import { AavsoConnection } from "@/components/aavso-connection";
import { waitForSubmissionConnection } from "@/lib/aavso-poll";

import { AccountSubmittedObservations } from "@/components/account-submitted-observations";
import { aavsoSearchUrl as aavsoSubmissionsUrl } from "@/lib/aavso-observations";
import { PublicArchiveBrowser } from "@/components/public-archive-browser";
import { SubmittedObservationHistory } from "@/components/submitted-observation-history";
import { SubmitAll, type SubmissionPipeline } from "@/components/submit-all";
import { DeleteObservationOptions } from "@/components/delete-observation-options";
import { ObserverLeaderboard } from "@/components/observer-leaderboard";
import { GalleryPlots } from "@/components/gallery-plots";
import { TransitVisualizer } from "@/components/transit-visualizer";
import { ResultCaution } from "@/components/result-caution";
import type { ReductionSelection, RefitSelection } from "@/lib/reduction-selection";
import { AutoHost, AutoModeSwitch, AutoPickRows, AutoQueueClear, AutoQueueRow, AutoQueueRunner, AutoQueueStatus, useAutoDriving, useAutoOpening, useAutoRetrying } from "@/components/auto-queue";
import { AutoWatchdog } from "@/components/auto-watchdog";
import { autoOutcome } from "@/lib/auto-outcome";
import { autoSavePending, badDataReason, bulkBadData, observationStop, enqueueAuto, removeBadImports } from "@/lib/auto-queue";
import { autoQueuedIds, releaseAutoItem, reportAutoReview, restoreNoirlabQueue, setSiteUpdating, useAutoImports, useAutoLane, useAutoMode, useAutoPicks, useAutoQueue } from "@/lib/auto-mode";
import type { NoirlabCorrections } from "@/lib/noirlab-corrections";

const ReportRefit = dynamic(() => import("./report-refit").then(module => module.ReportRefit), { loading: () => <p role="status">Opening report…</p> });
const LcoFilterRefit = dynamic(() => import("./lco-filter-refit").then(module => module.LcoFilterRefit), { loading: () => <p role="status">Loading filters…</p> });
const AstrometryAccountSettings = dynamic(() => import("./astrometry-account-settings").then(module => module.AstrometryAccountSettings), { loading: () => <p role="status">Loading settings…</p> });
const PlanetOrbit = dynamic(() => import("./planet-orbit").then(module => module.PlanetOrbit), { loading: () => <p role="status">Loading orbit…</p> });
const ObservationSelection = dynamic(() => import("./observation-selection").then(module => module.ObservationSelection), { loading: () => <p role="status">Opening frame review…</p> });

type View = "observations" | "workbench" | "roman" | "gallery" | "settings";
//pages read screen from persistent layout
type DashboardAccount = { loading: boolean; owner?: string; onSignIn: () => void };
const DashboardPages = createContext<{ pages: Record<View, React.ReactNode>; view: View; account: DashboardAccount } | null>(null);

export function useDashboardAccount() {
  const dashboard = useContext(DashboardPages);
  if (!dashboard) throw new Error("A dashboard layout is required.");
  return dashboard.account;
}

//planet page planet ref
export type GalleryPlanetRef = { slug: string; key?: string; name?: string };
//catalog data keyed by planet key
export type GalleryCatalog = Record<string, PlanetCatalogEntry>;
type GalleryServerProps = { observer?: string; initial?: GalleryCard[]; complete?: boolean; planets?: PlanetIndex; planet?: GalleryPlanetRef; catalog?: GalleryCatalog };

export function DashboardPage({ view, gallery, observer, complete, planets, planet, catalog }: { view: View; gallery?: GalleryCard[]; observer?: string; complete?: boolean; planets?: PlanetIndex; planet?: GalleryPlanetRef; catalog?: GalleryCatalog }) {
  const dashboard = useContext(DashboardPages);
  if (!dashboard) throw new Error("DashboardPage requires the dashboard layout.");
  //view follows address
  const current = dashboard.view;
  //server rendered cards land in first html
  if (current === "gallery" && view === "gallery" && (gallery || planets || planet)) return cloneElement(dashboard.pages.gallery as React.ReactElement<GalleryServerProps>, { key: observer ?? "gallery", observer, initial: gallery, complete, planets, planet, catalog });
  return dashboard.pages[current];
}

const observationPath = (id: string) => `/observations/${encodeURIComponent(id)}`;
type User = {
  id: string;
  email: string;
  displayName: string | null;
  observerCode: string | null;
  aavsoProfile: unknown;
};

const NASA_CHECKOUT_URL = "https://epw.ipac.caltech.edu/checkout/";

//nasa checkout opens in small window
function openNasaCheckout(event: React.MouseEvent<HTMLAnchorElement>) {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const width = Math.min(560, window.screen.availWidth);
  const height = Math.min(780, window.screen.availHeight);
  const left = Math.max(0, window.screenX + (window.outerWidth - width) / 2);
  const top = Math.max(0, window.screenY + (window.outerHeight - height) / 2);
  const checkout = window.open(NASA_CHECKOUT_URL, "exoplanet-world-nasa-checkout",
    `popup=yes,width=${Math.round(width)},height=${Math.round(height)},left=${Math.round(left)},top=${Math.round(top)},resizable=yes,scrollbars=yes`);
  if (!checkout) return;
  event.preventDefault();
  checkout.opener = null;
  checkout.focus();
}
const PUBLIC_ARCHIVE_PATH = "/observations/new/archive";
const isNewObservationPath = (path: string) => path === "/observations/new" || path === PUBLIC_ARCHIVE_PATH;

function Wordmark() {
  return <BrandLogo />;
}

const NO_JOBS: ReadonlySet<string> = new Set();

//how often open tabs clear storage
const STORAGE_SWEEP_MS = 5 * 60_000;
//storage report while copies remain
const STORAGE_REPORT_MS = 30 * 60_000;
let storageReported = 0, sweptAt = 0, sweepTimer: ReturnType<typeof setTimeout> | undefined;
//at most one sweep a minute
function requestSweep(userId: string) {
  const wait = sweptAt + 60_000 - Date.now();
  if (wait > 0) {
    sweepTimer ??= setTimeout(() => { sweepTimer = undefined; requestSweep(userId); }, wait);
    return;
  }
  sweptAt = Date.now();
  void sweepStorage(userId);
}
const gigabytes = (bytes: number | null | undefined) => bytes == null ? null : +(bytes / 1e9).toFixed(2);

//clear storage then log what stayed
async function sweepStorage(userId: string) {
  try {
    const result = await sweepBrowserStorage(userId, autoQueuedIds(userId));
    if (!result) return;
    const cleared = result.forgotten.length + result.downloads + result.folders + result.slimmed + result.caches.length;
    const due = Date.now() - storageReported >= STORAGE_REPORT_MS && (result.afterBytes ?? 0) >= 1e9;
    if (!cleared && !due) return;
    storageReported = Date.now();
    const local = await localStorageSummary().catch(() => null);
    reportClientProblem({ kind: cleared ? "storage-sweep" : "storage", message: cleared
      ? `Cleared ${gigabytes(Math.max(0, (result.beforeBytes ?? 0) - (result.afterBytes ?? 0)))} GB of browser storage` : "Browser storage in use",
      detail: [...result.forgotten, ...result.caches.map(name => `cache ${name}`)].join("; ").slice(0, 1500),
      context: { beforeGB: gigabytes(result.beforeBytes), afterGB: gigabytes(result.afterBytes), forgotten: result.forgotten.length,
        downloads: result.downloads, folders: result.folders, slimmed: result.slimmed, localFolders: local?.folders ?? null,
        localGB: gigabytes(local?.bytes), largestGB: gigabytes(local?.largest) } });
  } catch { /*next sweep retries*/ }
}

export function TransitDashboard({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  //read job id from address
  const routeSegment = /^\/observations\/([^/]+)\/?$/.exec(pathname)?.[1];
  const routeJobId = routeSegment && routeSegment !== "new" ? decodeURIComponent(routeSegment) : undefined;
  const view: View = pathname === "/roman" || pathname.startsWith("/roman/") ? "roman" : pathname === "/settings" ? "settings" : pathname === "/gallery" || pathname.startsWith("/gallery/") ? "gallery" : pathname.startsWith("/observations/") ? "workbench" : "observations";
  const [mobileNav, setMobileNav] = useState(false);
  const [user, setUser] = useState<User | null>(null);
  const preloads = useMemo(() => new ListingPreloads(user?.id), [user?.id]);
  const prepareArchive = () => { if (user) preloads.warmArchives(); };
  const publicPreloads = useMemo(() => new ListingPreloads(), []);
  const [jobs, setJobs] = useState<JobRecord[]>([]);
  const [contributions, setContributions] = useState<GalleryCard[]>([]);
  const galleryRequest = useRef(0);
  const [galleryError, setGalleryError] = useState("");
  const [galleryLoading, setGalleryLoading] = useState(true);
  const browser = useBrowserWorkspace(user);
  //auto mode queues added datasets
  const queueing = useAutoMode().enabled;
  const { items: queueItems, change: changeQueue } = useAutoQueue(user?.id);
  const picks = useAutoPicks(user?.id);
  const addToQueue = useCallback((id: string, name: string, execution: ReductionExecution) => {
    let added = false;
    changeQueue(list => { const next = enqueueAuto(list, { id, name, execution }); added = next !== list; return next; });
    return added;
  }, [changeQueue]);
  //where queued observation runs
  const queueExecution = (job: JobRecord): ReductionExecution => browser.jobs.some(item => item.id === job.id && !item.serverMode) ? "browser"
    : (user && storedExecutionChoice(user.id, job.id)) || defaultAccountExecution(job);
  //deletions finish on their own
  const removingJobs = useRef(new Set<string>());
  const [hiddenJobs, setHiddenJobs] = useState<ReadonlySet<string>>(NO_JOBS);
  //hide observations being deleted
  const listedJobs = useMemo(() => hiddenJobs.size ? jobs.filter(job => !hiddenJobs.has(job.id)) : jobs, [jobs, hiddenJobs]);
  const listedBrowserJobs = useMemo(() => hiddenJobs.size ? browser.jobs.filter(job => !hiddenJobs.has(job.id)) : browser.jobs, [browser.jobs, hiddenJobs]);
  const visibleJobs = useMemo(() => {
    const local = new Map(listedBrowserJobs.filter(item => !item.serverMode).map(item => [item.id, item]));
    if (!local.size) return listedJobs;
    const combined = listedJobs.map(job => {
      const saved = local.get(job.id);
      local.delete(job.id);
      return saved && job.state !== "succeeded" && !(!job.execution && ["uploading", "queued", "running", "deleting"].includes(job.state)) ? saved : job;
    });
    return combined.concat(Array.from(local.values()));
  }, [listedJobs, listedBrowserJobs]);
  const activeJob = visibleJobs.find(job => job.id === routeJobId) ?? null;
  const browserJob = browser.jobs.find(job => job.id === routeJobId && !job.serverMode);
  const [observationError, setObservationError] = useState<{ id: string; message: string } | null>(null);
  const [observationAttempt, setObservationAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [checkoutOpened, setCheckoutOpened] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  const [execution, setExecution] = useState<ReductionExecution>(DEFAULT_REDUCTION_EXECUTION);
  const [localOpenRequests, setLocalOpenRequests] = useState<Set<string>>(() => new Set());
  const [executionChoices, setExecutionChoices] = useState<Record<string, ReductionExecution>>({});
  const accountJob = jobs.find(job => job.id === routeJobId);
  const serverActive = Boolean(accountJob && !accountJob.execution && ["uploading", "queued", "running", "deleting"].includes(accountJob.state));
  //queued local run opens without asking
  const queuedLocal = queueing && queueItems.some(item => item.id === routeJobId && item.execution === "browser" && (item.state === "waiting" || item.state === "working"));
  const preferredExecution = activeJob ? executionChoices[activeJob.id]
    ?? (queuedLocal || browserJob || activeJob.execution?.runtime === "browser" ? "browser" : accountJob ? defaultAccountExecution(activeJob) : DEFAULT_REDUCTION_EXECUTION) : execution;
  const currentExecution = runningExecution(activeJob, preferredExecution, Boolean(browserJob && !serverActive));
  const prefetchImportId = canPrefetchArchive(accountJob,preferredExecution) ? accountJob!.id : null;
  const prepareImportId = preferredExecution === "browser" && accountJob?.state === "ready" && !accountJob.execution
    && isArchiveSource(accountJob.sourceName) ? accountJob.id : null;
  const prefetchBrowserImport = browser.prepare;
  useEffect(() => {
    if (prefetchImportId) void prefetchBrowserImport(prefetchImportId, false);
    else if (prepareImportId) void prefetchBrowserImport(prepareImportId, true);
  }, [prefetchImportId,prepareImportId,prefetchBrowserImport]);
  const inputs = useObservationInputs(accountJob, Boolean(browserJob && currentExecution === "browser"));
  const recoverInputs = Boolean(inputs.checking || inputs.error || inputs.inputs?.expired);
  const [reviewActivity, setReviewActivity] = useState(false);
  useEffect(() => {
    setForegroundComputation(reviewActivity || browser.jobs.some(job => browser.workspace?.isBusy(job.id)));
  }, [reviewActivity, browser.jobs, browser.workspace]);
  useEffect(() => () => setForegroundComputation(false), []);
  const [jobAction, setJobAction] = useState<"starting" | "retrying" | "removing" | "cancelling" | null>(null);
  const jobActionBusy = jobAction !== null;
  const mutatingJob = useRef<string | null>(null);
  const [deleteCandidate, setDeleteCandidate] = useState<JobRecord | null>(null);
  const [authOpen, setAuthOpen] = useState(false);

  const [connectOpen, setConnectOpen] = useState(false);
  //page head slot for submit all
  const [submitSlot, setSubmitSlot] = useState<HTMLElement | null>(null);
  const [submissionOpen, setSubmissionOpen] = useState<string | null>(null);
  const pendingConnectedSubmission = useRef<{ job: JobRecord; retryOf?: string } | null>(null);
  const [submissionBusy, setSubmissionBusy] = useState(false);
  const [submissionJobId, setSubmissionJobId] = useState<string | null>(null);
  useEffect(() => {
    const updated = (event: Event) => {
      const job = (event as CustomEvent<JobRecord>).detail;
      if (job?.id) setJobs(current => current.map(item => item.id === job.id ? job : item));
    };
    window.addEventListener(JOB_UPDATED, updated);
    return () => window.removeEventListener(JOB_UPDATED, updated);
  }, []);
  const [submissionCancelling, setSubmissionCancelling] = useState(false);
  const submissionCancellation = useRef(false);
  const submissionRun = useRef(0);
  const acknowledgedAttempt = useRef<string | null>(null);
  const [reloadCheckJobId, setReloadCheckJobId] = useState<string | null>(null);
  const [submissionChecking, setSubmissionChecking] = useState(false);
  const [submissionProgress, setSubmissionProgress] = useState<SubmissionProgress | null>(null);
  const [submissionError, setSubmissionError] = useState("");
  const [submissionPreparation, setSubmissionPreparation] = useState<"idle"|"connecting"|"failed">("idle");
  const submissionConnectionCheck = useRef<AbortController|null>(null);
  const warmConnection = useRef<{ key: string; freshness: AbortSignal; result: Promise<boolean> } | null>(null);
  const resultJob = activeJob?.state === "succeeded" ? activeJob : browserJob;
  const connectionKey = user?.observerCode && resultJob?.state === "succeeded"
    && !["submitting", "submitted", "uncertain"].includes(resultJob.submission?.state ?? "")
    && resultJob.artifacts?.some(a => a.kind === "report") && resultJob.artifacts.some(a => a.kind === "plot" || a.kind === "image")
    ? JSON.stringify([user.id, user.observerCode, resultJob.id]) : null;
  useEffect(() => {
    if (!connectionKey) return;
    const controller = new AbortController();
    //restore existing session only
    const result = fetch("/api/aavso/connection?preload=1", { cache: "no-store",
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]) })
      .then(async response => response.ok && (await response.json()).connected === true).catch(() => false);
    warmConnection.current = { key: connectionKey, freshness: AbortSignal.timeout(30_000), result };
    return () => { controller.abort(); warmConnection.current = null; };
  }, [connectionKey]);
  const [toast, setToast] = useState("");

  const restoredAccount = useRef<string | null>(null);
  const reloadRechecks = useRef(new Set<string>());
  const recheckStarting = useRef(false);
  const latestJobs = useRef(jobs);

  useEffect(() => { latestJobs.current = jobs; }, [jobs]);

  const chooseExecution = async (value: ReductionExecution) => {
    if (activeJob?.state === "succeeded") return;
    if (value === "browser" && archiveImportNeedsServer(activeJob, Boolean(browserJob && !serverActive))) return;
    if (jobActionBusy || reviewActivity || activeJob && (["uploading", "queued", "running", "deleting"].includes(activeJob.state) || activeJob.submission?.state === "submitting")
      || browserJob && browser.workspace?.isBusy(browserJob.id)) return;
    const remember = () => {
      if (activeJob) {
        setExecutionChoices(current => ({ ...current, [activeJob.id]: value }));
        if (user) saveExecutionChoice(user.id, activeJob.id, value);
      }
      else setExecution(value);
      const url = new URL(window.location.href);
      if (value === "server") url.searchParams.set("execution", "server"); else url.searchParams.delete("execution");
      window.history.replaceState(null, "", url);
    };
    if (!activeJob) { remember(); return; }
    if (value === "browser") {
      remember();
      setLocalOpenRequests(current => new Set(current).add(activeJob.id));
      void browser.open(activeJob.id).catch(() => {});
      return;
    }
    setJobAction("starting");
    try {
      if (value === "server") {
        const client = await browser.cancelOpening(activeJob.id) ?? browser.workspace;
        const local = client?.jobs.get(activeJob.id);
        if (local && !local.serverMode && client) {
          const job = await client.returnToServer(local);
          setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
        } else if (activeJob.execution?.runtime === "browser") {
          const response = await fetch(`/api/jobs/${activeJob.id}/execution`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ execution: "server", attempt: activeJob.execution.attempt }) });
          const { job } = await readApiResponse<{ job: JobRecord }>(response, "Could not open this observation on the server");
          setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
        }
        remember();
      }
    } catch (error) { setToast(apiErrorMessage(error, "Could not switch execution")); }
    finally { setJobAction(null); }
  };

  const loadAccount = useCallback(async () => {
    const response = await fetch("/api/auth/session", { cache: "no-store" });
    const payload = await readApiResponse<{ user: User | null }>(response, "Could not load your account");
    setUser(payload.user);
    if (payload.user) {
      const jobsResponse = await fetch("/api/jobs?snapshot=1", { cache: "no-store" });
      const jobsPayload = await readApiResponse<{ jobs: JobRecord[]; owner: string; corrections?: NoirlabCorrections }>(jobsResponse, "Could not load observations");
      if (jobsPayload.corrections && jobsPayload.owner === payload.user.id)
        await restoreNoirlabQueue(payload.user.id, jobsPayload.corrections).catch(() => {});
      const savedChoices: Record<string, ReductionExecution> = {};
      for (const job of jobsPayload.jobs) {
        const saved = storedExecutionChoice(payload.user.id, job.id);
        if (saved) savedChoices[job.id] = saved;
      }
      setExecutionChoices(current => ({ ...savedChoices, ...current }));
      setJobs(jobsPayload.jobs);
      if (restoredAccount.current !== payload.user.id) {
        restoredAccount.current = payload.user.id;
        //snapshot once per account load
        reloadRechecks.current = new Set(jobsPayload.jobs.filter(job => job.state === "succeeded" && job.submission?.state === "uncertain").map(job => job.id));
      }
      return { user: payload.user, jobs: jobsPayload.jobs };
    } else {
      restoredAccount.current = null;
      reloadRechecks.current.clear();
      setJobs([]);
      return { user: null, jobs: [] as JobRecord[] };
    }
  }, [setJobs]);

  const loadGallery = useCallback(async (navigation = false, serverCards?: GalleryCard[]) => {
    const request = ++galleryRequest.current;
    if (serverCards) {
      setContributions(serverCards);
      setGalleryLoading(false);
      setGalleryError("");
      return;
    }
    let complete = false;
    if (navigation) {
      setGalleryLoading(true);
      setGalleryError("");
      void publicPreloads.read(galleryPreviewURL)
        .then(response => readApiResponse<{contributions: GalleryCard[]}>(response, "Could not load the newest light curves"))
        .then(data => {
          if (!complete && request === galleryRequest.current) {
            setContributions(current => current.length ? current : data.contributions);
          }
        }).catch(() => {}); //complete index can open independently
    }
    try {
      const response = await fetch("/api/gallery?view=cards", {cache:"no-store"});
      const data = await readApiResponse<{contributions: GalleryCard[]; partial?: boolean}>(response, "Could not load the gallery");
      if (request !== galleryRequest.current) return;
      complete = true;
      setContributions(data.contributions);
      setGalleryError(data.partial ? "Some light curves could not be verified." : "");
    } catch {
      if (request === galleryRequest.current) setGalleryError("Gallery unavailable. Try again shortly.");
    } finally {
      if (request === galleryRequest.current) setGalleryLoading(false);
    }
  }, [publicPreloads]);

  useEffect(() => {
    let active = true;
    const initialize = async () => {
      await Promise.resolve();
      setExecution(requestedExecution(window.location.search));
      const openedId = window.location.pathname.split("/")[2];
      const requested = new URLSearchParams(window.location.search).get("execution");
      if (openedId && /^[a-f0-9-]{36}$/.test(openedId) && (requested === "browser" || requested === "server")) {
        setExecutionChoices(current => ({ ...current, [openedId]: requested }));
      }
      await loadAccount().catch(error => setToast(apiErrorMessage(error, "Could not load your account")));
      if (!active) return;
      setLoading(false);
    };
    void initialize();
    return () => { active = false; };
  }, [loadAccount]);

  useEffect(() => {
    const openKeySettings = () => {
      if (window.location.hash === "#astrometry-settings" && window.location.pathname !== "/settings") replaceInPlace("/settings#astrometry-settings");
    };
    openKeySettings();
    window.addEventListener("hashchange", openKeySettings);
    return () => window.removeEventListener("hashchange", openKeySettings);
  }, []);

  const browserView = Boolean(!recoverInputs && user && activeJob && !serverActive && currentExecution === "browser" && (
    ["ready", "failed", "cancelled"].includes(activeJob.state) || browserJob && jobs.find(job => job.id === routeJobId)?.state !== "succeeded"
    || activeJob.execution?.runtime === "browser" && activeJob.state !== "succeeded"));
  const awaitingLocalChoice = Boolean(browserView && !browserJob && activeJob?.execution?.runtime !== "browser" && !queuedLocal && !localOpenRequests.has(routeJobId ?? ""));
  const openBrowser = browser.open;
  useEffect(() => {
    if (routeJobId && browserView && !awaitingLocalChoice) void openBrowser(routeJobId).catch(() => {});
  }, [routeJobId, browserView, awaitingLocalChoice, openBrowser]);

  const userId = user?.id;
  const storageFacts = jobs.map(job => `${job.id}:${job.state}:${job.execution?.kind ?? ""}`).join("|");
  useEffect(() => {
    //drop copies of finished or deleted runs
    if (userId) requestSweep(userId);
  }, [userId, storageFacts]);
  useEffect(() => {
    if (!userId) return;
    //recheck while tab stays open
    const timer = window.setInterval(() => requestSweep(userId), STORAGE_SWEEP_MS);
    return () => window.clearInterval(timer);
  }, [userId]);
  const browsing = isNewObservationPath(pathname);
  const hasSubmittedJobs = jobs.some(job => job.submission?.state === "submitted");
  const lastListing = useRef<{ owner?: string; text: string; at: number; jobs: JobRecord[] | null }>({ text: "", at: 0, jobs: null });
  //keep checking while another tab owns it
  const hasLocalJobs = jobs.some(job => job.execution?.kind === "local" && (
    ["queued", "running", "uploading"].includes(job.state) || job.execution.phase === "syncing" ||
    job.id === routeJobId && job.state === "ready"
  )) || browser.jobs.some(job => !job.serverMode && !job.synced);
  useEffect(() => {
    const needsHistory = view === "observations" || view === "workbench" && hasSubmittedJobs;
    if (loading || !userId || !needsHistory && !hasLocalJobs) return;
    const controller = new AbortController();
    let checking = false;
    const refresh = async () => {
      if (checking || !hasLocalJobs && window.document?.hidden) return;
      //individual jobs still poll while browsing
      if (lastListing.current.owner === userId && Date.now() - lastListing.current.at < (window.document?.hidden ? 30_000 : browsing ? 15_000 : 0)) return;
      checking = true;
      const snapshot = latestJobs.current;
      try {
        const response = await fetch("/api/jobs", { cache: "no-store", priority: "low", signal: controller.signal });
        if (!response.ok) { await readApiResponse(response, "Could not check AAVSO submissions"); return; }
        const text = await response.text();
        if (controller.signal.aborted) return;
        //skip updates for unchanged list
        const applied = text === lastListing.current.text && snapshot === lastListing.current.jobs;
        lastListing.current = { ...lastListing.current, owner: userId, text, at: Date.now() };
        if (applied) return;
        const payload = JSON.parse(text) as { jobs: JobRecord[]; updating?: boolean };
        setSiteUpdating(payload.updating === true);
        const previous = new Map(snapshot.map(job => [job.id, job]));
        const updates = new Map(payload.jobs.map(job => [job.id, job]));
        setJobs(current => {
          const currentIds = new Set(current.map(job => job.id));
          const next = [...payload.jobs.filter(job => !previous.has(job.id) && !currentIds.has(job.id) && !removingJobs.current.has(job.id)),
            ...current.map(job => previous.get(job.id) === job && mutatingJob.current !== job.id && !removingJobs.current.has(job.id)
              ? updates.get(job.id) ?? job : job)];
          lastListing.current.jobs = next;
          return next;
        });
        if (payload.jobs.some(job => job.submission?.state === "removed" && previous.get(job.id)?.submission?.state === "submitted")) void loadGallery();
      } catch { /*keep saved status until aavso checked*/ }
      finally { checking = false; }
    };
    void refresh();
    const interval = window.setInterval(() => void refresh(), !browsing && (hasLocalJobs || view === "observations") ? 5000 : 30_000);
    window.addEventListener("focus", refresh);
    return () => { controller.abort(); window.clearInterval(interval); window.removeEventListener("focus", refresh); };
  }, [loading, userId, hasSubmittedJobs, hasLocalJobs, browsing, view, loadGallery]);
  useEffect(()=>()=>{
    submissionConnectionCheck.current?.abort();submissionConnectionCheck.current=null;
    pendingConnectedSubmission.current=null;
    setSubmissionPreparation("idle");
  },[routeJobId,userId]);
  useEffect(() => {
    if (!routeJobId || loading || !userId) return;
    const controller = new AbortController();
    const snapshot = latestJobs.current.find(job => job.id === routeJobId);
    //pending poll already reads this endpoint
    if (snapshot && ["queued", "running", "uploading"].includes(snapshot.state)) return;
    const load = async () => {
      await Promise.resolve();
      if (controller.signal.aborted) return;
      setObservationError(null);
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(routeJobId)}`, { cache: "no-store", signal: controller.signal });
        if (controller.signal.aborted) return;
        if (response.status === 404) setJobs(current => current.find(job => job.id === routeJobId) === snapshot ? current.filter(job => job.id !== routeJobId) : current);
        const payload = await readApiResponse<{ job: JobRecord }>(response, "Could not load this observation");
        if (controller.signal.aborted) return;
        //keep newer local record
        setJobs(current => current.find(job => job.id === routeJobId) === snapshot ? [payload.job, ...current.filter(job => job.id !== payload.job.id)] : current);
      } catch (error) {
        if (!controller.signal.aborted) setObservationError({ id: routeJobId, message: apiErrorMessage(error, "Could not load this observation") });
      }
    };
    void load();
    return () => controller.abort();
  }, [routeJobId, loading, userId, observationAttempt]);

  useEffect(() => {
    if (!toast) return;
    const timeout = window.setTimeout(() => setToast(""), 4200);
    return () => window.clearTimeout(timeout);
  }, [toast]);

  //poll every pending run
  const pollingJobIds = JSON.stringify(jobs.filter(job => ["queued", "running", "uploading"].includes(job.state)).map(job => job.id).sort());
  const openingId = activeJob && activeJob.progress < 19 && ["queued", "running", "uploading"].includes(activeJob.state)
    ? activeJob.id : null;
  const foregroundImport = useRef<string | null>(null);
  useEffect(() => { foregroundImport.current = openingId; }, [openingId]);
  const pendingSubmissionId = reloadCheckJobId ?? (activeJob?.submission?.state === "submitting" ? activeJob.id : jobs.find(job => job.submission?.state === "submitting")?.id);
  const confirmedSubmission = jobs.find(job => job.id === pendingSubmissionId && job.submission?.state === "submitted");
  const canCancelSubmission = submissionBusy && submissionProgress?.cancellable === true && Boolean(activeJob?.submission?.attemptId) && submissionProgress.attempt_id === activeJob?.submission?.attemptId;

  useEffect(() => {
    const ids = JSON.parse(pollingJobIds) as string[];
    if (!ids.length) return;
    const controller = new AbortController();
    const polling = new Set<string>();
    const pollJob = async (id: string) => {
      if (polling.has(id) || mutatingJob.current === id || removingJobs.current.has(id)) return;
      polling.add(id);
      const snapshot = latestJobs.current.find(job => job.id === id);
      try {
        const response = await fetch(`/api/jobs/${encodeURIComponent(id)}`, { cache: "no-store", signal: controller.signal });
        if (response.status === 404 && snapshot && !snapshot.execution && !controller.signal.aborted && mutatingJob.current !== id && !removingJobs.current.has(id)) {
          setJobs(current => current.filter(job => job !== snapshot));
          setObservationError({ id, message: "Observation not found." });
          return;
        }
        if (!response.ok) return;
        const payload = (await response.json()) as { job: JobRecord };
        if (!payload.job || controller.signal.aborted || mutatingJob.current === id || removingJobs.current.has(id)) return;
        setJobs(current => current.map(job => job.id === id && job === snapshot ? payload.job : job));
      } catch {
        //keep last durable status and poll again
      } finally {
        polling.delete(id);
      }
    };
    //report first download promptly
    const poll = () => {
      for (const id of ids) if (id !== foregroundImport.current || window.document?.hidden) void pollJob(id);
    };
    for (const id of ids) void pollJob(id);
    const interval = window.setInterval(poll, 3500);
    const opening = window.setInterval(() => {
      const id = foregroundImport.current;
      if (id && ids.includes(id) && !window.document?.hidden) void pollJob(id);
    }, 1250);
    return () => {
      controller.abort();
      window.clearInterval(interval);
      window.clearInterval(opening);
    };
  }, [pollingJobIds]);

  useEffect(() => {
    if (!pendingSubmissionId) return;
    let cancelled = false;
    let polling = false;
    let progressRevision: number | undefined;
    const interrupted = "Submission status is temporarily unavailable. Checking again automatically.";
    const showInterrupted = () => { if (!cancelled) setSubmissionError(interrupted); };
    const poll = async () => {
      if (polling) return;
      polling = true;
      const run = submissionRun.current;
      try {
        //account refresh may deliver receipt before poll
        let payload: { job?: JobRecord; progress?: SubmissionProgress; reconnect?: boolean; progressUnavailable?: boolean };
        if (confirmedSubmission) payload = { job: confirmedSubmission };
        else {
          const response = await fetch(`/api/jobs/${pendingSubmissionId}/submit`, {
            cache: "no-store", signal: AbortSignal.timeout(15_000),
            headers: progressRevision ? { "x-progress-revision": String(progressRevision) } : undefined,
          });
          if (!response.ok) { if (run === submissionRun.current) showInterrupted(); return; }
          payload = await response.json();
        }
        if (cancelled || run !== submissionRun.current || payload.job?.id !== pendingSubmissionId) return;
        const job = payload.job;
        progressRevision = payload.progress?.active ? payload.progress.revision : undefined;
        if (payload.progressUnavailable && job.submission?.state === "submitting") showInterrupted();
        else setSubmissionError(current => current === interrupted ? "" : current);
        if (payload.progress) setSubmissionProgress(payload.progress);
        setSubmissionChecking(Boolean(job.submission?.checking));
        setSubmissionBusy(job.submission?.state === "submitting");
        if (job.submission?.state === "submitting") {
          setReloadCheckJobId(job.id);
          if (payload.progress?.interaction_required) {
            if (window.location.pathname !== observationPath(job.id)) replaceInPlace(observationPath(job.id));
            setSubmissionOpen(job.id);
          } else if (payload.progress?.upload_acknowledged && payload.progress.attempt_id
            && payload.progress.attempt_id === job.submission.attemptId && acknowledgedAttempt.current !== job.submission.attemptId) {
            acknowledgedAttempt.current = job.submission.attemptId;
            setSubmissionOpen(current => current === job.id ? null : current);
          }
        } else {
          setReloadCheckJobId(current => current === job.id ? null : current);
          setSubmissionOpen(current => current === job.id ? null : current);
          setSubmissionProgress(null);
          setToast(job.submission?.state === "failed" ? "" : job.submission?.message ?? "AAVSO check finished.");
          if (job.submission?.state === "submitted") void loadGallery();
          if (payload.reconnect) setConnectOpen(true);
        }
        setJobs(current => current.map(item => item.id === job.id ? job : item));
      } catch {
        if (run === submissionRun.current) showInterrupted();
      } finally {
        polling = false;
      }
    };
    void poll();
    const interval = window.setInterval(poll, 1200);
    return () => { cancelled = true; window.clearInterval(interval); };
  }, [pendingSubmissionId, confirmedSubmission, loadGallery]);

  useEffect(() => {
    if (loading || !user?.observerCode || submissionBusy || pendingSubmissionId || recheckStarting.current || submissionConnectionCheck.current) return;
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
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ check: true }), signal: AbortSignal.timeout(120_000),
        });
        const payload = await readApiPayload<{ job?: JobRecord; error?: string; reconnect?: boolean }>(response, "Could not recheck AAVSO");
        if (restoredAccount.current !== ownerId) return;
        if (payload.job) {
          const updated = payload.job;
          setJobs(current => current.map(item => item.id === updated.id ? updated : item));
          background = updated.submission?.state === "submitting";
          if (background) setReloadCheckJobId(updated.id);
          if (updated.submission?.state === "submitted") void loadGallery();
        } else {
          reloadRechecks.current.clear();
          setToast(payload.reconnect ? "Reconnect AAVSO to check your saved submissions." : payload.error ?? "Could not check AAVSO. Try again shortly.");
        }
      } catch {
        if (restoredAccount.current === ownerId) {
          reloadRechecks.current.clear();
          setToast("Could not check AAVSO. Try again shortly.");
        }
      } finally {
        recheckStarting.current = false;
        if (!background) setSubmissionBusy(false);
      }
    };
    void recheck();
    return () => { cancelled = true; };
  }, [loading, user, jobs, submissionBusy, pendingSubmissionId, loadGallery]);

  const openSignIn = () => {
    setAuthOpen(true);
  };

  const signedInAavso = useCallback(async () => {
    const account = await loadAccount();
    setAuthOpen(false);
    //ask unnamed accounts for a name first
    if (account.user?.displayName) setToast("Signed in with AAVSO.");
  }, [loadAccount, setAuthOpen, setToast]);
  const savedName = useCallback((name: string) => setUser(current => current ? { ...current, displayName: name } : current), []);

  //queued import runs in this browser
  const adoptQueuedImport = (job: JobRecord) => {
    if (user) saveExecutionChoice(user.id, job.id, DEFAULT_REDUCTION_EXECUTION);
    setExecutionChoices(current => ({ ...current, [job.id]: DEFAULT_REDUCTION_EXECUTION }));
    setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
    addToQueue(job.id, job.target ?? job.sourceName, DEFAULT_REDUCTION_EXECUTION);
  };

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
      setToast("Signed out.");
      replaceInPlace("/observations");
    } catch (error) { setToast(apiErrorMessage(error, "Could not sign out")); }
  };

  const openImportedObservation = useCallback((job: JobRecord) => {
    followJob(job.id, "input");
    //keep intended reduction host through reload
    const importedExecution = isNewObservationPath(window.location.pathname)
      ? requestedExecution(window.location.search) : DEFAULT_REDUCTION_EXECUTION;
    if (user) saveExecutionChoice(user.id, job.id, importedExecution);
    setExecutionChoices(current => ({ ...current, [job.id]: importedExecution }));
    setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
    if (queueing && addToQueue(job.id, job.target ?? job.sourceName, importedExecution)) { setToast("Added to the auto queue."); return; }
    if (isNewObservationPath(window.location.pathname)) replaceInPlace(`${observationPath(job.id)}?execution=${importedExecution}`);
  }, [user, queueing, addToQueue, setToast, setExecutionChoices, setJobs]);

  const uploadObservation = async (file: File) => {
    track("upload");
    if (!/\.(zip|txt)$/i.test(file.name)) {
      track("invalid_file");
      setToast("Choose a NASA ZIP or an EXOTIC AAVSO report (.txt).");
      return;
    }
    let archive: Awaited<ReturnType<typeof checkBrowserArchive>> = "fits";
    try {
      if (execution === "browser") archive = await checkBrowserArchive(file);
    } catch (error) {
      track("invalid_file");
      setToast(apiErrorMessage(error, "Could not inspect the ZIP metadata. Try again or choose Server."));
      return;
    }
    //only frames get queued, reports refit separately
    const queue = queueing && /\.zip$/i.test(file.name);
    if (archive !== "fits") {
      //check queued files separately
      if (!queue) setExecution("server");
      setToast(archive === "too-large"
        ? "This ZIP expands beyond the browser's 768 MiB limit. Uploading it for server inspection."
        : "This ZIP needs server inspection. Uploading it to the server.");
    }
    if (execution === "browser" && archive === "fits") {
      if (!user) { openSignIn(); return; }
      setUploadProgress(0);
      return stageBrowserUpload(user, file, undefined, setUploadProgress).then(record => {
        followJob(record.id, "input");
        if (queue && addToQueue(record.id, file.name, "browser")) { setToast("Added to the auto queue."); return; }
        if (isNewObservationPath(window.location.pathname)) {
          replaceInPlace(observationPath(record.id));
          void browser.open(record.id).catch(error => { track("inspection_error"); setToast(apiErrorMessage(error, "Could not open this browser observation")); });
        } else setToast("Observation saved in this browser. Open the browser workspace to continue.");
      }).catch(error => { track("upload_error"); setToast(apiErrorMessage(error, "Could not save this observation in the browser")); }).finally(() => setUploadProgress(null));
    }
    setUploadProgress(0);
    let finished = () => {};
    const done = new Promise<void>(resolve => { finished = resolve; });
    const request = new XMLHttpRequest();
    request.open("POST", "/api/jobs");
    request.setRequestHeader("Content-Type", file.name.toLowerCase().endsWith(".txt") ? "text/plain" : "application/zip");
    request.setRequestHeader("X-File-Name", encodeURIComponent(file.name));
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) setUploadProgress(Math.round((event.loaded / event.total) * 100));
    };
    request.onload = () => {
      setUploadProgress(null);
      finished();
      let payload: { job?: JobRecord; error?: string } = {};
      try { payload = JSON.parse(request.responseText) as typeof payload; } catch { /*handled below anyway*/ }
      if (request.status < 200 || request.status >= 300 || !payload.job) {
        track("upload_error");
        setToast(payload.error ?? "Upload failed.");
        return;
      }
      followJob(payload.job.id, "input");
      setJobs((current) => [payload.job!, ...current.filter((job) => job.id !== payload.job!.id)]);
      setExecutionChoices(current => ({ ...current, [payload.job!.id]: "server" }));
      if (user) saveExecutionChoice(user.id, payload.job.id, "server");
      if (queue && addToQueue(payload.job.id, file.name, "server")) { setToast("Added to the auto queue."); return; }
      //upload finish keeps user on other route
      if (isNewObservationPath(window.location.pathname)) replaceInPlace(`${observationPath(payload.job.id)}?execution=server`);
    };
    request.onerror = () => {
      track("upload_error");
      setUploadProgress(null);
      finished();
      setToast("Upload connection interrupted. Try again.");
    };
    request.send(file);
    return done;
  };

  const prepareNew = () => {
    setExecution(DEFAULT_REDUCTION_EXECUTION);
    setCheckoutOpened(uploadProgress !== null);
    setMobileNav(false);
  };

  const beginNew = () => {
    prepareNew();
    pushInPlace("/observations/new");
  };

  const useAnotherZip = () => {
    setExecution(DEFAULT_REDUCTION_EXECUTION);
    setCheckoutOpened(false);
    pushInPlace("/observations/new");
  };

  //remove copies deleted from account elsewhere
  const deletedCopiesChecked = useRef(new Set<string>());
  const browserDiscard = browser.discard;
  const unlistedCopies = loading || !user ? "" : browser.jobs.filter(local => !local.serverMode && !jobs.some(job => job.id === local.id))
    .map(local => local.id).sort().join(",");
  useEffect(() => {
    const ids = unlistedCopies.split(",").filter(id => id && !deletedCopiesChecked.current.has(id));
    if (!ids.length) return;
    for (const id of ids) deletedCopiesChecked.current.add(id);
    const abort = new AbortController();
    void (async () => {
      try {
        const response = await fetch("/api/jobs/deleted", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ids }), signal: AbortSignal.any([abort.signal, AbortSignal.timeout(20_000)]) });
        if (!response.ok) throw new Error("unavailable");
        const { deleted = [] } = await response.json() as { deleted?: string[] };
        for (const id of deleted) {
          if (!ids.includes(id)) continue;
          await browserDiscard(id).catch(() => false);
          clearObservationDrafts(id);
        }
      } catch { for (const id of ids) deletedCopiesChecked.current.delete(id); }
    })();
    return () => abort.abort();
  }, [unlistedCopies, browserDiscard]);

  const requestDeletion = (job: JobRecord) => setDeleteCandidate(job);

  const stopObservation = async (job: JobRecord, remove: boolean, markBadData = false) => {
    //deletion waits only on same observation
    if (removingJobs.current.has(job.id) || (remove ? mutatingJob.current === job.id : jobActionBusy)) return;
    //retry refused deletions for about five minutes
    const deleteOnAccount = async (id: string, badData: boolean): Promise<Response> => {
      for (let attempt = 0; ; attempt += 1) {
        const response = await fetch(`/api/jobs/${encodeURIComponent(id)}${badData ? "?badData=true" : ""}`, { method: "DELETE", signal: AbortSignal.timeout(60_000) });
        if (response.status !== 503 || attempt >= 8) return response;
        await response.body?.cancel();
        await new Promise(resolve => setTimeout(resolve, Math.min(60_000, 5_000 * 2 ** attempt)));
      }
    };
    const leavePage = () => {
      if (window.location.pathname !== observationPath(job.id)) return;
      //picker and upload form share new route
      setCheckoutOpened(false);
      replaceInPlace(job.progress >= 19 ? "/observations" : "/observations/new");
    };
    let removed = false;
    const finishDeletion = () => {
      removed = true;
      clearObservationDrafts(job.id);
      setJobs(current => current.filter(item => item.id !== job.id));
      changeQueue(list => list.some(item => item.id === job.id) ? list.filter(item => item.id !== job.id) : list);
    };
    if (remove) {
      //hidden now, removal finishes in background
      removingJobs.current.add(job.id);
      setHiddenJobs(current => new Set(current).add(job.id));
      setDeleteCandidate(current => current?.id === job.id ? null : current);
      leavePage();
    } else {
      setJobAction("cancelling");
      mutatingJob.current = job.id;
    }
    try {
      await browser.cancelPrefetch(job.id);
      let workspace = browser.workspace;
      const local = browser.jobs.find(item => item.id === job.id && !item.serverMode);
      const serverJob = jobs.find(item => item.id === job.id);
      const runningOnServer = Boolean(serverJob && !serverJob.execution && ["uploading", "queued", "running", "deleting"].includes(serverJob.state));
      //offloaded runs have nothing to stop
      const offloaded = !local && serverJob?.state === "ready" && job.state === "ready" && job.execution?.runtime === "browser"
        && observationStop(job, queueItems.find(item => item.id === job.id)) === "bad data";
      if (remove && !runningOnServer && (offloaded || ["succeeded", "failed", "cancelled"].includes(job.state)) && !workspace?.isBusy(job.id)
          && (local || job.execution?.runtime === "browser")) {
        //stop outstanding sync before deletion
        if (serverJob && ["queued", "running", "uploading"].includes(serverJob.state)) {
          const stopped = await browser.stop(job.id);
          if (!stopped) throw new Error("The run was stopped in its other tab. Delete it from that tab.");
        }
        if (serverJob) {
          const response = await deleteOnAccount(job.id, markBadData);
          if (response.status === 404) await response.body?.cancel();
          else if (!(await readApiResponse<{ removed?: boolean }>(response, "Could not delete this observation"))?.removed) throw new Error("The worker did not confirm this action.");
        }
        //remove browser copy in background
        const discarding = local ? browser.discard(job.id) : Promise.resolve(true);
        discarding.catch(() => {});
        const localRemoved = await Promise.race([discarding, new Promise<"pending">(resolve => setTimeout(() => resolve("pending"), 15_000))]).catch(() => false);
        finishDeletion();
        setToast(localRemoved === "pending" ? "Run deleted. This browser is still removing its copy."
          : !localRemoved ? "Run deleted. Close its other tab to remove this browser's copy."
          : markBadData && serverJob ? "Run removed. Dataset marked as bad for your account." : "Run deleted.");
        return;
      }
      if (!runningOnServer && (local || job.execution?.runtime === "browser" || browserView && workspace?.isBusy(job.id))) {
        workspace = await browser.stop(job.id);
        if (!workspace && remove) throw new Error("The run was stopped in its open tab. Remove the upload from that tab.");
        if (!remove) { setToast("Reduction stopped. You can edit and restart."); return; }
        if (jobs.some(item => item.id === job.id)) {
          const response = await deleteOnAccount(job.id, markBadData);
          if (response.status === 404) await response.body?.cancel();
          else await readApiResponse(response, "Could not delete this observation");
        }
        if (workspace?.jobs.has(job.id)) await readApiResponse(await workspace.fetch(`/api/jobs/${job.id}`, { method: "DELETE" }), "Could not remove the saved observation");
        finishDeletion();
        setToast(job.progress >= 19 ? "Run deleted." : "Upload removed.");
        return;
      }
      const response = remove ? await deleteOnAccount(job.id, markBadData)
        : await fetch(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: "POST", signal: AbortSignal.timeout(60_000) });
      const payload = await readApiResponse<{ job?: JobRecord; removed?: boolean }>(response, remove ? "Could not delete this observation" : "Could not cancel the reduction");
      if (remove && payload?.removed) {
        finishDeletion();
        setToast(markBadData ? "Run removed. Dataset marked as bad for your account." : job.progress >= 19 ? "Run deleted." : "Upload removed.");
      } else if (payload?.job) {
        const updated = payload.job;
        setJobs((current) => current.map((item) => item.id === updated.id ? updated : item));
        setToast("Reduction stopped. You can edit and restart.");
      } else {
        throw new Error("The worker did not confirm this action.");
      }
    } catch (error) {
      const message = apiErrorMessage(error, remove ? "Could not delete this observation" : "Could not stop this observation");
      //name the failed deletion
      setToast(remove ? `${job.target ?? job.sourceName}: ${message}` : message);
    } finally {
      if (!remove) {
        mutatingJob.current = null;
        setJobAction(null);
      } else if (!removed) {
        //restore row if not deleted
        removingJobs.current.delete(job.id);
        setHiddenJobs(current => { const next = new Set(current); next.delete(job.id); return next; });
      }
    }
  };

  //account record becomes the only copy
  const reopenObservation = async (job: JobRecord) => {
    if (jobActionBusy) return;
    setJobAction("retrying");
    mutatingJob.current = job.id;
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(job.id)}/reopen`, { method: "POST", signal: AbortSignal.timeout(60_000) });
      const updated = (await readApiResponse<{ job?: JobRecord }>(response, "Could not reopen this observation"))?.job;
      if (!updated) throw new Error("Could not reopen this observation.");
      if (browser.jobs.some(item => item.id === job.id && !item.serverMode)) {
        const discarding = browser.discard(job.id);
        discarding.catch(() => {});
        await Promise.race([discarding, new Promise(resolve => setTimeout(resolve, 15_000))]).catch(() => {});
      }
      setJobs(current => current.map(item => item.id === updated.id ? updated : item));
      setToast("Reopened. Check the settings and start EXOTIC again.");
    } catch (error) {
      setToast(apiErrorMessage(error, "Could not reopen this observation"));
    } finally {
      mutatingJob.current = null;
      setJobAction(null);
    }
  };

  const flagArchiveOnDelete = (job: JobRecord) => {
    if (!isArchiveSource(job.sourceName)) return false;
    const item = queueItems.find(entry => entry.id === job.id);
    if (!item || autoOutcome(item) !== "bad") return true;
    return !item.exhausted && !item.reviewReason && Boolean(bulkBadData(job, item.bad));
  };
  //delete several observations four at a time
  const deleteObservations = (targets: JobRecord[]) => {
    const waiting = targets.filter(job => !removingJobs.current.has(job.id) && mutatingJob.current !== job.id);
    if (!waiting.length) return;
    setHiddenJobs(current => { const next = new Set(current); for (const job of waiting) next.add(job.id); return next; });
    const lane = async () => { for (let job = waiting.shift(); job; job = waiting.shift()) await stopObservation(job, true, flagArchiveOnDelete(job)); };
    for (let lanes = Math.min(4, waiting.length); lanes > 0; lanes--) void lane();
  };

  const retryObservation = async (job: JobRecord) => {
    if (jobActionBusy || mutatingJob.current) return;
    mutatingJob.current = job.id;
    setJobAction("retrying");
    try {
      const transport = !archiveImportNeedsServer(job) && browserView && browser.workspace ? browser.workspace.fetch : fetch;
      const response = await transport(`/api/jobs/${encodeURIComponent(job.id)}/retry`, { method: "POST" });
      const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not retry this observation");
      if (!payload.job) throw new Error("Could not retry this observation.");
      setJobs((current) => current.map((item) => item.id === payload.job!.id ? payload.job! : item));
    } catch (error) {
      setToast(apiErrorMessage(error, "Could not retry this observation"));
    } finally {
      mutatingJob.current = null;
      setJobAction(null);
    }
  };

  const prepareDataUpload = () => {
    setCheckoutOpened(true);
    if (pathname === PUBLIC_ARCHIVE_PATH) pushInPlace("/observations/new");
  };

  const startReadyJob = async (job: JobRecord, selection: ReductionSelection | RefitSelection) => {
    const refit = "revision" in selection;
    const response = await fetch(`/api/jobs/${job.id}/${refit ? "refit" : "run"}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(refit ? { settings: selection } : { selection }),
    });
    const payload = await readApiResponse<{ job?: JobRecord }>(response, "Could not start EXOTIC");
    if (!payload.job) throw new Error("Could not start EXOTIC.");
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

  const connectedJobState = String(activeJob?.state ?? "");
  const connectedAavso = async () => {
    const account = await loadAccount();
    setConnectOpen(false);
    setSubmissionPreparation("idle");
    const pending = pendingConnectedSubmission.current;
    const reviewed = pending?.job;
    const resumeId = reviewed?.id;
    pendingConnectedSubmission.current = null;
    const resumeJob = resumeId ? account.jobs.find(job => job.id === resumeId) ?? (account.user?.id === user?.id ? browser.workspace?.jobs.get(resumeId) : null) : null;
    const canResume = pending?.retryOf
      ? resumeJob?.submission?.state === "uncertain" && (resumeJob.submission.attemptId ?? resumeJob.submission.attemptedAt) === pending.retryOf
      : !["submitted", "submitting", "uncertain"].includes(resumeJob?.submission?.state ?? "");
    if (resumeJob?.state === "succeeded" && account.user?.id === user?.id && canResume) {
      if (resumeJob.artifacts.find(a => a.kind === "report")?.sha256 !== reviewed?.artifacts.find(a => a.kind === "report")?.sha256) {
        setToast("The report changed. Review the updated light curve before submitting.");
        return;
      }
      await openSubmission(resumeJob, account.user?.observerCode, pending?.retryOf);
      return;
    }
    if (connectedJobState === "ready") {
      setToast("AAVSO connected. Review your stars and frames before starting EXOTIC.");
    } else if (connectedJobState === "succeeded") {
      setSubmissionError("");
      setSubmissionOpen(null);
      setToast("AAVSO connected. You can submit your observation.");
    } else {
      setToast("AAVSO connected.");
    }
  };


  const openSubmission = async (job: JobRecord, connectedObserverCode?: string | null, retryOf?: string) => {
    if (job.submission?.state === "submitting" || submissionBusy && submissionJobId === job.id) {
      if (job.submission?.state === "submitting") setReloadCheckJobId(job.id);
      setSubmissionOpen(job.id);
      return;
    }
    if (submissionConnectionCheck.current || submissionBusy || recheckStarting.current) return;
    if (!connectedObserverCode) track("submit");
    if (retryOf) reloadRechecks.current.delete(job.id);
    const report = job.artifacts.find((artifact) => artifact.kind === "report");
    const images = job.artifacts.filter((artifact) => artifact.kind === "plot" || artifact.kind === "image").slice(0, 3);
    if (!report || !images.length) {
      track("prepare_error");
      setToast("EXOTIC did not produce a complete AAVSO package.");
      return;
    }
    if (!(connectedObserverCode ?? user?.observerCode)) {
      pendingConnectedSubmission.current = { job, retryOf };
      setConnectOpen(true);
      setToast("Connect AAVSO before submitting.");
      return;
    }
    const controller = new AbortController();
    submissionConnectionCheck.current = controller;
    setSubmissionChecking(false);
    setSubmissionError("");
    const progress = (percent: number, message: string) => setSubmissionProgress({ percent, message, active: true });
    progress(1, "Checking your AAVSO connection");
    setSubmissionPreparation("connecting");
    setSubmissionOpen(job.id);
    setToast("");
    let context = "Could not check the AAVSO connection";
    try {
      const local = browser.workspace?.jobs.get(job.id);
      if (local && !local.synced) {
        context = "Could not save reduction results";
        progress(1, "Saving reduction results to your account");
        await browser.workspace!.syncResults(local);
        if (controller.signal.aborted) return;
        if (!local.synced) throw new Error(local.syncError || "Save the results before submitting.");
        context = "Could not check the AAVSO connection";
        progress(1, "Checking your AAVSO connection");
      }
      const warmed = warmConnection.current;
      const key = JSON.stringify([user?.id, connectedObserverCode ?? user?.observerCode, job.id]);
      const connected = warmed?.key === key && !warmed.freshness.aborted && await warmed.result;
      if (controller.signal.aborted) return;
      const status = connected ? "connected" : await waitForSubmissionConnection(controller.signal, progress);
      if (controller.signal.aborted) return;
      setSubmissionPreparation("idle");
      setSubmissionProgress(null);
      if (status === "sign-in") {
        track("connect_required");
        pendingConnectedSubmission.current = { job, retryOf };
        setSubmissionOpen(null);
        setConnectOpen(true);
        return;
      }
      context = "Could not confirm submission status. Check AAVSO before retrying";
      await submitJob(false, job, retryOf);
    } catch (error) {
      if (controller.signal.aborted) return;
      track("prepare_error");
      const message = apiErrorMessage(error, context);
      setSubmissionPreparation("failed");
      setSubmissionProgress(null);
      setSubmissionError(message);
      setSubmissionOpen(null);
      setToast(message);
      return;
    } finally {
      if (submissionConnectionCheck.current === controller) submissionConnectionCheck.current = null;
    }
  };

  const connectForObservation = (job: JobRecord | null = activeJob) => {
    pendingConnectedSubmission.current = job?.state === "succeeded" ? { job } : null;
    setConnectOpen(true);
  };

  const closeSubmission = () => {
    if (submissionCancellation.current) return;
    submissionConnectionCheck.current?.abort();submissionConnectionCheck.current=null;
    setSubmissionPreparation("idle");
    setSubmissionOpen(null);
    setSubmissionError("");
    if (!submissionBusy) setSubmissionProgress(null);
  };

  const cancelSubmission = async () => {
    if (!activeJob?.submission?.attemptId || !canCancelSubmission || submissionCancellation.current) return;
    const jobId = activeJob.id;
    submissionCancellation.current = true;
    setSubmissionCancelling(true);
    setSubmissionError("");
    type Update = { job?: JobRecord; progress?: SubmissionProgress; error?: string };
    const applyUpdate = (payload: Update) => {
      if (payload.progress) setSubmissionProgress(payload.progress);
      if (!payload.job) return;
      const job = payload.job;
      setJobs(current => [job, ...current.filter(item => item.id !== job.id)]);
      const active = job.submission?.state === "submitting";
      setSubmissionBusy(active);
      if (!active) {
        submissionRun.current++;
        setReloadCheckJobId(current => current === jobId ? null : current);
        setSubmissionOpen(null);
        setToast(job.submission?.message ?? "Submission finished.");
      }
    };
    try {
      const response = await fetch(`/api/jobs/${jobId}/submit`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ attemptId: activeJob.submission.attemptId }),
        signal: AbortSignal.timeout(20_000),
      });
      const payload = await readApiPayload<Update>(response, "Could not cancel submission");
      applyUpdate(payload);
      if (!response.ok) {
        setSubmissionError(payload.error ?? "Cancellation could not be confirmed. Check the submission status.");
        const status = await fetch(`/api/jobs/${jobId}/submit`, { cache: "no-store", signal: AbortSignal.timeout(15_000) });
        applyUpdate(await readApiResponse<Update>(status, "Could not check submission status"));
      }
    } catch {
      setSubmissionError("Cancellation could not be confirmed. Check the submission status.");
    } finally {
      submissionCancellation.current = false;
      setSubmissionCancelling(false);
    }
  };

  const submitJob = async (checking = false, job: JobRecord | null = activeJob, retryOf?: string) => {
    if (!job || submissionBusy) return;
    const jobId = job.id;
    if (!checking) {
      track("send");
      followJob(job.id, "submission", job.submission?.attemptId ?? job.submission?.attemptedAt);
    }
    const run = ++submissionRun.current;
    const saveJob = (job: JobRecord) => {
      if (run !== submissionRun.current) return;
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
      if (state !== "submitted" && state !== "uncertain" && state !== "submitting" && state !== "failed") return false;
      if (state === "submitting" && job) {
        background = true;
        setReloadCheckJobId(job.id);
        return true;
      }
      setSubmissionOpen(null);
      setToast(state === "failed" ? "" : state === "submitted" ? "AAVSO accepted the submission."
        : "Submission outcome unconfirmed. Check AAVSO before retrying.");
      return true;
    };
    let background = false;
    setSubmissionChecking(checking);
    setSubmissionJobId(jobId);
    setSubmissionBusy(true);
    setSubmissionOpen(jobId);
    setSubmissionError("");
    setSubmissionProgress({ percent: 1, message: checking ? "Checking AAVSO for this EXOTIC report" : "Starting submission", active: true });
    try {
      const response = await fetch(`/api/jobs/${jobId}/submit`, {
        method: "POST", signal: AbortSignal.timeout(120_000),
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          consent: !checking,
          check: checking,
          retryOf,
          reportSha256: job.artifacts.find(artifact => artifact.kind === "report")?.sha256,
        }),
      });
      const payload = await readApiPayload<{ job?: JobRecord; error?: string; reconnect?: boolean; reviewRequired?: boolean }>(response, "Could not check submission status");
      if (run !== submissionRun.current) return;
      //slow admission response can arrive late
      const saved = latestJobs.current.find(item => item.id === jobId)?.submission;
      if (payload.job?.submission?.state === "submitting" && saved?.state === "submitted"
        && saved.attemptId && saved.attemptId === payload.job.submission.attemptId) {
        payload.job = { ...payload.job, submission: saved };
      }
      if (payload.job) saveJob(payload.job);
      if (payload.reviewRequired) {
        if (!checking) track("prepare_error");
        setSubmissionOpen(null);
        setToast(payload.error ?? "Review the updated light curve before submitting.");
        return;
      }
      const updated = payload.job ?? (!response.ok ? await refreshSubmission() : null);
      if (run !== submissionRun.current) return;
      if (showSavedOutcome(updated)) {
        if (updated?.submission?.state === "submitted") void loadGallery();
        if (payload.reconnect) setConnectOpen(true);
        return;
      }
      if (!response.ok || !payload?.job) {
        if (!checking) track(payload?.reconnect ? "connect_required" : "submission_error");
        if (payload?.reconnect) {
          setSubmissionOpen(null);
          setConnectOpen(true);
          return;
        }
        setSubmissionOpen(null);
        setSubmissionError(payload?.error ?? "Submission status unavailable. Check AAVSO before retrying.");
        setToast(payload?.error ?? "Submission status unavailable. Check AAVSO before retrying.");
        return;
      }
      setSubmissionOpen(null);
      setSubmissionError("Submission status unavailable. Check AAVSO before retrying.");
      setToast("Submission status unavailable. Check AAVSO before retrying.");
    } catch {
      if (run !== submissionRun.current) return;
      const updated = await refreshSubmission();
      if (run !== submissionRun.current) return;
      if (!showSavedOutcome(updated)) { if (!checking) track("unconfirmed"); setSubmissionOpen(null); setSubmissionError("Submission status unavailable. Check AAVSO before retrying."); setToast("Submission status unavailable. Check AAVSO before retrying."); }
      else if (updated?.submission?.state === "submitted") void loadGallery();
    } finally {
      if (!background && run === submissionRun.current) setSubmissionBusy(false);
    }
  };

  const retrySubmission = (job: JobRecord) => {
    if (job.submission?.state !== "uncertain") return;
    const retryOf = job.submission.attemptId ?? job.submission.attemptedAt;
    if (!retryOf) { setToast("Reload this observation to review the latest submission."); return; }
    return openSubmission(job, undefined, retryOf);
  };

  const displayedJob = browserView ? browserJob ?? activeJob : activeJob;
  const receiptAttempt = submissionProgress?.upload_acknowledged ? submissionProgress.attempt_id : null;
  const workbenchJob = displayedJob?.submission?.state === "submitting" && receiptAttempt && receiptAttempt === displayedJob.submission.attemptId
    ? { ...displayedJob, submission: { ...displayedJob.submission, message: "AAVSO accepted the upload. Confirming the receipt…" } }
    : displayedJob;
  const deleteOne = (job: JobRecord) => void stopObservation(job, true, flagArchiveOnDelete(job));
  const submissionPipeline: SubmissionPipeline = { submit: openSubmission, busy: submissionBusy || submissionPreparation === "connecting", progress: submissionProgress, error: submissionError, connectOpen };
  const submitted = (job: JobRecord) => { setJobs(current => current.map(item => item.id === job.id ? job : item)); if (job.submission?.state === "submitted") void loadGallery(); };
  const pages: Record<View, React.ReactNode> = {
    observations: <ObservationsIndex loading={loading} user={user} jobs={visibleJobs} submitSlot={setSubmitSlot}
      browserJobIds={browser.jobs.filter(job => !job.serverMode).map(job => job.id)} onNew={beginNew} onSignIn={openSignIn}
      onDelete={deleteOne} onDeleteAll={deleteObservations} onReconnect={() => setConnectOpen(true)} />,
    workbench: routeJobId && (loading || (user && !activeJob))
      ? <div className="product-page page-enter"><header className="page-head"><h1>Observation</h1></header><section className="records-empty records-empty--message" aria-live="polite">
          {observationError?.id === routeJobId && !loading
            ? <><div><strong>Observation unavailable</strong><p>{observationError.message}</p><Link className="text-button" href="/observations">Back to observations<NavigationProgress /></Link></div><button className="secondary-button" onClick={() => setObservationAttempt(attempt => attempt + 1)}>Try again</button></>
            : <strong><LoaderCircle className="spin" /> Loading observation</strong>}
        </section></div>
      : <Workbench awaitingExecutionChoice={awaitingLocalChoice} inputRecovery={accountJob && recoverInputs ? <ObservationInputRecovery key={accountJob.id} job={accountJob} checking={inputs.checking} inputs={inputs.inputs} error={inputs.error} onRetry={() => void inputs.refresh()} onRestored={job => { setJobs(current => current.map(item => item.id === job.id ? job : item)); setExecutionChoices(current => ({ ...current, [job.id]: "server" })); }} /> : undefined} displayedExecution={browserView && browser.workspace && routeJobId ? browser.workspace.executionLocation(routeJobId) : currentExecution} browserView={browserView} operationBusy={reviewActivity || Boolean(browserJob && browser.workspace?.isBusy(browserJob.id))} onActivity={setReviewActivity} browserContent={<BrowserObservationWorkspace key={routeJobId} jobId={routeJobId} workspace={browser.workspace} job={browserJob} error={browser.error} requiresServer={browser.requiresServer} openingMessage={browser.openingMessage} waitingForLock={browser.waitingForLock} onTakeControl={() => routeJobId ? browser.takeControl(routeJobId) : Promise.resolve()} awaitingChoice={awaitingLocalChoice} preparation={routeJobId ? browser.preparation[routeJobId] : undefined} onOpenLocal={() => void chooseExecution("browser")} onServer={() => void chooseExecution("server")} onRetry={() => { if (routeJobId) void browser.open(routeJobId).catch(() => {}); }} onSynced={() => void loadAccount()} renderStage={(local, controls) => <ObservationStage local job={local} observerCode={user?.observerCode ?? null} disabled={jobActionBusy || controls.busy} onConnect={() => connectForObservation(local)} onStart={controls.start} onRetry={controls.retry} onEdit={controls.retry} onReset={useAnotherZip} onSubmit={() => void openSubmission(local)} onRetrySubmission={() => void retrySubmission(local)} onCheckSubmission={() => void submitJob(true)} checkingSubmission={submissionBusy} submissionJobId={submissionJobId} />} />} execution={currentExecution} onExecution={value => void chooseExecution(value)} archiveView={pathname === PUBLIC_ARCHIVE_PATH} onImported={openImportedObservation} queueing={queueing} picks={picks} queue={<AutoQueueStatus userId={user?.id} jobs={visibleJobs} away />} user={user} job={workbenchJob} uploadProgress={uploadProgress} checkoutOpened={checkoutOpened} jobAction={jobAction} onDelete={requestDeletion} onReopen={job => void reopenObservation(job)} canReopen={job => jobs.some(item => item.id === job.id)} onStop={(job, remove) => { if (remove) requestDeletion(job); else void stopObservation(job, false); }} onCheckout={() => { track("nasa"); prepareDataUpload(); }} onBrowse={() => { track("browse"); setCheckoutOpened(false); }} onHaveData={() => { track("zip_choice"); prepareDataUpload(); }} onSignIn={openSignIn} onUpload={uploadObservation} onRetry={(job) => void retryObservation(job)} onReset={useAnotherZip} onConnect={() => connectForObservation()} onStart={beginReduction} onSubmit={openSubmission} onRetrySubmission={retrySubmission} onCheckSubmission={() => void submitJob(true)} checkingSubmission={submissionBusy} submissionJobId={submissionJobId} />,
    // Only the private server page can mount this workspace.
    roman: null,
    gallery: pathname === "/gallery/leaderboard" ? <div className="product-page page-enter">
      <header className="page-head"><h1>Leaderboard</h1></header>
      <GalleryTabs section="leaderboard" />
      {user && <AutoQueueStatus userId={user.id} jobs={visibleJobs} away />}
      <ObserverLeaderboard ownCode={user?.observerCode} />
    </div> : <Gallery open={loadGallery} contributions={contributions} ownCode={user?.observerCode} loading={galleryLoading} error={galleryError} onRetry={() => void loadGallery()}
      autoStatus={user ? <AutoQueueStatus userId={user.id} jobs={visibleJobs} away /> : null} />,
    settings: <Settings user={user} onConnect={() => setConnectOpen(true)} onSignIn={openSignIn} onSignOut={signOut} onNameSaved={savedName}
      autoStatus={user ? <AutoQueueStatus userId={user.id} jobs={visibleJobs} away /> : null} />,
  };

  return (
    <div className="app-shell">
      <JobActivity jobs={visibleJobs} signedIn={Boolean(user)} choosing={Boolean(user && isNewObservationPath(pathname))} />
      <AutoWatchdog user={user} jobs={listedJobs} browserJobs={listedBrowserJobs} />
      {user?.observerCode && <SubmitAll jobs={submitAllJobs(visibleJobs, jobs)} observerCode={user.observerCode} onUpdated={submitted} pipeline={submissionPipeline} onDelete={deleteOne} slot={submitSlot} />}
      <AutoQueueRunner user={user} removing={hiddenJobs} jobs={listedJobs} browserJobs={listedBrowserJobs} visible={visibleJobs} loaded={!loading && browser.savedLoaded} executionFor={queueExecution} onImported={adoptQueuedImport} onChanged={job => setJobs(current => current.map(item => item.id === job.id ? job : item))}
        acquire={browser.acquire} release={browser.release} offload={browser.offload} viewing={routeJobId} startServer={startReadyJob} prepare={browser.prepare} openingProgress={browser.openingProgress} />
      <header className="site-header">
        <div className="workspace-brand">
          <Link className="brand-button" href="/" aria-label="Exoplanet World home"><Wordmark /><NavigationProgress /></Link>
        </div>
        <nav className="site-nav" aria-label="Main navigation">
          <NavItem inPlace pinned active={view === "observations"} href="/observations">Observations</NavItem>
          <NavItem inPlace repeated active={view === "workbench"} href="/observations/new" onIntent={prepareArchive} onNavigate={prepareNew}>New reductions</NavItem>
          <NavItem active={view === "gallery"} href="/gallery">Gallery</NavItem>
          <NavItem inPlace repeated active={view === "settings"} href="/settings">Settings</NavItem>
        </nav>
        <div className="header-actions">
          <button className="mobile-trigger" onClick={() => setMobileNav(true)} aria-label="Open navigation"><Menu /></button>
          <a className="icon-button" href="https://science.nasa.gov/citizen-science/exoplanet-watch/how-to-contribute/" target="_blank" rel="noreferrer" aria-label="NASA Exoplanet Watch help"><CircleHelp /></a>
          {user ? <Link className="account-button account-button--active" href="/settings">{user.observerCode ?? "Account"}<NavigationProgress /></Link>
            : <button className="account-button" onClick={openSignIn}>Sign in</button>}
          <Link className="primary-button primary-button--compact header-new" href="/observations/new" aria-label="New reduction" onFocus={prepareArchive} onPointerEnter={prepareArchive} onTouchStart={prepareArchive} onNavigate={prepareNew}><Plus aria-hidden="true" /><span>New reduction</span><NavigationProgress /></Link>
        </div>
      </header>

      {mobileNav && (
        <div className="mobile-drawer">
          <div className="mobile-drawer__head"><Wordmark /><button onClick={() => setMobileNav(false)} aria-label="Close navigation"><X /></button></div>
          <nav aria-label="Mobile navigation">
            <Link href="/gallery" onNavigate={() => setMobileNav(false)}>Gallery<NavigationProgress /></Link>
            <Link href="/settings" onNavigate={() => setMobileNav(false)}>Settings<NavigationProgress /></Link>
          </nav>
          {user ? <Link className="mobile-account" href="/settings" onNavigate={() => setMobileNav(false)}>Account<NavigationProgress /></Link>
            : <button className="mobile-account" onClick={() => { setMobileNav(false); openSignIn(); }}>Sign in</button>}
        </div>
      )}

      <main className="app-main"><ListingPreloadsContext.Provider value={preloads}><DashboardPages.Provider value={{ pages, view, account: { loading, owner: user?.id, onSignIn: openSignIn } }}>{children}</DashboardPages.Provider></ListingPreloadsContext.Provider></main>

      {authOpen && (
        <Modal onClose={() => setAuthOpen(false)}>
          <h2>Sign in with AAVSO</h2>
          <AavsoConnection signIn onConnected={signedInAavso} />
        </Modal>
      )}

      {user && !user.displayName && !authOpen && (
        <Modal>
          <h2>Name for scientific publication</h2>
          <AccountNameForm name={null} autoFocus onSaved={name => { savedName(name); setToast("Name saved."); }}>
            <button type="button" className="text-button" onClick={() => void signOut()}>Sign out</button>
          </AccountNameForm>
        </Modal>
      )}

      {connectOpen && (
        <Modal onClose={() => { pendingConnectedSubmission.current = null; setConnectOpen(false); }}>
          <h2>Connect AAVSO</h2>
          <AavsoConnection autoAdvance={pathname !== "/settings"} jobId={activeJob && ["ready", "succeeded"].includes(activeJob.state) ? activeJob.id : undefined} onConnected={connectedAavso} />
        </Modal>
      )}

      {activeJob && activeJob.submission?.state !== "submitted" && submissionOpen === activeJob.id && (
        <Modal onClose={closeSubmission}>
          <h2>{receiptAttempt && receiptAttempt === activeJob.submission?.attemptId ? "Confirming AAVSO receipt for" : submissionChecking ? "Check AAVSO for" : "Submit"} {activeJob.target ?? "observation"}</h2>
          <p>Observer {user?.observerCode} · {activeJob.telescope}</p>
          {(submissionBusy || submissionPreparation === "connecting") && submissionProgress && (
            <div className="submission-progress">
              {Boolean(submissionProgress.completed?.length) && (
                <ul className="submission-checklist" aria-label="Completed submission steps">
                  {submissionProgress.completed?.map(step => <li key={step}><Check aria-hidden="true" />{step}</li>)}
                </ul>
              )}
              <p className="submission-current" role="status"><LoaderCircle className="spin" aria-hidden="true" />{submissionProgress.message}</p>
            </div>
          )}
          {submissionBusy && submissionProgress?.interaction_required && <AavsoVerification endpoint="/api/aavso/connection/verification" />}
          {submissionError && <p className="field-note field-note--error">{submissionError}{/site|equipment|observing setup|account settings/i.test(submissionError) && <> <a href="https://apps.aavso.org/v2/accounts/settings/sites/" target="_blank" rel="noreferrer">Review AAVSO setup</a></>}</p>}
          {submissionError && <SupportLink jobId={activeJob.id} stage="submission" />}
          <div className="modal-actions"><button className="secondary-button" disabled={submissionCancelling} onClick={canCancelSubmission ? () => void cancelSubmission() : closeSubmission}>{submissionCancelling ? "Cancelling…" : submissionBusy && !canCancelSubmission ? "Close" : "Cancel"}</button>{submissionPreparation==="failed" ? <button className="primary-button" onClick={()=>void openSubmission(activeJob)}>Retry connection</button> : !submissionChecking && !submissionBusy && submissionError && <button className="primary-button" onClick={() => void openSubmission(activeJob)}>Retry submission</button>}</div>
        </Modal>
      )}

      {deleteCandidate && <Modal onClose={() => setDeleteCandidate(null)}>
        <DeleteObservationOptions key={deleteCandidate.id} job={deleteCandidate} busy={false} onCancel={() => setDeleteCandidate(null)} onDelete={markBadData => void stopObservation(deleteCandidate, true, markBadData)} />
      </Modal>}
      {toast && <div className="toast">{toast}</div>}
    </div>
  );
}

//pinned item stays in header
//repeated pages leave bar first
//view already held, opens without server
function NavItem({ children, active, href, pinned = false, repeated = false, inPlace = false, onNavigate, onIntent }: { children: React.ReactNode; active: boolean; href: string; pinned?: boolean; repeated?: boolean; inPlace?: boolean; onNavigate?: () => void; onIntent?: () => void }) {
  return <Link className={`nav-item${active ? " nav-item--active" : ""}${pinned ? " nav-item--pinned" : ""}${repeated ? " nav-item--repeated" : ""}`} href={href} onFocus={onIntent} onPointerEnter={onIntent} aria-current={active ? "page" : undefined} onNavigate={onNavigate}
    onClick={inPlace ? event => { if (navigateInPlace(event, href)) onNavigate?.(); } : undefined}>{children}<NavigationProgress /></Link>;
}

//submit all offers account runs only
export function submitAllJobs(visible: readonly JobRecord[], account: readonly JobRecord[]) {
  const held = new Set(account.map(job => job.id));
  return visible.filter(job => held.has(job.id));
}

function ObservationsIndex({ loading, user, jobs, browserJobIds = [], onDelete, onDeleteAll, onNew, onSignIn, submitSlot }: { loading: boolean; user: User | null; jobs: JobRecord[]; browserJobIds?: string[]; onNew: () => void; onSignIn: () => void;
  onReconnect: () => void; onDelete?: (job: JobRecord) => void;
  //where submit all puts its button
  submitSlot?: (node: HTMLElement | null) => void;
  //deletes every given observation
  onDeleteAll?: (jobs: JobRecord[]) => void }) {
  const [section, setSection] = useState<"archive" | "activity">("activity");
  const [expiryNow, setExpiryNow] = useState(() => Date.now());
  //list queued datasets not imported yet
  const { items: imports, change: changeImports } = useAutoImports(user?.id);
  const picked = imports.length;
  const badImports = imports.filter(item => autoOutcome(item) === "bad");
  const pickedBad = badImports.length;
  const { enabled: auto } = useAutoMode();
  //account says ready while auto mode checks
  const opening = useAutoOpening();
  useEffect(() => {
    const timer = window.setInterval(() => setExpiryNow(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  //running first, then queue in run order
  const { items: queueItems } = useAutoQueue(user?.id);
  const queuePlace = new Map(queueItems.map((item, index) => [item.id, index]));
  const queueById = new Map(queueItems.map(item => [item.id, item]));
  const rank = (job: JobRecord) => ["running", "uploading"].includes(job.state) || opening.has(job.id) || queueById.get(job.id)?.state === "working" ? 0
    : job.state === "queued" || queueById.get(job.id)?.state === "waiting" ? 1 : 2;
  const visible = jobs.filter((job) => job.submission?.state !== "submitted")
    .sort((left, right) => rank(left) - rank(right)
      || (rank(left) < 2 ? (queuePlace.get(left.id) ?? Infinity) - (queuePlace.get(right.id) ?? Infinity) : 0)
      || Date.parse(left.createdAt) - Date.parse(right.createdAt) || left.id.localeCompare(right.id));
  const stops = new Map(visible.map(job => [job.id, opening.has(job.id) ? null : observationStop(job, queueById.get(job.id))]));
  const badRows = visible.filter(job => stops.get(job.id) === "bad data");
  const grouped = auto || queueItems.length > 0 || picked > 0;
  const completed = grouped ? visible.filter(job => job.state === "succeeded" && !autoSavePending(job)
    && job.artifacts?.some(artifact => artifact.kind === "report")) : [];
  const outcomes = new Set(grouped ? [...completed, ...badRows] : []);
  const remaining = visible.filter(job => !outcomes.has(job));
  const badCount = badRows.length + pickedBad;
  //reset confirmation when selection changes
  const badSelection = JSON.stringify([user?.id, badRows.map(job => job.id), badImports.map(item => [item.key, item.addedAt])]);
  const clearBadData = (targets: JobRecord[]) => {
    if (pickedBad) changeImports(list => removeBadImports(list, badImports));
    if (targets.length) onDeleteAll?.(targets);
  };
  const row = (job: JobRecord) => {
    const expiry = inputExpiryLabel(job, expiryNow, browserJobIds.includes(job.id));
    const warmReview = () => { if (job.state === "ready" && allowListingPreload()) void import("./observation-selection").catch(() => {}); };
    const item = queueById.get(job.id);
    const stop = stops.get(job.id);
    const bad = stop === "bad data";
    const diagnostic = badDataReason(job) ?? (job.state === "failed" ? fitIssue(job)?.title ?? null : null);
    const tone = stop === "waiting" ? "queued" : stop ? "failed" : job.state;
    //current server step with frame bar
    const serverStep = ["queued", "running", "uploading"].includes(job.state) && job.execution?.kind !== "local" && !browserJobIds.includes(job.id) ? job.message : "";
    const serverProgress = serverStep ? reductionProgress(serverStep) : null;
    return <Link key={job.id} onFocus={warmReview} onPointerEnter={warmReview} className="observation-row" href={observationPath(job.id)} onClick={event => navigateInPlace(event, observationPath(job.id))}>{opening.has(job.id) && ["ready", "failed", "cancelled"].includes(job.state) ? <span className="job-state job-state--running">running</span>
      : <span className={`job-state job-state--${tone}`} title={diagnostic ?? item?.bad ?? item?.note}>{stop ?? jobStatusLabel(job)}</span>}<div><strong>{job.target ?? job.sourceName}</strong><small>{job.telescope ?? (job.state === "failed" && item?.state === "waiting" ? "Waiting to run again" : ["failed", "cancelled"].includes(job.state) ? "Open for details" : "Waiting for FITS inspection")}</small>{serverStep && <small className="observation-progress" role="status">{serverStep}</small>}
      {serverProgress && <span className="run-meter auto-queue-meter" role="progressbar" aria-label={serverStep} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(serverProgress.percent)}><i style={{ width: `${serverProgress.percent}%` }} /></span>}{user && <AutoQueueRow item={item} enabled={auto} bad={diagnostic} />}{expiry && <small className="observation-expiry" title={job.inputs?.expires_at ? new Date(job.inputs.expires_at * 1000).toLocaleString() : undefined}>{expiry}</small>}</div><span>{job.frameCount ? `${job.frameCount} ${job.sourceName.toLowerCase().endsWith(".txt") ? "measurements" : "frames"}` : ""}</span><time>{new Date(job.createdAt).toLocaleDateString()}</time>{bad && onDelete
      ? <button type="button" className="observation-row__remove observation-row__remove--delete" aria-label={`Delete ${job.target ?? job.sourceName}`} title="Delete"
          onClick={event => { event.preventDefault(); event.stopPropagation(); onDelete(job); }}><Trash2 aria-hidden="true" /></button>
      : <ArrowRight />}<NavigationProgress /></Link>;
  };
  return <div className="product-page page-enter">
    <header className="page-head"><h1>Observations</h1><div className="page-head-actions">{user && <AutoModeSwitch userId={user.id} />}{user && <AutoQueueClear userId={user.id} />}{user && section === "activity" && onDeleteAll && <DeleteBadData key={badSelection} jobs={badRows} count={badCount} onDelete={clearBadData} />}{user?.observerCode && section === "activity" && <span className="submit-all-slot" ref={submitSlot} />}{user?.observerCode && <AavsoSubmissionsLink observerCode={user.observerCode} />}</div></header>
    {user && <div className="record-tabs" role="tablist" aria-label="Observation record type"><button className={section === "activity" ? "active" : ""} onClick={() => setSection("activity")}>Your reductions</button><button className={section === "archive" ? "active" : ""} onClick={() => setSection("archive")}>Submitted</button></div>}
    {user && section === "activity" && <AutoQueueStatus userId={user.id} jobs={jobs} />}
    {loading ? <section className="records-empty"><LoaderCircle className="spin" /><strong>Loading observations</strong></section>
      : !user ? <section className="records-empty records-empty--message"><strong>Sign in with AAVSO to see your observations</strong><button className="secondary-button" onClick={onSignIn}>Sign in</button></section>
      : section === "archive" ? <AccountSubmittedObservations key={user.id} jobs={jobs} />
      : !visible.length && !picked ? <section className="records-empty records-empty--message"><strong>No active reductions</strong><button className="secondary-button" onClick={onNew}>Start a reduction <ArrowRight /></button></section>
      : <>
        {(remaining.length > 0 || picked > pickedBad) && <section className="observation-list">
          {remaining.map(row)}<AutoPickRows userId={user.id} badOnly={false} />
        </section>}
        {completed.length > 0 && <section aria-labelledby="completed-runs">
          <h2 className="observation-outcome" id="completed-runs">Completed ({completed.length})</h2>
          <div className="observation-list">{completed.map(row)}</div>
        </section>}
        {grouped && badCount > 0 && <section aria-labelledby="bad-data-runs">
          <h2 className="observation-outcome" id="bad-data-runs">Bad data ({badCount})</h2>
          <div className="observation-list">{badRows.map(row)}<AutoPickRows userId={user.id} badOnly /></div>
        </section>}
      </>}
  </div>;
}

//delete all bad data after second press
function DeleteBadData({ jobs, count: total, onDelete }: { jobs: JobRecord[]; count: number; onDelete: (jobs: JobRecord[]) => void }) {
  const [confirming, setConfirming] = useState(false);
  if (!total) return null;
  const count = total.toLocaleString();
  if (!confirming) return <button type="button" className="secondary-button" onClick={() => setConfirming(true)}><Trash2 aria-hidden="true" />Delete bad data ({count})</button>;
  return <span className="page-head-confirm" role="group" aria-label={`Delete ${count} bad-data ${total === 1 ? "observation" : "observations"}?`}>
    <button type="button" className="secondary-button page-head-confirm__delete" onClick={() => { setConfirming(false); onDelete(jobs); }}>Delete {count}</button>
    <button type="button" className="text-button" onClick={() => setConfirming(false)}>Keep</button>
  </span>;
}

function Workbench({ awaitingExecutionChoice = false, inputRecovery, displayedExecution, browserView, operationBusy, onActivity, browserContent, execution, onExecution, archiveView = false, onImported, queueing = false, picks, queue, user, job, uploadProgress, checkoutOpened, jobAction, onDelete, onReopen, canReopen, onStop, onCheckout, onHaveData, onBrowse, onSignIn, onUpload, onRetry, onReset, onConnect, onStart, onSubmit, onRetrySubmission, onCheckSubmission, checkingSubmission, submissionJobId }: { awaitingExecutionChoice?: boolean; inputRecovery?: React.ReactNode; displayedExecution?: ReductionExecution; browserView: boolean; operationBusy: boolean; onActivity: (active: boolean) => void; browserContent: React.ReactNode; execution: ReductionExecution; onExecution: (value: ReductionExecution) => void; archiveView?: boolean; onImported: (job: JobRecord) => void; queueing?: boolean; picks?: import("@/lib/auto-mode").AutoPicks; queue?: React.ReactNode; user: User | null; job: JobRecord | null; uploadProgress: number | null; checkoutOpened: boolean; jobAction: "starting" | "retrying" | "removing" | "cancelling" | null; onDelete: (job: JobRecord) => void; onReopen?: (job: JobRecord) => void; canReopen?: (job: JobRecord) => boolean; onStop: (job: JobRecord, remove: boolean) => void; onCheckout: () => void; onHaveData: () => void; onBrowse: () => void; onSignIn: () => void; onUpload: (file: File) => void | Promise<void>; onRetry: (job: JobRecord) => void; onReset: () => void; onConnect: () => void; onStart: (job: JobRecord, selection: ReductionSelection | RefitSelection) => Promise<void>; onSubmit: (job: JobRecord) => void; onRetrySubmission: (job: JobRecord) => void; onCheckSubmission: () => void; checkingSubmission: boolean; submissionJobId?: string | null }) {
  const jobActionBusy = jobAction !== null;
  const step = !user
    ? 1
    : !job
      ? (archiveView ? 2 : checkoutOpened ? 3 : 2)
      : job.state === "failed" && job.progress < 19 ? 3
        : ["succeeded", "failed", "cancelled"].includes(job.state)
        ? 6
        : job.state === "ready"
          ? 4
          : job.progress >= 19
            ? 5
            : 3;
  const reductionStep = step - 2;
  const executionControl = !awaitingExecutionChoice && job && !archiveImportNeedsServer(job, browserView) && job.state !== "succeeded" && (["ready", "failed", "cancelled"].includes(job.state) || job.progress >= 19)
    ? <ExecutionChoice value={displayedExecution ?? execution} onChange={onExecution} disabled={jobActionBusy || operationBusy || ["queued", "running", "uploading", "deleting"].includes(job.state) || job.submission?.state === "submitting"} />
    : null;
  if (inputRecovery) return <div className="product-page task-page page-enter"><header className="task-head"><h1>{job?.target ?? "Observation"}</h1></header>{inputRecovery}<div className="task-controls"><button className="text-button run-delete" disabled={jobActionBusy} onClick={() => job && onDelete(job)}><Trash2 />Remove observation</button></div></div>;
  //show status only for older observations
  if (job?.execution?.kind === "local" && job.execution.runtime !== "browser" && job.state !== "succeeded") return <div className="product-page task-page page-enter">{executionControl}
    <section className="single-task"><h2>{job.target || job.sourceName}</h2><p>{job.message}</p>
      {job.error && <p className="star-error" role="alert">{apiErrorMessage(new Error(job.error), "This run did not finish")}</p>}</section></div>;
  return (
    <div className="product-page task-page page-enter">
      <header className="task-head"><h1>{job?.state === "succeeded" ? "Submit to AAVSO" : archiveView && !job ? "Public archive" : "New reduction"}</h1>{user && !job && <AutoModeSwitch userId={user.id} />}{reductionStep > 0 && <span>{job?.state === "cancelled" ? "Cancelled" : `Step ${reductionStep} of 4`}</span>}</header>
      {executionControl}
      {user && !job && queue}
      {step === 1 && <section className="single-task"><span className="single-task__icon"><UserRound /></span><h2>Sign in with your AAVSO account</h2><button className="primary-button single-task__action" onClick={onSignIn}><LogIn /> Sign in</button></section>}
      {step === 2 && (archiveView ? <><Link className="text-button archive-back" href="/observations/new" onClick={onBrowse}>Back to request data<NavigationProgress /></Link><PublicArchiveBrowser key={user?.id} onImported={onImported} queueing={queueing} picks={picks} /></> : <RequestStep key={user?.id} queueing={queueing} onCheckout={onCheckout} onHaveData={onHaveData} onBrowse={onBrowse} />)}
      {!browserView && step === 3 && !job && <UploadStep execution={execution} progress={uploadProgress} queueing={queueing} onUpload={onUpload} onCheckout={onCheckout} onBrowse={onBrowse} />}
      <ObservationActivityContext value={onActivity}>{browserView && browserContent}</ObservationActivityContext>
      <ObservationActivityContext value={onActivity}>{!browserView && job && <ObservationStage job={job} userId={user?.id} observerCode={user?.observerCode ?? null} disabled={jobActionBusy} onConnect={onConnect} onStart={selection => onStart(job, selection)} onRetry={() => onRetry(job)} onEdit={() => onStop(job, false)} onReset={onReset} onSubmit={() => void onSubmit(job)} onRetrySubmission={() => void onRetrySubmission(job)} onCheckSubmission={onCheckSubmission} checkingSubmission={checkingSubmission} submissionJobId={submissionJobId} />}</ObservationActivityContext>
      {user && job && ["ready", "succeeded", "failed", "cancelled"].includes(job.state) && (!job.submission || ["failed", "removed"].includes(job.submission.state)) && <div className="task-controls">{job.state === "succeeded" && !/\.txt$/i.test(job.sourceName) && onReopen && canReopen?.(job) && <button className="text-button" disabled={jobActionBusy} title="Opens the review with this run's frames, settings and stars. The new result replaces this one." onClick={() => onReopen(job)}><RefreshCw />Edit and run again</button>}<button className="text-button run-delete" disabled={jobActionBusy} onClick={() => onDelete(job)}><Trash2 />{job.progress < 19 ? "Remove upload" : "Delete run"}</button></div>}
      {user && job && ["queued", "running", "uploading"].includes(job.state) && <div className="task-controls"><button className="text-button" disabled={jobActionBusy} onClick={() => onStop(job, job.progress < 19)}>{jobAction === "removing" || jobAction === "cancelling" ? <LoaderCircle className="spin" /> : job.progress < 19 ? <Trash2 /> : <Square />}{jobAction === "removing" ? "Removing upload…" : jobAction === "cancelling" ? "Stopping…" : job.progress < 19 ? "Remove upload" : "Stop and edit"}</button></div>}
    </div>
  );
}


//nasa requests are manual so auto skips
function RequestStep({ queueing = false, onCheckout, onHaveData, onBrowse }: { queueing?: boolean; onCheckout: () => void; onHaveData: () => void; onBrowse: () => void }) {
  const preloads = useContext(ListingPreloadsContext);
  const warm = useCallback(() => preloads?.warmArchives(), [preloads]);
  useEffect(() => whenIdle(warm), [warm]);
  return <section className="single-task">
    <span className="single-task__icon"><Telescope /></span>
    <h2>Request a dataset</h2>
    <Link className="primary-button single-task__action dataset-source" href={PUBLIC_ARCHIVE_PATH} onTouchStart={warm} onPointerEnter={warm} onFocus={warm} onClick={onBrowse}><FileArchive /> Browse public archive <ArrowRight /><NavigationProgress /></Link>
    {!queueing && <a className="secondary-button single-task__action dataset-source" href={NASA_CHECKOUT_URL} target="_blank" rel="noreferrer" onClick={event => { openNasaCheckout(event); onCheckout(); }}><Telescope /> Request from NASA <ArrowUpRight /></a>}
    <button className="text-button task-skip" onClick={onHaveData}>I have a ZIP or report</button>
    <SubmittedObservationHistory />
  </section>;
}

function UploadStep({ execution, progress, queueing = false, onUpload, onCheckout, onBrowse }: { execution: ReductionExecution; progress: number | null; queueing?: boolean; onUpload: (file: File) => void | Promise<void>; onCheckout: () => void; onBrowse: () => void }) {
  const [dragging, setDragging] = useState(false);
  //auto mode queues several files
  const take = (list: FileList | null | undefined) => {
    const files = Array.from(list ?? []).slice(0, queueing ? undefined : 1);
    void (async () => { for (const file of files) await onUpload(file); })();
  };
  const handle = (event: ChangeEvent<HTMLInputElement>) => {
    take(event.target.files);
    event.target.value = "";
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
    take(event.dataTransfer.files);
  };
  return <section className="single-task single-task--upload"><h2>{progress === null ? "Open a ZIP or refit a report" : execution === "browser" ? "Saving observation" : "Uploading observation"}</h2>{progress === null ? <>{execution === "server" && <p>Server files expire after 6 hours of inactivity. Keep your original.</p>}<label className={dragging ? "task-drop task-drop--active" : "task-drop"} onDragEnter={holdDrop} onDragOver={holdDrop} onDragLeave={leaveDrop} onDrop={drop}><input type="file" accept=".zip,.txt,application/zip,text/plain" multiple={queueing} onChange={handle} /><span><CloudUpload /></span><strong>{dragging ? "Release to upload" : queueing ? "Drop ZIPs here to queue them" : "Drop ZIP or report here"}</strong><small>{queueing ? "or click to choose them" : "or click to choose it"}</small></label><button className="text-button task-skip" onClick={onBrowse}>Back to request data</button>{!queueing && <a className="text-button" href={NASA_CHECKOUT_URL} target="_blank" rel="noreferrer" onClick={event => { openNasaCheckout(event); onCheckout(); }}>Reopen NASA checkout <ArrowUpRight /></a>}</> : <div className="upload-meter"><strong>{progress}%</strong><span><i style={{ width: `${progress}%` }} /></span><small>Keep this page open.</small>{execution === "browser" && <KeepRunningNote activity={{ title: "Saving observation", message: "Reading file", percent: progress }} />}</div>}</section>;
}

function ObservationStage({ local, job, userId, observerCode, disabled, onConnect, onStart, onRetry, onEdit, onReset, onSubmit, onRetrySubmission, onCheckSubmission, checkingSubmission, submissionJobId }: {
  local?: boolean; job: JobRecord; userId?: string; observerCode: string | null; disabled: boolean; onConnect: () => void;
  onStart: (selection: ReductionSelection | RefitSelection) => Promise<void>; onRetry: () => void; onEdit: () => void; onReset: () => void;
  onSubmit: () => void; onRetrySubmission: () => void; onCheckSubmission: () => void; checkingSubmission: boolean; submissionJobId?: string | null;
}) {
  const autoLane = useAutoLane(job.id);
  const reviewable = job.state === "ready" && !job.sourceName.toLowerCase().endsWith(".txt");
  //auto mode drives review on page
  const driving = useAutoDriving(job.id);
  //failed run waits in auto queue
  const autoOn = useAutoMode().enabled;
  const queued = useAutoRetrying(userId).has(job.id) && autoOn;
  const start = async (selection: ReductionSelection | RefitSelection) => {
    track(local ? "run_local" : "run_server");
    followJob(job.id, "run");
    try { await onStart(selection); }
    catch (error) { stopFollowing(job.id); track("start_error"); throw error; }
  };
  //avoid taking same steps twice
  if (reviewable) return <><AutoHost id={job.id} />
    {autoLane?.reviewing && autoLane.headless
      ? <section className="single-task"><span className="single-task__icon"><LoaderCircle className="spin" /></span><h2>Opening review</h2><p role="status">{autoLane.message}</p></section>
      : <>{driving && <p className="auto-queue-note" role="status">Auto mode is taking these steps. <button type="button" className="text-button" onClick={() => releaseAutoItem(driving, job.id)}>Review it myself</button></p>}
        <ObservationSelection key={job.id} job={job} connected={Boolean(observerCode)} disabled={disabled} onConnect={onConnect} onStart={start}
          auto={Boolean(driving)} onAuto={status => { if (driving) reportAutoReview(driving, job.id, status); }} /></>}</>;
  if (job.state === "ready") return <ReportRefit key={job.id} job={job} observerCode={observerCode} disabled={disabled} onStart={start} />;
  if (job.state === "failed") return <FailureStep job={job} disabled={disabled} queued={queued} onRetry={onRetry} onReset={onReset} />;
  if (job.state === "cancelled") return <section className="single-task"><span className="single-task__icon"><Square /></span><h2>Reduction stopped</h2><p>{job.sourceName}</p><button className="primary-button single-task__action" disabled={disabled} onClick={onEdit}>Edit observation</button></section>;
  if (job.state === "succeeded") return <ResultStep job={job} connected={Boolean(observerCode)} onConnect={onConnect} onSubmit={onSubmit} onRetrySubmission={onRetrySubmission} onCheckSubmission={onCheckSubmission} checkingSubmission={checkingSubmission} submissionJobId={submissionJobId} onReset={onReset} />;
  return job.progress >= 19 ? <RunStep job={job} /> : <InspectStep job={job} />;
}

function InspectStep({ job }: { job: JobRecord }) {
  const phase = reductionProgress(job.message);
  const latest = isArchiveSource(job.sourceName) ? latestFrameIndex(job.message) : null;
  const execution = useContext(ExecutionContext);
  return <section className="single-task single-task--run"><span className="single-task__icon"><LoaderCircle className="spin" /></span><h2>{job.message}</h2><p>{job.sourceName}</p>
    {execution === "browser" && <KeepRunningNote activity={{ id: `observation:${job.id}`, title: job.target || job.sourceName, message: job.message, percent: phase?.percent ?? null }} />}
    {phase && <div className="run-progress" key={phase.label}>
      <div className="run-progress__label"><span>{phase.label}</span><span>{phase.percent}%</span></div>
      <div className="run-meter" role="progressbar" aria-label={phase.label}
        aria-valuemin={0} aria-valuemax={100} aria-valuenow={phase.percent} aria-valuetext={job.message}>
        <i style={{ width: `${phase.percent}%` }} />
      </div>
    </div>}
    {latest !== null && <LatestFrame jobId={job.id} frame={latest} />}
  </section>;
}

function RunStep({ job }: { job: JobRecord }) {
  return <ReductionRun job={job} />;
}


function FailureStep({ job, disabled = false, queued = false, onRetry, onReset }: { job: JobRecord; disabled?: boolean; /*auto mode holds it to run again*/ queued?: boolean; onRetry: () => void; onReset: () => void }) {
  if (job.execution?.kind === "local" && job.execution.phase === "syncing" && job.execution.syncError) {
    return <section className="single-task single-task--failure"><span className="micro-label">ACCOUNT SAVE FAILED</span>
      <h2>Results need saving</h2><p>{job.execution.syncError}</p>
      <p>EXOTIC finished in your browser. The tab where it finished retries the save for about 30 minutes; you can also choose “Save results to account” there.</p>
      <SupportLink jobId={job.id} stage="reduction" /></section>;
  }
  const failure = reductionFailure(job);
  //show preliminary fit if final fit stopped
  const preliminary = Boolean(job.error?.includes("predicted mid-transit is outside these frames"));
  //queue reruns unless person must act
  if (queued && !failure.needsUpload && !failure.needsReload) return <section className="single-task"><span className="single-task__icon"><RefreshCw /></span><span className="micro-label">AUTO QUEUE</span>
    <h2>Waiting to run again</h2><p>Auto mode runs this observation again when its turn comes.</p><p>Last attempt: {failure.message}</p>
    <button className="secondary-button single-task__action" disabled={disabled} onClick={onRetry}><RefreshCw /> Run it now</button>
    <Link className="text-button" href="/observations">Observations<NavigationProgress /></Link></section>;
  const details = <section className="single-task single-task--failure"><span className="single-task__icon"><X /></span><span className="micro-label">{failure.needsArchive ? "IMPORT STOPPED" : failure.needsParameters ? "FIT PARAMETERS NEEDED" : job.progress < 19 ? "INSPECTION STOPPED" : "REDUCTION STOPPED"}</span><h2>{failure.title}</h2><p>{failure.message}</p>
    <button className="primary-button single-task__action" disabled={disabled} onClick={failure.needsUpload ? onReset : failure.needsReload ? () => window.location.reload() : onRetry}>{failure.needsUpload ? <CloudUpload /> : <RefreshCw />} {failure.action}</button>
    {failure.needsArchive && <Link className="text-button" href={PUBLIC_ARCHIVE_PATH}>Open archive<NavigationProgress /></Link>}
    <SupportLink jobId={job.id} stage="reduction" />{!failure.needsUpload && <button className="text-button" disabled={disabled} onClick={onReset}>Use another upload</button>}</section>;
  return preliminary ? <><QuickLookCurve key={job.id} jobId={job.id} stopped />{details}</> : details;
}

function ResultStep({ job, connected, onConnect, onSubmit, onRetrySubmission, onCheckSubmission, checkingSubmission, submissionJobId, onReset }: { job: JobRecord; connected: boolean; onConnect: () => void; onSubmit: () => void; onRetrySubmission: () => void; onCheckSubmission: () => void; checkingSubmission: boolean; submissionJobId?: string | null; onReset: () => void }) {
  const resolveArtifact = useContext(ObservationArtifactContext);
  const resultUrl = (artifact: Artifact) => resolveArtifact?.(job.id, artifact.path) ?? artifactUrl(job, artifact);
  const plot = job.artifacts.find((artifact) => artifact.kind === "plot");
  const report = job.artifacts.find((artifact) => artifact.kind === "report");
  const corner = publicGraphs(job.artifacts.map((artifact) => ({ ...artifact, url: resultUrl(artifact) }))).find((item) => item.key === "corner")?.url;
  const graphUrl = plot ? resultUrl(plot) : null;
  const submission = job.artifacts.find((artifact) => artifact.kind === "package");
  const quality = job.quality;
  const aavso = job.submission;
  const submitted = aavso?.state === "submitted";
  const submissionFailed = aavso?.state === "failed";
  const inProgress = aavso?.state === "submitting" || checkingSubmission && submissionJobId === job.id;
  const needsReview = aavso?.state === "uncertain" && !inProgress;
  const submitLabel = submitted ? "Submitted to AAVSO" : inProgress ? aavso?.checking ? "View AAVSO check" : "View submission progress" : connected ? "Submit with AAVSO" : "Connect AAVSO";
  const receiptOnly = awaitingAavsoReceipt(aavso);
  return <section className="result-workspace">
    <div className="result-plot">
      <div className="result-graph">{graphUrl ? <ResultPlot key={graphUrl} url={graphUrl} label="Light curve" target={job.target ?? "observation"} /> : <div className="plot-missing"><FileArchive /> Plot unavailable</div>}</div>
      {corner && <div className="result-graph"><ResultPlot key={corner} url={corner} label="Corner plot" target={job.target ?? "observation"} /></div>}
    </div>
    <div className="result-summary"><span className="micro-label">{job.message === "Corrected light curve" ? "CORRECTED LIGHT CURVE" : "REDUCTION COMPLETE"}</span><h2>{job.target ?? job.sourceName}</h2><dl><div><dt>SNR</dt><dd>{fitSnr(quality)?.toFixed(1) ?? "—"}</dd></div>{quality?.comparisonStar && <div><dt>Comparison star</dt><dd>{quality.comparisonStar.match(/^#\d+/)?.[0] ?? quality.comparisonStar}</dd></div>}<div><dt>Observed</dt><dd>{job.observedAt ?? "—"}</dd></div><div><dt>{job.sourceName.toLowerCase().endsWith(".txt") ? "Measurements" : "Frames"}</dt><dd>{job.frameCount ?? "—"}</dd></div></dl><ResultCaution planet={job.target} transitOutsideFrames={Boolean(quality?.transitOutsideFrames)} reportUrl={report ? resultUrl(report) : null} />{submission && <a className="secondary-button result-download" href={resultUrl(submission)}><Download /> Download package</a>}{connected && !submitted && !inProgress && !receiptOnly && <p className="result-sharing-note">Submitting shares this observation under the <a href="https://aavso.org/gdpr" target="_blank" rel="noreferrer">AAVSO data-sharing terms</a>.</p>}{aavso && <p className={submissionFailed ? "submission-state submission-state--error" : needsReview ? "submission-state submission-state--warning" : "submission-state"} role={submissionFailed ? "alert" : undefined}>{aavso.message}</p>}{job.execution?.kind !== "local" && job.sourceName.startsWith("LCO-") && !submitted && !inProgress && !needsReview && <LcoFilterRefit jobId={job.id} previousError={job.error} />}{needsReview ? (
      <button className="primary-button result-submit" disabled={checkingSubmission}
        onClick={receiptOnly ? onCheckSubmission : onRetrySubmission}>
        {checkingSubmission ? <LoaderCircle className="spin" /> : <RefreshCw />}
        {receiptOnly ? "Check receipt" : "Resubmit"}
      </button>
    ) : <button className="primary-button result-submit" disabled={submitted || checkingSubmission && !inProgress} onClick={inProgress || connected ? onSubmit : onConnect}>{submitted ? <Check /> : inProgress ? <LoaderCircle className="spin" /> : connected ? <Send /> : <Radio />}{submitLabel}</button>}{submitted && aavso.receiptUrl && <a className="text-button submission-record" href={aavso.receiptUrl} target="_blank" rel="noreferrer">View AAVSO record <ArrowUpRight /></a>}{submitted && aavso.receiptUrl && <WithdrawSubmission job={job} />}{(submissionFailed || needsReview) && <SupportLink jobId={job.id} stage="submission" />}<button className="text-button" onClick={onReset}>Start another reduction</button></div>
    <div className="result-geometry"><TransitVisualizer jobId={job.id} planetName={job.target} resultReady /></div>
    <ArtifactList job={job} />
  </section>;
}

function ArtifactList({ job }: { job: JobRecord }) {
  const resolveArtifact = useContext(ObservationArtifactContext);
  const visible = job.artifacts.filter((artifact) => ["plot", "report", "image", "package"].includes(artifact.kind));
  return <div className="artifact-strip">{visible.map((artifact) => <a key={artifact.path} href={resolveArtifact?.(job.id, artifact.path) ?? artifactUrl(job, artifact)} target={artifact.kind === "package" ? undefined : "_blank"} rel="noreferrer"><FileArchive /><span><strong>{artifact.name}</strong><small>{formatBytes(artifact.size)}</small></span><Download /></a>)}</div>;
}

//light curves shown per page, newest first
const GALLERY_PAGE = 12;

function GalleryTabs({ section }: { section: "curves" | "planets" | "leaderboard" }) {
  return <nav className="record-tabs gallery-tabs" aria-label="Gallery sections">
    <Link href="/gallery" className={section === "curves" ? "active" : undefined} aria-current={section === "curves" ? "page" : undefined}>Light curves<NavigationProgress /></Link>
    <Link href="/gallery/planets" className={section === "planets" ? "active" : undefined} aria-current={section === "planets" ? "page" : undefined}>Planets<NavigationProgress /></Link>
    <Link href="/gallery/leaderboard" className={section === "leaderboard" ? "active" : undefined} aria-current={section === "leaderboard" ? "page" : undefined}>Leaderboard<NavigationProgress /></Link>
  </nav>;
}

function Gallery({ open, complete, observer, contributions: loaded, initial, planets: planetIndex, planet, catalog, loading, error, onRetry, ownCode, autoStatus }: { open: (navigation: boolean, serverCards?: GalleryCard[]) => void; ownCode?: string | null;
  /*auto queue banner stays in view*/ autoStatus?: React.ReactNode; observer?: string; contributions: GalleryCard[]; initial?: GalleryCard[]; complete?: boolean; planets?: PlanetIndex; planet?: GalleryPlanetRef; catalog?: GalleryCatalog; loading: boolean; error: string; onRetry: () => void }) {
  useEffect(() => {
    if (planetIndex) return;
    //only index routes supply complete set
    const timer = window.setTimeout(() => open(true, complete && !planet ? initial : undefined), 0);
    return () => window.clearTimeout(timer);
  }, [open, initial, complete, planet, planetIndex]);
  //keep server cards until full list loads
  const contributions = initial?.length && (!loaded.length || (planet ? loading || Boolean(error) : loading && loaded.length < initial.length)) ? initial : loaded;
  const [search,setSearch]=useState(observer ?? "");
  const [resolvedSearch, setResolvedSearch] = useState<{ search: string; aliases: string[] } | null>(null);
  useEffect(() => {
    const name = search.trim();
    if (name.length < 3 || name.length > 80 || !/\d| [b-z]$/.test(name)) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void fetch(`/api/planet-identity?${new URLSearchParams({ name })}`, { signal: controller.signal }).then(async response => {
        if (!response.ok) return;
        const payload = await response.json() as { planets: { aliases: string[] }[] };
        if (!controller.signal.aborted) setResolvedSearch({ search, aliases: payload.planets.flatMap(planet => planet.aliases) });
      }).catch(() => { /*text search works during catalog outages*/ });
    }, 400);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [search]);
  const matches = useCallback((item: PlanetSearch) =>
    observer && search === observer ? item.observerCode === observer
      : matchesGallerySearch(item, search, resolvedSearch?.search === search ? resolvedSearch.aliases : []), [observer, search, resolvedSearch]);
  const groups = useMemo(() => planetIndex ? [] : galleryPlanets(contributions), [contributions, planetIndex]);
  const slugs = useMemo(() => new Map(groups.map(group => [group.key, group.slug])), [groups]);
  const shown = planet && (planet.key ? groups.find(group => group.key === planet.key) : planetBySlug(groups, planet.slug));
  const filtered = useMemo(() => planetIndex ? [] : planet ? shown?.cards ?? [] : search ? contributions.filter(matches) : contributions,
    [planetIndex, planet, shown, search, contributions, matches]);
  //new search restarts at newest 12
  const pageKey = `${planet?.slug ?? planet?.key ?? ""}\n${search}`;
  const [paging, setPaging] = useState({ key: pageKey, count: GALLERY_PAGE });
  const count = paging.key === pageKey ? paging.count : GALLERY_PAGE;
  //fill remaining slots during preview
  const previewSlots = planet || search ? (filtered.length ? 0 : 6) : GALLERY_PAGE;
  const skeletonCount = loading && !complete && !error ? Math.max(0, previewSlots - filtered.length) : 0;
  const cards = useMemo(() => planetIndex ? null : filtered.slice(0, count).map((contribution) => <ContributionCard key={contribution.id} contribution={contribution} own={Boolean(ownCode) && contribution.observerCode === ownCode}
        planetHref={planet || !slugs.has(planetKey(contribution.target)) ? undefined : `/gallery/planets/${slugs.get(planetKey(contribution.target))}`} />),
    [planetIndex, filtered, count, ownCode, planet, slugs]);
  const planetSection = Boolean(planetIndex || planet);
  //planet card carries the page heading
  return <div className="product-page page-enter">{!(planet && shown) && <header className="page-head"><h1>{planet ? `${planet.name ?? "Planet"} light curves` : planetIndex ? "Planets" : "Light curve gallery"}</h1></header>}
    <GalleryTabs section={planetSection ? "planets" : "curves"} />
    {autoStatus}
    {planet ? shown && <><PlanetCard name={planet.name ?? shown.name} entry={catalog?.[shown.key]} lightCurves={shown.cards.length} observers={shown.observers}
        firstObserved={shown.firstObserved} lastObserved={shown.lastObserved} /><PlanetOrbit name={planet.name ?? shown.name} facts={catalog?.[shown.key]?.facts} /><PlanetSectionHeading>Light curves</PlanetSectionHeading></>
      : <label className="archive-search gallery-search"><Search size={16} /><span className="sr-only">Search by observer or planet</span><input type="search" placeholder="Search by observer or planet" value={search} onChange={event=>setSearch(event.target.value)} /></label>}
    {planetIndex ? <PlanetResults initial={planetIndex} matches={search ? matches : undefined} /> : <>
    {error && <p className="field-note field-note--error" role="alert">{error} <button className="text-button" onClick={onRetry}>Retry</button></p>}
    {filtered.length || skeletonCount ? <>
      {skeletonCount > 0 && <p className="sr-only" role="status">Loading light curves</p>}
      <section className="gallery-grid" aria-busy={skeletonCount > 0}>
        {cards}
        {Array.from({length: skeletonCount}, (_, index) => <div key={index} className="gallery-card gallery-card--loading" aria-hidden="true">
          <div className="gallery-card__head"><i /><i /></div><div className="gallery-card__plots" data-loading="" /><div className="gallery-card__body"><i /><i /></div>
        </div>)}
      </section>
      {filtered.length > count && <button type="button" className="secondary-button archive-more" onClick={() => setPaging({ key: pageKey, count: count + GALLERY_PAGE })}>Show more</button>}
    </> : !error && (planet && !shown ? <section className="records-empty records-empty--message"><strong>No light curves for this planet</strong><Link className="secondary-button" href="/gallery/planets">All planets<NavigationProgress /></Link></section>
      : !contributions.length ? <section className="records-empty records-empty--message"><strong>No submitted observations yet</strong></section>
      : <section className="records-empty records-empty--message"><strong>No observations match your search</strong></section>)}
    </>}
  </div>;
}

function PlanetResults({ initial, matches }: { initial: PlanetIndex; matches?: (entry: PlanetSearch) => boolean }) {
  const [attempt, setAttempt] = useState(0);
  const [received, setReceived] = useState<{ source: PlanetIndex; index: PlanetIndex; error?: string }>();
  const current = received?.source === initial ? received : null;
  const index = current?.index ?? initial;
  const problem = current?.error ?? (index.partial ? "Some light curves could not be verified." : "");
  useEffect(() => {
    if (!initial.refreshing && !attempt) return;
    const controller = new AbortController();
    void fetch("/api/gallery?view=planets", { cache: "no-store", signal: controller.signal })
      .then(response => readApiResponse<PlanetIndex>(response, "Could not load the planets"))
      .then(data => {
        if (!controller.signal.aborted) setReceived({ source: initial, index: data });
      }).catch(() => {
        if (!controller.signal.aborted) setReceived({ source: initial, index: initial, error: "Gallery unavailable. Try again shortly." });
      });
    return () => controller.abort();
  }, [initial, attempt]);
  const listed = matches ? index.rows.filter(row => row.terms.some(matches)) : index.rows;
  return <>
    {problem && <p className="field-note field-note--error" role="alert">{problem} <button className="text-button" onClick={() => setAttempt(value => value + 1)}>Retry</button></p>}
    {listed.length ? <PlanetGrid>{listed.map(row => <PlanetCardLink key={row.key} name={row.name} entry={index.catalog[row.key]}
      lightCurves={row.count} href={`/gallery/planets/${row.slug}`} />)}</PlanetGrid>
      : !problem && (index.refreshing ? <section className="records-empty records-empty--message" aria-busy="true"><strong role="status">Loading planets</strong></section>
        : <section className="records-empty records-empty--message"><strong>{index.rows.length ? "No planets match your search" : "No submitted observations yet"}</strong></section>)}
  </>;
}

function ContributionCard({ contribution, planetHref, own = false }: { contribution: GalleryCard; planetHref?: string; own?: boolean }) {
  return <article className="gallery-card">
    <GalleryPlots contribution={contribution} planetHref={planetHref} />
    <div className="gallery-card__body">
      <dl className="gallery-facts">
        <div><dt>SNR</dt><dd>{contribution.fitSnr?.toFixed(1) ?? "—"}</dd></div>
        <div><dt title="Residual scatter: the standard deviation of individual measurements minus the fitted model, as a percentage of median measured brightness.">Scatter (<span className="gallery-facts__sigma">σ</span>)</dt><dd>{contribution.residualScatterPercent != null ? `${contribution.residualScatterPercent.toFixed(2)}%` : "—"}</dd></div>
        <div><dt>Observed</dt><dd>{contribution.observedAt ? <time dateTime={contribution.observedAt}>{contribution.observedAt.slice(0, 10)}</time> : "—"}</dd></div>
        <div><dt>Submitted</dt><dd>{contribution.submittedAt ? <time dateTime={contribution.submittedAt}>{contribution.submittedAt.slice(0, 10)}</time> : "—"}</dd></div>
        <div><dt>Observer</dt><dd>{observerAttribution(contribution)}</dd></div>
      </dl>
      <div className="gallery-card__links"><a href={contribution.receiptUrl} target="_blank" rel="noreferrer">View AAVSO record <ArrowUpRight /></a>
        {own && !contribution.id.startsWith("aavso-") && <Link href={`/observations/${encodeURIComponent(contribution.id)}`}>Open observation <ArrowRight /><NavigationProgress /></Link>}
        {contribution.hasDownload && <a href={`/api/gallery/${encodeURIComponent(contribution.id)}/download`} aria-label={`Download all files for ${contribution.target} as ZIP`}><Download /> Download ZIP</a>}
      </div>
    </div>
  </article>;
}

function AavsoSubmissionsLink({ observerCode }: { observerCode: string }) {
  return <a className="text-button aavso-submissions-link" href={aavsoSubmissionsUrl(observerCode)} target="_blank" rel="noreferrer">Your AAVSO submissions <ArrowUpRight size={14} /></a>;
}

function Settings({ user, onConnect, onSignIn, onSignOut, onNameSaved, autoStatus }: { user: User | null; onConnect: () => void; onSignIn: () => void; onSignOut: () => void; onNameSaved: (name: string) => void; autoStatus?: React.ReactNode }) {
  return <div className="product-page settings-page page-enter">
    <header className="page-head"><h1>Settings</h1></header>
    {autoStatus}
    <div className="settings-layout">
      <div className="settings-main">
        {user && <section className="settings-section" aria-labelledby="name-settings-heading">
          <header className="settings-section-heading"><h2 id="name-settings-heading">Name for scientific publication</h2></header>
          <AccountNameForm key={`name-${user.id}`} name={user.displayName} onSaved={onNameSaved} />
        </section>}
        <section className="settings-section" aria-labelledby="account-settings-heading">
          <header className="settings-section-heading"><UserRound /><h2 id="account-settings-heading">AAVSO account</h2></header>
          {user?.observerCode ? <dl className="settings-identity"><dt>Observer code</dt><dd>{user.observerCode}</dd></dl>
            : <p className="settings-note">{user ? "Connect your AAVSO observer code." : "Sign in with your AAVSO account."}</p>}
          {user?.observerCode && <AavsoSubmissionsLink observerCode={user.observerCode} />}
          <div className="settings-account-actions">
            {user && <button className="secondary-button" onClick={onConnect}>{user.observerCode ? "Manage connection" : "Connect AAVSO"}</button>}
            <button className="secondary-button" onClick={user ? onSignOut : onSignIn}>{user ? <><LogOut /> Sign out</> : "Sign in"}</button>
          </div>
        </section>
      </div>
      <div className="settings-main">
        {user && <AstrometryAccountSettings key={user.id} accountId={user.id} />}
        <aside className="settings-support" aria-labelledby="support-heading">
          <h2 id="support-heading"><Mail size={16} /> Support</h2>
          <a className="settings-email" href="mailto:royvaid@ucsb.edu">royvaid@ucsb.edu <ArrowUpRight size={18} /></a>
        </aside>
      </div>
    </div>
  </div>;
}

//without onClose dialog stays until form finishes
function Modal({ children, onClose }: { children: React.ReactNode; onClose?: () => void }) {
  return <div className="modal-layer" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose?.(); }}><section className="modal" role="dialog" aria-modal="true">{onClose && <button className="modal-close" onClick={onClose} aria-label="Close"><X /></button>}{children}</section></div>;
}

function formatBytes(bytes: number) {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}
