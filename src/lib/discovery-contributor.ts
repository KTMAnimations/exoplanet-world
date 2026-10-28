import { claimBackgroundComputation, watchForegroundComputation } from "./local-compute-budget.ts";

export type ContributionPhase = "idle" | "loading" | "waiting" | "preparing" | "working" | "reconnecting" | "survey-paused" | "another-tab" | "update-required" | "error";
export type ContributionState = { phase: ContributionPhase; submitted: number; message: string; progress: number | null; checks: [number, number] | null };
type Assignment = { id: string; attempt: string; input_sha256: string; input_bytes: number; protocol: string };
type Status = { state: ContributionPhase; submitted: number; assignment: Assignment | null; poll_seconds: number; message?: string };
type Peak = { period: number; transit_time: number; duration: number; power: number };

export class BrowserContributor {
  private instance = crypto.randomUUID();
  private sequence = 0;
  private generation = 0;
  private wanted = false;
  private ready = false;
  private protocol: string | null = null;
  private worker: Worker | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private pending = false;
  private urgent = false;
  private disconnected = false;
  private assignment: Assignment | null = null;
  private completed: { assignment: Assignment; trace: Peak[] } | null = null;
  private releaseBudget: (() => void) | null = null;
  private foregroundBusy = false;
  private needsStart = false;
  private unwatch: () => void;
  private state: ContributionState = { phase: "idle", submitted: 0, message: "", progress: null, checks: null };
  private publish: (state: ContributionState) => void;
  constructor(publish: (state: ContributionState) => void) {
    this.publish = publish;
    this.unwatch = watchForegroundComputation(busy => {
      this.foregroundBusy = busy;
      if (busy && this.wanted && !this.needsStart) {
        this.pause(); this.wanted = true; this.needsStart = true;
        this.update({ phase: "waiting", message: "Waiting for the observation reduction…" }); this.schedule(1000);
      } else if (!busy && this.wanted && this.needsStart) this.schedule(0);
    });
  }

  private update(value: Partial<ContributionState>) { this.state = { ...this.state, ...value }; this.publish(this.state); }
  private async request(path: string, data?: unknown) {
    const response = await fetch(`/api/discovery/contribute/${path}`, { method: data ? "POST" : "GET", cache: "no-store",
      headers: data ? { "Content-Type": "application/json" } : undefined, body: data ? JSON.stringify(data) : undefined, signal: AbortSignal.timeout(path === "status" ? 8000 : 40_000) });
    const value = await response.json().catch(() => null);
    if (!response.ok) throw Object.assign(new Error(value?.error ?? "Connection unavailable."), { status: response.status });
    return value;
  }
  async status() {
    const generation = this.generation;
    try { const value = await this.request("status") as Status; if (generation === this.generation) this.update({ submitted: Math.max(this.state.submitted, value.submitted) }); } catch { /* The button remains usable while the server starts. */ }
  }
  private payload(action: "start" | "heartbeat" | "pause") {
    return { instance: this.instance, sequence: ++this.sequence, action, ready: this.ready, protocol: this.protocol,
      job: this.assignment?.id, attempt: this.assignment?.attempt, progress: Math.round(this.state.progress ?? 0) };
  }
  private schedule(milliseconds = 10_000) {
    if (this.timer) clearTimeout(this.timer);
    if (this.wanted) this.timer = setTimeout(() => void this.tick(), milliseconds);
  }
  private stopWorker() { this.worker?.terminate(); this.worker = null; this.ready = false; this.protocol = null; this.assignment = null; this.releaseBudget?.(); this.releaseBudget = null; }
  async start(takeover = false) {
    if (this.wanted) return;
    this.wanted = true;
    if (this.foregroundBusy) { this.needsStart = true; this.update({ phase: "waiting", message: "Waiting for the observation reduction…" }); this.schedule(); return; }
    const generation = ++this.generation;
    this.update({ phase: "loading", message: "Preparing your browser…", progress: null, checks: null });
    try {
      const value = await this.request("poll", { ...this.payload("start"), takeover }) as Status;
      if (generation !== this.generation) return;
      this.update({ submitted: Math.max(this.state.submitted, value.submitted) });
      if (value.state === "another-tab") { this.wanted = false; this.update({ phase: "another-tab", message: "A contribution was started in another tab. Move it here to continue." }); return; }
      this.schedule();
      if (value.state === "survey-paused") { this.update({ phase: "survey-paused", message: "The survey is paused. Your browser is waiting." }); return; }
      await this.initialize(generation);
    } catch {
      if (generation === this.generation) { this.wanted = false; this.stopWorker(); this.update({ phase: "error", message: "Could not start contribution. Retry shortly." }); }
    }
  }
  private async initialize(generation: number) {
    if (!this.wanted || this.worker) return;
    if (!this.releaseBudget) {
      const release = await claimBackgroundComputation();
      if (!this.wanted || generation !== this.generation) { release?.(); return; }
      if (!release) { this.update({ phase: "waiting", message: "Waiting for this browser’s other local search to pause…", progress: null, checks: null }); return; }
      this.releaseBudget = release;
    }
    const response = await fetch("/browser/discovery-bootstrap.json", { cache: "no-store", signal: AbortSignal.timeout(20_000) });
    if (!response.ok) throw new Error("Analysis tools are unavailable.");
    const data = await response.json();
    if (!/^\/browser\/discovery-worker-[a-f0-9]{16}\.js$/.test(data.worker)) throw new Error("Invalid analysis tools.");
    if (!this.wanted || generation !== this.generation) return;
    const worker = new Worker(data.worker);
    this.worker = worker;
    worker.onmessage = ({ data: message }) => {
      if (!this.wanted || generation !== this.generation || worker !== this.worker) return;
      if (message.event === "ready") { this.ready = true; this.protocol = message.protocol; void this.tick(); }
      else if (message.event === "loading") {
        this.update({ phase: message.stage === "input" ? "preparing" : "loading", message: message.stage === "input" ? "Loading the next observation…" : "Loading analysis tools…", progress: null, checks: null });
      }
      else if (message.event === "progress") {
        const matches = String(message.message ?? "").match(/([\d,]+)\s*\/\s*([\d,]+)\s+periods/);
        this.update({ phase: this.disconnected ? "reconnecting" : "working", message: this.disconnected ? "Reconnecting… The current search can continue locally." : "Searching for transit signals…", progress: Number.isFinite(message.progress) ? message.progress : null,
          checks: matches ? [Number(matches[1].replaceAll(",", "")), Number(matches[2].replaceAll(",", ""))] : null });
      } else if (message.event === "result" && this.assignment) {
        this.completed = { assignment: this.assignment, trace: message.result.trace };
        this.update({ message: "Sending your completed search…", progress: null, checks: null });
        void this.tick();
      } else if (message.event === "error") {
        if (message.status === 409) { this.assignment = null; void this.tick(); }
        else if (message.retryable) this.reconnectDownload();
        else this.fail("This browser could not finish the search. Retry to continue.");
      }
    };
    worker.onerror = () => { if (generation === this.generation && worker === this.worker) {
      if (navigator.onLine === false) this.reconnectDownload(true);
      else this.fail("The analysis tools stopped. Retry to continue.");
    } };
    worker.postMessage({ action: "initialize" });
  }
  private fail(message: string) { this.pause(); this.update({ phase: "error", message }); }
  private reconnectDownload(reset = false) {
    this.disconnected = true;
    if (reset || !this.ready) this.stopWorker();
    else this.assignment = null;
    this.update({ phase: "reconnecting", message: "Reconnecting… Waiting to download the observation.", progress: null, checks: null });
    this.schedule(5000);
  }
  private async tick() {
    if (!this.wanted) return;
    if (this.pending) { this.urgent = true; return; }
    this.pending = true;
    const generation = this.generation;
    let interval = 10_000;
    let uploadFailed = false;
    try {
      if (this.foregroundBusy) return;
      if (this.needsStart) {
        const started = await this.request("poll", this.payload("start")) as Status;
        if (!this.wanted || generation !== this.generation) return;
        this.needsStart = false;
        if (started.state === "another-tab") { this.pause(); this.update({ phase: "another-tab", message: "A contribution was started in another tab. Move it here to continue." }); return; }
      }
      if (this.completed) {
        const value = this.completed;
        try { await this.request(`results/${value.assignment.id}`, { instance: this.instance, attempt: value.assignment.attempt, trace: value.trace }); }
        catch (error) {
          const status = (error as { status?: number }).status;
          if (status !== 409) {
            if (status && status < 500 && status !== 429) { this.fail("This search could not be sent. Reload this page to continue."); return; }
            uploadFailed = true;
          }
        }
        if (!this.wanted || generation !== this.generation) return;
        if (!uploadFailed) { this.completed = null; this.assignment = null; }
      }
      const value = await this.request("poll", this.payload("heartbeat")) as Status;
      if (!this.wanted || generation !== this.generation) return;
      interval = Math.max(1000, Math.min(30_000, value.poll_seconds * 1000));
      this.disconnected = false;
      this.update({ submitted: Math.max(this.state.submitted, value.submitted) });
      if (value.state === "update-required" || value.state === "another-tab") {
        this.pause(); this.update({ phase: value.state, message: value.state === "another-tab" ? "A contribution was started in another tab. Move it here to continue." : value.message || "Reload to continue." }); return;
      }
      if (value.state === "survey-paused") {
        this.stopWorker(); this.update({ phase: "survey-paused", message: "The survey is paused. Your browser is waiting.", progress: null, checks: null }); return;
      }
      if (uploadFailed && this.completed) {
        if (value.assignment?.id === this.completed.assignment.id && value.assignment.attempt === this.completed.assignment.attempt) {
          this.disconnected = true;
          this.update({ phase: "reconnecting", message: "Reconnecting… Keep this page open to send your search.", progress: null, checks: null });
          interval = 5000; return;
        }
        this.completed = null;
      }
      if (!this.worker) { this.update({ phase: "loading", message: "Preparing your browser…" }); await this.initialize(generation); return; }
      if (!this.ready) return;
      if (!value.assignment && this.assignment) {
        this.stopWorker(); this.completed = null;
        this.update({ phase: value.state, message: "Preparing the next observation…", progress: null, checks: null });
        await this.initialize(generation); return;
      }
      if (value.assignment && (value.assignment.id !== this.assignment?.id || value.assignment.attempt !== this.assignment?.attempt)) {
        if (this.assignment) {
          this.stopWorker(); await this.initialize(generation); return;
        }
        if (value.assignment.protocol !== this.protocol) { this.fail("An update is available. Reload to continue."); return; }
        this.assignment = value.assignment;
        this.update({ phase: "working", message: "Searching for transit signals…", progress: null, checks: null });
        const query = new URLSearchParams({ instance: this.instance, attempt: value.assignment.attempt });
        this.worker.postMessage({ action: "search", url: `/api/discovery/contribute/inputs/${value.assignment.id}?${query}`, sha256: value.assignment.input_sha256 });
      } else if (value.assignment && this.assignment && this.state.phase === "reconnecting") {
        this.update({ phase: "working", message: "Searching for transit signals…" });
      } else if (!value.assignment && !this.assignment) {
        this.update({ phase: value.state, message: value.state === "preparing" ? "Preparing the next observation…" : "Waiting for the next observation…", progress: null, checks: null });
      }
    } catch {
      this.disconnected = true;
      if (generation === this.generation && this.wanted) this.update({ phase: "reconnecting", message: this.completed ? "Reconnecting… Keep this page open to send your search." : "Reconnecting… Waiting for a connection." });
      interval = 5000;
    } finally {
      this.pending = false;
      const revisit = this.urgent || generation !== this.generation;
      this.urgent = false;
      if (this.wanted) this.schedule(revisit ? 0 : interval);
    }
  }
  pause() {
    this.wanted = false; this.needsStart = false; ++this.generation;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    const data = this.payload("pause");
    this.stopWorker(); this.completed = null;
    this.update({ phase: "idle", message: "", progress: null, checks: null });
    void fetch("/api/discovery/contribute/poll", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data), keepalive: true }).catch(() => {});
  }
  dispose() { this.unwatch(); if (this.wanted || this.assignment) this.pause(); else { ++this.generation; this.stopWorker(); } }
}
