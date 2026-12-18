/** Original files live in OPFS; IndexedDB contains only their small references. */
import { createSHA256 } from "hash-wasm";
import type { DirectoryKind } from "./archive-providers.ts";
export type LocalSource = { key: string; file: string; name: string; size: number; sha256?: string };
/** Frame paths are `<role folder>/<original filename>`; raw archives also record each frame's role. */
export type LocalDirectoryDescriptor = { version: 1; kind: DirectoryKind; source_sha256: string; source_size: number;
  manifest_json: string; provenance_json: string; files: { index: number; path: string; bytes: number; sha256: string; role?: string }[] };
export type LocalDirectory = { key: string; descriptor: LocalDirectoryDescriptor; files: LocalSource[] };
export const browserDiskAvailable = () => typeof navigator !== "undefined" && !!navigator.storage?.getDirectory;

export function browserStorageBudget(estimate: StorageEstimate | undefined,
  userAgent = typeof navigator !== "undefined" ? navigator.userAgent : ""): number | null {
  if (!estimate?.quota) return null;
  const available = estimate.quota - (estimate.usage ?? 0);
  // Chromium's StaticStorageQuota reports usage + 10 GiB even for
  // normal profiles with far more disk available. It is not an allocation cap.
  // https://groups.google.com/a/chromium.org/g/blink-dev/c/7q0YGQNVkjs
  const chromium = /(?:Chrome|Chromium|Edg)\/\d+/.test(userAgent);
  return chromium && Math.abs(available - 10 * 1024**3) < 1024**2 ? null : available;
}

export async function localStorageKey(userId: string, jobId: string) {
  return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`${userId}:${jobId}`))),
    byte => byte.toString(16).padStart(2, "0")).join("");
}

async function sourceDirectory(key: string, create = false) {
  if (!/^[a-f0-9]{64}$/.test(key)) throw new Error("Invalid local storage identity");
  const root = await navigator.storage.getDirectory();
  const local = await root.getDirectoryHandle("exoplanet-local-v1", { create });
  const observation = await local.getDirectoryHandle(key, { create });
  return observation.getDirectoryHandle("sources", { create });
}

export async function writeLocalSource(key: string, name: string, stream: ReadableStream<Uint8Array>, expectedSize?: number, signal?: AbortSignal, expectedSha256?: string, recordHash = false, onProgress?: (received: number) => void): Promise<LocalSource> {
  const directory = await sourceDirectory(key, true);
  const file = crypto.randomUUID();
  const handle = await directory.getFileHandle(file, { create: true });
  try {
    const writable = await handle.createWritable();
    const hash = expectedSha256 || recordHash ? await createSHA256() : null;
    hash?.init();
    let received = 0;
    const verified = hash || onProgress ? stream.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) { hash?.update(chunk); received += chunk.byteLength; onProgress?.(received); controller.enqueue(chunk); },
    })) : stream;
    await verified.pipeTo(writable, { signal });
    const digest = hash?.digest("hex");
    if (expectedSha256 && digest !== expectedSha256) throw new Error("An original frame failed its integrity check. Retry downloading the observation.");
    const saved = await handle.getFile();
    if (!saved.size || expectedSize !== undefined && saved.size !== expectedSize) throw new Error("The original file transfer was incomplete. Retry downloading it.");
    return { key, file, name, size: saved.size, ...(digest ? { sha256: digest } : {}) };
  } catch (error) { await directory.removeEntry(file).catch(() => {}); throw error; }
}

export async function readLocalSource(source: LocalSource): Promise<File> {
  if (!/^[a-f0-9-]{36}$/.test(source.file)) throw new Error("Invalid original file reference");
  const handle = await (await sourceDirectory(source.key)).getFileHandle(source.file);
  const file = await handle.getFile();
  if (file.size !== source.size) throw new Error("The saved original file is incomplete. Reconnect the original file.");
  return new File([file], source.name, { lastModified: file.lastModified });
}

export async function removeLocalSource(source: LocalSource) {
  await (await sourceDirectory(source.key)).removeEntry(source.file);
}

async function removeEntry(directory: FileSystemDirectoryHandle, name: string) {
  for (let attempt = 0; ; attempt++) {
    try { await directory.removeEntry(name, { recursive: true }); return; }
    catch (error) {
      if (error instanceof DOMException && error.name === 'NotFoundError') return;
      if (!(error instanceof DOMException) || !['NoModificationAllowedError', 'InvalidStateError'].includes(error.name) || attempt >= 20) throw error;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
}

export async function removeLocalObservation(key: string) {
  if (!/^[a-f0-9]{64}$/.test(key)) throw new Error("Invalid local storage identity");
  const root = await navigator.storage.getDirectory();
  let local: FileSystemDirectoryHandle;
  try { local = await root.getDirectoryHandle("exoplanet-local-v1"); }
  catch (error) { if (error instanceof DOMException && error.name === 'NotFoundError') return; throw error; }
  await removeEntry(local, key);
}

/** Remove only an observation's original inputs. Its working filesystem and results stay. */
export async function removeLocalSources(key: string) {
  if (!/^[a-f0-9]{64}$/.test(key)) throw new Error("Invalid local storage identity");
  let observation: FileSystemDirectoryHandle;
  try {
    const local = await (await navigator.storage.getDirectory()).getDirectoryHandle("exoplanet-local-v1");
    observation = await local.getDirectoryHandle(key);
  } catch (error) { if (error instanceof DOMException && error.name === 'NotFoundError') return; throw error; }
  await removeEntry(observation, "sources");
}

async function newestFile(directory: FileSystemDirectoryHandle): Promise<number> {
  let newest = 0;
  for await (const entry of (directory as unknown as { values(): AsyncIterable<FileSystemHandle> }).values()) {
    newest = Math.max(newest, entry.kind === "directory" ? await newestFile(entry as FileSystemDirectoryHandle)
      : (await (entry as FileSystemFileHandle).getFile()).lastModified);
  }
  return newest;
}

/** Remove observation folders that no saved record refers to and nothing has written to for a day. */
export async function removeUnreferencedObservations(known: ReadonlySet<string>, idleMilliseconds = 24 * 60 * 60_000): Promise<string[]> {
  let local: FileSystemDirectoryHandle;
  try { local = await (await navigator.storage.getDirectory()).getDirectoryHandle("exoplanet-local-v1"); }
  catch (error) { if (error instanceof DOMException && error.name === "NotFoundError") return []; throw error; }
  const removed: string[] = [];
  for await (const entry of (local as unknown as { values(): AsyncIterable<FileSystemHandle> }).values()) {
    if (entry.kind !== "directory" || !/^[a-f0-9]{64}$/.test(entry.name) || known.has(entry.name)) continue;
    try {
      // A file that cannot be read is open in a worker. An empty folder may be about to receive its first file.
      const newest = await newestFile(entry as FileSystemDirectoryHandle);
      if (!newest || Date.now() - newest < idleMilliseconds) continue;
      await local.removeEntry(entry.name, { recursive: true });
      removed.push(entry.name);
    } catch { /* In use or changing; the next visit checks again. */ }
  }
  return removed;
}
