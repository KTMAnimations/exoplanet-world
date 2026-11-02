import type { AsteroidJob, AsteroidDeviceWork, AsteroidFinding, AsteroidPreliminary } from './asteroids';
import { readApiResponse, apiErrorMessage } from './api-response';
import { backgroundComputationBlocker, claimBackgroundComputation, watchForegroundComputation } from './local-compute-budget';

export type PixelState = { busy: boolean; message: string; error?: string; canSkip?: boolean; running?: boolean };
export type FieldPreview = { jobId: string; packetId: string; runId?: string; search: { date: string; ra: number; dec: number }; rows?:AsteroidDeviceWork["rows"]; total: number; complete: boolean; historical?: boolean; frames: { index: number; date_utc: string; width: number; minimum: number; maximum: number; auto_limits: [number, number]; mean: number; values: Uint16Array; source?: {exposure:string;exptime:number;filter:string;products:Record<string,{url?:string;sha256?:string;retrieved_at?:string}>}; markers?: {id:string;x:number;y:number;status:string}[] }[] };
type Options = {
  preview: (value: FieldPreview | null) => void;
  api: <T>(path: string, method: string, body: unknown, signal: AbortSignal) => Promise<T>;
  bytes: (path: string, signal: AbortSignal) => Promise<ArrayBuffer>;
  worker: (url: string) => Worker;
  bootstrap: (signal: AbortSignal) => Promise<string>;
  claim: typeof claimBackgroundComputation;
  watch: typeof watchForegroundComputation;
  blocker: typeof backgroundComputationBlocker;
};
const defaults: Options = {
  preview: () => {},
  api: async <T>(path: string, method: string, body: unknown, signal: AbortSignal) => readApiResponse<T>(await fetch(`/api/asteroids/${path}`, {
    method, signal: AbortSignal.any([signal, AbortSignal.timeout(120_000)]), cache: 'no-store',
    ...(method === 'POST' ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
  }), 'Could not load this field'),
  // Display pixels arrive gzipped; the browser expands them.
  bytes: async (path, signal) => {
    const response = await fetch(`/api/asteroids/${path}`, { signal: AbortSignal.any([signal, AbortSignal.timeout(120_000)]), cache: 'no-store' });
    if (!response.ok) await readApiResponse(response, 'Could not load this frame');
    if (!response.body) throw new Error('Could not load this frame');
    return new Response(response.body.pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
  },
  worker: url => new Worker(url),
  bootstrap: async signal => {
    const response = await fetch('/browser/asteroids-pixels-bootstrap.json', { signal, cache: 'no-store' });
    if (!response.ok) throw new Error('Analysis tools unavailable. Retry.');
    const { worker } = await response.json();
    if (typeof worker !== 'string' || !/^\/browser\/asteroids-pixels-worker-[a-f0-9]{16}\.js$/.test(worker)) throw new Error('Analysis tools need a reload.');
    return worker;
  },
  claim: claimBackgroundComputation, watch: watchForegroundComputation, blocker: backgroundComputationBlocker,
};
const motionSteps: [RegExp, number][] = [[/^Loading analysis tools/, 1], [/^(Loading quality masks|Preparing analysis)/, 2], [/^(Finding calibrated|Measuring exposure)/, 3], [/^Checking stationary/, 4]];
const elapsed = (since: number) => { const seconds = Math.floor((Date.now() - since) / 1000); return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`; };

/** User-started, cancellable analysis. Closing the workspace terminates WASM. */
export class AsteroidPixels {
  private options: Options;
  private abort: AbortController | null = null;
  private worker: Worker | null = null;
  private activeTrack = "";
  private pending: { jobId: string; trackId: string }[] = [];
  private finished: Promise<void> = Promise.resolve();
  private disposed = false;
  private advancing = false;
  private generation = 0;
  constructor(private changed: (state: PixelState) => void, private updated: (job: AsteroidJob) => void, options: Partial<Options> = {}) {
    this.options = { ...defaults, ...options };
  }
  private emit(state: PixelState) { this.changed(state); }
  stop() { this.generation++; this.pending = []; this.abort?.abort(); this.worker?.terminate(); this.worker = null; this.emit({ busy: false, message: 'Stopped on this device' }); }
  dispose() { this.disposed = true; this.stop(); }
  async view(jobId: string, packetId: string) { await this.browse(jobId,packetId); }
  async browse(jobId: string, packetId?: string) {
    const finished=this.finished; this.stop(); const generation=this.generation; await finished;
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
      let preview:FieldPreview={jobId,packetId:packet.id,search:packet.search,rows:packet.rows,total:packet.rows.length,frames:[],complete:false,historical:!!packetId};
      this.options.preview(preview);let next=0;
      await Promise.all(Array.from({length:Math.min(3,packet.rows.length)},async()=>{
        while(next<packet.rows.length && !signal.aborted){
          const path=`jobs/${jobId}/device/${packet.id}/previews/${next++}`;
          // The description renders and caches the frame; its pixels are then a cached read.
          const described=await api<Omit<FieldPreview['frames'][number],'values'>>(path),buffer=await this.options.bytes(`${path}/pixels`,signal);
          const values=new Uint16Array(buffer);
          if(values.length!==described.width*described.width)throw Error('Incomplete frame pixels. Reload this field.');
          const frame={...described,values};
          if(signal.aborted)return;
          preview={...preview,frames:[...preview.frames,frame].sort((a,b)=>a.index-b.index)};
          this.options.preview(preview);this.emit({busy:true,message:`Loading images ${preview.frames.length} / ${preview.total}`,canSkip:true});
        }
      }));
      if(!signal.aborted){
        const saved=await api<{run_id:string}>(`jobs/${jobId}/device/${packet.id}/run`,'POST',{});
        if(!signal.aborted){this.options.preview({...preview,runId:saved.run_id});this.emit({busy:false,message:'',canSkip:!packetId});}
      }
    } catch(error) { if(!signal.aborted){controller.abort();this.emit({busy:false,message:'',error:apiErrorMessage(error,'Could not load images. Retry.'),canSkip:!packetId});} }
    finally {if(this.abort===controller)this.abort=null;settled();}
  }
  async analyzeFinding(flag:AsteroidFinding) {
    const finished=this.finished;this.stop();const generation=this.generation;await finished;
    if(generation===this.generation)await this.run(flag.job_id,undefined,flag.packet_id,flag);
  }
  async preliminary(jobId:string,packetId:string):Promise<AsteroidPreliminary|null> {
    if(this.disposed)return null;
    // Checking another field replaces a check still running; its result would be discarded.
    const previous=this.finished;this.abort?.abort();
    let settled!:()=>void;const finished=new Promise<void>(resolve=>settled=resolve);this.finished=finished;
    const current=()=>this.finished===finished;
    let stage='',step=0,since=Date.now();
    const show=()=>{if(current())this.emit({busy:true,message:`${stage} · ${elapsed(since)}`});};
    const report=(message:string,next:number)=>{if(next!==step){step=next;since=Date.now();}stage=message;show();};
    // Shown before any request, so starting a check is always visible.
    report('Starting',0);
    await previous;
    if(this.disposed || !current()){settled();return null;}
    const controller=new AbortController();this.abort=controller;const signal=controller.signal;
    const api=<T>(path:string,method='GET',body?:unknown)=>this.options.api<T>(path,method,body,signal);
    let release:(()=>void)|null=null,unwatch:(()=>void)|null=null;let failure:string|undefined;let paused=false;
    const ticker=setInterval(()=>{if(stage)show();},1000);
    const prefix=`jobs/${jobId}/device/${packetId}`;
    try {
      const cached=await api<AsteroidPreliminary>(`${prefix}/preliminary`);
      if(cached.state==='ready')return cached;
      await api(`${prefix}/preliminary`,'POST',{});
      const packet=await api<AsteroidDeviceWork>(`${prefix}/packet`);
      while(!(release=await this.options.claim())) {
        report(`Waiting for ${this.options.blocker()} on this device to finish. Starts automatically; you can mark objects now`,-1);
        await new Promise<void>((resolve,reject)=>{const timer=setTimeout(resolve,500);signal.addEventListener('abort',()=>{clearTimeout(timer);reject(Error('Stopped'));},{once:true});});
        if(signal.aborted)return null;
      }
      if(signal.aborted)return null;
      unwatch=this.options.watch(busy=>{if(busy){paused=true;controller.abort();}});
      const url=await this.options.bootstrap(signal);if(signal.aborted)return null;
      this.worker=this.options.worker(url);
      const submission=await new Promise<unknown>((resolve,reject)=>{
        const finish=(error?:Error,result?:unknown)=>{clearTimeout(timer);signal.removeEventListener('abort',cancelled);if(error)reject(error);else resolve(result);};
        const cancelled=()=>finish(Error('Stopped'));
        const timer=setTimeout(()=>finish(Error('Motion check timed out. You can still mark objects.')),600000);
        signal.addEventListener('abort',cancelled,{once:true});
        this.worker!.onerror=e=>finish(Error(e.message));
        this.worker!.onmessage=({data})=>{if(data.id!==packetId||signal.aborted)return;if(data.event==='progress'){const text=String(data.message).replace(/ · on this device$/,''),next=motionSteps.find(([pattern])=>pattern.test(text))?.[1]??step;report(`Step ${next} of 4 · ${text}`,next);}if(data.event==='error')finish(Error(data.message));if(data.event==='result')finish(undefined,data.submission);};
        this.worker!.postMessage({id:packetId,jobId,packet,mode:'preliminary'});
      });
      return await api<AsteroidPreliminary>(`${prefix}/preliminary/result`,'POST',submission);
    } catch(error) {
      if(!signal.aborted)failure=apiErrorMessage(error,'Motion check unavailable. You can still mark objects.');
      return null;
    } finally {clearInterval(ticker);this.worker?.terminate();this.worker=null;unwatch?.();release?.();if(this.abort===controller)this.abort=null;if(current())this.emit({busy:false,message:'',error:failure??(paused?'Paused for a reduction on this device. ':undefined)});settled();}
  }
  async next(jobId: string, viewedPacket?: string) {
    if (this.advancing || this.disposed) return;
    this.advancing = true;
    const finished = this.finished; this.stop(); const generation = this.generation; await finished;
    if (this.disposed || generation !== this.generation) { this.advancing = false; return; }
    const signal = new AbortController().signal;
    try {
      this.emit({ busy: true, message: 'Loading next field…' });
      const job = await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'GET', undefined, signal);
      if (this.disposed || generation !== this.generation) return;
      if (job.device_work && (!viewedPacket || job.device_work.id === viewedPacket)) this.updated(await this.options.api<AsteroidJob>(`jobs/${jobId}`, 'POST', { action: 'next' }, signal));
      if (generation === this.generation) void this.browse(jobId);
    } catch (error) { if (!this.disposed) this.emit({ busy: false, message: '', error: apiErrorMessage(error, 'Could not load the next field') }); }
    finally { this.advancing = false; }
  }
  revise(jobId: string, trackId: string) {
    this.pending = this.pending.filter(item => item.jobId !== jobId || item.trackId !== trackId);
    if (this.activeTrack === `${jobId}:${trackId}`) { this.abort?.abort('revision'); this.worker?.terminate(); this.worker = null; }
  }
  async run(jobId: string, trackId?: string, historyPacket?: string, flag?: AsteroidFinding) {
    if (this.disposed) return;
    if (!trackId && !flag) { this.emit({busy:false,message:'',error:'Mark an object before requesting analysis.'});return; }
    if (this.abort) {
      if (trackId && this.activeTrack !== `${jobId}:${trackId}` && !this.pending.some(item => item.jobId === jobId && item.trackId === trackId)) this.pending.push({ jobId, trackId });
      return;
    }
    let settled!: () => void; this.finished = new Promise(resolve => { settled = resolve; });
    const controller = new AbortController(); this.abort = controller;
    this.activeTrack = trackId ? `${jobId}:${trackId}` : "";
    const signal = controller.signal;
    let interrupted = false;
    const api = <T>(path: string, method = 'GET', body?: unknown) => this.options.api<T>(path, method, body, signal);
    const progress = (message: string) => { if (!signal.aborted) this.emit({ busy: true, message }); };
    const pause = (ms: number) => new Promise<void>((resolve, reject) => {
      if (signal.aborted) { reject(new Error('Stopped')); return; }
      const cancelled = () => { clearTimeout(timer); reject(new Error('Stopped')); };
      const timer = setTimeout(() => { signal.removeEventListener('abort', cancelled); resolve(); }, ms);
      signal.addEventListener('abort', cancelled, { once: true });
    });
    let release: (() => void) | null = null;
    let unwatch: (() => void) | null = null;
    const free = () => { unwatch?.(); unwatch = null; release?.(); release = null; };
    const claim = async () => {
      progress('Preparing analysis…');
      while (!(release = await this.options.claim())) {
        progress('Waiting for other local analysis…');
        await pause(1500);
      }
      if (signal.aborted) throw new Error('Stopped');
      unwatch = this.options.watch(busy => { if (busy) { interrupted = true; controller.abort(); } });
      if (signal.aborted) throw new Error('Stopped');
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
        if (!packet && trackId && ['ready','shared'].includes(job.result?.tracks.find(t=>t.id===trackId)?.followup?.state??'')) { this.emit({busy:false,message:'Using shared follow-up results'});return; }
        if (!packet || packet.target.track !== trackId) throw new Error('This field is no longer selected. Load it again.');
        await claim();
        const url = await this.options.bootstrap(signal);
        if (signal.aborted) throw new Error('Stopped');
        this.worker = this.options.worker(url);
        const phase = (message: unknown) => new Promise<unknown>((resolve, reject) => {
          const finish = (error?: Error, result?: unknown) => { clearTimeout(timer); signal.removeEventListener('abort', cancelled); if (error) reject(error); else resolve(result); };
          const cancelled = () => finish(new Error('Stopped'));
          const timer = setTimeout(() => finish(new Error('This field took too long. Retry.')), 10 * 60_000);
          signal.addEventListener('abort', cancelled, { once: true });
          this.worker!.onerror = event => finish(new Error(event.message || 'Device analysis failed'));
          this.worker!.onmessage = ({ data }) => {
            if (data.id !== packet.id || signal.aborted) return;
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
          this.worker!.postMessage(message);
        });
        const submission = await phase(flag ? {id:packet.id,jobId,packet,mode:'flag',flag} : {id:packet.id,jobId,packet,mode:'followup'});
        this.worker.terminate(); this.worker = null; free();
        progress('Saving measured results…');
        if(flag) { await api(`jobs/${jobId}/device/${packet.id}/flags/${flag.id}/result`,'POST',submission);job=await api<AsteroidJob>(`jobs/${jobId}`); }
        else job = await api<AsteroidJob>(`jobs/${jobId}/device/${packet.id}/result`, 'POST', submission);
        this.updated(job);
        if (!trackId || job.result?.tracks.find(t => t.id === trackId)?.followup?.state === 'ready') break;
      } while (!signal.aborted);
      if (!signal.aborted) this.emit({busy:false,message:'Analyzed on this device'});
    } catch(error) {
      this.emit(signal.aborted ? {busy:false,message:interrupted?'Paused for foreground analysis; your flag is saved.':'Stopped on this device'} : {busy:false,message:'',error:apiErrorMessage(error,'Analysis failed; your flag is saved.')});
    } finally {
      this.worker?.terminate(); this.worker = null; free(); this.abort = null; this.activeTrack = ''; settled();
      const next = this.pending.shift();
      if (next) void this.run(next.jobId, next.trackId);
    }
  }
}
