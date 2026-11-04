import type { AsteroidDeviceWork } from './asteroids';
import { ApiResponseError, apiErrorMessage, readApiResponse } from './api-response';
import { claimBackgroundComputation, watchForegroundComputation } from './local-compute-budget';

/** Automatic whole-field search in this browser: claim, analyze, upload, repeat. */
export type AutopilotState = { running: boolean; message: string; error?: string; field?: AsteroidDeviceWork['search']; startedAt?: number; reload?: boolean };
type Claim = { state: 'ready'; packet: AsteroidDeviceWork } | { state: 'preparing' | 'waiting'; message?: string; retry_after?: number };
type Reply = { id: number; event: 'progress' | 'result' | 'error'; message?: string; submission?: unknown; timing?: Record<string, number>; kind?: string; evidence?: unknown };
type Options = {
  api: <T>(path: string, method: string, body: unknown, signal: AbortSignal) => Promise<T>;
  worker: (url: string) => Worker;
  bootstrap: (signal: AbortSignal) => Promise<string>;
  claim: typeof claimBackgroundComputation;
  watch: typeof watchForegroundComputation;
  lock: (name: string) => Promise<(() => void) | null>;
  storage: Pick<Storage, 'getItem' | 'setItem'> | null;
  wake: () => Promise<(() => void) | null>;
  sleep: (ms: number, signal: AbortSignal) => Promise<void>;
  heartbeatMs: number;
};
const KEY = /^browser-[a-f0-9]{16}$/;
const sleep = (ms: number, signal: AbortSignal) => new Promise<void>(resolve => {
  const timer = setTimeout(resolve, ms); signal.addEventListener('abort', () => { clearTimeout(timer); resolve(); }, { once: true });
});
const defaults: Options = {
  api: async <T>(path: string, method: string, body: unknown, signal: AbortSignal) => readApiResponse<T>(await fetch(`/api/asteroids/${path}`, {
    method, signal: AbortSignal.any([signal, AbortSignal.timeout(180_000)]), cache: 'no-store',
    ...(method === 'POST' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body ?? {}) } : {}),
  }), 'Automatic search'),
  worker: url => new Worker(url),
  bootstrap: async signal => {
    const response = await fetch('/browser/asteroids-pixels-bootstrap.json', { signal, cache: 'no-store' });
    if (!response.ok) throw new Error('Analysis tools unavailable. Retry.');
    const { worker } = await response.json();
    if (typeof worker !== 'string' || !/^\/browser\/asteroids-pixels-worker-[a-f0-9]{16}\.js$/.test(worker)) throw new Error('Analysis tools need a reload.');
    return worker;
  },
  claim: claimBackgroundComputation, watch: watchForegroundComputation,
  // One automatic contributor per browser profile, whichever tab holds it.
  lock: name => new Promise(resolve => {
    if (typeof navigator === 'undefined' || !navigator.locks) { resolve(() => {}); return; }
    void navigator.locks.request(name, { mode: 'exclusive', ifAvailable: true }, async held => {
      if (!held) { resolve(null); return; }
      await new Promise<void>(release => resolve(release));
    }).catch(() => resolve(null));
  }),
  storage: typeof localStorage === 'undefined' ? null : localStorage,
  wake: async () => {
    try { const sentinel = await navigator.wakeLock?.request('screen'); return sentinel ? () => { void sentinel.release(); } : null; }
    catch { return null; }
  },
  sleep, heartbeatMs: 60_000,
};

export function contributorKey(storage: Options['storage']) {
  const saved = storage?.getItem('exoplanet-asteroid-contributor-v1');
  if (saved && KEY.test(saved)) return saved;
  const key = `browser-${Array.from(crypto.getRandomValues(new Uint8Array(8)), b => b.toString(16).padStart(2, '0')).join('')}`;
  storage?.setItem('exoplanet-asteroid-contributor-v1', key);
  return key;
}

export class AsteroidAutopilot {
  readonly key: string;
  private options: Options;
  private abort: AbortController | null = null;
  private worker: Worker | null = null;
  private loop: Promise<void> = Promise.resolve();
  private busy = false;
  private interrupt: (() => void) | null = null;
  private startFailures = 0;
  constructor(private changed: (state: AutopilotState) => void, private completed: () => void = () => {}, options: Partial<Options> = {}) {
    this.options = { ...defaults, ...options };
    this.key = contributorKey(this.options.storage);
  }

  get running() { return !!this.abort; }

  async start() {
    if (this.abort) return;
    const controller = new AbortController(); this.abort = controller;
    this.changed({ running: true, message: 'Starting' });
    const unlock = await this.options.lock('exoplanet-asteroid-autopilot-v1');
    if (!unlock) { this.abort = null; this.changed({ running: false, message: 'Running in another tab' }); return; }
    // Reductions take priority: the current field is returned to the plan, not penalized.
    const unwatch = this.options.watch(busy => { this.busy = busy; if (busy) this.interrupt?.(); });
    const release = await this.options.wake();
    this.loop = this.run(controller.signal).finally(() => { unwatch(); release?.(); unlock(); });
  }

  /** Stop now and return the current field to the shared plan without penalty. */
  async stop(message = 'Stopped') {
    const controller = this.abort; if (!controller) return;
    controller.abort(); this.worker?.terminate(); this.worker = null;
    await this.loop;
    this.abort = null;
    try { await this.options.api(`auto/${this.key}/release`, 'POST', {}, AbortSignal.timeout(10_000)); } catch { /* The lease expires. */ }
    this.changed({ running: false, message });
  }

  private api<T>(path: string, body: unknown, signal: AbortSignal) { return this.options.api<T>(`auto/${this.key}/${path}`, 'POST', body, signal); }

  private async run(signal: AbortSignal) {
    let backoff = 2000, url = '';
    while (!signal.aborted) {
      try {
        if (this.busy) { this.changed({ running: true, message: 'Paused for a reduction' }); await this.options.sleep(5000, signal); continue; }
        const claim = await this.api<Claim>('claim', {}, signal);
        if (signal.aborted) break;
        if (claim.state !== 'ready') {
          this.changed({ running: true, message: claim.state === 'preparing' ? 'Choosing a public field' : claim.message || 'Waiting for available fields' });
          await this.options.sleep(claim.state === 'preparing' ? 2000 : Math.min(60, Math.max(5, claim.retry_after ?? 60)) * 1000, signal);
          continue;
        }
        if (!url) url = await this.options.bootstrap(signal);
        if (await this.field(url, claim.packet, signal)) this.completed();
        else if (!signal.aborted) await this.api('release', {}, signal);
        backoff = 2000;
      } catch (error) {
        if (signal.aborted) break;
        const status = typeof (error as { status?: unknown })?.status === 'number' ? (error as { status: number }).status : 0;
        const message = apiErrorMessage(error, 'Automatic search');
        if (status === 409 || /need a reload/.test(message)) { this.halt('Reload this page to use the updated analysis', true); break; }
        if ([401, 403, 424, 428].includes(status)) { this.halt(message); break; }
        if (error instanceof Error && !(error instanceof ApiResponseError)) { try { await this.api('release', {}, signal); } catch { /* Lease expires. */ } }
        this.changed({ running: true, message: 'Retrying', error: message });
        await this.options.sleep(backoff, signal); backoff = Math.min(60_000, backoff * 2);
      }
    }
  }

  private halt(error: string, reload = false) {
    this.abort?.abort(); this.abort = null;
    void this.options.api(`auto/${this.key}/release`, 'POST', {}, AbortSignal.timeout(10_000)).catch(() => {});
    this.changed({ running: false, message: 'Stopped', error, reload });
  }

  /** True when a result or a failure was recorded; false when interrupted. */
  private async field(url: string, packet: AsteroidDeviceWork, signal: AbortSignal): Promise<boolean> {
    const startedAt = Date.now(), field = packet.search;
    // A reduction may take the shared CPU budget; keep the reservation while waiting.
    let releaseSlot: (() => void) | null = null;
    let beat = Date.now();
    const heartbeat = async () => { if (Date.now() - beat >= this.options.heartbeatMs) { beat = Date.now(); await this.api('heartbeat', {}, signal); } };
    while (!(releaseSlot = await this.options.claim())) {
      this.changed({ running: true, message: 'Waiting for other analysis', field, startedAt });
      await this.options.sleep(5000, signal); if (signal.aborted || this.busy) return false; await heartbeat();
    }
    if (this.busy) { releaseSlot(); return false; }
    const timer = setInterval(() => { void heartbeat().catch(() => {}); }, Math.min(this.options.heartbeatMs, 15_000));
    try {
      this.changed({ running: true, message: 'Loading images', field, startedAt });
      const reply = await new Promise<Reply>((resolve, reject) => {
        const worker = this.worker = this.options.worker(url);
        worker.onmessage = ({ data }: MessageEvent<Reply>) => {
          if (data.event === 'progress') this.changed({ running: true, message: data.message ?? '', field, startedAt });
          else resolve(data);
        };
        worker.onerror = event => { event.preventDefault?.(); reject(new Error('The analysis worker stopped. Retrying.')); };
        signal.addEventListener('abort', () => reject(new DOMException('Stopped', 'AbortError')), { once: true });
        this.interrupt = () => resolve({ id: 1, event: 'error', kind: 'interrupted' });
        worker.postMessage({ id: 1, mode: 'auto', packet, prefix: `/api/asteroids/auto/${this.key}/fields/${packet.id}` });
      }).finally(() => { this.interrupt = null; this.worker?.terminate(); this.worker = null; });
      if (reply.kind === 'interrupted') return false;
      if (reply.kind === 'runtime') {
        // Return the field untouched; a browser that cannot start must not consume the plan.
        if (++this.startFailures >= 3) throw new ApiResponseError(424, `Analysis tools could not start in this browser: ${(reply.message ?? 'unknown error').slice(0, 120)}`);
        throw new Error(reply.message || 'Analysis tools could not start');
      }
      this.startFailures = 0;
      const timing = { ...(reply.timing ?? {}), seconds: (Date.now() - startedAt) / 1000 };
      if (reply.event === 'result') {
        this.changed({ running: true, message: 'Uploading measured tracklets', field, startedAt });
        await this.api(`fields/${packet.id}/result`, { ...(reply.submission as object), timing }, signal);
        return true;
      }
      if (reply.kind === 'version') throw new ApiResponseError(409, 'Reload this page to use the updated analysis');
      await this.api(`fields/${packet.id}/failure`, {
        packet_sha256: packet.sha256, message: (reply.message || 'Device analysis failed').slice(0, 500),
        kind: reply.kind === 'field' ? 'field' : 'transient', field_manifest: reply.evidence ?? null, timing,
      }, signal);
      return true;
    } finally { clearInterval(timer); releaseSlot(); }
  }
}
