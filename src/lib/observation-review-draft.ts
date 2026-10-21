import type { ObservationReview, ObservationSettings, Pixel } from "./reduction-selection";

export type ReviewDraft = {
  step: "frames" | "stars";
  mode?: "target" | "comparison";
  reference: string;
  index: number;
  targetInputs: [string, string];
  comparisonInputs: [string, string];
  comparisons: Pixel[];
  comparisonLabels?: Record<string, string>;
  settings: ObservationSettings;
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
  try { localStorage.setItem(key, JSON.stringify(draft)); } catch { /* Review remains usable without browser storage. */ }
}
export function loadReviewDraft(key: string, review: ObservationReview, excluded: string[]): ReviewDraft | null {
  try {
    const draft = JSON.parse(localStorage.getItem(key) ?? "null") as ReviewDraft | null;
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
    for (const [name, value] of Object.entries(review.settings)) {
      const saved = draft.settings[name as keyof ObservationSettings];
      if (typeof value === "string" ? typeof saved !== "string" || saved.length > 260
        : saved !== null && (typeof saved !== "number" || !Number.isFinite(saved))) return null;
    }
    if (draft.mode !== undefined && !["target", "comparison"].includes(draft.mode)) return null;
    // Older LCO reviews left the standard V band labelled as a custom filter.
    // Repair an empty legacy choice, retaining any explicitly entered passband.
    if (draft.settings.filter_name === "V" && review.settings.filter_name === "Johnson V"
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

export function clearObservationDrafts(jobId: string) {
  try {
    const prefixes = [`observation-review:${jobId}:`, `frame-exclusions:${jobId}:`, `observation-preview:${jobId}:`];
    const keys: string[] = [];
    for (let i = 0; i < localStorage.length; i++) {
      const key = localStorage.key(i);
      if (key && prefixes.some(prefix => key.startsWith(prefix))) keys.push(key);
    }
    for (const key of keys) localStorage.removeItem(key);
  } catch { /* Storage may be unavailable. */ }
}

export function saveOpenObservation(userId: string, jobId: string | null) {
  try {
    const key = `open-observation:${userId}`;
    if (jobId) localStorage.setItem(key, jobId);
    else localStorage.removeItem(key);
  } catch { /* Navigation remains usable without storage. */ }
}
export function loadOpenObservation(userId: string, ownedJobIds: string[]): string | null {
  try {
    const id = localStorage.getItem(`open-observation:${userId}`);
    return id && ownedJobIds.includes(id) ? id : null;
  } catch { return null; }
}
