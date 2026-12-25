//worker timers dodge hidden tab throttling
export const TICKER_SOURCE = "const timers=new Map();onmessage=({data:[id,delay]})=>{clearTimeout(timers.get(id));timers.delete(id);"
  + "if(delay>=0)timers.set(id,setTimeout(()=>{timers.delete(id);postMessage(id)},delay))}";

let ticker: Worker | null | undefined;
let nextId = 0;
const pending = new Map<number, () => void>();

function startTicker() {
  if (ticker !== undefined) return ticker;
  ticker = null;
  if (typeof Worker === "undefined" || typeof Blob === "undefined") return ticker;
  try {
    const worker = new Worker(URL.createObjectURL(new Blob([TICKER_SOURCE], { type: "text/javascript" })));
    worker.onmessage = ({ data }) => {
      const run = pending.get(data);
      pending.delete(data);
      run?.();
    };
    ticker = worker;
  } catch {
    //visible tabs keep normal timers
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
  pending.set(id, run);
  worker.postMessage([id, delay]);
  return () => { if (pending.delete(id)) worker.postMessage([id, -1]); };
}

export function resetBackgroundTimerForTests() {
  ticker?.terminate();
  ticker = undefined;
  pending.clear();
}
