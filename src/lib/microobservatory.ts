export type ArchiveRun = {
  id: string;
  target: string;
  night: string;
  telescope: string;
  site: string;
  camera: string;
  exposure: number;
  filter: string;
  start: string;
  end: string;
  frames: number;
  darks: number;
  science_files?: string[];
  badData?: boolean;
  timing?: import("./archive-candidates").ArchiveTiming;
  provider?: import("./archive-providers").ArchiveProvider;
  dataset_scope?: string;
  request_ids?: string[];
  calibrated?: boolean;
  incomplete?: boolean;
  import_error?: string | null;
  query?: import("./lco").LcoQuery;
  host?: string;
  status?: "confirmed" | "candidate";
  checked_at?: string;
  refine_query?: import("./lco").LcoQuery;
  history?: ArchiveHistoryMatch[];
  submissions?: import("./aavso-observations").AavsoObservation[];
};

export type ArchiveListing = { runs: ArchiveRun[]; fetched_at: string | null; source_url: string; submissionCheckError?: string | null;
  available?: boolean; unavailable_reason?: string;
  query?: import("./lco").LcoQuery; truncated?: boolean; historyPending?: boolean; cached?: boolean;
  next_query?: import("./lco").LcoQuery; previous_query?: import("./lco").LcoQuery };

export type ObservationHistory = {
  id: string; target: string | null; telescope: string | null; observedAt: string | null;
  submitted: boolean; state: string; files: string[]; receiptUrl?: string | null;
};
export type ArchiveHistoryMatch = { id: string; submitted: boolean; overlap: number; sameFrames: boolean };

// NASA ZIPs prepend MOBS metadata and may gzip the original FITS. Match the
// original archive filename, not the ZIP name or a mutable run-listing hash.
export function originalFrameName(name: string) {
  return name.split(/[\\/]/).at(-1)!.replace(/\.gz$/i, "")
    .replace(/^MOBS_.+_[a-f0-9]{32}_/i, "").toLowerCase();
}

// A listing checks many runs against the same immutable history snapshot.
// Reuse the normalized filenames only for the lifetime of each snapshot.
const frameNames = new WeakMap<string[], Set<string>>();

export function archiveHistory(run: ArchiveRun, history: ObservationHistory[]): ArchiveHistoryMatch[] {
  const files = new Set(run.science_files?.map(originalFrameName));
  if (!files.size) return [];
  const telescope = run.telescope.trim().toLowerCase();
  return history.flatMap(item => {
    if (!item.files?.length || item.telescope?.trim().toLowerCase() !== telescope) return [];
    let previous = frameNames.get(item.files);
    if (!previous) {
      previous = new Set(item.files.map(originalFrameName));
      frameNames.set(item.files, previous);
    }
    const [smaller, larger] = previous.size < files.size ? [previous, files] : [files, previous];
    let overlap = 0;
    smaller.forEach(file => { if (larger.has(file)) overlap++; });
    return overlap ? [{ id: item.id, submitted: item.submitted, overlap, sameFrames: overlap === files.size && overlap === previous.size }] : [];
  }).sort((a, b) => Number(b.submitted) - Number(a.submitted) || b.overlap - a.overlap);
}

export function archivePriority(run: Pick<ArchiveRun, "badData" | "import_error" | "frames" | "history" | "submissions" | "timing">) {
  if (run.badData || run.import_error || run.frames < 5) return 8;
  if (run.submissions?.length || run.history?.some(item => item.submitted)) return 7;
  return run.timing?.rank ?? 3;
}

/** The list itself finds no transit to measure in this night: none predicted, a sequence far shorter than the
 *  transit, or only the host stars' own eclipse (ranks 4 to 6). Auto mode closes these as bad data, so a list
 *  of suggestions leaves them out until asked. Nights already submitted or flagged are not counted: they stay listed. */
export function archiveNoTransit(run: Parameters<typeof archivePriority>[0]) {
  const priority = archivePriority(run);
  return priority >= 4 && priority < 7;
}

type RankedObservation = Parameters<typeof archivePriority>[0] & Pick<ArchiveRun, "host" | "target" | "start">;

export function compareArchiveObservations(a: RankedObservation, b: RankedObservation, sort = "coverage",
    latestA = a.start, latestB = b.start) {
  const priority = sort === "coverage" ? archivePriority(a) - archivePriority(b) : 0;
  const name = sort === "name" ? (a.host ?? a.target).localeCompare(b.host ?? b.target, undefined, { numeric: true }) : 0;
  return priority || name || latestB.localeCompare(latestA);
}
