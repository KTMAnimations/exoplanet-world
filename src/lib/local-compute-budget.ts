/** Heavy science yields to observations; interactive image viewing has its own bounded slot. */
type Message = { id: string; busy: boolean; until: number };
const claims = new Map<string, number>();
const listeners = new Set<(busy: boolean) => void>();
let channel: BroadcastChannel | null = null;
let localBusy = false;
let timer: ReturnType<typeof setInterval> | null = null;
let id = "";

function current() { return localBusy || [...claims.values()].some(until => until > Date.now()); }
function announce() {
  const now = Date.now();
  for (const [key, until] of claims) if (until <= now) claims.delete(key);
  channel?.postMessage({ id, busy: localBusy, until: now + 15_000 } satisfies Message);
  for (const listener of listeners) listener(current());
}
function initialize() {
  if (id || typeof window === "undefined") return;
  id = crypto.randomUUID();
  if (typeof BroadcastChannel !== "undefined") {
    channel = new BroadcastChannel("exoplanet-foreground-work-v1");
    channel.onmessage = ({ data }: MessageEvent<Message>) => {
      if (typeof data?.id !== "string" || data.id === id) return;
      if (data.busy) claims.set(data.id, Math.min(Date.now() + 15_000, Number(data.until) || 0));
      else claims.delete(data.id);
      for (const listener of listeners) listener(current());
    };
  }
  timer = setInterval(announce, 5000);
  window.addEventListener("pagehide", () => { localBusy = false; announce(); if (timer) clearInterval(timer); });
}
// Auto mode works on several observations at once, each in its own worker. The extra interpreters an
// observation may start to speed up its own frame checks and plate solve are worth their memory only when
// cores stand idle, so they are judged against the cores left for each observation.
let concurrent = 1;
export function setConcurrentObservations(count: number) { concurrent = Number.isFinite(count) && count >= 1 ? Math.floor(count) : 1; }
/** Processor cores one observation can count on in this tab. */
export function coresPerObservation() { return (typeof navigator === "undefined" ? 1 : navigator.hardwareConcurrency || 1) / concurrent; }
export function setForegroundComputation(busy: boolean) { initialize(); localBusy = busy; announce(); }
export function watchForegroundComputation(listener: (busy: boolean) => void) {
  initialize(); listeners.add(listener); listener(current()); return () => { listeners.delete(listener); };
}
export async function claimBackgroundComputation(): Promise<(() => void) | null> {
  if (typeof window === "undefined") return () => {};
  initialize();
  if (current()) return null;
  return claimLock("exoplanet-background-science-v1");
}
export function backgroundComputationBlocker() { return current() ? "a reduction" : "other analysis"; }
async function claimLock(name: string): Promise<(() => void) | null> {
  if (typeof window === "undefined") return () => {};
  if (!navigator.locks) return () => {};
  return new Promise(resolve => {
    void navigator.locks.request(name, { mode: "exclusive", ifAvailable: true }, async lock => {
      if (!lock) { resolve(null); return; }
      await new Promise<void>(release => resolve(release));
    }).catch(() => resolve(null));
  });
}
