import type { AsteroidJob, AsteroidDeviceWork } from './asteroids';
import { readApiResponse, apiErrorMessage } from './api-response';
import { claimBackgroundComputation, claimImagePreview, watchForegroundComputation } from './local-compute-budget';

export type PixelState = { busy: boolean; message: string; error?: string; canSkip?: boolean };
export type FieldPreview = { jobId: string; packetId: string; search: { date: string; ra: number; dec: number }; total: number; complete: boolean; historical?: boolean; frames: { index: number; date_utc: string; width: number; png: string }[] };
type Options = {
  preview: (value: FieldPreview | null) => void;
  api: <T>(path: string, method: string, body: unknown, signal: AbortSignal) => Promise<T>;
  worker: (url: string) => Worker;
  bootstrap: (signal: AbortSignal) => Promise<string>;
  claim: typeof claimBackgroundComputation;
  claimPreview: typeof claimImagePreview;
  watch: typeof watchForegroundComputation;
};
const defaults: Options = {
  preview: () => {},
  api: async <T>(path: string, method: string, body: unknown, signal: AbortSignal) => readApiResponse<T>(await fetch(`/api/asteroids/${path}`, {
    method, signal: AbortSignal.any([signal, AbortSignal.timeout(120_000)]), cache: 'no-store',
    ...(method === 'POST' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  }), 'Could not load this field'),
  worker: url => new Worker(url),
  bootstrap: async signal => {
    const response = await fetch('/browser/asteroids-pixels-bootstrap.json', { signal, cache: 'no-store' });
    if (!response.ok) throw new Error('Analysis tools unavailable. Retry.');
    const { worker } = await response.json();
    if (typeof worker !== 'string' || !/^\/browser\/asteroids-pixels-worker-[a-f0-9]{16}\.js$/.test(worker)) throw new Error('Analysis tools need a reload.');
    return worker;
  },
  claim: claimBackgroundComputation, claimPreview: claimImagePreview, watch: watchForegroundComputation,
};

/** User-started, cancellable analysis. Closing the workspace terminates WASM. */
export class AsteroidPixels {
  private options: Options;
  private abort: AbortController | null = null;
  private worker: Worker | null = null;
  private activeTrack = "";
  private pending: { jobId: string; trackId: string }[] = [];
  private proceed: (() => void) | null = null;
  private previewPacket: string | null = null;
  private displayed = false;
  private finished: Promise<void> = Promise.resolve();
  private disposed = false;
  private advancing = false;
  private generation = 0;
  constructor(private changed: (state: PixelState) => void, private updated: (job: AsteroidJob) => void, options: Partial<Options> = {}) {
    this.options = { ...defaults, ...options };
  }
  stop() { this.generation++; this.pending = []; this.abort?.abort(); this.worker?.terminate(); this.worker = null; }
  dispose() { this.disposed = true; this.stop(); }
  framesReady(packetId: string) { if (packetId === this.previewPacket) { this.displayed = true; this.proceed?.(); } }
  async open(jobId: string) { const finished = this.finished; this.stop(); const generation = this.generation; await finished; if (generation === this.generation) await this.run(jobId); }
  async view(jobId: string, packetId: string) { const finished = this.finished; this.stop(); const generation = this.generation; await finished; if (generation === this.generation) await this.run(jobId, undefined, packetId); }
  async next(jobId: string) {
    if (this.advancing || this.disposed) return;
    this.advancing = true;
    const finished = this.finished; this.stop(); const generation = this.generation; await finished;
    const signal = new AbortController().signal;
    try {
      this.changed({ busy: true, message: 'Loading next field…' });
      const job = await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'GET', undefined, signal);
      if (this.disposed || generation !== this.generation) return;
      if (job.device_work) this.updated(await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'next' }, signal));
      if (generation === this.generation) void this.run(jobId);
    } catch (error) { if (!this.disposed) this.changed({ busy: false, message: '', error: apiErrorMessage(error, 'Could not load the next field') }); }
    finally { this.advancing = false; }
  }
  revise(jobId: string, trackId: string) {
    this.pending = this.pending.filter(item => item.jobId !== jobId || item.trackId !== trackId);
    if (this.activeTrack === `${jobId}:${trackId}`) { this.abort?.abort(); this.worker?.terminate(); this.worker = null; }
  }
  async run(jobId: string, trackId?: string, historyPacket?: string) {
    if (this.disposed) return;
    if (this.abort) {
      if (trackId && this.activeTrack !== `${jobId}:${trackId}` && !this.pending.some(item => item.jobId === jobId && item.trackId === trackId)) this.pending.push({ jobId, trackId });
      return;
    }
    let settled!: () => void; this.finished = new Promise(resolve => { settled = resolve; });
    const controller = new AbortController(); this.abort = controller;
    this.activeTrack = trackId ? `${jobId}:${trackId}` : "";
    if (!trackId) this.options.preview(null);
    const signal = controller.signal;
    const api = <T>(path: string, method = 'GET', body?: unknown) => this.options.api<T>(path, method, body, signal);
    let canSkip = false;
    const progress = (message: string) => { if (!signal.aborted) this.changed({ busy: true, message, canSkip }); };
    const pause = (ms: number) => new Promise<void>((resolve, reject) => {
      if (signal.aborted) { reject(new Error('Stopped')); return; }
      const cancelled = () => { clearTimeout(timer); reject(new Error('Stopped')); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', cancelled); resolve(); }, ms);
      signal.addEventListener('abort', cancelled, { once: true });
    });
    let release: (() => void) | null = null;
    let unwatch: (() => void) | null = null;
    const free = () => { unwatch?.(); unwatch = null; release?.(); release = null; };
    const claim = async (preview = false) => {
      const acquire = preview ? this.options.claimPreview : this.options.claim;
      progress(preview ? 'Loading image viewer…' : 'Preparing analysis…');
      while (!(release = await acquire())) {
        progress(preview ? 'Waiting for another image viewer…' : 'Waiting for other local analysis…');
        await pause(1500);
      }
      if (signal.aborted) throw new Error('Stopped');
      if (!preview) unwatch = this.options.watch(busy => { if (busy) controller.abort(); });
    };
    try {
      do {
        progress('Finding images…');
        if (!historyPacket) await api(trackId ? `jobs/${jobId}/tracks/${trackId}/followup` : `jobs/${jobId}`, 'POST', { action: 'load', stream: true });
        let job = await api<AsteroidJob>(`jobs/${jobId}`);
        while (!historyPacket && ['queued','running'].includes(job.state)) {
          this.updated(job); progress(job.message); await pause(1500); job = await api<AsteroidJob>(`jobs/${jobId}`);
        }
        this.updated(job);
        if (!historyPacket && job.state === 'failed') {
          if (!trackId) throw new Error(job.message);
          job = await api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'skip', reason: job.message }); this.updated(job);
          const followup = job.result?.tracks.find(t => t.id === trackId)?.followup;
          if (!followup || followup.state === 'ready') break;
          continue;
        }
        const packet = historyPacket ? await api<AsteroidDeviceWork>(`jobs/${jobId}/device/${historyPacket}/packet`) : job.device_work;
        if (!packet && ((!trackId && job.shared && job.result?.tracks.some(t => t.catalog_status === 'unmatched' && (!t.review || t.review.decision === 'unreviewed')))
          || (trackId && ['ready', 'shared'].includes(job.result?.tracks.find(t => t.id === trackId)?.followup?.state ?? '')))) {
          this.changed({ busy: false, message: trackId ? 'Using shared search results' : 'Ready for review' });
          return;
        }
        if (!packet || packet.target.track !== trackId) throw new Error('This field is no longer selected. Load it again.');
        canSkip = !trackId && !historyPacket;
        await claim(!trackId);
        const url = await this.options.bootstrap(signal);
        if (signal.aborted) throw new Error('Stopped');
        this.worker = this.options.worker(url);
        this.previewPacket = !trackId ? packet.id : null; this.displayed = false;
        let preview: FieldPreview = { jobId, packetId: packet.id, search: packet.search, total: packet.rows.length, complete: false, historical: !!historyPacket, frames: [] };
        const phase = (expected: 'preview-ready' | 'result', message: unknown) => new Promise<unknown>((resolve, reject) => {
          const finish = (error?: Error, result?: unknown) => { clearTimeout(timer); signal.removeEventListener('abort', cancelled); if (error) reject(error); else resolve(result); };
          const cancelled = () => finish(new Error('Stopped'));
          const timer = setTimeout(() => finish(new Error('This field took too long. Retry.')), 10 * 60_000);
          signal.addEventListener('abort', cancelled, { once: true });
          this.worker!.onerror = event => finish(new Error(event.message || 'Device analysis failed'));
          this.worker!.onmessage = ({ data }) => {
            if (data.id !== packet.id || signal.aborted) return;
            if (data.event === 'progress') progress(data.message);
            if (data.event === 'frame' && !trackId) {
              preview = { ...preview, frames: [...preview.frames.filter(f => f.index !== data.frame.index), data.frame].sort((a,b) => a.index-b.index) };
              this.options.preview(preview);
            }
            if (data.event === expected) finish(undefined, data.submission);
            if (data.event === 'error') {
              const error = new Error(data.message);
              if (data.evidence) {
                void api(`jobs/${jobId}/device/${packet.id}/failure`, 'POST', { packet_sha256: packet.sha256, message: String(data.message).slice(0, 500), field_manifest: data.evidence })
                  .catch(() => {}).finally(() => finish(error));
              } else finish(error);
            }
          };
          this.worker!.postMessage(message);
        });
        let submission: unknown;
        if (!trackId) {
          await phase('preview-ready', { id: packet.id, jobId, packet, mode: 'preview' });
          free();
          if (historyPacket) {
            this.options.preview({ ...preview, complete: true });
            this.changed({ busy: false, message: 'Saved images' });
            return;
          }
          progress('Displaying frames…');
          // Wait for the actual images to paint before starting scientific work.
          await new Promise<void>((resolve, reject) => {
            const cancelled = () => { this.proceed = null; reject(new Error('Stopped')); };
            if (signal.aborted) { cancelled(); return; }
            if (this.displayed) { resolve(); return; }
            signal.addEventListener('abort', cancelled, { once: true });
            this.worker!.onerror = event => { signal.removeEventListener('abort', cancelled); this.proceed = null; reject(new Error(event.message || 'Reload the image viewer')); };
            this.proceed = () => { signal.removeEventListener('abort', cancelled); this.proceed = null; resolve(); };
          });
          await claim();
          submission = await phase('result', { id: packet.id, action: 'analyze' });
        } else submission = await phase('result', { id: packet.id, jobId, packet, mode: 'analyze' });
        this.worker.terminate(); this.worker = null; free();
        canSkip = false;
        progress('Saving measured results…');
        job = await api<AsteroidJob>(`jobs/${jobId}/device/${packet.id}/result`, 'POST', submission); this.updated(job);
        if (!trackId) this.options.preview({ ...preview, complete: true });
        if (!trackId || job.result?.tracks.find(t => t.id === trackId)?.followup?.state === 'ready') break;
      } while (!signal.aborted);
      if (!signal.aborted) this.changed({ busy: false, message: 'Analyzed on this device' });
    } catch (error) {
      this.changed(signal.aborted ? { busy: false, message: 'Stopped on this device' } : { busy: false, message: '', error: apiErrorMessage(error, 'Device analysis failed. Retry this field.') });
    } finally {
      this.worker?.terminate(); this.worker = null; this.proceed = null; this.previewPacket = null; this.displayed = false; free(); this.abort = null; this.activeTrack = ''; settled();
      const next = this.pending.shift();
      if (next) void this.run(next.jobId, next.trackId);
    }
  }
}
