"use client";

import { track } from "@/lib/activity-client";

import { ExecutionContext, ObservationLoadingContext, useObservationActivity, useObservationFetch } from "@/lib/execution-context";
import { ActivityElapsed } from "@/components/activity-elapsed";

import { ComparisonDiagnostics } from "@/components/comparison-diagnostics";
import { ReferenceTargetCheck } from "@/components/reference-target-check";
import { targetCheckIdentity, targetMaskSelection, unmeasurableTarget, type TargetCheckNotice } from "@/lib/target-check";

import { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { ArrowLeft, ArrowRight, FlaskConical, LoaderCircle, Radio, Trash2 } from "lucide-react";
import type { JobRecord } from "@/lib/jobs";
import type { FramePreparation, ObservationReview, ObservationSettings, Pixel, ReductionSelection } from "@/lib/reduction-selection";
import type { FramePreview } from "@/lib/frames";
import { CLOCK_ALLOWANCE_DAYS, exoticMidpoint, predictionOffsetMinutes, publishedTransit as predictPublishedTransit, sequenceTooShort, siblingSummary, siblingTransits, siblingWarning,
  transitBetweenVisits, transitLostToGap, type ExoticEphemeris, type TransitCandidate, type TransitWindowMatch } from "@/lib/transit-window";
import { isArchiveSource } from "@/lib/archive-providers";
import { mayPrefillPlanet, recommendPlanet, restoredPlanetChoice, type PlanetChoice, type PlanetRecommendation } from "@/lib/planet-recommendation";
import type { PlanetIdentity } from "@/lib/planet-identity";
import { planetCatalogKey } from "@/lib/finder-chart";
import { catalogHost, plateSolveActive, solvedTargetPixel, type PlateSolution, type ReferenceActivity } from "@/lib/reference-aids";
import { FramePreviewCache, framePreviewKey } from "@/lib/frame-preview-cache";
import { FramePreviewDiskStorage } from "@/lib/frame-preview-storage";
import { backgroundTimeout } from "@/lib/background-timer";
import { KeepRunningAction, useKeepRunning, type KeepRunningActivity } from "@/components/keep-running";

//keeps background step running in progress window
function BackgroundStep({ activity }: { activity: KeepRunningActivity | null }) {
  useKeepRunning(activity);
  return null;
}
import { pixelsForFrame, type FitsDisplaySettings } from "@/lib/fits-display";
import { FitsFrameViewer } from "@/components/fits-frame-viewer";
import { FramePlayback } from "@/components/frame-playback";
import { ReferenceAids } from "@/components/reference-aids";
import type { SuggestedMarker } from "@/components/comparison-suggestions";
import { FrameReviewList, type FrameReviewFilter } from "@/components/frame-review";
import { FrameReviewConfirmation } from "@/components/frame-review-confirmation";
import { FinderChart } from "@/components/finder-chart";
import finderStyles from "@/components/finder-chart.module.css";
import { apiErrorMessage, detectorGainReview, readApiResponse } from "@/lib/api-response";
import { reviewerOf } from "@/lib/reviewed-by";
import settingStyles from "./observation-settings.module.css";
import { ExclusionSaver, readExclusionDraft, writeExclusionDraft } from "@/lib/frame-exclusion-draft";
import { assignComparisonLabels, comparisonKey, loadReviewDraft, draftFromSelection, restoreReviewSession, saveReviewSession, reviewDraftKey } from "@/lib/observation-review-draft";
import { alignedTransitCoverage, canShowReductionImages, failedLcoAstrometry, frameReviewIndices, frameWarnings, recoverCloudFrames, sampledTransit, transitGainGroup } from "@/lib/frame-review";
import type { AutoQueueItem } from "@/lib/auto-queue";
import { CandidateParameters } from "@/components/candidate-parameters";
import { candidateParametersRequired, isCandidate, validatePlanetParameters } from "@/lib/planet-parameters";
import { EclipsingBinaryNote } from "@/components/result-caution";
import { AutoReview, type AutoDecision, type AutoReviewStatus } from "@/components/auto-review";
import { coresPerObservation } from "@/lib/local-compute-budget";

type Props = {
  localHelper?: boolean;
  job: JobRecord;
  connected: boolean;
  disabled: boolean;
  onConnect: () => void;
  onStart: (selection: ReductionSelection, verifyLcoMotion?: boolean | "catalog") => Promise<void>;
  //auto review takes each step itself
  auto?: boolean;
  //auto queue runs hidden review
  headless?: boolean;
  recoverLiverpool?: boolean;
  recheckFrames?: boolean;
  recovery?: AutoQueueItem["recovery"];
  onAuto?: (status: AutoReviewStatus) => void;
};

//bound every retained exposure including outliers
function missesArchiveTransit(first: number, last: number, ephemeris: ExoticEphemeris, candidate: TransitCandidate, screened: boolean) {
  const { period, tranmid, duration, periodUncertainty, tranmidUncertainty } = ephemeris;
  const { status, windows } = candidate;
  if (ephemeris.published !== undefined || !duration || !periodUncertainty || !tranmidUncertainty
      || !(tranmid > 2400000 && tranmid < 2500000 && duration > 0 && duration / 24 < period / 2
        && periodUncertainty > 0 && tranmidUncertainty > 0)
      || !Array.isArray(windows)) return false;
  if (status === "outside") {
    if (windows.length) return false;
  } else if (status !== "overlap" || !screened || !windows.length || !windows.every(range => Array.isArray(range)
      && range.length === 2 && range.every(Number.isFinite) && range[0] < range[1] && (range[1] < first || range[0] > last))) return false;
  const cycle = Math.floor((first - tranmid) / period);
  const previous = tranmid + cycle * period;
  const margin = duration / 48 + CLOCK_ALLOWANCE_DAYS
    + 35 * (tranmidUncertainty + Math.max(Math.abs(cycle), Math.abs(cycle + 1)) * periodUncertainty);
  return first - previous > margin && previous + period - last > margin;
}

function preferredCentralReference(frames: ObservationReview["frames"], excluded: string[]) {
  const skipped = new Set(excluded);
  const retained = frames.filter(frame => !skipped.has(frame.path) && !frame.error && frame.width > 0 && frame.height > 0);
  if (!retained.length) return null;
  const middle = (retained.length - 1) / 2;
  let best = 0;
  for (let i = 1; i < retained.length; i++) {
    const flagged = Boolean(retained[i].warning || retained[i].uploaded_warning || retained[i].calibration_error);
    const bestFlagged = Boolean(retained[best].warning || retained[best].uploaded_warning || retained[best].calibration_error);
    if (flagged !== bestFlagged ? !flagged : Math.abs(i - middle) < Math.abs(best - middle)) best = i;
  }
  return retained[best].path;
}

function riseReferenceAfterTwilight(frames: ObservationReview["frames"], timed: { path: string; time: string }[], excluded: string[]) {
  const skipped = new Set(excluded);
  if (!frames[0]?.screening?.rise_warning || !skipped.has(frames[0].path)) return null;
  const retained = frames.filter(frame => !skipped.has(frame.path));
  if (retained.length < 3 || frames.some(frame => !frame.screening?.rise_screening || frame.width !== 513 || frame.height !== 513)) return null;
  const times = timed.filter(frame => !skipped.has(frame.path)).map(frame => ({ path: frame.path, ms: Date.parse(frame.time) }));
  if (times.length !== retained.length || times.some((frame, i) => !Number.isFinite(frame.ms) || i > 0 && frame.ms <= times[i - 1].ms)) return null;
  //irregular sampling can bias frame counts
  const middle = (times[0].ms + times[times.length - 1].ms) / 2;
  return times.reduce((best, item) => Math.abs(item.ms - middle) < Math.abs(best.ms - middle) ? item : best).path;
}

export function ObservationSelection({ job, connected, disabled, onConnect, onStart, localHelper = false, auto = false, headless = false, recoverLiverpool = false, recheckFrames = false, recovery, onAuto }: Props) {
  const fetch = useObservationFetch();
  const execution = useContext(ExecutionContext);
  const loadingMessage = useContext(ObservationLoadingContext);
  const [review, setReview] = useState<ObservationReview | null>(null);
  const [settings, setSettings] = useState<ObservationSettings | null>(null);
  const observationPlanet = useRef(job.target);
  const [planetChoice, setPlanetChoice] = useState<PlanetChoice | undefined>();
  const choiceRef = useRef<PlanetChoice | undefined>(undefined);
  const choosePlanet = useCallback((choice: PlanetChoice | undefined) => {
    choiceRef.current = choice; setPlanetChoice(choice);
  }, []);
  const [planetLookup, setPlanetLookup] = useState<{
    query: string; state: "loading" | "timing" | "saved" | "resolved" | "ambiguous" | "unavailable"; planet?: string; choices?: string[]; timingReason?: string; recommendation?: PlanetRecommendation;
  } | null>(null);
  //published transit windows keyed by host
  const timingMatches = useRef(new Map<string, TransitWindowMatch>());
  const [siblingTiming, setSiblingTiming] = useState<{ revision: string; planet: string; match: TransitWindowMatch } | null>(null);
  const siblingsApplied = useRef("");
  //sibling transit check finished for planet
  const [siblingsChecked, setSiblingsChecked] = useState("");
  //times auto mode pressed start
  const [autoStarts, setAutoStarts] = useState(0);
  const [autoSiblings, setAutoSiblings] = useState("");
  const applySiblings = useRef<(timing: { revision: string; planet: string; match: TransitWindowMatch }) => void>(() => {});
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [frameLoadAttempt, setFrameLoadAttempt] = useState(0);
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const [step, setStep] = useState<"frames" | "stars">("frames");
  const [finderCollapsed, setFinderCollapsed] = useState(true);
  const finderSolve = useRef<{ identity: string; active: boolean } | null>(null);
  const [framesReviewed, setFramesReviewed] = useState(false);
  const [index, setIndex] = useState(0);
  const [playbackPauseKey, setPlaybackPauseKey] = useState(0);
  const [playbackActive, setPlaybackActive] = useState(false);
  const [playbackPreloaded, setPlaybackPreloaded] = useState(false);
  const automaticFrame = useRef<number | null>(null);
  const pendingPlaybackSave = useRef<(() => void) | null>(null);
  const [selectedReference, setSelectedReference] = useState<string | null>(null);
  const [realigned, setRealigned] = useState(false);
  const [registering, setRegistering] = useState(false);
  const [replacement, setReplacement] = useState<string | null>(null);
  const [maskApplied, setMaskApplied] = useState(false);
  const [alignment, setAlignment] = useState<{ identity: string; files: Set<string>; timing?: PublishedChoice } | null>(null);
  const exclusionSaver = useRef<ExclusionSaver | null>(null);
  const [exclusionSaving, setExclusionSaving] = useState(false);
  const [exclusionError, setExclusionError] = useState<string | null>(null);
  const [excluded, setExcluded] = useState<string[]>([]);
  const [frameFilter, setFrameFilter] = useState<FrameReviewFilter>("selected");
  const [retainedFlagged, setRetainedFlagged] = useState<number[] | null>(null);
  const [targetInputs, setTargetInputs] = useState<[string, string]>(["", ""]);
  const [comparisonInputs, setComparisonInputs] = useState<[string, string]>(["", ""]);
  const [comparisons, setComparisons] = useState<Pixel[]>([]);
  const [comparisonLabels, setComparisonLabels] = useState<Record<string, string>>({});
  const [referenceActivity, setReferenceActivity] = useState<ReferenceActivity | null>(null);
  const [diagnosticActivity, setDiagnosticActivity] = useState<ReferenceActivity | null>(null);
  useObservationActivity(Boolean(exclusionSaving || step === "stars" && (referenceActivity || diagnosticActivity)));
  const [mode, setMode] = useState<"target" | "comparison">("target");
  const [confirmed, setConfirmed] = useState(false);
  const [targetCheck, setTargetCheck] = useState<{ notice: TargetCheckNotice; warning: TargetCheckNotice | null } | null>(null);
  const [acceptedTargetWarning, setAcceptedTargetWarning] = useState<string | null>(null);
  const receiveTargetCheck = useCallback((notice: TargetCheckNotice) => {
    setTargetCheck(previous => ({ notice, warning: ["warning", "error"].includes(notice.state) ? notice
      : notice.state === "checking" && previous?.notice.identity === notice.identity ? previous.warning : null }));
    if (notice.state === "clear" || notice.state === "not_applicable") setAcceptedTargetWarning(null);
  }, []);
  const [preview, setPreview] = useState<FramePreview | null>(null);
  const [previewView, setPreviewView] = useState("uploaded");
  const displayedSnapshot = useRef<{ preview: FramePreview | null; view: string }>({ preview: null, view: "" });
  const [frameView, setFrameView] = useState<"calibrated" | "uploaded">("calibrated");
  const [framePreparation, setFramePreparation] = useState<FramePreparation | null>(null);
  const [preparationError, setPreparationError] = useState("");
  const [preparationRetry, setPreparationRetry] = useState(0);
  const [preparedReference, setPreparedReference] = useState<FramePreview | null>(null);
  const preparationSnapshot = useRef<FramePreparation | null>(null);
  const preparationWaiters = useRef(new Set<() => void>());
  const [referencePreview, setReferencePreview] = useState<FramePreview | null>(null);
  const [calibrated, setCalibrated] = useState<FramePreview | null>(null);
  const [solution, setSolution] = useState<PlateSolution | null>(null);
  const [suggestedMarkers, setSuggestedMarkers] = useState<SuggestedMarker[]>([]);
  const [frameError, setFrameError] = useState("");
  const [display, setDisplay] = useState<FitsDisplaySettings>({ mode: "auto", limits: null, stretch: "linear", inverted: false, zoom: 1 });
  const cache = useRef(new FramePreviewCache());
  //full sequence on disk, window in memory
  const scrubCache = useRef(new FramePreviewCache(96 * 1024 * 1024, new FramePreviewDiskStorage()));
  //hidden reviews need only display overviews
  const compactReference = auto && headless && execution === "browser";
  const referenceResolution = compactReference ? "preview" : "full";
  const frameResolution = step === "frames" ? "preview" : referenceResolution;
  const inspectDetail = display.zoom > 1;
  const inspectingDetail = useRef(false);
  const previewPanel = useRef<HTMLDivElement>(null);
  const currentFrame = review?.frames[index];
  const preparedCurrent = currentFrame ? framePreparation?.frames[currentFrame.path] : undefined;
  const reductionImagesAvailable = canShowReductionImages(review, preparedCurrent);
  const effectiveFrameView = step === "frames" && review?.frame_preparation && reductionImagesAvailable ? frameView : "uploaded";
  const needsPreparedFrame = effectiveFrameView === "calibrated" && !review?.on_demand_calibration;
  const waitingForCurrentFrame = needsPreparedFrame && !preparedCurrent;
  const preparationRevision = review?.frame_preparation ? review.revision : null;
  const planetName = settings?.planet_name.trim() ?? "";
  const timedFrames = useMemo(() => (review?.frames ?? []).filter(frame => !frame.error && frame.observed_at).map(frame => {
    //review times are utc as isot
    const time = frame.observed_at!;
    return { path: frame.path, time: /(?:Z|[+-]\d\d:\d\d)$/.test(time) ? time : `${time}Z` };
  }), [review?.frames]);
  const planetTimingTimes = useMemo(() => timedFrames.map(frame => frame.time), [timedFrames]);
  const manualParameters = Boolean(settings?.planetary_parameters && !Object.keys(settings.planetary_parameter_sources ?? {}).length);
  //some confirmed planets retain numeric names
  const draftFit = settings?.candidate_parameter_draft;
  const publishedCheck = auto && job.reviewedBy !== "person" && isCandidate(planetName) && !settings?.planetary_parameters
    && draftFit?.loaded && planetCatalogKey(draftFit.planet) === planetCatalogKey(planetName)
    && !draftFit.warnings.some(text => text.includes("false positive"))
    && Object.entries(draftFit.values).every(([key, value]) => value == null || key === "Planet Name" || key === "Host Star Name" || draftFit.sources[key])
    ? `${job.id}\n${review?.revision}\n${planetName}` : "";
  const [numericFit, setNumericFit] = useState<{ key: string; verified: boolean; temporary: boolean } | null>(null);
  useEffect(() => {
    if (!publishedCheck) return;
    const abort = new AbortController();
    void globalThis.fetch(`/api/candidate-parameters?${new URLSearchParams({ name: planetName, auto: "true" })}`,
      { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(50_000)]) })
      .then(async response => {
        const data = await response.json();
        if (abort.signal.aborted) return;
        const verified = response.ok && data.ready === true && typeof data.published === "string"
          && planetCatalogKey(data.published) === planetCatalogKey(planetName);
        setNumericFit({ key: publishedCheck, verified, temporary: !response.ok && (response.status !== 409 || data.temporary !== false) });
      }).catch(() => {
        if (!abort.signal.aborted) setNumericFit({ key: publishedCheck, verified: false, temporary: true });
      });
    return () => abort.abort();
  }, [publishedCheck, planetName]);
  const checkedFit = publishedCheck && numericFit?.key === publishedCheck ? numericFit : null;
  const needsCandidateFit = isCandidate(planetName) && !checkedFit?.verified;
  //published time never applied without choice
  const retainedSpan = useMemo(() => {
    const times = timedFrames.filter(frame => !excluded.includes(frame.path)).map(frame => Date.parse(frame.time) / 86400000 + 2440587.5).filter(Number.isFinite);
    return times.length > 1 ? [Math.min(...times), Math.max(...times)] as const : null;
  }, [timedFrames, excluded]);
  const spanStart = retainedSpan?.[0], spanEnd = retainedSpan?.[1];
  //exotic pairs values from different papers
  type PairedTransit = { midpoint: number; uncertainty: number | null; inside: boolean; searched: number; period: number; periodUncertainty: number | null;
    reference: string | null; url: string | null; periodReference: string | null; tranmidReference: string | null };
  type PublishedChoice = { midpoint: number; uncertainty: number; source: string; label: string; period?: number; periodUncertainty?: number };
  const [publishedTransit, setPublishedTransit] = useState<{ key: string; event: PublishedChoice | null; paired: PairedTransit | null; verifiedEphemeris?: ExoticEphemeris | null } | null>(null);
  const publishedKey = planetName && !needsCandidateFit && spanStart !== undefined && spanEnd !== undefined ? `${planetName}\n${spanStart}\n${spanEnd}` : "";
  useEffect(() => {
    if (!publishedKey || spanStart === undefined || spanEnd === undefined) return;
    const abort = new AbortController();
    void globalThis.fetch(`/api/published-transit?${new URLSearchParams({ planet: planetName, start: String(spanStart), end: String(spanEnd) })}`, { cache: "no-store", signal: AbortSignal.any([abort.signal, AbortSignal.timeout(60_000)]) })
      .then(response => response.ok ? response.json() : null)
      .then((data: { events?: { midpoint: number; uncertainty: number }[]; source?: string; paired?: PairedTransit | null; verifiedEphemeris?: ExoticEphemeris | null } | null) => {
        if (abort.signal.aborted) return;
        const paired = data?.paired ?? null;
        //worker needs time inside frames with uncertainties
        const own = paired && paired.midpoint >= spanStart - .01 && paired.midpoint <= spanEnd + .01 && paired.uncertainty && paired.uncertainty <= 1
          && paired.periodUncertainty && paired.periodUncertainty <= 1 ? paired : null;
        const archive = `${own?.reference ?? "One publication"}, NASA Exoplanet Archive`;
        const found: PublishedChoice | null = data?.events?.length === 1 && data.source
          ? { ...data.events[0], source: data.source, label: `Published TTV forecast, ${data.source}` }
          : own ? { midpoint: own.midpoint, uncertainty: own.uncertainty!, period: own.period, periodUncertainty: own.periodUncertainty!,
            source: own.url ?? "https://exoplanetarchive.ipac.caltech.edu/", label: own.url && archive.length + own.url.length < 198 ? `${archive}, ${own.url}` : archive } : null;
        setPublishedTransit({ key: publishedKey, event: found, paired,
          verifiedEphemeris: Array.isArray(data?.events) && !data.events.length && data.paired === null ? data.verifiedEphemeris : null });
        //drop saved time when it stops matching
        setSettings(current => current?.planet_name.trim() === planetName && current.mid_transit !== undefined && current.mid_transit !== found?.midpoint
          ? { ...current, mid_transit: undefined, mid_transit_uncertainty: undefined, mid_transit_source: undefined, mid_transit_period: undefined, mid_transit_period_uncertainty: undefined } : current);
      }).catch(() => { if (!abort.signal.aborted) setPublishedTransit({ key: publishedKey, event: null, paired: null }); });
    return () => abort.abort();
  }, [publishedKey, planetName, spanStart, spanEnd]);
  const forecastTransit = publishedTransit?.key === publishedKey ? publishedTransit.event : null;
  const pairedTransit = publishedTransit?.key === publishedKey ? publishedTransit.paired : null;
  useLayoutEffect(() => { observationPlanet.current = job.target; }, [job.target]);

  const lookupName = planetChoice?.source === "manual" ? catalogHost(planetName) || planetName
    : review?.settings.planet_name.trim() || job.target?.trim() || "";
  useEffect(() => {
    if (disabled || !review || !lookupName || manualParameters || lookupName.length > 80 || /[\u0000-\u001f\u007f/\\]/.test(lookupName)) return;
    const controller = new AbortController();
    //retry failed lookups with growing waits
    let retry: ReturnType<typeof setTimeout> | undefined, attempt = 0;
    const lookup = () => {
      void (async () => {
        try {
          const response = await fetch(`/api/planet-identity?${new URLSearchParams({ name: lookupName })}`, {
            cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]),
          });
          const payload = await readApiResponse<{ planets: PlanetIdentity[] }>(response, "Could not verify the planet name");
          if (!Array.isArray(payload.planets) || !payload.planets.length
            || payload.planets.some(planet => !planet || typeof planet.name !== "string" || !catalogHost(planet.name))) throw new Error("No verified planet identity");
          if (controller.signal.aborted) return;
          let planets = payload.planets;
          const metadata = review.target_metadata ?? [{ key: "OBJECT", value: review.settings.planet_name }];
          let timing: (TransitWindowMatch & { recommendation?: PlanetRecommendation; planets?: PlanetIdentity[] }) | undefined;
          setPlanetLookup({ query: lookupName, state: "timing", choices: planets.map(planet => planet.name) });
          try {
            const timingResponse = await fetch("/api/planet-transit-window", { method: "POST", headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name: lookupName, times: planetTimingTimes, metadata }), signal: AbortSignal.any([controller.signal, AbortSignal.timeout(35_000)]) });
            timing = await readApiResponse<typeof timing>(timingResponse, "Could not compare predicted transits");
            if (controller.signal.aborted) return;
            if (timing?.planets?.length) planets = timing.planets;
            if (timing && Array.isArray(timing.candidates)) timingMatches.current.set(`${planetCatalogKey(catalogHost(lookupName) || lookupName)}\n${planetTimingTimes.join()}`, timing);
          } catch { if (controller.signal.aborted) return; }
          const recommendation = timing?.recommendation ?? recommendPlanet(planets, metadata, [], planetTimingTimes, timing);
          if (!recommendation || controller.signal.aborted) return;
          const choices = [...new Set(planets.map(planet => planet.name))];
          const savedName = observationPlanet.current?.trim();
          const savedMatch = !choiceRef.current && savedName && catalogHost(savedName) ? planets.find(planet =>
            [planet.name, ...(planet.aliases ?? [])].some(alias => planetCatalogKey(alias) === planetCatalogKey(savedName))) : undefined;
          const proposed = savedMatch?.name ?? recommendation.name;
          if (!recommendation.noTransit && mayPrefillPlanet(choiceRef.current, planetName, planetName)) {
            setSettings(current => {
              if (!current || current.planet_name.trim() !== planetName) return current;
              return { ...current, planet_name: proposed,
                ...(planetCatalogKey(proposed) !== planetCatalogKey(current.planet_name) ? { planetary_parameters: undefined, planetary_parameter_sources: undefined, candidate_parameter_draft: undefined } : {}) };
            });
            choosePlanet({ name: proposed, source: savedMatch ? "manual" : "suggested" }); setConfirmed(false);
          }
          setPlanetLookup({ query: lookupName, state: "resolved", planet: recommendation.name, choices, recommendation });
        } catch {
          if (controller.signal.aborted) return;
          setPlanetLookup({ query: lookupName, state: "unavailable" });
          const wait = [5, 15, 30, 60, 120][attempt++];
          if (wait && choiceRef.current?.source !== "manual" && choiceRef.current?.source !== "confirmed") retry = setTimeout(lookup, wait * 1000);
        }
      })();
    };
    //paced from worker so hidden tabs work
    const cancel = backgroundTimeout(() => { setPlanetLookup({ query: lookupName, state: "loading" }); lookup(); }, 250);
    return () => { controller.abort(); cancel(); clearTimeout(retry); };
    //prefill must not restart the lookup
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetch, job.id, disabled, lookupName, manualParameters, planetTimingTimes, review?.target_metadata, review?.settings.planet_name, choosePlanet]);

  const reviewRevision = review?.revision;
  useEffect(() => {
    const host = catalogHost(planetName);
    if (disabled || !reviewRevision || !host || needsCandidateFit || !planetTimingTimes.length) return;
    const key = `${planetCatalogKey(host)}\n${planetTimingTimes.join()}`;
    const controller = new AbortController();
    const cancel = backgroundTimeout(() => void (async () => {
      try {
        let match = timingMatches.current.get(key);
        if (!match) {
          const response = await fetch("/api/planet-transit-window", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ name: planetName, times: planetTimingTimes }), signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20_000)]) });
          match = await readApiResponse<TransitWindowMatch>(response, "Could not compare predicted transits");
          if (controller.signal.aborted || !Array.isArray(match.candidates)) return;
          timingMatches.current.set(key, match);
        }
        if (!controller.signal.aborted) { setSiblingTiming({ revision: reviewRevision, planet: planetName, match }); setSiblingsChecked(`${reviewRevision}\n${planetName}`); }
      } catch { if (!controller.signal.aborted) setSiblingsChecked(`${reviewRevision}\n${planetName}`); /*other planets windows are advisory*/ }
    })(), 500);
    return () => { controller.abort(); cancel(); };
  }, [fetch, disabled, reviewRevision, planetName, planetTimingTimes, needsCandidateFit]);
  const siblings = useMemo(() => siblingTiming && siblingTiming.revision === reviewRevision && planetCatalogKey(siblingTiming.planet) === planetCatalogKey(planetName)
    ? siblingTransits(siblingTiming.match, siblingTiming.planet, timedFrames) : null, [siblingTiming, reviewRevision, planetName, timedFrames]);
  const transitWarnings = useMemo(() => Object.fromEntries(Object.entries(siblings?.frames ?? {}).map(([path, name]) => [path, siblingWarning(name)])), [siblings]);
  //warn when no midpoint falls in frames
  const ownParameters = settings?.planetary_parameters;
  const ownPeriod = Number(ownParameters?.["Orbital Period (days)"]), ownTranmid = Number(ownParameters?.["Published Mid-Transit Time (BJD-UTC)"]);
  const catalogEphemeris = siblingTiming && planetCatalogKey(siblingTiming.planet) === planetCatalogKey(planetName)
    ? Object.entries(siblingTiming.match.ephemerides ?? {}).find(([name]) => planetCatalogKey(name) === planetCatalogKey(planetName))?.[1] ?? null : null;
  const transitEphemeris = useMemo(() => ownPeriod > 0 && ownTranmid > 0 ? { period: ownPeriod, tranmid: ownTranmid, duration: catalogEphemeris?.duration ?? null }
    : catalogEphemeris ? { period: catalogEphemeris.period, tranmid: catalogEphemeris.tranmid, duration: catalogEphemeris.duration ?? null } : null,
  [ownPeriod, ownTranmid, catalogEphemeris]);
  const keptTimes = useMemo(() => timedFrames.filter(frame => !excluded.includes(frame.path)).map(frame => frame.time), [timedFrames, excluded]);
  //chosen published time replaces predicted midpoint
  const chosenMidTransit = settings?.mid_transit;
  const chosenPeriod = settings?.mid_transit_period;
  const searchEphemeris = useMemo(() => transitEphemeris && chosenMidTransit ? { ...transitEphemeris, tranmid: chosenMidTransit, period: chosenPeriod ?? transitEphemeris.period } : transitEphemeris,
    [transitEphemeris, chosenMidTransit, chosenPeriod]);
  const transitTiming = useMemo(() => exoticMidpoint(keptTimes, searchEphemeris), [keptTimes, searchEphemeris]);
  //few minutes of frames show no transit
  const tooShort = useMemo(() => sequenceTooShort(keptTimes, searchEphemeris), [keptTimes, searchEphemeris]);
  const shortSpan = tooShort ? tooShort.span * 1440 < 90 ? `${Math.max(1, Math.round(tooShort.span * 1440))} minutes` : `${(tooShort.span * 24).toFixed(1)} hours` : "";
  const gap = (days: number) => days < 2 ? `${(days * 24).toFixed(1)} hours` : `${days.toFixed(1)} days`;
  //frames after midpoint still hold transit end
  const transitNote = transitTiming?.partial === "egress"
    ? `The predicted mid-transit of ${planetName} is about ${gap(transitTiming.before)} before these frames, so they cover only the end of the transit.` : "";
  const utcTime = (julian: number) => new Date((julian - 2440587.5) * 86400000).toISOString().slice(11, 16);
  //paired values miss one paper's predicted transit
  const pairing = pairedTransit && !chosenMidTransit && !ownParameters ? pairedTransit : null;
  const pairedSources = pairing ? `the period from ${pairing.periodReference ?? "one publication"} with the transit time from ${pairing.tranmidReference ?? "another"}` : "";
  const transitWarning = tooShort
    ? `These frames span ${shortSpan}; the transit of ${planetName} lasts about ${tooShort.duration.toFixed(1)} hours. That is too short to show the transit against the star’s normal brightness, so EXOTIC has nothing to fit. Use an observation that covers the transit.`
    : pairing && forecastTransit?.period !== undefined
    ? `EXOTIC will search about ${gap(Math.abs(pairing.searched - pairing.midpoint))} ${pairing.searched < pairing.midpoint ? "before" : "after"} this transit: NASA’s entry pairs ${pairedSources}. ${pairing.reference ?? "The publication"}’s own period puts the mid-transit at ${utcTime(pairing.midpoint)} UT, in these frames. Tick “Start EXOTIC’s search at the published time” below.`
    : pairing && spanStart !== undefined && spanEnd !== undefined && (pairing.midpoint < spanStart || pairing.midpoint > spanEnd)
      ? `NASA’s entry pairs ${pairedSources}, so EXOTIC’s predicted time for ${planetName} is one no publication gives. ${pairing.reference ?? "The publication"}’s own period puts the nearest mid-transit about ${gap(pairing.midpoint < spanStart ? spanStart - pairing.midpoint : pairing.midpoint - spanEnd)} ${pairing.midpoint < spanStart ? "before" : "after"} these frames; use an observation that includes it.`
    : !transitTiming || transitTiming.inside || transitTiming.partial === "egress" ? ""
    : transitTiming.partial === "ingress"
      ? `These frames end about ${gap(transitTiming.next)} before the predicted mid-transit of ${planetName}, so they cover only the start of the transit. EXOTIC fits around the previous predicted transit, a full orbit earlier, so it cannot fit this one; use an observation that includes the mid-transit.`
      : `No predicted mid-transit of ${planetName} falls in these frames; the nearest is about ${gap(transitTiming.distance)} ${transitTiming.after ? "after" : "before"} them. EXOTIC fits a transit near its predicted midpoint, so check the planet and its mid-transit time and period, or use an observation taken during a transit.`;
  //auto mode closes observations with no transit
  const transitUnusable: { bad: string; note: string } | null = tooShort
    ? { bad: "Too short for a transit", note: `These frames span ${shortSpan}; the transit of ${planetName} lasts about ${tooShort.duration.toFixed(1)} hours.` }
    : !transitWarning || pairing && forecastTransit?.period !== undefined ? null
    : pairing && spanStart !== undefined && spanEnd !== undefined && (pairing.midpoint < spanStart || pairing.midpoint > spanEnd)
      ? { bad: "No transit in these frames", note: `${pairing.reference ?? "The publication"}’s own period puts the nearest mid-transit about ${gap(pairing.midpoint < spanStart ? spanStart - pairing.midpoint : pairing.midpoint - spanEnd)} ${pairing.midpoint < spanStart ? "before" : "after"} them.` }
    : !transitTiming ? null
    : transitTiming.partial === "ingress"
      ? { bad: "Mid-transit not in these frames", note: `They end about ${gap(transitTiming.next)} before the predicted mid-transit of ${planetName}.` }
      : { bad: "No transit in these frames", note: `The nearest predicted mid-transit of ${planetName} is about ${gap(transitTiming.distance)} ${transitTiming.after ? "after" : "before"} them.` };
  //offset between nasa prediction and published time
  const forecastOffset = predictionOffsetMinutes(transitEphemeris, forecastTransit?.midpoint);

  useLayoutEffect(() => {
    preparationSnapshot.current = framePreparation;
    for (const wake of preparationWaiters.current) wake();
  }, [framePreparation]);
  useLayoutEffect(() => { displayedSnapshot.current = { preview, view: previewView }; }, [preview, previewView]);
  const reviewedFrames = useMemo(() => (review?.frames ?? []).map(item => ({ ...item, ...framePreparation?.frames[item.path] })), [review?.frames, framePreparation?.frames]);
  const centralSoi = auto && job.reviewedBy !== "person" && job.sourceName?.startsWith("NOIRLab-") && review?.noirlab_layout === "soi-567";
  const automaticReference = useMemo(() => !selectedReference && (centralSoi || job.sourceName?.startsWith("MicroObservatory-"))
    ? preferredCentralReference(reviewedFrames, excluded) : null, [selectedReference, centralSoi, job.sourceName, reviewedFrames, excluded]);
  const provisionalReference = registering && !alignment && auto && headless && execution === "browser"
    && recovery === "registration" && job.sourceName?.startsWith("LCO-") && job.reviewedBy !== "person";
  const referencePath = review?.frames.find((item) => item.path === (selectedReference ?? automaticReference) && (provisionalReference || !excluded.includes(item.path)))?.path
    ?? review?.frames.find((item) => !excluded.includes(item.path))?.path;
  const referenceIndex = review?.frames.findIndex(item => item.path === referencePath) ?? -1;
  const referenceKey = review && referenceIndex >= 0 ? framePreviewKey(job.id, review.revision, loadAttempt, referenceIndex, "uploaded", referenceResolution) : "";
  const frameChecksPending = review?.frame_preparation && !["succeeded", "failed"].includes(framePreparation?.state ?? "");
  const enoughMemoryForParallelSolve = typeof navigator !== "undefined" && coresPerObservation() >= 8
    && ((navigator as Navigator & { deviceMemory?: number }).deviceMemory ?? 0) >= 8;
  const freshLiverpool = auto && job.sourceName?.startsWith("Liverpool-") && !selectedReference && !excluded.length
    && !targetInputs.some(Boolean) && !comparisonInputs.some(Boolean) && !comparisons.length;
  const first = reviewedFrames[0];
  //avoid solving an unusable twilight frame
  const deferFirstRise = freshLiverpool && referenceIndex === 0 && first?.width === 513 && first.height === 513
    && review?.settings.filter_name?.startsWith("Liverpool RISE ") && !preparationError
    && (framePreparation?.state === "queued" || framePreparation?.state === "preparing"
      ? framePreparation.completed === 0 || framePreparation.first_rise_failed
      : framePreparation?.state === "succeeded" && first.screening?.rise_warning && first.screening.star_warning);
  const startReferenceWork = step === "stars" || execution !== "browser" || (!deferFirstRise && (!frameChecksPending || enoughMemoryForParallelSolve));
  const reviewVisible = Boolean(review && preview?.frame_review_revision === review.revision && !disabled);
  const navigationIndices = useMemo(() => review?.frames.flatMap((item, i) => excluded.includes(item.path) ? [] : [i]) ?? [], [review, excluded]);

  useEffect(() => {
    const frameCache = cache.current, previews = scrubCache.current;
    return () => { frameCache.clear(); previews.clear(); };
  }, [job.id]);

  const loadFrame = useCallback((frameIndex: number, resolution: "preview" | "full" = frameResolution, view = effectiveFrameView, background = false) => {
    if (!review || !review.frames[frameIndex]) return Promise.reject(new Error("This frame is unavailable."));
    const expectedFrame = review.frames[frameIndex];
    const key = framePreviewKey(job.id, review.revision, loadAttempt, frameIndex, view, resolution);
    const frameCache = resolution === "preview" && !compactReference ? scrubCache.current : cache.current;
    return frameCache.load(key, async (signal) => {
      if (view === "calibrated" && !review.on_demand_calibration) {
        while (!preparationSnapshot.current?.frames[expectedFrame.path]) {
          const state = preparationSnapshot.current?.state;
          if (state === "failed" || state === "succeeded") throw new Error("This frame could not be prepared. Review preparation status.");
          await new Promise<void>((resolve, reject) => {
            const cancel = () => { preparationWaiters.current.delete(wake); reject(new DOMException("Preview cancelled", "AbortError")); };
            const wake = () => {
              preparationWaiters.current.delete(wake);
              signal.removeEventListener("abort", cancel);
              resolve();
            };
            preparationWaiters.current.add(wake);
            signal.addEventListener("abort", cancel, { once: true });
            if (signal.aborted) cancel();
          });
        }
      }
      let response: Response | undefined;
      //retry once on gateway failure
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          response = await fetch(`/api/jobs/${job.id}/frames/${frameIndex}?view=${view}&resolution=${resolution}&pixel_encoding=lossless`, { cache: "no-store", signal, priority: background ? "low" : "auto" });
          if (![408, 500, 502, 503, 504].includes(response.status) || attempt) break;
          await response.body?.cancel();
        } catch (reason) { if (signal.aborted || attempt) throw reason; }
        await new Promise<void>((resolve, reject) => {
          const cancel = () => { clearTimeout(timer); reject(new DOMException("Preview cancelled", "AbortError")); };
          const timer = setTimeout(() => { signal.removeEventListener("abort", cancel); resolve(); }, 350);
          signal.addEventListener("abort", cancel, { once: true });
          if (signal.aborted) cancel();
        });
      }
      if (!response) throw new Error("The image service did not respond. Try again.");
      const payload = await readApiResponse<FramePreview>(response, "Could not preview this frame");
      if (payload.file !== expectedFrame.path || payload.frame_review_revision !== review.revision) throw new Error("The observation changed. Reload its review.");
      if (view === "calibrated") {
        const prepared = preparationSnapshot.current?.frames[expectedFrame.path];
        const readyOnDemand = review.on_demand_calibration && /^[a-f0-9]{64}$/.test(payload.calibration.cache_key ?? "")
          && payload.preview_view === (payload.calibration.applied?.length || payload.calibration.existing_calibration ? "calibrated" : "uploaded");
        if (!prepared && !readyOnDemand || prepared && (payload.preview_view !== prepared.view
          || prepared.calibration?.cache_key && payload.calibration.cache_key !== prepared.calibration.cache_key)) {
          throw new Error("Frame calibration changed. Reload its review.");
        }
      }
      if (resolution === "full" && payload.resolution === "preview") throw new Error("Full image pixels are still loading. Try again.");
      if (compactReference && payload.resolution === "preview" &&
        (payload.source_width !== expectedFrame.width || payload.source_height !== expectedFrame.height)) {
        throw new Error("The reference frame changed. Reload this observation.");
      }
      pixelsForFrame(payload);
      return payload;
    });
  }, [fetch, job.id, review, loadAttempt, effectiveFrameView, frameResolution, compactReference]);
  const advancePlayback = useCallback((frameIndex: number, next: FramePreview | null) => {
    //full image must not flash back
    const full = review ? cache.current.get(framePreviewKey(job.id, review.revision, loadAttempt, frameIndex, effectiveFrameView, "full")) : undefined;
    const frame = full ?? next;
    if (frame) { setPreview(frame); setPreviewView(effectiveFrameView); }
    automaticFrame.current = frameIndex;
    setIndex(frameIndex); setFrameError("");
  }, [job.id, review, loadAttempt, effectiveFrameView]);

  const loadPlaybackFrame = useCallback((i: number) => loadFrame(i, "preview", effectiveFrameView, true), [loadFrame, effectiveFrameView]);

  useEffect(() => {
    if (!review || !currentFrame) return;
    const zoomedIn = inspectDetail && !inspectingDetail.current;
    inspectingDetail.current = inspectDetail;
    const abort = new AbortController();
    const fullKey = framePreviewKey(job.id, review.revision, loadAttempt, index, effectiveFrameView, referenceResolution);
    cache.current.retainRequests(step === "frames" && (playbackActive || !inspectDetail) ? [referenceKey] : [fullKey, referenceKey]);
    //keep every preview for playback
    scrubCache.current.retainRequests((step === "frames" ? [index, ...navigationIndices] : [])
      .map(i => framePreviewKey(job.id, review.revision, loadAttempt, i, effectiveFrameView, "preview")));
    if (currentFrame.error || waitingForCurrentFrame) return;
    const apply = (next: FramePreview) => {
      if (abort.signal.aborted) return;
      setPreview(next); setPreviewView(effectiveFrameView); setFrameError("");
      if (compactReference || next.resolution !== "preview") {
        if (next.file === referencePath && effectiveFrameView === "uploaded") setReferencePreview(next);
        if (next.file === referencePath && next.preview_view === "calibrated") setPreparedReference(next);
      }
    };
    const full = cache.current.get(fullKey);
    let timer: ReturnType<typeof setTimeout>, seekTimer: ReturnType<typeof setTimeout>;
    //full pixels only for zoom or selection
    const fetchPreview = () => {
      void loadFrame(index).then(next => {
        if (abort.signal.aborted) return;
        apply(next);
        if (!compactReference && step === "frames" && inspectDetail && !playbackActive) {
          const loadDetail = () => {
            void loadFrame(index, "full").then(apply).catch(() => {
              //keep usable preview, retry full pixels
            });
          };
          if (zoomedIn) loadDetail();
          else timer = setTimeout(loadDetail, 750);
        }
      }).catch((reason) => {
        if (!abort.signal.aborted) setFrameError(apiErrorMessage(reason, "Could not preview this frame"));
      });
    };
    const buffered = scrubCache.current.get(framePreviewKey(job.id, review.revision, loadAttempt, index, effectiveFrameView, "preview"));
    if (full) apply(full);
    //coalesce cold seeks while pointer moves
    else if (step === "frames" && displayedSnapshot.current.preview && displayedSnapshot.current.view === effectiveFrameView && !buffered) {
      void scrubCache.current.stored(framePreviewKey(job.id, review.revision, loadAttempt, index, effectiveFrameView, "preview")).then(saved => {
        if (abort.signal.aborted) return;
        if (saved) fetchPreview();
        else seekTimer = setTimeout(fetchPreview, 60);
      });
    }
    else fetchPreview();
    return () => { abort.abort(); clearTimeout(timer); clearTimeout(seekTimer); };
  }, [job.id, review, currentFrame, index, referencePath, loadAttempt, frameLoadAttempt, loadFrame, step, effectiveFrameView, waitingForCurrentFrame, navigationIndices, playbackActive, inspectDetail, referenceKey, compactReference, referenceResolution]);

  useEffect(() => {
    if (step !== "frames" || !reviewVisible || referenceIndex < 0 || review?.frames[referenceIndex]?.error) return;
    let stale = false;
    void loadFrame(referenceIndex, referenceResolution, "uploaded", true).then(frame => {
      if (!stale) setReferencePreview(frame);
    }).catch(() => { /*select stars retries through frame cache*/ });
    return () => { stale = true; };
  }, [step, reviewVisible, referenceIndex, review, loadFrame, referenceResolution]);

  useEffect(() => {
    if (!preparationRevision) return;
    const abort = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let stopTick = () => {};
    let failures = 0;
    let polling = false;
    const poll = async (retry = false) => {
      if (polling || abort.signal.aborted) return;
      polling = true;
      try {
        const response = await fetch(`/api/jobs/${job.id}/review/preparation?${new URLSearchParams({ revision: preparationRevision })}`, {
          method: retry ? "POST" : "GET", cache: "no-store", signal: abort.signal,
          //hidden review skips playback images
          ...(headless && execution === "browser" ? { headers: { "x-frame-playback": "none" } } : {}),
        });
        const next = await readApiResponse<FramePreparation>(response, "Could not check frame preparation");
        if (next.revision !== preparationRevision) throw new Error("The observation changed. Reload its review.");
        if (abort.signal.aborted) return;
        setFramePreparation(next); setPreparationError(""); failures = 0;
        //poll progress from worker timer
        if (["idle", "queued", "preparing"].includes(next.state)) {
          if (execution === "browser") stopTick = backgroundTimeout(() => void poll(), 200);
          else timer = setTimeout(() => void poll(), 1000);
        }
      } catch (reason) {
        if (abort.signal.aborted) return;
        setPreparationError(apiErrorMessage(reason, "Could not check frame preparation"));
        if (++failures < 3) timer = setTimeout(() => void poll(), 2000);
      } finally { polling = false; }
    };
    const reconnect = () => {
      if (!failures || polling) return;
      clearTimeout(timer); stopTick(); failures = 0; void poll();
    };
    window.addEventListener("online", reconnect);
    window.addEventListener("focus", reconnect);
    //give preview lookup a turn to enqueue
    if (execution === "browser" && review?.on_demand_calibration && !preparationRetry && document.visibilityState === "visible")
      timer = setTimeout(() => void poll(), 0);
    else void poll(preparationRetry > 0);
    return () => { abort.abort(); clearTimeout(timer); stopTick(); window.removeEventListener("online", reconnect); window.removeEventListener("focus", reconnect); };
  }, [fetch, job.id, preparationRevision, preparationRetry, execution, review?.on_demand_calibration, headless]);

  const aidReference = useMemo(() => referencePreview && referencePreview.file === referencePath && referencePreview.frame_review_revision === review?.revision
    ? { width: referencePreview.source_width ?? referencePreview.width, height: referencePreview.source_height ?? referencePreview.height, reference_file: referencePreview.file,
      frame_review_revision: referencePreview.frame_review_revision, calibration: referencePreview.calibration } : null,
  [referencePreview, referencePath, review?.revision]);
  const receivePreview = useCallback((next: FramePreview | null) => setCalibrated(next), []);
  const recoveryContext = useRef({ sourceName: job.sourceName, step, planetName, review, referencePath, targetInputs, comparisonInputs, comparisons, excluded, framePreparation });
  useLayoutEffect(() => { recoveryContext.current = { sourceName: job.sourceName, step, planetName, review, referencePath,
    targetInputs, comparisonInputs, comparisons, excluded, framePreparation }; }, [job.sourceName, step, planetName, review, referencePath, targetInputs, comparisonInputs, comparisons, excluded, framePreparation]);
  const receiveSolution = useCallback((next: PlateSolution | null) => {
    const context = recoveryContext.current;
    if (next && (next.reference_file !== context.referencePath || next.frame_review_revision !== context.review?.revision || next.planet_name !== context.planetName)) return;
    //replace only the superseded automatic selection
    if (auto && headless && recoverLiverpool && execution === "browser" && context.sourceName?.startsWith("Liverpool-")
        && next?.ioo_validation_version === 1 && next.solver === "gaia-pattern" && !next.superseded
        && next.superseded_wcs_sha256 && next.wcs_sha256 && next.superseded_wcs_sha256 !== next.wcs_sha256
        && next.superseded_target?.length === 2 && !context.comparisonInputs.some(Boolean)
        && context.targetInputs.every((value, i) => value === String(next.superseded_target?.[i]))) {
      const reference = context.review?.frames.find(frame => frame.path === context.referencePath);
      const corrected = reference?.width === 2048 && reference.height === 2056 && solvedTargetPixel(next, {
        reference_file: reference.path, frame_review_revision: context.review!.revision, width: reference.width, height: reference.height,
      }, context.planetName);
      if (corrected && corrected.some((value, i) => value !== next.superseded_target?.[i])) {
        setTargetInputs([String(corrected[0]), String(corrected[1])]);
        setComparisons([]); setComparisonLabels({}); setSuggestedMarkers([]);
        setConfirmed(false); setMode("comparison"); setError("");
        setReferenceActivity(null); setDiagnosticActivity(null);
      }
    }
    const liverpoolTimeout = auto && context.sourceName?.startsWith("Liverpool-")
      && !next?.submission_id && /did not finish within its time limit/i.test(next?.message ?? "");
    if ((context.sourceName?.startsWith("MicroObservatory-") || liverpoolTimeout) && context.step === "stars" && next?.state === "failed"
      && context.review && next.reference_file === context.referencePath && next.frame_review_revision === context.review.revision
      && !context.targetInputs.some(Boolean) && !context.comparisons.length) {
      const first = context.review.frames.find(frame => !context.excluded.includes(frame.path));
      if (context.referencePath === first?.path) {
        const frames = context.review.frames.map(frame => ({ ...frame, ...context.framePreparation?.frames[frame.path] }));
        const preferred = preferredCentralReference(frames, context.excluded);
        if (preferred && preferred !== context.referencePath) {
          setSelectedReference(preferred);
          setIndex(context.review.frames.findIndex(frame => frame.path === preferred));
          setReferencePreview(null); setPreparedReference(null); setCalibrated(null); setSolution(null);
          setSuggestedMarkers([]); setReferenceActivity(null); setDiagnosticActivity(null);
          return;
        }
      }
    }
    setSolution(next);
    if (next?.state === "succeeded" && next.pixel_scale && Number.isFinite(next.pixel_scale)) {
      setSettings(current => current && !current.pixel_scale ? { ...current, pixel_scale: next.pixel_scale } : current);
    }
    if (context.step !== "stars") return;
    if (!next) {
      finderSolve.current = null;
      setFinderCollapsed(false);
    } else if (!next.superseded && (plateSolveActive(next.state) || next.state === "succeeded")) {
      const identity = JSON.stringify([job.id, next.reference_file, next.frame_review_revision,
        next.planet_name, Boolean(next.calibrated), next.started_at]);
      const active = plateSolveActive(next.state);
      //new solve opens chart
      if (active && (finderSolve.current?.identity !== identity || !finderSolve.current.active)) {
        setFinderCollapsed(false);
      }
      finderSolve.current = { identity, active };
    } else {
      finderSolve.current = null;
    }
  }, [auto, headless, recoverLiverpool, execution, job.id]);
  const receiveSuggestedMarkers = useCallback((next: SuggestedMarker[]) => setSuggestedMarkers(next), []);
  const receiveReferenceActivity = useCallback((next: ReferenceActivity | null) => setReferenceActivity(next), []);
  const receiveDiagnosticActivity = useCallback((next: ReferenceActivity | null) => setDiagnosticActivity(next), []);
  const cullComparisons = useCallback((retained: Pixel[]) => {
    if (!retained.length) return;
    setComparisons(previous => {
      const next = previous.filter(point => retained.some(pixel => pixel[0] === point[0] && pixel[1] === point[1]));
      return next.length ? next : previous;
    });
    setConfirmed(false);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const gains = recovery === "gain" && execution === "browser" ? "?check_gains=1" : "";
    void fetch(`/api/jobs/${job.id}/review${gains}`, { cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(execution === "browser" ? 210_000 : 65_000)]) })
      .then(async (response) => {
        const payload = await readApiResponse<ObservationReview>(response, "Could not load observation images");
        if (!controller.signal.aborted) {
          const key = `frame-exclusions:${job.id}:${payload.revision}`;
          const pending = readExclusionDraft(key, payload.frames.map(frame => frame.path));
          const session = restoreReviewSession(job.id, { ...payload, excluded_frames: pending ?? payload.excluded_frames }, execution);
          const draft = session?.excluded ?? pending;
          const restoredExclusions = draft ?? payload.excluded_frames ?? [];
          setExcluded(restoredExclusions);
          const savedReview = session?.draft ?? loadReviewDraft(reviewDraftKey(job.id, payload.revision), payload, restoredExclusions)
            ?? draftFromSelection(payload, restoredExclusions);
          const retainedFrames = payload.frames.filter(frame => !restoredExclusions.includes(frame.path));
          const canRestoreStars = savedReview?.step === "stars" && retainedFrames.length > 0
            && retainedFrames.every(frame => !frame.error && frame.width === retainedFrames[0].width && frame.height === retainedFrames[0].height);
          setStep(canRestoreStars ? "stars" : "frames");
          setFinderCollapsed(!canRestoreStars);
          setFramesReviewed(Boolean(canRestoreStars || savedReview?.framesReviewed));
          setFrameFilter(savedReview?.frameFilter ?? "selected");
          setFrameView(savedReview?.frameView ?? "calibrated");
          setSelectedReference(savedReview?.reference ?? null);
          const restoredIndex = canRestoreStars ? payload.frames.findIndex(frame => frame.path === savedReview!.reference) : savedReview?.index ?? 0;
          const retainedIndex = payload.frames.findIndex((frame, i) => i >= restoredIndex && !restoredExclusions.includes(frame.path));
          setIndex(!canRestoreStars && (savedReview?.frameFilter === "excluded" || savedReview?.frameFilter === "flagged") ? restoredIndex : retainedIndex >= 0 ? retainedIndex : Math.max(0, payload.frames.findLastIndex(frame => !restoredExclusions.includes(frame.path))));
          setTargetInputs(savedReview?.targetInputs ?? ["", ""]);
          setComparisonInputs(savedReview?.comparisonInputs ?? ["", ""]);
          setComparisons(savedReview?.comparisons ?? []);
          setComparisonLabels(assignComparisonLabels(savedReview?.comparisons ?? [], savedReview?.comparisonLabels));
          setMode(savedReview?.mode ?? (savedReview?.targetInputs.every(value => /^\d+$/.test(value)) ? "comparison" : "target"));
          setConfirmed(false);
          exclusionSaver.current = new ExclusionSaver(async (paths) => {
            const body = JSON.stringify({ revision: payload.revision, excluded_frames: paths });
            const response = await fetch(`/api/jobs/${job.id}/review`, {
              method: "PATCH", headers: { "Content-Type": "application/json" }, body,
              keepalive: new TextEncoder().encode(body).length < 60_000,
            });
            const saved = await readApiResponse<Pick<ObservationReview, "calibrations" | "calibration_review">>(response, "Could not save frame exclusions");
            setReview((current) => current && saved.calibrations ? { ...current, calibrations: saved.calibrations, calibration_review: saved.calibration_review } : current);
            try {
              if (localStorage.getItem(key) === JSON.stringify(paths)) localStorage.removeItem(key);
            } catch { /*backup storage may be unavailable*/ }
          }, (message, saving) => {
            if (!controller.signal.aborted) { setExclusionError(message); setExclusionSaving(saving); }
          });
          setExclusionError(null); setExclusionSaving(false);
          if (draft !== null && JSON.stringify(draft) !== JSON.stringify(payload.excluded_frames ?? [])) exclusionSaver.current.save(draft);
          setReview(payload);
          setFramePreparation(payload.frame_preparation ?? null);
          const restoredSettings = { ...(savedReview?.settings ?? payload.settings) };
          //refresh incomplete catalog drafts on reopen
          const candidate = restoredSettings.candidate_parameter_draft;
          if (!restoredSettings.planetary_parameters && candidate?.loaded && (Object.keys(candidate.sources).length || candidate.warnings.length)) {
            restoredSettings.candidate_parameter_draft = { ...candidate, loaded: false };
          }
          const sourceName = restoredSettings.planet_name.trim();
          const savedPlanet = observationPlanet.current?.trim() ?? "";
          const savedHost = catalogHost(savedPlanet);
          choosePlanet(restoredPlanetChoice(savedReview?.planetChoice, savedReview?.settings.planet_name, payload.settings.planet_name));
          //carry planet through legacy host only settings
          if (!catalogHost(sourceName) && savedHost && (!sourceName || planetCatalogKey(sourceName) === planetCatalogKey(savedHost))) {
            setSettings({ ...restoredSettings, planet_name: savedPlanet });
            choosePlanet({ name: savedPlanet, source: "manual" });
            setPlanetLookup({ query: sourceName, state: "saved", planet: savedPlanet });
          } else if (!sourceName && !savedReview?.settings && savedPlanet) setSettings({ ...restoredSettings, planet_name: savedPlanet });
          else setSettings(restoredSettings);
          setLoadError("");
        }
      }).catch((reason) => {
        if (!controller.signal.aborted) setLoadError(apiErrorMessage(reason, "Could not load observation images"));
      });
    return () => controller.abort();
  }, [fetch, execution, job.id, loadAttempt, choosePlanet, recovery]);

  useLayoutEffect(() => {
    if (!playbackActive) return;
    const flush = () => {
      pendingPlaybackSave.current?.();
      pendingPlaybackSave.current = null;
    };
    const timer = setInterval(flush, 2000);
    window.addEventListener("pagehide", flush);
    return () => { clearInterval(timer); window.removeEventListener("pagehide", flush); flush(); };
  }, [job.id, playbackActive]);

  useLayoutEffect(() => {
    if (!review || !settings || !referencePath || provisionalReference) return;
    const save = () => saveReviewSession(job.id, review, {
      step, mode, reference: referencePath, index, targetInputs, comparisonInputs, comparisons, comparisonLabels, settings, planetChoice, frameFilter, frameView, framesReviewed,
    }, excluded, execution);
    if (playbackActive && automaticFrame.current === index) pendingPlaybackSave.current = save;
    else { pendingPlaybackSave.current = null; save(); }
    automaticFrame.current = null;
  }, [job.id, review, settings, planetChoice, referencePath, provisionalReference, step, mode, index, targetInputs, comparisonInputs, comparisons, comparisonLabels, frameFilter, frameView, framesReviewed, excluded, execution, playbackActive]);

  const moveToFrame = useCallback((next: number) => {
    const nextFrame = review?.frames[next];
    if (!review || !nextFrame || disabled || (step === "stars" && excluded.includes(nextFrame.path))) return;
    setPlaybackPauseKey(value => value + 1);
    if (next === index && frameError) setFrameLoadAttempt((attempt) => attempt + 1);
    const full = cache.current.get(framePreviewKey(job.id, review.revision, loadAttempt, next, effectiveFrameView, "full"));
    const cached = full ?? (step === "frames" ? scrubCache.current.get(framePreviewKey(job.id, review.revision, loadAttempt, next, effectiveFrameView, "preview")) : undefined);
    if (cached) { setPreview(cached); setPreviewView(effectiveFrameView); }
    setIndex(next); setFrameError("");
  }, [review, disabled, step, excluded, index, frameError, job.id, loadAttempt, effectiveFrameView]);


  const changeExclusions = (paths: string[], preferred: string | null = null) => {
    if (!review) return;
    setPlaybackPauseKey(value => value + 1);
    const next = review.frames.filter((item) => paths.includes(item.path)).map((item) => item.path);
    const nextReference = review.frames.find((item) => item.path === (preferred ?? referencePath) && !next.includes(item.path))
      ?? review.frames.find((item) => !next.includes(item.path));
    if (!nextReference) { setError("Keep at least one science frame."); return; }
    writeExclusionDraft(`frame-exclusions:${job.id}:${review.revision}`, next);
    exclusionSaver.current?.save(next);
    setExcluded(next);
    if (step === "frames") {
      const frames = review.frames.map(item => ({ ...item, ...framePreparation?.frames[item.path] }));
      const visible = frameReviewIndices(frames, nextReference, next, frameFilter, transitWarnings);
      if (!visible.includes(index)) {
        const nextIndex = visible.find(i => i > index) ?? visible.findLast(i => i < index);
        if (nextIndex !== undefined) { setIndex(nextIndex); setFrameError(""); }
      }
    }
    setFramesReviewed(false);
    setConfirmed(false);
    setError("");
    setSelectedReference(nextReference.path);
    if (nextReference.path !== referencePath) {
      setTargetInputs(["", ""]);
      setComparisons([]);
      setComparisonLabels({});
      setComparisonInputs(["", ""]);
      setMode("target");
      setCalibrated(null); setSolution(null);
      if (targetInputs.some(Boolean) || comparisons.length) setError("Star selections cleared for the new reference frame.");
    }
  };
  //cut other planet dip once per revision
  useLayoutEffect(() => {
    applySiblings.current = timing => {
      const key = `${timing.revision}\n${planetCatalogKey(timing.planet)}`;
      if (!review || timing.revision !== review.revision || siblingsApplied.current === key) return;
      siblingsApplied.current = key;
      const result = siblingTransits(timing.match, timing.planet, timedFrames);
      if (!result) return;
      const storage = `transit-exclusions:${job.id}:${review.revision}`;
      let saved: { planet?: unknown; paths?: unknown } | null = null;
      try { saved = JSON.parse(localStorage.getItem(storage) ?? "null"); } catch { /*exclusions reapply without storage*/ }
      if (typeof saved?.planet === "string" && planetCatalogKey(saved.planet) === planetCatalogKey(timing.planet)) return;
      const previous = Array.isArray(saved?.paths) ? saved.paths : [];
      const cut = result.separable ? Object.keys(result.frames) : [];
      try { localStorage.setItem(storage, JSON.stringify({ planet: timing.planet, paths: cut })); } catch { /*exclusions reapply without storage*/ }
      const next = review.frames.map(frame => frame.path).filter(path => cut.includes(path) || excluded.includes(path) && !previous.includes(path));
      if (next.length !== excluded.length || next.some(path => !excluded.includes(path))) changeExclusions(next);
    };
  });
  useEffect(() => {
    if (!siblingTiming || disabled) return;
    const timer = setTimeout(() => applySiblings.current(siblingTiming), 0);
    return () => clearTimeout(timer);
  }, [siblingTiming, disabled]);
  //auto mode cuts as its own step
  useEffect(() => {
    if (auto && !disabled && siblingTiming && autoSiblings === `${siblingTiming.revision}\n${siblingTiming.planet}`) applySiblings.current(siblingTiming);
  }, [auto, disabled, siblingTiming, autoSiblings]);

  const excludedSet = useMemo(() => new Set(excluded), [excluded]);
  const retained = useMemo(() => reviewedFrames.filter(item => !excludedSet.has(item.path)), [reviewedFrames, excludedSet]);
  const siblingNote = siblings ? siblingSummary(siblings, planetName, excluded) : "";
  const preparingFrames = Boolean(framePreparation && ["queued", "preparing"].includes(framePreparation.state));
  const frameChecksIncomplete = Boolean(review?.frame_preparation && framePreparation?.state !== "succeeded");
  const reference = (provisionalReference ? reviewedFrames : retained).find(item => item.path === referencePath);
  const automaticLco = auto && headless && execution === "browser" && job.sourceName?.startsWith("LCO-") && job.reviewedBy !== "person";
  //archive target names can be prefilled
  const archiveName = planetCatalogKey(review?.settings.planet_name ?? "");
  const samePlanet = planetChoice?.source !== "manual" || archiveName === planetCatalogKey(planetName)
    || planetCatalogKey(job.target ?? "") === planetCatalogKey(planetName)
      && (!archiveName || archiveName === planetCatalogKey(catalogHost(planetName) ?? ""));
  const firstRecovery = recovery === "first" && auto && headless && execution === "browser" && job.reviewedBy === "auto"
    && job.sourceName?.startsWith("Liverpool-") && !manualParameters && samePlanet && !comparisonInputs.some(Boolean)
    && (!chosenMidTransit || !!settings?.mid_transit_source);
  const recovering = firstRecovery || automaticLco && recovery && recovery !== "first"
    && (recovery === "reference" || !manualParameters && (!chosenMidTransit || settings?.mid_transit_source) && (samePlanet || recovery === "mask"));
  const realign = recovering && (firstRecovery || recovery === "reference" || recovery === "locate") && !realigned;
  const verifyMasks = Boolean(recovering && (recovery === "mask" || recovery === "reference" && realigned));
  const register = recovering && recovery === "registration" && !alignment;
  //recompute the same publication's transit
  const prediction = (register || alignment?.timing) && spanStart !== undefined && spanEnd !== undefined
    ? predictPublishedTransit(catalogEphemeris, spanStart, spanEnd) : null;
  const verifiedPair = prediction?.inside && prediction.missed && pairedTransit?.inside && forecastTransit?.period
    && prediction.mid === forecastTransit.midpoint && prediction.uncertainty === forecastTransit.uncertainty
    && prediction.published.period === forecastTransit.period && prediction.published.periodError === forecastTransit.periodUncertainty
    && prediction.published.reference && prediction.published.reference === pairedTransit.reference
    && (prediction.published.url ?? null) === pairedTransit.url && forecastTransit.uncertainty > 0
    && forecastTransit.periodUncertainty && forecastTransit.periodUncertainty > 0 ? forecastTransit : null;
  const timingChanged = alignment?.timing && (!verifiedPair || verifiedPair.midpoint !== alignment.timing.midpoint
    || verifiedPair.period !== alignment.timing.period || verifiedPair.uncertainty !== alignment.timing.uncertainty
    || verifiedPair.periodUncertainty !== alignment.timing.periodUncertainty || verifiedPair.label !== alignment.timing.label);
  const registrationFiles = useMemo(() => {
    if (!register || !reference || frameChecksIncomplete || ownParameters || chosenMidTransit) return [];
    const files = reviewedFrames.filter(item => !item.calibration_error && !item.screening?.unavailable && !item.screening?.sequence_warning
      && !item.screening?.rise_warning && (failedLcoAstrometry(item, reference, transitWarnings[item.path])
        || !excludedSet.has(item.path) && !frameWarnings(item, reference, transitWarnings[item.path]).length)).map(item => item.path);
    if (!replacement) return files;
    const first = files.indexOf(replacement);
    return first >= 0 ? files.slice(first) : [];
  }, [register, reference, frameChecksIncomplete, ownParameters, chosenMidTransit, reviewedFrames, transitWarnings, excludedSet, replacement]);
  const restoredClouds = useMemo(() => {
    if (!recovering || recovery !== "coverage" || !reference || frameChecksIncomplete || pairedTransit || !searchEphemeris?.duration)
      return new Set<string>();
    const full = exoticMidpoint(planetTimingTimes, searchEphemeris);
    return new Set(full?.inside ? recoverCloudFrames(reviewedFrames, excluded, reference, transitWarnings, full.nearest, searchEphemeris.duration) : []);
  }, [recovering, recovery, reference, frameChecksIncomplete, pairedTransit, searchEphemeris, planetTimingTimes, reviewedFrames, excluded, transitWarnings]);
  const alignmentFiles = useMemo(() => {
    if (!recovering || recovery !== "coverage" || alignment || frameChecksIncomplete || !reference || pairedTransit
        || !searchEphemeris?.duration || transitTiming?.inside || chosenMidTransit || ownParameters) return [];
    const paths = reviewedFrames.filter(item => excludedSet.has(item.path) && failedLcoAstrometry(item, reference, transitWarnings[item.path])
      && item.observed_at && reference.observed_at && item.observed_at > reference.observed_at).map(item => item.path);
    return paths.length <= 320 ? paths : [];
  }, [recovering, recovery, alignment, frameChecksIncomplete, reference, pairedTransit, searchEphemeris, transitTiming, chosenMidTransit,
    ownParameters, reviewedFrames, excludedSet, transitWarnings]);
  const retainedWarnings = useMemo(() => reviewedFrames.flatMap((item, frameIndex) => {
    const matched = reference && alignment?.files.has(item.path) && failedLcoAstrometry(item, reference, transitWarnings[item.path]);
    const warnings = excludedSet.has(item.path) || restoredClouds.has(item.path) || matched ? [] : frameWarnings(item, reference, transitWarnings[item.path]);
    return warnings.length ? [{ index: frameIndex, path: item.path, warnings }] : [];
  }), [reviewedFrames, excludedSet, reference, transitWarnings, restoredClouds, alignment]);
  const frameOptions = useMemo(() => navigationIndices.map(i => <option key={i} value={i}>{i + 1} · {review!.frames[i].name}</option>), [navigationIndices, review]);
  const autoLoading = auto && (!review || !settings) ? <AutoReview onStatus={onAuto} decision={loadError ? { kind: "blocked", message: loadError }
    : { kind: "wait", message: loadingMessage || "Opening images", patience: 20 * 60_000, giveUp: "The observation's images did not open." }} /> : null;
  if (autoLoading && headless) return autoLoading;
  if (!review || !settings) return <section className="single-task">{autoLoading}<span className="micro-label">OBSERVATION REVIEW</span><h2>{loadError ? "Images unavailable" : "Loading observation images"}</h2>{loadError ? <><p className="field-note field-note--error">{loadError}</p><button className="secondary-button" onClick={() => setLoadAttempt((value) => value + 1)}>Try again</button></> : <><LoaderCircle className="spin" /><p role="status">{loadingMessage || "Opening saved image review…"}</p><ActivityElapsed key={`${job.id}:${loadAttempt}`} label="Waiting" /></>}</section>;

  const frame = reviewedFrames[index];
  const previousFrame = navigationIndices.findLast(i => i < index);
  const nextFrame = navigationIndices.find(i => i > index);
  const isReference = frame.path === reference?.path;
  const rawPreview = previewView === effectiveFrameView && preview?.file === frame.path && preview.frame_review_revision === review.revision && (step === "frames" || compactReference || preview.resolution !== "preview") ? preview : null;
  const displayedPreview = step === "stars" && isReference && calibrated && calibrated.file === referencePath && calibrated.frame_review_revision === review.revision ? calibrated : rawPreview;
  //keep viewer while cold preview loads
  const viewerPreview = displayedPreview ?? (preview?.frame_review_revision === review.revision ? preview : null);
  const useSolvedOrientation = viewerPreview && solution?.state === "succeeded" &&
    solution.reference_file === viewerPreview.file && solution.frame_review_revision === viewerPreview.frame_review_revision &&
    (solution.geometry_preserved || Boolean(solution.calibrated) === (viewerPreview === calibrated || viewerPreview.preview_view === "calibrated"));
  const solvedChart = useSolvedOrientation && solution.chart_orientation ? solution : null;
  const chartGeometry = solvedChart ?? viewerPreview;
  const chartOrientation = chartGeometry?.chart_orientation;
  const liverpool = /liverpool/i.test(review.telescope) || job.sourceName?.startsWith("Liverpool-");
  const chartField = liverpool ? chartGeometry?.chart_field : null;
  const nominalPointing = liverpool && !solvedChart && viewerPreview?.chart_nominal;
  const chartActive = !finderCollapsed || reviewVisible && (!liverpool || isReference && !playbackActive);
  const viewerError = frame.error || frameError;
  const viewportFrame = review.frames.find(item => !item.error && item.width > 0 && item.height > 0);
  const canSelect = step === "stars" && framesReviewed && isReference && !frame.error && !!displayedPreview && !disabled;
  //match the first retained science header
  const gainConflicts = retained.length > 1 && review.gain_groups?.length
    ? reviewedFrames.flatMap((frame, i) => !excludedSet.has(frame.path) && review.gain_groups?.some(groups => {
      const first = groups[retained[0].path];
      return first !== undefined && groups[frame.path] !== undefined && groups[frame.path] !== first;
    }) ? [i + 1] : []) : [];
  const mixedGain = auto && (gainConflicts.length > 0 || automaticLco && !!review.gain_groups?.some(group =>
    new Set(retained.map(frame => group[frame.path]).filter(Number.isInteger)).size > 1));
  const fullTransit = register && verifiedPair ? { inside: true, nearest: verifiedPair.midpoint }
    : (register || mixedGain) && searchEphemeris?.duration ? exoticMidpoint(planetTimingTimes, searchEphemeris) : null;
  const savedStars = targetInputs.some(Boolean) || comparisonInputs.some(Boolean) || comparisons.length > 0;
  const gainGroup = mixedGain && automaticLco && samePlanet && !ownParameters && !pairedTransit && !chosenMidTransit
    && (job.reviewedBy === "auto" || !savedStars)
    && fullTransit?.inside && searchEphemeris?.duration && review.gain_groups && !retainedWarnings.length && !frameChecksIncomplete
    ? transitGainGroup(retained, review.gain_groups, timedFrames, fullTransit.nearest, searchEphemeris.duration, review.minimum_fit_frames ?? 5) : null;
  const provisional = register ? new Set(registrationFiles) : null;
  const checkedFrames = provisional ? reviewedFrames.filter(frame => provisional.has(frame.path)) : retained;
  const frameReviewError = checkedFrames.some((item) => item.error)
    ? "Exclude frames with image or timing errors before continuing."
    : checkedFrames.some(item => item.calibration_error) ? "Calibration failed for a retained frame. Review its warning, exclude it or retry preparation before continuing."
    : checkedFrames.some((item) => item.width !== reference?.width || item.height !== reference?.height)
      ? "Retained science frames must have matching image dimensions. Exclude mismatched frames before continuing."
      : review.minimum_fit_frames && checkedFrames.length < review.minimum_fit_frames
        ? `EXOTIC needs at least ${review.minimum_fit_frames} retained science frames. You have ${checkedFrames.length} selected.`
        : new Set(checkedFrames.map(item => item.bayer_pattern || "")).size > 1
          ? "Retained frames mix detector color patterns. Keep frames with the same Bayer pattern or keep only monochrome frames."
          : "";
  const parsePixel = (values: [string, string]): Pixel | null => values.every((value) => /^\d+$/.test(value))
    && Number(values[0]) < (reference?.width ?? 0) && Number(values[1]) < (reference?.height ?? 0)
    ? [Number(values[0]), Number(values[1])] : null;
  const target = parsePixel(targetInputs);
  const checkIdentity = targetCheckIdentity(job.id, referencePath ?? "", review.revision, target);
  const currentTargetCheck = targetCheck?.notice.identity === checkIdentity ? targetCheck.notice : null;
  const checkingTarget = Boolean(target && (!currentTargetCheck || currentTargetCheck.state === "checking"));
  const targetWarning = targetCheck?.warning?.identity === checkIdentity ? targetCheck.warning : null;
  const targetWarningKey = targetWarning ? JSON.stringify([targetWarning.identity, targetWarning.state, targetWarning.message]) : null;
  const targetWarningUnaccepted = Boolean(targetWarningKey && acceptedTargetWarning !== targetWarningKey);
  const same = (left: Pixel, right: Pixel) => left[0] === right[0] && left[1] === right[1];

  const addComparison = (point: Pixel | null) => {
    setConfirmed(false);
    if (!point) { setError("Enter both comparison coordinates inside the reference image."); return; }
    if (comparisons.length === 10) { setError("EXOTIC accepts up to ten comparison stars."); return; }
    if ((target && same(point, target)) || comparisons.some((item) => same(item, point))) {
      setError("Select a different star for each comparison."); return;
    }
    setComparisons([...comparisons, point]);
    setComparisonLabels(assignComparisonLabels([point], comparisonLabels));
    setComparisonInputs(["", ""]);
    setError("");
  };

  const selectReference = (path: string, image: FramePreview | null) => {
    setSelectedReference(path);
    setTargetInputs(["", ""]); setComparisonInputs(["", ""]); setComparisons([]);
    setComparisonLabels({}); setSuggestedMarkers([]);
    setMode("target"); setConfirmed(false); setCalibrated(null); setSolution(null); setReferencePreview(image?.resolution === "preview" && !compactReference ? null : image);
    setReferenceActivity(null); setDiagnosticActivity(null); setError("");
  };
  const useFrameAsReference = () => {
    if (disabled || preparation || isReference || frame.error || excluded.includes(frame.path)) return;
    if ((targetInputs.some(Boolean) || comparisons.length) && !window.confirm("Changing the reference frame clears your target and comparison stars. You will need to select them again on the new image. Continue?")) return;
    selectReference(frame.path, rawPreview);
  };

  const proceedToStars = () => {
    if (!reference || frameReviewError || disabled) return;
    setRetainedFlagged(null);
    setSelectedReference(reference.path);
    setIndex(referenceIndex);
    const cached = cache.current.get(referenceKey);
    const warmed = cached ?? (aidReference ? referencePreview : null);
    if (warmed && !cached) void cache.current.load(referenceKey, async () => warmed).catch(() => {});
    if (warmed) { setPreview(warmed); setPreviewView("uploaded"); }
    setFrameError("");
    setFramesReviewed(true);
    setStep("stars");
    setFinderCollapsed(false);
    if (!headless) requestAnimationFrame(() => window.scrollTo({ top: 0, left: 0, behavior: "instant" }));
    setConfirmed(false);
    setError("");
  };

  const continueToStars = () => {
    if (!reference || frameReviewError || disabled || step === "stars") return;
    const flagged = retainedWarnings.map(item => item.index);
    if (flagged.length) { setRetainedFlagged(flagged); return; }
    proceedToStars();
  };

  const returnToFrames = () => {
    setStep("frames");
    setConfirmed(false);
    setError("");
  };

  const changeSetting = (name: keyof ObservationSettings, value: string | number | null) => {
    if (name === "planet_name") { setSolution(null); choosePlanet({ name: String(value ?? ""), source: "manual" }); }
    const band = name === "filter_name" ? review.filter_passbands?.[String(value)] : undefined;
    setSettings({ ...settings, [name]: value, ...(name === "planet_name" ? { planetary_parameters: undefined, planetary_parameter_sources: undefined, candidate_parameter_draft: undefined } : {}), ...(name === "filter_name" && (review.filters.includes(String(value)) || value === "") ? { filter_min_nm: band?.[0] ?? null, filter_max_nm: band?.[1] ?? null } : {}) });
    setConfirmed(false);
  };

  const settingSource = (name: keyof ObservationSettings) => settings[name] === review.settings[name] ? review.settings_sources?.[name] : undefined;
  const currentPlanetLookup = planetLookup?.query === planetName || planetLookup?.planet === planetName || planetLookup?.query === lookupName ? planetLookup : null;
  const systemPlanetChoices = planetLookup?.choices && (planetLookup.query === planetName || planetLookup.choices.includes(planetName)) ? planetLookup.choices : [];
  const settingAppearance = (name: keyof ObservationSettings) => ({
    className: settingSource(name)?.kind === "assumed" ? settingStyles.assumed : settingStyles.direct,
    title: settingSource(name)?.detail,
  });
  const sourceNote = (name: keyof ObservationSettings) => {
    const source = settingSource(name);
    if (!source || source.kind === "header") return null;
    return <small className={settingStyles.source}>{source.url ? <a href={source.url} target="_blank" rel="noreferrer" title={source.detail}>{source.detail}</a> : source.detail}</small>;
  };

  const suggestedPlanet: PlanetRecommendation | undefined = currentPlanetLookup?.recommendation
    ?? (planetChoice?.source === "suggested" ? { name: planetChoice.name, confidence: "low",
      reason: "Saved planet suggestion.", alternatives: [] } : undefined);
  const planetCheckPending = !manualParameters && planetChoice?.source !== "manual" && planetChoice?.source !== "confirmed"
    && (currentPlanetLookup?.state === "loading" || currentPlanetLookup?.state === "timing");
  const start = async () => {
    const blocked = (message: string) => { track("review_blocked"); setError(message); };
    if (planetCheckPending) { blocked("Checking the observed planet…"); return; }
    if (needsCandidateFit) {
      if (!settings.planetary_parameters) { blocked(candidateParametersRequired); return; }
      try { validatePlanetParameters(settings.planetary_parameters, settings.planet_name); }
      catch (reason) { blocked(apiErrorMessage(reason, candidateParametersRequired)); return; }
      if (!manualParameters && (!currentPlanetLookup || currentPlanetLookup.state === "loading")) {
        blocked("Wait for the candidate identity check to finish before starting EXOTIC."); return;
      }
    }
    if (frameReviewError) { blocked(frameReviewError); return; }
    if (exclusionSaving || exclusionError) { blocked("Wait for frame exclusions to save, or retry saving them."); return; }
    if (step !== "stars" || !framesReviewed) { blocked("Review the frames before starting EXOTIC."); return; }
    if (!target || !reference || !comparisons.length) { blocked("Select the target and at least one comparison star."); return; }
    if (checkingTarget) { blocked("Wait for the target check to finish."); return; }
    if (recovery === "registration" && (!recovering || alignment?.identity !== checkIdentity || currentTargetCheck?.state !== "clear"
        || alignment.files.size !== retained.length || retained.some(item => !alignment.files.has(item.path)))) {
      blocked("The selected frames no longer match the verified alignment."); return;
    }
    if (alignment?.timing && (timingChanged || settings.mid_transit !== alignment.timing.midpoint
        || settings.mid_transit_period !== alignment.timing.period || settings.mid_transit_source !== alignment.timing.label
        || settings.mid_transit_uncertainty !== alignment.timing.uncertainty || settings.mid_transit_period_uncertainty !== alignment.timing.periodUncertainty)) {
      blocked("The transit timing no longer matches the verified frames."); return;
    }
    if (targetWarningUnaccepted) { blocked("Review the target warning before starting EXOTIC."); return; }
    if (comparisons.some((point) => same(point, target))) { blocked("The target cannot also be a comparison star."); return; }
    if (retained.some((item) => item.error)) { blocked("Exclude frames with image or timing errors before starting EXOTIC."); return; }
    if (!catalogHost(settings.planet_name) || !/^[1-9]\d*x[1-9]\d*$/.test(settings.pixel_binning)) {
      blocked("Confirm the full planet designation and image binning."); return;
    }
    if ([settings.latitude, settings.longitude, settings.elevation].some((value) => value === null)) {
      blocked("Confirm the observatory latitude, longitude, and elevation."); return;
    }
    if (!settings.filter_name || (!review.filters.includes(settings.filter_name) && (!settings.filter_min_nm || !settings.filter_max_nm))) {
      blocked("Choose an EXOTIC filter, or enter both measured wavelength bounds for your custom filter."); return;
    }
    if (settings.filter_min_nm !== null && settings.filter_max_nm !== null
      && !(200 <= settings.filter_min_nm && settings.filter_min_nm < settings.filter_max_nm && settings.filter_max_nm <= 4000)) {
      blocked("Use ordered filter wavelength bounds between 200 and 4000 nm."); return;
    }
    setError("");
    try {
      const runSettings = { ...settings }; delete runSettings.candidate_parameter_draft;
      await onStart({ ...runSettings, reference_frame: reference.path, target, comparisons, excluded_frames: excluded, green_channel_confirmed: confirmed && retained.some((frame) => !!frame.bayer_pattern) },
        recovering && alignment?.identity === checkIdentity && alignment.files.size ? recovery === "registration" ? "catalog" : true : false);
      //record whether auto mode made choices
      void globalThis.fetch(`/api/jobs/${job.id}/reviewed-by`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ by: reviewerOf(auto) }) }).catch(() => {});
    } catch (reason) { setError(apiErrorMessage(reason, "Could not start EXOTIC")); }
  };

  const catalogGuides = solution?.state === "succeeded" && solution.planet_name === settings.planet_name.trim()
    && solution.reference_file === referencePath && solution.frame_review_revision === review.revision
    && Boolean(solution.calibrated) === Boolean(calibrated)
    ? (solution.markers ?? []).filter((marker) => {
      const represented = marker.kind === "catalog-target" ? target ? [target] : []
        : [...comparisons, ...suggestedMarkers.map((suggestion) => suggestion.pixel)];
      return !represented.some((point) => Math.hypot(point[0] - marker.pixel[0], point[1] - marker.pixel[1]) < 6);
    }) : [];
  const labelForComparison = (point: Pixel, index: number) => comparisonLabels[comparisonKey(point)] ?? `C${index + 1}`;
  const selectedLabels = comparisons.map(labelForComparison);
  const solvedReferenceReady = Boolean(displayedPreview && isReference && solution?.state === "succeeded"
    && solution.reference_file === referencePath && solution.frame_review_revision === review.revision
    && solution.planet_name === settings.planet_name.trim());
  const savingActivity: ReferenceActivity | null = step === "stars" && exclusionSaving ? { message: "Saving frame exclusions…" } : null;
  const preparation: ReferenceActivity | null = savingActivity ?? (step === "stars"
    ? !displayedPreview && !frameError && !frame.error ? { message: isReference ? "Loading reference frame…" : "Loading frame…" }
      : solvedReferenceReady || referenceActivity?.blocking === false ? null : referenceActivity : null);
  const frameActivity: ReferenceActivity | null = step === "frames" && preparingFrames && framePreparation
    ? { message: framePreparation.message ?? "Preparing calibrated frames…", completed: framePreparation.completed, total: framePreparation.total, blocking: false } : null;
  //bar follows whatever runs ahead
  const activity = preparation ?? (step === "stars" ? referenceActivity ?? diagnosticActivity : frameActivity ?? referenceActivity ?? diagnosticActivity);
  const activityLabel = preparation ? "Star-selection preparation" : frameActivity ? "Frame preparation"
    : step === "frames" && referenceActivity ? "Reference-frame preparation" : "Comparison-star check";
  const startBlockedReason = disabled ? "Starting EXOTIC…" : (frameReviewError || preparation?.message)
    ?? (planetCheckPending ? "Checking the observed planet…" : exclusionError ? "Retry saving frame exclusions before starting EXOTIC."
      : !framesReviewed ? "Return to Exclude frames and continue to star selection to confirm the frame selection."
        : !target ? "Select a target star with valid X and Y coordinates."
          : !comparisons.length ? "Select at least one comparison star."
            : !retained.length ? "Keep at least one science frame."
              : checkingTarget ? "Checking target before starting EXOTIC…"
                : targetWarningUnaccepted ? "Review the target warning before starting EXOTIC."
                  : !confirmed ? "Confirm the selected stars and observation settings." : null);

  const progressPercent = activity?.total && Number.isFinite(activity.total) && activity.total > 0
    && activity.completed !== undefined && Number.isFinite(activity.completed) && activity.completed >= 0 && activity.completed <= activity.total
    ? activity.completed / activity.total * 100 : null;
  const progressSummary = progressPercent === null ? "" :
    `${activityLabel === "Comparison-star check" ? `${activity!.completed} of ${activity!.total} frames · ` : ""}${Math.floor(progressPercent)}%`;
  const playback = step === "frames" ? <FramePlayback frames={review.frames} frameIndices={navigationIndices} index={index} ready={Boolean(rawPreview)} disabled={disabled}
    preloadable={effectiveFrameView === "calibrated" ? framePreparation?.frames ?? {} : undefined} pauseKey={playbackPauseKey} loadFrame={loadPlaybackFrame} onAdvance={advancePlayback} onFrame={moveToFrame} onPlayingChange={setPlaybackActive} onPreloadSettled={setPlaybackPreloaded} /> : null;

  const referenceAids = aidReference && <div hidden={step !== "stars" || !isReference}><ReferenceAids key={`${job.id}:${referencePath}:${review.revision}:${registering}`} jobId={job.id} reference={aidReference} planetName={settings.planet_name.trim()} auto={auto}
          autoStart={startReferenceWork && !mixedGain} preparingDuringReview={step === "frames"} compactPreview={compactReference}
          suggestDuringReview={step === "frames" && !register && !mixedGain && !frameChecksPending && !frameReviewError && !exclusionSaving && !exclusionError
            && (execution !== "browser" || playbackPreloaded)} excludedFrames={excluded} pixelScale={settings.pixel_scale}
          preparedPreview={preparedReference && preparedReference.file === referencePath && preparedReference.frame_review_revision === review.revision ? preparedReference : null}
          onActivity={receiveReferenceActivity}
          visibleGuideCount={catalogGuides.length} disabled={disabled} onPreview={receivePreview} onSolution={receiveSolution}
          onApplyTarget={canSelect ? (point) => {
            if (comparisons.some((comparison) => same(comparison, point))) {
              setError("Remove this star from the comparison list before selecting it as the target."); return;
            }
            setTargetInputs(point.map(String) as [string, string]); setConfirmed(false); setMode("comparison"); setError("");
          } : undefined}
          target={target} selectedComparisons={comparisons} comparisonLabels={selectedLabels} filterName={settings.filter_name} onSuggestedMarkers={receiveSuggestedMarkers}
          onRemoveComparison={(point) => { setComparisons(comparisons.filter(existing => Math.hypot(existing[0] - point[0], existing[1] - point[1]) >= 6)); setConfirmed(false); setError(""); }}
          onApplySuggestions={register || exclusionSaving || exclusionError ? undefined : (pixels) => {
            const next = [...comparisons];
            for (const point of pixels) {
              if (next.length >= 10) break;
              if (target && Math.hypot(point[0] - target[0], point[1] - target[1]) < 12) continue;
              if (!next.some((existing) => Math.hypot(point[0] - existing[0], point[1] - existing[1]) < 6)) next.push(point);
            }
            setComparisons(next); setConfirmed(false);
            setComparisonLabels(assignComparisonLabels(next, comparisonLabels));
            setError(next.length === comparisons.length ? "No additional suggestions fit. EXOTIC accepts up to ten distinct comparison stars." : "");
          }} /></div>;
  const catalogPixel = register && registering && aidReference && solution?.solver && !solution.superseded
    && solution.catalog_state === "ready" && solvedTargetPixel(solution, aidReference, planetName);
  const verifyField = catalogPixel && target && same(catalogPixel, target);
  const targetCheckProbe = referencePath && <ReferenceTargetCheck jobId={job.id} reference={referencePath} revision={review.revision}
    target={register && !verifyField ? null : target} excluded={excluded} paused={exclusionSaving} disabled={disabled} onCheck={receiveTargetCheck}
    verifySequence={verifyMasks} alignmentFiles={verifyField ? registrationFiles : alignmentFiles} registrationPlanet={verifyField ? planetName : undefined} />;

  //auto takes default steps until input needed
  const autoPublished = forecastTransit && (forecastTransit.period !== undefined ? Boolean(pairedTransit) : forecastOffset !== null && Math.abs(forecastOffset) >= 5) ? forecastTransit : null;
  //retry only a completed empty projection
  const missingLcoTarget = auto && headless && execution === "browser" && job.sourceName?.startsWith("LCO-")
    && canSelect && !recovery && !autoStarts && job.reviewedBy !== "person" && !manualParameters
    && !targetInputs.some(Boolean) && !comparisonInputs.some(Boolean) && !comparisons.length
    && !frameReviewError && !frameChecksIncomplete && !referenceActivity?.blocking && aidReference
    && (realigned || referencePath === retained[0]?.path) && useSolvedOrientation && solution?.solver && !solution.superseded
    && solution.width === aidReference.width && solution.height === aidReference.height
    && solution.catalog_state === "ready" && !solution.catalog_retry_at
    && solution.markers && !solution.markers.some(marker => marker.kind === "catalog-target");
  const alternateReference = firstRecovery ? retained[0]?.path
    : reference && !frameChecksIncomplete && (realign && step === "frames" || missingLcoTarget && !realigned)
    ? preferredCentralReference(reviewedFrames, [...excluded, reference.path, ...retainedWarnings.map(item => item.path)]) : null;
  const masks = verifyMasks ? targetMaskSelection(retained.map(frame => frame.path), currentTargetCheck?.sequence) : null;
  const matchedFiles = new Set(alignmentFiles.filter(path => currentTargetCheck?.aligned?.includes(path)));
  type AutoStepName = "siblings" | "exclude" | "exclude-masked" | "gain" | "register" | "verified" | "restore-coverage" | "restore-aligned" | "realign" | "stars" | "frames" | "reference" | "published" | "warning" | "confirm" | "start";
  const autoDecision = ((): AutoDecision<AutoStepName> | null => {
    if (!auto) return null;
    const wait = (message: string, patience?: number, giveUp?: string): AutoDecision<AutoStepName> => ({ kind: "wait", message, patience, giveUp });
    const stop = (message: string): AutoDecision<AutoStepName> => ({ kind: "blocked", message });
    //no transit means record and move on
    const unusable = (bad: string, message: string): AutoDecision<AutoStepName> => ({ kind: "blocked", message, bad });
    if (!connected) return stop("Connect your AAVSO observer code.");
    if (disabled) return wait("Starting EXOTIC", 10 * 60_000, "EXOTIC did not start.");
    if (autoStarts && error) return stop(error);
    if (exclusionError) return stop(exclusionError);
    if (exclusionSaving) return wait("Saving frame exclusions", 5 * 60_000, "Frame exclusions did not save.");
    const lookupDue = Boolean(lookupName && !manualParameters && lookupName.length <= 80 && !/[\u0000-\u001f\u007f/\\]/.test(lookupName));
    const lookupSettled = !lookupDue || planetChoice?.source === "manual" || planetChoice?.source === "confirmed"
      || Boolean(currentPlanetLookup && (["resolved", "saved", "ambiguous"].includes(currentPlanetLookup.state)
        || currentPlanetLookup.state === "unavailable" && catalogHost(planetName)));
    if (!lookupSettled) return wait("Checking the observed planet", 5 * 60_000, "Could not verify the planet in NASA’s catalog. Enter the full planet designation.");
    if (!catalogHost(planetName)) {
      const none = currentPlanetLookup?.recommendation;
      return none?.noTransit ? unusable("No transit in these frames", none.reason.split(" falls in these frames. ")[1] ?? "") : stop("Planet not identified. Enter the full planet designation.");
    }
    if (needsCandidateFit) {
      const draft = settings.candidate_parameter_draft;
      if (!settings.planetary_parameters && !draft?.loaded) {
        return wait("Checking candidate fit parameters", 35_000, "Candidate catalog request timed out. Try again shortly.");
      }
      const warning = draft?.warnings.find(text => text.includes("false positive"));
      if (warning) return stop(warning);
      if (publishedCheck && !checkedFit) return wait("Checking published fit parameters", 55_000, "Candidate catalog request timed out. Try again shortly.");
      if (!settings.planetary_parameters) return stop(candidateParametersRequired);
    }
    //wait for transit lookup before continuing
    const siblingKey = `${review.revision}\n${planetName}`;
    if (!needsCandidateFit && planetTimingTimes.length && siblingsChecked !== siblingKey) {
      return wait("Checking for other planets’ transits", 3 * 60_000, "Could not check for other planets’ transits in these frames.");
    }
    if (headless && recovery && !recovering && !realigned && !autoStarts)
      return stop("Left for you to review. Check the saved selection before retrying.");
    const restoreCount = excluded.filter(path => restoredClouds.has(path)).length;
    if (step === "stars" && (realign || restoreCount || recovering && (frameChecksIncomplete
        || recovery === "coverage" && !alignment && reference && retainedWarnings.some(item => failedLcoAstrometry(reviewedFrames[item.index], reference, transitWarnings[item.path])))))
      return { kind: "act", step: "frames", key: "recheck", message: "Rechecking frames" };
    const waitForFrames = () => {
      if (framePreparation?.state === "failed") return stop(framePreparation.message || preparationError || "Frame checks failed.");
      if (preparationError) return wait(preparationError, 2 * 60_000, preparationError);
      return wait(framePreparation?.total ? `Checking frames ${framePreparation.completed} of ${framePreparation.total}` : "Checking frames", 20 * 60_000, "Frame checks stopped making progress.");
    };
    if (recovering && frameChecksIncomplete) return waitForFrames();
    //solve directly on the first image
    if (firstRecovery && !realigned && (!reference || alternateReference === reference.path || frameReviewError || retainedWarnings.length
        || keptTimes.length !== retained.length || keptTimes.some((time, i) => !Number.isFinite(Date.parse(time))
          || i > 0 && Date.parse(time) <= Date.parse(keptTimes[i - 1]))))
      return stop("Left for you to review. Check the saved selection before retrying.");
    if (register || alignment?.timing) {
      if (publishedKey && publishedTransit?.key !== publishedKey)
        return wait("Checking published transit times", 2 * 60_000, "Could not check published transit times.");
      if (prediction?.missed && !pairedTransit && !forecastTransit) return stop("Could not check published transit times.");
      if (timingChanged || pairedTransit && !verifiedPair)
        return unusable("Too little transit coverage", "A consistent published period and transit time could not be verified in these frames.");
    }
    if (realign && recovery === "locate" && (savedStars || referencePath !== retained[0]?.path))
      return stop("Left for you to review. Check the saved selection before retrying.");
    if (recovery === "gain" && (!review.gain_groups?.length
        || review.gain_groups.some(group => retained.some(frame => !Number.isInteger(group[frame.path]))))) return stop(detectorGainReview);
    if (register && !registering) {
      if (job.reviewedBy !== "auto" && savedStars)
        return stop("Left for you to review. Check the saved selection before retrying.");
      if (step !== "frames") return { kind: "act", step: "frames", key: "registration-frames", message: "Rechecking frames" };
      if (mixedGain) return stop(detectorGainReview);
      if (!fullTransit?.inside || !searchEphemeris?.duration || registrationFiles.length > 320
          || !sampledTransit(timedFrames, new Set(registrationFiles), fullTransit.nearest, searchEphemeris.duration, review.minimum_fit_frames ?? 5))
        return unusable("Too few usable frames", "The usable frames do not establish transit coverage for independent alignment.");
      return { kind: "act", step: "register", key: "registration", message: "Solving the first usable frame" };
    }
    if (restoreCount) return { kind: "act", step: "restore-coverage", key: "restore-coverage", message: "Rechecking transit coverage",
      note: `Restored ${restoreCount} dim frames with measurable stars` };
    if (!register && tooShort && transitUnusable) return unusable(transitUnusable.bad, transitUnusable.note);
    const archiveTiming = headless && isArchiveSource(job.sourceName) && keptTimes.length === retained.length
      && !ownParameters && !chosenMidTransit && !pairedTransit && siblingTiming?.revision === review.revision ? siblingTiming : null;
    const verified = publishedKey && publishedTransit?.key === publishedKey && publishedTransit.verifiedEphemeris;
    const verifiedTiming = verified && catalogEphemeris && verified.published === undefined
      && verified.period === catalogEphemeris.period && verified.tranmid === catalogEphemeris.tranmid
      && verified.duration === catalogEphemeris.duration && verified.periodUncertainty === catalogEphemeris.periodUncertainty
      && verified.tranmidUncertainty === catalogEphemeris.tranmidUncertainty;
    //exclude partial or edited sequences
    const fullSequence = verifiedTiming && !excluded.length && keptTimes.length === review.frames.length
      && job.reviewedBy !== "person" && planetChoice?.source !== "manual" && !manualParameters;
    if (archiveTiming && !register) {
      const candidate = archiveTiming.match.candidates.find(candidate => planetCatalogKey(candidate.name) === planetCatalogKey(planetName));
      if (publishedKey && publishedTransit?.key === publishedKey && !forecastTransit
          && transitBetweenVisits(keptTimes, catalogEphemeris, candidate)) {
        return unusable(fullSequence && archiveTiming.match.candidates.length === 1 ? "Transit between observing blocks" : "Too little transit coverage",
          "The predicted transit falls entirely between observing blocks.");
      }
      if (job.sourceName?.startsWith("MicroObservatory-") && excluded.length && transitLostToGap(keptTimes, catalogEphemeris, candidate)) {
        return unusable("Too little transit coverage", "A gap in the retained frames covers nearly the entire predicted transit.");
      }
    }
    //restored stars may predate cloud screening
    const recheckAuto = headless && recheckFrames && execution === "browser";
    const recheckNoirlab = recheckAuto && job.sourceName?.startsWith("NOIRLab-") && job.reviewedBy !== "person"
      && planetChoice?.source !== "manual" && !ownParameters && !chosenMidTransit;
    if (step === "stars" && recheckAuto && (job.sourceName?.startsWith("MicroObservatory-") || recheckNoirlab)
        && (frameChecksIncomplete || retainedWarnings.length)) {
      return { kind: "act", step: "frames", key: `screen:${excluded.length}`, message: "Rechecking frames" };
    }
    if (step === "frames") {
      if (frameChecksIncomplete) return waitForFrames();
      if (!needsCandidateFit && planetTimingTimes.length) {
        const timing = siblingTiming;
        if (timing && timing.revision === review.revision && timing.planet === planetName && autoSiblings !== siblingKey) {
          return { kind: "act", step: "siblings", key: `siblings:${siblingKey}`, message: "Checking for other planets’ transits" };
        }
      }
      const flagged = retainedWarnings.map(item => item.path);
      const savedReference = recheckNoirlab && reference && flagged.includes(reference.path) && (targetInputs.some(Boolean) || comparisons.length);
      //stop only after exclusions settle
      const checked = framePreparation?.state === "succeeded" && framePreparation.revision === review.revision
        && framePreparation.completed === review.frames.length && framePreparation.total === review.frames.length
        && !frameReviewError && reference;
      const singlePlanet = currentPlanetLookup?.state === "resolved" && currentPlanetLookup.choices?.length === 1
        && currentPlanetLookup.choices[0] === planetName && planetChoice?.source !== "manual";
      if (checked && singlePlanet && (!flagged.length || savedReference) && job.reviewedBy !== "person"
          && archiveTiming?.planet === planetName && autoSiblings === siblingKey && archiveTiming.match.candidates.length === 1
          && archiveTiming.match.candidates[0].name === planetName && publishedKey && !forecastTransit
          && transitUnusable && transitTiming && !transitTiming.inside && !transitTiming.partial
          && spanStart !== undefined && spanEnd !== undefined && catalogEphemeris
          && missesArchiveTransit(spanStart, spanEnd, catalogEphemeris, archiveTiming.match.candidates[0], excluded.length > 0)) {
        if (verifiedTiming) return unusable(fullSequence ? "Transit outside observing window" : transitUnusable.bad, transitUnusable.note);
        if (savedReference && publishedTransit?.key !== publishedKey)
          return wait("Checking published transit times", 2 * 60_000, "Could not check published transit times.");
      }
      if (flagged.length && !register) {
        if (savedReference)
          return stop("The saved reference frame is flagged. Review it before changing the selected stars.");
        const kept = retained.length - flagged.length;
        if (kept < Math.max(1, review.minimum_fit_frames ?? 1) && flagged.every(path => transitWarnings[path]))
          return unusable("Too few usable frames", "Possible transits of other planets overlap these frames. Review the predicted times.");
        if (kept < Math.max(1, review.minimum_fit_frames ?? 1)) return stop(`${flagged.length} of ${retained.length} frames are flagged. Excluding them leaves ${kept}, too few for EXOTIC.`);
        return { kind: "act", step: "exclude", key: `exclude:${excluded.length}:${flagged.length}`, message: "Excluding flagged frames",
          note: `${flagged.length} flagged ${flagged.length === 1 ? "frame" : "frames"} excluded` };
      }
      if (frameReviewError) return stop(frameReviewError);
      if (gainGroup) return { kind: "act", step: "gain", key: "gain", message: "Selecting frames with matching detector gain",
        note: `Kept ${gainGroup.size} of ${retained.length} frames with consistent detector gain and transit coverage` };
      if (mixedGain) return stop(detectorGainReview);
      if (!reference) return stop("No frame can serve as the reference image.");
      if (realign) return alternateReference
        ? { kind: "act", step: "realign", key: "realign", message: "Trying a different reference frame",
          note: firstRecovery ? "Using the first retained image for star selection" : "Selected a new reference after losing the target" }
        : unusable("Target lost", "No other clear reference frame is available.");
      return { kind: "act", step: "stars", key: `stars:${excluded.length}`, message: "Opening star selection" };
    }
    if (!framesReviewed) return { kind: "act", step: "frames", key: `frames:${excluded.length}`, message: "Rechecking frames" };
    if (gainGroup) return { kind: "act", step: "frames", key: "gain-frames", message: "Checking detector gains" };
    if (mixedGain) return stop(detectorGainReview);
    if (referenceIndex >= 0 && index !== referenceIndex) return { kind: "act", step: "reference", key: `reference:${referenceIndex}`, message: "Opening the reference frame" };
    if (frame.error || frameError) return stop(frame.error || frameError);
    if (preparation) return wait(preparation.message, 30 * 60_000);
    const solved = solution?.state === "succeeded" && solution.solver !== "header" && solution.reference_file === referencePath
      && solution.frame_review_revision === review.revision && solution.planet_name === planetName;
    if (!solved || !solution) {
      const idle = Boolean(solution && !plateSolveActive(solution.state));
      const stopped = solution?.state === "failed" && !solution.submission_id && !solution.superseded;
      return wait("Plate solving the reference frame", stopped ? 6000 : idle ? 2 * 60_000 : 30 * 60_000,
        solution?.state === "failed" ? `Plate solving failed. ${solution.message ?? ""}`.trim() : "Plate solving did not finish. Select the target and comparison stars yourself.");
    }
    if (solution.catalog_state === "pending") return wait("Looking up the target and catalog stars", 10 * 60_000, "The catalog lookup did not finish.");
    if (!target && (solution.catalog_state === "unavailable" || solution.catalog_retry_at)) {
      return wait("Retrying target catalog lookup", 2 * 60_000, "Target catalog unavailable. Try again shortly.");
    }
    if (!target) {
      const missing = "The target star was not located on the solved image. Select it yourself.";
      if (missingLcoTarget) return alternateReference
        ? { kind: "act", step: "realign", key: "realign", message: "Trying a different reference frame" }
        : stop(missing);
      return wait("Locating the target star", 90_000, missing);
    }
    if (register) {
      if (!verifyField || referencePath !== registrationFiles[0])
        return unusable("Target star not found", "The independent plate solution did not verify the selected target.");
      if (checkingTarget) return wait("Matching the target and field stars across the night", 10 * 60_000, "The target check did not finish.");
      const checked = new Set(registrationFiles.filter(path => currentTargetCheck?.aligned?.includes(path)));
      const alternate = currentTargetCheck?.alternateReference;
      if (!replacement && currentTargetCheck?.state === "clear" && currentTargetCheck.aligned?.length === 0
          && alternate && registrationFiles.indexOf(alternate) > 0 && fullTransit?.inside && searchEphemeris?.duration
          && sampledTransit(timedFrames, new Set(registrationFiles.slice(registrationFiles.indexOf(alternate))), fullTransit.nearest,
            searchEphemeris.duration, review.minimum_fit_frames ?? 5))
        return { kind: "act", step: "register", key: "replacement", message: "Solving a clearer reference frame",
          note: "Rechecking the target on a clearer reference frame" };
      if (!fullTransit?.inside || !searchEphemeris?.duration || currentTargetCheck?.state !== "clear" || !checked.has(referencePath)
          || !sampledTransit(timedFrames, checked, fullTransit.nearest, searchEphemeris.duration, review.minimum_fit_frames ?? 5))
        return unusable("Too few usable frames", `Verified alignment in ${checked.size} of ${registrationFiles.length} frames. Insufficient transit coverage.`);
      return { kind: "act", step: "verified", key: "verified", message: "Saving verified alignment",
        note: `Matched the target and field stars in ${checked.size} of ${reviewedFrames.length} frames` };
    }
    if (verifyMasks) {
      if (checkingTarget) return wait("Checking target pixels across the night", 10 * 60_000, "The target check did not finish.");
      if (!masks) return unusable("Target not measurable", "Could not verify the target pixels in every retained frame.");
      if (masks.saturated && targetMaskSelection(review.frames.map(frame => frame.path), currentTargetCheck?.sequence)?.saturated)
        return unusable("Target saturated throughout", `The target is saturated in all ${review.frames.length} frames.`);
      if (masks.rejected.size) {
        if (maskApplied) return unusable("Target not measurable", "Target masks changed with the new reference. Check the target position.");
        const clean = timedFrames.filter(frame => !excludedSet.has(frame.path) && !masks.rejected.has(frame.path)).map(frame => frame.time);
        const midpoint = exoticMidpoint(clean, searchEphemeris);
        const half = (searchEphemeris?.duration ?? 0) / 48;
        const offsets = clean.map(time => Date.parse(time) / 86400000 + 2440587.5 - (midpoint?.nearest ?? 0));
        if (clean.length < Math.max(5, review.minimum_fit_frames ?? 0) || clean.length !== retained.length - masks.rejected.size
            || !midpoint?.inside || !offsets.some(t => t < 0 && t >= -half) || !offsets.some(t => t > 0 && t <= half))
          return unusable("Target not measurable", `${clean.length} frames have clear target pixels. Check the transit coverage before fitting.`);
        if (referenceActivity || diagnosticActivity) return wait("Waiting for star checks", 30 * 60_000);
        return { kind: "act", step: "exclude-masked", key: "exclude-masked", message: "Keeping clear target pixels",
          note: `Excluded ${masks.rejected.size} frames with invalid target pixels` };
      }
      if (currentTargetCheck?.state !== "clear") return unusable("Target not measurable", "Check the target position on the reference frame.");
    }
    if (!settings.filter_name.trim()) return stop("Choose the observation filter.");
    if (!comparisons.length && referenceActivity?.comparison === "empty") return unusable("No comparison stars", referenceActivity.message);
    if (!comparisons.length && referenceActivity?.comparison === "failed") return stop(`Comparison-star check failed. ${referenceActivity.message}`);
    if (!comparisons.length) return wait(referenceActivity?.message ?? "Choosing comparison stars", referenceActivity ? 30 * 60_000 : 2 * 60_000,
      "Comparison-star checks did not finish. Try again shortly.");
    const running = referenceActivity ?? diagnosticActivity;
    if (running) return wait(running.message, 30 * 60_000);
    if (checkingTarget) return wait("Checking the target star", 10 * 60_000, "The target check did not finish.");
    if (alignment && (alignment.identity !== checkIdentity || currentTargetCheck?.state !== "clear"))
      return stop("Left for you to review. Recheck the target position after alignment.");
    if (publishedKey && publishedTransit?.key !== publishedKey) return wait("Checking published transit times", 2 * 60_000, "Could not check published transit times.");
    if (matchedFiles.size && transitWarning && !autoPublished && currentTargetCheck?.state === "clear" && searchEphemeris?.duration) {
      const full = exoticMidpoint(planetTimingTimes, searchEphemeris);
      if (full?.inside && alignedTransitCoverage(timedFrames, excludedSet, matchedFiles, full.nearest, searchEphemeris.duration))
        return { kind: "act", step: "restore-aligned", key: "restore-aligned", message: "Restoring aligned frames",
          note: `Verified the target and field stars in ${matchedFiles.size} frames with failed astrometry` };
    }
    if (autoPublished && settings.mid_transit !== autoPublished.midpoint) {
      return { kind: "act", step: "published", key: `published:${autoPublished.midpoint}`, message: "Using the published transit time", note: "Search started at the published transit time" };
    }
    if (transitWarning) return transitUnusable ? unusable(transitUnusable.bad, transitUnusable.note) : stop(transitWarning);
    const unmeasurable = unmeasurableTarget(targetWarning);
    if (unmeasurable) return unusable(unmeasurable, targetWarning!.message);
    if (targetWarningUnaccepted) {
      return { kind: "act", step: "warning", key: `warning:${targetWarningKey}`, message: "Accepting the target warning", note: `Target warning accepted: ${targetWarning?.message ?? ""}`.trim() };
    }
    if (!confirmed) return { kind: "act", step: "confirm", key: `confirm:${autoStarts}:${target.join()}:${comparisons.length}:${settings.mid_transit ?? ""}`, message: "Confirming the selection" };
    return { kind: "act", step: "start", key: `start:${autoStarts}`, message: "Starting EXOTIC" };
  })();
  //each step matches a button press
  const takeAutoStep = (name: AutoStepName) => {
    if (name === "siblings") setAutoSiblings(`${review.revision}\n${planetName}`);
    else if (name === "gain") {
      if (gainGroup) changeExclusions(reviewedFrames.filter(item => !gainGroup.has(item.path)).map(item => item.path));
    }
    else if (name === "register") {
      const first = registering ? currentTargetCheck?.alternateReference : registrationFiles[0];
      if (!first || !registrationFiles.includes(first) || registering && replacement) return;
      if (registering) {
        setReplacement(first);
        returnToFrames();
      }
      selectReference(first, referencePath === first ? referencePreview : null);
      setTargetCheck(null);
      setIndex(reviewedFrames.findIndex(frame => frame.path === first));
      setRegistering(true);
    }
    else if (name === "verified") {
      const files = new Set(registrationFiles.filter(path => currentTargetCheck?.aligned?.includes(path)));
      setAlignment({ identity: checkIdentity, files, timing: verifiedPair ?? undefined });
      setTargetCheck(null);
      changeExclusions(reviewedFrames.filter(item => !files.has(item.path)).map(item => item.path));
      returnToFrames();
    }
    else if (name === "exclude-masked") {
      if (!masks) return;
      const next = [...excluded, ...masks.rejected];
      const preferred = referencePath && masks.rejected.has(referencePath) ? preferredCentralReference(reviewedFrames, next) : null;
      changeExclusions(next, preferred);
      if (preferred) selectReference(preferred, null);
      setMaskApplied(true);
      returnToFrames();
    }
    else if (name === "restore-coverage") changeExclusions(excluded.filter(path => !restoredClouds.has(path)));
    else if (name === "restore-aligned") {
      setAlignment({ identity: checkIdentity, files: matchedFiles });
      changeExclusions(excluded.filter(path => !matchedFiles.has(path)));
      returnToFrames();
    }
    else if (name === "realign") {
      if (!alternateReference) return;
      selectReference(alternateReference, null);
      setIndex(reviewedFrames.findIndex(item => item.path === alternateReference));
      setRealigned(true);
    }
    else if (name === "exclude") {
      const next = [...excluded, ...retainedWarnings.map(item => item.path)];
      changeExclusions(next, freshLiverpool ? riseReferenceAfterTwilight(reviewedFrames, timedFrames, next) : null);
    }
    else if (name === "stars") proceedToStars();
    else if (name === "frames") returnToFrames();
    else if (name === "reference") moveToFrame(referenceIndex);
    else if (name === "published") {
      if (autoPublished) setSettings(current => current && { ...current, mid_transit: autoPublished.midpoint, mid_transit_uncertainty: autoPublished.uncertainty,
        mid_transit_source: autoPublished.label, mid_transit_period: autoPublished.period, mid_transit_period_uncertainty: autoPublished.periodUncertainty });
    } else if (name === "warning") setAcceptedTargetWarning(targetWarningKey);
    else if (name === "confirm") setConfirmed(true);
    else if (name === "start") { setAutoStarts(count => count + 1); void start(); }
  };
  const autoDriver = autoDecision && <AutoReview decision={autoDecision} onStep={takeAutoStep} onStatus={status => {
    const missing = status.message === candidateParametersRequired || status.message.startsWith("Candidate catalog request timed out");
    onAuto?.(status.state === "blocked" && missing && isCandidate(planetName)
      ? { ...status, candidate: planetName, temporary: Boolean(publishedCheck && (!checkedFit || checkedFit.temporary)) || !settings.candidate_parameter_draft?.loaded
        || settings.candidate_parameter_draft.warnings.some(text => text.includes("could not be checked")) } : status);
  }} />;
  const candidateParameters = needsCandidateFit && <CandidateParameters key={planetName} planet={planetName}
    value={settings.planetary_parameters} draft={settings.candidate_parameter_draft} disabled={disabled}
    onChange={(parameters, draft) => {
      setSettings(current => current?.planet_name.trim() === planetName ? { ...current, planetary_parameters: parameters,
        candidate_parameter_draft: draft, planetary_parameter_sources: parameters ? draft?.sources : undefined } : current);
      setError(""); setConfirmed(false);
    }} />;
  if (autoDecision && headless) return <div hidden>{candidateParameters}{referenceAids}{step === "stars" && targetCheckProbe}{autoDriver}</div>;

  //solve and star check start during review
  const aheadActivity = !activity && step === "frames" && (execution === "browser" || localHelper) ? referenceActivity ?? diagnosticActivity : null;
  return <section className="observation-review">
    {autoDriver}
    {auto && step === "frames" && candidateParameters && <div hidden>{candidateParameters}</div>}
    <BackgroundStep activity={aheadActivity ? { title: job.target || job.sourceName, message: aheadActivity.message, percent: null, runtime: localHelper ? "helper" : "browser" } : null} />
    {activity && createPortal(<div className="star-preparation" role="status" aria-live="polite">
      <LoaderCircle className="spin" aria-hidden="true" /><span>{activity.message}{progressSummary && <> {progressSummary}</>}</span>
      <ActivityElapsed key={`${job.id}:${activity.startedAt ?? activityLabel}`} startedAt={activity.startedAt} label="Elapsed" className="star-preparation__elapsed" />
      {(execution === "browser" || localHelper) && <KeepRunningAction
        activity={{ title: job.target || job.sourceName, message: `${activity.message}${progressSummary ? ` ${progressSummary}` : ""}`, percent: progressPercent, showPercent: false, runtime: localHelper ? "helper" : "browser" }} />}
      {progressPercent !== null && <div className="star-preparation__track" role="progressbar" aria-label={activityLabel}
        aria-valuetext={`${activity.message} ${progressSummary}`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.floor(progressPercent)}>
        <i style={{ width: `${progressPercent}%` }} />
      </div>}
    </div>, document.body)}
    <div aria-busy={Boolean(preparation)}
      onClickCapture={(event) => {
        if (preparation && event.target instanceof Element && !event.target.closest("[data-review-ui]") && event.target.closest("button, input, select, textarea")) {
          event.preventDefault(); event.stopPropagation();
        }
      }}
      onKeyDownCapture={(event) => {
        if (preparation && event.key !== "Tab" && event.target instanceof Element && !event.target.closest("[data-review-ui]") && event.target.closest("button, input, select, textarea")) {
          event.preventDefault(); event.stopPropagation();
        }
      }}
      onChangeCapture={(event) => {
        if (preparation && event.target instanceof Element && !event.target.closest("[data-review-ui]")) { event.preventDefault(); event.stopPropagation(); }
      }}>
    <div className="review-heading">
      <nav data-review-ui className="record-tabs review-steps" aria-label="Reduction steps">
        <button className={step === "frames" ? "active" : ""} aria-current={step === "frames" ? "step" : undefined} disabled={disabled} onClick={returnToFrames}>1. Exclude frames</button>
        <button className={step === "stars" ? "active" : ""} aria-current={step === "stars" ? "step" : undefined} disabled={disabled || !framesReviewed} onClick={continueToStars}>2. Select stars</button>
      </nav>
      <h2>{step === "frames" ? "Review your frames" : "Choose your stars"}</h2>
      <p className="review-observation" aria-label="Current observation">
        <strong>{planetName || job.target?.trim() || "Planet not selected"}</strong>
        <span>{retained.length.toLocaleString()} {retained.length === 1 ? "frame" : "frames"} selected</span>
      </p>
      {suggestedPlanet && <div className="review-help" role="status">
        <p>{!suggestedPlanet.noTransit && <strong>{suggestedPlanet.name} · {suggestedPlanet.confidence} confidence.</strong>} {suggestedPlanet.reason}
          {planetChoice && planetChoice.source !== "suggested" && planetName !== suggestedPlanet.name && <> Your selection is kept.</>}</p>
      </div>}
      {siblingNote && <p className="review-help" role="status">{siblingNote}</p>}
      {transitNote && <p className="review-help" role="status">{transitNote}</p>}
      {transitWarning && <p className="field-note field-note--error" role="status">{transitWarning}</p>}
      {!disabled && planetName && <EclipsingBinaryNote planet={planetName} times={keptTimes} />}
      {(exclusionError || exclusionSaving) && <p className={`field-note${exclusionError ? " field-note--error" : ""}`} role="status">
        {exclusionError ? <>{exclusionError} <button className="secondary-button" onClick={() => exclusionSaver.current?.save(excluded)}>Retry save</button></>
          : "Saving frame exclusions…"}
      </p>}
    </div>
    <div className={finderStyles.viewControls}>
      <button data-review-ui className="secondary-button" aria-expanded={!finderCollapsed} onClick={() => setFinderCollapsed((value) => !value)}>{finderCollapsed ? "Show finder chart" : "Minimize finder chart"}</button>
    </div>
    <div className={`review-layout ${finderStyles.workbench}${finderCollapsed ? ` ${finderStyles.collapsed}` : ""}`}>
      <div ref={previewPanel} className="review-images" role="region" aria-label="Selected frame preview" tabIndex={-1}>
        <div data-review-ui className="review-frame-nav"><button className="icon-button" aria-label="Previous frame" disabled={previousFrame === undefined || disabled} onClick={() => previousFrame !== undefined && moveToFrame(previousFrame)}><ArrowLeft /></button><label>Frame <select value={index} disabled={disabled} onChange={(event) => moveToFrame(Number(event.target.value))}>{excluded.includes(frame.path) && <option value={index} disabled>{index + 1} · {frame.name} (excluded)</option>}{frameOptions}</select></label><button className="icon-button" aria-label="Next frame" disabled={nextFrame === undefined || disabled} onClick={() => nextFrame !== undefined && moveToFrame(nextFrame)}><ArrowRight /></button></div>
        {step === "frames" && review.frame_preparation && <div className="frame-calibration-view">
          <label>View <select aria-label="Frame pixel view" value={effectiveFrameView} disabled={disabled || !reductionImagesAvailable} onChange={event => {
            setFrameView(event.target.value as "calibrated" | "uploaded"); setFrameError(""); setPlaybackPauseKey(value => value + 1);
          }}>{reductionImagesAvailable && <option value="calibrated">Reduction images</option>}<option value="uploaded">Uploaded images</option></select></label>
          <span>{effectiveFrameView === "uploaded" ? frame.calibration_error ? "Calibration failed; showing uploaded pixels."
            : !reductionImagesAvailable ? preparedCurrent ? "Uploaded pixels; no compatible calibration available." : "Uploaded pixels; checking calibration…"
              : "Uploaded pixels; calibration has not been added to this view." : !preparedCurrent ? "Preparing this frame…"
            : frame.calibration_error ? "Calibration failed; showing uploaded pixels."
              : frame.calibration?.existing_calibration ? `Uploaded calibration preserved (${frame.calibration.existing_steps?.join(", ") || "steps unspecified"}).`
                : frame.calibration?.applied?.length ? `${frame.calibration.full_calibration ? "Calibrated" : "Partially calibrated"}: ${frame.calibration.applied.join(", ")}.${frame.calibration.applied.includes("flat") ? "" : " No flat correction."}`
                  : "Uploaded pixels; no compatible calibration available."}</span>
        </div>}
        <div className="review-image-wrap">
          {viewerPreview ? <FitsFrameViewer preview={viewerPreview} display={display} onDisplayChange={setDisplay} frameCount={review.frames.length} frameIndex={index}
              onFrame={moveToFrame} disabled={disabled} excluded={excluded.includes(frame.path)} loading={!displayedPreview && !viewerError}
              loadError={viewerError} loadingDelayMs={step === "frames" ? 250 : 0} preserveWhileLoading={step === "frames" && previewView === effectiveFrameView && viewerPreview.file === frame.path}
              showFrameNavigation={false} viewportAspectRatio={viewportFrame ? viewportFrame.width / viewportFrame.height : undefined}
              selectionLabel={step === "frames" ? `Review frame ${index + 1}` : mode === "target" ? "Select target star on reference image" : "Select comparison star on reference image"}
              onSelectPixel={canSelect && !preparation ? (point) => {
                if (mode === "target") { setTargetInputs(point.map(String) as [string, string]); setConfirmed(false); setMode("comparison"); setError(""); }
                else addComparison(point);
              } : undefined}
              markers={displayedPreview && !viewerError && step === "stars" && isReference ? [
                ...(target ? [{ pixel: target, label: "Target", kind: "target" as const }] : []),
                ...comparisons.map((pixel, i) => ({ pixel, label: labelForComparison(pixel, i), kind: "comparison" as const })),
                ...suggestedMarkers.filter((marker) => !comparisons.some((point) => Math.hypot(point[0] - marker.pixel[0], point[1] - marker.pixel[1]) < 6)),
                ...catalogGuides,
              ] : []}>{playback}</FitsFrameViewer>
              : viewerError ? <p className="review-image-error" role="alert">{viewerError}</p>
                : <span className="review-preview-status"><LoaderCircle className="spin" /> Loading frame</span>}
        </div>
        {frameError && <button className="secondary-button" onClick={() => moveToFrame(index)}>Retry loading frame</button>}
        {!viewerPreview && playback}
        {step === "frames" && review.frame_preparation && Boolean(frame.calibration_error || rawPreview?.calibration.warnings?.length || preparationError || framePreparation?.state === "failed") && <div className="frame-calibration-note">
          {(frame.calibration_error || !!rawPreview?.calibration.warnings?.length) && <details><summary>Calibration details</summary>
            {frame.calibration_error && <p className="field-note field-note--error" role="alert">{frame.calibration_error}
              <button className="text-button" onClick={() => { cache.current.clear(); scrubCache.current.clear(); setPreviewView(""); setFrameError(""); setPreparationRetry(value => value + 1); }}>Retry preparation</button></p>}
            {rawPreview?.calibration.warnings?.map(warning => <p key={warning}>{warning}</p>)}
          </details>}
          {(preparationError || framePreparation?.state === "failed") && <p className="field-note field-note--error" role="alert">{preparationError || framePreparation?.message}
            <button className="text-button" onClick={() => { cache.current.clear(); scrubCache.current.clear(); setPreviewView(""); setFrameError(""); setPreparationRetry(value => value + 1); }}>Retry preparation</button></p>}
        </div>}
        {step === "stars" && <div className="review-frame-facts"><span>Reference: {reference?.name}</span>
          {!isReference && <>
            <p className="review-help">Your stars are saved on the reference frame. Return there to view their markers or select stars.</p>
            <button data-review-ui className="secondary-button" disabled={disabled} onClick={() => moveToFrame(review.frames.findIndex((item) => item.path === referencePath))}>Return to reference frame</button>
            <button className="text-button" disabled={disabled || Boolean(preparation) || Boolean(frame.error) || !rawPreview} onClick={useFrameAsReference}>Use this frame as reference</button>
          </>}
        </div>}
        {referenceAids}
      </div>
      <FinderChart jobId={job.id} planetName={settings.planet_name.trim()} orientation={chartOrientation} field={chartField} nominal={nominalPointing} active={chartActive} />
      {!auto && gainConflicts.length > 0 && <p role="alert" className="field-note field-note--error">
        Detector gain differs from the first included frame on {gainConflicts.length === 1 ? "frame" : "frames"} {gainConflicts.slice(0, 10).join(", ")}{gainConflicts.length > 10 ? "…" : ""}. {detectorGainReview}
      </p>}
      {step === "frames" ? <FrameReviewList frames={reviewedFrames} reference={reference} excluded={excluded} transits={transitWarnings} index={index} filter={frameFilter} disabled={disabled} checksPending={frameChecksIncomplete} checksCompleted={framePreparation?.completed}
        onFrame={moveToFrame} onFilter={(value) => { setPlaybackPauseKey(key => key + 1); setFrameFilter(value); }} onExclusions={changeExclusions} /> : <div className="review-stars">
        <fieldset disabled={disabled || !isReference || Boolean(reference?.error)} className="review-coordinate-fields" onFocus={() => setMode("target")}><legend>Target star</legend>{(["X", "Y"] as const).map((label, i) => <label key={label}>{label}<input type="number" min={0} max={(i === 0 ? reference?.width : reference?.height) ? (i === 0 ? reference?.width ?? 1 : reference?.height ?? 1) - 1 : 0} value={targetInputs[i]} onChange={(event) => { const next: [string, string] = [...targetInputs]; next[i] = event.target.value; setTargetInputs(next); setConfirmed(false); }} /></label>)}</fieldset>
        <fieldset disabled={disabled || !isReference || Boolean(reference?.error)} className="review-coordinate-fields" onFocus={() => setMode("comparison")}><legend>Comparison stars</legend>{(["X", "Y"] as const).map((label, i) => <label key={label}>{label}<input type="number" min={0} value={comparisonInputs[i]} onChange={(event) => { const next: [string, string] = [...comparisonInputs]; next[i] = event.target.value; setComparisonInputs(next); }} /></label>)}<button className="secondary-button" type="button" onClick={() => addComparison(parsePixel(comparisonInputs))}>Add</button></fieldset>
        <p className="review-help">{comparisons.length} comparison star{comparisons.length === 1 ? "" : "s"} selected (up to 10).</p>
        <ul className="review-star-list" aria-label="Selected comparison stars">{comparisons.map((point, i) => <li key={`${point[0]}-${point[1]}`}><span><strong className="comparison-star-id">{labelForComparison(point, i)}</strong> <span className="comparison-star-coordinates">X {point[0]} · Y {point[1]}</span></span><button className="icon-button" aria-label={`Remove comparison star ${labelForComparison(point, i)}`} disabled={disabled} onClick={() => { setComparisons(comparisons.filter((_, item) => item !== i)); setConfirmed(false); }}><Trash2 /></button></li>)}</ul>
        {referencePath && <ComparisonDiagnostics auto={auto} jobId={job.id} reference={referencePath} revision={review.revision} target={target} comparisons={comparisons} comparisonLabels={selectedLabels} excluded={excluded} disabled={disabled} onActivity={receiveDiagnosticActivity} onCull={cullComparisons} />}
      </div>}
    </div>
    {step === "stars" && <details className="review-settings" open><summary>Confirm observation settings · {review.telescope}</summary>{review.submission_setup?.status === "manual" && <p className="field-note" role="status">{review.submission_setup.message}</p>}{retained.some((frame) => !!frame.bayer_pattern) && <p className="review-help">Color camera: {reference?.bayer_pattern ?? "mixed Bayer patterns"}. The reduction uses the green channel. Confirm its filter or measured passband.</p>}<div className="review-setting-grid">
      <label>Planet name{systemPlanetChoices.length > 1 ? <select id="observation-planet-name" aria-label="Planet in this system" {...settingAppearance("planet_name")} value={systemPlanetChoices.includes(planetName) ? planetName : ""} onChange={event => {
        if (event.target.value === "__manual__") { setPlanetLookup(null); changeSetting("planet_name", ""); }
        else changeSetting("planet_name", event.target.value);
      }}><option value="" disabled>Choose the observed planet</option>{systemPlanetChoices.map(planet => <option key={planet} value={planet}>{planet}</option>)}<option value="__manual__">Enter another planet…</option></select> : <input id="observation-planet-name" {...settingAppearance("planet_name")} value={settings.planet_name} onChange={(event) => changeSetting("planet_name", event.target.value)} placeholder="HAT-P-32 b" />}{sourceNote("planet_name")}
        {currentPlanetLookup?.state === "loading" && <small className={settingStyles.source} role="status">Checking the planet designation in NASA’s catalog…</small>}
        {currentPlanetLookup?.state === "timing" && <small className={settingStyles.source} role="status">Comparing predicted transits with the frame times…</small>}
        {currentPlanetLookup?.state === "saved" && <small className={settingStyles.source}>Using the observation’s saved planet, {currentPlanetLookup.planet}.</small>}
        {currentPlanetLookup?.state === "unavailable" && <small className={settingStyles.source}>{isCandidate(planetName) ? "Could not verify a confirmed-planet alias. Load and review candidate fit parameters below." : "Could not verify this host. Enter the full planet designation to continue."}</small>}
      </label>

      {candidateParameters}
      <label>Image binning<input {...settingAppearance("pixel_binning")} value={settings.pixel_binning} onChange={(event) => changeSetting("pixel_binning", event.target.value)} placeholder="Enter binning, e.g. 2x2" />{sourceNote("pixel_binning")}</label>
      <label>Image scale (arcseconds per pixel)<input type="number" min="0.000001" max="999.999" step="any" value={settings.pixel_scale ?? ""} onChange={event => changeSetting("pixel_scale", event.target.value === "" ? null : Number(event.target.value))} placeholder="From FITS header or plate solution" /></label>
      <label>Filter<select {...settingAppearance("filter_name")} value={review.filters.includes(settings.filter_name) ? settings.filter_name : "custom"} onChange={(event) => changeSetting("filter_name", event.target.value === "custom" ? "" : event.target.value)}><option value="custom">Custom / confirm filter</option>{review.filters.map((filter) => <option key={filter}>{filter}</option>)}</select>{sourceNote("filter_name")}</label>
      {review.filters.includes(settings.filter_name) && settings.filter_min_nm !== null && settings.filter_max_nm !== null && <p className="review-help">Passband: {settings.filter_min_nm}–{settings.filter_max_nm} nm (FWHM).</p>}
      {!review.filters.includes(settings.filter_name) && <><label>Custom filter name<input {...settingAppearance("filter_name")} value={settings.filter_name} onChange={(event) => changeSetting("filter_name", event.target.value)} /></label>{(["filter_min_nm", "filter_max_nm"] as const).map((name, i) => <label key={name}>{i === 0 ? "Minimum" : "Maximum"} wavelength (nm)<input {...settingAppearance(name)} type="number" min={200} max={4000} step="any" value={settings[name] ?? ""} onChange={(event) => changeSetting(name, event.target.value === "" ? null : Number(event.target.value))} /></label>)}<p className="review-help">Use the filter’s half-maximum wavelength bounds (FWHM). <a href="https://github.com/rzellem/EXOTIC/blob/main/exotic/api/filters.py" target="_blank" rel="noreferrer">EXOTIC filter reference</a>{/^(Na_D|[giz]_narrow)$/i.test(settings.filter_name.trim()) && <> · <a href="https://lco.global/observatory/instruments/muscat/" target="_blank" rel="noreferrer">LCO filter profiles</a>.</>}</p></>}
      {(["latitude", "longitude", "elevation"] as const).map((name) => <label key={name}>{name === "latitude" ? "Latitude (°)" : name === "longitude" ? "Longitude (°, west is negative)" : "Elevation (m)"}<input {...settingAppearance(name)} type="number" step="any" value={settings[name] ?? ""} onChange={(event) => changeSetting(name, event.target.value === "" ? null : Number(event.target.value))} />{sourceNote(name)}</label>)}
    </div><p className="review-help">Compatible calibrations: {Object.entries(review.calibrations).filter(([, present]) => present).map(([name]) => name).join(", ") || "none"}</p></details>}
    {step === "stars" && rawPreview?.fits_header && <details className="review-settings"><summary>FITS header · {frame.name}</summary><pre className="fits-header">{rawPreview.fits_header}</pre></details>}
    <div className="review-start">
      {step === "frames" ? <>
        {(error || frameReviewError) && <p role="alert" className="field-note field-note--error">{error || frameReviewError}</p>}
        <button className="primary-button" disabled={disabled || !!frameReviewError || !reference} onClick={continueToStars}>Continue to star selection <ArrowRight /></button>
      </> : <>
        <strong>{retained.length} of {review.frames.length} frames selected</strong>
        {targetCheckProbe}
        {targetWarning && <label><input type="checkbox" checked={!targetWarningUnaccepted} disabled={disabled || checkingTarget}
          onChange={event => setAcceptedTargetWarning(event.target.checked ? targetWarningKey : null)} />
          {targetWarning.state === "error" ? "Run without a completed target check." : "Run despite this target warning."}</label>}
        {forecastTransit && <>
          <label><input type="checkbox" disabled={disabled} checked={settings.mid_transit === forecastTransit.midpoint}
          onChange={event => setSettings(current => current && (event.target.checked
            ? { ...current, mid_transit: forecastTransit.midpoint, mid_transit_uncertainty: forecastTransit.uncertainty, mid_transit_source: forecastTransit.label,
              mid_transit_period: forecastTransit.period, mid_transit_period_uncertainty: forecastTransit.periodUncertainty }
            : { ...current, mid_transit: undefined, mid_transit_uncertainty: undefined, mid_transit_source: undefined, mid_transit_period: undefined, mid_transit_period_uncertainty: undefined }))} /> Start EXOTIC’s search at the published time for this transit: {utcTime(forecastTransit.midpoint)} UT ({forecastTransit.midpoint.toFixed(4)} ± {forecastTransit.uncertainty.toFixed(4)} BJD_TDB)</label>
          {forecastTransit.period !== undefined
            ? <p className="field-note review-start__note">{pairedTransit && settings.mid_transit !== forecastTransit.midpoint
              && <><strong>EXOTIC searches about {gap(Math.abs(pairedTransit.searched - pairedTransit.midpoint))} {pairedTransit.searched < pairedTransit.midpoint ? "earlier" : "later"} unless this is ticked.</strong> </>}
              EXOTIC still fits the time. The period becomes {forecastTransit.period} d, published with this time{pairedTransit?.reference ? ` by ${pairedTransit.reference}` : ""}; every other parameter stays NASA’s, and the result records this choice. <a href={forecastTransit.source} target="_blank" rel="noreferrer">Source</a></p>
            : <p className="field-note review-start__note">{forecastOffset !== null && Math.abs(forecastOffset) >= 5 && settings.mid_transit !== forecastTransit.midpoint
            && <><strong>NASA’s entry predicts this transit {Math.round(Math.abs(forecastOffset))} minutes {forecastOffset < 0 ? "earlier" : "later"} than the published time,</strong> and EXOTIC searches around NASA’s time unless this is ticked. </>}
            EXOTIC still fits the time, every other parameter stays NASA’s, and the result records this choice. <a href={forecastTransit.source} target="_blank" rel="noreferrer">Source</a></p>}
        </>}
        <label><input type="checkbox" checked={confirmed} disabled={disabled} onChange={(event) => setConfirmed(event.target.checked)} /> Confirm the selected target, comparison stars, and observation settings{retained.some((frame) => !!frame.bayer_pattern) ? ", including green-channel processing and its filter" : ""}.</label>
        {error && <p role="alert" className="field-note field-note--error">{error}</p>}
        {connected && startBlockedReason && <p className="field-note" role="status">{startBlockedReason}</p>}
        {connected ? <button className="primary-button" disabled={Boolean(startBlockedReason)} onClick={() => void start()}>{disabled ? <LoaderCircle className="spin" /> : <FlaskConical />}{disabled ? "Starting EXOTIC" : "Start EXOTIC"}<ArrowRight /></button> : <button className="primary-button" onClick={onConnect}><Radio /> Connect AAVSO <ArrowRight /></button>}
      </>}
    </div>
    {retainedFlagged && <FrameReviewConfirmation count={retainedFlagged.length} onClose={() => setRetainedFlagged(null)}
      onContinue={proceedToStars} onReview={() => {
        setStep("frames");
        setFrameFilter("flagged"); moveToFrame(retainedFlagged[0]); setRetainedFlagged(null);
        requestAnimationFrame(() => { previewPanel.current?.focus({ preventScroll: true }); previewPanel.current?.scrollIntoView({ block: "start" }); });
      }} />}
    </div>
  </section>;
}
