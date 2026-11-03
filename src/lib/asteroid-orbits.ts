import type { AsteroidJob, AsteroidTrack, AsteroidReview, AsteroidFollowup } from "./asteroids";
import { claimBackgroundComputation, watchForegroundComputation } from "./local-compute-budget";

export type OrbitResult = {
  status: string; message: string; reason?: string; epoch_jd_tdb?: number;
  elements: { a_au: number; e: number; i_deg: number; node_deg: number | null; perihelion_deg: number | null; mean_anomaly_deg: number | null; period_days: number } | null;
  formal_element_sigma?: Record<string, number | null>; rms_arcsec?: number; withheld_night_max_arcsec?: number;
  source_sha256?: string; input_sha256?: string; computed_at?: string;
};
export function orbitSpecification(job: AsteroidJob, track: AsteroidTrack) {
  const observatory = job.result?.observatory;
  const measured = (t: AsteroidTrack) => t.observations.map(o => ({ mjd_utc: o.mjd_utc, ra: o.ra, dec: o.dec, uncertainty_arcsec: o.uncertainty_arcsec }));
  return { coordinate_frame: job.result?.coordinate_frame, time_scale: job.result?.time_scale, observatory: typeof observatory === "string" ? observatory : observatory?.mpc_code,
    observations: measured(track), ...(track.followup?.state === "ready" ? { followup_groups: track.followup.groups.map(group => ({ date: group.date,
      tracks: group.tracks.map(t => ({ id: t.id, catalog_status: t.catalog_status, observations: measured(t) })) })) } : {}) };
}
export type LocalOrbit = {
  key: string; jobId: string; trackId: string; label: string; review: AsteroidReview;
  specification: ReturnType<typeof orbitSpecification>; signature: string;
  phase: "queued" | "loading" | "computing" | "done" | "error"; result?: OrbitResult; error?: string; workerVersion?: string;
  followup?: AsteroidFollowup | null;
};
type Dependencies = {
  worker: (url: string) => Worker; bootstrap: () => Promise<string>; storage: () => Storage;
  claim: () => Promise<(() => void) | null>; watch: (fn: (busy: boolean) => void) => () => void;
};
const defaults: Dependencies = {
  worker: url => new Worker(url), storage: () => localStorage, claim: claimBackgroundComputation, watch: watchForegroundComputation,
  bootstrap: async () => {
    const response = await fetch("/browser/asteroids-bootstrap.json", { cache: "no-store", signal: AbortSignal.timeout(30_000) });
    if (!response.ok) throw new Error("Orbit tools could not be loaded. Retry.");
    const { worker } = await response.json();
    if (typeof worker !== "string" || !/^\/browser\/asteroids-worker-[a-f0-9]{16}\.js$/.test(worker)) throw new Error("Orbit tools need a reload.");
    return worker;
  },
};

/** One bounded, cancellable local queue; no orbit-upload endpoint. */
export class AsteroidOrbits {
  private items = new Map<string, LocalOrbit>();
  private latest = new Map<string, AsteroidReview>();
  private worker: Worker | null = null;
  private active: { key: string; id: number } | null = null;
  private serial = 0;
  private pumping = false;
  private closed = false;
  private foreground = false;
  private release: (() => void) | null = null;
  private unwatch: () => void;
  private timeout: ReturnType<typeof setTimeout> | undefined;
  private retryTimer: ReturnType<typeof setTimeout> | undefined;
  private version: Promise<string> | null = null;
  private dependencies: Dependencies;
  private storageKey: string;
  constructor(userId: string, private changed: (items: LocalOrbit[]) => void, dependencies: Partial<Dependencies> = {}) {
    this.dependencies = { ...defaults, ...dependencies };
    this.storageKey = `asteroid-orbits-v1:${userId}`;
    this.unwatch = this.dependencies.watch(busy => {
      this.foreground = busy;
      if (busy && this.active) {
        const item = this.items.get(this.active.key);
        this.stop(); if (item) item.phase = "queued"; this.emit();
      }
      if (!busy) void this.pump();
    });
  }
  private emit() { if (!this.closed) this.changed([...this.items.values()]); }
  private stored(): LocalOrbit[] {
    try { const entries = JSON.parse(this.dependencies.storage().getItem(this.storageKey) ?? "[]"); return Array.isArray(entries) ? entries.slice(-200) : []; }
    catch { return []; }
  }
  private persist(item: LocalOrbit | null, key: string) {
    try { const entries = this.stored().filter(e => e.key !== key); if (item?.phase === "done") entries.push(item); this.dependencies.storage().setItem(this.storageKey, JSON.stringify(entries.slice(-200))); }
    catch { /* The result remains downloadable if device storage is unavailable. */ }
  }
  update(job: AsteroidJob, track: AsteroidTrack, review = track.review) {
    if (this.closed || !review) return;
    const key = `${job.id}/${track.id}`, previous = this.latest.get(key);
    // A delayed poll must not resurrect an undone/revised decision.
    if (previous && previous.updated_at > review.updated_at) return;
    this.latest.set(key, review);
    // Rubin tiles carry X05 catalog positions; the local fit only has the DECam observer position.
    if (review.decision !== "keep" || job.mode !== "images" || job.rubin || track.catalog_status !== "unmatched") {
      this.items.delete(key); this.persist(null, key);
      if (this.active?.key === key) this.stop();
      this.emit(); void this.pump(); return;
    }
    const specification = orbitSpecification(job, track);
    const signature = JSON.stringify([specification, review.updated_at, review.observer_code, review.reviewer_id]);
    if (this.items.get(key)?.signature === signature) {
      this.items.get(key)!.followup = track.followup; this.emit(); return;
    }
    if (this.active?.key === key) this.stop();
    this.items.set(key, { key, jobId: job.id, trackId: track.id, label: `${track.search_field?.date ?? job.search?.date ?? track.observations[0]?.date_utc.slice(0, 10) ?? ""} · ${track.id.slice(0, 8)}`,
      review, specification, signature, followup: track.followup, phase: "queued" });
    this.emit(); void this.pump();
  }
  removeJob(jobId: string) {
    for (const [key, item] of this.items) if (item.jobId === jobId) { this.items.delete(key); this.persist(null, key); if (this.active?.key === key) this.stop(); }
    this.emit(); void this.pump();
  }
  retry(key: string) {
    const item = this.items.get(key);
    if (!item || item.phase !== "error") return;
    item.phase = "queued"; delete item.error; this.version = null;
    this.emit(); void this.pump();
  }
  private stop() {
    clearTimeout(this.timeout); this.worker?.terminate(); this.worker = null; this.active = null;
    this.release?.(); this.release = null;
  }
  private finish(result?: OrbitResult, error?: string) {
    const item = this.active && this.items.get(this.active.key);
    if (!item) return;
    clearTimeout(this.timeout); this.active = null; this.release?.(); this.release = null;
    item.phase = result ? "done" : "error"; item.result = result; item.error = error;
    if (result) this.persist(item, item.key);
    else { this.worker?.terminate(); this.worker = null; }
    this.emit(); void this.pump();
  }
  private async pump() {
    if (this.closed || this.pumping || this.active || this.foreground) return;
    const item = [...this.items.values()].find(e => e.phase === "queued");
    if (!item) return;
    this.pumping = true;
    try {
      const version = await (this.version ??= this.dependencies.bootstrap());
      if (this.closed || this.items.get(item.key) !== item || this.foreground) return;
      const cached = this.stored().find(e => e.key === item.key && e.signature === item.signature && e.workerVersion === version && e.phase === "done" && e.result);
      if (cached) { this.items.set(item.key, { ...cached, followup: item.followup }); this.emit(); return; }
      const release = await this.dependencies.claim();
      if (this.closed || this.items.get(item.key) !== item || this.foreground) { release?.(); return; }
      if (!release) { clearTimeout(this.retryTimer); this.retryTimer = setTimeout(() => void this.pump(), 3000); return; }
      this.release = release;
      this.active = { key: item.key, id: ++this.serial }; item.phase = "loading"; item.workerVersion = version;
      if (!this.worker) {
        const worker = this.dependencies.worker(version); this.worker = worker;
        worker.onmessage = ({ data }) => {
          if (this.closed || this.worker !== worker || data?.id !== this.active?.id) return;
          if (data.event === "result") this.finish(data.result);
          else if (data.event === "error") this.finish(undefined, data.message);
          else if (data.event === "computing") {
            const entry = this.items.get(this.active!.key); if (entry) entry.phase = "computing";
            clearTimeout(this.timeout); this.timeout = setTimeout(() => this.finish(undefined, "Calculation timed out. Retry."), 90_000); this.emit();
          }
        };
        worker.onerror = () => { if (this.worker === worker) this.finish(undefined, "Orbit tools stopped. Retry."); };
      }
      this.timeout = setTimeout(() => this.finish(undefined, "Orbit tools took too long to load. Retry."), 180_000);
      this.worker.postMessage({ id: this.active.id, specification: item.specification }); this.emit();
    } catch (error) {
      if (!this.closed && this.items.get(item.key) === item) {
        this.stop(); this.version = null; item.phase = "error"; item.error = error instanceof Error ? error.message : "Orbit tools could not be loaded. Retry."; this.emit();
      }
    } finally {
      this.pumping = false;
      // Continue after a cancellation/cache hit without spinning while another tab owns the budget.
      if (!this.closed && !this.active && !this.foreground && (this.items.get(item.key) !== item || item.phase !== "queued")) void this.pump();
    }
  }
  dispose() { this.closed = true; this.stop(); clearTimeout(this.retryTimer); this.unwatch(); }
}
