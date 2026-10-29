import { claimBackgroundComputation, watchForegroundComputation } from "./local-compute-budget.ts";

export type MoonsCapacity = { memory_bytes: number; input_bytes: number; slots: number; joint_fits: boolean; task_memory_bytes: number };
export function automaticMoonsCapacity(deviceMemory?: number, cpus = 1): MoonsCapacity {
  // This Pyodide build has a 2 GiB heap. deviceMemory is rounded physical RAM,
  // not free RAM; leave room for the browser/OS and use 1 GiB when unavailable.
  const gib = 1024 ** 3;
  const memory = Number.isFinite(deviceMemory) && deviceMemory! > 0 ? deviceMemory! * gib / 2 : gib;
  const memory_bytes = Math.floor(Math.max(256 * 1024 ** 2, Math.min(4 * gib, memory)));
  const slots = memory_bytes >= 4 * gib && cpus >= 4 ? 2 : 1;
  const task_memory_bytes = Math.min(2 * gib, Math.floor(memory_bytes / slots));
  return { memory_bytes: slots * task_memory_bytes, input_bytes: Math.floor(slots * task_memory_bytes / 4), slots, joint_fits: true, task_memory_bytes };
}
export type MoonsAssignment = { id: string; attempt: string; expires: number; memory_bytes: number; input_bytes: number;
  specification: { target: string; science: string; stage: string; inputs: string[]; dependencies: string[]; configuration: { target: { name: string }; budget?: number } };
  checkpoint: { revision: number; data: Record<string, unknown> } | null };
export type MoonsCompleted = { id: string; target: string; name: string; stage: string; completed_at: number; sector: number | null; outcome: string | null };
type Phase = "idle" | "loading" | "waiting" | "downloading" | "working" | "publishing" | "pausing" | "reconnecting" | "another-tab" | "error" | "update-required";
export type MoonsContribution = { phase: Phase; wanted: boolean; submitted: number; currentSubmitted: number | null; previous: MoonsCompleted[]; message: string; progress: number | null;
  startedAt: number | null; updatedAt: number | null; evaluations: number | null;
  target: string | null; targetId: string | null; stage: string | null; count: { completed: number; total: number; unit: string } | null; recent: MoonsCompleted[]; download: { received: number; total: number } | null; capacity: MoonsCapacity; tasks: MoonsTaskProgress[] };
export type MoonsTaskProgress = Pick<MoonsContribution, "phase" | "message" | "progress" | "count" | "download" | "target" | "targetId" | "stage" | "startedAt" | "updatedAt" | "evaluations"> & { id: string };
type Slot = { worker: Worker | null; science: string | null; assignment: MoonsAssignment | null; completed: Record<string, unknown> | null;
  latestCheckpoint: Record<string, unknown> | null; checkpointRevision: number; saving: Promise<void> | null; busy: boolean; retiring: boolean; state: MoonsTaskProgress };
const idleProgress = (): MoonsTaskProgress => ({ id: "", phase: "loading", message: "Loading tools…", progress: null, count: null, download: null, target: null, targetId: null, stage: null, startedAt: null, updatedAt: null, evaluations: null });
const newSlot = (): Slot => ({ worker: null, science: null, assignment: null, completed: null, latestCheckpoint: null, checkpointRevision: 0, saving: null, busy: false, retiring: false, state: idleProgress() });
type Reply = { recent?: MoonsCompleted[]; previous?: MoonsCompleted[]; peer: { submitted: number; current_submitted?: number; active: boolean }; assignment?: MoonsAssignment | null; science?: string;
  assignments?: { id: string; attempt: string }[] };
export const initialMoonsContribution: MoonsContribution = { phase: "idle", wanted: false, submitted: 0, currentSubmitted: null, previous: [],
  message: "Ready", progress: null, target: null, targetId: null, stage: null, count: null, recent: [], download: null, tasks: [], startedAt: null, updatedAt: null, evaluations: null,
  capacity: automaticMoonsCapacity() };

export class MoonsContributor {
  private instance = crypto.randomUUID();
  private sequence = 0;
  private generation = 0;
  private wanted = false;
  private started = false;
  private foreground = false;
  private suspending = false;
  private lastContact = 0;
  private releaseBudget: (() => void) | null = null;
  private slots: Slot[] = [];
  private bootstrap: string | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pending = false;
  private publishing: Promise<Reply> | null = null;
  private urgent = false;
  private takeover = false;
  private listeners = new Set<() => void>();
  private state = initialMoonsContribution;
  constructor() {
    // Old saved opt-outs and fixed allowances must not disable the full search.
    this.state = { ...this.state, capacity: automaticMoonsCapacity(
      typeof navigator === "undefined" ? undefined : (navigator as Navigator & { deviceMemory?: number }).deviceMemory, typeof navigator === "undefined" ? 1 : navigator.hardwareConcurrency) };
    this.slots = Array.from({ length: this.state.capacity.slots }, newSlot);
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
  private update(value: Partial<MoonsContribution>) { this.state = { ...this.state, ...(value.phase && value.phase !== this.state.phase ? { progress: null, count: null, download: null, evaluations: null, updatedAt: Date.now() } : {}), ...value, wanted: this.wanted }; this.listeners.forEach(listener => listener()); }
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
  private stopWorker(slot?: Slot) {
    for (const item of slot ? [slot] : this.slots) { item.worker?.terminate(); item.worker = null; item.science = null; item.busy = false; }
  }
  private clearSlot(slot: Slot) { slot.assignment = null; slot.completed = null; slot.latestCheckpoint = null; slot.retiring = false; slot.state = idleProgress(); }
  private updateSlot(slot: Slot, value: Partial<MoonsTaskProgress>) {
    const previous = slot.state;
    const next = { ...previous, ...(value.phase && value.phase !== previous.phase ? { progress: null, count: null, download: null, evaluations: null } : {}), ...value };
    // Heartbeats and repeated archive-wait replies are not numerical progress.
    if (["phase", "stage", "message", "progress", "count", "download", "evaluations"].some(key => JSON.stringify(next[key as keyof MoonsTaskProgress]) !== JSON.stringify(previous[key as keyof MoonsTaskProgress]))) next.updatedAt = Date.now();
    if (previous.startedAt == null || next.id !== previous.id) next.startedAt = next.updatedAt = Date.now();
    slot.state = next;
    const active = this.slots.filter(item => item.assignment).map(item => item.state);
    const first = active[0] ?? slot.state;
    this.update({ ...first, tasks: active, message: active.length > 1 ? `${active.length} tasks running` : first.message });
  }
  private schedule(milliseconds = 10_000) {
    if (this.timer) clearTimeout(this.timer);
    if (this.wanted) this.timer = setTimeout(() => void this.tick(), milliseconds);
  }
  async start(takeover = false) {
    if (this.wanted || this.state.phase === "pausing") return;
    this.wanted = true; this.takeover = takeover; this.started = false; ++this.generation;
    this.update({ phase: "loading", message: "Preparing…", progress: null, startedAt: Date.now() });
    await this.tick();
  }
  private async initialize(slot: Slot) {
    if (slot.worker || !this.wanted) return;
    this.updateSlot(slot, { phase: "loading", stage: "tools", message: "Checking analysis tools…" });
    const generation = this.generation;
    if (!this.bootstrap) {
      const result = await fetch("/browser/moons-bootstrap.json", { cache: "no-store", signal: AbortSignal.timeout(20_000) });
      if (!result.ok) throw new Error("Analysis tools unavailable.");
      const bootstrap = await result.json();
      if (!/^\/browser\/moons-worker-[a-f0-9]{16}\.js$/.test(bootstrap.worker)) throw new Error("Reload the analysis tools.");
      this.bootstrap = bootstrap.worker;
    }
    if (!this.wanted || generation !== this.generation) return;
    const worker = new Worker(this.bootstrap!); slot.worker = worker;
    worker.onmessage = ({ data: message }) => {
      if (worker !== slot.worker || generation !== this.generation || !this.wanted) return;
      if (message.event === "ready") { slot.science = message.science; this.updateSlot(slot, { phase: "waiting", message: "Requesting a task…" }); this.schedule(0); }
      else if (message.event === "loading") this.updateSlot(slot, { phase: message.stage === "download" ? "downloading" : message.stage === "compute" ? "working" : "loading", stage: message.stage, message: message.message, progress: message.total > 0 ? 100 * message.completed / message.total : null, count: message.total > 0 ? { completed: message.completed, total: message.total, unit: message.unit } : null, download: null, evaluations: null });
      else if (message.event === "download") this.updateSlot(slot, { phase: message.stage === "tools" ? "loading" : "downloading", stage: message.stage ?? "download", message: message.message ?? `Downloading light curve ${message.file ?? 1}/${message.files ?? 1}`, progress: message.total > 0 ? 100 * message.received / message.total : null, count: null, evaluations: null, download: { received: message.received, total: message.total } });
      else if (message.event === "progress") this.updateSlot(slot, { phase: "working", message: message.message || "Analysing…", stage: message.stage, progress: Number.isFinite(message.progress) ? Math.max(0, Math.min(100, message.progress)) : null, count: Number.isFinite(message.completed) && message.total > 0 ? { completed: message.completed, total: message.total, unit: message.unit } : null, evaluations: Number.isFinite(message.evaluations) ? message.evaluations : null, download: null });
      else if (message.event === "checkpoint" && slot.assignment) { slot.latestCheckpoint = message.checkpoint; void this.flushCheckpoint(slot); }
      else if (message.event === "result" && slot.assignment) {
        slot.completed = message.result; slot.busy = false;
        if (message.result.continuation) slot.latestCheckpoint = { version: message.result.version, task: slot.assignment.id, science: message.result.continuation };
        this.updateSlot(slot, { phase: "publishing", message: "Uploading result…", progress: null }); this.schedule(0);
      } else if (message.event === "error") {
        slot.busy = false;
        if (message.status === 409) void this.retryAssignment(slot, "Reassigning task…", true);
        else if (message.retryable) void this.retryAssignment(slot, message.message, true);
        else void this.fail(message.message || "Analysis stopped. Retry to continue.");
      }
    };
    worker.onerror = () => { if (worker === slot.worker) void this.fail("Analysis stopped. Retry to continue."); };
    worker.postMessage({ action: "initialize" });
  }
  private async flushCheckpoint(slot: Slot): Promise<void> {
    if (slot.saving) return slot.saving;
    const task = slot.assignment;
    if (!task || !slot.latestCheckpoint) return;
    const data = slot.latestCheckpoint; slot.latestCheckpoint = null;
    slot.saving = this.request(`tasks/${task.id}/checkpoint`, { instance: this.instance, attempt: task.attempt, revision: ++slot.checkpointRevision, data })
      .then(() => {})
      .catch(error => { if ((error as { status?: number }).status !== 409 && slot.assignment?.attempt === task.attempt && !slot.latestCheckpoint) slot.latestCheckpoint = data; })
      .finally(() => { slot.saving = null; });
    return slot.saving;
  }
  private async recover() {
    this.stopWorker();
    for (const slot of this.slots) {
      await this.flushCheckpoint(slot);
      if (slot.assignment) await this.request(`tasks/${slot.assignment.id}/release`, { instance: this.instance, attempt: slot.assignment.attempt }).catch(() => {});
      this.clearSlot(slot);
    }
    this.started = false; this.bootstrap = null;
    await this.status();
    this.update({ phase: "reconnecting", message: "Reconnecting…", progress: null, tasks: [] }); this.schedule(2000);
  }
  private async retryAssignment(slot: Slot, message: string, reuseWorker = false) {
    const task = slot.assignment, generation = this.generation;
    slot.retiring = true;
    if (!reuseWorker || !slot.science || !task) this.stopWorker(slot);
    await this.flushCheckpoint(slot);
    if (task) await this.request(`tasks/${task.id}/release`, { instance: this.instance, attempt: task.attempt, error: message, retry_after: 10 }).catch(() => {});
    if (!this.wanted || generation !== this.generation) return;
    this.clearSlot(slot);
    this.updateSlot(slot, { phase: "reconnecting", message: "Reconnecting…" }); this.schedule(5000);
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
        if (!release) { this.update({ phase: "waiting", message: "Waiting for another tab…" }); return; }
      }
      for (const slot of this.slots) if (!slot.worker) await this.initialize(slot);
      if (!this.wanted || generation !== this.generation) return;
      const ready = this.slots.filter(slot => slot.science);
      if (!ready.length) return;
      const science = ready[0].science;
      if (ready.some(slot => slot.science !== science)) throw Object.assign(new Error("Reload the analysis tools."), { status: 409 });
      for (const slot of ready) if (slot.completed && slot.assignment) {
        await this.flushCheckpoint(slot);
        if (!this.wanted || generation !== this.generation) return;
        this.publishing = this.request(`tasks/${slot.assignment.id}/results`, { instance: this.instance, attempt: slot.assignment.attempt, result: slot.completed });
        try { await this.publishing; } finally { this.publishing = null; }
        if (!this.wanted || generation !== this.generation) return;
        this.clearSlot(slot);
      }
      const idle = ready.filter(slot => !slot.assignment && !slot.retiring);
      // One ordered heartbeat sequence for every slot; claim each task exactly once.
      for (const slot of idle.length ? idle : [null]) {
        if (!this.wanted || generation !== this.generation) return;
        const value = await this.request("poll", { action: this.started ? "heartbeat" : "start", instance: this.instance,
          sequence: ++this.sequence, ready: !!slot, science, capacity: this.state.capacity, takeover: this.takeover,
          work: this.slots.flatMap(item => item.assignment && !item.retiring ? [{ id: item.assignment.id, attempt: item.assignment.attempt, progress: item.state.progress ?? 0 }] : []) });
        if (!this.wanted || generation !== this.generation) return;
        this.started = true; this.takeover = false; this.updateCounts(value);
        if (value.assignment && slot && !this.slots.some(item => item.assignment?.id === value.assignment!.id)) {
          slot.assignment = value.assignment; slot.checkpointRevision = value.assignment.checkpoint?.revision ?? 0;
          this.updateSlot(slot, { id: value.assignment.id, target: value.assignment.specification.configuration.target.name,
            targetId: value.assignment.specification.target, stage: value.assignment.specification.stage,
            phase: "downloading", message: "Loading light curves…", progress: null, download: null });
          slot.busy = true; slot.worker!.postMessage({ action: "run", assignment: value.assignment, instance: this.instance });
        } else if (slot) this.updateSlot(slot, { phase: "waiting", target: null, targetId: null, stage: null, message: "Waiting for available work…", progress: null });
      }
      for (const slot of this.slots) if (slot.latestCheckpoint) void this.flushCheckpoint(slot);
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
        if (this.slots.some(slot => slot.busy) && performance.now() - this.lastContact > 30_000) await this.recover();
        this.update({ phase: "reconnecting", message: this.slots.some(slot => slot.completed) ? "Upload pending. Keep this tab open." : "Reconnecting…" });
      }
    } finally {
      this.pending = false; const urgent = this.urgent; this.urgent = false;
      if (this.wanted) this.schedule(urgent ? 0 : this.state.phase === "reconnecting" ? 5000 : 10_000);
    }
  }
  private async suspend() {
    if (this.suspending) return;
    this.suspending = true; ++this.generation;
    this.stopWorker(); await Promise.all(this.slots.map(slot => this.flushCheckpoint(slot)));
    await this.publishing?.catch(() => {});
    if (this.started) await this.request("poll", { action: "pause", instance: this.instance, sequence: ++this.sequence }).catch(() => {});
    this.slots.forEach(slot => this.clearSlot(slot)); this.started = false; this.release();
    this.suspending = false;
    this.update({ phase: "waiting", message: "Waiting for your observation…", progress: null, tasks: [] }); this.schedule();
  }
  async pause() {
    if (this.state.phase === "pausing") return;
    this.wanted = false; ++this.generation;
    if (this.timer) clearTimeout(this.timer); this.timer = null;
    this.update({ phase: "pausing", message: "Pausing…" }); this.stopWorker();
    await Promise.all(this.slots.map(slot => this.flushCheckpoint(slot)));
    await this.publishing?.catch(() => {});
    if (this.started) await this.request("poll", { action: "pause", instance: this.instance, sequence: ++this.sequence }).catch(() => {});
    this.slots.forEach(slot => this.clearSlot(slot)); this.started = false; this.release();
    this.update({ phase: "idle", message: "Paused", target: null, targetId: null, stage: null, progress: null, download: null, tasks: [] });
  }
  private async fail(message: string) { await this.pause(); this.update({ phase: "error", message }); }
}

let singleton: MoonsContributor | null = null;
export function moonsContributor() { return singleton ??= new MoonsContributor(); }
