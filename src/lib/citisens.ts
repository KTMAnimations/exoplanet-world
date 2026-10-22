export const CITISENS_RESULTS_URL = "https://epw.ipac.caltech.edu/results/";
export const CITISENS_FEED_URL = `${CITISENS_RESULTS_URL}datasets/exoplanet_watch_results.json`;

export type CitisensReduction = {
  target: string;
  processedAt: string;
  observerCodes: string[];
  includedInEphemeris: boolean;
  url: string;
};

export type CitisensIndex = {
  publishedAt: string;
  reductions: Record<string, CitisensReduction>;
};

export type CitisensLookup = {
  publishedAt: string;
  checkedAt: string;
  matches: Record<string, CitisensReduction>;
};

export function citisensRecordId(value: unknown) {
  if (typeof value !== "string" || value.length > 32) return null;
  const id = value.replace(/^0+/, "");
  return /^[1-9]\d{0,9}$/.test(id) ? id : null;
}

function object(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid CITISENS data.");
  return value as Record<string, unknown>;
}

function timestamp(value: unknown): string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T/.test(value) || !Number.isFinite(Date.parse(value))) {
    throw new Error("Invalid CITISENS timestamp.");
  }
  return value;
}

// Only explicit AAVSO identifiers count as receipts. EPW has a separate ID
// namespace; a target/date/observer similarity never establishes a match.
export function parseCitisensFeed(value: unknown): CitisensIndex {
  const feed = object(value);
  const publishedAt = timestamp(feed.timestamp);
  if (feed.update_action !== "replace" || !Array.isArray(feed.targets) || !feed.targets.length
    || Number(feed.target_count) !== feed.targets.length) throw new Error("Incomplete CITISENS feed.");
  const reductions: CitisensIndex["reductions"] = {};
  let count = 0;
  for (const item of feed.targets) {
    const target = object(item);
    if (typeof target.name !== "string" || !target.name.trim() || target.name.length > 120
      || typeof target.identifier !== "string" || !/^[a-z0-9][a-z0-9_.-]{0,119}$/.test(target.identifier)
      || !Array.isArray(target.observations)) throw new Error("Invalid CITISENS target.");
    const processedAt = timestamp(target.timestamp);
    for (const entry of target.observations) {
      count++;
      const observation = object(entry), observer = object(observation.obscode);
      if (observer.org !== "AAVSO") continue;
      const id = citisensRecordId(observation.identifier);
      if (!id || Object.hasOwn(reductions, id) || typeof observation.data_flag_ephemeris !== "boolean"
        || typeof observer.id !== "string" || !/^[A-Z0-9]{1,10}$/i.test(observer.id)
        || !Array.isArray(observation.secondary_obscodes)) throw new Error("Invalid CITISENS observation.");
      const observerCodes = [observer.id.toUpperCase()];
      for (const item of observation.secondary_obscodes) {
        const secondary = object(item);
        if (secondary.org === "AAVSO" && typeof secondary.id === "string" && /^[A-Z0-9]{1,10}$/i.test(secondary.id)) {
          observerCodes.push(secondary.id.toUpperCase());
        }
      }
      reductions[id] = {
        target: target.name, processedAt, observerCodes: [...new Set(observerCodes)],
        includedInEphemeris: observation.data_flag_ephemeris,
        url: `${CITISENS_RESULTS_URL}targets/${encodeURIComponent(target.identifier)}.html`,
      };
    }
  }
  if (count !== Number(feed.reduction_count) || !Object.keys(reductions).length) throw new Error("Incomplete CITISENS reductions.");
  return { publishedAt, reductions };
}

export function lookupCitisens(index: CitisensIndex, checkedAt: string, recordIds: string[]): CitisensLookup {
  const matches: CitisensLookup["matches"] = {};
  for (const value of recordIds) {
    const id = citisensRecordId(value);
    if (id && Object.hasOwn(index.reductions, id)) matches[id] = index.reductions[id];
  }
  return { publishedAt: index.publishedAt, checkedAt, matches };
}
