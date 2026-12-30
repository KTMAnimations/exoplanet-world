//worker timers dodge hidden tab throttling
export const TICKER_SOURCE = "const timers=new Map();onmessage=({data:[id,delay]})=>{clearTimeout(timers.get(id));timers.delete(id);"
  + "if(delay>=0)timers.set(id,setTimeout(()=>{timers.delete(id);postMessage(id)},delay))}";

let ticker: Worker | null | undefined;
let nextId = 0;
type Tick = { run: () => void; due: number; fallback?: ReturnType<typeof setTimeout> };
const pending = new Map<number, Tick>();

function finish(id: number) {
  const tick = pending.get(id);
  if (!tick) return;
  pending.delete(id);
  tick.run();
}

function retire(worker: Worker) {
  if (ticker !== worker) return;
  ticker = null;
  worker.terminate();
  //keep the original deadlines
  for (const [id, tick] of pending) {
    tick.fallback = setTimeout(() => finish(id), Math.max(0, tick.due - Date.now()));
  }
}

function startTicker() {
  if (ticker !== undefined) return ticker;
  ticker = null;
  if (typeof Worker === "undefined" || typeof Blob === "undefined") return ticker;
  let url;
  try {
    url = URL.createObjectURL(new Blob([TICKER_SOURCE], { type: "text/javascript" }));
    const worker = new Worker(url);
    worker.onmessage = ({ data }) => {
      if (ticker === worker) finish(data);
    };
    worker.onerror = worker.onmessageerror = () => retire(worker);
    ticker = worker;
  } catch {
    //visible tabs keep normal timers
  } finally {
    if (url) URL.revokeObjectURL(url);
  }
  return ticker;
}

//timeout that survives background tabs
export function backgroundTimeout(run: () => void, delay: number): () => void {
  const worker = startTicker();
  if (!worker) {
    const timer = setTimeout(run, delay);
    return () => clearTimeout(timer);
  }
  const id = ++nextId;
  const tick: Tick = { run, due: Date.now() + delay };
  pending.set(id, tick);
  try { worker.postMessage([id, delay]); } catch { retire(worker); }
  return () => {
    if (!pending.delete(id)) return;
    if (tick.fallback !== undefined) clearTimeout(tick.fallback);
    else if (ticker === worker) {
      try { worker.postMessage([id, -1]); } catch { retire(worker); }
    }
  };
}

export function resetBackgroundTimerForTests() {
  ticker?.terminate();
  ticker = undefined;
  for (const tick of pending.values()) clearTimeout(tick.fallback);
  pending.clear();
}
