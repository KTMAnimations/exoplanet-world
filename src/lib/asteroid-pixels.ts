import type { AsteroidJob } from './asteroids';
import { readApiResponse, apiErrorMessage } from './api-response';
import { claimBackgroundComputation, watchForegroundComputation } from './local-compute-budget';

export type PixelState = { busy: boolean; message: string; error?: string };
type Options = {
  api: <T>(path: string, method: string, body: unknown, signal: AbortSignal) => Promise<T>;
  worker: (url: string) => Worker;
  bootstrap: (signal: AbortSignal) => Promise<string>;
  claim: typeof claimBackgroundComputation;
  watch: typeof watchForegroundComputation;
};
const defaults: Options = {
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
  claim: claimBackgroundComputation, watch: watchForegroundComputation,
};

/** User-started, cancellable analysis. Closing the workspace terminates WASM. */
export class AsteroidPixels {
  private options: Options;
  private abort: AbortController | null = null;
  private worker: Worker | null = null;
  private activeTrack = "";
  private pending: { jobId: string; trackId: string }[] = [];
  constructor(private changed: (state: PixelState) => void, private updated: (job: AsteroidJob) => void, options: Partial<Options> = {}) {
    this.options = { ...defaults, ...options };
  }
  stop() { this.pending = []; this.abort?.abort(); this.worker?.terminate(); this.worker = null; }
  revise(jobId: string, trackId: string) {
    this.pending = this.pending.filter(item => item.jobId !== jobId || item.trackId !== trackId);
    if (this.activeTrack === `${jobId}:${trackId}`) { this.abort?.abort(); this.worker?.terminate(); this.worker = null; }
  }
  async run(jobId: string, trackId?: string) {
    if (this.abort) {
      if (trackId && this.activeTrack !== `${jobId}:${trackId}` && !this.pending.some(item => item.jobId === jobId && item.trackId === trackId)) this.pending.push({ jobId, trackId });
      return;
    }
    const controller = new AbortController(); this.abort = controller;
    this.activeTrack = trackId ? `${jobId}:${trackId}` : "";
    const signal = controller.signal;
    const api = <T>(path: string, method = 'GET', body?: unknown) => this.options.api<T>(path, method, body, signal);
    const progress = (message: string) => { if (!signal.aborted) this.changed({ busy: true, message }); };
    const pause = (ms: number) => new Promise<void>((resolve, reject) => {
      if (signal.aborted) { reject(new Error('Stopped')); return; }
      const cancelled = () => { clearTimeout(timer); reject(new Error('Stopped')); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', cancelled); resolve(); }, ms);
      signal.addEventListener('abort', cancelled, { once: true });
    });
    let release: (() => void) | null = null;
    let unwatch: (() => void) | null = null;
    try {
      do {
        progress('Retrieving images…');
        await api(trackId ? `jobs/${jobId}/tracks/${trackId}/followup` : `jobs/${jobId}`, 'POST', { action: 'load' });
        let job = await api<AsteroidJob>(`jobs/${jobId}`);
        while (['queued','running'].includes(job.state)) {
          this.updated(job); progress(job.message); await pause(1500); job = await api<AsteroidJob>(`jobs/${jobId}`);
        }
        this.updated(job);
        if (job.state === 'failed') {
          if (!trackId) throw new Error(job.message);
          job = await api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'skip', reason: job.message }); this.updated(job);
          const followup = job.result?.tracks.find(t => t.id === trackId)?.followup;
          if (!followup || followup.state === 'ready') break;
          continue;
        }
        const packet = job.device_work;
        if (!packet || packet.target.track !== trackId) throw new Error('This field is no longer selected. Load it again.');
        progress('Waiting for this device…');
        while (!(release = await this.options.claim())) await pause(1500);
        if (signal.aborted) throw new Error('Stopped');
        unwatch = this.options.watch(busy => { if (busy) controller.abort(); });
        const url = await this.options.bootstrap(signal);
        if (signal.aborted) throw new Error("Stopped");
        this.worker = this.options.worker(url);
        const submission = await new Promise<unknown>((resolve, reject) => {
          const finish = (error?: Error, result?: unknown) => { clearTimeout(timer); signal.removeEventListener('abort', cancelled); if (error) reject(error); else resolve(result); };
          const cancelled = () => finish(new Error('Stopped'));
          const timer = setTimeout(() => finish(new Error('This device took too long to analyze the field. Retry.')), 10 * 60_000);
          signal.addEventListener('abort', cancelled, { once: true });
          this.worker!.onerror = event => finish(new Error(event.message || 'Device analysis failed'));
          this.worker!.onmessage = ({ data }) => {
            if (data.id !== packet.id) return;
            if (data.event === 'progress') progress(data.message);
            if (data.event === 'result') finish(undefined, data.submission);
            if (data.event === 'error') {
              const error = new Error(data.message);
              if (data.evidence) {
                void api(`jobs/${jobId}/device/${packet.id}/failure`, 'POST', { packet_sha256: packet.sha256, message: String(data.message).slice(0, 500), field_manifest: data.evidence })
                  .catch(() => {}).finally(() => finish(error));
              } else finish(error);
            }
          };
          this.worker!.postMessage({ id: packet.id, jobId, packet });
        });
        this.worker.terminate(); this.worker = null; unwatch(); unwatch = null; release(); release = null;
        progress('Saving measured results…');
        job = await api<AsteroidJob>(`jobs/${jobId}/device/${packet.id}/result`, 'POST', submission); this.updated(job);
        if (!trackId || job.result?.tracks.find(t => t.id === trackId)?.followup?.state === 'ready') break;
      } while (!signal.aborted);
      if (!signal.aborted) this.changed({ busy: false, message: 'Analyzed on this device' });
    } catch (error) {
      this.changed(signal.aborted ? { busy: false, message: 'Stopped on this device' } : { busy: false, message: '', error: apiErrorMessage(error, 'Device analysis failed. Retry this field.') });
    } finally {
      this.worker?.terminate(); this.worker = null; unwatch?.(); release?.(); this.abort = null; this.activeTrack = "";
      const next = this.pending.shift();
      if (next) void this.run(next.jobId, next.trackId);
    }
  }
}
