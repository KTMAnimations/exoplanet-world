import type { LocalSource } from "./browser-disk-storage";
import { ARCHIVE_DIRECTORIES, archiveFrameName, archiveFramePath, isDirectoryProvider, type ArchiveProvider } from "./archive-providers.ts";

export type ArchivePrefetch = {id: string; userId: string; key: string; selection?: string;
  files: Record<string, LocalSource>; zip?: LocalSource; zipToken?: string};
export type ArchivePrefetchStatus = {version: number; provider: ArchiveProvider;
  selection: string; state: string; complete: boolean; total: number;
  files: {index: number; path: string; bytes: number; sha256: string; role?: string}[];
  zip?: {token: string; bytes: number; complete: boolean}};

/** Prefetch is disposable until the ordinary, completed source receipt binds it. */
export async function prefetchArchive(options: {
  saved: ArchivePrefetch; signal: AbortSignal;
  status: () => Promise<ArchivePrefetchStatus | {pending: true}>;
  download: (query: URLSearchParams, name: string, signal: AbortSignal, bytes?: number, sha256?: string) => Promise<LocalSource>;
  frameReady?: (path: string, source: LocalSource) => void;
  read: (source: LocalSource) => Promise<unknown>; remove: (source: LocalSource) => Promise<void>;
  checkpoint: () => Promise<unknown>; pause: (delayMs: number) => Promise<void>;
}) {
  const {saved, signal} = options;
  const verified = new WeakSet<LocalSource>();
  const offered = new WeakSet<LocalSource>();
  let saving = Promise.resolve();
  let zipFailures = 0;
  while (!signal.aborted) {
    // Include time spent fetching the manifest, checking hashes and saving
    // this batch in the one-second interval between status requests.
    const polledAt = performance.now();
    const waitForNextPoll = async () => {
      const remaining = 1000 - (performance.now() - polledAt);
      if (remaining > 0) await options.pause(Math.ceil(remaining));
    };
    const current = await options.status();
    if ("pending" in current && current.pending) { await waitForNextPoll(); continue; }
    if (!("version" in current) || current.version !== 1 || !(current.provider === "microobservatory" || isDirectoryProvider(current.provider))
      || !/^[a-f0-9]{64}$/.test(current.selection) || !Number.isSafeInteger(current.total) || current.total < 1 || current.total > 10_000
      || !Array.isArray(current.files) || current.files.length > current.total) throw new Error("Invalid archive transfer manifest");
    if (saved.selection && saved.selection !== current.selection) throw new Error("The selected archive sequence changed.");
    saved.selection = current.selection;
    if (["failed","cancelled","deleting"].includes(current.state)) return;
    if (current.provider === "microobservatory") {
      const zip = current.zip;
      if (zip) {
        if (!/^[a-f0-9-]{36}$/.test(zip.token) || !Number.isSafeInteger(zip.bytes) || zip.bytes < 0) throw new Error("Invalid archive stream");
        let valid = saved.zip && saved.zip.key === saved.key && /^[a-f0-9]{64}$/.test(saved.zip.sha256 ?? "") && saved.zipToken === zip.token;
        if (valid && !verified.has(saved.zip!)) { try { await options.read(saved.zip!); verified.add(saved.zip!); } catch { valid = false; } }
        if (!valid) {
          let source: LocalSource;
          try { source = await options.download(new URLSearchParams({token:zip.token}), "archive.zip", signal); }
          catch (error) {
            signal.throwIfAborted();
            // A retry can replace the previous import's stream token between
            // status and download. Re-read it once before using the fallback.
            if (++zipFailures > 1) throw error;
            await options.pause(1000); continue;
          }
          const previous = saved.zip, previousToken = saved.zipToken;
          saved.zip = source; saved.zipToken = zip.token; verified.add(source);
          try { await options.checkpoint(); }
          catch (error) { saved.zip = previous; saved.zipToken = previousToken; await options.remove(source).catch(() => {}); throw error; }
          if (previous?.key === saved.key) await options.remove(previous).catch(() => {});
        }
        if (zip.complete && saved.zip?.size === zip.bytes) return;
      }
      if (current.state === "ready" && !zip) return; // Older, already completed import.
    } else {
      const provider = current.provider;
      // Only pipeline-calibrated science frames can be measured before the whole sequence arrives.
      const frameReady = ARCHIVE_DIRECTORIES[provider].calibrated ? options.frameReady : undefined;
      const paths = new Set<string>(), indices = new Set<number>();
      for (const file of current.files) {
        if (!Number.isInteger(file.index) || file.index < 0 || file.index >= current.total || indices.has(file.index)
          || !archiveFramePath(provider, file.path) || paths.has(file.path) || !Number.isSafeInteger(file.bytes) || file.bytes <= 0
          || !/^[a-f0-9]{64}$/.test(file.sha256)) throw new Error("Invalid archive original reference");
        paths.add(file.path); indices.add(file.index);
      }
      let next = 0;
      const controller = new AbortController();
      const downloadSignal = AbortSignal.any([signal,controller.signal]);
      const workers = Array.from({length:Math.min(4,current.files.length)}, async () => {
        try {
        while (next < current.files.length) {
          signal.throwIfAborted(); controller.signal.throwIfAborted();
          const frame = current.files[next++], cached = saved.files[frame.path];
          let valid = cached?.key === saved.key && cached.size === frame.bytes && cached.sha256 === frame.sha256 && cached.name === archiveFrameName(frame.path);
          if (valid && !verified.has(cached)) { try { await options.read(cached); verified.add(cached); } catch { valid = false; } }
          if (!valid) {
            const source = await options.download(new URLSearchParams({frame:String(frame.index),selection:current.selection}), archiveFrameName(frame.path), downloadSignal, frame.bytes, frame.sha256);
            const commit = saving.then(async () => {
              saved.files[frame.path] = source;
              try { await options.checkpoint(); }
              catch (error) { if (cached) saved.files[frame.path] = cached; else delete saved.files[frame.path]; throw error; }
            });
            saving = commit.catch(() => {});
            try { await commit; }
            catch (error) { await options.remove(source).catch(() => {}); controller.abort(error); throw error; }
            verified.add(source);
            if (cached?.key === saved.key) await options.remove(cached).catch(() => {});
          }
          const source = saved.files[frame.path];
          if (!offered.has(source)) {
            offered.add(source);
            frameReady?.(frame.path, source);
          }
        }
        } catch (error) { controller.abort(error); throw error; }
      });
      const results = await Promise.allSettled(workers);
      const failure = results.find((result): result is PromiseRejectedResult => result.status === "rejected");
      if (failure) throw failure.reason;
      if (current.complete && current.files.length === current.total) return;
    }
    await waitForNextPoll();
  }
  signal.throwIfAborted();
}
