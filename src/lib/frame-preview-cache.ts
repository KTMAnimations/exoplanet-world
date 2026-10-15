import type { FramePreview } from "./frames";

export function framePreviewKey(jobId: string, revision: string, reload: number, index: number, view = "uploaded", resolution = "full") {
  return JSON.stringify([jobId, revision, reload, index, view, resolution]);
}

/** Prioritize forward playback, then nearby frames in either direction. */
export function framePreloadIndices(index: number, count: number) {
  if (count < 2) return [];
  return [...new Set([1, -1, 2, 3, -2, 4, 5, -3, 6, 7, 8].map(offset => ((index + offset) % count + count) % count))]
    .filter(next => next !== index);
}

export function framePreviewBytes(frame: FramePreview) {
  return frame.pixels.data.length * 2 + frame.width * frame.height * 8 + 1024;
}

/** Private, memory-only LRU. A page reload or leaving review releases the cache. */
export class FramePreviewCache {
  private frames = new Map<string, { frame: FramePreview; bytes: number }>();
  private pending = new Map<string, { controller: AbortController; promise: Promise<FramePreview> }>();
  private bytes = 0;
  private generation = 0;
  private readonly budget: number;

  constructor(budget = 64 * 1024 * 1024) { this.budget = budget; }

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

  async load(key: string, loader: (signal: AbortSignal) => Promise<FramePreview>): Promise<FramePreview> {
    const cached = this.get(key);
    if (cached) return cached;
    const pending = this.pending.get(key);
    if (pending) return pending.promise;
    const generation = this.generation;
    const controller = new AbortController();
    const request = { controller, promise: Promise.resolve().then(() => loader(controller.signal)).then((frame) => {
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
  }
}
