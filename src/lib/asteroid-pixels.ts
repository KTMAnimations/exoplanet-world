import type { AsteroidJob, AsteroidDeviceWork, AsteroidFinding } from './asteroids';
import { readApiResponse, apiErrorMessage } from './api-response';
import { claimBackgroundComputation, claimImagePreview, watchForegroundComputation } from './local-compute-budget';

export type PixelState = { busy: boolean; message: string; error?: string; canSkip?: boolean; running?: boolean };
export type FieldPreview = { jobId: string; packetId: string; search: { date: string; ra: number; dec: number }; total: number; complete: boolean; historical?: boolean; frames: { index: number; date_utc: string; width: number; png: string; markers?: {id:string;x:number;y:number;status:string}[] }[] };
type Options = {
  preview: (value: FieldPreview | null) => void;
  api: <T>(path: string, method: string, body: unknown, signal: AbortSignal) => Promise<T>;
  worker: (url: string) => Worker;
  bootstrap: (signal: AbortSignal) => Promise<string>;
  claim: typeof claimBackgroundComputation;
  claimPreview: typeof claimImagePreview;
  watch: typeof watchForegroundComputation;
  idleWait: number;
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
  idleWait: 30_000,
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
  private continuousJob: string | null = null;
  private browsing = false;
  constructor(private changed: (state: PixelState) => void, private updated: (job: AsteroidJob) => void, options: Partial<Options> = {}) {
    this.options = { ...defaults, ...options };
  }
  private emit(state: PixelState) { this.changed({ ...state, running: !!this.continuousJob }); }
  stop() { this.continuousJob = null; this.generation++; this.pending = []; this.abort?.abort(); this.worker?.terminate(); this.worker = null; this.emit({ busy: false, message: 'Stopped on this device' }); }
  dispose() { this.disposed = true; this.stop(); }
  framesReady(packetId: string) { if (packetId === this.previewPacket) { this.displayed = true; this.proceed?.(); } }
  async open(jobId: string, continuous = false) { const finished = this.finished; this.stop(); this.browsing = false; const generation = this.generation; await finished; if (generation === this.generation) { this.continuousJob = continuous ? jobId : null; await this.run(jobId); } }
  async view(jobId: string, packetId: string) { await this.browse(jobId,packetId); }
  async browse(jobId: string, packetId?: string) {
    const finished=this.finished; this.stop(); this.browsing=true; const generation=this.generation; await finished;
    if(this.disposed || generation!==this.generation)return;
    let settled!:()=>void;this.finished=new Promise(resolve=>settled=resolve);
    const controller=new AbortController();this.abort=controller;const signal=controller.signal;
    const api=<T>(path:string,method='GET',body?:unknown)=>this.options.api<T>(path,method,body,signal);
    this.options.preview(null);this.emit({busy:true,message:'Loading images…',canSkip:true});
    try {
      if(!packetId)await api(`jobs/${jobId}`,'POST',{action:'load',stream:true,discovery:true,visual:true});
      let job=await api<AsteroidJob>(`jobs/${jobId}`);
      while(!packetId && ['queued','running'].includes(job.state)) {
        if(signal.aborted)throw Error('Stopped');
        await new Promise(resolve=>setTimeout(resolve,500));job=await api<AsteroidJob>(`jobs/${jobId}`);
      }
      if(signal.aborted)throw Error('Stopped');this.updated(job);
      const packet=packetId?await api<AsteroidDeviceWork>(`jobs/${jobId}/device/${packetId}/packet`):job.device_work;
      if(!packet)throw Error(job.state==='failed'?job.message:'No field is ready. Retry loading images.');
      let preview:FieldPreview={jobId,packetId:packet.id,search:packet.search,total:packet.rows.length,frames:[],complete:false,historical:!!packetId};
      this.options.preview(preview);let next=0;
      await Promise.all(Array.from({length:Math.min(3,packet.rows.length)},async()=>{
        while(next<packet.rows.length && !signal.aborted){
          const frame=await api<FieldPreview['frames'][number]>(`jobs/${jobId}/device/${packet.id}/previews/${next++}`);
          if(signal.aborted)return;
          preview={...preview,frames:[...preview.frames,frame].sort((a,b)=>a.index-b.index)};
          this.options.preview(preview);this.emit({busy:true,message:`Loading images ${preview.frames.length} / ${preview.total}`,canSkip:true});
        }
      }));
      if(!signal.aborted)this.emit({busy:false,message:'',canSkip:!packetId});
    } catch(error) { if(!signal.aborted){controller.abort();this.emit({busy:false,message:'',error:apiErrorMessage(error,'Could not load images. Retry.'),canSkip:!packetId});} }
    finally {if(this.abort===controller)this.abort=null;settled();}
  }
  async analyzeFinding(flag:AsteroidFinding) {
    const finished=this.finished;this.stop();const generation=this.generation;await finished;
    if(generation===this.generation)await this.run(flag.job_id,undefined,flag.packet_id,flag);
  }
  async next(jobId: string) {
    if (this.advancing || this.disposed) return;
    this.advancing = true;
    const continuous = this.continuousJob === jobId;
    const browsing = this.browsing;
    const finished = this.finished; this.stop(); const generation = this.generation; await finished;
    if (this.disposed || generation !== this.generation) { this.advancing = false; return; }
    const signal = new AbortController().signal;
    try {
      if (continuous) this.continuousJob = jobId;
      this.emit({ busy: true, message: 'Loading next field…' });
      const job = await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'GET', undefined, signal);
      if (this.disposed || generation !== this.generation) return;
      if (job.device_work) this.updated(await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'next' }, signal));
      if (generation === this.generation) { if(browsing&&!continuous)void this.browse(jobId);else void this.run(jobId); }
    } catch (error) { this.continuousJob = null; if (!this.disposed) this.emit({ busy: false, message: '', error: apiErrorMessage(error, 'Could not load the next field') }); }
    finally { this.advancing = false; }
  }
  revise(jobId: string, trackId: string) {
    this.pending = this.pending.filter(item => item.jobId !== jobId || item.trackId !== trackId);
    if (this.activeTrack === `${jobId}:${trackId}`) { this.abort?.abort('revision'); this.worker?.terminate(); this.worker = null; }
  }
  async run(jobId: string, trackId?: string, historyPacket?: string, flag?: AsteroidFinding) {
    if (this.disposed) return;
    if (this.abort) {
      if (trackId && this.activeTrack !== `${jobId}:${trackId}` && !this.pending.some(item => item.jobId === jobId && item.trackId === trackId)) this.pending.push({ jobId, trackId });
      return;
    }
    let settled!: () => void; this.finished = new Promise(resolve => { settled = resolve; });
    const controller = new AbortController(); this.abort = controller;
    this.activeTrack = trackId ? `${jobId}:${trackId}` : "";
    if (!trackId && !flag) this.options.preview(null);
    const signal = controller.signal;
    let completed = false, interrupted = false;
    const api = <T>(path: string, method = 'GET', body?: unknown) => this.options.api<T>(path, method, body, signal);
    let canSkip = false;
    const progress = (message: string) => { if (!signal.aborted) this.emit({ busy: true, message, canSkip }); };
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
      if (!preview) unwatch = this.options.watch(busy => { if (busy) { interrupted = true; controller.abort(); } });
      if (signal.aborted) throw new Error('Stopped');
    };
    try {
      do {
        progress('Finding images…');
        if (!historyPacket) await api(trackId ? `jobs/${jobId}/tracks/${trackId}/followup` : `jobs/${jobId}`, 'POST', { action: 'load', stream: true, ...(!trackId && this.continuousJob === jobId ? { discovery: true } : {}) });
        let job = await api<AsteroidJob>(`jobs/${jobId}`);
        while (!historyPacket && ['queued','running'].includes(job.state)) {
          this.updated(job); progress(job.message); await pause(1500); job = await api<AsteroidJob>(`jobs/${jobId}`);
        }
        this.updated(job);
        if (!historyPacket && job.state === 'failed') {
          if (!trackId && this.continuousJob === jobId && job.message.includes('All available fields are reserved or completed')) {
            canSkip = false; progress('Waiting for available fields…'); await pause(this.options.idleWait);
            if (this.pending.length) break;
            continue;
          }
          if (!trackId) throw new Error(job.message);
          job = await api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'skip', reason: job.message }); this.updated(job);
          const followup = job.result?.tracks.find(t => t.id === trackId)?.followup;
          if (!followup || followup.state === 'ready') break;
          continue;
        }
        const packet = historyPacket ? await api<AsteroidDeviceWork>(`jobs/${jobId}/device/${historyPacket}/packet`) : job.device_work;
        if (!packet && ((!trackId && job.shared && job.result?.tracks.some(t => t.catalog_status === 'unmatched' && (!t.review || t.review.decision === 'unreviewed')))
          || (trackId && ['ready', 'shared'].includes(job.result?.tracks.find(t => t.id === trackId)?.followup?.state ?? '')))) {
          completed = true;
          this.emit({ busy: !!this.continuousJob, message: trackId ? 'Using shared search results' : 'Ready for review' });
          return;
        }
        if (!packet || packet.target.track !== trackId) throw new Error('This field is no longer selected. Load it again.');
        canSkip = !trackId && !historyPacket;
        await claim(!trackId && !flag);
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
        if(flag)submission=await phase('result',{id:packet.id,jobId,packet,mode:'flag',flag});
        else if (!trackId) {
          await phase('preview-ready', { id: packet.id, jobId, packet, mode: 'preview' });
          free();
          if (historyPacket) {
            this.options.preview({ ...preview, complete: true });
            this.emit({ busy: false, message: 'Saved images' });
            return;
          }
          progress('Displaying frames…');
          if (this.continuousJob === jobId) {
            // A background tab or candidate review must not block contributed
            // compute on requestAnimationFrame or image element callbacks.
            await pause(100);
          } else {
            // Wait for the actual images to paint before starting scientific work.
            await new Promise<void>((resolve, reject) => {
              const cancelled = () => { this.proceed = null; reject(new Error('Stopped')); };
              if (signal.aborted) { cancelled(); return; }
              if (this.displayed) { resolve(); return; }
              signal.addEventListener('abort', cancelled, { once: true });
              this.worker!.onerror = event => { signal.removeEventListener('abort', cancelled); this.proceed = null; reject(new Error(event.message || 'Reload the image viewer')); };
              this.proceed = () => { signal.removeEventListener('abort', cancelled); this.proceed = null; resolve(); };
            });
          }
          await claim();
          submission = await phase('result', { id: packet.id, action: 'analyze' });
        } else submission = await phase('result', { id: packet.id, jobId, packet, mode: 'analyze' });
        this.worker.terminate(); this.worker = null; free();
        canSkip = false;
        progress('Saving measured results…');
        if(flag) { await api(`jobs/${jobId}/device/${packet.id}/flags/${flag.id}/result`,'POST',submission);job=await api<AsteroidJob>(`jobs/${jobId}`); }
        else job = await api<AsteroidJob>(`jobs/${jobId}/device/${packet.id}/result`, 'POST', submission);
        this.updated(job);
        if (this.continuousJob === jobId && !job.survey) this.continuousJob = null;
        if (!trackId && !flag) this.options.preview({ ...preview, complete: true });
        if (!trackId || job.result?.tracks.find(t => t.id === trackId)?.followup?.state === 'ready') break;
      } while (!signal.aborted);
      completed = !signal.aborted;
      if (completed) this.emit({ busy: !!this.continuousJob, message: this.continuousJob ? 'Loading next field…' : 'Analyzed on this device' });
    } catch (error) {
      completed = signal.reason === 'revision' && !!this.continuousJob;
      if (!interrupted && !completed) this.continuousJob = null;
      if (interrupted && trackId && this.continuousJob) this.pending.unshift({ jobId, trackId });
      this.emit((interrupted || completed) && this.continuousJob ? { busy: true, message: interrupted ? 'Waiting for other local analysis…' : 'Loading next field…' } : signal.aborted ? { busy: false, message: 'Stopped on this device' } : { busy: false, message: '', error: apiErrorMessage(error, 'Device analysis failed. Retry this field.') });
    } finally {
      this.worker?.terminate(); this.worker = null; this.proceed = null; this.previewPacket = null; this.displayed = false; free(); this.abort = null; this.activeTrack = ''; settled();
      const next = this.pending.shift();
      if (next) void this.run(next.jobId, next.trackId);
      else if (this.continuousJob && (completed || interrupted)) void this.run(this.continuousJob);
    }
  }
}
