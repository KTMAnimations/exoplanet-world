import type { FramePreview } from "./frames";
import type { FramePreviewStorage } from "./frame-preview-cache";

type StoredPreview = {id: string; session: string; expires: number; compressed: boolean; data: Blob};
let connection: Promise<IDBDatabase> | undefined;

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
      // Review close removes its own cache. Clean abandoned/crashed tabs too.
      const transaction = db.transaction("frames", "readwrite");
      removeMatching(transaction, "expires", IDBKeyRange.upperBound(Date.now()));
      resolve(db);
    };
  });
}

/** Delete every match in one step. A cursor needs this tab to answer once per row, and holds the store until it has. */
function removeMatching(transaction: IDBTransaction, index: string, range: IDBKeyRange) {
  const store = transaction.objectStore("frames");
  const keys = store.index(index).getAllKeys(range);
  keys.onsuccess = () => {
    for (const key of keys.result) store.delete(key);
    try { transaction.commit?.(); } catch { /* Already finished. */ }
  };
}

/** Session-scoped, lossless previews; originals and saved observations are separate. */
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
      transaction.objectStore("frames").put({id:`${session}:${key}`, session, data, compressed, expires:Date.now() + 24 * 60 * 60 * 1000} satisfies StoredPreview);
      try { transaction.commit?.(); } catch { /* Already finished. */ }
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
