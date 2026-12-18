import type { FramePreparation, ObservationReview } from "@/lib/reduction-selection";

type Json = Record<string, unknown>;
type Plan = {
  token: string; revision: string; identity: string; status: FramePreparation;
  review: Pick<ObservationReview, "frames">; remaining: number[]; download_prepared?: number[];
  calibrations: { path: string; bytes: number }[];
};
type Prepared = Json & { files: { path: string; data: Uint8Array<ArrayBuffer> }[] };
type Rpc = <T>(command: string, body?: Json, transfer?: Transferable[]) => Promise<T>;

/** One extra interpreter overlaps the owning worker, with one image per lane. */
export class BrowserFramePreparation {
  private stopped = false;
  private worker: Worker | null = null;
  private serial = 0;
  private pending = new Map<number, { resolve: (result: unknown) => void; reject: (error: Error) => void; timer: ReturnType<typeof setTimeout> }>();

  constructor(private readonly options: {
    jobId: string; workerURL: string; rpc: Rpc; current: () => boolean;
    progress: (status: FramePreparation) => void;
    /** Processor cores this observation can count on, when the tab works on several at once. */
    cores?: () => number;
    /** False when no viewer will show these frames: check them without making playback images. */
    playback?: boolean;
  }) {}

  cancel() {
    this.stopped = true;
    this.closeWorker();
  }

  private current() { return !this.stopped && this.options.current(); }

  private closeWorker() {
    this.worker?.terminate(); this.worker = null;
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error("Parallel frame checks stopped"));
    }
    this.pending.clear();
  }

  private remote<T>(command: string, body: Json): Promise<T> {
    if (!this.current()) return Promise.reject(new Error("Frame preparation paused"));
    if (!this.worker) {
      const worker = new Worker(this.options.workerURL);
      this.worker = worker;
      worker.onerror = () => this.closeWorker();
      worker.onmessageerror = () => this.closeWorker();
      worker.onmessage = ({data}) => {
        if (this.worker !== worker || data.id === undefined) return;
        const pending = this.pending.get(data.id);
        if (!pending) return;
        clearTimeout(pending.timer); this.pending.delete(data.id);
        if (data.error) pending.reject(new Error(data.error)); else pending.resolve(data.result);
        if (data.fatal) this.closeWorker();
      };
    }
    const id = ++this.serial;
    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => this.closeWorker(), 180_000);
      this.pending.set(id, {resolve: result => resolve(result as T), reject, timer});
      try { this.worker!.postMessage({...body, id, command, jobId:this.options.jobId, origin:location.origin}); }
      catch (error) { clearTimeout(timer); this.pending.delete(id); reject(error); }
    });
  }

  async run(revision: string) {
    const rpc = this.options.rpc;
    const plan = await rpc<Plan>("preparation-plan", {revision});
    if (!this.current()) return;
    this.options.progress(plan.status);
    const prepared = new Set(plan.download_prepared);
    const warmed = plan.remaining.filter(index => prepared.has(index));
    const queue = plan.remaining.filter(index => !prepared.has(index));
    let secondaryBusy = false;
    const request = (index: number) => ({index, revision, token:plan.token, ...(this.options.playback === false ? {playback:false} : {})});
    const local = async (index: number) => {
      if (!this.current()) return;
      const status = await rpc<FramePreparation>("preparation-local", request(index));
      if (this.current()) this.options.progress(status);
    };
    const primary = async () => {
      while (this.current() && warmed.length) await local(warmed.shift()!);
      while (this.current() && queue.length) await local(queue.shift()!);
    };
    const secondary = async () => {
      const memory = (navigator as Navigator & {deviceMemory?:number}).deviceMemory ?? 8;
      const pixels = queue.reduce((sum, index) => sum + (plan.review.frames[index].width ?? 0) * (plan.review.frames[index].height ?? 0), 0);
      if (queue.length < 12 || (this.options.cores?.() ?? navigator.hardwareConcurrency) < 4 || memory < 4
          || pixels < 16 * 1024 ** 2
          || plan.calibrations.reduce((sum, file) => sum + file.bytes, 0) > 128 * 1024 ** 2) return;
      try {
        const calibrations = [];
        for (const file of plan.calibrations) {
          if (!this.current() || !queue.length) return;
          const data = await rpc<Uint8Array<ArrayBuffer>>("file", {path:`dataset/${file.path}`});
          calibrations.push({path:file.path, data:new Blob([data])});
        }
        if (!this.current() || !queue.length) return;
        await this.remote("preparation-setup", {revision, token:plan.token, identity:plan.identity,
          review:plan.review, calibrations});
      } catch {
        // Small-memory/unsupported browsers keep the same scientific checks in
        // their owning interpreter. An optional lane never fails an observation.
        this.closeWorker(); return;
      }
      while (this.current() && queue.length) {
        secondaryBusy = true;
        const index = queue.shift()!;
        const frame = plan.review.frames[index];
        try {
          if (frame.error) { await local(index); continue; }
          const bytes = await rpc<Uint8Array<ArrayBuffer>>("preparation-source", request(index));
          if (!this.current()) return;
          const result = await this.remote<Prepared>("preparation-measure", {...request(index), path:frame.path, source:new Blob([bytes])});
          if (!this.current()) return;
          const status = await rpc<FramePreparation>("preparation-commit", result, result.files.map(file => file.data.buffer));
          if (this.current()) this.options.progress(status);
        } catch {
          this.closeWorker();
          // Retry the claimed frame; do not skip it or replace its measurements.
          if (this.current()) await local(index);
          return;
        } finally { secondaryBusy = false; }
      }
    };
    try {
      const primaryWork = primary();
      const secondaryWork = secondary();
      // A short sequence must not wait for an unused interpreter to initialize.
      await primaryWork;
      if (!queue.length && !secondaryBusy) this.closeWorker();
      await secondaryWork;
    }
    catch (error) { this.stopped = true; throw error; }
    finally { this.closeWorker(); }
  }
}
