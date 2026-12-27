import type { FramePreview } from "./frames";
import type { FramePreviewStorage } from "./frame-preview-cache";

type StoredPreview = {id: string; session: string; expires: number; compressed: boolean; data: Blob};
let connection: Promise<IDBDatabase> | undefined;
//previews of closed tabs go soon
const PREVIEW_LIFETIME_MS = 2 * 60 * 60_000;

function database() {
  return connection ??= new Promise<IDBDatabase>((resolve, reject) => {
    const request = indexedDB.open("exoplanet-frame-previews", 1);
    request.onupgradeneeded = () => {
      const store = request.result.createObjectStore("frames", {keyPath:"id"});
      store.createIndex("session", "session");
      store.createIndex("expires", "expires");
    };
    request.onerror = () => { connection = undefined; reject(new Error("Could not open the frame cache.")); };
    request.onblocked = () => { connection = undefined; reject(new Error("Frame storage is blocked. Close older tabs and retry.")); };
    request.onsuccess = () => {
      const db = request.result;
      db.onversionchange = () => { db.close(); connection = undefined; };
      //clean caches from abandoned tabs
      const transaction = db.transaction("frames", "readwrite");
      removeMatching(transaction, "expires", IDBKeyRange.upperBound(Date.now()));
      resolve(db);
    };
  });
}

//delete all matches in one step
function removeMatching(transaction: IDBTransaction, index: string, range: IDBKeyRange) {
  const store = transaction.objectStore("frames");
  const keys = store.index(index).getAllKeys(range);
  keys.onsuccess = () => {
    for (const key of keys.result) store.delete(key);
    try { transaction.commit?.(); } catch { /*transaction already finished*/ }
  };
}

//drop expired previews from all tabs
export async function purgeFramePreviews() {
  if (typeof indexedDB === "undefined") return;
  if (!connection && !(await indexedDB.databases?.().catch(() => []))?.some(item => item.name === "exoplanet-frame-previews")) return;
  const db = await database();
  await new Promise<void>((resolve, reject) => {
    const transaction = db.transaction("frames", "readwrite");
    removeMatching(transaction, "expires", IDBKeyRange.upperBound(Date.now()));
    transaction.oncomplete = () => resolve();
    transaction.onerror = transaction.onabort = () => reject(transaction.error);
  });
}

//session scoped lossless previews
export class FramePreviewDiskStorage implements FramePreviewStorage {
  private session = crypto.randomUUID();
  private savedKeys = new Set<string>();

  async get(key: string) {
    if (!this.savedKeys.has(key)) return undefined;
    const session = this.session;
    const db = await database();
    const saved = await new Promise<StoredPreview | undefined>((resolve, reject) => {
      const request = db.transaction("frames").objectStore("frames").get(`${session}:${key}`);
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(new Error("Could not read the frame cache."));
    });
    if (!saved || session !== this.session) return undefined;
    const stream = saved.compressed ? saved.data.stream().pipeThrough(new DecompressionStream("gzip")) : saved.data.stream();
    return await new Response(stream).json() as FramePreview;
  }

  async put(key: string, frame: FramePreview) {
    const session = this.session;
    const compressed = typeof CompressionStream !== "undefined" && typeof DecompressionStream !== "undefined";
    const original = new Blob([JSON.stringify(frame)], {type:"application/json"});
    const data = compressed ? await new Response(original.stream().pipeThrough(new CompressionStream("gzip"))).blob() : original;
    const db = await database();
    if (session !== this.session) return;
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction("frames", "readwrite");
      transaction.objectStore("frames").put({id:`${session}:${key}`, session, data, compressed, expires:Date.now() + PREVIEW_LIFETIME_MS} satisfies StoredPreview);
      try { transaction.commit?.(); } catch { /*transaction already finished*/ }
      transaction.oncomplete = () => {
        if (session === this.session) this.savedKeys.add(key);
        resolve();
      };
      transaction.onerror = transaction.onabort = () => reject(new Error("Could not cache all frames. Free browser storage and retry."));
    });
  }

  async clear() {
    const session = this.session;
    this.session = crypto.randomUUID();
    this.savedKeys.clear();
    if (!connection) return;
    const db = await database();
    await new Promise<void>((resolve, reject) => {
      const transaction = db.transaction("frames", "readwrite");
      removeMatching(transaction, "session", IDBKeyRange.only(session));
      transaction.oncomplete = () => resolve();
      transaction.onerror = transaction.onabort = () => reject(transaction.error);
    });
  }
}
