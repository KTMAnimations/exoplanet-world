//originals in opfs, references in indexeddb
import { createSHA256 } from "hash-wasm";
import type { DirectoryKind } from "./archive-providers.ts";
export type LocalSource = { key: string; file: string; name: string; size: number; sha256?: string };
//frame paths are role folder and filename
export type LocalDirectoryDescriptor = { version: 1; kind: DirectoryKind; source_sha256: string; source_size: number;
  manifest_json: string; provenance_json: string; files: { index: number; path: string; bytes: number; sha256: string; role?: string }[] };
export type LocalDirectory = { key: string; descriptor: LocalDirectoryDescriptor; files: LocalSource[] };
export const browserDiskAvailable = () => typeof navigator !== "undefined" && !!navigator.storage?.getDirectory;

export function browserStorageBudget(estimate: StorageEstimate | undefined,
  userAgent = typeof navigator !== "undefined" ? navigator.userAgent : ""): number | null {
  if (!estimate?.quota) return null;
  const available = estimate.quota - (estimate.usage ?? 0);
  //chromium quota reports usage plus ten gib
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

//combine small packets before disk writes
const SOURCE_WRITE_BYTES = 256 * 1024;

export async function writeLocalSource(key: string, name: string, stream: ReadableStream<Uint8Array>, expectedSize?: number, signal?: AbortSignal, expectedSha256?: string, recordHash = false, onProgress?: (received: number) => void): Promise<LocalSource> {
  const directory = await sourceDirectory(key, true);
  const file = crypto.randomUUID();
  const handle = await directory.getFileHandle(file, { create: true });
  try {
    const writable = await handle.createWritable();
    const hash = expectedSha256 || recordHash ? await createSHA256() : null;
    hash?.init();
    const limit = expectedSize && expectedSize > 0 ? Math.min(expectedSize, SOURCE_WRITE_BYTES) : SOURCE_WRITE_BYTES;
    let received = 0, used = 0, pending: Uint8Array | undefined;
    const flush = (controller: TransformStreamDefaultController<Uint8Array>) => {
      if (!pending) return;
      const bytes = pending.subarray(0, used);
      hash?.update(bytes);
      controller.enqueue(bytes);
      pending = undefined;
      used = 0;
    };
    const verified = hash || onProgress ? stream.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        received += chunk.byteLength;
        onProgress?.(received);
        if (used + chunk.byteLength > limit) flush(controller);
        if (chunk.byteLength >= limit) {
          hash?.update(chunk);
          controller.enqueue(chunk);
        } else if (chunk.byteLength) {
          pending ??= new Uint8Array(limit);
          pending.set(chunk, used);
          used += chunk.byteLength;
          if (used === limit) flush(controller);
        }
      },
      flush,
    })) : stream;
    await verified.pipeTo(writable, { signal });
    const digest = hash?.digest("hex");
    if (expectedSha256 && digest !== expectedSha256) throw new Error("An original frame failed its integrity check. Retry downloading the observation.");
    const saved = await handle.getFile();
    if (!saved.size || expectedSize !== undefined && saved.size !== expectedSize) throw new Error("The original file transfer was incomplete. Retry downloading it.");
    return { key, file, name, size: saved.size, ...(digest ? { sha256: digest } : {}) };
  } catch (error) { await directory.removeEntry(file).catch(() => {}); throw error; }
}

export class LocalSourceUnavailable extends Error {}

//share only concurrent directory lookups
const opening = new Map<string, Promise<FileSystemDirectoryHandle>>();
function openingDirectory(key: string) {
  let directory = opening.get(key);
  if (!directory) {
    directory = sourceDirectory(key).finally(() => opening.delete(key));
    opening.set(key, directory);
  }
  return directory;
}

export async function readLocalSource(source: LocalSource): Promise<File> {
  if (!/^[a-f0-9-]{36}$/.test(source.file)) throw new Error("Invalid original file reference");
  for (let attempt = 0; ; attempt++) {
    try {
      const directory = await (attempt ? sourceDirectory(source.key) : openingDirectory(source.key));
      const handle = await directory.getFileHandle(source.file);
      const file = await handle.getFile();
      if (file.size !== source.size) throw new LocalSourceUnavailable("The saved original file is incomplete. Reconnect the original file.");
      return new File([file], source.name, { lastModified: file.lastModified });
    } catch (error) {
      if (!(error instanceof DOMException) || !["NotFoundError", "NotReadableError"].includes(error.name)) throw error;
      //retry once with fresh directory handles
      if (attempt) throw new LocalSourceUnavailable("The saved observation file is unavailable. Reconnect the original file.", { cause: error });
    }
  }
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

//remove only original inputs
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

//newest file time in one folder
export async function localFolderNewest(key: string): Promise<number> {
  if (!/^[a-f0-9]{64}$/.test(key)) return 0;
  try {
    const local = await (await navigator.storage.getDirectory()).getDirectoryHandle("exoplanet-local-v1");
    return await newestFile(await local.getDirectoryHandle(key));
  } catch (error) { if (error instanceof DOMException && error.name === "NotFoundError") return 0; throw error; }
}

//folder count and bytes on disk
export async function localStorageSummary(): Promise<{ folders: number; bytes: number; largest: number }> {
  const summary = { folders: 0, bytes: 0, largest: 0 };
  let local: FileSystemDirectoryHandle;
  try { local = await (await navigator.storage.getDirectory()).getDirectoryHandle("exoplanet-local-v1"); }
  catch { return summary; }
  const size = async (directory: FileSystemDirectoryHandle): Promise<number> => {
    let bytes = 0;
    for await (const entry of (directory as unknown as { values(): AsyncIterable<FileSystemHandle> }).values()) {
      if (entry.kind === "directory") bytes += await size(entry as FileSystemDirectoryHandle);
      else bytes += await (entry as FileSystemFileHandle).getFile().then(file => file.size, () => 0);
    }
    return bytes;
  };
  for await (const entry of (local as unknown as { values(): AsyncIterable<FileSystemHandle> }).values()) {
    if (entry.kind !== "directory") continue;
    const bytes = await size(entry as FileSystemDirectoryHandle);
    summary.folders++; summary.bytes += bytes; summary.largest = Math.max(summary.largest, bytes);
  }
  return summary;
}

//orphan folders go after twenty minutes
export const UNREFERENCED_IDLE_MS = 20 * 60_000;

//remove unreferenced folders once idle
export async function removeUnreferencedObservations(known: ReadonlySet<string>, idleMilliseconds = UNREFERENCED_IDLE_MS): Promise<string[]> {
  let local: FileSystemDirectoryHandle;
  try { local = await (await navigator.storage.getDirectory()).getDirectoryHandle("exoplanet-local-v1"); }
  catch (error) { if (error instanceof DOMException && error.name === "NotFoundError") return []; throw error; }
  const removed: string[] = [];
  for await (const entry of (local as unknown as { values(): AsyncIterable<FileSystemHandle> }).values()) {
    if (entry.kind !== "directory" || !/^[a-f0-9]{64}$/.test(entry.name) || known.has(entry.name)) continue;
    try {
      //unreadable file means open in worker
      const newest = await newestFile(entry as FileSystemDirectoryHandle);
      if (!newest || Date.now() - newest < idleMilliseconds) continue;
      await local.removeEntry(entry.name, { recursive: true });
      removed.push(entry.name);
    } catch { /*in use so recheck next visit*/ }
  }
  return removed;
}
