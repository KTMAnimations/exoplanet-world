import type { ActivityEvent } from "./activity-events";
import type { JobRecord } from "./jobs";

const storageKey = "exoplanet-world.activity";
const lifetime = 30 * 86400000;
export function privacySignal() {
  return navigator.doNotTrack === "1" || (navigator as Navigator & { globalPrivacyControl?: boolean }).globalPrivacyControl === true;
}
export function activityEnabled() {
  try { return !privacySignal() && localStorage.getItem(storageKey) !== "off"; }
  catch { return false; }
}
export function setActivityEnabled(enabled: boolean) {
  if (enabled) localStorage.removeItem(storageKey);
  else localStorage.setItem(storageKey, "off");
}

export function track(event: ActivityEvent) {
  try {
    if (!activityEnabled()) return;
    const saved = localStorage.getItem(storageKey)?.split(":");
    const now = Date.now();
    let visitor = saved?.[0];
    if (!visitor || !saved || !(Number(saved[1]) > now) || !/^[0-9a-f-]{36}$/.test(visitor)) {
      visitor = crypto.randomUUID();
      localStorage.setItem(storageKey, visitor + ":" + (now + lifetime));
    }
    void fetch("/api/activity", {
      method: "POST", credentials: "omit", keepalive: true, referrerPolicy: "origin",
      headers: { "Content-Type": "application/json" }, body: JSON.stringify({ visitor, event }),
    }).catch(() => {});
  } catch { /* Storage restrictions and reporting failures must never block the workflow. */ }
}

// Follow only work initiated in this tab. An old result appearing in a list
// must not count as a new completion. Job IDs never leave this in-memory map.
type Phase = "input" | "run" | "submission";
const watched = new Map<string, { phase: Phase; previous?: string }>();
export function followJob(id: string, phase: Phase, previous?: string) {
  watched.set(id, { phase, previous });
}
export function observeJobs(jobs: Pick<JobRecord, "id" | "state" | "submission">[]) {
  if (!watched.size) return;
  for (const job of jobs) {
    const watch = watched.get(job.id);
    if (!watch) continue;
    let outcome: ActivityEvent | undefined;
    if (watch.phase === "submission") {
      const submission = job.submission;
      if (!submission || (watch.previous && watch.previous === (submission.attemptId ?? submission.attemptedAt))) continue;
      if (submission.state === "submitted") outcome = "confirmed";
      if (submission.state === "failed") outcome = "submission_error";
      if (submission.state === "uncertain") {
        if (watch.previous !== "unconfirmed") track("unconfirmed");
        watch.previous = "unconfirmed";
      }
    } else if (job.state === "cancelled") outcome = "stopped";
    else if (job.state === "failed") outcome = watch.phase === "input" ? "inspection_error" : "reduction_error";
    else if (watch.phase === "input" && job.state === "ready") outcome = "review";
    else if (watch.phase === "run" && job.state === "succeeded") outcome = "result";
    if (outcome) { watched.delete(job.id); track(outcome); }
  }
}
export function stopFollowing(id: string) {
  watched.delete(id);
}
