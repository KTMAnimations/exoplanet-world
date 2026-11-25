import type { FramePreview } from "./frames";

export function framePreviewKey(jobId: string, revision: string, reload: number, index: number, view = "uploaded", resolution = "full") {
  return JSON.stringify([jobId, revision, reload, index, view, resolution]);
}

/** Prioritize forward playback, then nearby frames in either direction. */
export function framePreloadIndices(index: number, count: number) {
  if (count < 2) return [];
  return [...new Set([1, 2, 3, 4, 5, 6, 7, 8, -1, -2, -3].map(offset => ((index + offset) % count + count) % count))]
    .filter(next => next !== index);
}

/** The complete sequence, with forward playback first and the current frame last. */
export function allFramePreloadIndices(index: number, count: number) {
  return Array.from({length: count}, (_, offset) => ((index + offset + 1) % count + count) % count);
}

export type FramePreviewStorage = {
  get: (key: string) => Promise<FramePreview | undefined>;
  put: (key: string, frame: FramePreview) => Promise<void>;
  clear: () => Promise<void>;
};

export function framePreviewBytes(frame: FramePreview) {
  return frame.pixels.data.length * 2 + frame.width * frame.height * 8 + 1024;
}

/** Bounded decoded-frame LRU, optionally backed by the review's private disk cache. */
export class FramePreviewCache {
  private frames = new Map<string, { frame: FramePreview; bytes: number }>();
  private pending = new Map<string, { controller: AbortController; promise: Promise<FramePreview> }>();
  private bytes = 0;
  private generation = 0;
  private readonly budget: number;
  private readonly storage?: FramePreviewStorage;

  constructor(budget = 64 * 1024 * 1024, storage?: FramePreviewStorage) { this.budget = budget; this.storage = storage; }

  get(key: string): FramePreview | undefined {
    const entry = this.frames.get(key);
    if (!entry) return undefined;
    this.frames.delete(key);
    this.frames.set(key, entry);
    return entry.frame;
  }

  private remember(key: string, frame: FramePreview) {
    const previous = this.frames.get(key);
    if (previous) { this.bytes -= previous.bytes; this.frames.delete(key); }
    const bytes = framePreviewBytes(frame);
    this.frames.set(key, { frame, bytes });
    this.bytes += bytes;
    // Keep the current frame even when it alone exceeds the normal budget.
    while (this.bytes > this.budget && this.frames.size > 1) {
      const oldest = this.frames.keys().next().value!;
      this.bytes -= this.frames.get(oldest)!.bytes;
      this.frames.delete(oldest);
    }
  }

  /** A frame already in memory or on disk; never starts a new request. */
  async stored(key: string): Promise<FramePreview | undefined> {
    const cached = this.get(key);
    if (cached || !this.storage) return cached;
    const generation = this.generation;
    const saved = await this.storage.get(key).catch(() => undefined);
    if (saved && generation === this.generation) this.remember(key, saved);
    return saved;
  }

  async load(key: string, loader: (signal: AbortSignal) => Promise<FramePreview>): Promise<FramePreview> {
    const cached = this.get(key);
    if (cached) return cached;
    const pending = this.pending.get(key);
    if (pending) return pending.promise;
    const generation = this.generation;
    const controller = new AbortController();
    const resolveFrame = this.storage ? async () => {
      const saved = await this.storage?.get(key);
      controller.signal.throwIfAborted();
      const frame = saved ?? await loader(controller.signal);
      controller.signal.throwIfAborted();
      if (!saved && generation === this.generation) await this.storage?.put(key, frame);
      return frame;
    } : () => loader(controller.signal);
    const request = { controller, promise: Promise.resolve().then(resolveFrame).then((frame) => {
      if (!controller.signal.aborted && generation === this.generation) this.remember(key, frame);
      return frame;
    }).finally(() => { if (this.pending.get(key) === request) this.pending.delete(key); }) };
    this.pending.set(key, request);
    return request.promise;
  }

  retainRequests(keys: string[]) {
    const retained = new Set(keys);
    for (const [key, request] of this.pending) {
      if (!retained.has(key)) { request.controller.abort(); this.pending.delete(key); }
    }
  }

  clear() {
    this.retainRequests([]);
    this.frames.clear(); this.bytes = 0; this.generation++;
    void this.storage?.clear().catch(() => {});
  }
}
