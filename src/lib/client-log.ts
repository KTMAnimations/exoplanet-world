//report browser problems without throwing
export type ClientProblem = { kind: string; message: string; detail?: string; jobId?: string; log?: string; build?: string;
  context?: Record<string, string | number | boolean | null | undefined> };

const sent = new Map<string, number>();
const opened = Date.now();

async function environment(): Promise<Record<string, string | number | boolean | null>> {
  const facts: Record<string, string | number | boolean | null> = {
    //release this page came from
    release: process.env.EXOPLANET_WORLD_BUILD ?? null,
    tabMinutes: Math.round((Date.now() - opened) / 60_000), visible: typeof document !== "undefined" ? document.visibilityState === "visible" : null,
    online: typeof navigator !== "undefined" ? navigator.onLine : null,
    cores: typeof navigator !== "undefined" ? navigator.hardwareConcurrency ?? null : null,
    deviceMemoryGB: (typeof navigator !== "undefined" && (navigator as Navigator & { deviceMemory?: number }).deviceMemory) || null,
  };
  const memory = (globalThis.performance as Performance & { memory?: { usedJSHeapSize: number; jsHeapSizeLimit: number } } | undefined)?.memory;
  if (memory) { facts.heapMB = Math.round(memory.usedJSHeapSize / 1e6); facts.heapLimitMB = Math.round(memory.jsHeapSizeLimit / 1e6); }
  try {
    const estimate = await Promise.race([navigator.storage?.estimate?.(), new Promise<undefined>(resolve => setTimeout(resolve, 2000))]);
    if (estimate) { facts.storageUsedGB = +((estimate.usage ?? 0) / 1e9).toFixed(1); facts.storageQuotaGB = +((estimate.quota ?? 0) / 1e9).toFixed(1); }
  } catch { /*storage estimate not available*/ }
  return facts;
}

export function reportClientProblem(problem: ClientProblem): void {
  try {
    if (typeof fetch === "undefined" || typeof location === "undefined") return;
    //repeat problems report once a minute
    const key = `${problem.kind}:${problem.jobId ?? ""}:${problem.message}`;
    const now = Date.now();
    if (now - (sent.get(key) ?? 0) < 60_000) return;
    sent.set(key, now);
    if (sent.size > 200) sent.clear();
    void environment().then(facts => fetch("/api/browser/problems", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...problem, page: location.pathname, context: { ...facts, ...problem.context } }) })).catch(() => {});
  } catch { /*reporting is best effort*/ }
}

let watching = false;
//report uncaught errors too
export function watchUncaughtProblems(): void {
  if (watching || typeof addEventListener === "undefined") return;
  watching = true;
  addEventListener("error", event => {
    //ignore extension and third party errors
    if (!event.filename || !event.filename.startsWith(location.origin)) return;
    reportClientProblem({ kind: "uncaught", message: String(event.message).slice(0, 300), detail: `${event.filename}:${event.lineno}:${event.colno}\n${event.error?.stack ?? ""}` });
  });
  addEventListener("unhandledrejection", event => {
    const reason = event.reason;
    if (reason?.name === "AbortError") return;
    reportClientProblem({ kind: "unhandled-rejection", message: String(reason?.message ?? reason).slice(0, 300), detail: String(reason?.stack ?? "") });
  });
}

const RELOADED = "exoplanet-world-reloaded-for-update";
//reload once per ten minutes
//true if reload is allowed now
export function canReloadForUpdate(): boolean {
  try { return Date.now() - Number(sessionStorage.getItem(RELOADED) ?? 0) >= 10 * 60_000; } catch { return false; }
}

export function reloadForUpdateOnce(): boolean {
  try {
    const last = Number(sessionStorage.getItem(RELOADED) ?? 0);
    if (Date.now() - last < 10 * 60_000) return false;
    sessionStorage.setItem(RELOADED, String(Date.now()));
    location.reload();
    return true;
  } catch { return false; }
}
