import { claimBackgroundComputation, watchForegroundComputation } from "./local-compute-budget.ts";

export type MoonsCapacity = { memory_bytes: number; input_bytes: number; slots: number; joint_fits: boolean };
export function automaticMoonsCapacity(deviceMemory?: number): MoonsCapacity {
  // This Pyodide build has a 2 GiB heap. deviceMemory is rounded physical RAM,
  // not free RAM; leave room for the browser/OS and use 1 GiB when unavailable.
  const gib = 1024 ** 3;
  const memory = Number.isFinite(deviceMemory) && deviceMemory! > 0 ? deviceMemory! * gib / 2 : gib;
  const memory_bytes = Math.floor(Math.max(256 * 1024 ** 2, Math.min(2 * gib, memory)));
  return { memory_bytes, input_bytes: Math.floor(memory_bytes / 4), slots: 1, joint_fits: true };
}
export type MoonsAssignment = { id: string; attempt: string; expires: number; memory_bytes: number; input_bytes: number;
  specification: { target: string; science: string; stage: string; inputs: string[]; dependencies: string[]; configuration: { target: { name: string }; budget?: number } };
  checkpoint: { revision: number; data: Record<string, unknown> } | null };
export type MoonsCompleted = { id: string; target: string; name: string; stage: string; completed_at: number; sector: number | null; outcome: string | null };
type Phase = "idle" | "loading" | "waiting" | "downloading" | "working" | "publishing" | "pausing" | "reconnecting" | "another-tab" | "error" | "update-required";
export type MoonsContribution = { phase: Phase; wanted: boolean; submitted: number; currentSubmitted: number | null; previous: MoonsCompleted[]; message: string; progress: number | null;
  target: string | null; targetId: string | null; stage: string | null; count: { completed: number; total: number; unit: string } | null; recent: MoonsCompleted[]; download: { received: number; total: number } | null; capacity: MoonsCapacity };
type Reply = { recent?: MoonsCompleted[]; previous?: MoonsCompleted[]; peer: { submitted: number; current_submitted?: number; active: boolean }; assignment?: MoonsAssignment | null; science?: string;
  assignments?: { id: string; attempt: string }[] };
export const initialMoonsContribution: MoonsContribution = { phase: "idle", wanted: false, submitted: 0, currentSubmitted: null, previous: [],
  message: "Ready", progress: null, target: null, targetId: null, stage: null, count: null, recent: [], download: null,
  capacity: automaticMoonsCapacity() };

export class MoonsContributor {
  private instance = crypto.randomUUID();
  private sequence = 0;
  private generation = 0;
  private wanted = false;
  private started = false;
  private busy = false;
  private foreground = false;
  private suspending = false;
  private lastContact = 0;
  private releaseBudget: (() => void) | null = null;
  private worker: Worker | null = null;
  private science: string | null = null;
  private assignment: MoonsAssignment | null = null;
  private completed: Record<string, unknown> | null = null;
  private latestCheckpoint: Record<string, unknown> | null = null;
  private checkpointRevision = 0;
  private saving: Promise<void> | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pending = false;
  private urgent = false;
  private takeover = false;
  private listeners = new Set<() => void>();
  private state = initialMoonsContribution;
  constructor() {
    // Old saved opt-outs and fixed allowances must not disable the full search.
    this.state = { ...this.state, capacity: automaticMoonsCapacity(
      typeof navigator === "undefined" ? undefined : (navigator as Navigator & { deviceMemory?: number }).deviceMemory) };
    watchForegroundComputation(busy => {
      if (busy === this.foreground) return;
      this.foreground = busy;
      if (busy && this.wanted) void this.suspend();
      else if (this.wanted) this.schedule(0);
    });
    window.addEventListener("pagehide", () => {
      if (!this.wanted) return;
      const body = JSON.stringify({ action: "pause", instance: this.instance, sequence: ++this.sequence });
      this.stopWorker(); this.release();
      void fetch("/api/moons/contribute/poll", { method: "POST", headers: { "Content-Type": "application/json" }, body, keepalive: true }).catch(() => {});
    });
  }
  snapshot = () => this.state;
  subscribe = (listener: () => void) => { this.listeners.add(listener); return () => { this.listeners.delete(listener); }; };
  private update(value: Partial<MoonsContribution>) { this.state = { ...this.state, ...(value.phase && value.phase !== this.state.phase ? { progress: null, count: null, download: null } : {}), ...value, wanted: this.wanted }; this.listeners.forEach(listener => listener()); }
  private async request(path: string, body?: Record<string, unknown>): Promise<Reply> {
    const response = await fetch(`/api/moons/contribute/${path}`, { method: body ? "POST" : "GET", cache: "no-store",
      headers: body ? { "Content-Type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined,
      signal: AbortSignal.timeout(path === "poll" || path === "status" ? 10_000 : 30_000) });
    const value = await response.json().catch(() => null);
    if (!response.ok) throw Object.assign(new Error(value?.error ?? "The connection is unavailable."), { status: response.status });
    this.lastContact = performance.now();
    return value;
  }
  async status() {
    try { this.updateCounts(await this.request("status")); } catch {}
  }
  private updateCounts(value: Reply) {
    // A reset or science update can reduce the current count; lifetime credit remains separate.
    this.update({ submitted: value.peer.submitted, currentSubmitted: value.peer.current_submitted ?? null,
      recent: value.peer.current_submitted === undefined ? [] : value.recent ?? [], previous: value.previous ?? [] });
  }
  private release() { this.releaseBudget?.(); this.releaseBudget = null; }
  private stopWorker() { this.worker?.terminate(); this.worker = null; this.science = null; this.busy = false; }
  private schedule(milliseconds = 10_000) {
    if (this.timer) clearTimeout(this.timer);
    if (this.wanted) this.timer = setTimeout(() => void this.tick(), milliseconds);
  }
  async start(takeover = false) {
    if (this.wanted || this.state.phase === "pausing") return;
    this.wanted = true; this.takeover = takeover; this.started = false; ++this.generation;
    this.update({ phase: "loading", message: "Preparing…", progress: null });
    await this.tick();
  }
  private async initialize() {
    if (this.worker || !this.wanted) return;
    const generation = this.generation;
    const result = await fetch("/browser/moons-bootstrap.json", { cache: "no-store", signal: AbortSignal.timeout(20_000) });
    if (!result.ok) throw new Error("Analysis tools unavailable.");
    const bootstrap = await result.json();
    if (!/^\/browser\/moons-worker-[a-f0-9]{16}\.js$/.test(bootstrap.worker)) throw new Error("Reload the analysis tools.");
    if (!this.wanted || generation !== this.generation) return;
    const worker = new Worker(bootstrap.worker); this.worker = worker;
    worker.onmessage = ({ data: message }) => {
      if (worker !== this.worker || generation !== this.generation || !this.wanted) return;
      if (message.event === "ready") { this.science = message.science; this.schedule(0); }
      else if (message.event === "loading") this.update({ phase: message.stage === "download" ? "downloading" : message.stage === "compute" ? "working" : "loading", message: message.message, progress: null, count: null, download: null });
      else if (message.event === "download") this.update({ phase: "downloading", message: `Downloading light curve ${message.file ?? 1}/${message.files ?? 1}`, progress: message.total > 0 ? 100 * message.received / message.total : null, count: null, download: { received: message.received, total: message.total } });
      else if (message.event === "progress") this.update({ phase: "working", message: message.message || "Analysing…", stage: message.stage, progress: Number.isFinite(message.progress) ? Math.max(0, Math.min(100, message.progress)) : null, count: Number.isFinite(message.completed) && message.total > 0 ? { completed: message.completed, total: message.total, unit: message.unit } : null, download: null });
      else if (message.event === "checkpoint" && this.assignment) { this.latestCheckpoint = message.checkpoint; void this.flushCheckpoint(); }
      else if (message.event === "result" && this.assignment) {
        this.completed = message.result; this.busy = false;
        if (message.result.continuation) this.latestCheckpoint = { version: message.result.version, task: this.assignment.id, science: message.result.continuation };
        this.update({ phase: "publishing", message: "Uploading result…", progress: null }); this.schedule(0);
      } else if (message.event === "error") {
        this.busy = false;
        if (message.status === 409) void this.recover();
        else if (message.retryable) void this.retryAssignment(message.message, true);
        else void this.fail(message.message || "Analysis stopped. Retry to continue.");
      }
    };
    worker.onerror = () => { if (worker === this.worker) void this.fail("Analysis stopped. Retry to continue."); };
    worker.postMessage({ action: "initialize" });
  }
  private async flushCheckpoint(): Promise<void> {
    if (this.saving) return this.saving;
    const task = this.assignment;
    if (!task || !this.latestCheckpoint) return;
    const data = this.latestCheckpoint; this.latestCheckpoint = null;
    this.saving = this.request(`tasks/${task.id}/checkpoint`, { instance: this.instance, attempt: task.attempt, revision: ++this.checkpointRevision, data })
      .then(() => {})
      .catch(error => { if ((error as { status?: number }).status !== 409 && this.assignment?.attempt === task.attempt && !this.latestCheckpoint) this.latestCheckpoint = data; })
      .finally(() => { this.saving = null; });
    return this.saving;
  }
  private async recover() {
    this.stopWorker(); this.assignment = null; this.completed = null; this.latestCheckpoint = null; this.started = false;
    await this.status();
    this.update({ phase: "reconnecting", message: "Reconnecting…", progress: null }); this.schedule(2000);
  }
  private async retryAssignment(message: string, reuseWorker = false) {
    const task = this.assignment, generation = this.generation;
    if (!reuseWorker || !this.science || !task) this.stopWorker();
    await this.flushCheckpoint();
    if (task) await this.request(`tasks/${task.id}/release`, { instance: this.instance, attempt: task.attempt, error: message, retry_after: 10 }).catch(() => {});
    if (!this.wanted || generation !== this.generation) return;
    this.assignment = null; this.latestCheckpoint = null; this.completed = null;
    this.update({ phase: "reconnecting", message: "Reconnecting…" }); this.schedule(5000);
  }
  private async tick() {
    if (!this.wanted || this.state.phase === "pausing" || this.suspending) return;
    if (this.pending) { this.urgent = true; return; }
    this.pending = true; const generation = this.generation;
    try {
      if (this.foreground) { this.update({ phase: "waiting", message: "Waiting for your observation…" }); return; }
      if (!this.releaseBudget) {
        const release = await claimBackgroundComputation();
        if (!this.wanted || generation !== this.generation) { release?.(); return; }
        this.releaseBudget = release;
        if (!this.releaseBudget) { this.update({ phase: "waiting", message: "Waiting for another tab…" }); return; }
      }
      if (!this.worker) { this.update({ phase: "loading", message: "Loading tools…" }); await this.initialize(); return; }
      if (!this.science) return;
      if (this.completed && this.assignment) {
        await this.flushCheckpoint();
        await this.request(`tasks/${this.assignment.id}/results`, { instance: this.instance, attempt: this.assignment.attempt, result: this.completed });
        this.assignment = null; this.completed = null; this.latestCheckpoint = null;
      }
      if (!this.wanted || generation !== this.generation) return;
      const value = await this.request("poll", { action: this.started ? "heartbeat" : "start", instance: this.instance,
        sequence: ++this.sequence, ready: !this.assignment, science: this.science, capacity: this.state.capacity,
        takeover: this.takeover, work: this.assignment ? [{ id: this.assignment.id, attempt: this.assignment.attempt, progress: this.state.progress ?? 0 }] : [] });
      if (!this.wanted || generation !== this.generation) return;
      this.started = true; this.takeover = false;
      this.updateCounts(value);
      if (value.assignment && !this.assignment) {
        this.assignment = value.assignment; this.checkpointRevision = value.assignment.checkpoint?.revision ?? 0;
        this.update({ target: value.assignment.specification.configuration.target.name, targetId: value.assignment.specification.target, stage: value.assignment.specification.stage,
          phase: "downloading", message: "Loading light curves…", progress: null, download: null });
        this.busy = true; this.worker.postMessage({ action: "run", assignment: value.assignment, instance: this.instance });
      } else if (!this.assignment) this.update({ phase: "waiting", target: null, targetId: null, stage: null, message: "Waiting for available work…", progress: null, download: null });
      if (this.latestCheckpoint) void this.flushCheckpoint();
    } catch (error) {
      const status = (error as { status?: number }).status, message = error instanceof Error ? error.message : "Connection unavailable.";
      if (generation !== this.generation || !this.wanted) return;
      if (status === 409) {
        if (!this.started && /another tab/i.test(message)) { await this.pause(); this.update({ phase: "another-tab", message }); }
        else if (/version|reload|current Moons/i.test(message)) { await this.pause(); this.update({ phase: "update-required", message }); }
        else await this.recover();
      } else if (status === 401) await this.fail("Session expired. Retry to reconnect.");
      else if (status && status < 500 && status !== 429) await this.fail(message);
      else {
        if (this.busy && performance.now() - this.lastContact > 30_000) await this.retryAssignment(message);
        this.update({ phase: "reconnecting", message: this.completed ? "Upload pending. Keep this tab open." : "Reconnecting…" });
      }
    } finally {
      this.pending = false; const urgent = this.urgent; this.urgent = false;
      if (this.wanted) this.schedule(urgent ? 0 : this.state.phase === "reconnecting" ? 5000 : 10_000);
    }
  }
  private async suspend() {
    if (this.suspending) return;
    this.suspending = true; ++this.generation;
    this.stopWorker(); await this.flushCheckpoint();
    if (this.started) await this.request("poll", { action: "pause", instance: this.instance, sequence: ++this.sequence }).catch(() => {});
    this.assignment = null; this.completed = null; this.latestCheckpoint = null; this.started = false; this.release();
    this.suspending = false;
    this.update({ phase: "waiting", message: "Waiting for your observation…", progress: null }); this.schedule();
  }
  async pause() {
    if (this.state.phase === "pausing") return;
    this.wanted = false; ++this.generation;
    if (this.timer) clearTimeout(this.timer); this.timer = null;
    this.update({ phase: "pausing", message: "Pausing…" }); this.stopWorker();
    await this.flushCheckpoint();
    if (this.started) await this.request("poll", { action: "pause", instance: this.instance, sequence: ++this.sequence }).catch(() => {});
    this.assignment = null; this.completed = null; this.latestCheckpoint = null; this.started = false; this.release();
    this.update({ phase: "idle", message: "Paused", target: null, targetId: null, stage: null, progress: null, download: null });
  }
  private async fail(message: string) { await this.pause(); this.update({ phase: "error", message }); }
}

let singleton: MoonsContributor | null = null;
export function moonsContributor() { return singleton ??= new MoonsContributor(); }
