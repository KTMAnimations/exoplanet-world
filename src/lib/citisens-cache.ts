import { randomUUID } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { CITISENS_FEED_URL, parseCitisensFeed, type CitisensIndex } from "./citisens";

const DAY = 24 * 60 * 60 * 1000;
const RETRY = 60 * 60 * 1000;
const MAX_BYTES = 64 * 1024 * 1024;
type Snapshot = { index: CitisensIndex; checkedAt: string };
type Stored = {
  version: 1;
  source: string;
  snapshot: Snapshot | null;
  nextCheckAt: number;
  etag: string | null;
  lastModified: string | null;
};

export function createCitisensCache(path: string, fetchFeed: typeof fetch = fetch, now = Date.now) {
  let stored: Stored | undefined;
  let pending: Promise<Snapshot | null> | undefined;
  async function persist() {
    const temporary = `${path}.${randomUUID()}.tmp`;
    try {
      await mkdir(dirname(path), { recursive: true });
      await writeFile(temporary, JSON.stringify(stored), { flag: "wx", mode: 0o600 });
      await rename(temporary, path);
    } catch {
      console.warn("Could not persist the CITISENS index; keeping the in-memory copy.");
    } finally {
      await rm(temporary, { force: true }).catch(() => undefined);
    }
  }
  async function load() {
    if (stored) return;
    try {
      const saved = JSON.parse(await readFile(path, "utf8")) as Stored;
      if (saved.version === 1 && saved.source === CITISENS_FEED_URL
        && Number.isFinite(saved.nextCheckAt) && saved.nextCheckAt <= now() + DAY
        && (saved.etag === null || typeof saved.etag === "string")
        && (saved.lastModified === null || typeof saved.lastModified === "string")
        && (saved.snapshot === null || Number.isFinite(Date.parse(saved.snapshot.checkedAt))
          && Number.isFinite(Date.parse(saved.snapshot.index.publishedAt))
          && saved.snapshot.index.reductions && typeof saved.snapshot.index.reductions === "object")) stored = saved;
    } catch { /* Missing or damaged cache: obtain a complete feed. */ }
    stored ??= { version: 1, source: CITISENS_FEED_URL, snapshot: null, nextCheckAt: 0, etag: null, lastModified: null };
  }
  async function refresh() {
    await load();
    const state = stored!;
    if (state.nextCheckAt > now()) return state.snapshot;
    try {
      const headers: Record<string, string> = { Accept: "application/json", "User-Agent": "ExoplanetWorld/1.0 (+https://exoplanet.world)" };
      if (state.snapshot && state.etag) headers["If-None-Match"] = state.etag;
      if (state.snapshot && state.lastModified) headers["If-Modified-Since"] = state.lastModified;
      const response = await fetchFeed(CITISENS_FEED_URL, {
        cache: "no-store", redirect: "error", signal: AbortSignal.timeout(20_000), headers,
      });
      let index = state.snapshot?.index;
      if (response.status === 304 && index) {
        // A successful check doesn't change the scientific dataset's date.
      } else {
        if (response.status !== 200 || !/application\/json/i.test(response.headers.get("content-type") ?? "")
          || Number(response.headers.get("content-length")) > MAX_BYTES || !response.body) throw new Error("CITISENS feed unavailable.");
        const reader = response.body.getReader(), chunks: Uint8Array[] = [];
        let size = 0;
        try {
          for (;;) {
            const { done, value } = await reader.read();
            if (done) break;
            size += value.length;
            if (size > MAX_BYTES) { await reader.cancel(); throw new Error("CITISENS feed too large."); }
            chunks.push(value);
          }
        } finally { reader.releaseLock(); }
        index = parseCitisensFeed(JSON.parse(Buffer.concat(chunks).toString("utf8")));
        if (state.snapshot && Date.parse(index.publishedAt) < Date.parse(state.snapshot.index.publishedAt)) {
          throw new Error("CITISENS returned an older snapshot.");
        }
        state.etag = response.headers.get("etag");
        state.lastModified = response.headers.get("last-modified");
      }
      state.snapshot = { index, checkedAt: new Date(now()).toISOString() };
      state.nextCheckAt = now() + DAY;
    } catch {
      // An outage or changed format cannot remove previously confirmed matches.
      state.nextCheckAt = now() + RETRY;
      console.warn("CITISENS refresh unavailable; retaining the last published index.");
    }
    await persist();
    return state.snapshot;
  }
  return () => {
    if (pending) return pending;
    pending = refresh().finally(() => { pending = undefined; });
    return pending;
  };
}

declare global {
  var __exoplanetWorldCitisens: ReturnType<typeof createCitisensCache> | undefined;
}

export function citisensSnapshot() {
  // The existing web-owned runtime directory survives releases. No observations
  // or submission records are modified by this optional public-data index.
  const root = (process.env.EXOPLANET_WORLD_DATA_ROOT ?? process.env.EXORELAY_DATA_ROOT) ?? join(process.cwd(), "runtime", "data");
  global.__exoplanetWorldCitisens ??= createCitisensCache(join(root, ".citisens", "snapshot.json"));
  return global.__exoplanetWorldCitisens();
}
