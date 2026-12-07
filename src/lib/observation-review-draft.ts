import type { ObservationReview, ObservationSettings, Pixel } from "./reduction-selection";
import { removeOlderRevisions, setStoredItem } from "./draft-storage.ts";
import { candidateParameterDraft, parameterSources, validatePlanetParameters } from "./planet-parameters.ts";

export type ReviewDraft = {
  step: "frames" | "stars";
  mode?: "target" | "comparison";
  frameFilter?: "selected" | "all" | "flagged" | "excluded";
  frameView?: "uploaded" | "calibrated";
  framesReviewed?: boolean;
  reference: string;
  index: number;
  targetInputs: [string, string];
  comparisonInputs: [string, string];
  comparisons: Pixel[];
  comparisonLabels?: Record<string, string>;
  settings: ObservationSettings;
  planetChoice?: import("./planet-recommendation").PlanetChoice;
};
export const comparisonKey = (pixel: Pixel) => pixel.join(",");
export function assignComparisonLabels(pixels: Pixel[], labels: Record<string, string> = {}): Record<string, string> {
  const next = { ...labels };
  let number = Math.max(0, ...Object.values(labels).map(label => Number(label.slice(1))));
  for (const pixel of pixels) {
    const key = comparisonKey(pixel);
    if (!next[key]) next[key] = `C${++number}`;
  }
  return next;
}
export const reviewDraftKey = (jobId: string, revision: string) => `observation-review:${jobId}:${revision}`;
export function saveReviewDraft(key: string, draft: ReviewDraft) {
  try { setStoredItem(key, JSON.stringify(draft)); removeOlderRevisions(key); } catch { /* Review remains usable without browser storage. */ }
}
export function loadReviewDraft(key: string, review: ObservationReview, excluded: string[]): ReviewDraft | null {
  try { return validateReviewDraft(JSON.parse(localStorage.getItem(key) ?? "null"), review, excluded); }
  catch { return null; }
}
/** The choices of this observation's last run as a review draft, for a run that is opened again without a saved draft. */
export function draftFromSelection(review: ObservationReview, excluded: string[]): ReviewDraft | null {
  try {
    const previous = review.previous_selection;
    if (!previous || !Array.isArray(previous.target) || !Array.isArray(previous.comparisons) || typeof previous.reference_frame !== "string") return null;
    const index = review.frames.findIndex(frame => frame.path === previous.reference_frame);
    if (index < 0) return null;
    const settings = { ...review.settings } as ObservationSettings & Record<string, unknown>;
    for (const name of Object.keys(review.settings)) {
      const value = (previous as Record<string, unknown>)[name];
      if (["planetary_parameters", "planetary_parameter_sources", "candidate_parameter_draft"].includes(name) || value === undefined) continue;
      settings[name] = value;
    }
    if (previous.planetary_parameters) {
      settings.planetary_parameters = previous.planetary_parameters;
      if (previous.planetary_parameter_sources) settings.planetary_parameter_sources = previous.planetary_parameter_sources;
    }
    return validateReviewDraft({ step: "stars", mode: "comparison", framesReviewed: true, reference: previous.reference_frame, index,
      targetInputs: [String(previous.target[0]), String(previous.target[1])], comparisonInputs: ["", ""],
      comparisons: previous.comparisons.map(point => [point[0], point[1]] as Pixel), settings,
      planetChoice: { name: settings.planet_name, source: "confirmed" } }, review, excluded);
  } catch { return null; }
}
function validateReviewDraft(draft: ReviewDraft | null, review: ObservationReview, excluded: string[]): ReviewDraft | null {
  try {
    if (!draft || !["frames", "stars"].includes(draft.step) || !Number.isInteger(draft.index)
      || draft.index < 0 || draft.index >= review.frames.length) return null;
    const reference = review.frames.find(frame => frame.path === draft.reference && !excluded.includes(frame.path));
    if (!reference || reference.error || !draft.settings) return null;
    const pair = (values: unknown): values is [string, string] => Array.isArray(values) && values.length === 2
      && values.every(value => typeof value === "string" && value.length <= 20);
    if (!pair(draft.targetInputs) || !pair(draft.comparisonInputs) || !Array.isArray(draft.comparisons)
      || draft.comparisons.length > 10 || draft.comparisons.some(point => !Array.isArray(point) || point.length !== 2
        || point.some((value, i) => !Number.isInteger(value) || value < 0 || value >= (i === 0 ? reference.width : reference.height)))) return null;
    if (draft.comparisonLabels !== undefined) {
      if (!draft.comparisonLabels || typeof draft.comparisonLabels !== "object" || Array.isArray(draft.comparisonLabels)) return null;
      const entries = Object.entries(draft.comparisonLabels);
      if (entries.length > 2000 || new Set(entries.map(([, label]) => label)).size !== entries.length
        || entries.some(([key, label]) => !/^\d+,\d+$/.test(key) || typeof label !== "string" || !/^C[1-9]\d{0,5}$/.test(label)
          || key.split(",").some((value, i) => Number(value) >= (i === 0 ? reference.width : reference.height)))) return null;
    }
    // Older reviews predate the optional scale field. Carry their full UI
    // state forward while filling only this newly introduced setting.
    if (draft.settings.pixel_scale === undefined && review.settings.pixel_scale !== undefined) {
      draft.settings = { ...draft.settings, pixel_scale: review.settings.pixel_scale };
    }
    for (const [name, value] of Object.entries(review.settings)) {
      if (["planetary_parameters", "planetary_parameter_sources", "candidate_parameter_draft"].includes(name)) continue;
      const saved = draft.settings[name as keyof ObservationSettings];
      if (typeof value === "string" ? typeof saved !== "string" || saved.length > 260
        : saved !== null && (typeof saved !== "number" || !Number.isFinite(saved))) return null;
    }
    if (draft.planetChoice && (draft.planetChoice.name !== draft.settings.planet_name
      || !["manual", "confirmed", "suggested"].includes(draft.planetChoice.source))) delete draft.planetChoice;
    if (draft.mode !== undefined && !["target", "comparison"].includes(draft.mode)) return null;
    if (draft.frameFilter !== undefined && !["selected", "all", "flagged", "excluded"].includes(draft.frameFilter)) return null;
    if (draft.frameView !== undefined && !["uploaded", "calibrated"].includes(draft.frameView)) return null;
    if (draft.framesReviewed !== undefined && typeof draft.framesReviewed !== "boolean") return null;
    if (draft.settings.planetary_parameters) {
      try { draft.settings.planetary_parameters = validatePlanetParameters(draft.settings.planetary_parameters, draft.settings.planet_name); }
      catch { delete draft.settings.planetary_parameters; }
    }
    const candidateDraft = candidateParameterDraft(draft.settings.candidate_parameter_draft, draft.settings.planet_name);
    if (candidateDraft) draft.settings.candidate_parameter_draft = candidateDraft;
    else delete draft.settings.candidate_parameter_draft;
    if (draft.settings.planetary_parameters && draft.settings.planetary_parameter_sources) draft.settings.planetary_parameter_sources = parameterSources(draft.settings.planetary_parameter_sources);
    else delete draft.settings.planetary_parameter_sources;
    // Only the original FITS profile can identify an old raw filter code as an
    // alias. Preserve explicit ranges and choices for different filters.
    if (review.settings_sources?.filter_name?.aliases?.includes(draft.settings.filter_name)
      && draft.settings.filter_min_nm === null && draft.settings.filter_max_nm === null) {
      draft.settings = { ...draft.settings, filter_name: review.settings.filter_name };
    }
    // A draft saved before instrument metadata was available must not hide newly
    // documented bounds. Preserve every explicit edit and any different filter.
    if (typeof draft.settings.filter_name === "string" && typeof review.settings.filter_name === "string"
      && draft.settings.filter_name.trim() === review.settings.filter_name.trim()
      && draft.settings.filter_min_nm === null && draft.settings.filter_max_nm === null
      && review.settings.filter_min_nm !== null && review.settings.filter_max_nm !== null) {
      draft.settings = { ...draft.settings, filter_min_nm: review.settings.filter_min_nm, filter_max_nm: review.settings.filter_max_nm };
    }
    return draft;
  } catch { return null; }
}

type ReviewSession = { frames: Pick<ObservationReview["frames"][number], "path" | "width" | "height" | "observed_at">[];
  draft: ReviewDraft; excluded: string[]; source?: "server" | "browser" };
const sessionKey = (jobId: string) => `observation-session:${jobId}`;
export function saveReviewSession(jobId: string, review: ObservationReview, draft: ReviewDraft, excluded: string[], source: "server" | "browser" = "server") {
  saveReviewDraft(reviewDraftKey(jobId, review.revision), draft);
  try {
    setStoredItem(sessionKey(jobId), JSON.stringify({
      frames: review.frames.map(({ path, width, height, observed_at }) => ({ path, width, height, observed_at })), draft, excluded, source,
    } satisfies ReviewSession));
  } catch { /* Revision-specific and server saves remain available. */ }
}

/** Carry a review between runtimes only when every original frame matches. */
export function restoreReviewSession(jobId: string, review: ObservationReview, source?: "server" | "browser"): { draft: ReviewDraft; excluded: string[] } | null {
  try {
    const saved = JSON.parse(localStorage.getItem(sessionKey(jobId)) ?? "null") as ReviewSession | null;
    if (!saved || !Array.isArray(saved.frames) || saved.frames.length !== review.frames.length || !Array.isArray(saved.excluded)) return null;
    const paths = new Map<string, string>(), used = new Set<string>();
    const byPath = new Map(review.frames.map(frame => [frame.path, frame]));
    if (byPath.size !== review.frames.length) return null;
    const suffixes = new Map<string, ObservationReview["frames"]>();
    for (const frame of review.frames) {
      const parts = frame.path.split("/");
      for (let i = 1; i < parts.length; i++) {
        const suffix = parts.slice(i).join("/");
        suffixes.set(suffix, [...(suffixes.get(suffix) ?? []), frame]);
      }
    }
    for (const old of saved.frames) {
      if (typeof old.path !== "string" || paths.has(old.path)) return null;
      const same = (frame: ObservationReview["frames"][number]) => frame.width === old.width && frame.height === old.height && frame.observed_at === old.observed_at;
      const exact = byPath.get(old.path);
      const candidates = new Set(suffixes.get(old.path) ?? []);
      const parts = old.path.split("/");
      for (let i = 1; i < parts.length; i++) {
        const suffix = parts.slice(i).join("/");
        for (const candidate of [byPath.get(suffix), ...(suffixes.get(suffix) ?? [])]) {
          if (candidate) candidates.add(candidate);
        }
      }
      const matches = exact && same(exact) ? [exact] : [...candidates].filter(same);
      if (matches.length !== 1 || used.has(matches[0].path)) return null;
      paths.set(old.path, matches[0].path); used.add(matches[0].path);
    }
    if (!saved.draft || !Number.isInteger(saved.draft.index) || !saved.frames[saved.draft.index]
      || saved.excluded.some(path => !paths.has(path))) return null;
    const excluded = source && source === saved.source ? review.excluded_frames ?? [] : saved.excluded.map(path => paths.get(path)!);
    if (new Set(excluded).size !== excluded.length || excluded.length >= review.frames.length) return null;
    const draft = { ...saved.draft, reference: paths.get(saved.draft.reference),
      index: review.frames.findIndex(frame => frame.path === paths.get(saved.frames[saved.draft.index].path)) };
    if (!draft.reference) return null;
    const validated = validateReviewDraft({ ...draft, reference: draft.reference }, review, excluded);
    return validated ? { draft: validated, excluded } : null;
  } catch { return null; }
}

export function clearObservationDrafts(jobId: string) {
  try {
    localStorage.removeItem(sessionKey(jobId));
    const prefixes = [`observation-review:${jobId}:`, `frame-exclusions:${jobId}:`, `observation-preview:${jobId}:`,
      `transit-exclusions:${jobId}:`, `exoplanet-report-refit:${jobId}:`];
    const keys: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && prefixes.some(prefix => key.startsWith(prefix))) keys.push(key);
    }
    for (const key of keys) localStorage.removeItem(key);
  } catch { /* Storage may be unavailable. */ }
}

/** First transfer also preserves exclusions saved on another computer. */
export function seedReviewSession(jobId: string, review: ObservationReview) {
  if (restoreReviewSession(jobId, review)) return;
  let excluded = review.excluded_frames ?? [];
  try {
    const backup = JSON.parse(localStorage.getItem(`frame-exclusions:${jobId}:${review.revision}`) ?? "null");
    if (Array.isArray(backup) && backup.length < review.frames.length && backup.every(path => typeof path === "string" && review.frames.some(frame => frame.path === path))) excluded = [...new Set(backup)] as string[];
  } catch { /* Use the saved server review. */ }
  const reference = review.frames.find(frame => !frame.error && !excluded.includes(frame.path));
  if (!reference) return;
  const saved = loadReviewDraft(reviewDraftKey(jobId, review.revision), review, excluded);
  saveReviewSession(jobId, review, saved ?? { step: "frames", reference: reference.path, index: review.frames.indexOf(reference),
    targetInputs: ["", ""], comparisonInputs: ["", ""], comparisons: [], settings: review.settings }, excluded);
}
